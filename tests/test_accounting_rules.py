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

    def test_payment_progress_checks_its_own_evidence_even_if_profit_already_has_a_cost_gap(self):
        row=self.sample()
        row.update(profit=None,cost=None,gaps=['SKU 成本或件数待核'])
        self.assertEqual(self.check(row)['paymentBasis'],'discount')
        row['payment']['paidAmount']+=1
        self.assertEqual(self.check(row)['paymentBasis'],'unverified')
        self.assertFalse(row['profitConfirmed'])

    def test_supplement_rate_is_not_an_ordinary_missing_cost(self):
        from profit_calc import SUPPLEMENT_COST_GAP
        for gaps in ([SUPPLEMENT_COST_GAP],[SUPPLEMENT_COST_GAP,'2 件缺成本']):
            row=self.sample()
            row.update(cost=None,profit=None,beforeCost=720,gaps=gaps,missingCostOrders=len(gaps))
            info=self.check(row)
            self.assertIn('补差价',info['reference'])
            self.assertNotIn('仅缺',info['reference'])
            self.assertIn('¥7.20',info['reference'])
            self.assertFalse(row['profitConfirmed'])

    def test_balance_only_when_every_non_cost_input_is_proved(self):
        sample=self.sample()
        sample.update(cost=None,profit=None,beforeCost=720,gaps=['2 件缺成本'],missingCostOrders=1)
        row=copy.deepcopy(sample)
        info=self.check(row)
        self.assertIn('仅缺 1 单',info['reference'])
        self.assertIn('扣商品成本前余额 ¥7.20',info['reference'])
        self.assertFalse(row['profitConfirmed'])
        self.assertIsNone(row['profit'])
        for field in ('beforeCost','fee','extra','subsidy','other','income','reportedRefund','adReport',
                      'detailOrders','gmv','adAccount','spend','debited','receivableRefund'):
            row=copy.deepcopy(sample)
            row[field]+=1
            with self.subTest(field=field):self.assertNotIn('reference',self.check(row))
        for field in ('trade','orders','refunds','debits','bills','ads','paymentProof'):
            row=copy.deepcopy(sample)
            row['available'][field]=False
            with self.subTest(field=field):self.assertNotIn('reference',self.check(row))
        row=copy.deepcopy(sample)
        row.update(fee=755,beforeCost=-5)
        self.assertIn('-¥0.05',self.check(row)['reference'])
        row['gaps'].append('回收价值与额外成本待核')
        self.assertNotIn('reference',self.check(row))

    def test_compare_both_ad_sources_without_picking_a_profit_or_tolerance(self):
        for delta,word in ((1,'多'),(-1,'少'),(123,'多'),(-100,'少')):
            row=self.sample()
            row.update(profit=None,gaps=['推广支出差异'],adAccount=100+delta,adDelta=delta)
            row['available']['ads']=False
            info=self.check(row)
            self.assertFalse(row['profitConfirmed'])
            self.assertIsNone(row['profit'])
            self.assertIn('分天报表 ¥1.00',info['reference'])
            self.assertIn('账户'+word,info['reference'])
            if abs(delta)==1:self.assertIn('¥0.01',info['reference'])
            row['adDelta']*=-1
            self.assertNotIn('reference',self.check(row))
            row['adAccount']=None
            self.assertNotIn('reference',self.check(row))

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
