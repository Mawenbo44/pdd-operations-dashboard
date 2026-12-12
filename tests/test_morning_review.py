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

    def test_product_window_lag(self):
        rows=[{'statDate':str(self.day-dt.timedelta(days=i))} for i in range(31)]
        self.assertTrue(traffic.matches_latest(rows[:30],self.day))
        self.assertFalse(traffic.matches_latest(rows[1:],self.day))
        for items in (rows,rows[:2]*2,[],[{'statDate':'2026-12-13'}]):
            with self.assertRaises(ValueError):traffic.matches_latest(items,self.day)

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
                    insert into detail_coverage values(1,'2026-12-12','daily','complete',1,'2026-12-13T05:00:00+08:00');""")
            with closing(ledger.connect(p)) as c,c:
                traffic.init(c)
                c.executescript("""create table parts(mid,day);
                    insert into traffic values(1,'2026-12-12','',0,0,null,'2026-12-13T05:00:00+08:00');
                    insert into source_days values(1,'traffic','2026-12-12','complete',1,'2026-12-13T05:00:00+08:00',null);
                    insert into source_state values(1,'product_traffic','waiting','2026-12-13T05:00:00+08:00','');""")
            self.assertEqual(morning_review.due(p,1,self.day),(False,False,True))
            with closing(ledger.connect(p)) as c,c:
                c.execute("update source_state set status='ok'")
                c.execute("insert into parts values(1,'2026-12-12')")
            self.assertEqual(morning_review.due(p,1,self.day),(False,True,False))
            self.assertEqual(morning_review.due(p,2,self.day),(True,True,True))
