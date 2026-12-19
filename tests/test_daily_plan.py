"""Bound shop schedule. Verify the exact work requested, including on retries."""
import datetime as dt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import collect_details as details
import detail_store
import incremental_collect as incremental
import serve_dashboard as server


class DailyPlan(unittest.TestCase):
    def setUp(self):
        self.today=dt.datetime.now(ledger.TZ).date()
        self.yesterday=self.today-dt.timedelta(days=1)
        tmp=self.enterContext(tempfile.TemporaryDirectory())
        self.root=Path(tmp)
        self.enterContext(patch.dict(server.state))
        self.enterContext(patch.object(server,'persist'))

    def stages(self,missing,*,blocked=False,pending=None,stage_name='details'):
        calls=[]
        def stage(args):
            calls.append(args)
            if pending and args[0]==stage_name:
                raise subprocess.CalledProcessError(pending,args)
        def due(folder,today,*,respect_interval=True):
            self.assertEqual(today,self.today)
            return missing and ['profit-refresh'] not in calls and not (respect_interval and blocked)
        with patch.object(server,'run_stage',side_effect=stage), \
             patch.object(server,'needs_order_refresh',side_effect=due), \
             patch.object(server,'needs_trade_refresh',return_value=bool(pending)), \
             patch.object(server,'needs_discount_refresh',return_value=False):
            server._run_stages('daily',False,self.root,'每日采集',None,None)
        return calls

    def test_only_missing_official_order_export_and_no_rolling_refund_refresh(self):
        for missing in (True,False):
            with self.subTest(missing=missing):
                calls=self.stages(missing)
                self.assertEqual(calls[0],['details','--shop','新店铺','--start',str(self.yesterday),
                        '--end',str(self.yesterday),'--daily'])
                wanted=[['profit-refresh']] if missing else []
                self.assertEqual(calls[1:],wanted+[['quick-sync','--daily'],['phase-data','--daily'],['report']])
                self.assertTrue(server.state['ok'])
        full=[cmd for _,cmd in server.plan(self.today,True,False)]
        self.assertEqual(full[0][-2:],['--backfill-days','89'])
        self.assertEqual(full[1:3],[['profit-refresh'],['refund-refresh']])

    def test_cooling_order_export_is_neither_retried_nor_reported_as_complete(self):
        calls=self.stages(True,blocked=True)
        self.assertNotIn(['profit-refresh'],calls)
        self.assertIn(['phase-data','--daily'],calls)
        self.assertFalse(server.state['ok'])
        self.assertIn('官方订单报表',server.state['failed'])

    def test_early_reauthorization_and_late_reports_still_run_other_sources(self):
        for code in (3,5):
            calls=self.stages(False,pending=code)
            self.assertEqual(calls[-1],['report'])
            self.assertIn(['phase-data','--daily'],calls)
            self.assertFalse(server.state['ok'])
            self.assertEqual(server.state['waiting'],code==3)

    def test_waiting_for_traffic_finishes_report_without_calling_it_success(self):
        calls=self.stages(False,pending=3,stage_name='phase-data')
        self.assertEqual(calls[-1],['report'])
        self.assertFalse(server.state['ok'])
        self.assertTrue(server.state['waiting'])
        self.assertIn('流量',server.state['message'])

    def test_targeted_daily_response_does_not_rewrite_its_neighbors(self):
        def item(date,cents=0):
            return dict(stateDate=str(date),payOrdrAmt=cents,payOrdrCnt=1,payOrdrUsrCnt=1,
                        payUvRto=1,sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)
        old=self.yesterday-dt.timedelta(days=1)
        db=detail_store.connect(self.root/'pdd.db')
        self.addCleanup(db.close)
        detail_store.save_daily(db,1,[item(old)])
        before=list(db.execute('select * from detail_daily'))
        rows=[item(old,500),item(self.yesterday,90),item(self.today,25)]
        with patch.object(details,'post',return_value=dict(dayList=rows)) as read, \
                patch.object(details,'resolve_mall_id',return_value=1):
            result=details._daily_windows(None,'测试',1,db,{self.yesterday},self.yesterday,targeted=True)
            self.assertEqual(read.call_args.args[3]['queryDate'],str(self.today))
            self.assertEqual(result,{self.yesterday:'complete'})
            self.assertEqual(before,list(db.execute('select * from detail_daily where state_date=?',(str(old),))))
            self.assertEqual(db.execute('select count(*) from detail_daily').fetchone()[0],2)
            read.return_value=dict(dayList=[item(old)])
            result=details._daily_windows(None,'测试',1,db,{self.yesterday},self.yesterday,targeted=True)
            self.assertEqual(result,{self.yesterday:'partial'})
            self.assertEqual(read.call_count,2)

    def test_before_0300_reauthorization_cannot_certify_a_placeholder(self):
        shop={'name':'测试','mall_id':1}
        at=dt.datetime.combine(self.today,dt.time(2,59),ledger.TZ)
        with patch.object(detail_store,'DB',self.root/'pdd.db'), \
             patch.object(detail_store,'now',return_value=at.isoformat()), \
             patch.object(details,'connect_shop',return_value=(Mock(),1)), \
             patch.object(details,'catalog',return_value=([],[],True)), \
             patch.object(detail_store,'save_catalog',return_value=True), \
             patch.object(details,'resolve_mall_id',return_value=1), \
             patch.object(details,'_promotion_days',return_value=({self.yesterday:'complete'},0)), \
             patch.object(details,'post') as read:
            result=details.collect_one(shop,self.yesterday,self.yesterday,daily=True)
            read.assert_not_called()
            self.assertTrue(details.awaiting_yesterday(result,at))
            self.assertFalse(details.awaiting_yesterday(result,at+dt.timedelta(minutes=2)))

    def test_repeated_daily_does_not_overwrite_verified_traffic(self):
        import traffic
        today=self.today
        class Clock(dt.datetime):
            @classmethod
            def now(cls,tz=None):
                return cls.combine(today,dt.time(5),ledger.TZ).astimezone(tz)
        verified=set(ledger.dates(today-dt.timedelta(days=89),self.yesterday))
        with patch.object(dt,'datetime',Clock), \
             patch.object(traffic,'verified_shop_flow',return_value=verified), \
             patch.object(traffic.peer_daily,'missing',return_value=False), \
             patch.object(traffic,'_mall_rows',return_value=[]) as read:
            traffic.collect(self.root,None,1,retry=True,gaps_only=True,only_shop=True)
            read.assert_not_called()
            verified.remove(str(self.yesterday))
            with self.assertRaises(ValueError):
                traffic.collect(self.root,None,1,retry=True,gaps_only=True,only_shop=True)
            self.assertEqual(read.call_count,1)

    def test_ad_account_query_windows_include_only_actual_gaps(self):
        import ad_ledger
        from contextlib import closing
        first=self.today-dt.timedelta(days=89)
        older=self.today-dt.timedelta(days=53)
        with closing(ledger.connect(self.root)) as db,patch.object(ad_ledger,'checked_days') as done:
            done.return_value=set(ledger.dates(first,self.yesterday))-{str(older),str(self.yesterday)}
            self.assertEqual(ad_ledger.outstanding(db,1,first,self.yesterday),
                             [(self.yesterday,self.yesterday),(older,older)])
            done.return_value.update((str(older),str(self.yesterday)))
            self.assertEqual(ad_ledger.outstanding(db,1,first,self.yesterday),[])
            done.return_value.clear()
            ranges=ad_ledger.outstanding(db,1,first,self.yesterday)
            self.assertEqual(len(ranges),3)
            self.assertEqual(sum((b-a).days+1 for a,b in ranges),89)

    def test_closed_cash_only_never_uses_today_or_probes_during_recovery(self):
        with patch.object(ledger,'allow_cash',return_value=False) as allowed, \
             patch.object(incremental,'read_bills',return_value={}) as read, \
             patch.object(details,'resolve_mall_id'):
            def request(mid=1):
                ledger.collect_cash(self.root,None,mid,0,self.yesterday,self.today,closed_only=True)
            request()
            read.assert_called_once_with(0,1,self.yesterday,self.yesterday,detail={})
            request()
            allowed.return_value=True
            request(2)
            self.assertEqual(read.call_count,1)
