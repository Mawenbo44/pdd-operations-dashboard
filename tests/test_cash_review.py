import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import cash_review as cash
import service_expenses as services
import tempfile
from contextlib import closing
import aftercare


class CashReview(unittest.TestCase):
    sale=['2026-12-04','a',None,None,1,1000,800,200,1000,'已收货','一致']

    def test_repayments(self):
        receipt=['2026-12-08','a',None,'订单回款',800]
        coupon=['2026-12-09','a',None,'优惠券补贴',200]
        def matched(*parts):
            return cash.subsidies([self.sale],parts)['rows'][0]
        self.assertEqual(matched(receipt,coupon)[5:],[800,200,1000,0,'2026-12-09','核对一致'])
        self.assertEqual(matched()[5:9],[None]*4)
        self.assertEqual(matched(receipt)[-1],'回款分项待核')
        different=matched(receipt[:-1]+[700],coupon[:-1]+[300])
        self.assertEqual(different[-1],'分项金额差异')
        self.assertEqual(different[8],100)
        missing=cash.subsidies([self.sale[:7]+[None]+self.sale[8:]],[receipt,coupon])['rows'][0]
        self.assertEqual(missing[-1],'订单字段待核')
        self.assertIsNone(missing[8])

    def test_sale_scope(self):
        self.assertFalse(cash.subsidies([self.sale[:9]+['已取消']],[])['rows'])
        self.assertFalse(cash.subsidies([[None]+self.sale[1:]],[])['rows'])
        duplicate=cash.subsidies([self.sale]*2,[])['rows']
        self.assertEqual(len(duplicate),1)
        self.assertEqual(duplicate[0][-1],'多行待核')
        zero=self.sale[:6]+[1000,0]+self.sale[8:]
        self.assertIsNone(cash.subsidies([zero],[])['rows'][0][6])
        self.assertEqual(cash.subsidies([zero],[['2026-12-06','a',None,'订单回款',1000]])['rows'][0][6],0)

    def test_review_scoped_to_unchanged_official_bill(self):
        with tempfile.TemporaryDirectory() as folder:
            values=['2026-12-05',None,-2000,'服务消费','服务消费','交易付款']
            with closing(services.connect(folder)) as db,db:
                db.execute('insert into bills values(1,?,?,?,?,?,?,?,?)',('x',*values,'{}'))
            body=dict(bid='x',action='post',revision=0,memo='服务发票',purpose='business',
                      signature=services.fingerprint(1,'x',values))
            for wrong in (dict(memo=''),dict(signature='old'),dict(purpose='unverified')):
                with self.assertRaises(ValueError):services.save(folder,1,dict(body,**wrong))
            with self.assertRaises(ValueError):services.save(folder,2,body)
            services.save(folder,1,body)
            self.assertFalse(aftercare.reviews(folder,1))
            with self.assertRaises(ValueError):services.save(folder,1,body)
            choices=services.decisions(folder,1)
            self.assertEqual(services.match(choices,1,'x',values),'business')
            self.assertIsNone(services.match(choices,1,'x',values[:-1]+['other']))
            self.assertFalse(services.decisions(folder,2))
            services.save(folder,1,dict(body,action='undo',revision=1))
            self.assertIsNone(services.match(services.decisions(folder,1),1,'x',values))

    def test_snapshot_completeness(self):
        d='2026-12-01'
        balances=[[d,str(i),'限制中' if i<5 else '未显示限制'] for i in range(1,7)]
        limits=[[d,'1','a',40,''],[d,'1','a',20,''],[d,'3','a',10,''],[d,'3','a',20,''],
                [d,'4','a',10,''],[d,'4','a',20,''],[d,'4','b',None,'']]
        result=cash.restriction_changes(balances[::-1],limits,{(d,'6')})['rows']
        self.assertEqual([x[2] for x in result],['首次观察','快照待核','金额变化','新增记录','快照待核','本次未见','本次未见'])
        self.assertEqual(result[2][4:],[60,30,d+' 1'])
        self.assertIsNone(result[-1][4])
        self.assertEqual(result[-1][-1],d+' 4')
