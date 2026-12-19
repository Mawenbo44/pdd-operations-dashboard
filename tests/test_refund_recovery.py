"""Synthetic application-day repair through the real dual-ledger importer."""
import datetime as dt
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import collect_phase
import collect_details
import ledger_import
import profit_collect
import test_ledger_import
from incremental_profit import midnight


class Recovery(unittest.TestCase):
    def setUp(self):
        self.src=test_ledger_import.RefundImport()
        self.addCleanup(self.src.doCleanups)
        self.src.setUp()
        self.f=self.src.f
        self.today=dt.datetime.now(ledger.TZ).date()
        self.last=self.today-dt.timedelta(days=1)
        self.first=self.today-dt.timedelta(days=89)
        self.row=self.src.row
        self.cdp=Mock()
        self.shop=dict(name='合成',mall_id=1,cdp_port=1234)
        self.enterContext(patch.object(collect_details,'resolve_mall_id',return_value=1))

    def phase(self,*,daily=False,results=None):
        # The repair stage must use the real plan, not depend on a full import.
        stack=self.enterContext
        stack(patch.dict(os.environ,PDD_ACCOUNT_DIR=str(self.f.root)))
        stack(patch.object(collect_phase.account_manager,'get',return_value=dict(
            id=self.f.root.name,status='ready',mall='1',chrome=1234)))
        stack(patch.object(collect_phase.account_manager,'BASE',self.f.root.parent))
        stack(patch.object(collect_details.CM,'find_shop',return_value=self.shop))
        stack(patch.object(collect_details,'connect_shop',return_value=(self.cdp,1)))
        for module,method in ((ledger,'collect_cash'),(collect_phase.statement_sync,'repair_closed_days'),
                              (collect_phase.statement_sync,'collect_reports')):
            stack(patch.object(module,method))
        for module in ('refund_backfill','fund_view','ad_ledger','traffic','trade_display','archived_orders',
                       'receivable_check','promotion_goods','discount_evidence','competition','ops_sourcing',
                       'ops_reviews','retail_feed'):
            stack(patch.object(getattr(collect_phase,module),'collect'))
        stack(patch('launch_monitor.collect'))
        stack(patch('morning_review.repair_prior'))
        for source,value in (results or {}).items():
            fn=(collect_phase.statement_sync.collect_reports if source=='ad_report'
                else getattr(collect_phase,source).collect)
            fn.return_value=value
        return collect_phase.run(daily=True) if daily else collect_phase.run(repair=True)

    def test_phase_exposes_partial_sources_and_clears_only_after_coverage(self):
        self.src.collect()
        partial=dict(refund_backfill=dict(remaining=8),traffic=dict(remaining=2),
                     ad_report=dict(remaining=4,spend=1,performance=3))
        self.assertEqual(self.phase(daily=True,results=partial),1)
        def states():
            return {k:(s,t) for k,s,t in self.f.ledger.execute(
                'select source,status,msg from source_state where mid=1') if k in partial}
        for source,value in partial.items():
            status,msg=states()[source]
            self.assertEqual(status,'partial')
            self.assertIn(str(value['remaining']),msg)
        self.assertIn('效果',states()['ad_report'][1])
        self.assertEqual(self.phase(daily=True,results={k:dict(remaining=0) for k in partial}),0)
        self.assertEqual(states(),dict.fromkeys(partial,('ok','')))

    def test_unpublished_traffic_and_trade_are_waiting_not_ok_or_failed(self):
        self.src.collect()
        for results in (dict(traffic='waiting'),dict(trade_display='waiting'),
                        dict(traffic=dict(productPending=1,remaining=0))):
            self.assertEqual(self.phase(daily=True,results=results),3)
        self.assertEqual(self.phase(daily=True,results=dict(traffic='waiting',refund_backfill=dict(remaining=1))),1)

    def test_daily_prioritizes_closed_sources_and_leaves_research_to_repair(self):
        self.src.collect(self.row)
        with self.f.db:
            self.f.db.execute("delete from p_loaded where kind='refunds' and lo=?",(self.f.b,))
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])) as read:
            self.assertEqual(self.phase(daily=True),0)
            self.assertEqual(read.call_count,1)
            import morning_review
            morning_review.repair_prior.assert_called_once()
            for module in ('competition','ops_sourcing','ops_reviews','retail_feed'):
                getattr(collect_phase,module).collect.assert_not_called()
            for module in ('traffic','discount_evidence','refund_backfill','promotion_goods'):
                getattr(collect_phase,module).collect.assert_called_once()
            self.assertEqual(collect_phase.ad_ledger.collect.call_args.args[-1],self.last)
            self.assertTrue(ledger.collect_cash.call_args.kwargs['closed_only'])
            self.assertEqual(self.phase(),0)
            self.assertEqual(read.call_count,1)
            collect_phase.competition.collect.assert_called_once()

    def collect(self):
        import refund_recovery
        return refund_recovery.collect(self.f.root,self.cdp,self.shop,1,self.today)

    def cached(self,row):
        import incremental_profit
        incremental_profit.save_cache(self.f.root,dict(mid=1,stamp=ledger.stamp(),sales={},bills={},
            since=str(self.first),through=str(self.today),refund_days=[],refunds={'r':row}))

    def test_cached_only_application_is_not_a_zero_and_tracks_the_verified_close(self):
        import incremental_profit,refund_recovery
        self.src.collect()
        self.cached([self.f.b,None,'a',700,'待处理'])
        self.assertEqual(refund_recovery.due(self.f.root,1,self.today),{self.src.day})
        with patch.object(profit_collect,'post',return_value=dict(total=0,list=[])):
            with self.assertRaises(ValueError):self.collect()
        self.assertEqual(self.f.db.execute('select count(*) from p_ref').fetchone()[0],0)
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])) as read:
            self.collect()
            self.collect()
            self.assertEqual(read.call_count,1)
        quick=incremental_profit.read_cache(self.f.root,1)
        self.assertEqual(quick['refunds']['r'],[self.f.b,self.f.b,'a',700,'退款成功'])
        self.assertEqual(quick['refund_days'],[])
        self.assertEqual(tuple(self.f.db.execute('select day,cents from p_ref').fetchone()),(self.f.b,700))

    def test_old_pending_cache_and_new_official_close_agree_without_losing_one_cent_disputes(self):
        import incremental_profit
        self.src.collect(self.row)
        self.cached([self.f.b,None,'a',700,'待消费者处理'])
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])) as read:
            self.collect()
            self.collect()
            self.assertEqual(read.call_count,1)
            self.assertEqual(incremental_profit.read_cache(self.f.root,1)['refunds']['r'][4],'退款成功')
            for other in ([self.f.b,self.f.b,'a',701,'退款成功'],[self.f.b,None,'else',700,'待处理']):
                self.cached(other)
                with self.assertRaises(ValueError):self.collect()
                self.assertEqual(incremental_profit.read_cache(self.f.root,1)['refunds']['r'],other)
                self.assertEqual(self.f.db.execute('select cents from p_ref').fetchone()[0],700)

    def test_daily_live_preserves_aftercare_fields_without_certifying_an_open_day(self):
        import incremental_collect as ic, incremental_profit as ip, json
        self.src.collect()
        old=tuple(self.f.db.execute('select * from profit_scope').fetchone())
        row=dict(self.row,createdAt=midnight(self.today),closeTime=midnight(self.today),
                 mallId=1,unneeded='not retained')
        with patch.object(ic,'find_pdd_page',return_value=dict(url='https://mms.pinduoduo.com/',webSocketDebuggerUrl='mock')), \
                patch.object(ic,'resolve_mall_id',return_value=1),patch.object(ic,'CDP'), \
                patch.object(ic,'merchant_pages',side_effect=[{}, {'r':row}]), \
                patch.object(ic,'read_bills',return_value={}),patch.object(collect_details,'promotions',return_value=[]):
            live=ic.collect(self.f.root,1,1234,daily=True)
        self.assertEqual(live['errors'],[])
        self.assertEqual(live['refund_days'],[str(self.today)])
        self.assertEqual(ip.read_cache(self.f.root,1)['refunds']['r'][3],700)
        self.assertEqual(tuple(self.f.db.execute('select cents,kind from p_ref').fetchone()),(700,'退款'))
        self.assertEqual(tuple(self.f.ledger.execute('select amount,coupon from cases').fetchone()),(700,200))
        self.assertEqual(tuple(self.f.db.execute('select * from profit_scope').fetchone()),old)
        raw=json.loads(self.f.db.execute("select data from profit_source where kind='refunds'").fetchone()[0])
        self.assertNotIn('unneeded',raw)
        self.assertFalse(self.f.db.execute("select 1 from p_loaded where kind='refunds' and hi=?",(str(self.today),)).fetchone())
        self.assertEqual(ledger.verified_days(self.f.ledger,1,'refunds')[str(self.today)][:10],str(self.today))

    def test_phase_recovers_exactly_the_failed_day_and_checks_both_books(self):
        f=self.f
        self.src.collect(self.row)
        with f.db:
            f.db.execute("delete from p_loaded where kind='refunds' and lo=?",(f.b,))
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])) as read:
            self.assertEqual(self.phase(),0)
            self.assertEqual(read.call_count,1)
            body=read.call_args.args[3]
            self.assertEqual((body['startCreatedTime'],body['endCreatedTime']),
                             (midnight(self.src.day),midnight(self.src.day+dt.timedelta(days=1))-1))
            self.collect()
            self.assertEqual(read.call_count,1)
        self.assertEqual(tuple(f.db.execute("select rows from p_loaded where kind='refunds' and lo=?",(f.b,)).fetchone()),(1,))
        self.assertEqual(tuple(f.db.execute('select count(*),sum(cents) from p_ref').fetchone()),(1,700))
        self.assertEqual(tuple(f.ledger.execute('select count(*),sum(amount) from cases').fetchone()),(1,700))

    def test_today_and_full_collection_do_not_repeat_the_repair_phase(self):
        import serve_dashboard
        for name,only,want in [('repair',False,1),('review',False,0),(True,False,0),(False,True,0)]:
            with self.subTest(mode=name):
                stages=serve_dashboard.plan(self.today,name,only)
                self.assertEqual(sum(args==['phase-data','--repair'] for _,args in stages),want)

    def test_only_holes_in_the_trade_list_change_even_if_platform_returns_more(self):
        import detail_store, morning_review
        def report(day,n=0):
            return dict(stateDate=str(day),payOrdrAmt=n,payOrdrCnt=n,payOrdrUsrCnt=n,payUvRto=0,
                        sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)
        days=ledger.dates(self.first,self.last)
        detail_store.save_daily(self.f.db,1,[report(d) for d in days])
        hole=self.today-dt.timedelta(days=35)
        with self.f.db:self.f.db.execute("delete from detail_daily where state_date=?",(str(hole),))
        more=[report(hole),report(days[0],2),report(self.last,3),report(self.today,4)]
        with patch.object(collect_details,'post',return_value=dict(dayList=more)) as read:
            morning_review.repair_prior(self.f.root,self.cdp,1,self.today)
            morning_review.repair_prior(self.f.root,self.cdp,1,self.today)
            self.assertEqual(read.call_count,1)
            self.assertEqual(read.call_args.args[3]['queryDate'],str(hole+dt.timedelta(days=1)))
        import json
        rows=dict(self.f.db.execute('select state_date,payload from detail_daily'))
        self.assertEqual(set(rows),set(days))
        self.assertTrue(all(json.loads(v)['payOrdrAmt']==0 for v in rows.values()))
        with self.f.db:self.f.db.execute("delete from detail_daily where state_date=?",(str(hole),))
        for data in ([],[dict(report(hole),mallId=9)],[report(hole),report(hole)]):
            with self.subTest(response=data),patch.object(collect_details,'post',return_value=dict(dayList=data)):
                with self.assertRaises(ValueError):morning_review.repair_prior(self.f.root,self.cdp,1,self.today)
                self.assertFalse(self.f.db.execute("select * from detail_daily where state_date=?",(str(hole),)).fetchone())

    def test_missing_prior_trade_row_stays_pending_without_loop_or_neighbor_writes(self):
        import detail_store, morning_review
        def report(day):
            return dict(stateDate=str(day),payOrdrAmt=0,payOrdrCnt=0,payOrdrUsrCnt=0,
                        payUvRto=0,sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)
        a,b=self.today-dt.timedelta(days=12),self.today-dt.timedelta(days=9)
        detail_store.save_daily(self.f.db,1,[report(d) for d in ledger.dates(self.first,self.last)
                                            if d not in (str(a),str(b))])
        with patch.object(collect_details,'post',side_effect=[dict(dayList=[report(b)]),
                                                            dict(dayList=[report(a)])]) as read:
            with self.assertRaisesRegex(ValueError,'缺行 1 天'):
                morning_review.repair_prior(self.f.root,self.cdp,1,self.today)
            self.assertEqual(read.call_count,1)
            self.assertEqual(self.f.ledger.execute("""select day,status from source_days
                where source='trade_retry' and mid=1""").fetchall()[0][:],(str(a),'missing'))
            for _ in range(2):morning_review.repair_prior(self.f.root,self.cdp,1,self.today)
            self.assertEqual(read.call_count,2)
            self.assertEqual(read.call_args.args[3]['queryDate'],str(a+dt.timedelta(days=1)))
            self.assertFalse(self.f.ledger.execute("select * from source_days where source='trade_retry'").fetchall())

    def test_final_states_are_not_polled_daily_but_a_missing_book_still_is(self):
        import refund_recovery, incremental_collect
        statuses=('已撤销','售后单失败','换货补寄成功','退款关闭','确认完成补寄','已关闭','已完成')
        rows=[dict(self.row,id=str(i),afterSalesTitle='售后，'+status,closeTime=None)
              for i,status in enumerate(statuses)]
        self.src.collect(*rows)
        with self.f.ledger:
            self.f.ledger.execute("update source_days set stamp=? where day=? and source='refunds'",
                                  (str(self.last)+'T11:00:00+08:00',self.f.b))
        self.assertEqual(refund_recovery.due(self.f.root,1,self.today),set())
        cache=dict(mid=1,refund_days=[str(self.last)],refunds={
            str(i):[self.f.b,None,'a',700,state] for i,state in enumerate(statuses)})
        with patch.object(incremental_collect,'merchant_pages',return_value={}) as read:
            incremental_collect.collect_refunds(self.cdp,cache,self.today,self.today)
            self.assertEqual(read.call_count,1)
        with self.f.db:self.f.db.execute("delete from p_ref where ref='0'")
        self.assertEqual(refund_recovery.due(self.f.root,1,self.today),{self.src.day})
        with patch.object(profit_collect,'post',return_value=dict(total=len(rows),list=rows)) as read:
            self.collect()
            self.collect()
            self.assertEqual(read.call_count,1)

    def test_twelfth_conflict_cannot_starve_thirteenth_window(self):
        import refund_recovery
        self.src.collect()
        days=[self.last-dt.timedelta(days=i*2) for i in range(13)]
        with self.f.ledger as db:
            db.executemany("delete from source_days where mid=1 and source='refunds' and day=?",
                           [(str(d),) for d in days])
        apply=ledger_import.refund_snapshot
        def save(folder,mid,rows,first,last):
            if first!=days[-1]:raise ledger_import.RefundConflict('合成冲突')
            apply(folder,mid,rows,first,last)
        with patch.object(profit_collect,'post',return_value=dict(total=0,list=[])) as read, \
                patch.object(ledger_import,'refund_snapshot',side_effect=save):
            for n in (13,12):
                with self.assertRaisesRegex(ValueError,f'待补 {n} 天'):self.collect()
                self.assertEqual(read.call_count,12)
                read.reset_mock()
        self.assertEqual(refund_recovery.due(self.f.root,1,self.today),set(days[:-1]))
        with patch.object(profit_collect,'post',return_value=dict(total=0,list=[])):
            self.collect()
        self.assertFalse(refund_recovery.due(self.f.root,1,self.today))
        self.assertFalse(db.execute("select day from source_days where source='refund_retry'").fetchall())

    def test_daily_quota_excludes_old_applications_archive_cache_and_disputes(self):
        import refund_recovery
        self.src.collect()
        old=self.first-dt.timedelta(days=1)
        for i in range(15):
            day=old-dt.timedelta(days=2*i)
            key=str(i)
            row=dict(self.row,id=key,createdAt=midnight(day),closeTime=None,afterSalesTitle='已撤销')
            ledger_import.refund_snapshot(self.f.root,1,{key:row},day,day)
        with self.f.ledger as db:
            db.execute("update source_days set stamp=? where day<? and source='refunds'",
                       (str(self.last)+'T11:00:00+08:00',str(self.first)))
            db.execute("delete from cases where ref='1'")
            db.execute("""insert into import_conflicts values(1,'refunds','2','a',?,'冲突','[]','[]',?,?,null)""",
                       (str(old),ledger.stamp(),ledger.stamp()))
            db.execute("delete from source_days where source='refunds' and day=?",(str(self.first),))
        self.cached([str(old),None,'a',700,'处理中'])
        self.assertEqual(refund_recovery.due(self.f.root,1,self.today),{self.first})
        with patch.object(profit_collect,'post',return_value=dict(total=0,list=[])) as read:
            self.collect()
            self.collect()
            self.assertEqual(read.call_count,1)
            self.assertEqual(read.call_args.args[3]['startCreatedTime'],midnight(self.first))
        self.assertEqual(self.f.ledger.execute('select count(*) from import_conflicts where resolved is null').fetchone()[0],1)
        with patch.object(profit_collect,'post',return_value=dict(total=0,list=[])) as read:
            profit_collect.run()
            self.assertEqual(read.call_count,1)

    def test_old_open_case_and_missing_yesterday_but_never_today(self):
        import refund_recovery, refund_backfill
        self.src.collect()
        old=self.first-dt.timedelta(days=20)
        sn='110101-000000000000001'
        pending=dict(self.row,orderSn=sn,afterSalesTitle='待消费者寄货',createdAt=midnight(old),closeTime=None)
        ledger_import.refund_snapshot(self.f.root,1,{'r':pending},old,old)
        with self.f.ledger:
            self.f.ledger.execute("update source_days set stamp=? where day=? and source='refunds'",
                (str(self.last)+'T11:00:00+08:00',str(old)))
            self.f.ledger.execute("delete from source_days where day=? and source='refunds'",(str(self.last),))
        finished=dict(self.row,orderSn=sn,createdAt=midnight(old),closeTime=midnight(self.last)+59)
        self.assertEqual(refund_recovery.due(self.f.root,1,self.today),{self.last})
        with patch.object(profit_collect,'post',return_value=dict(total=0,list=[])) as read, \
             patch.object(collect_details,'post',return_value=dict(total=1,list=[finished])) as lookup:
            self.collect()
            refund_backfill.collect(self.f.root,self.cdp,1,self.first,self.last)
            self.collect()
            refund_backfill.collect(self.f.root,self.cdp,1,self.first,self.last)
            self.assertEqual(read.call_count,1)
            self.assertEqual(read.call_args.args[3]['startCreatedTime'],midnight(self.last))
            self.assertLess(read.call_args.args[3]['endCreatedTime'],midnight(self.today))
            self.assertEqual(lookup.call_count,1)
            self.assertEqual(lookup.call_args.args[3]['searchText'],sn)
        self.assertEqual(ledger.verified_days(self.f.ledger,1,'refunds')[str(old)][:10],str(self.last))
        self.assertEqual(tuple(self.f.ledger.execute('select opened,day,amount from cases').fetchone()),
                         (str(old),str(self.last),700))
        self.assertEqual(tuple(self.f.db.execute('select day,cents from p_ref').fetchone()),(str(self.last),700))

    def test_older_live_and_archived_applications_share_a_lookup_not_a_day(self):
        import incremental_profit, refund_backfill, refund_recovery
        self.src.collect()
        old=self.first-dt.timedelta(days=1)
        sn='110101-000000000000002'
        self.cached([str(old),None,sn,700,'处理中'])
        archived=dict(self.row,id='old',orderSn=sn,createdAt=midnight(old),closeTime=None,afterSalesTitle='处理中')
        ledger_import.refund_snapshot(self.f.root,1,{'old':archived},None,None)
        with self.f.ledger:self.f.ledger.execute("delete from cases where ref='old'")
        returned=[dict(archived,afterSalesTitle='已撤销'),
                  dict(self.row,orderSn=sn,createdAt=midnight(old),closeTime=midnight(self.last))]
        with patch.object(collect_details,'post',return_value=dict(total=2,list=returned)) as read:
            result=refund_backfill.collect(self.f.root,self.cdp,1,self.first,self.last)
            self.assertEqual((result['requested'],result['cases'],result['remaining']),(1,2,0))
            self.assertEqual(refund_backfill.collect(self.f.root,self.cdp,1,self.first,self.last)['remaining'],0)
            read.assert_called_once()
        self.assertEqual(refund_recovery.due(self.f.root,1,self.today),set())
        self.assertNotIn(str(old),ledger.verified_days(self.f.ledger,1,'refunds'))
        self.assertFalse(self.f.db.execute("select 1 from p_loaded where kind='refunds' and lo=?",(str(old),)).fetchone())
        self.assertEqual(dict(self.f.db.execute('select ref,status from p_ref')),{'old':'已撤销','r':'退款成功'})
        cache=incremental_profit.read_cache(self.f.root,1)
        self.assertEqual(cache['refunds'],{'r':[str(old),str(self.last),sn,700,'退款成功']})
        self.assertEqual(cache['refund_days'],[])

    def test_old_application_cannot_change_a_successful_cached_cent_or_search_unfiltered(self):
        import incremental_profit, refund_backfill
        self.src.collect()
        old=self.first-dt.timedelta(days=1)
        sn='110101-000000000000003'
        expected=[str(old),str(self.last),sn,700,'退款成功']
        self.cached(expected)
        revised=dict(self.row,orderSn=sn,createdAt=midnight(old),closeTime=midnight(self.last),refundAmount=701)
        with patch.object(collect_details,'post',return_value=dict(total=1,list=[revised])):
            with self.assertRaisesRegex(ValueError,'已记录增量'):
                refund_backfill.collect(self.f.root,self.cdp,1,self.first,self.last)
        self.assertEqual(incremental_profit.read_cache(self.f.root,1)['refunds']['r'],expected)
        self.assertFalse(self.f.db.execute('select 1 from p_ref').fetchone())
        self.assertFalse(self.f.ledger.execute('select 1 from cases').fetchone())
        self.cached([str(old),None,'',700,'处理中'])
        with patch.object(collect_details,'post') as read:
            result=refund_backfill.collect(self.f.root,self.cdp,1,self.first,self.last)
            self.assertEqual((result['requested'],result['remaining']),(0,1))
            read.assert_not_called()

    def test_failed_page_retry_is_separate_from_committed_zero_days(self):
        self.src.collect(self.row)
        with self.f.ledger:
            self.f.ledger.execute("delete from source_days where source='refunds' and day in (?,?)",
                                  (self.f.b,str(self.last)))
        with patch.object(profit_collect,'post',side_effect=[dict(total=0,list=[]),dict(total=2,list=[self.row]),
                                                          dict(total=3,list=[])]) as read:
            with self.assertRaisesRegex(ValueError,'分页总数变化'):self.collect()
            self.assertEqual(read.call_count,3)
        self.assertEqual(tuple(self.f.db.execute('select count(*),sum(cents) from p_ref').fetchone()),(1,700))
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])) as read:
            self.collect()
            self.assertEqual(read.call_count,1)
            self.assertEqual(read.call_args.args[3]['startCreatedTime'],midnight(self.src.day))

    def test_one_conflicting_application_does_not_starve_an_independent_window(self):
        self.src.collect(self.row)
        older=str(self.src.day-dt.timedelta(days=2))
        with self.f.ledger:
            self.f.ledger.execute("delete from source_days where source='refunds' and day in (?,?)",
                                  (older,self.f.b))
        with patch.object(profit_collect,'post',side_effect=[
                dict(total=1,list=[dict(self.row,refundAmount=701)]),dict(total=0,list=[])]) as read:
            with self.assertRaises(ValueError):self.collect()
            self.assertEqual(read.call_count,2)
        closed=ledger.verified_days(self.f.ledger,1,'refunds')
        self.assertIn(older,closed)
        self.assertNotIn(self.f.b,closed)
        self.assertEqual(self.f.db.execute('select cents from p_ref').fetchone()[0],700)
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])) as read:
            self.collect()
            self.assertEqual(read.call_count,1)
        self.assertIn(self.f.b,ledger.verified_days(self.f.ledger,1,'refunds'))

    def test_revised_amount_cannot_replace_archive_and_wrong_shop_stops_all_windows(self):
        self.src.collect(self.row)
        older=str(self.src.day-dt.timedelta(days=2))
        with self.f.ledger:
            self.f.ledger.execute('delete from cases')
            self.f.ledger.execute("delete from source_days where source='refunds' and day=?",(older,))
        with self.f.db:self.f.db.execute('delete from p_ref')
        for item in (dict(self.row,mallId=7),dict(self.row,refundAmount=701)):
            with self.subTest(item=item),patch.object(profit_collect,'post',side_effect=[
                    dict(total=1,list=[item]),dict(total=0,list=[])]) as read:
                with self.assertRaises(ValueError):self.collect()
                self.assertEqual(read.call_count,1 if 'mallId' in item else 2)
                self.assertFalse(self.f.db.execute('select * from p_ref').fetchone())
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])):
            self.collect()
        self.assertEqual(self.f.db.execute('select cents from p_ref').fetchone()[0],700)

    def test_lost_rows_do_not_convert_a_previously_observed_refund_to_zero(self):
        self.src.collect(self.row)
        with self.f.ledger:self.f.ledger.execute('delete from cases')
        with self.f.db:self.f.db.execute('delete from p_ref')
        for remove_archive in (False,True):
            if remove_archive:
                with self.f.db:self.f.db.execute("delete from profit_source where kind='refunds'")
            with self.subTest(lost_archive=remove_archive),patch.object(profit_collect,'post',
                    return_value=dict(total=0,list=[])):
                with self.assertRaises(ValueError):self.collect()
                self.assertNotIn(self.f.b,ledger.verified_days(self.f.ledger,1,'refunds'))
                self.assertEqual(self.f.db.execute(
                    "select rows from p_loaded where kind='refunds' and lo=?",(self.f.b,)).fetchone()[0],1)
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])):
            self.collect()
        self.assertEqual(self.f.db.execute('select cents from p_ref').fetchone()[0],700)
        self.assertIn(self.f.b,ledger.verified_days(self.f.ledger,1,'refunds'))

    def test_wrong_mall_empty_or_revised_history_cannot_clear_a_gap(self):
        self.src.collect(self.row)
        with self.f.db:
            self.f.db.execute("delete from p_loaded where kind='refunds' and lo=?",(self.f.b,))
        for rows in ([dict(self.row,mallId=8)],[],[dict(self.row,refundAmount=701)]):
            with self.subTest(rows=rows),patch.object(profit_collect,'post',return_value=dict(total=len(rows),list=rows)):
                with self.assertRaises(ValueError):self.collect()
                self.assertEqual(self.f.ledger.execute('select amount from cases').fetchone()[0],700)
                self.assertEqual(self.f.db.execute('select cents from p_ref').fetchone()[0],700)
                self.assertNotIn(self.f.b,{r[0] for r in self.f.db.execute("select lo from p_loaded where kind='refunds'")})
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])):
            self.collect()
        self.assertIn(self.f.b,ledger.verified_days(self.f.ledger,1,'refunds'))

    def test_missing_case_cannot_be_confirmed_as_zero_by_an_empty_page(self):
        self.src.collect(self.row)
        with self.f.ledger:self.f.ledger.execute('delete from cases')
        with patch.object(profit_collect,'post',return_value=dict(total=0,list=[])):
            with self.assertRaises(ValueError):self.collect()
        self.assertNotIn(self.f.b,ledger.verified_days(self.f.ledger,1,'refunds'))
        with patch.object(profit_collect,'post',return_value=dict(total=1,list=[self.row])):
            self.collect()
        self.assertEqual(self.f.ledger.execute('select amount from cases').fetchone()[0],700)
