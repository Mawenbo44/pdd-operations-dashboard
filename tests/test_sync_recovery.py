"""Offline recovery and source isolation, with disposable per-shop ledgers."""
from contextlib import closing
import datetime as dt
import os
from pathlib import Path
import sqlite3
from struct import pack
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import account_manager as accounts
import business_ledger as ledger
import daily_sync
import job_history
import merchant_console
import merchant_exports
import morning_review
import operations_status
import order_evidence
import profit_store
import serve_dashboard as server
import shop_backup
import statement_sync
import test_payment_evidence as payment_fixture
import trade_proof
import traffic


class LocalStore(unittest.TestCase):
    key = 'a' * 32

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / self.key
        self.folder.mkdir()
        self.enterContext(patch.object(accounts, 'BASE', self.root))
        self.enterContext(patch.object(profit_store, 'DB', self.folder / 'pdd.db'))
        with closing(accounts.db()) as db, db:
            db.execute("insert into accounts values(?,'合成店',18800,19230,'ready','','5','primary')", (self.key,))
        with closing(profit_store.connect()) as db:
            db.executescript('create table detail_daily(mall_id); insert into detail_daily values(5);')
        with closing(ledger.connect(self.folder)) as db:
            order_evidence.init(db)
        self.destination = self.root / 'snapshots'

    def backup(self):
        return shop_backup.create(self.destination, base=self.root)

    def test_failed_login_preserves_both_books_but_excludes_unconfirmed_scan(self):
        accounts.bind_account(accounts.get(self.key), lambda *args: {'login_persisted': False})
        self.assertEqual(accounts.get(self.key)['status'], 'retry')
        other = self.root / ('b' * 32)
        other.mkdir()
        with closing(accounts.db()) as db, db:
            db.execute("insert into accounts values(?,'普通店',18801,19231,'ready','','6','primary')", (other.name,))
            db.execute("insert into accounts values(?,'待扫码',18802,19232,'retry','',null,'primary')", ('c'*32,))
        with closing(sqlite3.connect(other / 'pdd.db')) as db:
            db.executescript('create table sync_snapshot(mall_id); insert into sync_snapshot values(6);')
        with closing(ledger.connect(other)) as db, db:
            ledger.record(db, 6, 'orders', {'2026-01-08': 0})
        self.assertEqual(self.backup()['stores'], 2)
        archive = next(self.destination.glob('*.zip'))
        restored = self.root / 'copy'
        self.assertEqual(shop_backup.restore_copy(archive, restored), 2)
        for key, mid in ((self.key, 5), (other.name, 6)):
            with closing(shop_backup.database(restored / key / 'pdd.db')) as db:
                self.assertEqual(profit_store.shop(db), mid)
            self.assertTrue((restored / key / 'collection.db').is_file())
        self.assertFalse((restored / ('c' * 32)).exists())
        latest = (self.destination / 'latest.json').read_bytes()
        (self.folder / 'collection.db').rename(self.folder / 'missing.db')
        with self.assertRaisesRegex(ValueError, '缺少已绑定店铺账簿'):
            self.backup()
        self.assertEqual((self.destination / 'latest.json').read_bytes(), latest)

    def test_restore_requires_unambiguous_identity_before_publication(self):
        with closing(profit_store.connect()) as db:
            db.executescript('create table sync_snapshot(mall_id); insert into sync_snapshot values(6);')
            with self.assertRaises(ValueError):
                self.backup()
            db.executescript('delete from sync_snapshot; delete from detail_daily;')
            with self.assertRaises(ValueError):
                self.backup()
            self.assertFalse((self.destination / 'latest.json').exists())
            db.executescript('insert into sync_snapshot values(5); insert into detail_daily values(5);')
            self.assertTrue(self.backup()['verified'])
        accounts.update(self.key, 'binding', '')
        with self.assertRaisesRegex(ValueError, '绑定进行中'):
            self.backup()
        self.assertEqual(len(list(self.destination.glob('*.zip'))), 1)

    def test_legacy_complete_parts_do_not_hide_a_missing_or_conflicting_sale(self):
        today = dt.datetime.now(ledger.TZ).date()
        days = ledger.dates(today-dt.timedelta(days=89), today-dt.timedelta(days=1))
        day = days[-1]

        def due():
            return server.needs_order_refresh(self.folder, today)

        with closing(ledger.connect(self.folder)) as db, db:
            db.execute("""insert into parts(mid,sn,line,day,gid,sku,qty,received)
                          values(5,'s',1,?,'2','3',1,700)""", (day,))
            ledger.record(db, 5, 'orders', {d: int(d == day) for d in days})
        self.assertTrue(due())
        with closing(profit_store.connect()) as db:
            with db:
                db.execute("insert into p_loaded values(5,'orders',?,?,1)", (day,day))
            self.assertTrue(due())
            with db:
                db.execute("""insert into p_sale(mid,sn,line,day,goods_id,sku,qty,income)
                              values(5,'s','s',?,'2','3',1,700)""", (day,))
            self.assertFalse(due())
            with db:
                db.execute('update p_sale set qty=2')
            self.assertTrue(due())
            with db:
                db.execute('update p_sale set qty=1, income=701')
            self.assertTrue(due())
            with db:
                db.execute('update p_sale set income=700')
                db.execute('delete from p_loaded')
            self.assertTrue(due())

    def test_preparation_failure_and_stage_interrupt_finish_only_the_current_job(self):
        with (patch.dict(os.environ, PDD_ACCOUNT_DIR=str(self.folder), PDD_ACCOUNT_ID=self.key),
              patch.object(server, 'PRIMARY', False), patch.object(server, 'persist'),
              patch.object(server, 'state', {'revision':0, 'busy':True}),
              patch.object(server, 'needs_order_refresh', side_effect=sqlite3.OperationalError('busy'))):
            server.sync('repair')
            self.assertFalse(server.state['busy'] or server.state['ok'])
            rows = job_history.read(self.folder)['rows']
            self.assertEqual(rows[0][4], '准备失败')
            self.assertIsNotNone(rows[0][5])
            with patch.object(server, 'run_stage', side_effect=RuntimeError('interrupted')):
                server.sync(False)
            rows = job_history.read(self.folder)['rows']
            self.assertCountEqual([row[4] for row in rows], ['准备失败','中断','中断'])
            self.assertTrue(all(row[5] for row in rows))


class PaymentDate(unittest.TestCase):
    def test_paid_before_refund_or_next_day_deal_cannot_prove_zero(self):
        a, b = payment_fixture.A, payment_fixture.B
        for deal, state in (('', '未成交，退款成功'), (b, '已发货')):
            with self.subTest(state=state):
                f = payment_fixture.PaymentEvidence()
                f.setUp()
                try:
                    f.partial_day(rows=[payment_fixture.order('x', a, deal, state)])
                    self.assertTrue(morning_review.due(f.folder, 5, dt.date.fromisoformat(a))[0])
                    self.assertFalse(f.proof()[a]['verified'])
                    with closing(profit_store.connect()) as db:
                        proof = trade_proof.lookup(db, f.folder, 5)[a]
                        self.assertFalse(proof['complete'])
                        self.assertIsNone(proof['payload']['payOrdrAmt'])
                        self.assertEqual(proof['payload']['sucRfOrdrAmt1d'], 0)
                        with closing(ledger.connect(f.folder)) as aux:
                            for table in ('payment_days', 'payment_orders'):
                                with aux:
                                    aux.execute(f'update {table} set mid=6')
                                if table == 'payment_days':
                                    self.assertFalse(trade_proof.lookup(db, f.folder, 5)[a]['complete'])
                            self.assertTrue(trade_proof.lookup(db, f.folder, 5)[a]['complete'])
                            with aux:
                                aux.execute("insert into traffic values(5,?,'8',2,3,1,?)", (a,ledger.stamp()))
                            self.assertFalse(trade_proof.lookup(db, f.folder, 5)[a]['complete'])
                            with aux:
                                aux.execute("delete from traffic where gid='8'")
                                aux.execute('update payment_days set mid=5')
                            self.assertFalse(trade_proof.lookup(db, f.folder, 5)[a]['complete'])
                finally:
                    f.doCleanups()


class IndependentRetries(unittest.TestCase):
    def test_ambiguous_outcome_does_not_starve_other_stores_or_replay_writes(self):
        for sequence in (['busy', 'timeout', 'ok'], ['timeout', 'ok', 'busy'], ['ok', 'busy', TimeoutError()]):
            shops = [dict(id=k*32, status='ready') for k in 'abc']
            with (self.subTest(sequence=sequence), patch.object(accounts, 'listing', return_value=shops),
                  patch.object(daily_sync, 'refresh', side_effect=sequence+['ok']) as refresh,
                  patch.object(daily_sync, 'post_review'), patch('daily_sync.time.sleep')):
                self.assertEqual(daily_sync.main(['--full']), 1)
                calls = [call.args[0] for call in refresh.call_args_list]
                self.assertEqual(calls, [s['id'] for s in shops]+[shops[sequence.index('busy')]['id']])

    def test_late_product_is_retried_without_blocking_its_sibling(self):
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 9, 6, 45, tzinfo=tz)

        calls = []
        def product(cdp, shop, endpoint, payload, validate, *, mid):
            gid = payload['goodsId']
            delayed = gid == 1 and calls.count(1) < 2
            calls.append(gid)
            row = dict(statDate='2026-01-07' if delayed else '2026-01-08',
                       goodsUv=2, goodsPv=3, payOrdrGoodsQty=1,payOrdrAmtCent=158,payOrdrAmt='1.58',payOrdrCnt=1)
            return dict(dayGoodsDetailList=[row])

        def shop(cdp, mid, first, last, **kwargs):
            return [dict(statDate=d, uv=1, pv=2) for d in ledger.dates(first, last)]

        with (tempfile.TemporaryDirectory() as folder, patch.object(dt, 'datetime', Clock),
              patch('traffic._mall_rows', shop), patch('traffic.catalog', return_value=['1','2']),
              patch('traffic.peer_daily.save', return_value=0), patch('collect_details.resolve_mall_id'),
              patch('traffic.time.sleep'), patch('collect_details.post', product)):
            with closing(ledger.connect(folder)) as db:
                for state, goods in [('waiting', ['2']), ('waiting', ['2']), ('ok', ['1','2'])]:
                    traffic.collect(Path(folder), None, 5, retry=True)
                    status = db.execute("select status from source_state where source='product_traffic'").fetchone()
                    self.assertEqual(status[0], state)
                    self.assertEqual([r[0] for r in db.execute(
                        "select gid from traffic where gid<>'' and day='2026-01-08' order by gid")], goods)
                    self.assertEqual(db.execute("select uv from traffic where gid='1' and day='2026-01-07'").fetchone()[0],2)
                    self.assertEqual(db.execute("select amount_cent from product_payment where gid='1' and day='2026-01-07'").fetchone()[0],158)
            self.assertEqual(calls, [1, 2, 1, 1])
            with (patch('traffic.catalog', return_value=['3','4']),
                  patch('collect_details.post', return_value=dict(dayGoodsDetailList=[
                      dict(statDate='2026-01-07',mallId=6)])) as get_product):
                with self.assertRaisesRegex(ValueError, '店铺或商品不符'):
                    traffic.collect(Path(folder), None, 5, retry=True)
                self.assertEqual(get_product.call_count, 1)


def workbook(rows):
    """Minimal BIFF8 stream with real LABEL and NUMBER cells, read by xlrd."""
    def record(code, data=b''):
        return pack('<HH', code, len(data))+data
    def begin(kind):
        return record(0x809, pack('<HHHHII', 0x600, kind, 0x0dbb, 1997, 0, 6))
    def sheet(offset):
        return record(0x85, pack('<IBBBB', offset, 0, 0, 1, 0)+b'A')
    end = record(10)
    header = begin(5)+record(0x42, pack('<H', 1200))
    result = header+sheet(len(header)+len(sheet(0))+len(end))+end+begin(0x10)
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            cell = pack('<HHH', i, j, 0)
            if isinstance(value, str):
                result += record(0x204, cell+pack('<HB', len(value), 1)+value.encode('utf-16le'))
            else:
                result += record(0x203, cell+pack('<d', value))
    return result+end


class PromotionFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.day = dt.date(2025, 6, 1)
        self.path = self.folder/'daily.xls'
        with closing(sqlite3.connect(self.folder/'pdd.db')) as db:
            db.execute('create table detail_coverage(mall_id,kind,day,status,row_count,updated_at)')
        self.db = self.enterContext(closing(ledger.connect(self.folder)))
        merchant_exports.init(self.db)

    def save(self, count, total):
        header = '日期 花费(元) 交易额(元) 净交易额(元) 结算交易额(元) 成交笔数 净成交笔数 结算成交笔数 曝光量 点击量'.split()
        values = [9,16,12,10,2,1,1,40]
        self.path.write_bytes(workbook([header,[str(self.day),*values,count],['总计',*values,total]]))
        merchant_exports.save_promotion(self.db, 5, self.path, self.day, self.day)

    def state(self):
        report = dict(first=str(self.day),last=str(self.day),coverage={},stamps={})
        day = dict(day=str(self.day),adReport=900,adDelta=0,adAccount=900,profit=None)
        merchant_console.ad_tables(self.folder, 5, report, [day])
        report.update(days=[day],today='2025-06-02')
        health = operations_status.source_health(self.folder, 5, report)
        state = next(row[-1] for row in health['rows'] if row[0]=='推广效果')
        return day.get('adNet'), report['coverage']['ad_performance'], state

    def test_numeric_cells_and_bad_reimport_keep_last_verified_pair(self):
        self.save('8','8')
        self.assertEqual(self.state(), (1200,1,'已覆盖'))
        self.save(8.0,8.0)
        self.assertEqual(self.state(), (1200,1,'已覆盖'))
        old = tuple(self.db.execute('select * from promotion_report').fetchone())
        for value,total in ((1.5,1.5),('',''),(8,9),(-1,-1),('1,2','1,2')):
            with self.subTest(value=value):
                self.save(value,total)
                self.assertEqual(tuple(self.db.execute('select * from promotion_report').fetchone()), old)
                self.assertEqual(self.state(), (1200,1,'1 天效果待补，保留已核记录'))
        with patch.object(statement_sync, 'portal'), patch.object(statement_sync, 'fetch_promotion', return_value=1) as fetch:
            statement_sync.collect_reports(self.folder, None, 5, 1, self.day, self.day)
            self.assertEqual(fetch.call_count,1)
            self.save(8.0,8)
            statement_sync.collect_reports(self.folder, None, 5, 1, self.day, self.day)
            self.assertEqual(fetch.call_count,1)
            self.assertEqual(self.state(), (1200,1,'已覆盖'))

    def test_spend_with_no_usable_counts_does_not_fabricate_performance(self):
        self.save('','')
        self.assertEqual(self.db.execute('select amount from promotion_report').fetchone()[0],900)
        self.assertEqual(self.state()[:2], (None,0))
