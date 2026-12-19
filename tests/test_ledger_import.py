"""Offline checks for verified export replacement. No browser or real shop is needed."""
import datetime as dt
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import business_ledger as ledger
from incremental_profit import midnight
import order_evidence
import profit_collect
import profit_store
import refund_backfill
import test_payment_evidence as payments
import test_refund_profit as refunds


class RefundImport(unittest.TestCase):
    def setUp(self):
        self.f = refunds.RefundProfit()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        f = self.f
        self.day = dt.date.fromisoformat(f.b)
        self.row = dict(id='r', orderSn='a', afterSalesTitle='退款成功', afterSalesTypeName='退款',
                        createdAt=midnight(self.day), closeTime=midnight(self.day)+3600,
                        refundAmount=700, returnCouponAmount=200, goodsNumber=1)
        f.report(f.b, 700, 1)
        f.bill('bid', f.b, -700)
        with f.ledger:
            ledger.record(f.ledger, 1, 'bills', {f.a: 0, f.b: 1, f.c: 0})
            ledger.record(f.ledger, 1, 'orders', dict.fromkeys(f.days, 0))
        with f.db:
            f.db.execute("delete from p_loaded where kind='refunds'")
        for obj, name, value in (
                (profit_store, 'DB', f.root/'pdd.db'), (profit_collect, 'DATA', f.root),
                (profit_collect.CM, 'find_shop', Mock(return_value={'name': '合成店'})),
                (profit_collect, 'connect_shop', Mock(return_value=(Mock(), 1))),
                (profit_collect, 'resolve_mall_id', Mock(return_value=1))):
            patcher = patch.object(obj, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_pages(self, *pages):
        with patch.object(profit_collect, 'post', side_effect=pages):
            profit_collect.run()

    def collect(self, *rows):
        self.run_pages(dict(total=len(rows), list=rows))

    def financial(self):
        return profit_store.data(self.f.root, 1)['selected'][self.f.b]

    def assert_empty(self):
        for db, table in [(self.f.db, 'p_ref'), (self.f.ledger, 'cases')]:
            self.assertEqual(db.execute('select count(*) from '+table).fetchone()[0], 0)
        self.assertFalse(self.f.db.execute("select 1 from p_loaded where kind='refunds'").fetchone())
        self.assertFalse(ledger.verified_days(self.f.ledger, 1, 'refunds'))

    def test_coupon_cannot_be_erased_or_replaced_by_zero(self):
        self.collect(self.row)
        db = self.f.ledger
        saved = tuple(db.execute('select coupon,checked from cases').fetchone())
        self.assertIsNone(self.financial()['profit'])
        missing = dict(self.row)
        del missing['returnCouponAmount']
        for row in (missing, dict(self.row, returnCouponAmount=0)):
            with self.assertRaises(ValueError):
                self.collect(row)
            self.assertEqual(tuple(db.execute('select coupon,checked from cases').fetchone()), saved)
            self.assertIsNone(self.financial()['profit'])
        self.f.coupon('coupon', self.f.b, -200)
        with db:
            ledger.record(db, 1, 'bills', {self.f.b: 2})
        self.collect(self.row)
        day = self.financial()
        self.assertEqual((day['refund'], day['other'], day['profit']), (700, 200, -900))

    def test_pending_coupon_survives_missing_field_until_debit_arrives(self):
        self.collect(dict(self.row, afterSalesTitle='处理中', closeTime=None))
        missing = dict(self.row)
        del missing['returnCouponAmount']
        self.collect(dict(missing, afterSalesTitle='处理中', closeTime=None))
        self.collect(missing)
        saved = self.f.ledger.execute('select day,coupon from cases').fetchone()
        self.assertEqual(tuple(saved), (self.f.b, 200))
        payload = self.f.db.execute("select data from profit_source where id='r'").fetchone()[0]
        self.assertEqual(json.loads(payload)['returnCouponAmount'], 200)
        self.assertIsNone(self.financial()['profit'])
        self.f.coupon('coupon', self.f.b, -200)
        with self.f.ledger:
            ledger.record(self.f.ledger, 1, 'bills', {self.f.b: 2})
        self.collect(self.row)
        day = self.financial()
        self.assertEqual((day['refund'], day['other'], day['profit']), (700, 200, -900))

    def test_pending_coupon_explicit_change_requires_review(self):
        self.collect(dict(self.row, afterSalesTitle='处理中', closeTime=None))
        with self.assertRaises(ValueError):
            self.collect(dict(self.row, returnCouponAmount=0))
        self.assertEqual(tuple(self.f.ledger.execute('select day,coupon from cases').fetchone()), (None, 200))
        self.assertNotIn(self.f.b, ledger.verified_days(self.f.ledger, 1, 'refunds'))

        with self.assertRaises(ValueError):
            self.collect(dict(self.row, returnCouponAmount=None))
        self.assertNotIn(self.f.b, ledger.verified_days(self.f.ledger, 1, 'refunds'))
        self.collect(self.row)
        self.assertIn(self.f.b, ledger.verified_days(self.f.ledger, 1, 'refunds'))

    def test_interrupted_writer_does_not_publish_either_ledger(self):
        code = """
import os, sys
from pathlib import Path
import profit_store, ledger_import
folder = Path(sys.argv[1])
profit_store.DB = folder/'pdd.db'
with ledger_import.transaction(folder, 1) as db:
    db.execute("insert into p_ref(mid,ref) values(1,'interrupt')")
    db.execute("insert into evidence.cases(mid,ref) values(1,'interrupt')")
    os._exit(42)
"""
        process = subprocess.run([sys.executable, '-B', '-c', code, str(self.f.root)],
                                 cwd=Path(__file__).resolve().parents[1]/'work', timeout=30)
        self.assertEqual(process.returncode, 42)
        self.assert_empty()
        self.collect(self.row)
        self.assertEqual(self.f.ledger.execute('select count(*) from cases').fetchone()[0], 1)

    def test_invalid_dates_roll_back_and_correct_retry_succeeds(self):
        with self.assertRaises(ValueError):
            self.collect(dict(self.row, closeTime=midnight(self.day)-1))
        self.assert_empty()
        self.collect(self.row)
        self.collect(self.row)
        self.assertEqual(self.f.db.execute("select count(*) from p_ref").fetchone()[0], 1)
        self.assertEqual(self.f.ledger.execute("select count(*) from cases").fetchone()[0], 1)

    def test_write_failure_rolls_back_both_databases(self):
        db = self.f.ledger
        db.execute("""create trigger fail before insert on source_days
                    when NEW.source='refunds' begin select raise(abort,'failure'); end""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.collect(self.row)
        self.assert_empty()
        db.execute('drop trigger fail')
        self.collect(self.row)
        self.assertIn(self.f.b, ledger.verified_days(db, 1, 'refunds'))

    def test_rejected_amount_marks_day_without_invalidating_other_days(self):
        good = dict(self.row, returnCouponAmount=0)
        self.collect(good)
        self.assertEqual(self.financial()['profit'], -700)
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.collect(dict(good, refundAmount=600))
            self.assertEqual(self.f.db.execute('select cents from p_ref').fetchone()[0], 700)
            self.assertIsNone(self.financial()['profit'])
            days = ledger.verified_days(self.f.ledger, 1, 'refunds')
            self.assertNotIn(self.f.b, days)
            self.assertIn(self.f.a, days)
        self.collect(good)
        self.assertEqual(self.financial()['profit'], -700)

    def test_application_day_cannot_move_silently(self):
        self.collect(self.row)
        with self.assertRaises(ValueError):
            self.collect(dict(self.row, createdAt=midnight(self.day)-86400))
        self.assertEqual(self.f.ledger.execute('select opened from cases').fetchone()[0], self.f.b)
        verified = ledger.verified_days(self.f.ledger, 1, 'refunds')
        self.assertFalse({self.f.a, self.f.b} & verified.keys())

    def test_foreign_row_or_page_rejected_before_filtering(self):
        other = dict(self.row, mallId=2)
        with self.assertRaises(ValueError):
            self.run_pages(dict(total=2, list=[self.row]), dict(total=2, list=[dict(other, id='other')]))
        with self.assertRaises(ValueError):
            self.run_pages(dict(total=1, list=[self.row], mall_id=2))
        self.assert_empty()
        with self.assertRaises(ValueError):
            refund_backfill._save(self.f.root, 1, 'a', [other])
        self.assert_empty()
        self.collect(dict(self.row, mallId='1'))

    def test_wrong_refund_does_not_hide_another_newly_closed_case(self):
        good = dict(self.row, returnCouponAmount=0)
        stamp = midnight(dt.date.fromisoformat(self.f.c))
        other = dict(good, id='r2', orderSn='b', createdAt=stamp, closeTime=stamp+3600, refundAmount=450)
        self.collect(good, dict(other, afterSalesTitle='待处理', closeTime=None))
        with self.assertRaises(ValueError):
            self.collect(dict(good, refundAmount=600), other)
        self.assertEqual(self.f.db.execute("select cents from p_ref where ref='r2'").fetchone()[0], 450)
        self.assertEqual(self.f.ledger.execute("select day from cases where ref='r2'").fetchone()[0], self.f.c)
        self.assertIsNone(profit_store.data(self.f.root, 1)['selected'][self.f.c]['profit'])

    def test_incremental_refunds_require_shop_and_valid_dates(self):
        import incremental_collect
        cache = dict(mid=1, refunds={}, refund_days=[])
        for row in (dict(self.row, mallId=2), dict(self.row, closeTime=midnight(self.day)-1)):
            with patch.object(incremental_collect, 'merchant_pages', return_value={'r': row}), self.assertRaises(ValueError):
                incremental_collect.collect_refunds(None, cache, self.day, self.day)
            self.assertEqual(cache['refunds'], {})

    def test_legacy_quick_sync_checks_refunds_without_certifying_full_day(self):
        import quick_sync
        self.collect(self.row)
        with self.f.db:
            self.f.db.execute("update p_loaded set hi=? where kind='orders'", (self.f.b,))
        old = tuple(self.f.ledger.execute('select coupon, checked from cases').fetchone())
        pages = [dict(totalItemNum=0, pageItems=[]), dict(total=1, list=[dict(self.row, returnCouponAmount=None)])]
        with patch.object(quick_sync, 'connect_shop', return_value=(Mock(), 1)), \
                patch.object(quick_sync, 'post', side_effect=pages), patch.object(quick_sync, 'resolve_mall_id'), \
                self.assertRaisesRegex(ValueError, '已确认售后变化'):
            quick_sync.run()
        self.assertEqual(tuple(self.f.ledger.execute('select coupon, checked from cases').fetchone()), old)
        self.assertNotIn(self.f.b, ledger.verified_days(self.f.ledger, 1, 'refunds'))

    def test_follow_up_rollback_keeps_pending_case(self):
        old = self.day - dt.timedelta(days=95)
        pending = dict(self.row, createdAt=midnight(old), afterSalesTitle='待处理')
        order_evidence.cases(self.f.ledger, 1, {'r': pending}, old, old)
        self.f.db.execute("""create trigger stop before insert on p_ref
                           begin select raise(abort,'failure'); end""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.run_pages(dict(total=0, list=[]), dict(total=1, list=[dict(self.row, createdAt=midnight(old))]))
        self.assertIsNone(self.f.ledger.execute('select day from cases').fetchone()[0])
        self.assertFalse(self.f.db.execute('select 1 from p_ref').fetchone())


class OrderImport(unittest.TestCase):
    def setUp(self):
        self.f = payments.PaymentEvidence()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.folder = self.f.folder
        self.a, self.b = payments.A, payments.B

    def save(self, rows, include_payments=True):
        from ledger_import import order_snapshot
        order_snapshot(self.folder, 5, rows, self.a, self.b, payments=include_payments)

    def test_boundary_replay_keeps_the_deal_batch_even_when_payment_day_is_reloaded(self):
        import ledger_import
        import payment_evidence
        self.f.daily(self.a, 2, '24')
        rows=[dict(payments.order(sn,self.a,day,income='12'),
                   **{'商品总价(元)':'12','邮费(元)':'0','店铺优惠折扣(元)':'0'})
              for sn,day in [('today',self.a),('later',self.b)]]
        with patch.object(ledger,'stamp',return_value='2026-01-09T05:00:00+08:00'):
            self.save(rows)
        for day in (self.a,self.b):
            with patch.object(ledger,'stamp',return_value='2026-01-10T05:00:00+08:00'):
                ledger_import.order_snapshot(self.folder,5,rows,day,day,payments=True)
            with closing(ledger.connect(self.folder,True)) as db:
                tables={t[0] for t in db.execute("select name from sqlite_master where type='table'")}
                self.assertFalse(list(payment_evidence.mixed_export_rows(db,5,self.a,self.b,tables)))
                self.assertEqual(db.execute('select paid_n from payment_days where day=?',(self.a,)).fetchone()[0],2)
            self.assertTrue(all(x['verified'] for x in self.f.proof().values()))
        changed=dict(rows[0],**{'店铺优惠折扣(元)':'0.01'})
        with self.assertRaises(ValueError):
            ledger_import.order_snapshot(self.folder,5,[changed,rows[1]],self.b,self.b,payments=True)
        self.assertFalse(self.f.proof()[self.a]['verified'])
        ledger_import.order_snapshot(self.folder,5,rows,self.b,self.b,payments=True)
        self.assertFalse(self.f.proof()[self.a]['verified'])
        self.save(rows)
        self.assertTrue(self.f.proof()[self.a]['verified'])

    def test_pending_or_cancelled_order_cannot_be_a_sale(self):
        self.f.daily(self.a,1,'12')
        self.save([payments.order('x',deal=None,status='待成交')])
        for status in ('待付款','待成交','已取消','未成交，退款成功'):
            with self.subTest(status=status), self.assertRaisesRegex(ValueError,'冲突'):
                self.save([payments.order('x',status=status)])
        proof = self.f.proof()[self.a]
        self.assertEqual((proof['paidAmount'],proof['pending'],proof['dealOrders']),(1200,1,0))
        self.assertFalse(proof['verified'])
        self.save([payments.order('x',deal=self.b)])
        proof = self.f.proof()
        self.assertTrue(proof[self.a]['verified'] and proof[self.b]['verified'])
        self.assertEqual(proof[self.b]['priorPaid'],1)

    def test_legacy_conflicting_status_blocks_sales_and_deal_proof(self):
        self.f.daily(self.a,1,'12')
        self.save([payments.order('x')])
        with closing(ledger.connect(self.folder)) as db, closing(profit_store.connect()) as main:
            def compare():
                parts=db.execute('select * from parts where mid=5')
                return ledger.reconcile_sales(main,5,((r['sn'],r) for r in parts),{self.a})
            self.assertEqual(compare(),({self.a:(1,1300)},{}))
            for target,table in ((main,'p_sale'),(db,'parts')):
                with target:
                    target.execute(f"update {table} set status='待成交'")
                self.assertEqual(compare(),({},{self.a:{'x'}}))
                self.assertFalse(self.f.proof()[self.a]['verified'])
                with target:
                    target.execute(f"update {table} set status='已发货'")
            with db:
                db.execute("update payment_orders set status='待成交'")
        proof=self.f.proof()[self.a]
        self.assertTrue(proof['paymentVerified'])
        self.assertFalse(proof['dealVerified'])
        self.assertFalse(proof['verified'])
        self.assertIn('订单状态冲突',proof['reason'])

    def test_income_revision_keeps_all_original_values(self):
        import import_conflicts
        good = payments.order('x', income='12')
        self.save([good])
        for include in (True, False):
            modified = payments.order('x', income='12.50')
            if not include:
                del modified['支付时间']
            with self.assertRaises(ValueError):
                self.save([modified], include)
            with closing(ledger.connect(self.folder, True)) as db, closing(profit_store.connect()) as main:
                self.assertEqual(db.execute('select received from parts').fetchone()[0], 1200)
                self.assertEqual(main.execute('select income from p_sale').fetchone()[0], 1200)
                self.assertEqual(db.execute('select income from payment_orders').fetchone()[0], 1200)
                notes = {}
                conflicts = import_conflicts.read(db, 5, receipt_changes=notes)
                self.assertEqual(conflicts['orders'], {self.a: {'x'}})
                self.assertIn('0.50 元', notes[self.a, 'x'])
                self.assertNotIn(self.a, ledger.verified_days(db, 5, 'orders'))
                self.assertIn(self.b, ledger.verified_days(db, 5, 'orders'))
        self.save([good])
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertFalse(import_conflicts.read(db, 5)['orders'])
            self.assertIn(self.a, ledger.verified_days(db, 5, 'orders'))

    def test_without_payment_evidence_still_guards_realized_amount(self):
        row = payments.order('x', income='12')
        del row['支付时间']
        self.save([row], False)
        revised = dict(row, **{'商家实收金额(元)': '12.50'})
        with self.assertRaises(ValueError):
            self.save([revised], False)
        with self.assertRaises(ValueError):
            order_evidence.persist(self.folder, order_evidence.parts, 5, [revised], self.a, self.b)
        with self.assertRaises(ValueError):
            payments.profit_import.save_orders([revised], self.a, self.b, 5)
        with closing(profit_store.connect()) as db:
            self.assertEqual(db.execute('select income from p_sale').fetchone()[0], 1200)

    def test_mixed_multiline_isolates_date_and_preserves_each_line(self):
        first = payments.order('multi')
        second = dict(first, 商品规格='另一规格')
        valid = payments.order('ok', self.b, self.b)
        self.f.daily(self.b, 1, '12')
        for rows in ([first, second, valid], [second, first, valid], [first, valid]):
            with self.assertRaises(ValueError):
                self.save(rows)
            with closing(ledger.connect(self.folder, True)) as db, closing(profit_store.connect()) as main:
                self.assertEqual(db.execute("select count(*) from parts where sn='multi'").fetchone()[0], 2)
                self.assertEqual([tuple(r) for r in main.execute('select sn,income from p_sale')], [('ok', 1300)])
                self.assertEqual(set(ledger.verified_days(db, 5, 'orders')), {self.b})
                self.assertFalse(main.execute("select 1 from p_loaded where lo<=? and hi>=?", (self.a, self.a)).fetchone())
            self.assertTrue(self.f.proof()[self.b]['verified'])

    def test_late_payment_write_failure_rolls_back_sales(self):
        self.save([payments.order('a')])
        with closing(ledger.connect(self.folder)) as db:
            db.execute("""create trigger stop before insert on payment_days
                           begin select raise(abort,'failure'); end""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.save([payments.order('a'), payments.order('b')])
        with closing(ledger.connect(self.folder, True)) as db, closing(profit_store.connect()) as main:
            for conn, table in [(main,'p_sale'), (db,'parts'), (db,'payment_orders')]:
                self.assertFalse(conn.execute("select 1 from "+table+" where sn='b'").fetchone())

    def test_date_normalization_across_both_databases(self):
        row = payments.order('x')
        row['订单成交时间'] = self.a+'T17:01:00+00:00'
        row['支付时间'] = self.a+'T17:00:00+00:00'
        self.save([row])
        with closing(ledger.connect(self.folder, True)) as db, closing(profit_store.connect()) as main:
            self.assertEqual(db.execute('select day from parts').fetchone()[0], self.b)
            self.assertEqual(main.execute('select day from p_sale').fetchone()[0], self.b)
            self.assertEqual(db.execute('select deal_at from payment_orders').fetchone()[0][:10], self.b)

    def test_rolling_scope_checks_payment_not_merchant_receipt(self):
        from order_windows import outside_count
        row = payments.order('x', buyer='10', coupon='2', income='13')
        self.f.daily(self.a, 1, '13')
        with self.assertRaises(ValueError):
            outside_count(self.folder, 5, [row], self.a, self.b, 2)
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertNotIn(self.a, ledger.verified_days(db, 5, 'orders'))
        self.f.daily(self.a, 1, '12')
        self.assertTrue(outside_count(self.folder, 5, [row], self.a, self.b, 2))
        with closing(ledger.connect(self.folder, True)) as db, closing(profit_store.connect()) as main:
            self.assertIn(self.a, ledger.verified_days(db, 5, 'orders'))
            self.assertEqual(main.execute('select income from p_sale').fetchone()[0], 1300)

    def test_cross_day_payment_cannot_confirm_rolling_deal(self):
        from order_windows import outside_count
        self.f.daily(self.a, 1, '12')
        self.f.daily(self.b, 0, '0')
        row = payments.order('x', self.a, self.b, income='12')
        with self.assertRaises(ValueError):
            outside_count(self.folder, 5, [row], self.a, self.b, 2)
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertFalse(ledger.verified_days(db, 5, 'orders'))

    def test_missing_payment_column_cannot_clear_conflicting_payment(self):
        good = payments.order('x')
        self.f.daily(self.a, 1, '12')
        self.save([good])
        with self.assertRaises(ValueError):
            self.save([dict(good, 支付时间=self.a+' 09:40:00')])
        self.assertFalse(self.f.proof()[self.a]['verified'])
        weaker = dict(good)
        del weaker['支付时间']
        self.save([weaker], False)
        self.assertFalse(self.f.proof()[self.a]['verified'])
        self.save([good])
        self.assertTrue(self.f.proof()[self.a]['verified'])

    def test_rolling_rejection_freezes_old_profit_until_rechecked(self):
        from order_windows import outside_count
        good = payments.order('x')
        self.f.daily(self.a, 1, '12')
        self.save([good])
        for changed in (payments.order('x', income='12.50'), dict(good, 支付时间=self.a+' 09:40:00')):
            with self.assertRaises(ValueError):
                outside_count(self.folder, 5, [changed], self.a, self.b, 2)
            self.assertFalse(self.f.proof()[self.a]['verified'])
            self.save([good])
            self.assertTrue(self.f.proof()[self.a]['verified'])

    def test_new_line_cannot_poison_original_single_line_for_retry(self):
        good = payments.order('x')
        self.f.daily(self.a, 1, '12')
        self.save([good])
        with self.assertRaises(ValueError):
            self.save([good, dict(good, 商品规格='额外规格')])
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertEqual(db.execute('select count(*) from parts').fetchone()[0], 1)
        self.save([good])
        self.assertTrue(self.f.proof()[self.a]['verified'])

    def test_rolling_export_cannot_use_another_shops_daily_amount(self):
        from order_windows import outside_count
        self.f.daily(self.a, 1, '12')
        with closing(profit_store.connect()) as db, db:
            db.execute("update detail_daily set payload=json_set(payload,'$.mallId',6)")
        with self.assertRaises(ValueError):
            outside_count(self.folder, 5, [payments.order('x')], self.a, self.b, 2)
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertNotIn(self.a, ledger.verified_days(db, 5, 'orders'))

    def test_stale_export_cannot_certify_a_newer_window(self):
        from order_windows import outside_count
        rows = [payments.order('stale', '2025-09-01', '2025-09-01')]
        with self.assertRaises(ValueError):
            outside_count(self.folder, 5, rows, self.a, self.b, 1)
        with self.assertRaises(ValueError):
            self.save(rows)
        with closing(profit_store.connect()) as db:
            self.assertFalse(db.execute('select 1 from p_loaded').fetchone())
            self.assertFalse(db.execute('select 1 from p_sale').fetchone())
        # The actual rolling CSV includes both partial days for cross-day payments.
        self.save([payments.order('edge', self.b, '2026-01-09')])
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertEqual(set(ledger.verified_days(db, 5, 'orders')), {self.a, self.b})
