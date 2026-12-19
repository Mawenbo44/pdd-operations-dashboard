"""Store registration, authenticated legacy snapshots and maintenance handoff."""
from contextlib import closing
from pathlib import Path
from unittest.mock import patch, Mock
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'work'), str(ROOT)]
import account_manager as accounts
import business_ledger
import dashboard_details as dashboard
import detail_store
import job_history
import native_web
import profit_store
import serve_dashboard
import shop_backup
import today_profit
from deploy.auto import preflight


class StoreIntegrity(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = self.tmp/'work/accounts'
        self.key = 'a'*32
        self.store = self.base/self.key
        self.store.mkdir(parents=True)
        self.db = self.store/'pdd.db'
        self.snapshots = self.tmp/'backup'
        self.gate = self.tmp/'maintenance.lock'
        self.enterContext(patch.multiple(accounts,BASE=self.base,MAINTENANCE=self.gate))
        self.enterContext(patch.object(profit_store,'DB',self.db))
        self.enterContext(patch.object(detail_store,'DB',self.db))
        self.enterContext(patch.dict(os.environ, PDD_ACCOUNT_ID=self.key,PDD_ACCOUNT_DIR=str(self.store),
                                     PDD_ACCOUNT_LABEL='合成',PDD_ACCOUNT_PORT='18802'))
        self.enterContext(patch.object(dashboard.CM,'load_shops',return_value=[dict(mall_id=5,name='模拟')]))
        with closing(accounts.db()) as db, db:
            db.execute("insert into accounts values(?,'合成',18802,19232,'ready','','5','primary')",(self.key,))
        self.primary()
        with closing(business_ledger.connect(self.store)) as db,db:
            business_ledger.record(db,5,'bills',{'2026-01-01':0})

    def primary(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("create table sync_snapshot(mall_id integer,collected_at text);"
                             "insert into sync_snapshot values(5,'2026-01-02 12:00:00');")

    def backup(self):
        return shop_backup.create(self.snapshots,base=self.base)

    def test_snapshot_copy_holds_shop_lock_but_both_integrity_checks_release_it(self):
        original=sqlite3.connect
        checks=[]
        def observe(sql):
            if sql.lower().strip()=='pragma integrity_check':
                try:
                    with accounts.account_operation(self.store):checks.append(True)
                except ValueError:checks.append(False)
        def connect(*args,**kwargs):
            db=original(*args,**kwargs)
            db.set_trace_callback(observe)
            return db
        copy=shop_backup.db_copy
        def locked(*args):
            with self.assertRaises(ValueError),accounts.account_operation(self.store):self.fail('快照未经锁保护')
            copy(*args)
        with patch.object(sqlite3,'connect',side_effect=connect),patch.object(shop_backup,'db_copy',side_effect=locked):
            self.assertTrue(self.backup()['verified'])
        self.assertEqual(checks,[True]*6)

    def test_first_sync_start_failure_keeps_backup_valid_and_no_fake_coverage(self):
        # Only the snapshot created by the initial login exists.
        (self.store/'collection.db').unlink()
        with closing(accounts.db()) as db,db:
            db.execute("update accounts set mall=null,status='binding'")
        def cli(env, args, timeout):
            if args[0]=='sync':
                return dict(ok=True,mall_id=5)
            if args[0]=='list':
                return {'shops':[]}
            self.assertEqual(args,['report'])
            with patch('sys.stdout',io.StringIO()):
                dashboard.main()
        after=Mock(side_effect=OSError('first sync unavailable'))
        with patch.object(accounts,'cli',side_effect=cli):
            accounts.bind(accounts.get(self.key),login=lambda *_:dict(login_persisted=True,mall_id=5),after_ready=after)
        after.assert_called_once()
        self.assertEqual(accounts.get(self.key)['status'],'ready')
        with closing(business_ledger.connect(self.store,True)) as db:
            self.assertEqual(db.execute('select count(*) from source_days').fetchone()[0],0)
        self.assertTrue(self.backup()['verified'])
        with patch.object(preflight,'check_main'):
            self.assertEqual(preflight.check(self.tmp,shop_backup),{self.key:'5'})
        self.assertIn('合成',dashboard.read_single(self.store/'dashboard.html',5))

    def test_relogin_never_synthesizes_a_missing_book(self):
        for filename in ('collection.db','pdd.db'):
            book=self.store/filename
            displaced=book.with_suffix('.displaced')
            book.rename(displaced)
            with self.subTest(filename=filename),patch.object(accounts,'cli') as cli:
                accounts.bind(accounts.get(self.key),login=lambda *_:dict(login_persisted=True,mall_id=5))
                cli.assert_not_called()
                self.assertEqual(accounts.get(self.key)['status'],'retry')
                self.assertFalse(book.exists())
                with self.assertRaises(ValueError):
                    self.backup()
            displaced.rename(book)

    def test_initialization_failure_does_not_reserve_partial_shop(self):
        with closing(accounts.db()) as db,db:
            db.execute("update accounts set mall=null,status='binding'")
        with patch.object(accounts,'cli',side_effect=[dict(ok=True,mall_id=5),{'shops':[]}]), \
                patch('collect_phase.initialize',side_effect=OSError):
            accounts.bind(accounts.get(self.key),login=lambda *_:dict(login_persisted=True))
        self.assertIsNone(accounts.get(self.key)['mall'])
        self.assertEqual(accounts.get(self.key)['status'],'retry')
        self.assertEqual(self.backup()['stores'],0)

    def test_mismatched_legacy_store_is_not_shown(self):
        with closing(detail_store.connect()) as db:
            good=dashboard.payload(db)
        path=self.store/'dashboard.html'
        path.write_text(dashboard.render(good),encoding='utf8')
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute('update sync_snapshot set mall_id=6')
        with self.assertRaises(ValueError):
            today_profit.snapshot()
        with self.assertRaises(ValueError):
            dashboard.read_single(path,5)
        with closing(detail_store.connect()) as db, self.assertRaises(ValueError):
            dashboard.payload(db)

    def test_reads_never_recreate_or_migrate_missing_or_unverified_books(self):
        before=self.db.read_bytes()
        with self.assertRaises(sqlite3.OperationalError):
            profit_store.data(expected_mid=5)
        today_profit.snapshot()
        self.assertEqual(self.db.read_bytes(),before)
        self.db.rename(self.store/'displaced.db')
        for read in (today_profit.snapshot, profit_store.data):
            with self.assertRaises(ValueError):
                read()
            self.assertFalse(self.db.exists())

    def test_legacy_daily_with_embedded_foreign_id_is_never_carried_forward(self):
        day='2026-01-01'
        with closing(profit_store.connect()), closing(detail_store.connect()) as db,db:
            dest=self.store/'dashboard.html'
            dest.write_text(dashboard.render(dashboard.payload(db)),encoding='utf8')
            row=dict(stateDate=day,店铺ID=6,payOrdrAmt=123,payOrdrCnt=1,
                     sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)
            with db:
                db.execute("INSERT INTO detail_daily VALUES(5,?,?,?)",(day,json.dumps(row),detail_store.now()))
            for check in (self.backup, today_profit.snapshot, lambda: profit_store.data(self.store,5),
                          lambda: dashboard.payload(db), lambda: dashboard.read_single(dest,5)):
                with self.subTest(check=check),self.assertRaisesRegex(ValueError,'店铺不符'):
                    check()
            detail_store.save_daily(db,5,[dict(stateDate=day,店铺ID=5,payOrdrCnt=1)])
            raw=json.loads(db.execute("SELECT payload FROM detail_daily").fetchone()[0])
            self.assertIsNone(raw['payOrdrAmt'])
            self.assertEqual(raw['店铺ID'],5)
            self.assertTrue(self.backup()['verified'])

    def test_mixed_sale_or_old_html_is_rejected(self):
        with closing(profit_store.connect()) as db,db:
            data=dashboard.payload(db)
            db.execute("insert into p_sale(mid,sn,line,day) values(6,'demo','1','2026-01-01')")
            with self.assertRaises(ValueError):
                dashboard.payload(db)
        dest=self.store/'dashboard.html'
        for change in [dict(orders=[{'mall_id':6}]),dict(shops=[{'mall_id':6}]),dict(snapshot_times={'6':'x'})]:
            dest.write_text(dashboard.render(dict(data,**change)),encoding='utf8')
            with self.assertRaises(ValueError):
                dashboard.read_single(dest,5)

    def test_foreign_records_refuse_snapshot_and_never_rotate_good_backup(self):
        self.assertTrue(self.backup()['verified'])
        before=(self.snapshots/'latest.json').read_bytes()
        for filename,table,key in [('collection.db','bills','mid'),('pdd.db','p_cost','mid'),
                                   ('pdd.db','profit_source','shop'),('decisions.db','journal','mid'),
                                   ('aftercare.db','review','mid'),('aftercare.db','service_review','mid'),
                                   ('operations.db','launch_runs','mid')]:
            with self.subTest(table=table),closing(sqlite3.connect(self.store/filename)) as db:
                if filename=='operations.db':
                    import ops_center
                    db.executescript(ops_center.SCHEMA)
                with db:
                    db.execute(f'create table if not exists {table}({key} integer)')
                    db.execute(f'insert into {table}({key}) values(6)')
                with self.assertRaisesRegex(ValueError,'登记店铺'):
                    self.backup()
                with db:
                    db.execute(f'delete from {table}')
                self.assertEqual((self.snapshots/'latest.json').read_bytes(),before)
        self.assertEqual(len(list(self.snapshots.glob('stores-*.zip'))),1)

    def test_restore_rechecks_ownership_even_with_matching_digests(self):
        self.backup()
        original=next(self.snapshots.glob('stores-*.zip'))
        with zipfile.ZipFile(original) as archive:
            files={k:archive.read(k) for k in archive.namelist()}
        path=self.tmp/'extra.db'
        with closing(sqlite3.connect(path)) as db:
            db.executescript('create table journal(mid);insert into journal values(6)')
        manifest=json.loads(files['manifest.json'])
        name=self.key+'/decisions.db'
        files[name]=path.read_bytes()
        manifest['files'][name]=shop_backup.digest(path)
        files['manifest.json']=json.dumps(manifest)
        with zipfile.ZipFile(self.tmp/'mixed.zip','w') as z:
            for k,v in files.items():
                z.writestr(k,v)
        with self.assertRaisesRegex(ValueError,'登记店铺'):
            shop_backup.restore_copy(self.tmp/'mixed.zip',self.tmp/'restore')

    def test_restart_reconciles_memory_file_and_interrupted_job_once(self):
        status=self.store/'sync-status.json'
        status.write_text(json.dumps(dict(busy=True,revision=3,waiting=True)))
        job=job_history.begin(self.store,'全量')
        job_history.step(self.store,job,1,'全量','已完成步骤')
        job_history.finish(self.store,job,1,'完成')
        with accounts.account_operation(self.store):
            accounts.init()
            self.assertTrue(json.loads(status.read_text())['busy'])
        with patch.multiple(serve_dashboard,STATUS=status,PRIMARY=False,state={}):
            serve_dashboard.resume()
            current=json.loads(status.read_text())
            self.assertEqual(current,serve_dashboard.state)
            self.assertFalse(current['busy'] or current['ok'] or current['waiting'])
            self.assertEqual(current['revision'],4)
            self.assertTrue(current['finished'])
            accounts.init()
            self.assertEqual(json.loads(status.read_text()),current)
        self.assertCountEqual([r[4] for r in job_history.read(self.store)['rows']],['完成','中断'])
        preflight.check_idle(self.store)

    def test_overview_reports_partial_scope_including_retry_shop(self):
        day='2026-01-01'
        rows=[accounts.get(self.key),dict(id='b'*32,status='retry',mall='6',label='待重登'),
              dict(id='c'*32,status='retry',mall=None,label='首次扫码')]
        for amount in (7900,0):
            info=dict(days=[dict(day=day,profit=amount,profitConfirmed=True,estimated=False,gaps=[])],
                      today='2026-01-02',stamp='')
            with patch.object(native_web.merchant_console,'fetch',return_value=info):
                result=native_web.overview(day,rows)
                self.assertEqual(result['coverage'],dict(expected=2,available=1,complete=False))
                self.assertEqual(len(result['shops']),2)
                self.assertTrue(result['shops'][1]['gaps'])
                self.assertIsNone(result['total'])
                self.assertEqual(result['availableSubtotal'],amount)
                self.assertEqual(native_web.overview(day,rows[:1])['total'],amount)

    def test_store_lock_is_exclusive_and_reusable_on_supported_hosts(self):
        with accounts.account_operation(self.store):
            with self.assertRaisesRegex(ValueError,'采集或登录'):
                with accounts.account_operation(self.store):self.fail('double writer')
        with accounts.account_operation(self.store):pass

    def test_windows_dispatch_preserves_shared_gate_and_exclusive_store(self):
        self.gate.touch()
        with (patch.object(accounts,'os',name='nt') as host,
              patch.object(accounts,'_windows_lock',create=True) as lock):
            host.name='nt'
            with accounts.account_operation(self.store):
                self.assertEqual([(Path(c.args[0].name),c.args[1]) for c in lock.call_args_list],
                                 [(self.gate,False),(self.store/'operation.lock',True)])
            lock.side_effect=[None,BlockingIOError()]
            with self.assertRaisesRegex(ValueError,'采集或登录'):
                with accounts.account_operation(self.store):self.fail('busy writer')
            lock.side_effect=OSError()
            with self.assertRaises(accounts.MaintenanceBusy):
                with accounts.writing():self.fail('unavailable gate')

    @unittest.skipUnless(os.name=='posix','Linux publisher')
    def test_maintenance_rejects_admission_and_covers_async_handoff(self):
        import fcntl
        self.gate.touch()
        with self.gate.open('rb') as gate:
            fcntl.flock(gate,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(accounts.MaintenanceBusy):
                accounts.add('维护期间不能新增')
            with self.assertRaises(accounts.MaintenanceBusy):
                with accounts.account_operation(self.store):
                    self.fail('write admitted')
            for cls,verb in [(native_web.Gateway,'send'),(serve_dashboard.Handler,'reply')]:
                handler=Mock(command='POST',path='/accounts/add',headers={
                    'X-Pdd-Gateway':'public','X-Pdd-Proxy-Token':'a'*64,
                    'X-Pdd-Workspace':'primary','X-Pdd-Role':'owner'})
                with patch('gateway_identity.credential',return_value='a'*64):
                    cls.do_POST(handler)
                self.assertEqual(getattr(handler,verb).call_args.args[0],503)
            fcntl.flock(gate,fcntl.LOCK_UN)
            ready=threading.Event()
            release=threading.Event()
            def run():
                ready.set()
                release.wait(5)
            factory=threading.Thread
            workers=[]
            def start(**options):
                worker=factory(**options)
                workers.append(worker)
                return worker
            try:
                with patch.object(threading,'Thread',side_effect=start):
                    accounts.start_task(run,store=self.store)
                self.assertTrue(ready.wait(2))
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(gate,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaises(ValueError):
                    with accounts.account_operation(self.store):
                        self.fail('second write admitted')
            finally:
                release.set()
                for worker in workers:
                    worker.join(5)
            fcntl.flock(gate,fcntl.LOCK_EX|fcntl.LOCK_NB)


class BindingOrigin(unittest.TestCase):
    def test_domain_configuration_matches_login_gateway_and_both_health_probes(self):
        import web_binding
        from deploy import site_origin
        from deploy.auto.auth_form import configured_host, ORIGIN_FILE
        tmp=Path(self.enterContext(tempfile.TemporaryDirectory()))
        for host in ('pdd.aitianhui.cn','merchant.example.org'):
            origin='https://'+host
            folder=tmp/host
            site_origin.render(origin,folder)
            self.assertEqual(configured_host(folder/ORIGIN_FILE.name),host)
            config=(folder/'site.conf').read_text()
            self.assertIn(f'server_name {host};',config)
            self.assertIn(f'if ($http_origin != "{origin}")',config)
            for unit in site_origin.SERVICES:
                self.assertIn(f'EnvironmentFile={ORIGIN_FILE}',
                              (folder/f'pdd-{unit}.service.d/40-site.conf').read_text())
            with patch.dict(os.environ,PDD_WEB_ORIGIN=origin):
                self.assertTrue(web_binding.allowed_origin(origin))
                for wrong in (origin+'/',origin+'.example.org',None,'http://'+host,'null'):
                    self.assertFalse(web_binding.allowed_origin(wrong))
        for bad in ('http://store.example.org','https://foo.example.org/','https://*.example.org',
                    'https://merchant.example.org\nother','https://bad..example.org'):
            with self.assertRaises(ValueError):
                site_origin.render(bad,tmp/'invalid')
        self.assertFalse((tmp/'invalid').exists())
