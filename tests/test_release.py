import datetime as dt
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'work'))
import daily_sync
import native_web
import profit_import
import profit_store
import serve_dashboard
from profit_refresh import report_range


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db=Path(folder.name)/'pdd.db'
        mock=patch.object(profit_store,'DB',self.db)
        mock.start()
        self.addCleanup(mock.stop)
        self.c=profit_store.connect()
        self.addCleanup(self.c.close)
        self.c.executescript('create table detail_daily(mall_id int);insert into detail_daily values(5);')
        self.order={'订单号':'SN','订单成交时间':'2026-12-02 11:00:00','订单状态':'已成交',
                    '样式ID':'SKU','商品':'示例','商品规格':'规格','商品数量(件)':'1','商品id':'1','商家实收金额(元)':'0.00'}

    def save(self, rows, mid=5):
        profit_import.save_orders(rows,'2026-12-01','2026-12-11',mid)

    def test_matched_zero_not_blank_and_missing_previous(self):
        self.save([self.order])
        self.save([self.order])
        for rows in ([],[self.order,self.order],[dict(self.order,**{'商家实收金额(元)':''})]):
            with self.assertRaises(ValueError):self.save(rows)
        with self.assertRaises(ValueError):self.save([self.order],7)
        self.assertEqual(tuple(self.c.execute('select count(*),sum(income) from p_sale').fetchone()),(1,0))

    def test_failed_refund_does_not_remove_paid_orders(self):
        self.save([self.order])
        r=dict(orderSn='SN',afterSalesTitle='退款成功',refundAmount=123,closeTime=1796400000)
        with self.c:
            profit_import.save_refunds(self.c,5,{'1':r},'2026-12-01','2026-12-11')
        with self.assertRaises(ValueError),self.c:
            profit_import.save_refunds(self.c,5,{'1':dict(r,refundAmount=100)},'2026-12-01','2026-12-11')
        self.assertEqual(self.c.execute('select cents from p_ref').fetchone()[0],123)
        self.assertEqual(self.c.execute('select count(*) from p_sale').fetchone()[0],1)

    def test_no_stale_or_filtered_report(self):
        now=dt.datetime.fromisoformat('2026-12-12T15:28:00+08:00')
        text='生成报表时间：2026-12-12 15:27 拼单成功时间 2026-09-13 15:26 到 2026-12-12 15:26 订单状态 全部 售后状态 全部 商品ID 全部 订单编号 全部'
        self.assertEqual(report_range(text,now),('2026-09-14','2026-12-11'))
        for s in (text.replace('15:27','10:27'), text.replace('全部','部分')):
            with self.assertRaises(ValueError):report_range(s,now)

    def test_stage_failure_keeps_running(self):
        seen=[]
        def simulate(args):
            seen.append(args[0])
            if args[0]=='profit-refresh':raise OSError()
        with patch.object(serve_dashboard,'run_stage',simulate),patch.object(serve_dashboard,'persist'),patch.dict(serve_dashboard.state):
            serve_dashboard.sync_stages(True,False)
            self.assertEqual(seen,['details','profit-refresh','refund-refresh','quick-sync','phase-data','report'])
            self.assertFalse(serve_dashboard.state['ok'])

    def test_order_export_stage_never_stores_page_contents_and_clears_on_recovery(self):
        import profit_refresh
        def fail(shop,step):
            step[0]='读取订单文件'
            raise ValueError('private raw content')
        with patch.object(profit_refresh.CM,'find_shop',return_value={'mall_id':5}), \
             patch.object(profit_refresh,'DATA',self.db.parent), \
             patch.object(profit_refresh,'_refresh',side_effect=fail) as work, \
             patch('business_ledger.mark') as mark:
            with self.assertRaises(ValueError):profit_refresh.refresh()
            mark.assert_called_once_with(self.db.parent,5,'order_export','error','官方订单报表：读取订单文件未通过。')
            work.side_effect=None
            profit_refresh.refresh()
            mark.assert_called_with(self.db.parent,5,'order_export','ok','')

    def test_timer_avoids_busy_shops(self):
        with patch.object(daily_sync,'request',return_value={'busy':True}) as req:
            self.assertEqual(daily_sync.refresh('a'*32),'busy')
            self.assertEqual(req.call_count,1)

    def test_shop_status_must_match_the_completed_run(self):
        import merchant_console
        folder=self.db.parent
        snapshot=dict(revision=3,busy=False,ok=False,failed=['A'],finished='end',message='short')
        info=dict(snapshot,message='explanation',notices=['notice'])
        shop=dict(status='ready',id=folder.name,mall=5,label='demo')
        with patch.object(serve_dashboard.account_manager,'BASE',folder.parent), \
             patch.object(serve_dashboard.account_manager,'get',return_value=shop), \
             patch.object(merchant_console,'fetch',return_value=dict(sync=info)) as fetch:
            view=serve_dashboard.status_view(snapshot,folder)
            self.assertEqual(view['message'],'explanation')
            self.assertEqual(snapshot['message'],'short')
            fetch.assert_called_once_with(folder.resolve(),5,'demo','summary')
            for k,v in [('revision',4),('finished','other'),('failed',['B']),('busy',True)]:
                self.assertEqual(serve_dashboard.status_view(dict(snapshot,**{k:v}),folder)['message'],'short')
            shop['id']='another'
            self.assertEqual(serve_dashboard.status_view(snapshot,folder),snapshot)

    def test_overview_no_partial_totals(self):
        rows=[dict(id=k*32,status='ready',mall=i,label=k) for i,k in enumerate('ab')]
        def valid(n):
            return dict(selected={'2026-12-10':dict(profit=n,estimated=False,gaps=[])},incremental={'stamp':''})
        with patch.object(native_web.accounts,'listing',return_value=rows),patch.object(profit_store,'data',side_effect=[valid(50),valid(25),valid(50),ValueError()]):
            self.assertEqual(native_web.overview('2026-12-10')['total'],75)
            self.assertIsNone(native_web.overview('2026-12-10')['total'])
