import datetime as dt
from pathlib import Path
from contextlib import closing
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import traffic
import morning_review
import business_ledger as ledger
import daily_sync
import serve_dashboard
from promotion_goods import keep_previous


class MorningReview(unittest.TestCase):
    day=dt.date(2026,12,12)

    def test_state_release_uses_beijing_time_for_both_ok_and_waiting(self):
        with tempfile.TemporaryDirectory() as tmp,closing(ledger.connect(tmp)) as db, \
                patch.object(morning_review,'trade_ready',return_value=True), \
                patch.object(traffic,'catalog',return_value=[]), \
                patch.object(ledger,'stamp',return_value='2026-12-13T05:00:00+08:00'):
            traffic.init(db)
            for when,ready in [('2026-12-12T19:00:00Z',True),('2026-12-13T03:00:00+08:00',True),
                               ('2026-12-12T18:59:59Z',False),('2026-12-12T23:30:00',False),
                               ('2026-12-13T05:00:01+08:00',False),('invalid',False)]:
                with self.subTest(when=when):
                    with db:
                        db.executemany("insert or replace into source_state values(?,?,?,?, '')",
                            [(1,'product_traffic','ok',when),(1,'traffic','waiting',when),
                             (2,'trade_display','waiting','2026-12-13T03:00:00+08:00')])
                    self.assertEqual(morning_review.due(tmp,1,self.day)[2],not ready)
                    self.assertEqual(morning_review.released_sources(db,1,self.day,'waiting'),
                                     {'traffic'} if ready else set())

    def test_traffic_evidence_needs_two_zoned_stamps_in_order(self):
        with tempfile.TemporaryDirectory() as tmp,closing(ledger.connect(tmp)) as db:
            traffic.init(db)
            day=str(self.day)
            good='2026-12-13T03:00:00+08:00'
            for seen,checked,ok in [('2026-12-12T19:00:00Z',good,True),
                                    ('2026-12-12T19:00:00',good,False),
                                    (good,'2026-12-12T20:00:00',False),
                                    ('2026-12-13T03:00:01+08:00',good,False),
                                    (good,'2099-12-13T04:00:00+08:00',False)]:
                with self.subTest(seen=seen,checked=checked):
                    db.executemany('insert or replace into traffic values(1,?,?,1,1,0,?)',
                                   [(day,gid,seen) for gid in ('','g')])
                    db.execute("insert or replace into source_days values(1,'traffic',?,'complete',1,?,null)",
                               (day,checked))
                    db.execute("insert or replace into product_checks values(1,'g',?,'latest')",(checked,))
                    self.assertEqual(traffic.verified_products(db,1,self.day),{'g'} if ok else set())
                    self.assertEqual(day in traffic.verified_shop_flow(db,1,day,day),ok)

    def test_product_window_lag(self):
        rows=[{'statDate':str(self.day-dt.timedelta(days=i))} for i in range(31)]
        self.assertTrue(traffic.matches_latest(rows[:30],self.day))
        self.assertFalse(traffic.matches_latest(rows[1:],self.day))
        for items in (rows,rows[:2]*2,[],[{'statDate':'2026-12-13'}]):
            with self.assertRaises(ValueError):traffic.matches_latest(items,self.day)

    def test_overlapping_late_product_report_cannot_replace_verified_history(self):
        with tempfile.TemporaryDirectory() as folder,closing(ledger.connect(folder)) as db:
            traffic.init(db)
            older=self.day-dt.timedelta(days=1)
            row=dict(statDate=str(older),goodsUv=4,goodsPv=6,payOrdrGoodsQty=1,
                     payOrdrAmtCent=267,payOrdrAmt='2.67',payOrdrCnt=1)
            traffic.save(db,1,'8',[row],older,older)
            changed=dict(row,goodsUv=2,payOrdrAmtCent=179,payOrdrAmt='1.79')
            traffic.save(db,1,'8',[changed],older,self.day,delayed=True)
            self.assertEqual(tuple(db.execute('select day,uv from traffic').fetchone()),(str(older),4))
            self.assertEqual(tuple(db.execute('select day,amount_cent,status from product_payment').fetchone()),
                             (str(older),267,'complete'))
            self.assertEqual(db.execute('select status from product_checks').fetchone()[0],'partial')

    def test_zero_visitors_with_paid_orders_does_not_replace_the_last_observation(self):
        with tempfile.TemporaryDirectory() as folder,closing(ledger.connect(folder)) as db:
            traffic.init(db)
            db.execute("create table payment_orders(mid integer,paid_at text)")
            db.execute("insert into payment_orders values(1,?)",(str(self.day)+'T09:00:00',))
            def save(mid,n):
                return traffic.save(db,mid,'',[dict(statDate=str(self.day),uv=n,pv=n)],self.day,self.day)
            self.assertEqual(save(1,3),1)
            self.assertEqual(save(1,0),0)
            self.assertEqual(save(2,0),1)
            self.assertEqual(db.execute("select uv from traffic where mid=1").fetchone()[0],3)
            self.assertEqual(db.execute("select status from source_days where mid=1").fetchone()[0],'partial')
            self.assertEqual(save(1,6),1)

    def test_keep_old_inactive_rows_only_if_activity_is_same(self):
        zero=('1','商品','托管','甲','删除',None,0,0,0)
        active=('2','商品','全站','乙','正常',100,500,1,0)
        self.assertTrue(keep_previous([zero,active],[active]))
        self.assertFalse(keep_previous([zero,active],[zero]))
        self.assertFalse(keep_previous([zero,active],[active[:-1]+(1,)]))
        self.assertFalse(keep_previous([active],[active,zero]))

    def test_late_pass_is_scoped(self):
        with patch.object(daily_sync,'request',side_effect=[
                dict(busy=False,revision=1),{},dict(busy=False,revision=2,ok=True)]) as req:
            self.assertEqual(daily_sync.refresh('e'*32,'review'),'ok')
            self.assertEqual(req.call_args_list[1].args[1],'/sync/review')
        self.assertEqual([x[1][0] for x in serve_dashboard.plan(self.day,'review',False)],['review-daily','report'])

    def test_coverage_requires_yesterday_not_just_a_recent_stamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            self.assertEqual(morning_review.due(p,1,self.day),(True,True,True))
            with closing(sqlite3.connect(p/'pdd.db')) as c,c:
                c.executescript("""create table detail_coverage(mall_id,day,kind,status,row_count,updated_at);
                    create table detail_goods(mall_id,goods_id);
                    create table p_sale(mid,goods_id,day);
                    insert into detail_coverage values(1,'2026-12-12','daily','complete',1,'2026-12-13T05:00:00+08:00');
                    create table detail_daily(mall_id,state_date,payload);
                    insert into detail_daily values(1,'2026-12-12',
                    '{"stateDate":"2026-12-12","payOrdrCnt":0,"payOrdrAmt":0,"sucRfOrdrCnt1d":0,"sucRfOrdrAmt1d":0}');""")
            with closing(ledger.connect(p)) as c,c:
                traffic.init(c)
                c.executescript("""create table parts(mid,day);
                    insert into traffic values(1,'2026-12-12','',0,0,null,'2026-12-13T05:00:00+08:00');
                    insert into source_days values(1,'traffic','2026-12-12','complete',1,'2026-12-13T05:00:00+08:00',null);
                    insert into source_state values(1,'product_traffic','waiting','2026-12-13T05:00:00+08:00','');""")
            self.assertEqual(morning_review.due(p,1,self.day),(False,False,True))
            for sql in ("update source_days set n=0",
                        "update traffic set stamp='2026-12-13T02:50:00+08:00'",
                        "update source_days set stamp='2099-01-01T05:00:00+08:00'",
                        "insert into product_payment values(1,'2026-12-12','17',300,'3.00',1,1,'','complete','')"):
                with self.subTest(sql=sql),closing(ledger.connect(p)) as c:
                    with c:c.execute(sql)
                    self.assertTrue(morning_review.due(p,1,self.day)[1])
                    with c:
                        c.execute("update source_days set n=1,stamp='2026-12-13T05:00:00+08:00'")
                        c.execute("update traffic set stamp='2026-12-13T05:00:00+08:00'")
                        c.execute("delete from product_payment")
            with closing(ledger.connect(p)) as c,c:
                c.execute("update source_state set status='ok'")
                c.execute("insert into parts values(1,'2026-12-12')")
            self.assertEqual(morning_review.due(p,1,self.day),(False,True,False))
            self.assertEqual(morning_review.due(p,2,self.day),(True,True,True))
            with closing(ledger.connect(p)) as c,c:
                c.executescript("""delete from parts; create table payment_orders(mid,paid_at);
                    insert into payment_orders values(1,'2026-12-12T23:59:59+08:00');""")
            self.assertEqual(morning_review.due(p,1,self.day),(False,True,False))
            with closing(sqlite3.connect(p/'pdd.db')) as c,c:
                c.execute('delete from detail_daily')
            self.assertEqual(morning_review.due(p,1,self.day),(True,True,False))

    def test_paid_yesterday_with_blank_daily_does_not_try_to_confirm_zero(self):
        import trade_display,json
        day=dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=1)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            with closing(sqlite3.connect(p/'pdd.db')) as c,c:
                c.execute('create table detail_daily(mall_id,state_date,payload)')
                c.execute("insert into detail_daily values(1,?,?)",
                          (str(day),json.dumps(dict(stateDate=str(day),**dict.fromkeys(trade_display.FIELDS)))))
            with closing(ledger.connect(p)) as c,c:
                c.execute("create table payment_orders(mid,paid_at)")
                c.execute("insert into payment_orders values(1,?)",(str(day)+'T07:11:14',))
            with patch.object(trade_display,'_collect') as original:
                self.assertEqual(trade_display.collect(p,None,1,0,day,day),'waiting')
                original.assert_not_called()
                earlier=day-dt.timedelta(days=3)
                self.assertEqual(trade_display.collect(p,None,1,0,earlier,day),'waiting')
                original.assert_called_once_with(p,None,1,0,earlier,day-dt.timedelta(days=1))
                with closing(ledger.connect(p)) as c,c:
                    c.execute('delete from payment_orders')
                trade_display.collect(p,None,1,0,day,day)
                original.assert_called_with(p,None,1,0,day,day)
