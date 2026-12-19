"""Dated spend takes precedence over optional attribution and never derives from a top-up."""
from contextlib import closing
from pathlib import Path
import datetime as dt
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import ad_ledger
import business_ledger as ledger
import merchant_exports as reports
import statement_sync as sync
from test_sync_recovery import workbook


class PromotionRecovery(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db=self.enterContext(closing(ledger.connect(self.folder)))
        reports.init(self.db)
        ad_ledger.init(self.db)
        self.a=dt.date(2025,6,1)
        self.b=dt.date(2025,6,2)

    def save(self,values):
        path=self.folder/'data.xls'
        end=self.a+dt.timedelta(days=len(values)-1)
        path.write_bytes(workbook([['日期','花费(元)']]+[
            [str(self.a+dt.timedelta(days=i)),v] for i,v in enumerate(values)]+[['总计',sum(values)]]))
        return reports.save_promotion(self.db,5,path,self.a,end)

    def test_same_spend_can_repair_an_unusable_export_without_optional_metrics(self):
        self.save([10,0])
        with self.db:
            self.db.execute("update promotion_report set checked='2099-06-02T15:00:00+08:00' where day=?",(str(self.a),))
        previous=tuple(self.db.execute('select * from promotion_report where day=?',(str(self.b),)).fetchone())
        self.assertEqual(ledger.promotions(self.db,5),{str(self.b):0})
        self.save([10,0])
        self.assertEqual(ledger.promotions(self.db,5),{str(self.a):1000,str(self.b):0})
        self.assertEqual(tuple(self.db.execute('select * from promotion_report where day=?',(str(self.b),)).fetchone()),previous)

    def test_spend_revision_requires_independent_post_settlement_confirmation(self):
        self.save([10])
        with self.assertRaises(ValueError):self.save([11,0])
        self.assertEqual(ledger.promotions(self.db,5),{str(self.b):0})
        self.assertEqual(self.db.execute('select amount from promotion_report where day=?',(str(self.a),)).fetchone()[0],1000)
        self.assertEqual(ledger.promotion_conflicts(self.db,5),{str(self.a)})
        self.assertFalse(ledger.promotion_conflicts(self.db,7))
        ad_ledger.save(self.db,5,self.a,self.a,[['2025/06/01 20:30:00','t','现金','支出','-11.00','','推广支出']],1)
        with self.db:self.db.execute("update source_days set stamp='2025-06-02T10:59:00+08:00' where source='ad_account'")
        with self.assertRaises(ValueError):self.save([11,0])
        with self.db:self.db.execute("update source_days set stamp='2025-06-02T11:01:00+08:00' where source='ad_account'")
        self.assertEqual(self.save([11,0]),2)
        self.assertEqual(ledger.promotions(self.db,5),{str(self.a):1100,str(self.b):0})
        self.assertFalse(ledger.promotion_conflicts(self.db,5))
        history=self.db.execute("select previous,incoming from promotion_revisions where decision='accepted'").fetchall()
        self.assertEqual(list(map(tuple,history)),[(1000,1100)])
        self.save([11,0])
        self.assertEqual(self.db.execute("select count(*) from promotion_revisions where decision='accepted'").fetchone()[0],1)

    def test_missing_spend_runs_before_optional_metrics_without_replacing_other_days(self):
        self.save([9]*30)
        hi=self.a+dt.timedelta(days=88)
        with patch.object(sync,'portal'),patch.object(sync,'fetch_promotion',return_value=1) as read,patch.object(sync.time,'sleep'):
            sync.collect_reports(self.folder,None,5,1,self.a,hi)
        periods=[c.args[-2:] for c in read.call_args_list]
        self.assertEqual(len(periods),3)
        filled=[d for first,last in periods[:2] for d in ledger.dates(first,last)]
        self.assertEqual(sorted(filled),ledger.dates(self.a+dt.timedelta(days=30),hi))
        self.assertEqual(periods[-1],(self.a,self.a+dt.timedelta(days=29)))

    def test_deferred_performance_cannot_starve_older_spend(self):
        self.save([9]*89)
        with self.db:
            self.db.execute('delete from promotion_report where day=?',(str(self.a),))
            self.db.execute('delete from source_days where day=?',(str(self.a),))
        with patch.object(sync,'portal'),patch.object(sync,'fetch_promotion',return_value=1) as read,patch.object(sync.time,'sleep'):
            sync.collect_reports(self.folder,None,5,1,self.a,self.a+dt.timedelta(days=88))
        self.assertEqual(read.call_args_list[0].args[-2:],(self.a,self.a))

    def test_sparse_spend_gaps_are_filled_in_at_most_three_exports(self):
        missing={str(self.a+dt.timedelta(days=i)) for i in range(0,89,4)}
        batches=list(sync.spend_windows(missing))
        self.assertLessEqual(len(batches),3)
        loaded=[d for a,b in batches for d in ledger.dates(a,b)]
        self.assertTrue(all(0<=(b-a).days<30 for a,b in batches))
        self.assertEqual(len(loaded),len(set(loaded)))
        self.assertTrue(missing<=set(loaded))

    def test_complete_exports_with_different_spend_recheck_both_sources(self):
        self.save([10,0])
        ad_ledger.save(self.db,5,self.a,self.b,[['2025/06/01 20:30:00','t','现金','支出','-11.00','','推广支出']],1)
        with self.db:
            self.db.execute("""insert into ad_performance
                                select mid,day,0,0,0,0,0,0,0,0,checked,digest from promotion_report""")
            self.db.execute("delete from source_days where source='ad_performance'")
        self.assertEqual(ad_ledger.checked_days(self.db,5),{str(self.b)})
        self.assertEqual(ad_ledger.checked_days(self.db,3),set())
        with patch.object(sync,'portal'),patch.object(sync,'fetch_promotion',return_value=1) as read:
            sync.collect_reports(self.folder,None,5,1,self.a,self.b)
            self.assertEqual(read.call_args.args[-2:],(self.a,self.a))
        self.save([11,0])
        self.assertEqual(ad_ledger.checked_days(self.db,5),{str(self.a),str(self.b)})

    def test_optional_metrics_need_the_same_closed_export_but_never_replace_spend(self):
        from merchant_console import ad_tables, promotion_breakdown
        day=str(self.a)
        file=self.folder/'metrics.xls'
        fields=['日期','总营销花费(元)','推广花费(元)','结算券花费(元)','交易额(元)',
                '净交易额(元)','结算交易额(元)','成交笔数','净成交笔数','结算成交笔数','曝光量','点击量']
        line=[day,'1.50','1.20','0.30','10','10','10',1,1,1,100,3]
        file.write_bytes(workbook([fields,line,['总计',*line[1:]]]))
        def save():
            reports.save_promotion(self.db,5,file,self.a,self.a)
        def metrics():
            row=dict(day=day,adReport=120,adDelta=0,adAccount=120)
            ad_tables(self.folder,5,dict(first=day,last=day,coverage={},stamps={}),[row])
            return row.get('adNet')
        save()
        self.assertEqual(metrics(),1000)
        stamp=self.db.execute('select checked from promotion_report').fetchone()[0]
        for invalid in ('2099-06-01T08:00:00+08:00',stamp[:19],'invalid',day+'T18:00:00+08:00',None):
            with self.subTest(invalid=invalid):
                with self.db:
                    self.db.execute("update ad_performance set checked=?",(invalid,))
                self.assertIsNone(metrics())
                self.assertFalse(ledger.closed_ad_reports(self.folder,5,self.b))
                self.assertEqual(ledger.promotions(self.db,5),{day:120})
                with patch.object(sync,'portal'),patch.object(sync,'fetch_promotion',return_value=1) as read:
                    sync.collect_reports(self.folder,None,5,1,self.a,self.a)
                read.assert_called_once()
                save()
                self.assertEqual(metrics(),1000)
        stamp=self.db.execute('select checked from promotion_report').fetchone()[0]
        utc=dt.datetime.fromisoformat(stamp).astimezone(dt.timezone.utc).isoformat()
        with self.db:
            self.db.execute("update ad_performance set checked=?",(utc,))
            self.db.execute("update promotion_components set checked=?",(utc,))
        self.assertEqual(metrics(),1000)
        self.assertEqual(promotion_breakdown(self.db,5,day,day),{day:(150,120,30)})
        for invalid in ('2099-06-01T08:00:00+08:00','invalid'):
            with self.db:
                self.db.execute("update promotion_components set checked=?",(invalid,))
            self.assertFalse(promotion_breakdown(self.db,5,day,day))
            self.assertEqual(ledger.promotions(self.db,5),{day:120})

    def test_unknown_credits_or_debits_never_verify_an_ad_account_even_if_the_net_is_zero(self):
        for value,category in ((77,'推广消耗'),(90,'新账户类型'),(None,'推广消耗')):
            with self.db:
                self.db.execute("insert or replace into ad_flow(mid,day,idx,amount,category) values(5,?,1,?,?)",
                                (str(self.a),value,category))
                ledger.record(self.db,5,'ad_account',{str(self.a):1})
            self.assertEqual(ledger.ad_days(self.db,5)[str(self.a)]['unknown'],1)

    def test_split_marketing_costs_follow_accepted_evidence_without_overwriting_history(self):
        from merchant_console import promotion_breakdown
        day=str(self.a)
        def post(total,spend,coupon):
            path=self.folder/'split.xls'
            path.write_bytes(workbook([['日期','总营销花费(元)','推广花费(元)','结算券花费(元)'],
                                      [day,total,spend,coupon],['总计',total,spend,coupon]]))
            reports.save_promotion(self.db,5,path,self.a,self.a)
        def read(mid=5):return promotion_breakdown(self.db,mid,day,day)
        post('2.21','1.10','1.11')
        post('2.21','1.10','1.11')
        self.assertEqual(read(),{day:(221,110,111)})
        self.assertFalse(read(3))
        with self.assertRaises(ValueError):post('2.21','1.10','1.12')
        self.assertEqual(read(),{day:(221,110,111)})
        with self.assertRaises(reports.PromotionConflict):post('2.31','1.20','1.11')
        self.assertFalse(read())
        ad_ledger.save(self.db,5,self.a,self.a,[['2025/06/01 18:30:00','t','现金','支出','-1.20','','推广支出']],1)
        post('2.31','1.20','1.11')
        self.assertEqual(read(),{day:(231,120,111)})
        self.assertEqual(self.db.execute('select count(*) from promotion_components').fetchone()[0],2)
