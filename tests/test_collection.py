"""Exercise paging, backfill and SQLite snapshots without a browser or merchant data."""
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import collect_details as collector
import detail_store as store


DAY = dt.date(2025, 12, 10)
YESTERDAY = DAY - dt.timedelta(days=1)


def daily(day=DAY, **changes):
    row = dict(stateDate=day.isoformat(), payOrdrCnt=0, payOrdrAmt=0, sucRfOrdrAmt1d=0, sucRfOrdrCnt1d=0)
    return {**row, **changes}


def ad(key, value, day=DAY):
    return dict(ad_id=key, date=day.isoformat(), spend_yuan=value)


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.c = store.connect(':memory:')
        self.addCleanup(self.c.close)
        self.shop = {'name':'shop', 'mall_id':1}
        identity = patch.object(collector, 'resolve_mall_id', return_value=1)
        self.verify = identity.start()
        self.addCleanup(identity.stop)
        delay = patch.object(collector.time,'sleep')
        self.delay = delay.start()
        self.addCleanup(delay.stop)

    def coverage(self, kind='promotion', day=DAY, mid=1):
        return self.c.execute('SELECT * FROM detail_coverage WHERE mall_id=? AND day=? AND kind=?',
                              (mid,day.isoformat(),kind)).fetchone()

    def scalar(self, sql):
        return self.c.execute(sql).fetchone()[0]

    def test_legacy_coverage_without_refund_count_needs_recheck(self):
        store.save_daily(self.c,1,[daily()])
        self.c.execute("UPDATE detail_coverage SET updated_at='2025-12-11T05:00:00+08:00'")
        def pending():
            return store.pending_days(self.c,1,'daily',DAY,DAY,0,gaps_only=True)
        self.assertFalse(pending())
        for malformed in (daily(sucRfOrdrCnt1d=None),daily(mallId=2),daily(stateDate=str(YESTERDAY)),[]):
            self.c.execute("UPDATE detail_daily SET payload=?",(json.dumps(malformed),))
            self.assertEqual(pending(),{DAY})

    def test_promotion_unit_replacement_and_explicit_zero_are_scoped(self):
        store.save_promotion_day(self.c,1,DAY,[ad('A',1), ad('B',2)],'api')
        store.save_promotion_day(self.c,1,YESTERDAY,[ad('B',4,YESTERDAY)],'api')
        store.save_promotion_day(self.c,2,DAY,[ad('B',8)],'api')
        store.save_promotion_day(self.c,1,DAY,[ad('A',2.2)],'api')
        self.assertEqual(self.scalar('SELECT sum(spend_yuan) FROM detail_promotion'),14.2)
        store.save_promotion_day(self.c,1,DAY,[],'api')
        self.assertEqual(self.scalar('SELECT sum(spend_yuan) FROM detail_promotion'),12)
        self.assertEqual(self.coverage()['status'],'complete')
        self.assertEqual(self.coverage()['row_count'],0)
        self.assertEqual(self.coverage(day=YESTERDAY)['row_count'],1)
        self.assertEqual(self.coverage(mid=2)['row_count'],1)

    def test_missing_ad_spend_keeps_previous_snapshot_and_is_retried(self):
        store.save_promotion_day(self.c,1,DAY,[ad('A',5)],'api')
        for invalid in (None,'',0.001):
            with self.subTest(invalid=invalid):
                self.assertFalse(store.save_promotion_day(self.c,1,DAY,[ad('B',invalid)],'api'))
                self.assertEqual(self.scalar('SELECT spend_yuan FROM detail_promotion'),5)
                self.assertEqual(self.coverage()['status'],'partial')
        tomorrow = DAY+dt.timedelta(days=1)
        self.assertIn(DAY, store.pending_days(self.c,1,'promotion',tomorrow,tomorrow,1))

    def test_unavailable_creative_does_not_delete_existing_creative(self):
        store.save_promotion_day(self.c,1,DAY,[dict(ad('A',5),creative_json='[]')],'api')
        store.save_promotion_day(self.c,1,DAY,[ad('A',6)],'api')
        self.assertEqual(self.scalar('SELECT creative_json FROM detail_promotion'),'[]')
        self.assertEqual(self.scalar('SELECT spend_yuan FROM detail_promotion'),6)
        self.assertIn('未更新创意',self.coverage()['message'])

    def test_partial_import_cannot_certify_promotion_day(self):
        store.save_promotion_day(self.c,1,DAY,[ad('A',5)],'api')
        store.save_rows(self.c,'promotion',1,[ad('A',None)],'CSV import','file',status='imported')
        self.assertEqual(self.scalar('SELECT spend_yuan FROM detail_promotion'),5)
        self.assertEqual(self.coverage()['status'],'imported')

    def test_gap_repair_includes_intraday_stale_and_lost_data(self):
        recent = DAY-dt.timedelta(days=2)
        older = DAY-dt.timedelta(days=3)
        store.save_promotion_day(self.c,1,older,[],'api')
        with patch.object(store,'now',return_value=recent.isoformat()+'T12:00:00+00:00'):
            store.save_promotion_day(self.c,1,recent,[],'api')
        store.save_promotion_day(self.c,1,YESTERDAY,[ad('A',4,YESTERDAY)],'api')
        self.c.execute('DELETE FROM detail_promotion')
        self.assertEqual(store.pending_days(self.c,1,'promotion',DAY,DAY,3),{DAY,YESTERDAY,recent})
        self.assertEqual(len(store.pending_days(self.c,2,'promotion',DAY,DAY,3)),4)

    def test_daily_partial_keeps_verified_amounts_and_explicit_zero_is_valid(self):
        store.save_daily(self.c,1,[daily(payOrdrAmt=123,payOrdrCnt=3)])
        for invalid in (None, False, -1, 'NaN', 'bad', 1.01):
            with self.subTest(invalid=invalid):
                store.save_daily(self.c,1,[daily(payOrdrCnt=invalid)])
                self.assertEqual(self.coverage('daily')['status'],'partial')
                self.assertEqual(json.loads(self.scalar('SELECT payload FROM detail_daily'))['payOrdrAmt'],123)
        store.save_daily(self.c,1,[daily()])
        self.assertEqual(self.coverage('daily')['status'],'complete')
        self.assertEqual(json.loads(self.scalar('SELECT payload FROM detail_daily'))['payOrdrAmt'],0)

    def test_conflicting_dates_or_shops_rollback_entire_daily_window(self):
        for bad in (daily(payOrdrCnt=4), daily(YESTERDAY,mallId=2)):
            with self.assertRaises(ValueError):
                store.save_daily(self.c,1,[daily(),bad])
            self.assertEqual(self.scalar('SELECT count(*) FROM detail_daily'),0)
            self.assertIsNone(self.coverage('daily'))

    def test_pending_intraday_row_gains_payments_even_if_refund_is_still_unknown(self):
        store.save_daily(self.c,1,[daily(payOrdrCnt=None,payOrdrAmt=None,sucRfOrdrAmt1d=None)])
        store.save_daily(self.c,1,[daily(payOrdrCnt=4,payOrdrAmt=25.85,sucRfOrdrAmt1d=None)])
        payload = json.loads(self.scalar('SELECT payload FROM detail_daily'))
        self.assertEqual((payload['payOrdrCnt'],payload['payOrdrAmt']),(4,25.85))
        self.assertIsNone(payload['sucRfOrdrAmt1d'])
        self.assertEqual(self.coverage('daily')['status'],'partial')
        store.save_daily(self.c,1,[daily(payOrdrCnt=4,payOrdrAmt=25.85,sucRfOrdrAmt1d=0)])
        self.assertEqual(self.coverage('daily')['status'],'complete')

    def test_daily_and_catalog_reject_foreign_envelopes_and_rows(self):
        store.save_daily(self.c,1,[daily()])
        goods = dict(id=11,mallId=1,is_onsale=1,sku_list=[dict(skuId=9,skuQuantity=2)])
        store.save_catalog(self.c,1,[dict(goods_id='10',is_onsale=1)],
                           [dict(goods_id='10',sku_id='7',quantity=0)],True,'api','all')
        before = tuple(self.c.execute('select * from detail_daily').fetchone())
        valid = dict(dayList=[daily(payOrdrAmt=20)])
        for page in (dict(result=valid,mallId=2), dict(result=dict(mall_id=2,data=valid)),
                     dict(result=dict(valid,mallId=2)), dict(dayList=[],mallId=2),
                     dict(dayList=[daily(),daily(YESTERDAY,mall_id=1,mallId=2)])):
            with self.subTest(page=page), patch.object(collector.R,'run',return_value=(True,page,None)):
                with self.assertRaises(collector.MallMismatch):
                    collector._daily_windows(None,'shop',1,self.c,{DAY},DAY)
                self.assertEqual(tuple(self.c.execute('select * from detail_daily').fetchone()),before)
                self.assertEqual(self.coverage('daily')['status'],'failed')
        for row in (dict(goods,mallId=2),dict(goods,mall_id=2),
                    dict(goods,sku_list=[dict(skuId=9,mallId=2)])):
            with patch.object(collector.R,'run',return_value=(True,dict(total=1,goods_list=[row]),None)):
                with self.assertRaises(collector.MallMismatch):
                    collector.catalog(None,'shop',1)
        with self.assertRaises(collector.MallMismatch):
            store.save_catalog(self.c,1,[dict(goods_id='11',mallId=2)],[],True,'api','all')
        self.assertEqual(self.scalar('select goods_id from detail_goods'),'10')

    def test_foreign_traffic_and_zero_promotion_pages_are_rejected(self):
        import traffic
        flow = dict(statDate=str(DAY),uv=1,pv=2)
        for data in (dict(mallId=2,rows=[flow]),dict(rows=[flow,dict(flow,mall_id=2)])):
            with patch.object(collector.R,'run',return_value=(True,data,None)):
                with self.assertRaises(collector.MallMismatch):
                    traffic._mall_rows(None,1,DAY,DAY,optional=True)
        store.save_promotion_day(self.c,1,DAY,[ad('ok',5)],'api')
        empty = dict(mall_id=2,result=dict(totalAdNum=0,adInfos=[]))
        with patch.object(collector.R,'run',return_value=(True,empty,None)) as request:
            with self.assertRaises(collector.MallMismatch):
                collector._promotion_days(None,'shop',1,self.c,{DAY,YESTERDAY})
            self.assertEqual(request.call_count,1)
        self.assertEqual(self.scalar('select spend_yuan from detail_promotion'),5)

    def test_missing_stock_or_price_keeps_old_time_and_valid_sibling_refreshes(self):
        goods = [dict(goods_id='g',is_onsale=1)]
        one = dict(goods_id='g',sku_id='1',quantity=0,price_yuan=2)
        two = dict(one,sku_id='2',quantity=7)
        three = dict(one,sku_id='3',quantity=1)
        def stock():
            return [tuple(r) for r in self.c.execute(
                'select sku_id,quantity,price_yuan,updated_at from detail_skus order by sku_id')]
        old,new='2026-01-01T11:00:00+08:00','2026-01-04T11:00:00+08:00'
        with patch.object(store,'now',return_value=old):
            self.assertTrue(store.save_catalog(self.c,1,goods,[one,two,three],True,'api','all'))
        with patch.object(store,'now',return_value=new):
            for complete,item in [(False,dict(one,quantity=None)),(True,dict(one,quantity=None)),
                                  (True,dict(one,price_yuan=None))]:
                self.assertFalse(store.save_catalog(self.c,1,goods,[item,dict(two,quantity=0)],complete,'api','all'))
                self.assertEqual(stock(),[('1',0,2,old),('2',0,2,new),('3',1,2,old)])
                self.assertEqual(self.scalar('select status from detail_runs order by id desc'),'partial')
            self.assertEqual(store.save_rows(self.c,'skus',1,[dict(one,quantity=None)],'CSV','subset'),0)
            self.assertEqual(stock()[0],('1',0,2,old))
            self.assertTrue(store.save_catalog(self.c,1,[dict(goods[0],is_onsale=0)],
                                               [dict(one,quantity=5)],True,'api','all'))
            self.assertEqual(stock(),[('1',5,2,new)])
            self.assertEqual(self.scalar('select is_onsale from detail_goods'),0)

    def test_catalog_missing_or_empty_skus_never_wipe_existing_data(self):
        products, skus = [{'goods_id':'g'}], [{'goods_id':'g','sku_id':'s'}]
        store.save_catalog(self.c,1,products,skus,True,'api','all')
        for items in (products, []):
            self.assertFalse(store.save_catalog(self.c,1,items,[],True,'api','all'))
            self.assertEqual(self.scalar('SELECT sku_id FROM detail_skus'),'s')
            self.assertEqual(self.scalar('SELECT goods_id FROM detail_goods'),'g')
            self.assertEqual(self.scalar('SELECT status FROM detail_runs ORDER BY id DESC'),'partial')

    def test_catalog_database_error_rolls_back_goods_skus_and_runs(self):
        products, skus = [{'goods_id':'g'}], [{'goods_id':'g','sku_id':'s'}]
        store.save_catalog(self.c,1,products,skus,True,'api','all')
        self.c.execute("""CREATE TRIGGER fail_write BEFORE INSERT ON detail_skus
                          BEGIN SELECT RAISE(ABORT,'test'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            store.save_catalog(self.c,1,[{'goods_id':'new'}],
                               [{'goods_id':'new','sku_id':'newsku'}],True,'api','all')
        self.assertEqual(self.scalar('SELECT sku_id FROM detail_skus'),'s')
        self.assertEqual(self.scalar('SELECT goods_id FROM detail_goods'),'g')
        self.assertEqual(self.scalar('SELECT count(*) FROM detail_runs'),2)

    def test_repeated_pagination_fails_without_replacing_old_spend(self):
        store.save_promotion_day(self.c,1,DAY,[ad('A',5)],'api')
        duplicate = dict(totalAdNum=2,adInfos=[dict(mallId=1,adId='A',goodsId='g')])
        with patch.object(collector,'post',return_value=duplicate):
            statuses,n = collector._promotion_days(None,'shop',1,self.c,{DAY})
        self.assertEqual((statuses,n),({DAY:'failed'},0))
        self.assertEqual(self.coverage()['status'],'failed')
        self.assertEqual(self.scalar('SELECT spend_yuan FROM detail_promotion'),5)

    def test_zero_ad_shapes_and_inconsistent_totals(self):
        for response in ({'totalAdNum':0,'adInfos':None}, {'totalAdNum':0,'adInfos':[]}):
            with patch.object(collector,'post',return_value=response):
                self.assertEqual(collector.promotions(None,'shop',1,DAY,DAY,creatives_needed=False),[])
                states,_ = collector._promotion_days(None,'shop',1,self.c,{DAY})
                self.assertEqual(states,{DAY:'complete'})
                self.assertIn(DAY.isoformat(),store.verified_promotion_days(self.c,1))
        for response in ({'totalAdNum':None,'adInfos':[]}, {'totalAdNum':False,'adInfos':[]},
                         {'totalAdNum':1,'adInfos':None}, {'totalAdNum':0,'adInfos':[{}]},
                         {'totalAdNum':0}, {'totalAdNum':0,'adInfos':None,'success':False}):
            self.assertFalse(collector.valid_promotion_page(response))

    def test_rate_limit_preserves_progress_and_never_means_zero(self):
        before = YESTERDAY-dt.timedelta(days=1)
        with patch.object(collector,'promotions',side_effect=[[],RuntimeError('frequency: endpoint unavailable')]) as provider:
            with self.assertRaisesRegex(RuntimeError,'frequency'):
                collector._promotion_days(None,'shop',1,self.c,{DAY,YESTERDAY,before})
        self.assertEqual(provider.call_count,2)
        self.assertEqual(self.coverage()['status'],'complete')
        self.assertEqual(self.coverage(day=YESTERDAY)['status'],'failed')
        self.assertIsNone(self.coverage(day=before))
        self.assertEqual(store.pending_days(self.c,1,'promotion',before,DAY,0,gaps_only=True),
                         {YESTERDAY,before})

    def test_legacy_promotion_day_only_migrates_verified_snapshots(self):
        self.c.execute('DROP TABLE detail_coverage')
        stamp = '2025-12-11T00:00:00+00:00'
        for mid in range(1,7):
            self.c.execute('INSERT INTO promotion_day VALUES (?,?,?)',(mid,str(DAY),int(mid!=5)))
            if mid!=6:
                self.c.execute("""INSERT INTO detail_runs(mall_id,kind,status,row_count,scope,finished_at)
                                  VALUES (?,'promotion','complete',?,?,?)""",
                               (mid,0 if mid==1 else 1,str(DAY),stamp))
            if mid not in (1,3):
                self.c.execute("""INSERT INTO detail_promotion(mall_id,date,ad_id,spend_yuan,updated_at)
                                  VALUES (?,?,'A',?,?)""",(mid,str(DAY),None if mid==4 else 1.5,stamp))
        self.assertEqual(store.verified_promotion_days(self.c,1),{str(DAY):stamp})
        self.assertEqual(store.verified_promotion_days(self.c,2),{str(DAY):stamp})
        self.c.execute("""CREATE TABLE detail_coverage(mall_id,kind,day,status,row_count,message,
                       updated_at,PRIMARY KEY(mall_id,kind,day))""")
        store.migrate_coverage(self.c)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM detail_coverage'),2)
        self.assertEqual(self.coverage()['row_count'],0)
        self.assertEqual(self.coverage(mid=2)['row_count'],1)
        store.mark_days(self.c,2,'promotion',[DAY],'failed')
        store.migrate_coverage(self.c)
        self.assertEqual(store.verified_promotion_days(self.c,2),{})
        self.assertEqual(self.coverage(mid=2)['status'],'failed')

    def test_legacy_daily_migration_checks_source_values(self):
        for mid,payload in enumerate((daily(),daily(sucRfOrdrAmt1d=None),daily(mallId=1),{}),1):
            self.c.execute('INSERT INTO detail_daily VALUES (?,?,?,?)',
                           (mid,str(DAY),json.dumps(payload),'2025-12-11T02:00:00+00:00'))
        store.migrate_coverage(self.c)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM detail_coverage'),1)
        self.assertEqual(self.coverage('daily')['status'],'complete')

    def test_compat_snapshot_writer_and_freshness(self):
        store.save_rows(self.c,'promotion',1,[],'api',str(DAY),snapshot_day=str(DAY))
        self.assertEqual(self.scalar('SELECT final FROM promotion_day'),1)
        self.assertEqual(self.scalar('SELECT scope FROM detail_runs'),str(DAY))
        self.assertEqual(self.coverage()['row_count'],0)
        with self.assertRaises(ValueError):
            store.save_rows(self.c,'promotion',1,[ad('A',2)],'api',str(DAY),snapshot_day=str(YESTERDAY))
        self.assertIsNone(self.coverage(day=YESTERDAY))

    def test_partial_failure_is_repaired_without_recollecting_complete_days(self):
        first = DAY-dt.timedelta(days=2)
        with patch.object(collector,'promotions',side_effect=[[],RuntimeError('transient: timeout'),[]]):
            states,_ = collector._promotion_days(None,'shop',1,self.c,{first,YESTERDAY,DAY})
        self.assertEqual(states,{DAY:'complete',YESTERDAY:'failed',first:'complete'})
        self.assertEqual(store.pending_days(self.c,1,'promotion',DAY,DAY,2),{DAY,YESTERDAY})

    def test_wrong_shop_stops_before_saving_and_does_not_keep_requesting(self):
        self.verify.side_effect = ValueError('mall_id_mismatch')
        with patch.object(collector,'promotions',return_value=[]) as provider:
            with self.assertRaises(ValueError):
                collector._promotion_days(None,'shop',1,self.c,{YESTERDAY,DAY})
        self.assertEqual(provider.call_count,1)
        self.assertEqual(self.coverage()['status'],'failed')
        self.assertIsNone(self.coverage(day=YESTERDAY))

    def test_window_that_ignores_query_date_is_not_assumed_complete(self):
        days = {DAY-dt.timedelta(days=i) for i in range(61)}
        with patch.object(collector,'post',return_value={'dayList':[daily()]}) as provider:
            states = collector._daily_windows(None,'shop',1,self.c,days,DAY)
        self.assertEqual(provider.call_count,3)
        self.assertEqual(states[DAY],'complete')
        self.assertEqual(sum(v=='partial' for v in states.values()),60)
        self.assertEqual(self.scalar('SELECT count(*) FROM detail_daily'),1)
        self.assertEqual(self.scalar('SELECT count(*) FROM detail_coverage'),61)

    def test_shop_refresh_reuses_closed_reports_but_still_fetches_today(self):
        today=dt.datetime.now(collector.TZ).date()
        yesterday=today-dt.timedelta(days=1)
        old=yesterday-dt.timedelta(days=1)
        with patch.dict(collector.os.environ,PDD_ACCOUNT_DIR='test'), \
             patch.object(collector,'connect_shop',return_value=(Mock(),1)), \
             patch.object(collector.DS,'connect',return_value=self.c), \
             patch.object(collector,'catalog',return_value=([],[],True)), \
             patch.object(collector.DS,'save_catalog',return_value=True), \
             patch.object(collector,'reconciled_daily',side_effect=[{old},{yesterday}]), \
             patch.object(collector,'_daily_windows',return_value={yesterday:'partial',today:'partial'}) as daily_read, \
             patch('business_ledger.closed_ad_reports',return_value={str(yesterday),str(old)}), \
             patch.object(collector,'_promotion_days',return_value=({today:'complete'},0)) as ad_read:
            result=collector.collect_one(self.shop,yesterday,today,backfill_days=2)
        self.assertEqual(daily_read.call_args.args[4],{yesterday,today})
        self.assertEqual(ad_read.call_args.args[4],{today})
        self.assertEqual(result['sections']['daily']['pending'],[str(today)])
        self.assertTrue(result['ok'])

    def test_daily_list_excluding_query_date_has_no_boundary_holes(self):
        days = {DAY-dt.timedelta(days=i) for i in range(90)}
        def exclusive(cdp,shop,path,body,validate, *, mid):
            anchor = dt.date.fromisoformat(body['queryDate'])
            return {'dayList':[daily(anchor-dt.timedelta(days=i+1)) for i in range(30)]}
        with patch.object(collector,'post',side_effect=exclusive):
            states = collector._daily_windows(None,'shop',1,self.c,days,DAY)
        self.assertEqual({d for d,s in states.items() if s=='complete'},days)

    def test_full_sync_then_only_refresh_requested_dates(self):
        def fake_post(cdp,shop,path,body,validate, *, mid):
            if path==collector.DAILY_PATH:
                anchor = dt.date.fromisoformat(body['queryDate'])
                answer = {'dayList':[daily(anchor-dt.timedelta(days=i)) for i in range(30)]}
            elif path==collector.GOODS_PATH:
                answer = dict(goods_list=[],total=0)
            elif path==collector.PROMOTION_PATH:
                answer = dict(totalAdNum=1,adInfos=[dict(mallId=1,adId='A',goodsId='g',
                    reportInfo=dict(spend=dict(unit='YUAN',value='1.23')))])
            else:
                raise AssertionError('Historical backfill must skip creative requests')
            self.assertTrue(validate(answer))
            return answer

        # Retain this in-memory connection for a second sync and final checks.
        frontend = Mock(wraps=self.c)
        frontend.close = Mock()
        frontend.__enter__ = Mock(return_value=self.c)
        frontend.__exit__ = Mock(side_effect=self.c.__exit__)
        with patch.object(store,'connect',return_value=frontend), \
                patch.object(collector,'connect_shop',return_value=(Mock(),1)), \
                patch.object(collector,'post',side_effect=fake_post) as provider:
            result = collector.collect_one(self.shop,YESTERDAY,DAY,backfill_days=89)
            self.assertFalse(result['ok'],result)
            self.assertFalse(result['sections']['promotion']['ok'])
            self.assertEqual(result['sections']['promotion']['rows'],9)
            self.assertEqual(result['sections']['promotion']['remaining'],81)
            self.assertEqual(provider.call_count,3+2+9)
            for _ in range(12):
                result = collector.collect_one(self.shop,DAY-dt.timedelta(days=89),DAY,backfill=True)
                self.assertEqual(result['ok'],result['sections']['promotion']['remaining']==0,result)
            self.assertEqual(result['sections']['promotion']['remaining'],0)
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM detail_coverage'),180)
            self.assertEqual(provider.call_count,3+2+90)
            provider.reset_mock()
            result = collector.collect_one(self.shop,YESTERDAY,DAY,backfill_days=89)
            self.assertTrue(result['ok'],result)
            self.assertEqual(provider.call_count,1+2+2)
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM detail_promotion'),90)


if __name__ == '__main__':
    unittest.main()
