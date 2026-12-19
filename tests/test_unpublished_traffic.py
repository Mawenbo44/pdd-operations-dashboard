"""An off-sale product can be explicitly unpublished without a single imputed zero."""
from contextlib import ExitStack,closing
import sqlite3
import datetime as dt
import unittest
from unittest.mock import patch

import test_payment_reconciliation as fixture
import business_ledger as ledger
import collection_report
import detail_store
import merchant_console
import morning_review
import traffic


class OffSaleTraffic(unittest.TestCase):
    def setUp(self):
        class Clock(dt.datetime):
            @classmethod
            def now(cls,tz=None):
                return cls(2026,7,21,6,20,tzinfo=ledger.TZ).astimezone(tz)
        stack=ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(dt,'datetime',Clock))
        self.s=s=fixture.PaymentReconciliation()
        s.setUp()
        self.addCleanup(s.doCleanups)
        self.day=dt.date(2026,7,20)
        self.first=self.day-dt.timedelta(days=29)
        self.days=ledger.dates(self.first,self.day)
        s.days=self.days[-9:]
        s.a,s.b=s.days[-2:]
        s.seed([(1,1)]+[(0,0)]*6+[(1,1),(1,1)])
        with s.aux,s.db:
            s.aux.execute("update parts set gid='2' where day=?",(s.days[0],))
            s.db.execute("update p_sale set goods_id='2' where day=?",(s.days[0],))
        self.catalog(False)
        self.full=[dict(statDate=d,goodsUv=3,goodsPv=4,payOrdrGoodsQty=1,
                        payOrdrAmtCent=120,payOrdrAmt=1.2,payOrdrCnt=1) for d in self.days]
        self.off=[dict(r) for r in self.full]
        for r in self.off[-8:]:
            for k in r.keys()-{'statDate'}:r[k]=None
        self.calls=[]
        def reply(cdp,shop,endpoint,body,validate,*,mid):
            self.assertEqual((mid,endpoint),(1,traffic.GOODS))
            self.calls.append(body['goodsId'])
            return dict(dayGoodsDetailList=self.full if body['goodsId']==1 else self.off)
        stack.enter_context(patch('collect_details.post',side_effect=reply))
        stack.enter_context(patch('collect_details.resolve_mall_id',return_value=1))
        stack.enter_context(patch('traffic.time.sleep'))

    def catalog(self,active):
        from collect_details import GOODS_PATH
        goods=[dict(goods_id=g,is_onsale=int(g=='1' or active)) for g in ('1','2')]
        skus=[dict(goods_id=g,sku_id='sku'+g,quantity=4) for g in ('1','2')]
        self.assertTrue(detail_store.save_catalog(self.s.db,1,goods,skus,True,GOODS_PATH,'all'))

    def run_review(self):
        traffic.collect(self.s.root,None,1,retry=True,only_products=True)
        return self.s.aux.execute("select status from source_state where mid=1 and source='product_traffic'").fetchone()[0]

    def test_inactive_unpublished_is_separate_from_verified_and_reactivates(self):
        self.assertEqual(self.run_review(),'ok')
        self.assertFalse(morning_review.due(self.s.root,1,self.day)[2])
        self.assertEqual(traffic.verified_products(self.s.aux,1,self.day),{'1'})
        self.assertEqual(self.run_review(),'ok')
        self.assertEqual(self.calls,[1,2])
        before=collection_report.report(self.s.root,1,'测试')
        rows={r[0]:r for r in before['tables']['traffic']['rows'] if r[1]=='2'}
        self.assertEqual(len(rows),30)
        self.assertEqual(rows[self.days[-9]][2:5],[3,4,1])
        self.assertEqual(rows[self.days[-1]][2:5],[None,None,None])
        self.assertIsNone(rows[self.days[-1]][8])
        self.assertIn('当前已下架',rows[self.days[-1]][9])
        summary=merchant_console.fetch(self.s.root,1,'测试','summary')['productTraffic']
        self.assertEqual((summary['goods'],summary['unpublished'],summary['published'],summary['waiting']),(2,1,52,False))
        self.catalog(True)
        self.assertTrue(morning_review.due(self.s.root,1,self.day)[2])
        current=merchant_console.fetch(self.s.root,1,'测试','summary')['productTraffic']
        self.assertEqual((current['waiting'],current['unpublished']),(True,0))
        self.assertEqual(self.run_review(),'waiting')
        self.off[-1]=dict(self.full[-1],goodsUv=0,goodsPv=0,payOrdrGoodsQty=0,
                          payOrdrCnt=0,payOrdrAmtCent=0,payOrdrAmt=0)
        self.assertEqual(self.run_review(),'ok')
        self.assertEqual(self.calls,[1,2,2,2])
        after=collection_report.report(self.s.root,1,'测试')
        self.assertEqual(after['saleTotals'],before['saleTotals'])
        self.assertEqual(after['paymentProof'],before['paymentProof'])
        self.assertEqual(after['unpublishedProducts'],[])
        self.assertEqual(traffic.verified_products(self.s.aux,1,self.day),{'1','2'})

    def test_legacy_blank_time_is_repaired_only_by_a_fresh_explicit_blank(self):
        self.assertEqual(self.run_review(),'ok')
        db=self.s.aux
        query="select stamp,uv,pv,sold from traffic where mid=1 and gid='2' and day=?"
        old='2026-07-21T03:10:00'
        with db:
            db.execute("update traffic set stamp=? where mid=1 and gid='2' and day=?",(old,self.s.b))
        self.assertTrue(morning_review.due(self.s.root,1,self.day)[2])
        del self.off[-1]['goodsUv']
        self.assertEqual(self.run_review(),'waiting')
        self.assertEqual(tuple(db.execute(query,(self.s.b,)).fetchone()),(old,None,None,None))
        self.off[-1]['goodsUv']=None
        self.assertEqual(self.run_review(),'ok')
        self.assertEqual(tuple(db.execute(query,(self.s.b,)).fetchone()),(ledger.stamp(),None,None,None))
        self.assertFalse(morning_review.due(self.s.root,1,self.day)[2])
        self.assertEqual(self.calls,[1,2,2,2])

    def test_unpublished_status_alone_cannot_hide_missing_evidence(self):
        self.assertEqual(self.run_review(),'ok')
        for db,sql in (
            (self.s.aux,"delete from traffic where gid='2' and day=?"),
            (self.s.aux,"delete from traffic where gid='2' and day=date(?,'-19 day')"),
            (self.s.aux,"update traffic set sold=1 where gid='2' and day=?"),
            (self.s.aux,"update product_checks set checked=? where gid='2'"),
            (self.s.aux,"update payment_days set paid_n=0 where day=?"),
            (self.s.aux,"update source_days set n=0 where source='orders' and day=?"),
            (self.s.aux,"update parts set gid='2' where day=?"),
            (self.s.db,"update detail_runs set finished_at=? where kind='goods'"),
            (self.s.db,"update detail_runs set status='partial' where kind='skus' and ? is not null"),
            (self.s.db,"update detail_skus set goods_id='3' where goods_id='2' and ? is not null"),
            (self.s.db,"update detail_goods set source='manual' where goods_id='2' and ? is not null"),
            (self.s.db,"update detail_goods set is_onsale=null where goods_id='2' and ? is not null"),
            (self.s.db,"update detail_goods set mall_id=2 where goods_id='2' and ? is not null"),
            (self.s.db,"update p_sale set goods_id='2' where day=?"),
        ):
            with self.subTest(sql=sql),closing(sqlite3.connect(":memory:")) as original:
                db.backup(original)
                db.execute(sql,(str(self.day),))
                db.commit()
                self.assertTrue(morning_review.due(self.s.root,1,self.day)[2])
                original.backup(db)
                self.assertFalse(morning_review.due(self.s.root,1,self.day)[2])
        with self.s.aux,self.s.db:
            self.s.aux.execute("update parts set gid='2' where day=?",(self.s.b,))
            self.s.db.execute("update p_sale set goods_id='2' where day=?",(self.s.b,))
        self.assertEqual(self.run_review(),'waiting')
        self.assertTrue(morning_review.due(self.s.root,1,self.day)[2])

    def test_partial_malformed_delayed_or_unproven_reports_still_retry(self):
        off=self.off
        def change(last):
            return off[:-1]+[last]
        for rows in (off[1:],off[:-1],change({'statDate':str(self.day)}),
                     change(dict(off[-1],goodsUv='0')),change(dict(off[-1],payOrdrCnt=1)),
                     change(dict(off[-1],payOrdrAmt=0)),change(dict(off[-1],goodsPv=0)),
                     [dict(off[-1],statDate=d) for d in self.days],
                     off[:-2]+[self.full[-2],off[-1]]):
            self.off=rows
            self.assertEqual(self.run_review(),'waiting')
            self.assertTrue(morning_review.due(self.s.root,1,self.day)[2])
        self.assertEqual(self.calls.count(1),1)
        self.assertEqual(self.calls.count(2),9)

    def test_never_replace_a_recorded_payment_or_a_published_day_with_a_blank(self):
        self.assertEqual(self.run_review(),'ok')
        with self.s.aux as db:
            db.execute("update traffic set uv=7,pv=11,sold=1 where mid=1 and gid='2' and day=?",(self.s.b,))
        self.assertEqual(self.run_review(),'waiting')
        self.assertEqual(tuple(db.execute("select uv,pv,sold from traffic where mid=1 and gid='2' and day=?",
                                          (self.s.b,)).fetchone()),(7,11,1))
        with db:
            db.execute("delete from traffic where gid='2' and day=?",(self.s.b,))
            db.execute("insert into product_payment values(1,?,'2',120,'1.20',1,1,?,'complete',?)",
                       (self.s.b,ledger.stamp(),ledger.stamp()))
        self.assertEqual(self.run_review(),'waiting')
        self.assertTrue(morning_review.due(self.s.root,1,self.day)[2])
        self.assertEqual(tuple(db.execute("select amount_cent,status from product_payment where gid='2' and day=?",
                                          (self.s.b,)).fetchone()),(120,'stale'))

    def test_partial_catalog_or_unavailable_payment_data_cannot_explain_a_blank(self):
        with self.s.db as db:db.execute("update detail_runs set status='partial' where kind='goods'")
        self.assertEqual(self.run_review(),'waiting')
        self.catalog(False)
        self.assertEqual(self.run_review(),'ok')
        with self.s.aux as db:db.execute("delete from payment_days where day=?",(self.s.a,))
        self.assertEqual(self.run_review(),'waiting')
        self.assertTrue(morning_review.due(self.s.root,1,self.day)[2])
        self.assertEqual(self.calls.count(1),1)

    def test_full_month_blank_requires_an_earlier_publication_in_this_shop(self):
        with self.s.aux as db,self.s.db:
            db.execute("update parts set gid='1' where gid='2'")
            self.s.db.execute("update p_sale set goods_id='1' where goods_id='2'")
            prior=str(self.first-dt.timedelta(days=1))
            db.execute("insert into traffic values(2,?,'2',4,5,0,?)",(prior,ledger.stamp()))
        self.off=[dict(self.off[-1],statDate=d) for d in self.days]
        self.assertEqual(self.run_review(),'waiting')
        with db:db.execute("insert into traffic values(1,?,'2',4,5,0,?)",(prior,ledger.stamp()))
        self.assertEqual(self.run_review(),'ok')
        self.assertEqual(traffic.verified_products(db,1,self.day),{'1'})
        with db:db.execute("update traffic set stamp='2026-07-20T21:00:00' where mid=1 and gid='2' and day=?",(prior,))
        self.assertTrue(morning_review.due(self.s.root,1,self.day)[2])
        with db:db.execute("delete from traffic where mid=1 and day=? and gid='2'",(prior,))
        self.assertTrue(morning_review.due(self.s.root,1,self.day)[2])
