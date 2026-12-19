"""Offline end-to-end checks for refund and bill evidence across business days."""
import datetime as dt
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import ad_ledger
import order_evidence
import detail_store
import incremental_profit
import profit_store


class RefundProfit(unittest.TestCase):
    def setUp(self):
        self.mock_order_coverage=True
        workspace=tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root=Path(workspace.name)
        main=self.root/'pdd.db'
        with patch.object(profit_store,'DB',main):
            profit_store.connect().close()
        self.db=detail_store.connect(main)
        self.addCleanup(self.db.close)
        self.ledger=ledger.connect(self.root)
        self.addCleanup(self.ledger.close)
        for module in (order_evidence,ad_ledger):module.init(self.ledger)
        today=dt.datetime.now(ledger.TZ).date()
        self.days=[str(today-dt.timedelta(days=i)) for i in (5,4,3)]
        self.a,self.b,self.c=self.days
        with self.db:
            self.db.executemany('insert into p_loaded values(1,?,?,?,0)',
                                [(kind,self.a,self.c) for kind in ('orders','refunds')])
        for day in self.days:
            self.report(day,0,0)
            detail_store.save_promotion_day(self.db,1,dt.date.fromisoformat(day),[],'test')

    def report(self,day,value,count):
        detail_store.save_daily(self.db,1,[dict(stateDate=day,payOrdrCnt=0,payOrdrAmt=0,
            sucRfOrdrAmt1d=value/100,sucRfOrdrCnt1d=count)])

    def case(self,ref,day,value,coupon=0,sn='a'):
        with self.db:
            self.db.execute("insert into p_ref values(1,?,?,'退款成功',?,?,'退款')",(ref,sn,day,value))
        with self.ledger:
            self.ledger.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,kind,status,coupon)
                values(1,?,?,?,?,?,1,'退款','退款成功',?)""",(ref,sn,day,day,value,coupon))

    def bill(self,bid,day,value,kind='退款',detail='退款',desc='交易退款-订单退款',sn='a'):
        with self.ledger:
            self.ledger.execute("insert into bills values(1,?,?,?,?,?,?,?,'{}')",
                                (bid,day,sn,value,kind,detail,desc))

    def coupon(self,bid,day,value):
        self.bill(bid,day,value,'优惠券结算','退款退优惠券','交易退款-优惠券结算')

    def results(self):
        with self.ledger:
            for source,table,key in [('orders','parts','day'),('refunds','cases','opened'),('bills','bills','day')]:
                if source=='orders' and not self.mock_order_coverage:continue
                counts=dict.fromkeys(self.days,0)
                counts.update(self.ledger.execute(f'select {key},count(*) from {table} where mid=1 group by {key}'))
                ledger.record(self.ledger,1,source,counts)
        data=profit_store.data(self.root,1)
        return data['incremental']['days'],data['selected']

    def test_approved_partial_refund_reduces_open_receivable_until_real_posting(self):
        import payment_evidence, receivable_check
        from refund_links import receivable_refunds,successful_claims
        self.report(self.b,90,1)
        self.case('one',self.b,90)
        payment_evidence.init(self.ledger)
        receivable_check.init(self.ledger)
        status='已发货，退款成功'
        with self.ledger:
            self.ledger.execute('update cases set order_amount=300')
            self.ledger.execute("insert into parts(mid,sn,day,line,paid,platform,received,status,qty) values(1,'a',?,1,300,30,330,?,1)",(self.a,status))
            self.ledger.execute("""insert into payment_orders(mid,sn,deal_at,shipped,buyer,platform,income,status)
                                 values(1,'a',?,?,300,30,330,?)""",(self.a+' 09:00:00',self.a+' 11:00:00',status))
            self.ledger.execute("insert into order_recheck values(1,'a',?,?,330)",(ledger.stamp(),status))
        today=str(dt.date.fromisoformat(self.c)+dt.timedelta(days=1))
        cases=list(self.ledger.execute('select * from cases'))
        def read(bills=(),live=None,days=None):
            return receivable_refunds(self.ledger,1,cases,bills,live,set(days or self.days),
                                       {self.a:dict(verified=True)},today,successful_claims(self.db,1))
        self.assertEqual(read(),{'one':('a',self.b,90)})
        for invalid in ('2099-05-20T09:00:00+08:00','unknown',self.b+'T14:00:00+00:00'):
            with self.subTest(checked=invalid):
                with self.ledger:self.ledger.execute('update order_recheck set checked=?',(invalid,))
                self.assertFalse(read())
        with self.ledger:self.ledger.execute('update order_recheck set checked=?',(self.b+'T16:00:00+00:00',))
        self.assertEqual(read(),{'one':('a',self.b,90)})
        with self.db:self.db.execute("update p_ref set cents=91")
        self.assertFalse(read())
        with self.db:self.db.execute("update p_ref set cents=90")
        self.assertFalse(read(days=[self.b,self.c]))
        self.assertFalse(read(live={'paid':[self.a,'a',300,'交易收入','交易收入','']}))
        self.assertFalse(read([dict(sn='a',kind='退款',detail='退款')]))
        with self.ledger:
            ledger.record(self.ledger,1,'bills',{str(dt.date.fromisoformat(today)+dt.timedelta(days=n)):0 for n in (0,1)})
        with patch('payment_reconciliation.read_checked',return_value={self.a:dict(verified=True)}):
            before=self.results()[0][self.b]
            self.assertEqual(before['receivableRefunds'],{'one':('a',90)})
            self.assertEqual(before['refund'],90)
            self.bill('new',self.c,-90)
            after=self.results()[0][self.b]
            self.assertEqual(after['refund'],90)
            self.assertNotIn('receivableRefunds',after)
        with self.ledger:self.ledger.execute('update order_recheck set received=329')
        self.assertFalse(read())

    def test_older_principal_posts_with_distinct_coupon_during_window(self):
        prior=str(dt.date.today()-dt.timedelta(days=95))
        self.case('prior',prior,2000)
        self.bill('p',self.a,-2000)
        self.coupon('c',self.a,-319)
        rows,_=self.results()
        self.assertNotIn(prior,rows)
        self.assertEqual((rows[self.a]['refund'],rows[self.a]['other'],rows[self.a]['refundGap']),(0,319,False))

    def test_unproved_older_or_not_yet_closed_refund_cannot_clear_a_posted_debit(self):
        self.bill('p',self.b,-100)
        today=dt.datetime.now(ledger.TZ).date()
        for day in (str(today-dt.timedelta(days=95)),str(today)):
            with self.subTest(day=day):
                with self.db:
                    self.db.execute("insert or replace into p_ref values(1,'r','a','退款成功',?,100,'退款')",(day,))
                inc,selected=self.results()
                self.assertTrue(inc[self.b]['refundGap'])
                for rows in (inc,selected):
                    self.assertIsNone(rows[self.b]['refund'])
                    self.assertIsNone(rows[self.b]['profit'])
                    self.assertEqual(rows[self.a]['profit'],0)

    def test_live_only_debits_use_completion_dates_and_consume_each_case_once(self):
        cache=dict(mid=1,stamp=ledger.stamp(),since=self.a,through=self.c,
                   order_days=self.days,refund_days=self.days,bill_days=self.days,sales={},
                   refunds={'r':[self.b,self.b,'a',100,'退款成功']},
                   bills={'later':[self.c,'a',-100,'退款','退款',''],
                          'earlier':[self.a,'a',-100,'退款','退款','']})
        self.report(self.b,100,1)
        for reverse in (False,True):
            if reverse:cache['bills']=dict(reversed(list(cache['bills'].items())))
            days=incremental_profit.summarize(cache,self.db)
            self.assertTrue(days[self.a]['refundGap'])
            self.assertIsNone(days[self.a]['profit'])
            self.assertEqual(days[self.b]['profit'],-100)
            self.assertEqual(days[self.c]['profit'],0)
        cache['bills']['earlier'][0]=self.b
        days=incremental_profit.summarize(cache,self.db)
        self.assertEqual(days[self.b]['profit'],-100)
        self.assertTrue(days[self.c]['refundGap'])

    def test_shipping_compensation_and_appeal_follow_their_own_posting_days(self):
        self.case('r',self.a,300)
        self.report(self.a,300,1)
        self.bill('p',self.a,-300)
        self.bill('s',self.b,-95,desc='售后费用-运费补偿')
        self.bill('m',self.b,-20,'其他','其他','售后费用-小额打款')
        self.bill('a',self.c,95,'其他','其他收入','其他收入-申诉补回')
        for rows in self.results():
            self.assertEqual([rows[d]['refund'] for d in self.days],[300,0,0])
            self.assertEqual([rows[d]['other'] for d in self.days],[0,115,-95])
            self.assertEqual([rows[d]['appeal'] for d in self.days],[0,0,95])
            self.assertEqual([rows[d]['profit'] for d in self.days],[-300,-115,95])

    def test_same_order_multiple_coupons_and_split_posting_days(self):
        self.case('r1',self.a,130,30)
        self.case('r2',self.a,250,50)
        self.report(self.a,300,1)
        self.bill('p2',self.b,-200)
        self.bill('p1',self.a,-100)
        self.coupon('v1',self.b,-30)
        self.coupon('v2',self.c,-50)
        for rows in self.results():
            self.assertEqual([rows[d]['refund'] for d in self.days],[300,0,0])
            self.assertEqual([rows[d]['refund_coupon'] for d in self.days],[80,0,0])
            self.assertEqual([rows[d]['other'] for d in self.days],[0,30,50])
            self.assertEqual([rows[d]['profit'] for d in self.days],[-300,-30,-50])
        self.report(self.a,301,1)
        for rows in self.results():
            self.assertIsNone(rows[self.a]['profit'])
            self.assertEqual(rows[self.a]['refund_coupon'],0)

    def test_distinct_same_day_bill_ids_are_preserved_for_equal_claims(self):
        self.report(self.a,200,1)
        for i in (1,2):
            self.case('r'+str(i),self.a,130,30)
            self.bill('p'+str(i),self.a,-100)
            self.coupon('v'+str(i),self.a,-30)
        for rows in self.results():
            day=rows[self.a]
            self.assertEqual((day['refund'],day['refund_coupon'],day['other'],day['profit']),(200,60,60,-260))

    def test_two_orders_with_unallocated_coupon_charges_are_expensed_once(self):
        for sn,first,last,credit in [('a',110,650,150),('b',390,217,70)]:
            self.case(sn+'1',self.a,first,sn=sn)
            self.case(sn+'2',self.a,last,sn=sn)
            self.bill(sn+'-p1',self.b,-first,sn=sn)
            self.bill(sn+'-p2',self.a,-last,sn=sn)
            self.bill(sn+'-v',self.c,-credit,'优惠券结算','退款退优惠券','交易退款-优惠券结算',sn)
        self.report(self.a,1367,2)
        for rows in self.results():
            self.assertEqual(rows[self.a]['refund_coupon'],0)
            self.assertEqual([rows[d]['profit'] for d in self.days],[-1367,0,-220])
        self.bill('unexplained',self.c,-5)
        for rows in self.results():
            self.assertIsNone(rows[self.a]['profit'])
            self.assertIsNone(rows[self.c]['profit'])

    def test_coupon_charged_separately_does_not_reduce_reported_principal(self):
        self.case('r',self.a,300)
        self.report(self.a,300,1)
        self.bill('p1',self.b,-130)
        self.bill('p2',self.b,-170)
        self.coupon('v',self.c,-40)
        for rows in self.results():
            self.assertEqual(rows[self.a]['refund_coupon'],0)
            self.assertEqual([rows[d]['profit'] for d in self.days],[-300,0,-40])

    def test_shipping_never_proves_principal_and_a_credit_is_not_a_negative_charge(self):
        self.case('r',self.a,70)
        self.report(self.a,70,1)
        self.bill('ship',self.a,-70,desc='售后费用-运费补偿')
        self.bill('reverse',self.b,70,desc='售后费用-运费补偿')
        for rows in self.results():
            self.assertIsNone(rows[self.a]['profit'])
            self.assertIsNone(rows[self.b]['profit'])
            self.assertIsNone(rows[self.b]['other'])

    def test_unmatched_export_refund_is_not_proved_by_the_daily_total(self):
        self.case('r',self.b,100)
        self.report(self.b,100,1)
        with self.ledger:
            self.ledger.execute("delete from cases where mid=1 and ref='r'")
        for rows in self.results():
            self.assertIsNone(rows[self.b]['profit'])
        self.bill('too_early',self.a,-100)
        for rows in self.results():
            self.assertIsNone(rows[self.b]['profit'])
            self.assertIsNone(rows[self.a]['profit'])

    def test_missing_profit_record_cannot_turn_a_cross_day_success_into_zero(self):
        self.case('r',self.a,130,30)
        self.bill('p',self.b,-100)
        self.coupon('v',self.c,-30)
        with self.db:self.db.execute("delete from p_ref where mid=1")
        for rows in self.results():
            self.assertIsNone(rows[self.a]['refund'])
            self.assertIsNone(rows[self.a]['profit'])
        self.report(self.a,100,1)
        cache=dict(mid=1,stamp=ledger.stamp(),since=self.a,through=self.c,
                   order_days=self.days,refund_days=self.days,bill_days=[],sales={},bills={},
                   refunds={'r':[self.a,self.a,'a',130,'退款成功']})
        incremental_profit.save_cache(self.root,cache)
        for rows in self.results():
            self.assertEqual([rows[d]['profit'] for d in self.days],[-100,0,-30])

    def test_conflict_flags_both_dates_and_never_reassigns_an_equal_refund(self):
        self.case('r',self.a,100)
        self.bill('p',self.c,-100)
        self.report(self.b,100,1)
        with self.db:self.db.execute('update p_ref set day=? where ref=?',(self.b,'r'))
        for rows in self.results():
            self.assertIsNone(rows[self.a]['profit'])
            self.assertIsNone(rows[self.b]['profit'])
        self.report(self.a,100,1)
        self.report(self.b,0,0)
        with self.db:self.db.execute("update p_ref set day=?,ref='unrelated' where ref='r'",(self.a,))
        for rows in self.results():
            self.assertIsNone(rows[self.a]['profit'])
            self.assertIsNone(rows[self.c]['profit'])

    def test_download_and_live_copy_are_not_charged_twice(self):
        self.case('r',self.a,300)
        self.report(self.a,300,1)
        self.bill('导出-1',self.a,-300)
        self.bill('导出-2',self.a,-95,desc='售后费用-运费补偿')
        self.bill('导出-3',self.b,25,'其他','其他收入','其他收入-申诉补回')
        cache=dict(mid=1,stamp=ledger.stamp(),since=self.a,through=self.c,
                   order_days=self.days,refund_days=self.days,bill_days=self.days,sales={},refunds={},
                   bills={'p':[self.a,'a',-300,'退款','退款','交易退款-订单退款'],
                          's':[self.a,'a',-95,'退款','退款','售后费用-运费补偿'],
                          'a':[self.b,'a',25,'其他','其他收入','其他收入-申诉补回']})
        incremental_profit.save_cache(self.root,cache)
        for rows in self.results():
            self.assertEqual([rows[d]['profit'] for d in self.days],[-395,25,0])
