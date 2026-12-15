"""Completed claims are independent of the merchant's eventual charge."""
import datetime as dt
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import merchant_console
import profit_store
import test_refund_profit
import traffic


class DailyRefundEvidence(unittest.TestCase):
    def setUp(self):
        f=self.f=test_refund_profit.RefundProfit()
        self.addCleanup(f.doCleanups)
        f.setUp()
        traffic.init(f.ledger)

    def inspect(self,day):
        f=self.f
        data=profit_store.data(f.root,1)
        summary,_,_=merchant_console.build(f.root,1,'合成店铺')
        self.view=next(r for r in summary['days'] if r['day']==day)
        return (data['incremental']['days'][day],data['selected'][day],
                next(r for r in data['reconciliation'] if r['day']==day),self.view)

    def test_no_receipt_or_charge_preserves_customer_total_without_inventing_a_gap(self):
        f=self.f
        f.case('unposted',f.b,700)
        f.report(f.b,700,1)
        f.results()
        with f.ledger:
            f.ledger.execute("insert into bills values(2,'other',?,'a',700,'交易收入','','','{}')",(f.a,))
        for row in self.inspect(f.b):
            self.assertIsNone(row['refund'])
            self.assertIsNone(row['profit'])
            self.assertTrue(any('未见原单回款' in g for g in row['gaps']),row['gaps'])
            self.assertFalse(any('退款日报与明细相差' in g for g in row['gaps']))
        self.assertEqual((self.view['success'],self.view['detailRefund']),(700,700))
        self.assertIsNone(self.view['debited'])
        f.bill('receipt',f.a,700,'交易收入','交易收入','交易收入-订单回款')
        f.results()
        for row in self.inspect(f.b):
            self.assertFalse(any('未见原单回款' in g for g in row['gaps']))
            self.assertIsNone(row['refund'])
        f.bill('charge',f.c,-700)
        f.results()
        for row in self.inspect(f.b):
            self.assertEqual((row['refund'],row['profit']),(700,-700))

    def test_partial_debit_is_neither_a_daily_total_nor_a_daily_difference(self):
        f=self.f
        f.case('matched',f.a,330,30)
        f.case('open',f.a,150,sn='b')
        f.report(f.a,450,2)
        f.bill('posted',f.b,-300)
        f.coupon('coupon',f.c,-30)
        f.results()
        for row in self.inspect(f.a):
            self.assertFalse(any('退款日报与明细相差' in g for g in row['gaps']),row['gaps'])
            self.assertIsNone(row['refund'])
            self.assertIsNone(row['profit'])
        self.assertEqual((self.view['success'],self.view['detailRefund'],self.view['debited']),(450,480,None))

    def test_real_principal_disagreement_is_still_reported(self):
        f=self.f
        f.case('matched',f.a,150)
        f.report(f.a,151,1)
        f.bill('posted',f.b,-150)
        f.results()
        for row in self.inspect(f.a):
            self.assertIn('退款日报与明细相差 ¥0.01',row['gaps'])
            self.assertIsNone(row['profit'])

    def test_unverified_coupon_split_is_not_a_disagreement(self):
        f=self.f
        f.case('unposted',f.a,330,30)
        f.report(f.a,300,1)
        f.results()
        for row in self.inspect(f.a):
            self.assertIsNone(row['refund'])
            self.assertFalse(any('退款日报与明细相差' in g for g in row['gaps']),row['gaps'])
        self.assertEqual((self.view['success'],self.view['detailRefund']),(300,330))

    def test_daily_success_without_any_claim_is_never_a_zero_charge(self):
        f=self.f
        f.report(f.b,700,1)
        f.results()
        for row in self.inspect(f.b):
            self.assertIsNone(row['refund'])
            self.assertIsNone(row['profit'])
        self.assertEqual(self.view['success'],700)
        self.assertIsNone(self.view['debited'])

    def test_failed_application_day_blocks_completion_until_reverified(self):
        f=self.f
        f.case('matched',f.b,150)
        with f.ledger:f.ledger.execute('update cases set opened=? where mid=1',(f.a,))
        f.report(f.b,150,1)
        f.bill('posted',f.c,-150)
        f.results()
        opened=dt.date.fromisoformat(f.a)
        ledger.failure(f.ledger,1,'refunds',opened,opened)
        for row in self.inspect(f.b):
            self.assertTrue(any('售后申请日' in g for g in row['gaps']),row['gaps'])
            self.assertIsNone(row['refund'])
            self.assertIsNone(row['profit'])
        self.assertIsNone(self.view['debited'])
        self.assertEqual((self.view['success'],self.view['detailRefund']),(150,150))
        with f.ledger:ledger.record(f.ledger,1,'refunds',{f.a:1})
        for row in self.inspect(f.b):
            self.assertEqual((row['refund'],row['profit']),(150,-150))

    def test_verified_cross_window_case_does_not_require_old_application_day(self):
        f=self.f
        f.case('matched',f.b,150)
        f.report(f.b,150,1)
        f.bill('posted',f.c,-150)
        f.results()
        old=str(dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=95))
        with f.ledger:
            f.ledger.execute('update cases set opened=? where mid=1',(old,))
            ledger.record(f.ledger,1,'refunds',{f.b:0})
        for row in self.inspect(f.b):
            self.assertEqual((row['refund'],row['profit']),(150,-150))


if __name__=='__main__':unittest.main()
