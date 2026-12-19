"""Offline verification of the morning promotion-account review message."""
from contextlib import closing
import datetime as dt
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import ad_ledger
import business_ledger as ledger
import collect_phase
import collection_report
import detail_store
import merchant_console
import profit_store


class AdReview(unittest.TestCase):
    day='2026-11-14'
    morning='2026-11-15T05:00:00+08:00'
    waiting='推广账户已采，待 11:35 复核'

    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        collect_phase.initialize(self.root)
        path=self.root/'pdd.db'
        with patch.object(profit_store,'DB',path):
            profit_store.connect().close()
        with closing(detail_store.connect(path)) as db:
            detail_store.save_daily(db,1,[dict(stateDate=self.day,payOrdrCnt=0,payOrdrAmt=0,
                payOrdrUsrCnt=0,payUvRto=0,sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)])
        self.db=ledger.connect(self.root)
        self.addCleanup(self.db.close)
        with self.db as db:
            db.execute("insert into promotion_report values(1,?,300,?,'proof')",(self.day,self.morning))
            db.execute("insert into ad_performance values(1,?,0,0,0,0,0,0,0,0,?,'proof')",
                       (self.day,self.morning))

    def collect(self,stamp=morning,mid=1):
        d=dt.date.fromisoformat(self.day)
        row=['2026/11/14 14:30:00','123','现金','支出','-3.00','9','推广支出']
        with patch.object(ledger,'stamp',return_value=stamp):
            ad_ledger.save(self.db,mid,d,d,[row],1)

    def read(self,when='2026-11-15T08:00:00+08:00'):
        class Clock(dt.datetime):
            @classmethod
            def now(cls,tz=None):
                return dt.datetime.fromisoformat(when).astimezone(tz)
        clock=SimpleNamespace(datetime=Clock,date=dt.date,time=dt.time,timedelta=dt.timedelta)
        with patch.object(collection_report,'dt',clock):
            report=collection_report.report(self.root,1,'测试')
        def row(key):
            return next(r for r in report['tables'][key]['rows'] if r[0]==self.day)
        ad=row('ads')
        selected={self.day:dict(spend=300,spend_source='官方分天报表',orders=0,
                   income=0,refund=0,fee=0,other=0,gaps=['推广账户待核'],profit=None)}
        item=merchant_console.day_model(selected,{},row('trade'),row('daily'),ad)
        merchant_console.ad_tables(self.root,1,report,[item])
        return ad,item,report['availability'][self.day]['ads']

    def test_early_capture_is_not_a_settled_debit(self):
        self.collect()
        ad,item,ready=self.read()
        self.assertFalse(ready)
        self.assertEqual(ad[1:7],[None,None,None,300,None,self.waiting])
        self.assertEqual((item['adAccount'],item['adDelta'],item['profit']),(None,None,None))
        self.assertEqual((item['adReport'],item['spend'],item['gaps']),(300,300,['推广账户待核']))
        self.assertIn(self.waiting,item['audit'])
        self.assertIn('官方分天报表',item['adStatus'])
        self.assertIn(self.waiting,item['adStatus'])

    def test_settled_account_and_export_cannot_predate_their_own_observations(self):
        self.collect('2026-11-15T11:00:00+08:00')
        self.assertFalse(self.read('2026-11-15T10:59:59+08:00')[2])
        self.assertTrue(self.read('2026-11-15T11:00:00+08:00')[2])
        for ts in ('2026-11-14T23:59:59+08:00','2026-11-15T11:00:01+08:00',
                   '2099-11-15T11:00:00+08:00',None,'bad'):
            with self.subTest(ts=ts):
                with self.db:self.db.execute('update promotion_report set checked=?',(ts,))
                self.assertFalse(self.read('2026-11-15T11:00:00+08:00')[2])
        with self.db:self.db.execute("update promotion_report set checked='2026-11-14T16:00:00+00:00'")
        self.assertTrue(self.read('2026-11-15T11:00:00+08:00')[2])

    def test_review_needs_a_new_capture_and_respects_local_time(self):
        self.collect('2026-11-14T21:00:00+00:00')
        self.assertEqual(self.read('2026-11-15T11:34:59+08:00')[0][6],self.waiting)
        for stamp in ('2026-11-15T11:35:00+08:00','2026-11-16T05:00:00+08:00'):
            ad,item,ready=self.read(stamp)
            self.assertNotIn(self.waiting,item['adStatus'])
            self.assertEqual(ad[6],'账户未结或待补采')
            self.assertIsNone(item['adAccount'])
            self.assertFalse(ready)
        self.collect('2026-11-15T11:00:00+08:00')
        ad,item,ready=self.read('2026-11-15T11:01:00+08:00')
        self.assertTrue(ready)
        self.assertEqual(ad[1:7],[300,300,0,300,0,'金额相符'])

    def test_wrong_shop_partial_same_day_and_future_stamps_do_not_qualify(self):
        self.collect(mid=2)
        self.assertEqual(self.read()[0][6],'账户未结或待补采')
        for stamp in ('2026-11-14T22:00:00+08:00','2026-11-15T09:00:00+08:00'):
            self.collect(stamp)
            self.assertEqual(self.read()[0][6],'账户未结或待补采')
        self.collect()
        for update in ("n=2","n=1,status='failed'"):
            with self.db as db:
                db.execute("update source_days set "+update+" where source='ad_account' and mid=1")
            self.assertEqual(self.read()[0][6],'账户未结或待补采')

    def test_unknown_transactions_missing_report_and_discrepancies_remain_visible(self):
        self.collect()
        with self.db as db:
            db.execute('update promotion_report set amount=301')
        ad,item,ready=self.read()
        self.assertFalse(ready)
        self.assertEqual(item['adStatus'],'推广初采与分天报表金额待核')
        self.assertIsNone(item['adDelta'])
        self.collect('2026-11-15T11:35:00+08:00')
        ad,item,ready=self.read('2026-11-15T11:36:00+08:00')
        self.assertEqual(ad[5:7],[-1,'推广范围或金额有差异'])
        self.assertEqual(item['adStatus'],'总额待核')
        self.assertFalse(ready)
        self.collect()
        with self.db as db:
            db.execute('delete from promotion_report')
        self.assertEqual(self.read()[1]['adStatus'],'推广账户已采，分天报表待补')
        with self.db as db:
            db.execute("update ad_flow set category='待分类'")
        self.assertEqual(self.read()[1]['adStatus'],'账户有未分类流水')

    def test_reconciliation_distinguishes_morning_review_from_actual_delta(self):
        import reconciliation_review
        def notes(when='2026-11-15T08:00:00+08:00'):
            ad,day,ready=self.read(when)
            day['available']=dict(ads=ready,bills=True,refunds=True,debits=True,dealEvidence=True)
            result=reconciliation_review.details([day],{},'2026-11-15',{})
            return [r for r in result['rows'] if r[1]=='推广']
        self.collect()
        row,=notes()
        self.assertIn(self.waiting,row[3])
        self.assertNotIn('未核平',str(row))
        self.assertNotIn('补采',row[-1])
        self.collect('2026-11-15T11:35:00+08:00')
        self.assertNotIn('未核平',str(notes()))
        self.assertNotIn('未核平',str(notes('2026-11-15T11:36:00+08:00')))
        with self.db as db:db.execute('update promotion_report set amount=301')
        self.assertNotIn('未核平',str(notes()))
        self.assertIn('未核平',str(notes('2026-11-15T11:36:00+08:00')))
