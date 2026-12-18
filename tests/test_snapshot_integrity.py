import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import profit_collect as collector
import profit_import
import profit_store
import order_evidence
from incremental_profit import midnight
from test_payment_evidence import order, A


class Snapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for obj, key, value in [
            (profit_store, 'DB', self.root/'pdd.db'), (collector, 'DATA', self.root),
            (collector.CM, 'find_shop', lambda *_: {'name': 'mock'}),
            (collector, 'connect_shop', lambda *_: (Mock(), 5)),
            (collector, 'resolve_mall_id', Mock())]:
            p = patch.object(obj, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.main = profit_store.connect()
        self.addCleanup(self.main.close)
        self.main.executescript("create table detail_daily(mall_id);insert into detail_daily values(5);")
        self.db = ledger.connect(self.root)
        self.addCleanup(self.db.close)
        order_evidence.init(self.db)
        self.day = dt.datetime.now(collector.TZ).date()-dt.timedelta(days=3)
        self.row = dict(id='r', orderSn='a', createdAt=midnight(self.day),
                        closeTime=midnight(self.day), afterSalesTitle='退款成功',
                        refundAmount=700, returnCouponAmount=200)

    def collect(self, *pages):
        with patch.object(collector, 'post', side_effect=[dict(total=len(page), list=page) for page in pages]):
            collector.run()

    def test_invalid_then_corrected(self):
        with self.assertRaises(ValueError):
            self.collect([dict(self.row, closeTime=midnight(self.day-dt.timedelta(days=1)))])
        for table in ('p_ref','p_loaded'):
            self.assertFalse(self.main.execute('select * from '+table).fetchall())
        self.collect([self.row])
        self.assertEqual(self.main.execute('select day from p_ref').fetchone()[0], str(self.day))

    def test_abort_last_write(self):
        self.db.execute("""create trigger stop before insert on source_days
                          begin select raise(abort,'test'); end""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.collect([self.row])
        self.assertFalse(self.main.execute('select * from p_ref').fetchall())
        self.assertFalse(self.db.execute('select * from cases').fetchall())

    def test_coupon_omitted_and_explicit_zero(self):
        self.collect([self.row])
        missing = self.row.copy()
        del missing['returnCouponAmount']
        self.collect([missing])
        self.assertEqual(self.db.execute('select coupon from cases').fetchone()[0], 200)
        raw = self.main.execute('select data from profit_source').fetchone()[0]
        self.assertEqual(json.loads(raw)['returnCouponAmount'], 200)
        with self.assertRaises(ValueError):
            self.collect([dict(self.row, returnCouponAmount=0)])
        self.collect([missing])
        self.assertNotIn(str(self.day), ledger.verified_days(self.db,5,'refunds'))
        self.collect([self.row])
        self.assertIn(str(self.day), ledger.verified_days(self.db,5,'refunds'))

    def test_rejected_change_blocks_coverage_and_cache(self):
        self.collect([self.row])
        with self.assertRaises(ValueError):
            self.collect([dict(self.row, refundAmount=600)])
        self.assertNotIn(str(self.day), ledger.verified_days(self.db,5,'refunds'))
        self.assertEqual(self.main.execute('select cents from p_ref').fetchone()[0],700)
        self.db.execute('create table ad_flow(mid,day,category,amount,fund)')
        d = str(self.day)
        cache = dict(mid=5, since=d, through=d, stamp=ledger.stamp(), bills={}, refund_days=[d])
        result = ledger.enrich(cache,self.root,5)
        self.assertNotIn(d,result['refund_days'])
        self.assertIn(d,result['refund_application_gaps'])
        self.assertIn('a',result['pending_refund_orders'])

    def test_legacy_sales(self):
        profit_import.save_orders([order('a',income='12')], A,A,5)
        with self.assertRaisesRegex(ValueError,'0.50'):
            profit_import.save_orders([order('a',income='12.50')], A,A,5)
        self.assertEqual(self.main.execute('select income from p_sale').fetchone()[0],1200)

    def test_historical_recheck_rolls_back_after_main_failure(self):
        old = self.day-dt.timedelta(days=100)
        pending = dict(self.row, createdAt=midnight(old), afterSalesTitle='处理中', closeTime=None)
        collector.save_window(5,{'r':pending},old,old)
        self.main.execute("""create trigger stop before insert on p_ref
                            when new.day is not null begin select raise(abort,'test'); end""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.collect([], [dict(self.row,createdAt=midnight(old))])
        self.assertIsNone(self.db.execute('select day from cases').fetchone()[0])
        self.assertIsNone(self.main.execute('select day from p_ref').fetchone()[0])
        self.main.execute('drop trigger stop')
        self.collect([], [dict(self.row,createdAt=midnight(old))])
        self.assertEqual(self.db.execute('select day from cases').fetchone()[0],str(self.day))

    def test_payment_column_optional_and_order_components(self):
        import payment_evidence
        def save(r):
            profit_import.save_orders([r],A,A,5,folder=self.root)
        original = order('a',income='12')
        save(original)
        payment_evidence.save(self.root,5,[original],A,A)
        changed = order('a',income='12.50')
        for with_time in (True,False):
            if not with_time:
                changed.pop('支付时间')
            with self.assertRaisesRegex(ValueError,'0.50'):
                save(changed)
            self.assertNotIn(A,ledger.verified_days(self.db,5,'orders'))
            self.assertEqual(self.main.execute('select income from p_sale').fetchone()[0],1200)
            self.assertEqual(self.db.execute('select received from parts').fetchone()[0],1200)
            self.assertEqual(self.db.execute('select income from payment_orders').fetchone()[0],1200)
        with self.assertRaises(ValueError):
            save(order('a',income='12',buyer='9.50'))
        save(original)
        self.assertIn(A,ledger.verified_days(self.db,5,'orders'))

    def test_interrupted_writer_does_not_publish_either_ledger(self):
        import subprocess
        # Exit after both writes, without Python unwinding the transaction.
        code = """
import os,sys
from pathlib import Path
import profit_store,snapshot_guard
folder=Path(sys.argv[1])
profit_store.DB=folder/'pdd.db'
with snapshot_guard.paired(folder,5) as db:
    db.execute("insert into p_ref(mid,ref) values(5,'interrupt')")
    db.execute("insert into evidence.cases(mid,ref) values(5,'interrupt')")
    os._exit(42)
"""
        process = subprocess.run([sys.executable,'-B','-c',code,str(self.root)],
                                 cwd=Path(__file__).resolve().parents[1]/'work',timeout=30)
        self.assertEqual(process.returncode,42)
        self.assertFalse(self.main.execute('select * from p_ref').fetchall())
        self.assertFalse(self.db.execute('select * from cases').fetchall())
        self.collect([self.row])
        self.assertEqual(self.db.execute('select count(*) from cases').fetchone()[0],1)

    def test_multiple_conflicts_shop_and_day_boundaries(self):
        earlier = self.day-dt.timedelta(days=2)
        other = dict(self.row, id='s', orderSn='b', createdAt=midnight(earlier),closeTime=midnight(earlier))
        self.collect([self.row,other])
        with self.assertRaises(ValueError):
            self.collect([dict(self.row,refundAmount=600),dict(other,returnCouponAmount=0)])
        import snapshot_guard
        self.assertEqual(snapshot_guard.pending(self.db,5,'refunds'),
                         {str(self.day):{'a'},str(earlier):{'b'}})
        self.assertEqual(snapshot_guard.pending(self.db,6,'refunds'),{})
        self.collect([self.row,other])
        self.assertFalse(snapshot_guard.pending(self.db,5,'refunds'))
