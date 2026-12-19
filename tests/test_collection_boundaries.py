"""One partial source must not invalidate another item's proven coverage."""
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import collect_details
import quick_sync
import traffic


class Clock(dt.datetime):
    @classmethod
    def now(cls,tz=None):
        return cls(2026,3,5,9,15,tzinfo=tz)


class CollectionBoundaries(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)
        self.db=ledger.connect(self.folder)
        self.addCleanup(self.db.close)
        traffic.init(self.db)
        for p in (patch.object(dt,'datetime',Clock),patch.object(traffic.time,'sleep'),
                  patch.object(traffic,'unpublished_for_retry',return_value=set()),
                  patch.object(traffic,'catalog',return_value=['1','2','3'])):
            p.start()
            self.addCleanup(p.stop)

    def test_shop_flow_reports_a_missing_day_and_retries_only_the_hole(self):
        hole='2026-02-28'
        def mall(cdp,mid,first,last,**_):
            return [dict(statDate=d,uv=3,pv=4) for d in ledger.dates(first,last) if d!=hole]
        with patch.object(traffic,'_mall_rows',mall):
            result=traffic.collect(self.folder,None,1,only_shop=True)
        self.assertEqual(result,dict(remaining=1,days=[hole]))
        with patch.object(traffic,'_mall_rows',return_value=[dict(statDate=hole,uv=4,pv=5)]):
            result=traffic.collect(self.folder,None,1,only_shop=True,retry=True,gaps_only=True)
        self.assertIsNone(result)
        self.assertEqual(len(traffic.verified_shop_flow(self.db,1,'2025-12-06','2026-03-04')),89)

    def test_partial_shop_window_keeps_each_committed_day(self):
        def mall(cdp,mid,first,last,**_):
            return [dict(statDate=d,uv=5,pv=1 if i==2 else 7)
                    for i,d in enumerate(ledger.dates(first,last))]
        with patch.object(traffic,'_mall_rows',mall),self.assertRaises(ValueError):
            traffic.collect(self.folder,None,1,only_shop=True)
        days=list(self.db.execute("select day,status from source_days where source='traffic' order by day"))
        self.assertEqual([r[1] for r in days[:3]],['complete','complete','failed'])
        self.assertEqual(self.db.execute("select count(*) from traffic where gid=''").fetchone()[0],2)

    def test_timeout_bad_payload_and_valid_product_are_independent(self):
        good=dict(dayGoodsDetailList=[dict(statDate='2026-03-04',goodsUv=2,goodsPv=3,payOrdrGoodsQty=0)])
        with (patch.object(collect_details,'resolve_mall_id',return_value=1),
              patch.object(collect_details,'post',side_effect=[TimeoutError(),{},good,good,good]) as post):
            traffic.collect(self.folder,None,1,only_products=True)
            self.assertEqual(dict(self.db.execute('select gid,status from product_checks')),
                             {'1':'failed','2':'failed','3':'latest'})
            self.assertEqual(self.db.execute("select status from source_state where source='product_traffic'").fetchone()[0],'waiting')
            traffic.collect(self.folder,None,1,only_products=True,retry=True)
            self.assertEqual([call.args[3]['goodsId'] for call in post.call_args_list],[1,2,3,1,2])
            self.assertEqual(self.db.execute("select status from source_state where source='product_traffic'").fetchone()[0],'ok')

    def test_identity_or_platform_limit_stops_before_next_product(self):
        for payload in (dict(goodsId=2,dayGoodsDetailList=[]),dict(mallId=2,dayGoodsDetailList=[]),
                        RuntimeError('auth: endpoint unavailable'),RuntimeError('frequency: endpoint unavailable')):
            with (self.subTest(payload=payload),patch.object(collect_details,'resolve_mall_id',return_value=1),
                  patch.object(collect_details,'post',side_effect=[payload]) as post):
                with self.assertRaises((RuntimeError,ValueError)):
                    traffic.collect(self.folder,None,1,only_products=True)
                self.assertEqual(post.call_count,1)

    def test_legacy_today_reads_yesterday_but_includes_only_today_confirmations(self):
        path=self.folder/'pdd.db'
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""create table p_loaded(mid,kind,hi);
               insert into p_loaded values(1,'orders','2026-03-04');
               create table profit_source(shop,id,kind,data);
               create table p_ref(mid,ref,status);""")
        start=int(dt.datetime(2026,3,5,tzinfo=ledger.TZ).timestamp())
        order=dict(order_time=start-60,goods_id=5,goods_amount=250,shipping_amount=0,
                   merchant_discount=10,goods_number=1,pay_status=2,order_status_str='已发货')
        rows=[dict(order,order_sn='overnight',confirm_time=start+60),
              dict(order,order_sn='old',confirm_time=start-30),
              dict(order,order_sn='later',order_time=(start+1)*1000,confirm_time=(start+180)*1000)]
        calls=[]
        def pages(cdp,name,url,args,*rest):
            calls.append(args)
            return rows if 'groupStartTime' in args else []
        with (patch.object(quick_sync.CM,'find_shop',return_value={'name':'测试'}),
              patch.object(quick_sync,'connect_shop',return_value=(Mock(),1)),
              patch.object(quick_sync,'connect',side_effect=lambda:sqlite3.connect(path)),
              patch.object(quick_sync,'stored_shop',return_value=1),patch.object(quick_sync,'pages',pages),
              patch.object(quick_sync,'resolve_mall_id'),patch.object(collect_details,'promotions',return_value=[])):
            quick_sync.run(today_only=True)
        self.assertEqual(calls[0]['groupStartTime'],start-86400)
        with closing(sqlite3.connect(path)) as db:
            items=json.loads(db.execute("select items from today_snapshot where day='2026-03-05'").fetchone()[0])
            self.assertEqual([(r['sn'],r['amount']) for r in items],[('overnight',240),('later',240)])
            self.assertEqual(db.execute("select count(*) from quick_cursor").fetchone()[0],0)
