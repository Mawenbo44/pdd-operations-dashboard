"""An already verified refund must not be charged again while cash is posting."""
import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import incremental_profit
import payment_evidence
import receivable_check
import test_refund_profit


class OpenSettlement(unittest.TestCase):
    def setUp(self):
        f=self.f=test_refund_profit.RefundProfit()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.cash=f.ledger
        self.today=dt.datetime.now(ledger.TZ).date()
        self.date=str(self.today)
        self.yesterday=str(self.today-dt.timedelta(days=1))
        self.open='已发货，退款成功'
        self.delivered='已收货，退款成功'
        self.prior=self.yesterday+'T06:00:00+08:00'
        self.at=ledger.stamp()
        self.live={
            'payment':[self.date,'a',300,'交易收入','交易收入','交易收入-订单收入'],
            'principal':[self.date,'a',-90,'退款','退款','交易退款-订单退款']}
        f.report(f.b,90,1)
        f.case('one',f.b,90)
        payment_evidence.init(self.cash)
        receivable_check.init(self.cash)
        with self.cash as db:
            db.execute("update cases set order_amount=300")
            db.execute("""insert into parts(mid,sn,day,line,paid,platform,received,status,qty,checked)
                values(1,'a',?,1,300,0,300,?,1,?)""",(f.a,self.open,self.prior))
            db.execute("""insert into payment_orders(mid,sn,deal_at,shipped,buyer,platform,income,status,checked)
                values(1,'a',?,?,300,0,300,?,?)""",(f.a+' 09:00:00',f.a+' 11:00:00',self.open,self.prior))
            db.execute("insert into order_recheck values(1,'a',?,?,300)",(self.prior,self.open))
            ledger.record(db,1,'bills',{str(self.today-dt.timedelta(days=i)):0 for i in (1,2)})
        self.enterContext(patch('payment_reconciliation.read_checked',return_value={f.a:dict(verified=True)}))
        self.assertEqual(self.result()['receivableRefunds'],{'one':('a',90)})

    def result(self):
        return self.f.results()[0][self.f.b]

    def settlement(self):
        with self.cash as db:
            receivable_check.save_checks(db,[(1,'a',self.at,self.delivered,300)])
        ledger.save_bills(self.cash,1,self.today,self.today,self.live,
                          {bid:dict(createdAt=incremental_profit.midnight(self.today)) for bid in self.live})
        self.cache=dict(mid=1,stamp=ledger.stamp(),since=self.date,through=self.date,bill_days=[self.date],
                        order_days=[],refund_days=[],bills=self.live,refunds={},sales={})
        incremental_profit.save_cache(self.f.root,self.cache)

    def test_shipping_debit_neither_blocks_accrual_nor_replaces_principal(self):
        f=self.f
        f.bill('postage',f.b,-7,desc='售后费用-运费补偿')
        with self.cash as db:ledger.record(db,1,'bills',{f.b:1})
        day=self.result()
        self.assertEqual((day['refund'],day['other']),(90,7))
        self.assertEqual(day['receivableRefunds'],{'one':('a',90)})
        with self.cash as db:db.execute("update bills set description='售后费用-运费补偿异常'")
        self.assertFalse(self.result().get('receivableRefunds'))

    def test_same_day_shipping_is_separate_from_open_pair(self):
        self.live['postage']=[self.date,'a',-7,'退款','退款','售后费用-运费补偿']
        self.settlement()
        self.assertEqual(self.result()['receivableRefunds'],{'one':('a',90)})
        self.assertEqual(self.f.results()[0][self.date]['other'],7)

    def test_same_principal_before_during_and_after_settlement(self):
        self.settlement()
        f=self.f
        with self.cash as db:
            receivable_check.save_checks(db,[(1,'a',self.at,self.delivered,300)])
        day=self.result()
        self.assertEqual(day['refund'],90)
        self.assertEqual(day['receivableRefunds'],{'one':('a',90)})
        self.assertTrue(f.results()[0][self.date]['estimated'])
        self.assertNotIn(self.date,ledger.closed_bill_reports(f.root,1,self.today))
        # A closed statement replaces the accrual, never the date of the refund.
        next_day=self.today+dt.timedelta(days=1)
        class Clock(dt.datetime):
            @classmethod
            def now(cls,tz=None):
                return cls.combine(next_day,dt.time(5),ledger.TZ).astimezone(tz)
        with patch.object(dt,'datetime',Clock):
            self.assertEqual(self.result()['refund'],90)
            with self.cash as db:
                ledger.record(db,1,'bills',{self.date:2})
                ledger.record(db,1,'refunds',{self.date:0})
            posted=f.results()[0]
            self.assertEqual(posted[f.b]['refund'],90)
            self.assertNotIn('receivableRefunds',posted[f.b])
            self.assertFalse(posted[self.date]['refundGap'])

    def test_next_export_already_shows_delivery_when_morning_sync_runs(self):
        import ledger_import, profit_store, test_payment_evidence
        f=self.f
        order=test_payment_evidence.order('a',f.a,f.a,self.delivered,'3.00','0','3.00')
        order.update({'发货时间':f.a+' 11:00:00','确认收货时间':self.date+' 00:00:00',
                      '商品数量(件)':'1','商品总价(元)':'3.00','多多支付立减金额(元)':'0'})
        with self.cash as db:
            db.execute("update parts set gid='1',sku='2',spec='规格',total=300,line=0")
            db.execute("update payment_orders set deal_at=?,shipped=?,paid_at=?",
                       (f.a+'T10:00:20+08:00',f.a+'T11:00:00+08:00',f.a+'T09:35:20+08:00'))
        self.assertEqual(self.result()['refund'],90)
        with patch.object(profit_store,'DB',f.root/'pdd.db'):
            ledger_import.order_snapshot(f.root,1,[order],f.a,f.a,payments=True)
        self.at=ledger.stamp()
        self.settlement()
        self.assertEqual(self.result()['refund'],90)
        self.assertEqual(self.result()['receivableRefunds'],{'one':('a',90)})
        # No status-only fallback if an individual amount or delivery date changes.
        with self.cash as db:db.execute("update payment_orders set received=?", (self.yesterday+'T00:00:00+08:00',))
        self.assertIsNone(self.result()['refund'])
        with self.cash as db:
            db.execute("update payment_orders set received=?", (self.date+'T00:00:00+08:00',))
            db.execute("update refund_shipments set buyer=301")
        self.assertIsNone(self.result()['refund'])

    def test_boundary_delivery_needs_its_own_history_before_carrying_the_refund(self):
        import ledger_import,profit_store,test_payment_evidence
        f=self.f
        shipped=test_payment_evidence.order('a',f.a,f.a,self.open,'3.00','0','3.00')
        shipped.update({'发货时间':f.a+' 11:00:00','商品数量(件)':'1','商品总价(元)':'3.00',
                        '多多支付立减金额(元)':'0','邮费(元)':'0','店铺优惠折扣(元)':'0'})
        self.enterContext(patch.object(profit_store,'DB',f.root/'pdd.db'))
        with self.cash as db:
            db.execute("update parts set gid='1',sku='2',spec='规格',total=300")
            db.execute("update payment_orders set deal_at=?,shipped=?,paid_at=?",
                       (f.a+'T10:00:20+08:00',f.a+'T11:00:00+08:00',f.a+'T09:35:20+08:00'))
        with patch.object(ledger,'stamp',return_value=self.prior):
            ledger_import.order_snapshot(f.root,1,[shipped],f.a,f.a,payments=True)
        delivered=dict(shipped,订单状态=self.delivered,确认收货时间=self.date+' 00:00:00')
        ledger_import.order_snapshot(f.root,1,[delivered],f.b,f.b,payments=True)
        self.assertEqual(db.execute('select checked from parts').fetchone()[0],self.prior)
        self.at=ledger.stamp()
        self.settlement()
        self.assertEqual(self.result()['receivableRefunds'],{'one':('a',90)})
        with db:db.execute("delete from changes")
        self.assertIsNone(self.result()['refund'])

    def test_wrong_or_incomplete_open_pair_does_not_carry_an_accrual(self):
        self.settlement()
        original=self.cache.copy()
        for change in ('no_payment','no_debit','extra','penny','refund_penny','wrong_order',
                       'different_day','wrong_kind','unknown','missing_coverage','future','new_claim','prior_live_only'):
            with self.subTest(change=change):
                from copy import deepcopy
                cache=deepcopy(original)
                rows=cache['bills']
                if change=='no_payment':del rows['payment']
                if change=='no_debit':del rows['principal']
                if change=='extra':rows['again']=list(rows['principal'])
                if change=='penny':rows['payment'][2]+=1
                if change=='refund_penny':rows['principal'][2]+=1
                if change=='prior_live_only':rows['prior']=[self.f.a,*rows['payment'][1:]]
                if change=='wrong_order':rows['principal'][1]='b'
                if change=='different_day':rows['principal'][0]=self.yesterday
                if change=='wrong_kind':rows['principal'][3]='其他'
                if change=='unknown':rows['payment'][5]='其他收入'
                if change=='missing_coverage':cache['bill_days']=[]
                if change=='future':cache['stamp']='2099-01-01T00:00:00+08:00'
                if change=='new_claim':cache['refunds']['two']=[self.date,self.date,'a',2,'退款成功']
                incremental_profit.save_cache(self.f.root,cache)
                self.assertIsNone(self.result()['refund'])

    def test_even_matching_snapshots_need_original_status_exact_values_and_coverage(self):
        self.settlement()
        for sql in ("delete from order_recheck_history","update order_recheck_history set received=299",
                    "update order_recheck set status='待发货'","update order_recheck set received=299",
                    "update order_recheck set checked='2099-01-01T00:00:00+08:00'",
                    "update source_days set n=4 where source='bills' and n=2",
                    "update parts set checked=null","delete from bills where kind='退款'"):
            with self.subTest(sql=sql):
                with self.cash as db:
                    # Each change is committed so the independent reader sees it.
                    table=sql.split()[2 if sql.startswith('delete') else 1]
                    before=list(db.execute('select * from '+table))
                    db.execute(sql)
                try:
                    import profit_store
                    day=profit_store.data(self.f.root,1)['incremental']['days'][self.f.b]
                    self.assertIsNone(day['refund'])
                finally:
                    with self.cash as db:
                        db.execute('delete from '+table)
                        db.executemany('insert into '+table+' values ('+','.join('?'*len(before[0]))+')',before)

    def test_two_channels_agreeing_on_a_wrong_amount_is_still_rejected(self):
        self.settlement()
        for bid in ('principal','payment'):
            with self.subTest(bid=bid):
                self.live[bid][2]+=1
                with self.cash as db:db.execute('update bills set amount=amount+1 where bid=?',(bid,))
                incremental_profit.save_cache(self.f.root,self.cache)
                self.assertIsNone(self.result()['refund'])
                with self.cash as db:db.execute('update bills set amount=amount-1 where bid=?',(bid,))
                self.live[bid][2]-=1
