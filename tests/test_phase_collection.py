import datetime as dt
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import ad_ledger
import business_ledger as ledger
import collect_phase
import collection_report
import daily_sync
import order_evidence
import serve_dashboard
import traffic
from incremental_profit import midnight


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        collect_phase.initialize(self.root)
        self.db=ledger.connect(self.root)
        self.addCleanup(self.db.close)
        self.d=dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=3)
        self.day=str(self.d)
        self.row={'订单号':'a','订单成交时间':self.day+' 08:00:00','订单状态':'待发货','商品数量(件)':'1',
            '商品id':'1','样式ID':'100','商品规格':'蓝','商品总价(元)':'3.02','用户实付金额(元)':'2.00',
            '平台优惠折扣(元)':'1.02','商家实收金额(元)':'3.02'}

    def test_bills_keep_verified_rows(self):
        def save(rows):
            ledger.save_bills(self.db,1,self.d,self.d,rows,{k:{} for k in rows})
        value={'x':[self.day,'a',302,'交易收入','交易收入','']}
        save(value)
        save(value)
        with self.assertRaises(ValueError):save({})
        self.assertIn(self.day,ledger.verified_days(self.db,1,'bills'))
        self.assertEqual(ledger.verified_days(self.db,2,'bills'),{})
        ledger.failure(self.db,1,'bills',self.d,self.d)
        self.assertFalse(ledger.verified_days(self.db,1,'bills'))
        self.assertEqual(self.db.execute('select amount from bills').fetchone()[0],302)

    def test_cash_request_crossing_midnight_does_not_close_last_day(self):
        prior=self.d-dt.timedelta(days=1)
        next_day=self.d+dt.timedelta(days=1)
        class Clock(dt.datetime):
            current=dt.datetime.combine(self.d,dt.time(23,59,59),ledger.TZ)
            @classmethod
            def now(cls,tz=None):
                return cls.current.astimezone(tz)
        def live(port,mid,start,end,*,detail):
            if Clock.current.date()==self.d:
                Clock.current+=dt.timedelta(seconds=2)
                return {}
            detail['last']={'createdAt':midnight(next_day)-1}
            return {'last':[self.day,'',-20,'技术服务费','技术服务费','']}
        with (patch.object(dt,'datetime',Clock),patch('collect_details.resolve_mall_id'),
              patch('incremental_collect.read_bills',side_effect=live) as read):
            ledger.collect_cash(self.root,None,1,0,prior,self.d)
            self.assertEqual(ledger.closed_bill_reports(self.root,1,next_day),{str(prior)})
            observed,attempt=self.db.execute("select stamp,attempt from source_days where day=?",(self.day,)).fetchone()
            self.assertEqual((observed[:10],attempt[:10]),(self.day,str(next_day)))
            ledger.collect_cash(self.root,None,1,0,prior,next_day)
            self.assertEqual(read.call_args.args[2:],(self.d,next_day))
            self.assertEqual(ledger.closed_bill_reports(self.root,1,next_day),{str(prior),self.day})
            self.assertEqual(tuple(self.db.execute("select day,amount from bills").fetchone()),(self.day,-20))

    def test_denied_cooldown_by_store(self):
        ledger.mark(self.root,1,'bills','denied','资金拒绝访问')
        with self.assertRaises(ledger.CashDenied):ledger.allow_cash(self.root,1)
        ledger.allow_cash(self.root,2)
        with self.db:self.db.execute('update source_state set stamp=?',(self.day+'T10:00:00+08:00',))
        ledger.allow_cash(self.root,1)

    def test_long_backfill_is_not_paged_through_realtime_cash(self):
        with patch('incremental_collect.read_bills',return_value={}) as read,patch('collect_details.resolve_mall_id'):
            ledger.collect_cash(self.root,None,1,0,self.d-dt.timedelta(days=89),self.d)
            read.assert_called_once_with(0,1,self.d,self.d,detail={})
            self.assertEqual(set(ledger.verified_days(self.db,1,'bills')),{self.day})
            read.reset_mock()
            start=self.d-dt.timedelta(days=1)
            ledger.collect_cash(self.root,None,2,0,start,self.d)
            read.assert_called_once_with(0,2,start,self.d,detail={})

    def test_only_realtime_denial_is_not_reported_as_failed_ads_or_orders(self):
        import subprocess
        def run(args):
            if args[0] in ('quick-sync','phase-data'):raise subprocess.CalledProcessError(4,args)
        with patch.object(serve_dashboard,'run_stage',run),patch.object(serve_dashboard,'persist'),patch.dict(serve_dashboard.state):
            serve_dashboard.sync_stages(True,False)
            self.assertEqual(serve_dashboard.state['failed'],['实时资金明细'])
            self.assertFalse(serve_dashboard.state['ok'])

    def test_labels(self):
        for detail,desc,expected in [('技术服务费返还','','技术服务费返还'),('退款退优惠券','','退款退券'),
             ('','售后费用-延迟发货','平台扣款·延迟发货'),('','其他收入-申诉补回','申诉补回'),
             ('','售后费用-运费补偿','平台运费补贴与服务费'),('','售后费用-售后补偿消费者','售后补偿'),
             ('','活动服务费','平台活动服务费'),('','','未分类')]:
            self.assertEqual(ledger.category('扣款',detail,desc),expected)

    def test_ad_account_expected_total_and_cutoff(self):
        tomorrow=str(self.d+dt.timedelta(days=1))
        self.assertFalse(ad_ledger.settled(self.day,tomorrow+'T10:59:59+08:00'))
        self.assertTrue(ad_ledger.settled(self.day,tomorrow+'T11:00:00+08:00'))
        row=[self.day.replace('-','/')+' 14:30:00','123','现金','支出','-3.00','9','推广支出']
        topup=[row[0],'55','现金','收入','50','59','现金充值']
        rows=[row,topup]
        for _ in range(2):ad_ledger.save(self.db,1,self.d,self.d,rows,2)
        with self.assertRaises(ValueError):ad_ledger.save(self.db,1,self.d,self.d,[],0)
        self.assertEqual(ledger.ad_days(self.db,1)[self.day]['cash'],300)
        self.assertIsNone(self.db.execute("select amount from ad_flow where category='充值'").fetchone()[0])
        ad_ledger.save(self.db,2,self.d,self.d,[],0)
        self.assertEqual(ledger.ad_days(self.db,2)[self.day]['cash'],0)
        self.assertEqual(ledger.ad_days(self.db,3),{})

    def test_multiline_and_status(self):
        def put(*lines):
            return order_evidence.parts(self.db,1,lines,self.day,self.day)
        put(self.row)
        second=dict(self.row,样式ID='101',商品规格='灰')
        self.assertEqual(put(self.row,second),{'a'})
        with self.assertRaises(ValueError):put(self.row,self.row)
        with self.assertRaises(ValueError):put(self.row)
        put(dict(self.row,订单状态='已发货'),dict(second,订单状态='已发货'))
        self.assertEqual(self.db.execute('select count(*) from changes').fetchone()[0],1)
        self.assertEqual(self.db.execute('select count(*) from parts').fetchone()[0],2)

    def test_refund_identity(self):
        case={'status':'退款成功','amount':250}
        tx=[('订单退款',-200),('退款退券',-50)]
        self.assertEqual(collection_report.split_refund(case,tx,True,True)[:2],(200,50))
        for unique,ok in [(False,True),(True,False)]:
            self.assertEqual(collection_report.split_refund(case,tx,unique,ok)[:2],(None,None))
        self.assertIsNone(collection_report.split_refund(case,tx+tx,True,True)[0])

    def test_cross_month(self):
        earlier=self.d-dt.timedelta(days=40)
        case=dict(orderSn='a',createdAt=midnight(earlier),afterSalesTitle='退款，处理中',refundAmount=202)
        order_evidence.cases(self.db,1,{'1':case},earlier,earlier)
        case.update(afterSalesTitle='退款成功',closeTime=midnight(self.d))
        order_evidence.cases(self.db,1,{'1':case},earlier,earlier)
        self.assertEqual(self.db.execute('select day from cases').fetchone()[0],self.day)
        with self.assertRaises(ValueError):order_evidence.cases(self.db,1,{},earlier,earlier)

    def test_traffic_blank(self):
        datum=dict(statDate=self.day,uv=0,pv=0)
        self.assertEqual(traffic.save(self.db,1,'',[datum],self.d,self.d),1)
        self.assertEqual(traffic.save(self.db,1,'',[dict(datum,uv=None)],self.d,self.d),0)
        self.assertEqual(self.db.execute('select uv from traffic').fetchone()[0],0)
        self.assertEqual(self.db.execute('select status from source_days').fetchone()[0],'partial')
        with self.assertRaises(ValueError):traffic.save(self.db,1,'',[dict(datum,uv=1)],self.d,self.d)

    def test_maintenance_plan(self):
        timer=Path(__file__).resolve().parents[1]/'deploy/systemd/pdd-operations-daily.timer'
        schedule=timer.read_text(encoding='utf-8').splitlines()
        self.assertEqual([line for line in schedule if line.startswith('OnCalendar=')],
                         ['OnCalendar=*-*-* 05:00:00 Asia/Shanghai'])
        plan=serve_dashboard.plan(self.d,'repair',False)
        self.assertEqual([args[0] for _,args in plan],['phase-data','report'])
        answers=[dict(busy=False,revision=1),{},dict(busy=False,revision=2,ok=True)]
        with patch.object(daily_sync,'request',side_effect=answers) as request:
            self.assertEqual(daily_sync.refresh('a'*32,True),'ok')
            self.assertEqual(request.call_args_list[1].args[-1],'/sync/repair')

    def test_activity_deposit_accepts_only_an_explicit_grade_suffix(self):
        from fund_view import activity_deposit
        for txt in ('1,230.40A档','1,230.40 元 B档','1230.40'):
            self.assertEqual(activity_deposit(txt),123040)
        self.assertEqual(activity_deposit('0.00'),0)
        for txt in ('待核','--','30.00 20.00','123.45扣款','1,20.50A档'):
            with self.assertRaises(ValueError):activity_deposit(txt)

    def test_report_wrong_mall_rejected(self):
        db=sqlite3.connect(self.root/'pdd.db')
        db.executescript("create table detail_daily(mall_id integer);insert into detail_daily values(2);")
        db.close()
        with self.assertRaises(ValueError):collection_report.report(self.root,1,'wrong')
