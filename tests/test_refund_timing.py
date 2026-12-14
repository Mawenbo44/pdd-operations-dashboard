"""No netting between unrelated refund cases, shops or posting dates."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import merchant_console as mc
from refund_links import posting_dates,reconcile


class RefundTiming(unittest.TestCase):
    def setUp(self):
        self.a,self.b,self.c='2026-01-31','2026-02-01','2026-02-02'
        self.closed={self.a,self.b,self.c}
        self.case=dict(mid=1,ref='ref',sn='order',day=self.a,status='退款成功',amount=940,coupon=0)
        self.debit=dict(mid=1,sn='order',bid='bill',day=self.b,kind='退款',detail='退款',amount=-940)
        self.voucher=dict(self.debit,kind='优惠券结算',detail='退款退优惠券',day=self.c,bid='coupon',amount=-60)

    def build(self,cases,bills):
        return posting_dates(cases,bills,reconcile(cases,bills,self.closed),self.closed)

    def test_separate_principal_coupon_and_compensation(self):
        shipping=dict(self.debit,bid='s',amount=-260,description='售后费用-运费补偿')
        t=self.build([self.case],[self.debit,self.voucher,shipping])
        self.assertEqual(t[self.a][0],[940,60,0,0])
        self.assertEqual(t[self.b][0],[0,0,940,0])
        self.assertEqual(t[self.c][0],[0,0,0,60])
        self.assertEqual(t[self.a][1],t[self.b][1]+t[self.c][1])
        self.assertEqual(t[self.b][1],[dict(completed=self.a,posted=self.b,principal=940,
                       coupon=0,principalCount=1,couponCount=0)])
        self.assertEqual(t[self.c][1][0]['couponCount'],1)
        self.assertNotIn('order',str(t))

    def test_aggregate_dates_without_multiplying_same_day(self):
        other=dict(self.case,ref='ref2',sn='order2')
        third=dict(self.case,ref='ref3',sn='order3',day=self.b)
        t=self.build([self.case,other,third],[self.debit,dict(self.debit,sn='order2',bid='b2'),
                                                    dict(self.debit,sn='order3',bid='b3')])
        self.assertEqual(t[self.b][0],[940,0,2820,0])
        self.assertEqual(len(t[self.b][1]),1)
        self.assertEqual(t[self.b][1][0]['principalCount'],2)
        self.assertEqual(t[self.b][1][0]['principal'],1880)
        self.assertEqual(t[self.c],([0,0,0,0],[]))

    def test_unmapped_duplicate_and_wrong_mall(self):
        for bills in ([self.debit,self.debit],[dict(self.debit,sn='missing')],[dict(self.debit,amount=-939)]):
            result=self.build([self.case],bills)
            self.assertNotIn(self.a,result)
            self.assertNotIn(self.b,result)
        with self.assertRaises(ValueError):
            self.build([self.case],[dict(self.debit,mid=2)])
        self.closed.remove(self.b)
        self.assertNotIn(self.a,self.build([self.case],[self.debit]))

    def test_neither_uncertain_day_nor_conflicting_snapshot_is_explained(self):
        proof=self.build([self.case],[self.debit])[self.b]
        av=dict(bills=True,refunds=True,debits=True)
        row=dict(available=av,debited=0,refundCoupon=0,cashRefund=940,cashRefundCoupon=0)
        self.assertEqual(len(mc.refund_timing(row,proof)),1)
        for change in [dict(cashRefund=941),dict(cashRefundCoupon=None),dict(refundPending=1),
                       dict(available=dict(av,unmatchedRefundPosting=True)),dict(refundUnallocated=1),
                       dict(available=dict(av,debits=False)),dict(unallocatedCouponCases=1)]:
            self.assertIsNone(mc.refund_timing(dict(row,**change),proof))
