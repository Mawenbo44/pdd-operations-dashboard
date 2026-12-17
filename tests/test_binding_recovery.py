"""Registration retry, durable local settings and legacy snapshot boundaries."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'work'), str(ROOT / 'work/skills/pdd-sync-shop/scripts')]
import account_manager as am
import cdp_collect as cdp
import chrome_manager as cm
import store


class CandidateBinding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.enterContext(patch.object(am, 'BASE', self.base))
        self.enterContext(patch.object(am.threading, 'Thread'))
        am.init()
        self.original = am.add('已登记')
        am.update(self.original, 'ready', '', '1')
        self.key = am.add()
        self.folder = self.base / self.key
        self.enterContext(patch.object(cm, 'DATA_DIR', str(self.folder)))
        self.enterContext(patch.object(cm, 'SHOPS_FILE', str(self.folder / 'shops.yaml')))
        for name, val in [('probe',False),('ensure_chrome',None),('_get_cookie',True),('shutdown_chrome',True)]:
            self.enterContext(patch.object(cm, name, return_value=val))
        self.enterContext(patch.object(cm.time,'sleep'))

    def attempt(self, mall):
        def login(row, env):
            return cm.add_shop('新店铺',row['chrome'],row['label'])
        def cli(env, args, timeout):
            if args[0]=='list':return {'shops':[]}
            if args[0]=='report':return {}
            self.assertEqual(args[0],'sync')
            with closing(sqlite3.connect(self.folder/'pdd.db')) as db, db:
                db.execute('create table if not exists sync_snapshot(mall_id integer)')
                db.execute('insert into sync_snapshot values(?)',(mall,))
            return dict(ok=True, mall_id=mall)
        with patch.object(am,'cli',side_effect=cli),patch.object(cm,'detect_mall_id',return_value=mall):
            am.bind(am.get(self.key),login=login)
        return am.get(self.key)

    def test_retry_starts_clean_only_for_unconfirmed_candidate(self):
        row = self.attempt(1)
        self.assertEqual((row['status'],row['mall']),('retry',None))
        # A previous version may have already written an unconfirmed snapshot.
        self.folder.mkdir(exist_ok=True)
        (self.folder/'old-marker').write_text('old')
        am.add(key=self.key)
        row = self.attempt(2)
        self.assertEqual((row['status'],row['mall']),('ready','2'))
        self.assertFalse((self.folder/'old-marker').exists())
        self.assertEqual(len(list(self.base.rglob('old-marker'))),1)
        with closing(sqlite3.connect(self.folder/'pdd.db')) as db:
            self.assertEqual(db.execute('select mall_id from sync_snapshot').fetchall(),[(2,)])
        am.add(key=self.key)
        row = self.attempt(3)
        self.assertEqual((row['status'],row['mall']),('retry','2'))
        self.assertEqual(cm.load_shops()[0]['mall_id'],2)
        am.add(key=self.key)
        self.assertEqual(self.attempt(2)['status'],'ready')

    def test_settings_failure_preserves_old_file(self):
        old = [dict(name='测试',mall_id=1)]
        cm.save_shops(old)
        for target in ('chrome_manager._dump_yaml', 'os.fsync', 'os.replace'):
            with patch(target,side_effect=OSError('simulated')),self.assertRaises(OSError):
                cm.save_shops([])
            self.assertEqual(cm.load_shops(),old)
            self.assertEqual([p.name for p in self.folder.iterdir()],['shops.yaml'])
        cm.save_shops([])
        self.assertEqual(cm.load_shops(),[])


class LegacySnapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(store,'DB_PATH',str(Path(tmp.name)/'pdd.db')))
        self.enterContext(patch.object(store,'CH_URL',''))
        self.enterContext(patch.object(cdp.time,'sleep'))

    def test_legacy_partial_does_not_replace_known_day(self):
        day='2026-01-01'
        row=dict(stateDate=day,payOrdrAmt=12,payOrdrCnt=1,sucRfOrdrAmt1d=3,sucRfOrdrCnt1d=1)
        self.assertEqual(store.insert_shop_daily(1,[row]),1)
        before=store.shop_daily_series(1)
        self.assertEqual((before[0]['pay_amt'],before[0]['rf_amt']),(12,3))
        for changed in [dict(stateDate=day),dict(row,payOrdrCnt=None),dict(row,sucRfOrdrAmt1d=''),
                        dict(row,payOrdrAmt='NaN'),dict(row,payOrdrCnt=1.5),dict(row,mallId=2)]:
            self.assertEqual(store.insert_shop_daily(1,[changed]),0)
            self.assertEqual(store.shop_daily_series(1),before)
        self.assertEqual(store.insert_shop_daily(1,[dict(row,payOrdrAmt=0,payOrdrCnt=0,sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)]),1)
        updated=store.shop_daily_series(1)[0]
        self.assertEqual((updated['pay_amt'],updated['rf_amt']),(0,0))

    def test_preserve_optional_fields_and_nonempty_snapshot(self):
        full=dict(stateDate='2026-02-01',payOrdrAmt=12,payOrdrCnt=1,sucRfOrdrAmt1d=3,
                  sucRfOrdrCnt1d=1,payOrdrUsrCnt=1,payOrdrAup=12,payUvRto=0.5,mallFavCnt=4)
        self.assertEqual(store.insert_shop_daily(1,[full]),1)
        self.assertEqual(store.insert_shop_daily(1,[dict(full,mallFavCnt=None,payOrdrAmt=15)]),0)
        row=store.shop_daily_series(1)[0]
        self.assertEqual((row['pay_amt'],row['fav_cnt']),(12,4))
        empty=dict(mall_id=1,collected_at='2026-01-01 00:00:00',goods=[])
        self.assertEqual(store.insert_snapshot(empty)['goods'],0)
        store.insert_snapshot(dict(empty,goods=[dict(id=7)]))
        with self.assertRaises(ValueError):
            store.insert_snapshot(dict(empty,collected_at='2026-01-02 00:00:00'))
        self.assertEqual([r['goods_id'] for r in store.latest_goods(1)],[7])
        session=Mock()
        session.eval.return_value='1'
        self.assertEqual(cdp.resolve_mall_id(session,[dict(mallId=1)]),1)
        with self.assertRaises(ValueError):
            cdp.resolve_mall_id(session,[dict(mall_id=1,mallId=2)])

    def test_binding_checks_goods_daily_and_events_before_publishing(self):
        session=Mock()
        session.eval.return_value='1'
        row=dict(id=7,mall_id=1)
        good=dict(total=1,goods_list=[row])
        for page in (dict(mallId=2,result=good),dict(result=dict(good,mall_id=2)),
                     dict(good,goods_list=[dict(row,sku_list=[dict(mallId=2)])])):
            with patch.object(cdp.R,'run',return_value=(True,page,None)):
                rows,err=cdp.collect_goods(session,expected=1)
            self.assertIsNone(rows)
            self.assertEqual(err['reason'],'mall_id_mismatch')
        with patch.object(cdp.R,'run',return_value=(True,good,None)):
            self.assertEqual(cdp.collect_goods(session,expected=1),([row],None))
        snapshot=dict(mall_id=1,collected_at='2026-01-01 11:00:00',goods=[row])
        store.insert_snapshot(snapshot)
        for key,name in [('dayList','day_list'),('list','commit_list')]:
            self.assertEqual(cdp.checked_items(session,1,[row],{key:[{}]},key),[{}])
            for bad in (dict(mall_id=2,result={key:[]}),{key:[dict(mallId=2)]}):
                with self.assertRaises(ValueError):
                    cdp.checked_items(session,1,[row],bad,key)
            with self.assertRaises(ValueError):
                store.insert_snapshot(dict(snapshot,goods=[dict(id=8)],**{name:[dict(mallId=2)]}))
        self.assertEqual([r['goods_id'] for r in store.latest_goods(1)],[7])

    def test_catalog_rejects_truncation_and_page_drift(self):
        def page(start,n,total):
            return True,dict(total=total,goods_list=[{'id':i} for i in range(start,start+n)]),None
        first=page(1,50,70)
        for responses in [[page(1,40,100)],[first,page(50,20,70)],[first,page(51,20,71)],
                          [page(1,50,None)],[page(i*50+1,50,3001) for i in range(60)]]:
            with patch.object(cdp.R,'run',side_effect=responses):
                goods,err=cdp.collect_goods(None)
                self.assertIsNone(goods)
                self.assertTrue(err)
        with patch.object(cdp.R,'run',side_effect=[first,page(51,20,70)]):
            goods,err=cdp.collect_goods(None)
            self.assertIsNone(err)
            self.assertEqual(len(goods),70)

    def test_catalog_callbacks_keep_the_original_page_when_replayed(self):
        calls=[]
        def capture(endpoint,request,**kwargs):
            calls.append(request)
            start=1 if len(calls)==1 else 51
            return True,dict(total=51,goods_list=[dict(id=i) for i in range(start,min(52,start+50))]),None
        with patch.object(cdp.R,'run',side_effect=capture):
            rows,error=cdp.collect_goods(None)
        self.assertIsNone(error)
        self.assertEqual(len(rows),51)
        with patch.object(cdp,'_mms_call',side_effect=lambda session,path,body:body['page']):
            self.assertEqual([request() for request in calls],[1,2])
