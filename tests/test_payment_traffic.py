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
