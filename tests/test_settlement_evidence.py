"""A lower platform metric is never an inferred coupon or a balancing entry."""
import copy
import csv
import io
from pathlib import Path
import sys
import unittest
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import merchant_console
import merchant_exports
import payment_reconciliation as payments
import reconciliation_rules
import test_payment_reconciliation as fixture


class SettlementTests(unittest.TestCase):
    def setUp(self):
        f=self.f=fixture.PaymentReconciliation()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.seed([(2,2),(0,0)])
        self.day=f.a
        merchant_exports.init(f.aux)
        with f.db,f.aux:
            f.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrAmt',2.27) where state_date=?",(f.a,))
            f.aux.execute('update parts set total=128,checked=(select checked from payment_orders o where o.sn=parts.sn)')
            f.aux.execute('insert into payment_terms select mid,sn,2,10,checked from payment_orders')
            for i,amounts in enumerate(((100,7,13),(100,20))):
                for j,v in enumerate(amounts):
                    kind,detail,note=(('优惠券结算','优惠券补贴','交易收入-优惠券结算') if j
                                      else ('交易收入','交易收入','交易收入-订单收入'))
                    f.aux.execute("insert into bills values(1,?,?,?,?,?,?,?,'{}')",
                                  (f'b{i}-{j}',f.b,f'case-0-{i}',v,kind,detail,note))
            ledger.record(f.aux,1,'bills',{f.a:0,f.b:5})
            ledger.record(f.aux,1,'ad_account',{f.a:0,f.b:0})
            f.aux.execute('insert into promotion_report values(1,?,0,?,?)',(f.a,ledger.stamp(),'proof'))

    def view(self):
        info,tables,_=merchant_console.build(self.f.root,1,'合成店铺')
        self.tables=tables
        return next(r for r in info['days'] if r['day']==self.day)

    def proof(self,cache=None):
        return payments.read_checked(self.f.root,1,self.f.aux,cache)[self.day]

    def test_two_credits_one_coupon_and_cross_day_postings(self):
        proof=self.proof()
        self.assertFalse(payments.matches(proof,2,227,2,240))
        self.assertFalse(proof['verified'])
        self.assertFalse(proof['paymentVerified'])
        self.assertTrue(payments.settled_matches(proof,2,227,2,240,self.day))
        self.assertFalse(payments.settled_matches(proof,2,227,2,240,self.f.b))
        for inputs in ((2,226,2,240),(2,227,2,239),(1,227,2,240),(2,227,1,240)):
            self.assertFalse(payments.accounting_matches(proof,*inputs,self.day))
        row=self.view()
        p=row['payment']
        self.assertEqual((row['gmv'],row['income'],row['profit']),(227,240,200))
        self.assertTrue(row['profitConfirmed'])
        self.assertEqual(row['accounting']['paymentBasis'],'settlement')
        self.assertEqual((p['amountDelta'],p['receiptDelta'],p['settledReceipts']['coupon']),(13,0,40))
        self.assertNotIn('remainingDelta',p)
        self.assertNotIn('marketingDiscount',p)
        for r in self.f.reports()[1:]:
            self.assertEqual((r[self.day]['income'],r[self.day]['profit']),(240,200))
        # The original remains unchanged when the source reads again.
        self.assertEqual(self.view()['payment'],p)

    def test_export_and_details_keep_original_amount_and_receipt_proof_separate(self):
        def fetch(view):
            return merchant_console.fetch(self.f.root,1,'合成店铺',view)
        view=fetch('returns')
        with zipfile.ZipFile(io.BytesIO(fetch('export'))) as z:
            def read(label):
                return csv.DictReader(io.StringIO(z.read(label+'.csv').decode('utf-8-sig')))
            fields=read('07 售后明细').fieldnames
            self.assertEqual(fields,[s.replace('¥','（元）') for s in view['fields']])
            self.assertEqual(fields[-1],'应收冲减（元）')
            for name in ('01 经营日报','26 支付与成交核对'):
                rows={r['日期']:r for r in read(name)}
                keys=('日报支付额（元）','按支付时间订单合计（元）','支付金额差额（元）','核对后差额（元）',
                      '逐单买家回款（元）','逐单券入账（元）','订单与回款差额（元）')
                self.assertEqual([rows[self.day][k] for k in keys],['2.27','2.40','0.13','','2.00','0.40','0.00'])
                self.assertEqual([rows[self.f.b][k] for k in keys[-3:]],['','',''])

    def test_payment_units_follow_verified_receipts_and_still_require_exact_goods(self):
        f=self.f
        def flow(sold):
            with f.aux:
                f.aux.execute("insert or replace into traffic values(1,?,'1',5,10,?,?)",
                              (self.day,sold,ledger.stamp()))
            row=self.view()
            item=next(v for v in self.tables['traffic']['rows'] if v[:2]==[self.day,'1'])
            return row,item

        with f.aux,f.db:
            f.aux.execute("update parts set qty=3 where sn='case-0-0'")
            f.db.execute("update p_sale set qty=3 where sn='case-0-0'")
        row,item=flow(4)
        self.assertEqual(item[4:],[4,4,0,4,0,'支付日一致'])
        self.assertNotIn('商品支付件数待核',row['audit'])
        self.assertEqual((row['payment']['verified'],row['payment']['amountDelta'],
                          row['payment']['receiptDelta']),(False,13,0))
        self.assertTrue(row['profitConfirmed'])
        changed,item=flow(3)
        self.assertEqual(item[7:],[4,1,'支付日件数不符'])
        self.assertIn('商品销量有差异',changed['audit'])
        self.assertEqual(changed['profit'],row['profit'])
        missing,item=flow(None)
        self.assertEqual(item[7:],[4,None,'平台支付件数待补'])
        self.assertIn('商品支付件数待核',missing['audit'])
        with f.aux:
            f.aux.execute("update bills set amount=amount-1 where bid='b0-0'")
        broken,item=flow(4)
        self.assertEqual(item[7:9],[None,None])
        self.assertFalse(broken['available']['paymentProof'])
        self.assertIsNone(broken['profit'])

    def test_recheck_all_components_before_certification(self):
        row=self.view()
        for k in ('orders','buyer','coupon','total','reported','goods','freight','discount','day','checked'):
            with self.subTest(k=k):
                changed=copy.deepcopy(row)
                receipt=changed['payment']['settledReceipts']
                receipt[k]=receipt[k]+1 if type(receipt[k]) is int else 'changed'
                reconciliation_rules.certify(changed,self.f.b)
                self.assertFalse(changed['profitConfirmed'])
                self.assertIsNone(changed['profit'])

    def test_stale_missing_or_swapped_proof_never_balances(self):
        db=self.f.aux
        for sql in (
            "update bills set amount=amount+case when bid='b0-0' then -1 else 1 end where kind='交易收入'",
            "update bills set amount=amount+case when bid='b0-0' then 1 else -1 end where bid in ('b0-0','b0-2')",
            "update bills set sn='unrelated' where bid='b1-1'",
            "update bills set mid=2 where bid='b0-0'",
            "update bills set amount=-amount where bid='b0-2'",
            "update bills set description='其他入账' where bid='b1-0'",
            "update source_days set status='failed' where source='bills'",
            "update source_days set n=n+1 where source='bills'",
            "delete from source_days where source='payments'",
            "delete from payment_terms where sn='case-0-0'",
            "update payment_terms set freight=NULL where sn='case-0-0'",
            "update payment_terms set checked='invalid'",
            "update parts set total=total+case when sn='case-0-0' then -1 else 1 end",
            "update parts set qty=0 where sn='case-0-1'",
            "update parts set status='已取消' where sn='case-0-1'",
            "update payment_orders set deal_at=null where sn='case-0-1'",
        ):
            with self.subTest(sql=sql):
                db.execute(sql)
                try:self.assertFalse(self.proof().get('settlementVerified'))
                finally:db.rollback()
        self.assertTrue(self.proof()['settlementVerified'])

    def test_incremental_conflict_and_sku_cost_still_block_profit(self):
        cache=dict(mid=1,bills={'b0-0':[self.f.b,'case-0-0',101,'交易收入','交易收入','交易收入-订单收入']})
        self.assertFalse(self.proof(cache).get('settlementVerified'))
        with self.f.db:self.f.db.execute('delete from p_cost')
        row=self.view()
        self.assertTrue(row['payment']['settlementVerified'])
        self.assertFalse(row['profitConfirmed'])
        self.assertIsNone(row['profit'])

    def test_disputed_report_outside_bounds_and_wrong_counts_stay_blocked(self):
        for field,value in (('payOrdrAmt',1.99),('payOrdrCnt',1),('payOrdrAmt',2.41)):
            with self.f.db:
                self.f.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrAmt',2.27,'$.payOrdrCnt',2,?,?) where state_date=?",('$.'+field,value,self.day))
            row=self.view()
            self.assertFalse(row['payment'].get('settlementVerified'))
            self.assertIsNone(row['profit'])
