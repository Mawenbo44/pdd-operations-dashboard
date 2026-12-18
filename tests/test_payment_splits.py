"""Payment, deal and refund dates must continue to reconcile under merchant discounts."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import discount_evidence as discounts
import incremental_profit
import merchant_console
import payment_evidence
import payment_reconciliation
import test_payment_reconciliation as fixtures


class PaymentSplits(unittest.TestCase):
    def setUp(self):
        f=self.f=fixtures.PaymentReconciliation()
        self.addCleanup(f.doCleanups)
        f.setUp()
        a,b=self.a,self.b=f.a,f.b
        f.seed([(3,1),(1,1)],cross=True)
        # First order closes immediately, the second tomorrow, the third never groups.
        # Tomorrow has its own discounted payment besides the earlier group.
        with f.aux,f.db:
            f.aux.execute("update parts set checked=?",(ledger.stamp(),))
            f.aux.execute("update parts set total=145")
            f.aux.execute("""insert into parts(mid,sn,line,day,gid,sku,spec,qty,total,paid,platform,received,status)
                            values(1,'case-0-2',1,NULL,'1','sku','red',1,120,100,20,NULL,'未成交，退款成功')""")
            f.db.execute("""insert into p_sale(mid,sn,line,day,goods_id,sku,spec,qty,income,status)
                            values(1,'case-0-2','case-0-2',NULL,'1','sku','red',1,NULL,'未成交，退款成功')""")
            for day,amount in ((a,3.97),(b,1.44)):
                f.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrAmt',?) where state_date=?",
                             (amount,day))
        self.cache=dict(mid=1,since=a,through=b,stamp=ledger.stamp(),
                   sales={'case-0-0':[a,120,'1','red',1],'case-0-1':[b,120,'1','red',1],
                          'case-1-0':[b,120,'1','red',1]},bills={},refunds={},order_days=[a,b],
                   refund_days=[],bill_days=[])
        incremental_profit.save_cache(f.root,self.cache)
        discounts.init(f.aux)

    def fill(self):
        for sn,day,marketing in [('case-0-0',self.a,20),('case-0-1',self.b,17),('case-1-0',self.b,24)]:
            discounts.save(self.f.aux,1,sn,day,145,120,dict(marketing=marketing,multi=25-marketing,threshold=0))

    def test_cross_day_and_cancelled_payments_are_not_sale_day_income(self):
        f=self.f
        self.assertIsNone(f.reports()[1][self.a]['profit'])
        self.fill()
        report,settled,estimated=f.reports()
        proof=report['paymentProof']
        for d,orders,paid,net,revenue,discount in [(self.a,3,397,360,120,37),(self.b,1,144,120,240,24)]:
            with self.subTest(d=d):
                p=proof[d]
                self.assertTrue(p['verified'],p)
                self.assertEqual((p['paidAmount'],p['marketingDiscount'],p['dealIncome']),(net,discount,revenue))
                self.assertTrue(payment_reconciliation.matches(p,orders,paid,revenue//120,revenue))
                for k in ('paidAmount','sameDayAmount','priorPaidAmount','laterDealsAmount','noDealRefundAmount',
                          'goodsTotal','marketingDiscount','multiDiscount','freight'):
                    self.assertFalse(payment_reconciliation.matches(dict(p,**{k:p[k]+1}),orders,paid,revenue//120,revenue),k)
                for rows in (settled,estimated):
                    self.assertEqual((rows[d]['income'],rows[d]['cost'],rows[d]['profit']),
                                     (revenue,revenue//6,revenue*5//6))
        self.assertEqual(proof[self.a]['noDealRefundAmount'],120)
        self.assertEqual(proof[self.a]['laterDealsAmount'],proof[self.b]['priorPaidAmount'])
        info=merchant_console.fetch(f.root,1,'合成店','summary')
        day=next(x for x in info['days'] if x['day']==self.a)
        self.assertEqual(day['payment']['remainingDelta'],0)
        self.assertEqual(day['income'],120)
        self.assertIn('成交日',day['payment']['reason'])
        self.assertEqual(day['payment']['noDealRefundAmount'],120)

    def test_missing_later_day_or_cancelled_payment_proof_does_not_clear(self):
        f=self.f
        self.fill()
        for change in [dict(order_days=[self.a]),dict(sales={'case-0-0':self.cache['sales']['case-0-0']})]:
            incremental_profit.save_cache(f.root,dict(self.cache,**change))
            self.assertIsNone(f.reports()[1][self.a]['profit'])
        incremental_profit.save_cache(f.root,self.cache)
        with f.aux:f.aux.execute("delete from parts where sn='case-0-2'")
        self.assertIsNone(f.reports()[1][self.a]['profit'])
        self.assertEqual(f.reports()[1][self.b]['profit'],200)

    def test_other_shop_same_order_id_and_same_sum_cannot_explain_difference(self):
        self.fill()
        with self.f.aux:
            self.f.aux.execute("update order_discounts set mid=2 where sn='case-0-1'")
        self.assertIsNone(self.f.reports()[1][self.a]['profit'])
        self.assertEqual(self.f.reports()[1][self.b]['profit'],200)

    def test_pending_or_wrong_payment_date_is_not_an_explanation(self):
        self.fill()
        with self.f.aux:self.f.aux.execute("update payment_orders set status='待成交' where sn='case-0-2'")
        self.assertIsNone(self.f.reports()[1][self.a]['profit'])
        with self.f.aux:self.f.aux.execute("update payment_orders set paid_at=? where sn='case-0-1'",(self.b+' 11:00:00',))
        self.assertIsNone(self.f.reports()[1][self.b]['profit'])

    def test_postage_and_two_kinds_of_store_discount_are_not_extra_income(self):
        f=self.f
        with f.aux,f.db:
            f.aux.execute("insert into payment_terms values(1,'case-0-0',15,40,?)",(ledger.stamp(),))
            f.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrAmt',4.12) where state_date=?",(self.a,))
        discounts.save(f.aux,1,'case-0-0',self.a,145,120,dict(marketing=35,multi=2,threshold=3))
        discounts.save(f.aux,1,'case-0-1',self.b,145,120,dict(marketing=17,multi=8,threshold=0))
        report,settled,_=f.reports()
        proof=report['paymentProof'][self.a]
        self.assertTrue(proof['verified'],proof)
        self.assertEqual((proof['freight'],proof['marketingDiscount'],proof['thresholdDiscount']),(15,52,3))
        self.assertEqual(settled[self.a]['profit'],100)
        with f.aux:f.aux.execute("update payment_terms set discount=39")
        self.assertIsNone(f.reports()[1][self.a]['profit'])

    def test_cancelled_receipt_must_also_exist_in_the_original_export(self):
        self.fill()
        with self.f.db:self.f.db.execute("delete from p_sale where sn='case-0-2'")
        self.assertIsNone(self.f.reports()[1][self.a]['profit'])
        self.assertEqual(self.f.reports()[1][self.b]['profit'],200)

    def test_payment_history_gap_is_not_equivalent_to_a_legacy_store(self):
        self.fill()
        f=self.f
        with f.aux,f.db:
            f.aux.execute("delete from payment_days where day=?",(self.b,))
            f.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrCnt',2) where state_date=?",(self.b,))
        for rows in f.reports()[1:]:
            self.assertIsNone(rows[self.b]['profit'])
        self.assertFalse(f.reports()[0]['availability'][self.b]['orders'])

    def test_complete_loss_of_export_rows_or_inconsistent_source_manifest_cannot_unlock_profit(self):
        self.fill()
        f=self.f
        with f.aux:f.aux.execute("update source_days set n=n+1 where source='payments' and day=?",(self.b,))
        self.assertIsNone(f.reports()[1][self.b]['profit'])
        with f.aux:f.aux.execute("delete from payment_days")
        result=f.reports()[0]['paymentProof']
        self.assertEqual({d:r['verification'] for d,r in result.items()},{self.a:'missing',self.b:'missing'})

    def test_original_report_terms_disagree_even_when_daily_amounts_cancel(self):
        f=self.f
        with f.aux,f.db:
            f.aux.executemany("insert into payment_terms values(1,?,0,?,?)",
                    [(sn,discount,ledger.stamp()) for sn,discount in [('case-0-0',24),('case-0-1',26)]])
            f.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrAmt',3.6) where state_date=?",(self.a,))
        self.assertIsNone(f.reports()[1][self.a]['profit'])

    def test_cancelled_receipt_cannot_hide_a_substituted_product(self):
        self.fill()
        with self.f.db:self.f.db.execute("update p_sale set sku='other' where sn='case-0-2'")
        result=self.f.reports()[0]['paymentProof']
        self.assertFalse(result[self.a]['verified'])
        self.assertIn('未成交退款',result[self.a]['reason'])
        self.assertTrue(result[self.b]['verified'])

    def test_bad_partial_future_or_missing_cutoffs_do_not_certify_an_export(self):
        self.fill()
        f=self.f
        for stamp in (None,'bad',self.b+' 09:00:00',self.b+'T23:59:00+08:00','9998-12-31T23:59:59+08:00'):
            with self.subTest(stamp=stamp):
                with f.aux:f.aux.execute('update payment_days set checked=? where day=?',(stamp,self.b))
                result=f.reports()[0]['paymentProof']
                self.assertEqual(result[self.b]['verification'],'missing')
                self.assertEqual(result[self.a]['verification'],'missing')
                self.assertFalse(result[self.b]['verified'])
        with f.aux:
            f.aux.execute('update payment_days set checked=?',(ledger.stamp(),))
            f.aux.execute("update source_days set stamp='z' where source='orders' and day=?",(self.b,))
        self.assertFalse(f.reports()[0]['paymentProof'][self.b]['verified'])

    def test_discount_coverage_is_computed_from_current_evidence(self):
        f=self.f
        ledger.mark(f.root,1,'order_discounts','more','stale')
        summary=merchant_console.fetch(f.root,1,'合成店','summary')
        self.assertEqual(next(d['payment']['verification'] for d in summary['days'] if d['day']==self.a),
                         'discount_pending')
        self.assertEqual(summary['discountProgress'],dict(days=2,remaining=3))
        self.fill()
        summary=merchant_console.fetch(f.root,1,'合成店','summary')
        self.assertEqual(summary['discountProgress'],dict(days=0,remaining=0))

    def test_order_export_checks_each_term_by_order_number_even_at_equal_totals(self):
        from test_payment_evidence import order
        f=self.f
        rows=[dict(order('case-0-0',self.a,self.a,buyer='1',coupon='0.2',income='1.20'),
                   **{'邮费(元)':'0.15','店铺优惠折扣(元)':'0.40'})]
        terms=payment_evidence.price_terms(rows)
        self.assertEqual(terms,{'case-0-0':(15,40)})
        with f.aux:
            f.aux.execute("insert into payment_terms values(1,'case-0-0',15,40,?)",(ledger.stamp(),))
            order_values=f.aux.execute('select * from payment_orders where sn=?',('case-0-0',)).fetchone()
        original={'case-0-0':tuple(order_values)[1:11]}
        self.assertFalse(payment_evidence.conflicts(f.aux,1,original,terms))
        self.assertEqual(len(payment_evidence.conflicts(f.aux,1,original,{'case-0-0':(16,41)})),1)
        self.assertFalse(payment_evidence.conflicts(f.aux,2,original,{'case-0-0':(16,41)}))
        self.assertRaises(ValueError,payment_evidence.price_terms,[rows[0],dict(rows[0],**{'邮费(元)':'0.16'})])
