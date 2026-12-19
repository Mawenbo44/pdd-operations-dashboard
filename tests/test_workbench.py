import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import daily_sync
import job_history
import merchant_console as desk
import serve_dashboard as server
import shop_backup as backup


class Operations(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.key='1'*32
        self.base=self.root/'accounts'
        self.folder=self.base/self.key
        self.folder.mkdir(parents=True)
        self.store(self.base/'registry.db',"create table accounts(id,mall,status);insert into accounts values('"+self.key+"','123','ready');")
        self.store(self.folder/'pdd.db','create table detail_daily(mall_id); insert into detail_daily values(123);')
        self.store(self.folder/'collection.db','create table source_days(mid); insert into source_days values(123);')

    @staticmethod
    def store(file,sql):
        db=sqlite3.connect(file)
        db.executescript(sql)
        db.close()

    def test_concurrent_update_restarts_inconsistent_read(self):
        versions=[('first',),('second',),('second',),('second',)]
        with patch.object(desk,'fingerprint',side_effect=versions),patch.object(desk.time,'sleep'),patch.object(
                desk,'build',side_effect=[({'amount':10},{},{}),({'amount':20},{},{})]) as reader:
            summary=desk.fetch(self.folder,123,'a','summary')
            self.assertRegex(summary.pop('snapshot'),r'^[a-f0-9]{64}$')
            self.assertEqual(summary,{'amount':20})
            self.assertEqual(reader.call_count,2)

    def test_never_publish_unstable_totals(self):
        with patch.object(desk,'fingerprint',side_effect=list(range(6))),patch.object(desk.time,'sleep'),patch.object(
                desk,'build',return_value=({'amount':50},{},{})):
            with self.assertRaises(ValueError):desk.fetch(self.folder,123,'b','summary')
            self.assertNotIn((str(self.folder.resolve()),123,'b'),desk._cache)

    def test_only_healthy_unchanged_summaries_outlive_a_short_refresh(self):
        with patch.object(desk.time,'monotonic') as clock,patch.object(desk,'build') as build:
            for i,status in enumerate((dict(ok=True),dict(ok=False),dict(ok=True,busy=True),
                                       dict(ok=True,waiting=True),dict(ok=True,failed=['同步']),{})):
                with self.subTest(sync=status):
                    key=(self.folder,123,str(i))
                    build.reset_mock()
                    build.return_value=({'sync':status,'profit':-7},{},{})
                    clock.return_value=0
                    original=desk.fetch(*key,'summary')
                    self.assertEqual(desk.cached_summary(*key),original)
                    clock.return_value=46
                    self.assertEqual(desk.cached_summary(*key),original if not i else None)
                    self.assertEqual(desk.fetch(*key,'summary'),original)
                    self.assertEqual(build.call_count,2 if i else 1)
                    clock.return_value=1000
                    self.assertIsNone(desk.cached_summary(*key))

    def test_warm_report_requires_same_files_shop_and_beijing_cutoffs(self):
        import os
        args=self.folder,123,'a'
        real=dt.datetime
        with patch.object(desk,'build',return_value=({'sync':dict(ok=True)},{},{})),patch.object(desk.dt,'datetime') as clock:
            clock.now.return_value=real(2026,2,2,2,59,tzinfo=desk.TZ)
            desk.fetch(*args,'summary')
            self.assertIsNone(desk.cached_summary(self.folder,123,'b'))
            self.assertIsNone(desk.cached_summary(self.folder,124,'a'))
            for d,h,m in [(2,3,0),(2,5,0),(2,11,35),(3,0,0)]:
                self.assertIsNotNone(desk.cached_summary(*args))
                clock.now.return_value=real(2026,2,d,h,m,tzinfo=desk.TZ)
                self.assertIsNone(desk.cached_summary(*args))
                desk.fetch(*args,'summary')
            for file in ['pdd.db-wal','collection.db-wal','incremental-status.json',
                         'sync-status.json','incremental-v1.json','health.json','aftercare.db','../registry.db-wal']:
                path=self.folder/file
                path.write_bytes(b'{}')
                self.assertIsNone(desk.cached_summary(*args))
                desk.fetch(*args,'summary')
                replacement=self.folder/'new'
                replacement.write_bytes(b'[]')
                stamp=path.stat().st_mtime_ns
                os.utime(replacement,ns=(stamp,stamp))
                replacement.replace(path)
                self.assertIsNone(desk.cached_summary(*args))
                desk.fetch(*args,'summary')

    def test_backup_restore_and_scope(self):
        import decision_book as history
        import return_rules
        self.store(self.base/'registry.db',"alter table accounts add column workspace text default 'primary';")
        return_rules.configure(self.folder,123,'primary',enabled=True,revision=0,zero_reships=True)
        history.change(self.folder,123,dict(op='profile',revision=0,state='正常经营',goal='控退款'),None)
        dest=self.root/'snapshots'
        (self.folder/'browser.txt').write_text('not business data')
        (self.folder/'incremental-v1.json').write_text('{"mid":123}')
        result=backup.create(dest,base=self.base)
        self.assertTrue(result['verified'])
        archive=next(dest.glob('*.zip'))
        with zipfile.ZipFile(archive) as z:
            self.assertFalse(any('browser' in n for n in z.namelist()))
        self.assertEqual(backup.restore_copy(archive,self.root/'test'),1)
        self.assertEqual(return_rules.defaults(self.root/'test'/self.key,123),dict(zero_returns=True,zero_reships=True))
        self.assertFalse(any(return_rules.defaults(self.root/'test'/self.key,456).values()))
        restored=history.read(self.root/'test'/self.key,123)
        self.assertEqual(restored['profile']['goal'],'控退款')
        self.assertEqual(restored['revision'],1)
        with self.assertRaises(ValueError):backup.restore_copy(archive,self.folder)
        (self.folder/'incremental-v1.json').write_text('{"mid":456}')
        with self.assertRaises(ValueError):backup.create(dest,base=self.base)
        self.assertEqual(len(list(dest.glob('*.zip'))),1)

    def test_missing_snapshot_and_identity(self):
        self.store(self.folder/'collection.db','insert into source_days values(987);')
        with self.assertRaises(ValueError):backup.create(self.root/'snapshots',base=self.base)

    def test_job_interrupt_and_result(self):
        job=job_history.begin(self.folder,'快速更新')
        job_history.step(self.folder,job,1,'快速更新','未结束')
        other=job_history.begin(self.folder,'补采')
        job_history.finish(self.folder,other,0,'完成')
        self.assertEqual([x[4] for x in job_history.read(self.folder)['rows']],['完成','中断','中断'])

    def test_only_retry_idempotent_reads(self):
        with patch.object(daily_sync.time,'sleep'),patch.object(daily_sync,'request',side_effect=[
                TimeoutError(),dict(busy=False,revision=1),{},ConnectionError(),dict(busy=False,revision=2,ok=True)]) as req:
            self.assertEqual(daily_sync.refresh(self.key),'ok')
            self.assertEqual(sum(c.args[-1]=='/sync/full' for c in req.call_args_list),1)
        with patch.object(daily_sync,'request',side_effect=[dict(busy=False,revision=1),TimeoutError()]) as req:
            with self.assertRaises(TimeoutError):daily_sync.refresh(self.key)
            self.assertEqual(req.call_count,2)

    def test_repair_rechecks_delayed_report(self):
        self.store(self.folder/'pdd.db',"""create table detail_coverage(mall_id,day,kind,status,row_count,updated_at);
            insert into detail_coverage values(123,'2026-12-12','daily','complete',1,'2026-12-12T21:01:00+00:00');
            alter table detail_daily add state_date;
            alter table detail_daily add payload;
            update detail_daily set state_date='2026-12-12',
             payload='{"stateDate":"2026-12-12","payOrdrCnt":1,"payOrdrAmt":1,"sucRfOrdrCnt1d":0,"sucRfOrdrAmt1d":0}';""")
        with patch.object(server.account_manager,'get',return_value={'mall':'123'}):
            self.assertFalse(server.needs_trade_refresh(self.folder,dt.date(2026,12,13)))
            self.assertTrue(server.needs_trade_refresh(self.folder,dt.date(2026,12,14)))


class Desk(unittest.TestCase):
    def test_payment_and_confirmed_order_counts_can_differ_with_verified_receipts(self):
        d='2026-10-08'
        trade=[d,5200,5,4,0.5,0,0,20,28,0,0,None,None,None]
        audit=[d,'订单差 -3 单',2]+[None]*8+['平台完整']
        row=dict(orders=2,income=1600,profit=444,cost=500,gaps=[])
        item=desk.day_model({d:row},{},trade,audit,[d,45,45,0,45,0],(2,1600))
        self.assertEqual((item['orders'],item['detailOrders'],item['gmv'],item['income']),(5,2,5200,1600))
        self.assertEqual(item['orderSource'],'支付与成交分列')
        self.assertIsNone(item['profit'])
        self.assertIsNone(item['beforeCost'])

    def test_sale_verification_checks_each_order_not_only_the_total(self):
        from collection_report import sale_totals
        d='2026-10-08'
        with sqlite3.connect(':memory:') as db:
            db.executescript("""attach database ':memory:' as mainshop;
            create table mainshop.p_sale(mid,sn,day,income);
            create table mainshop.p_loaded(mid,kind,lo,hi);
            insert into mainshop.p_loaded values(1,'orders','2026-10-08','2026-10-08');
            insert into mainshop.p_sale values(1,'x','2026-10-08',800),(1,'y','2026-10-08',500),
                (2,'x','2026-10-08',820);""")
            parts={'x':[dict(day=d,received=800)],'y':[dict(day=d,received=500)]}
            self.assertEqual(sale_totals(db,1,parts,{d}),{d:(2,1300)})
            self.assertFalse(sale_totals(db,1,parts,set()))
            parts['x'][0]['received']=500
            parts['y'][0]['received']=800
            self.assertFalse(sale_totals(db,1,parts,{d}))

    def test_report_total_survives_an_empty_order_export_without_inventing_income(self):
        day='2026-11-02'
        trade=[day,31543,11,9,0.5,0,0,18,45,0,0,None,None,None]
        audit=[day,'订单未结或待补']+[None]*9+['平台完整']
        ad=[day,100,100,0,100,0]
        row=dict(income=None,cost=0,orders=0,fee=55,refund=0,spend=100,other=0,
                 profit=None,gaps=['订单尚未采全','商家实收待核'])
        def view():
            return desk.day_model({day:row},{},trade,audit,ad)
        v=view()
        self.assertEqual((v['gmv'],v['orders']),(31543,11))
        self.assertEqual(v['orderSource'],'交易日报')
        self.assertTrue(all(v[k] is None for k in ['income','cost','profit','beforeCost','detailOrders']))
        trade[1:3]=[0,0]
        self.assertEqual((view()['gmv'],view()['orders']),(0,0))
        audit[11]='待补'
        trade[1:3]=[None,None]
        self.assertIsNone(view()['orders'])
        audit[11]='平台完整'
        trade[1:3]=[31543,11]
        row.update(income=16003,orders=6,cost=3400,profit=12448,gaps=[])
        v=view()
        self.assertEqual((v['gmv'],v['orders'],v['detailOrders']),(31543,11,6))
        self.assertTrue(all(v[k] is None for k in ['income','cost','profit','beforeCost']))

    def test_payments_and_order_income_are_separate(self):
        d='2026-12-11'
        row=dict(income=0,orders=0,profit=-1089,cost=0,spend=967,fee=122,other=0,refund=0,gaps=[])
        inc={d:dict(cash=20460,receipt_coupon=491,bill_ready=True)}
        trade=[d,0,0,0,0,0,0,58,75,0,0,None,None,None]
        audit=[d,'核心核验通过']+[None]*10
        ad=[d,967,967,0,967,0]
        a=desk.day_model({d:row},inc,trade,audit,ad)
        self.assertEqual((a['gmv'],a['cash'],a['beforeCost'],a['profit']),(0,20460,-1089,-1089))
        self.assertEqual((a['success'],a['debited'],a['refundPending']),(0,0,0))
        missing=dict(row,refund=None,gaps=['账单与售后待核'])
        unresolved=[d,0,0,0,0,700,1,58,75,700,1,None,1,None]
        b=desk.day_model({d:missing},inc,unresolved,audit,ad)
        self.assertEqual((b['success'],b['debited'],b['refund'],b['profit']),(700,None,None,None))
        trade[2]=1
        a=desk.day_model({d:row},inc,trade,audit,ad)
        self.assertIsNone(a['profit'])
        self.assertIsNone(a['gmv'])
        self.assertFalse(desk.day_model({},inc,trade,audit,ad)['beforeCost'])
