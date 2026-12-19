from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import aftercare
import business_ledger as ledger
import ad_ledger
import order_evidence
import receivable_check
import traffic
import collection_report
import merchant_console
from refund_links import reconcile,order_vouchers,verified_order_ids


class ChargeEvidence(unittest.TestCase):
    def setUp(self):
        self.a,self.b,self.c='2026-03-01','2026-03-02','2026-03-03'
        self.closed={self.a,self.b,self.c}
        self.case=dict(sn='a',day=self.b,opened=self.b,ref='r',status='退款成功',amount=940,
                       coupon=0,kind='未发货退款',qty=1,mid=1)
        self.part=dict(sn='a',day=self.b,status='未发货，退款成功',qty=1,received=1000,mid=1)
        self.debit=dict(sn='a',day=self.b,kind='退款',detail='退款',bid='p',amount=-940,mid=1)
        self.voucher=dict(self.debit,day=self.c,kind='优惠券结算',detail='退款退优惠券',bid='v',amount=-60)

    def link(self,*bills,case=None):
        return reconcile([case or self.case],bills,self.closed)['r']

    def test_both_coupon_conventions_keep_the_posting_date_and_id(self):
        for case in (self.case,dict(self.case,amount=1000,coupon=60)):
            result=self.link(self.debit,self.voucher,case=case)
            self.assertEqual(result[:2],(940,60))
            self.assertEqual(result[3:],(self.b+' / '+self.c,'p / v'))
            self.assertIn('跨日',result[2])
        self.assertEqual(self.link(self.debit)[:2],(940,0))

    def test_duplicate_mixed_and_reversed_debits_are_not_proof(self):
        half=dict(self.debit,amount=-470)
        compensation=dict(self.debit,kind='扣款',detail='售后补偿',bid='s')
        for bills in ((half,half),(dict(self.debit,mid=2),),
                      (self.debit,dict(self.debit,amount=940,bid='back')),
                      (compensation,), (dict(self.debit,detail='售后补偿'),),
                      (self.debit,dict(self.voucher,day=self.a))):
            with self.subTest(bills=bills):
                self.assertIsNone(self.link(*bills)[0])
        self.assertEqual(self.link(self.debit,compensation)[:2],(940,0))
        self.assertEqual(self.link(half,dict(half,bid='p2'))[:2],(940,0))
        self.assertIsNone(self.link(self.debit,self.voucher,case=dict(self.case,coupon=59))[0])
        self.assertIsNone(self.link(self.debit,case=dict(self.case,coupon=60))[0])

    def test_refund_typed_shipping_compensation_is_an_independent_expense(self):
        shipping=dict(self.debit,bid='ship',description='售后费用-运费补偿',amount=-100)
        self.assertEqual(self.link(self.debit,shipping)[:2],(940,0))
        self.assertIsNone(self.link(shipping,case=dict(self.case,amount=100))[0])

    def test_multiple_claims_never_drop_a_coupon_or_spend_it_twice(self):
        second=dict(self.case,ref='r2',amount=100)
        bills=[self.debit,dict(self.debit,bid='p2',amount=-100),self.voucher]
        ambiguous=reconcile([self.case,second],bills,self.closed)
        self.assertTrue(all(v[1] is None for v in ambiguous.values()))
        self.assertEqual([v[0] for v in ambiguous.values()],[940,100])
        self.assertTrue(all('同单退券待分配' in v[2] for v in ambiguous.values()))
        self.assertEqual(order_vouchers([self.case,second],bills,ambiguous,self.closed),{'a':[self.voucher]})
        self.assertEqual(verified_order_ids([self.case,second],bills,ambiguous,self.closed),{'a':{'p','p2','v'}})
        self.assertFalse(order_vouchers([self.case,second],bills,ambiguous,{self.b}))
        self.assertFalse(verified_order_ids([self.case,second],bills,ambiguous,{self.b}))
        clear=reconcile([dict(self.case,amount=1000,coupon=60),second],bills,self.closed)
        self.assertEqual(clear['r'][:2],(940,60))
        self.assertEqual(clear['r2'][:2],(100,0))
        self.assertEqual(clear['r'][4],'p / v')
        self.assertEqual(clear['r2'][4],'p2')

    def test_order_level_ids_exclude_orphans_and_do_not_force_claim_links(self):
        claims=[self.case,dict(self.case,ref='r2')]
        bills=[self.debit,dict(self.debit,bid='p2'),self.voucher]
        links=reconcile(claims,bills,self.closed)
        self.assertTrue(all(link[4] is None for link in links.values()))
        self.assertEqual(verified_order_ids(claims,bills,links,self.closed),{'a':{'p','p2','v'}})
        extra=dict(self.debit,bid='orphan',amount=-20)
        self.assertFalse(verified_order_ids(claims,bills+[extra],links,self.closed))
        unrelated=dict(extra,sn='other')
        self.assertEqual(verified_order_ids(claims,bills+[unrelated],links,self.closed),{'a':{'p','p2','v'}})
        for other in (dict(self.voucher,day=self.a),dict(self.voucher,amount=10),dict(self.voucher,bid='p')):
            changed=bills[:2]+[other]
            bad=reconcile(claims,changed,self.closed)
            self.assertFalse(order_vouchers(claims,changed,bad,self.closed))
            self.assertFalse(verified_order_ids(claims,changed,bad,self.closed))

    def test_tied_amounts_with_distinct_posting_dates_do_not_create_an_order_proof(self):
        claims=[self.case,dict(self.case,ref='r2')]
        bills=[self.debit,dict(self.debit,day=self.c,bid='p2'),self.voucher]
        links=reconcile(claims,bills,self.closed)
        self.assertTrue(all(v[0] is None for v in links.values()))
        self.assertFalse(order_vouchers(claims,bills,links,self.closed))
        self.assertFalse(verified_order_ids(claims,bills,links,self.closed))

    def test_an_order_coupon_never_waives_cost_per_claim(self):
        claims=[self.case,dict(self.case,ref='r2',amount=100)]
        bills=[self.debit,dict(self.debit,bid='p2',amount=-100),self.voucher]
        linked=reconcile(claims,bills,self.closed)
        care=aftercare.policy(claims,[dict(self.part,received=1100)],linked,{},self.closed,self.closed,self.closed)
        self.assertFalse(care['exempt'])
        self.assertTrue(all(row[6] is None and '同单退券待分配' in row[9] for row in care['rows']))

    def test_wrong_or_unverified_coupon_cannot_waive_cost(self):
        for charge,part in [((940,None),dict(self.part,received=940)),((940,60),dict(self.part,mid=2)),
                            ((940,60),dict(self.part,day=self.c)),((1000,0),self.part)]:
            care=aftercare.policy([self.case],[part],{'r':charge},{},self.closed,self.closed,self.closed)
            self.assertFalse(care['exempt'])
        incomplete=self.link(self.debit,dict(self.voucher,day=self.a))
        care=aftercare.policy([self.case],[self.part],{'r':incomplete},{},self.closed,self.closed,self.closed)
        self.assertFalse(care['exempt'])
        self.assertTrue(care['adjustments'][self.b]['gaps'])


class DailyEvidence(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.db=ledger.connect(self.root)
        self.addCleanup(self.db.close)
        for module in (order_evidence,ad_ledger,traffic):module.init(self.db)
        self.day=str(dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=4))
        with closing(sqlite3.connect(self.root/'pdd.db')) as db,db:
            db.executescript("""create table detail_daily(mall_id,state_date,payload);
                create table detail_promotion(mall_id,date,spend_yuan);
                create table detail_coverage(mall_id,kind,day,status,row_count,updated_at);
                create table p_sale(mid,sn,goods_id,sku,spec,qty,day,goods);""")
            db.execute("insert into detail_coverage values(1,'daily',?,'complete',1,?)",(self.day,ledger.stamp()))
        with self.db:
            self.db.execute("""insert into parts(mid,sn,line,day,gid,sku,spec,qty,paid,received,status,checked)
                values(1,'a',1,?,'1','2','蓝',1,940,1000,'已发货，退款成功',?)""",(self.day,ledger.stamp()))

    def build(self,amount,count,covered=True):
        with closing(sqlite3.connect(self.root/'pdd.db')) as db,db:
            db.execute('delete from detail_daily')
            db.execute("insert into detail_daily values(1,?,?)",(self.day,json.dumps(dict(
                stateDate=self.day,sucRfOrdrCnt1d=count,sucRfOrdrAmt1d=amount/100))))
        with self.db:
            for key,table in [('bills','bills'),('orders','parts'),('refunds','cases')]:
                n=self.db.execute('select count(*) from '+table+' where mid=1').fetchone()[0]
                ledger.record(self.db,1,key,{self.day:n})
            if not covered:self.db.execute("delete from source_days where source='bills'")
        report=collection_report.report(self.root,1,'test')
        self.tables=report['tables']
        self.available=report['availability'][self.day]
        return next(r for r in self.tables['trade']['rows'] if r[0]==self.day)

    def test_no_refunds_requires_verified_sources_and_no_orphans(self):
        self.assertEqual(self.build(0,0)[11:13],[0,0])
        self.assertTrue(self.available['debits'])
        self.assertIsNone(self.build(0,0,covered=False)[11])
        self.assertFalse(self.available['debits'])
        with self.db:
            self.db.execute("insert into bills values(1,'b',?,'a',-100,'退款','退款','','{}')",(self.day,))
        self.assertIsNone(self.build(0,0)[11])
        self.assertFalse(self.available['debits'])
        self.assertTrue(self.available['unmatchedRefundPosting'])
        self.assertIn('未见对应成功售后',self.tables['cash']['rows'][0][9])
        self.assertIn('未见对应成功售后',self.tables['orders']['rows'][0][10])

    def test_extra_debits_and_repeated_appeals_stay_in_the_cash_ledger(self):
        with self.db:
            self.db.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,status,coupon)
                values(1,'r','a',?,?,100,1,'蓝','退款成功',0)""",(self.day,self.day))
            self.db.executemany("insert into bills values(1,?,?,'a',?,?,?,?,'{}')",[
                ('b1',self.day,-100,'退款','退款',''),
                ('b2',self.day,-100,'退款','退款',''),
                ('c',self.day,-10,'扣款','扣款','售后费用-延迟发货'),
                ('a1',self.day,10,'其他','其他收入','其他收入-申诉补回'),
                ('a2',self.day,10,'其他','其他收入','其他收入-申诉补回')])
        self.assertEqual(self.build(100,1)[11:13],[None,1])
        cash={row[8]:row for row in self.tables['cash']['rows']}
        self.assertEqual(len(cash),5)
        for bid in ('a1','a2'):
            self.assertIsNone(cash[bid][10])
            self.assertIn('待核',cash[bid][9])
        for bid in ('b1','b2'):self.assertIn('待核',cash[bid][9])
        self.assertIsNone(self.tables['pending']['rows'][0][10])
        self.assertEqual(len(self.tables['exceptions']['rows']),1)

    def test_daily_charge_is_not_a_partial_sum_or_a_double_item_count(self):
        with self.db:
            self.db.executemany("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,status,coupon)
                values(1,?,?,?,?,?,1,'蓝','退款成功',0)""",
                [('r1','a',self.day,self.day,100),('r2','b',self.day,self.day,200)])
            self.db.execute("insert into bills values(1,'b1',?,'a',-100,'退款','退款','','{}')",(self.day,))
            self.db.execute("insert into bills values(2,'b2',?,'b',-200,'退款','退款','','{}')",(self.day,))
        self.assertEqual(self.build(300,2)[9:13],[300,2,None,1])
        self.assertFalse(self.available['debits'])
        with self.db:
            self.db.execute("update cases set sn='a' where ref='r2'")
            self.db.execute("insert into bills values(1,'b2',?,'a',-200,'退款','退款','','{}')",(self.day,))
            self.db.execute("insert into bills values(1,'s',?,'a',-100,'退款','退款','售后费用-运费补偿','{}')",(self.day,))
        self.assertEqual(self.build(300,1)[9:13],[300,1,300,0])
        self.assertTrue(self.available['debits'])
        cash={row[8]:row for row in self.tables['cash']['rows']}
        self.assertEqual(cash['s'][3],'售后补偿')
        self.assertEqual(cash['b1'][9],'已核售后 r1')
        self.assertEqual(cash['b2'][9],'已核售后 r2')
        self.assertIsNone(self.tables['goods']['rows'][0][4])
        self.assertEqual(self.tables['pending']['rows'][0][10],700)
        self.assertIsNone(self.build(300,2)[11])
        self.assertFalse(self.available['debits'])

    def test_window_keeps_proof_but_does_not_repost_an_earlier_order_coupon(self):
        prior=str(dt.date.fromisoformat(self.day)-dt.timedelta(days=86))
        self.build(220,1)
        with self.db:
            self.db.execute('update parts set day=? where mid=1',(prior,))
            self.db.executemany("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,status,coupon)
                values(1,?,'a',?,?,?,1,'蓝','退款成功',0)""",
                [('first',prior,prior,110),('next',self.day,self.day,220)])
            self.db.executemany("insert into bills values(1,?,?,'a',?,?,?,'','{}')",[
                ('b1',prior,-110,'退款','退款'),('b2',self.day,-220,'退款','退款'),
                ('v',prior,-55,'优惠券结算','退款退优惠券')])
            ledger.record(self.db,1,'orders',{prior:1,self.day:0})
            ledger.record(self.db,1,'refunds',{prior:1,self.day:1})
            ledger.record(self.db,1,'bills',{prior:2,self.day:1})
        def view():
            report=collection_report.report(self.root,1,'test',refund_facts=True)
            self.assertLess(prior,report['first'])
            tables=report['tables']
            self.assertEqual(tables['ordercoupons']['rows'],[])
            self.assertEqual([r[1] for r in tables['returns']['rows']],['next'])
            self.assertEqual([r[8] for r in tables['cash']['rows']],['b2'])
            row=dict(day=self.day,profit=780,beforeCost=780,refund=220,detailRefundOrders=1,
                     refundPending=0,debited=220,available=report['availability'][self.day],gaps=[])
            missing=merchant_console.refund_views([row],tables,prior_coupons=report.get('priorCouponClaims'))
            return row,missing
        row,missing=view()
        self.assertEqual((missing,row['profit'],row['orderCouponCash'],row['unallocatedCouponCases'],
                          row['refundCoupon'],row['gaps']),(0,780,0,1,None,[]))
        with self.db:
            self.db.execute("delete from source_days where source='bills' and day=?",(prior,))
        row,missing=view()
        self.assertEqual((missing,row['unallocatedCouponCases'],row['available']['debits']),(1,0,False))

    def test_order_only_voucher_keeps_case_amounts_and_daily_totals_separate(self):
        with self.db:
            self.db.executemany("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,status,coupon)
                values(1,?,'a',?,?,?,1,'蓝','退款成功',0)""",
                [('r1',self.day,self.day,110),('r2',self.day,self.day,220)])
            self.db.executemany("insert into bills values(1,?,?,'a',?,?,?,'','{}')",[
                ('b1',self.day,-110,'退款','退款'),('b2',self.day,-220,'退款','退款'),
                ('v',self.day,-55,'优惠券结算','退款退优惠券')])
        self.assertEqual(self.build(330,1)[11:13],[330,0])
        self.assertTrue(self.available['debits'])
        self.assertEqual(self.tables['ordercoupons']['rows'],[[self.day,'a',55,'v','同单退券待分配']])
        self.assertEqual(len(self.tables['exceptions']['rows']),2)
        self.assertTrue(all(row[7] is None for row in self.tables['returns']['rows']))
        self.assertEqual(self.tables['pending']['rows'][0][10],615)
        self.assertEqual(receivable_check.candidates(self.db,1,self.day),
                         {r[1]:r[0] for r in self.tables['pending']['rows']})
        with self.db:self.db.execute("update parts set received=385 where mid=1 and sn='a'")
        self.build(330,1)
        self.assertFalse(self.tables['pending']['rows'])
        self.assertFalse(receivable_check.candidates(self.db,1,self.day))
