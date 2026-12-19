"""Offline checks for partial refunds and the independent order status review."""
import datetime as dt
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
from incremental_profit import midnight
import operations_status
import order_evidence
import receivable_check as check


class Receivables(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.db=ledger.connect(self.root)
        self.addCleanup(self.db.close)
        order_evidence.init(self.db)
        check.init(self.db)
        self.date=dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=18)
        self.day=str(self.date)

    def order(self,sn,refund=None,debit=None,coupon=None,paid=None,status='已发货，退款成功',mid=1):
        with self.db:
            self.db.execute("""insert into parts(mid,sn,line,day,received,status)
                values(?,?,1,?,1000,?)""",(mid,sn,self.day,status))
            if refund is not None:
                self.db.execute("""insert into cases(mid,ref,sn,opened,day,status,amount,coupon)
                    values(?,?,?,?,?,'退款成功',?,0)""",(mid,sn,sn,self.day,self.day,refund))
            for name,value,kind,detail in [('p',debit,'退款','退款'),('v',coupon,'优惠券结算','退款退优惠券'),
                                           ('income',paid,'交易收入','交易收入')]:
                if value is not None:
                    self.db.execute("insert into bills values(?,?,?,?,?,?,?,'','{}')",
                                    (mid,sn+name,self.day,sn,value,kind,detail))

    def settle(self):
        with self.db:
            n=self.db.execute('select count(*) from bills where mid=1').fetchone()[0]
            ledger.record(self.db,1,'bills',{self.day:n})

    def test_candidate_uses_signed_classification_even_when_gross_matches(self):
        for sn in ('valid','held','broken','coupon'):
            self.order(sn,status='已收货',paid=1000)
        with self.db:
            self.db.execute("update parts set paid=1000,platform=0")
            self.db.execute("update bills set description='资金占用' where sn='held'")
            self.db.execute("update bills set detail='未识别' where sn='broken'")
            self.db.execute("insert into bills values(1,'b',?,'coupon',1,'优惠券结算','异常','','{}')",(self.day,))
        self.settle()
        self.assertEqual(set(check.candidates(self.db,1,self.date)),{'held','broken','coupon'})

    def test_partial_refund_rechecks_follow_verified_debits_and_exclude_other_shops(self):
        self.order('ordinary',status='已发货')
        self.order('partial',300,-300,paid=200)
        self.order('pending',300)
        self.order('partial',300,-300,paid=1000,mid=2)
        self.order('full',1000,-1000)
        self.order('stale',1000,-1000,status='已发货')
        self.order('coupon-full',800,-800,-200)
        self.order('coupon-part',800,-800,-50)
        self.order('paid',300,-300,paid=1000)
        self.order('paid-with-credit',300,-300,paid=900)
        self.order('mixed',300,-300)
        self.order('shipping',250)
        with self.db:
            self.db.execute("update parts set paid=1000")
            self.db.execute("""insert into parts(mid,sn,line,day,received,status)
                values(1,'mixed',2,?,1000,'已发货，退款成功')""",(self.day,))
            self.db.execute("""insert into bills values(1,'credit',?,'paid-with-credit',100,
                             '优惠券结算','优惠券补贴','','{}')""",(self.day,))
            self.db.execute("""insert into bills values(1,'freight',?,'shipping',-250,
                             '退款','退款','售后费用-运费补偿','{}')""",(self.day,))
        self.settle()
        self.assertEqual(set(check.candidates(self.db,1,self.date)),
                         {'ordinary','partial','pending','coupon-part','shipping'})
        self.assertFalse(check.candidates(self.db,2,self.date))

    def test_recheck_verifies_shop_order_date_and_amount_before_replacing_status(self):
        self.order('partial',300,-300)
        self.settle()
        good=dict(order_sn='partial',mall_id=1,pay_status=4,confirm_time=midnight(self.date),
                  order_status_str='已收货，退款成功',goods_amount=1000,shipping_amount=20,merchant_discount=20)
        with patch('collect_details.resolve_mall_id'),patch('incremental_collect.merchant_pages') as fetch,patch('time.sleep'):
            fetch.return_value={'partial':good}
            check.collect(self.root,None,1,self.date)
            for diff in [dict(mall_id=2),dict(order_sn='wrong'),dict(confirm_time=midnight(self.date)-1),
                         dict(merchant_discount=1500),dict(order_status_str=' ')]:
                with self.subTest(diff=diff):
                    fetch.return_value={'partial':dict(good,**diff)}
                    with self.assertRaises(ValueError):check.collect(self.root,None,1,self.date)
        saved=self.db.execute("select mid,sn,status,received from order_recheck").fetchall()
        self.assertEqual([tuple(r) for r in saved],[(1,'partial','已收货，退款成功',1000)])

    def test_overdue_partials_are_separate_from_other_orders_and_amounts(self):
        def row(sn,age,net):
            return [str(self.date-dt.timedelta(days=age)),sn,1000,200,800,'已发货，退款成功',
                    None,None,'金额待核',300,net,'部分退款，回款待核']
        summary,aging=operations_status.backlog(dict(rows=[row('a',15,700),row('b',14,None)]),self.day)
        self.assertEqual((summary['orders'],summary['income'],summary['older']),(0,0,0))
        self.assertEqual((summary['partial'],summary['partialOlder'],summary['partialLongest'],
                          summary['partialUnverified']),(2,1,15,1))
        self.assertTrue(all(r[7] is None for r in aging['rows']))
        signals=operations_status.signals(dict(unposted=summary,carePending=0,missingSku=0,days=[],balance=None),
                                           dict(returns={'rows':[]},cash={'rows':[]}))
        self.assertEqual(len(signals),1)
        self.assertEqual(signals[0]['tab'],'aging')
        self.assertIn(signals[0]['query'],aging['rows'][0][12])
        self.assertNotIn(signals[0]['query'],aging['rows'][1][12])

    def test_search_uses_payment_and_previous_day_but_validates_original_confirmation(self):
        self.order('later',status='已发货')
        self.order('night',status='已发货')
        self.settle()
        earlier=self.date-dt.timedelta(days=4)
        with self.db:
            self.db.execute('create table payment_orders(mid,sn,paid_at,deal_at)')
            self.db.execute("insert into payment_orders values(1,'later',?,?)",
                            (str(earlier)+'T00:30:00+08:00',self.day+'T12:00:00+08:00'))
            self.db.execute("insert into payment_orders values(2,'later',?,?)",
                            ('2020-01-01T00:30:00+08:00',self.day+'T12:00:00+08:00'))
        ordered={'later':earlier-dt.timedelta(days=1),'night':self.date-dt.timedelta(days=1)}
        ranges=[]
        def fetch(_cdp,_path,params,*args):
            low,high=params['groupStartTime'],params['groupEndTime']
            ranges.append((low,high))
            return {sn:dict(order_sn=sn,pay_status=2,confirm_time=midnight(self.date)+12*3600,
                            order_time=midnight(day)+23*3600,order_status_str='已发货')
                    for sn,day in ordered.items() if low<=midnight(day)+23*3600<=high}
        with patch('collect_details.resolve_mall_id'),patch('incremental_collect.merchant_pages',side_effect=fetch),patch('time.sleep'):
            check.collect(self.root,None,1,self.date)
        self.assertEqual(self.db.execute('select count(*) from order_recheck').fetchone()[0],2)
        self.assertEqual(min(a for a,b in ranges),midnight(ordered['later']))
        self.assertEqual(max(b for a,b in ranges),midnight(self.date)+86399)
        self.assertTrue(all(x[1]<y[0] for x,y in zip(sorted(ranges),sorted(ranges)[1:])))

    def test_rejected_search_never_pretends_unreturned_orders_were_checked(self):
        self.order('missing',status='已发货')
        self.settle()
        with patch('collect_details.resolve_mall_id'),patch('incremental_collect.merchant_pages',return_value={}),patch('time.sleep'):
            with self.assertRaisesRegex(ValueError,'部分待核回款订单尚未返回'):
                check.collect(self.root,None,1,self.date)
        self.assertFalse(self.db.execute("select * from order_recheck").fetchall())

    def test_verified_match_skips_unused_older_lookup_window(self):
        self.order('found',status='已发货')
        self.settle()
        earlier=self.date-dt.timedelta(days=5)
        with self.db:
            self.db.execute('create table payment_orders(mid,sn,paid_at,deal_at)')
            self.db.execute("insert into payment_orders values(1,'found',?,?)",
                            (str(earlier)+'T23:30:00+08:00',self.day+'T12:00:00+08:00'))
        order=dict(order_sn='found',pay_status=2,confirm_time=midnight(self.date)+12*3600,order_status_str='已发货')
        with patch('collect_details.resolve_mall_id'),patch('incremental_collect.merchant_pages',
                return_value={'found':order}) as fetch,patch('time.sleep'):
            check.collect(self.root,None,1,self.date)
        self.assertEqual(fetch.call_count,1)
        self.assertEqual(self.db.execute('select count(*) from order_recheck').fetchone()[0],1)
