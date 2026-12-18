import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
from reconciliation_review import details,money,payments_to_cash,NO_DEAL_REFUND
from operations_status import backlog


class DailyReconciliation(unittest.TestCase):
    def setUp(self):
        self.d='2026-06-02'
        self.t='2026-06-03'
        self.day=dict(day=self.d,available=dict(dealEvidence=True,bills=True,ads=True,refunds=True,debits=True),
                      payment=dict(verified=True))
        self.tables={}

    def rows(self):
        out=details([self.day,dict(day=self.t)],self.tables,self.t,{self.d:'分商品证据。'})
        self.assertEqual(out['fields'],['日期','类别','状态','核对依据','金额/笔数','处理建议'])
        for r in out['rows']:
            self.assertEqual(6,len(r))
            self.assertTrue(all(type(c) is str for c in r))
            self.assertNotIn('PRIVATE',str(r))
        return out['rows']

    def test_amount_delta_is_diagnostic(self):
        self.assertEqual([],self.rows())
        self.day['payment']=dict(verified=False,amountDelta=-1,orderDelta=0,paidOrders=10,reportedOrders=10,
                                 paidAmount=12344,reportedAmount=12345)
        row,=self.rows()
        self.assertIn('分商品证据',row[3])
        self.assertIn('−¥0.01',row[4])
        self.assertEqual('待核',money(None))
        self.assertEqual('¥0.00',money(0))

    def test_matched_posting_only_once(self):
        movement=dict(completed='2026-06-01',posted=self.d,principal=105,coupon=10)
        self.day['refundTiming']=[movement]
        self.assertEqual('跨日扣款',self.rows()[0][1])
        self.day['day']=movement['completed']
        self.assertEqual([],self.rows())

    def test_pending_unpaid_and_unknown_cash(self):
        self.day['available']['debits']=False
        self.day.update(reportedRefund=200,detailRefund=200)
        record=[None]*23
        record[2]='PRIVATE'
        record[10]='退款成功'
        record[16]=self.d
        self.tables['returns']=dict(rows=[record])
        self.tables['pending']=dict(rows=[[self.d,'PRIVATE',800,None,None,'已发货',None,None,None,200,None,'部分退款，回款及扣账均待核']])
        r,next_row=self.rows()
        self.assertIn('未见回款',r[3])
        self.assertEqual('实际承担待核',r[4])
        self.assertIn('原单实收',next_row[4])
        self.assertEqual('待核',next_row[2])

    def test_included_coupon_is_only_explained_for_its_verified_case(self):
        record=[None]*25
        record[5:8]=[205,200,5]
        record[10]='退款成功'
        record[16]=self.d
        record[20]='PRIVATE'
        record[-1]='售后金额含退券'
        separate=list(record)
        separate[5]=200
        separate[-1]='本金一致，另扣退券'
        self.tables['returns']=dict(rows=[record,separate])
        explained,=self.rows()
        self.assertEqual(['退券','已解释'],explained[1:3])
        self.assertEqual('原值含券 ¥0.05',explained[4])
        record[20]=None
        self.assertNotIn('已解释',[r[2] for r in self.rows()])

    def test_received_or_long_overdue_are_not_ordinary_unposted(self):
        entry=[self.d,'PRIVATE',800,None,None,'待发货',None,None,None,None,None,'截至昨日未见入账']
        self.tables['pending']=dict(rows=[entry])
        self.assertEqual('待结算',self.rows()[0][2])
        entry[6]='已收货'
        self.assertEqual('待核',self.rows()[0][2])
        entry[6]='已发货，待收货'
        self.t='2026-06-17'
        self.assertEqual('待核',self.rows()[0][2])

    def test_matching_live_postings_are_not_overdue(self):
        row=[self.d,'PRIVATE',800,800,None,'已收货','已收货',None,'一致',None,None,'当日回款分项相符，等待日终结算']
        self.tables['pending']=dict(rows=[row])
        self.assertEqual('待结算',self.rows()[0][2])
        row[-1]='回款凭据待核，入账日账单未结或不完整'
        self.assertEqual('待核',self.rows()[0][2])

    def test_unclosed_bill_cannot_be_receivable(self):
        row=[self.d,'PRIVATE',800,100,None,'已收货',None,None,None,None,None,'回款凭据待核，入账日账单未结或不完整']
        header,aging=backlog(dict(rows=[row]),self.t)
        self.assertIsNone(header['income'])
        self.assertIsNone(aging['rows'][0][7])

    def test_managed_is_not_a_product_cost(self):
        self.day.update(unassigned=150,adStatus='部分费用未分商品')
        self.assertEqual('待核',self.rows()[0][2])
        self.tables['adproducts']=dict(rows=[[self.d,'PRIVATE','name','全店托管',None]])
        self.assertEqual('已解释',self.rows()[0][2])

    def test_separate_buyer_and_coupon_without_balancing_entry(self):
        targets={self.d:dict(paidOrders=2,paidAmount=2000,amountDelta=100)}
        data=[('a',self.d,self.d,'已收货',900,100,1000),('b',self.d,None,NO_DEAL_REFUND,900,100,1000)]
        entries=[[self.d,'a',self.d,k,amount,'id',1000,1000,0,'一致'] for k,amount in
                 [('订单回款',900),('优惠券补贴',100)]]
        text=payments_to_cash(targets,data,entries)[self.d]
        self.assertIn('1 笔成交',text)
        self.assertIn('尚无逐笔日报依据',text)
        entries[0][4]+=1
        entries[1][4]-=1
        self.assertIn('1 笔回款或状态待核',payments_to_cash(targets,data,entries)[self.d])
        self.assertEqual({},payments_to_cash(targets,data[:1],entries))
