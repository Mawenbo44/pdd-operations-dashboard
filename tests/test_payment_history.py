"""Synthetic official order revisions cannot erase known fulfilment evidence."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import detail_store
import import_conflicts
import ledger_import
import payment_evidence
import test_ledger_integrity as integrity


class PaymentHistory(unittest.TestCase):
    def setUp(self):
        self.fixture = integrity.LedgerIntegrity()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        f = self.f = self.fixture.f
        self.order = {'订单号': 'a', '订单成交时间': f.a+' 09:01:00', '支付时间': f.a+' 09:00:00',
                      '订单状态': '未发货，退款成功', '用户实付金额(元)': '9.40', '平台优惠折扣(元)': '0.60',
                      '商品id': '1', '样式ID': '2', '商品规格': '蓝', '商品': '合成', '商品数量(件)': '1',
                      '商品总价(元)': '10', '商家实收金额(元)': '10', '发货时间': f.a+' 14:00:00'}
        detail_store.save_daily(f.db, 1, [dict(stateDate=f.a, payOrdrCnt=1, payOrdrAmt=10,
            payOrdrUsrCnt=1, payUvRto=0.1, sucRfOrdrAmt1d=0, sucRfOrdrCnt1d=0)])
        f.case('r', f.b, 940, 60)
        with f.ledger, f.db:
            f.ledger.execute("update cases set kind='未发货退款',spec='蓝'")
            f.db.execute("update p_ref set kind='未发货退款'")
        f.report(f.b, 940, 1)
        f.bill('p', f.b, -940)
        f.coupon('q', f.b, -60)

    def save(self, row, payments=True):
        ledger_import.order_snapshot(self.f.root, 1, [row], self.f.a, self.f.a, payments=payments)

    def test_one_report_has_one_timestamp_across_all_projections(self):
        from unittest.mock import patch
        import business_ledger as ledger
        import datetime as dt
        now=dt.datetime.now(ledger.TZ).replace(microsecond=0)-dt.timedelta(minutes=1)
        times=[(now+dt.timedelta(seconds=i)).isoformat() for i in range(55)]
        with patch.object(ledger,'stamp',side_effect=times):
            self.save(dict(self.order,**{'邮费(元)':'0.00','店铺优惠折扣(元)':'0.00'}))
        times={r[0] for r in self.f.ledger.execute("""select checked from parts union select checked from payment_orders
                union select checked from payment_terms union select checked from payment_days
                union select stamp from source_days where source in ('payments','orders') and day=?""",(self.f.a,))}
        self.assertEqual(times,{now.isoformat()})

    def test_later_report_cannot_erase_fulfilment_and_waive_original_cost(self):
        f = self.f
        self.save(self.order)
        self.assertFalse(self.fixture.read()[f.a]['profitConfirmed'])
        def history():
            return tuple(f.ledger.execute('select shipped,received,checked from payment_orders').fetchone())
        before = history()
        missing = dict(self.order)
        del missing['发货时间']
        for bad in (missing, dict(self.order, 发货时间=''), dict(self.order, 发货时间=f.b+' 15:00:00')):
            with self.assertRaises(ValueError):
                self.save(bad)
            self.assertEqual(history(), before)
            self.assertEqual(import_conflicts.pending_payments(f.ledger, 1), {'a'})
            self.fixture.shop.view()
            day = self.fixture.shop.days[f.a]
            self.assertFalse(day['profitConfirmed'])
            self.assertIsNone(day['cost'])
            self.assertIsNone(day['profit'])
        # A later complete export may add a new event and correct the status.
        delivered = dict(self.order, 订单状态='已发货，退款成功', 确认收货时间=f.a+' 18:00:00')
        self.save(delivered)
        self.assertFalse(import_conflicts.pending_payments(f.ledger, 1))
        self.assertIsNotNone(history()[1])
        # The order now proves dispatch, while the claim still explicitly
        # says pre-dispatch. A payment-only correction cannot clear both.
        rows=self.fixture.read()
        self.assertIsNone(rows[f.a]['cost'])
        self.assertIsNone(rows[f.a]['profit'])
        self.assertIsNone(rows[f.b]['profit'])
        with f.ledger,f.db:
            f.ledger.execute("update cases set kind='退款'")
            f.db.execute("update p_ref set kind='退款'")
        self.assertEqual(self.fixture.read()[f.a]['cost'], 500)
        with self.assertRaises(ValueError):
            payment_evidence.save(f.root, 1, [dict(delivered, 确认收货时间='')], f.a, f.a)
        self.assertIsNotNone(history()[1])

    def test_report_without_payment_columns_cannot_drop_its_shipment_evidence(self):
        row = dict(self.order)
        del row['支付时间']
        with self.assertRaises(ValueError):
            self.save(row, payments=False)
        self.assertEqual(import_conflicts.pending_payments(self.f.ledger, 1), {'a'})
        self.assertFalse(self.fixture.read()[self.f.a]['profitConfirmed'])
