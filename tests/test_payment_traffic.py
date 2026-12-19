"""Product traffic follows payment dates, even when groups complete on a later day."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import collection_report
import merchant_console
import payment_evidence
import test_payment_reconciliation as fixture


class PaymentTraffic(unittest.TestCase):
    def setUp(self):
        self.shop=shop=fixture.PaymentReconciliation()
        shop.setUp()
        self.addCleanup(shop.doCleanups)
        self.a,self.b=shop.a,shop.b

    def flow(self,day,sold,uid='1',uv=5):
        with self.shop.aux as db:
            db.execute("insert or replace into traffic values(1,?,?,?,?,?,?)",
                       (day,uid,uv,uv*2,sold,ledger.stamp()))
            if not uid:ledger.record(db,1,'traffic',{day:1})

    def display(self):
        report=collection_report.report(self.shop.root,1,'测试')
        self.daily={r[0]:r for r in report['tables']['daily']['rows']}
        self.assertEqual(len(report['tables']['traffic']['fields']),10)
        self.items={(r[0],r[1]):r for r in report['tables']['traffic']['rows']}
        return report

    def card(self,window=None):
        report=merchant_console.fetch(self.shop.root,1,'测试','decisions',window or (self.a,self.b))
        return next(c for c in report['cards'] if c['id']==8)

    def test_one_yuan_supplement_needs_owner_policy_and_each_original_row(self):
        import cost_book
        shop=self.shop
        shop.seed([(1,1),(0,0)])
        with shop.db,shop.aux:
            cost_book.schema(shop.db)
            shop.db.execute("update p_sale set goods='定制补运费差价',qty=3,income=300 where mid=1")
            shop.aux.execute("update parts set qty=3,paid=300,platform=0,received=300 where mid=1")
            shop.aux.execute("update payment_orders set buyer=300,platform=0,income=300")
            shop.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrAmt',3) where state_date=?",(self.a,))
        def marker():
            return self.display()['tables']['goods']['rows'][0][-1]
        self.assertNotIn('补差价',str(marker()))
        with shop.db:shop.db.execute("insert into p_cost_policy values(2,'supplementLink','1','all',?)",('{"denomination":100}',))
        self.assertNotIn('补差价',str(marker()))
        with shop.db:shop.db.execute("update p_cost_policy set mid=1")
        self.assertIn('补差价',str(marker()))
        with shop.aux:shop.aux.execute('update parts set qty=4')
        self.assertNotIn('补差价',str(marker()))

    def test_money_only_product_does_not_block_physical_traffic_or_count_as_units(self):
        import traffic
        shop=self.shop
        shop.seed([(1,1),(0,0)])
        with shop.db,shop.aux:
            shop.db.execute("update p_sale set goods='补收差价专用商品',qty=120 where mid=1")
            shop.aux.execute("update parts set qty=120 where mid=1")
            shop.aux.execute("insert into traffic values(1,?,'1',null,null,null,?)",(self.a,ledger.stamp()))
            shop.aux.execute("insert into parts(mid,sn,day,gid,sku,qty) values(2,'case-0-0',?,'1','sku',1)",(self.a,))
            shop.db.execute("insert into detail_goods(mall_id,goods_id,goods_name) values(1,2,'普通商品')")
        self.flow(self.a,0,'2')
        self.assertEqual(traffic.catalog(shop.root,1),['2'])
        report=self.display()
        self.assertEqual(report['saleTotals'][self.a],(1,120))
        self.assertEqual(set(self.items),{(self.a,'2')})
        self.assertEqual(self.items[self.a,'2'][7:9],[0,0])
        self.assertNotIn('商品支付件数待核',self.daily[self.a][1])
        for tab in ('products','goods'):
            item=report['tables'][tab]['rows'][0]
            self.assertEqual(item[-4],0)
            self.assertIn('补差价',item[-1])
        summary=merchant_console.fetch(shop.root,1,'测试','summary')
        self.assertEqual(summary['productTraffic']['goods'],1)
        self.assertEqual(summary['productTraffic']['adjustments'],1)
        self.assertEqual(summary['productTraffic']['lines'],1)
        self.assertEqual(shop.aux.execute("select count(*) from traffic where gid='1' and sold is null").fetchone()[0],1)
        self.assertEqual(shop.db.execute("select qty from p_sale where mid=1").fetchone()[0],120)

    def test_supplement_exclusion_requires_unambiguous_product_and_matching_books(self):
        import traffic
        shop=self.shop
        shop.seed([(2,2)])
        with shop.db,shop.aux:
            shop.db.execute("update p_sale set goods='补拍差价专用链接',qty=120 where mid=1")
            shop.aux.execute("update parts set qty=120 where mid=1")
        def catalog():return traffic.catalog(shop.root,1)
        self.assertEqual(catalog(),[])
        for db,change,restore in (
            (shop.aux,"update source_days set n=1 where source='orders'","update source_days set n=2 where source='orders'"),
            (shop.aux,"update parts set spec='blue'","update parts set spec='red'"),
            (shop.db,"update p_sale set goods='实物也可补差价' where sn='case-0-0'",
                     "update p_sale set goods='补拍差价专用链接'"),
            (shop.db,"update p_sale set income=119 where sn='case-0-1'","update p_sale set income=120"),
            (shop.aux,"update parts set qty=121 where sn='case-0-1'","update parts set qty=120"),
            (shop.aux,"update parts set sku='wrong'","update parts set sku='sku'"),
            (shop.aux,"update parts set received=119","update parts set received=120"),
            (shop.db,"insert into detail_goods(mall_id,goods_id,goods_name) values(1,1,'普通商品')",
                     "delete from detail_goods where mall_id=1 and goods_id=1")):
            with self.subTest(change=change):
                with db:db.execute(change)
                self.assertEqual(catalog(),['1'])
                with db:db.execute(restore)
                self.assertEqual(catalog(),[])

    def test_retry_asks_only_for_physical_goods_and_does_not_rewrite_shop_reports(self):
        import datetime as dt
        from unittest.mock import patch
        import traffic
        shop=self.shop
        shop.seed([(1,1)])
        day=str(dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=1))
        with shop.db,shop.aux:
            shop.db.execute("update p_sale set goods='补差价专用商品',qty=120 where mid=1")
            shop.aux.execute("update parts set qty=120 where mid=1")
            shop.db.execute("insert into detail_goods(mall_id,goods_id,goods_name) values(1,2,'正常商品')")
            shop.aux.execute("insert into traffic values(1,?,'1',null,null,null,?)",(day,ledger.stamp()))
            shop.aux.execute("insert into product_checks values(1,'1',?,'partial')",(ledger.stamp(),))
        self.flow(day,None,uid='',uv=10)
        def status():
            return shop.aux.execute("select status from source_state where mid=1 and source='product_traffic'").fetchone()[0]
        calls=[]
        def reply(cdp,shop,endpoint,body,validate,*,mid):
            calls.append(body['goodsId'])
            return dict(dayGoodsDetailList=[dict(statDate=day,goodsUv=1,goodsPv=2,
                payOrdrGoodsQty=0 if len(calls)>1 else None)])
        with (patch('collect_details.post',side_effect=reply),
              patch('collect_details.resolve_mall_id',return_value=1),patch('traffic.time.sleep'),
              patch('traffic._mall_rows',side_effect=AssertionError('shop flow cannot be refreshed'))):
            for expected in ('waiting','ok','ok'):
                traffic.collect(shop.root,None,1,retry=True,only_products=True)
                self.assertEqual(status(),expected)
            self.assertEqual(calls,[2,2])
            self.assertEqual(shop.aux.execute("select uv from traffic where gid=''").fetchone()[0],10)
            self.assertIsNone(shop.aux.execute("select sold from traffic where gid='1'").fetchone()[0])
            self.assertEqual(shop.aux.execute("select sold from traffic where gid='2'").fetchone()[0],0)

    def test_83_confirmed_deals_on_a_zero_payment_day_are_not_a_sales_gap(self):
        shop=self.shop
        rows=shop.seed([(83,0),(0,0)],cross=True,save=False)
        with shop.aux,shop.db:
            for row in rows[1:]:
                row.update({'订单状态':'已发货','订单成交时间':self.b+' 12:00:00','商家实收金额(元)':'1.20'})
                sn=row['订单号']
                shop.aux.execute("""insert into parts(mid,sn,line,day,gid,sku,spec,qty,paid,platform,received,status)
                        values(1,?,1,?,'1','sku','red',1,100,20,120,'已发货')""",(sn,self.b))
                shop.db.execute("""insert into p_sale(mid,sn,line,day,goods_id,sku,spec,qty,income)
                        values(1,?,?,?,'1','sku','red',1,120)""",(sn,sn,self.b))
            shop.db.execute("update p_loaded set rows=83 where mid=1 and kind='orders'")
            ledger.record(shop.aux,1,'orders',{self.a:0,self.b:83})
        payment_evidence.save(shop.root,1,rows,self.a,self.b)
        self.flow(self.a,83,uv=90)
        self.flow(self.b,0,uv=0)
        self.flow(self.b,None,uid='',uv=0)
        report=self.display()
        self.assertEqual(report['paymentProof'][self.b]['priorPaid'],83)
        self.assertEqual(self.items[self.a,'1'][4:9],[83,0,-83,83,0])
        self.assertEqual(self.items[self.b,'1'][4:9],[0,83,83,0,0])
        for day in (self.a,self.b):
            self.assertNotIn('商品',self.daily[day][1])
        self.assertTrue(report['availability'][self.b]['traffic'])
        self.assertEqual(self.daily[self.b][8:10],[0,0])
        card=self.card()
        self.assertEqual(card['status'],'稳定')
        self.assertIn('逐日与平台一致',card['evidence'])
        empty=self.card((self.b,self.b))
        self.assertIn('平台支付 0 件，按成交日计 83 件',empty['fact'])
        self.assertIn('逐日与平台一致',empty['evidence'])
        self.assertIn('暂不判断转化',empty['action'])

    def test_real_differences_are_not_offset_over_the_period_or_across_products(self):
        self.shop.seed([(1,0),(0,0)],cross=True)
        self.flow(self.a,0)
        self.flow(self.b,1)
        self.flow(self.a,1,'2',uv=1)
        self.display()
        self.assertEqual(self.items[self.a,'1'][4:9],[0,0,0,1,1])
        self.assertEqual(self.items[self.b,'1'][4:9],[1,1,0,0,-1])
        self.assertEqual(self.items[self.a,'2'][7:9],[0,-1])
        for day in (self.a,self.b):
            self.assertIn('商品销量有差异',self.daily[day][1])
        card=self.card()
        self.assertEqual(card['status'],'待核')
        self.assertIn('2 天支付件数不符',card['evidence'])

    def test_order_quantity_is_not_order_count_and_identity_must_match_both_books(self):
        shop=self.shop
        shop.seed([(1,0),(0,0)],cross=True)
        with shop.aux,shop.db:
            shop.aux.execute('update parts set qty=4 where mid=1')
            shop.db.execute('update p_sale set qty=4 where mid=1')
            shop.db.execute("""insert into p_sale(mid,sn,line,day,goods_id,sku,spec,qty,income)
                         values(2,'case-0-0','other',?,'2','sku','red',1,121)""",(self.b,))
        self.flow(self.a,4)
        self.flow(self.b,0)
        self.display()
        self.assertEqual(self.items[self.a,'1'][7:9],[4,0])
        for sql in ("goods_id='2',qty=4","goods_id='1',qty=3","qty=null","qty=4,income=119"):
            with self.subTest(sql=sql),shop.db:
                shop.db.execute('update p_sale set '+sql+' where mid=1')
                shop.db.commit()
                self.display()
                for day in (self.a,self.b):
                    self.assertEqual(self.items[day,'1'][7:9],[None,None])
                    self.assertIn('商品支付件数待核',self.daily[day][1])
        self.assertEqual(self.card()['status'],'待核')

    def test_unmapped_no_deal_refunds_cannot_be_counted_as_zero_paid_units(self):
        self.shop.seed([(2,1)])
        self.flow(self.a,2)
        report=self.display()
        self.assertTrue(report['paymentProof'][self.a]['verified'])
        self.assertEqual(self.items[self.a,'1'][7:9],[None,None])
        with self.shop.db,self.shop.aux:
            self.shop.db.execute("""insert into p_sale(mid,sn,line,goods_id,sku,qty,status)
                            values(1,'case-0-1','case-0-1','1','sku',1,'未成交，退款成功')""")
            self.shop.aux.execute("""insert into parts(mid,sn,line,gid,sku,qty,paid,platform,status,checked)
                            values(1,'case-0-1',1,'1','sku',1,100,20,'未成交，退款成功',?)""",(ledger.stamp(),))
        self.display()
        self.assertEqual(self.items[self.a,'1'][4:9],[2,1,-1,2,0])
        with self.shop.aux:
            self.shop.aux.execute("update parts set paid=99 where sn='case-0-1'")
        self.display()
        self.assertEqual(self.items[self.a,'1'][7:9],[None,None])

    def test_product_traffic_cannot_use_a_future_or_undated_report(self):
        self.shop.seed([(1,1)])
        self.flow(self.a,1)
        self.display()
        self.assertEqual(self.items[self.a,'1'][8],0)
        for ts in ('2099-02-01T12:00:00+08:00',self.b+'T09:00:00'):
            with self.subTest(ts=ts):
                with self.shop.aux as db:db.execute('update traffic set stamp=?',(ts,))
                self.display()
                self.assertIsNone(self.items[self.a,'1'][8])

    def test_unpublished_or_incomplete_sources_stay_unverified(self):
        self.shop.seed([(1,0),(0,0)],cross=True)
        self.flow(self.a,None)
        self.flow(self.b,0)
        self.flow(self.b,None,uid='',uv=0)
        with self.shop.aux:
            self.shop.aux.execute("update traffic set stamp=day||'T15:00:00+08:00' where gid='1'")
        self.display()
        self.assertIsNone(self.items[self.a,'1'][8])
        self.assertIsNone(self.items[self.b,'1'][8])
        with self.shop.aux:
            self.shop.aux.execute("delete from payment_orders")
        report=self.display()
        self.assertFalse(report['availability'][self.b]['traffic'])
        self.assertEqual(self.items[self.b,'1'][7:9],[None,None])

    def test_blank_platform_rows_only_block_days_with_activity_in_that_product(self):
        self.shop.seed([(1,0),(0,0)],cross=True)
        for day in (self.a,self.b):
            self.flow(day,None,uid='2',uv=0)
        self.display()
        for day in (self.a,self.b):
            self.assertEqual(self.items[day,'2'][4:],[None,0,None,0,None,'平台支付件数待补'])
            self.assertNotIn('商品支付件数待核',self.daily[day][1])
        for day in (self.a,self.b):
            self.flow(day,None,uid='1')
        self.display()
        for day in (self.a,self.b):
            self.assertIn('商品支付件数待核',self.daily[day][1])
        self.assertEqual(self.items[self.a,'1'][4:9],[None,0,None,1,None])
        self.assertEqual(self.items[self.b,'1'][4:9],[None,1,None,0,None])
