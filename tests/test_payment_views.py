"""Merchant-facing payment/deal coverage and read-only Q&A. Synthetic shops only."""
import csv
import io
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import decisions
import merchant_console as desk
import operator_analysis as operating
import shop_assistant as ai
import test_payment_reconciliation as fixture


class PaymentViews(unittest.TestCase):
    def setUp(self):
        self.d='2026-11-20'
        self.trade=[self.d,600,6,5,.2,0,0,25,31,0,0,0,0,None]
        self.audit=[self.d,'核心核验通过',3]+[None]*8+['平台完整']
        self.raw=dict(verified=True,paymentVerified=True,dealVerified=True,paidOrders=6,
                      paidAmount=600,dealOrders=3,dealIncome=440,sameDay=2,laterDeals=1,
                      priorPaid=1,noDealRefunds=3,pending=0,other=0,missingPayment=0,
                      checked='2026-11-23T05:12:36+08:00',reason='测试')
        self.selected=dict(orders=3,income=440,cost=100,refund=0,spend=20,fee=15,other=0,
                           profit=305,gaps=[],paymentVerified=True,paymentProof=self.raw)

    def result(self,proof):
        day=desk.day_model({self.d:self.selected},{},self.trade,self.audit,[self.d,20,20,0,20,0],(3,440),proof)
        day['available']=dict(trade=True,paymentProof=day['payment']['verified'])
        return day

    def test_cross_day_groups_do_not_change_the_deal_ledger(self):
        row=self.result(self.raw)
        self.assertEqual((row['orders'],row['detailOrders'],row['income'],row['profit']),(6,3,440,305))
        self.assertTrue(decisions.verified_payment(row))
        self.assertEqual((self.selected['orders'],self.selected['refund']),(3,0))
        table=desk.payment_table([row])
        self.assertEqual(len(table['rows'][0]),len(table['fields']))
        self.assertEqual(table['rows'][0][2:11],[6,2,1,3,0,0,1,3,0])

    def test_count_match_without_amount_match_stays_pending(self):
        self.trade[2]=3
        bad=dict(self.raw,paidOrders=3,noDealRefunds=0,paidAmount=601)
        self.selected['paymentProof']=bad
        row=self.result(bad)
        self.assertFalse(row['payment']['verified'])
        self.assertIsNone(row['profit'])
        self.assertIsNone(row['beforeCost'])
        self.assertIsNone(row['payment']['noDealRefunds'])
        self.assertEqual(row['payment']['orderDelta'],0)
        self.assertEqual(row['payment']['amountDelta'],1)

    def test_amount_difference_is_diagnostic_not_a_coupon_attribution(self):
        proof=dict(self.raw,verified=False,paymentVerified=False,paidAmount=1203,reason='支付金额不符')
        row=self.result(proof)
        p=row['payment']
        self.assertEqual((p['reportedAmount'],p['paidAmount'],p['amountDelta'],p['orderDelta']),
                         (600,1203,603,0))
        self.assertIsNone(p['noDealRefunds'])
        self.assertEqual(row['income'],440)
        self.assertIsNone(row['profit'])
        calls=[]
        operating.payment_card(lambda *args,**kw:calls.append((args,kw)),{self.d:row},1)
        args,card=calls[0]
        self.assertIn('优惠券',args[2])
        self.assertIn('单数相符',card['evidence'])
        self.assertIn('明细减日报 +¥6.03',card['evidence'])
        self.assertIn('原因待核',card['evidence'])
        self.assertIn(19,ai.choose('日报支付额有差额，是什么原因？','standard')[1])
        facts=[dict(facts=[card])]
        self.assertFalse(ai.supported('[1] 差额来自平台优惠',facts,1))
        self.assertTrue(ai.supported('[1] 金额口径待核，建议逐笔核对优惠券。',facts,1))
        table=desk.payment_table([row])
        self.assertEqual(table['rows'][0][17:],[6,0,1203,603,None,None,None,None])
        self.assertEqual(self.result(dict(proof,paidAmount=0))['payment']['amountDelta'],-600)
        self.assertIsNone(self.result(dict(proof,paidAmount=None))['payment']['amountDelta'])
        self.assertIsNone(self.result(None)['payment']['orderDelta'])
        self.trade[1]=None
        self.assertIsNone(self.result(proof)['payment']['amountDelta'])

    def test_order_gap_does_not_imply_an_amount_gap(self):
        proof=dict(self.raw,verified=False,paidOrders=5,reason='支付订单数不符')
        p=self.result(proof)['payment']
        self.assertEqual((p['orderDelta'],p['amountDelta'],p['status']),(-1,0,'支付单数待核'))

    def test_only_verified_days_can_explain_differences(self):
        day=self.result(self.raw)
        pending=self.result(dict(self.raw,pending=1,other=1,verified=False,reason='状态待核'))
        self.assertIsNone(pending['profit'])
        self.assertIsNone(pending['payment']['sameDay'])
        self.assertEqual(pending['payment']['pending'],1)
        self.assertIsNone(self.result(dict(self.raw,checked='changed'))['profit'])
        self.assertIsNone(self.result(None)['payment']['pending'])
        calls=[]
        operating.payment_card(lambda *args,**kw:calls.append(kw),{self.d:day,'2026-11-21':pending},2)
        card=calls[0]
        self.assertEqual(card['status'],'待核')
        self.assertIn('1/2 天',card['sample'])
        self.assertIn('支付 6 单',card['fact'])
        self.assertIn('后续成团 1 单',card['fact'])
        self.assertIn('未成交退款 3 单',card['fact'])
        self.assertIn('待成交 1 单',card['evidence'])
        self.assertIn('状态未知 1 单',card['evidence'])

    def test_archive_and_assistant_match_the_verified_payment_card(self):
        shop=fixture.PaymentReconciliation()
        shop.setUp()
        self.addCleanup(shop.doCleanups)
        shop.seed([(6,3),(1,0)])
        window=(shop.a,shop.b)
        # The payment proof alone cannot close profit. Supply both official
        # zero-spend confirmations before checking the numeric profit card.
        pending=desk.fetch(shop.root,1,'演示','summary')
        unconfirmed=[r for r in pending['days'] if r['day'] in window]
        self.assertEqual(len(unconfirmed),2)
        self.assertTrue(all(r['profit'] is None and not r['profitConfirmed'] and
                            '推广账户' in r['profitPendingReason'] for r in unconfirmed))
        import business_ledger as ledger
        import merchant_exports
        merchant_exports.init(shop.aux)
        with shop.aux:
            ledger.record(shop.aux,1,'ad_account',dict.fromkeys(window,0))
            shop.aux.executemany('insert into promotion_report values(1,?,0,?,?)',
                                 [(d,ledger.stamp(),'proof') for d in window])
        summary=desk.fetch(shop.root,1,'演示','summary')
        days={r['day']:r for r in summary['days']}
        self.assertEqual([days[d]['profit'] for d in window],[300,0])
        self.assertTrue(all(days[d]['profitConfirmed'] and days[d]['accounting']['replay']=='verified' for d in window))
        report=desk.fetch(shop.root,1,'演示','decisions',window)
        current=report['totals']['current']
        self.assertEqual((current['orders'],current['detailOrders'],current['noDealRefunds']),(7,3,4))
        card=next(c for c in report['insights'] if c['id']==19)
        self.assertEqual(card['target'],'sales.payments')
        self.assertIn('未成交退款 4 单',card['fact'])
        archive=desk.fetch(shop.root,1,'演示','export')
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            csvname=next(k for k in z.namelist() if '支付与成交核对' in k)
            rows={r['日期']:r for r in csv.DictReader(io.StringIO(z.read(csvname).decode('utf-8-sig')))}
            self.assertEqual(rows[shop.a]['支付单数'],'6')
            self.assertEqual(rows[shop.b]['未成交退款'],'1')
            self.assertEqual(rows[shop.b]['订单实收（元）'],'0.00')
            self.assertEqual(rows[shop.a]['按支付时间订单合计（元）'],'7.20')
            self.assertEqual(rows[shop.a]['支付金额差额（元）'],'0.00')
            daily={r['日期']:r for r in csv.DictReader(io.StringIO(z.read('01 经营日报.csv').decode('utf-8-sig')))}
            for key in ('日报支付额（元）','按支付时间订单合计（元）','支付金额差额（元）','支付单数差额'):
                self.assertEqual(rows[shop.a][key],daily[shop.a][key])
        label='示例店'
        shop_data=dict(report,label=label,id='a'*32)
        body=dict(shops=[shop_data['id']],question='未成团退款有多少单？',mode='standard')
        with patch.object(decisions,'dashboard',return_value={'shops':[shop_data],'missing':[]}), \
             patch.object(ai,'capabilities',return_value={'standard':True}), \
             patch.object(ai,'call_provider',return_value='店铺1未成交退款 4 单[1]。') as provider:
            result=ai.respond(shop.root,'scope',body,None,authorize=lambda *_:True)
        sent=str(provider.call_args.args[2])
        self.assertIn('未成交退款 4 单',sent)
        self.assertNotIn('退款已核扣账',sent)
        self.assertEqual(result['kind'],'answer')
        self.assertIn('未成交退款 4 单',result['answer'])
        self.assertNotIn('退款已核扣账',result['answer'])
        self.assertEqual(result['sources'][0]['detailScene'],19)
        self.assertTrue(all(s['detailScene'] not in (11,20) for s in result['sources']))
