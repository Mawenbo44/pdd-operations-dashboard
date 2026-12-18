"""A single day contract for merchant views, decisions and exports."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import reconciliation_rules as rules


class DailyPolicy(unittest.TestCase):
    today='2025-01-03'

    def sample(self):
        return dict(day='2025-01-01',gmv=1280,income=1050,orders=2,reportedOrders=2,detailOrders=2,
            cost=500,fee=30,other=20,refund=180,debited=100,receivableRefund=80,reportedRefund=180,
            otherGross=45,extra=10,recovery=20,cashback=5,subsidy=10,spend=100,adReport=100,
            adAccount=100,adDelta=0,profit=220,gaps=[],estimated=False,
            available={k:True for k in ('trade','orders','dealEvidence','paymentProof','refunds','bills','ads','debits')},
            payment=dict(verified=True,reportedAmount=1280,reportedOrders=2,paidOrders=2,orderDelta=0,amountDelta=-30,
                         paidAmount=1250,marketingDiscount=30,remainingDelta=0,sameDay=1,laterDeals=1,
                         noDealRefunds=0,priorPaid=1,goodsTotal=1285,freight=10,multiDiscount=10,thresholdDiscount=5,
                         sameDayAmount=900,sameDayIncome=900,laterDealsAmount=350,noDealRefundAmount=0,priorPaidAmount=150))

    def check(self,row):
        rules.certify(row,self.today)
        return row['accounting']

    def test_confirmed_formula_and_independent_checks_round_trip(self):
        row=self.sample()
        info=self.check(row)
        self.assertTrue(row['profitConfirmed'])
        self.assertEqual((info['state'],info['paymentBasis'],info['stops']),('verified','discount',[]))
        self.assertIn('refund',rules.catalog()['domains'])
        prior=copy.deepcopy(row)
        self.check(row)
        self.assertEqual(row,prior)

    def test_no_rounding_tolerance_or_offsetting_between_independent_legs(self):
        for field in ('profit','spend','adReport','adAccount','fee','cost','other','income','debited',
                      'refund','receivableRefund','otherGross','extra','recovery','cashback','subsidy','gmv'):
            with self.subTest(field=field):
                row=self.sample()
                row[field]+=1
                info=self.check(row)
                self.assertFalse(row['profitConfirmed'])
                self.assertIsNone(row['profit'])
                self.assertEqual(info['stops'][0]['kind'],'conflict')
                self.assertTrue(row['profitPendingReason'])
        for field in ('sameDay','sameDayIncome','laterDealsAmount','priorPaidAmount','freight','reportedAmount','orderDelta',
                      'amountDelta','paidAmount','remainingDelta','marketingDiscount','multiDiscount'):
            with self.subTest(field=field):
                row=self.sample()
                row['payment'][field]+=1
                self.assertEqual(self.check(row)['stops'][0]['domain'],'payment')
                self.assertIsNone(row['profit'])

    def test_merchant_inputs_and_automatic_recovery_are_not_merged(self):
        row=self.sample()
        row.update(cost=None,profit=None,gaps=['SKU 成本或件数待核','支付与成交凭据待核','回收价值与额外成本待核'])
        row['payment'].update(verified=False,discountPending=13,reason='有 13 笔优惠待逐单核对')
        row['available'].update(paymentProof=False,orders=False)
        stops=self.check(row)['stops']
        self.assertEqual({(s['kind'],s['domain']) for s in stops},
                         {('collect','payment'),('owner','cost'),('owner','care')})
        self.assertIn('13',row['profitPendingReason'])

    def test_verification_cannot_be_bypassed_by_a_stale_availability_flag(self):
        row=self.sample()
        row['available']['paymentProof']=False
        self.assertEqual(self.check(row)['stops'][0]['domain'],'payment')
        self.assertIsNone(row['profit'])

    def test_same_day_estimate_and_pending_settlement_are_distinct(self):
        row=self.sample()
        row['day']=self.today
        self.assertEqual(self.check(row)['state'],'open')
        self.assertFalse(row['profitConfirmed'])
        row=self.sample()
        row['available']['ads']=False
        row.update(profit=None,adStatus='推广账户等待定时复核',adAccount=None,adDelta=None)
        self.assertEqual(self.check(row)['stops'][0]['kind'],'platform')

    def test_zero_cost_and_loss_are_valid_and_a_bool_is_never_money(self):
        row=self.sample()
        row.update(cost=0,profit=720)
        self.assertEqual(self.check(row)['state'],'verified')
        row=self.sample()
        row.update(cost=1000,profit=-280)
        self.assertEqual(self.check(row)['state'],'verified')
        row=self.sample()
        row.update(cost=True,profit=719)
        self.assertEqual(self.check(row)['state'],'blocked')
