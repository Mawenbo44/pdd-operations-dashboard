"""Cold-start work belongs off the request path. Use only synthetic registered shops."""
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import account_manager
import home_check
import merchant_console as desk
import operations_status


class SummaryPreparation(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.db=sqlite3.connect(self.base/'registry.db')
        self.addCleanup(self.db.close)
        with self.db:self.db.execute(account_manager.SCHEMA)
        self.one=self.add_shop('1',1,'primary')
        self.two=self.add_shop('2',2,'a'*32)
        self.build=self.enterContext(patch.object(desk,'build',side_effect=self.build_book))
        self.clock=self.enterContext(patch.object(desk.time,'monotonic',return_value=10))

    def add_shop(self,key,mid,space,*,status='ready',busy=False):
        folder=self.base/(key*32)
        with self.db:
            self.db.execute("insert into accounts values(?,?,NULL,NULL,?,'',?,?)",
                            (folder.name,'测试',status,str(mid),space))
        folder.mkdir()
        for db in ('pdd.db','collection.db'):
            with closing(sqlite3.connect(folder/db)) as c,c:
                c.execute('create table detail_daily(mall_id)')
                c.execute('insert into detail_daily values(?)',(mid,))
        (folder/'sync-status.json').write_text(json.dumps(dict(ok=True,busy=busy)))
        return folder,mid,'测试'

    @staticmethod
    def build_book(folder,mid,label):
        state=json.loads((folder/'sync-status.json').read_text())
        return dict(sync=state,today='2026-06-02',days=[dict(day='2026-06-01',profit=100*mid,
                    profitConfirmed=True)],inspection=dict(verified=1)),{'private':{}},{}

    def run_scan(self):
        import desk_preload
        if not hasattr(self,'scan'):self.scan=desk_preload.Patrol(self.base)
        self.scan.scan(threading.Event())

    def test_first_read_uses_prepared_summary_without_detail_residency(self):
        self.run_scan()
        self.run_scan()
        self.assertEqual(self.build.call_count,2)
        for key in (self.one,self.two):
            info=desk.cached_summary(*key)
            self.assertEqual(info['days'][0]['profit'],100*key[1])
            self.assertEqual(info,desk.fetch(*key,'summary'))
            self.assertNotIn((str(key[0]),*key[1:]),desk._cache)
            self.assertNotIn('private',json.dumps(info))
        self.assertEqual(self.build.call_count,2)
        self.assertIsNone(desk.cached_summary(self.one[0],2,'测试'))
        self.assertIsNone(desk.cached_summary(self.one[0],1,'其他'))
        self.assertEqual(desk.fetch(*self.one,'private'),{})
        self.assertEqual(self.build.call_count,3)

    def prepared_report(self,folder,mid,label):
        info,tables,data=self.build_book(folder,mid,label)
        day=info['days'][0]['day']
        info['first']=day
        info['inspection']['through']=day
        missing=(folder/'aftercare.db').is_file()
        info['home']=dict(version=1,ready=[] if missing else [day],
                          blocked={day:['collect.refund','owner.care']} if missing else {})
        return info,tables,data

    def test_scoped_operator_check_never_outputs_private_fields_or_mixes_stores(self):
        self.build.side_effect=self.prepared_report
        key=self.one[0].name
        (self.one[0]/'aftercare.db').touch()
        for workspace,shop in [('',''),('primary',''),('primary','../'),('primary',self.two[0].name),
                               ('b'*32,None),('other',None)]:
            with self.assertRaises(ValueError):home_check.screen(self.base,workspace,shop)
        self.assertEqual(self.build.call_count,0)
        seen={p:p.stat().st_mtime_ns for p in self.base.rglob('*')}
        item,=home_check.screen(self.base,'primary')
        self.assertEqual(item,dict(ref=home_check.reference('primary',key),status='blocked',ready=0,
            blocked=1,reasons={'collect.refund':1,'owner.care':1},login=False,first='2026-06-01',
            through='2026-06-01',dates={'2026-06-01':['collect.refund','owner.care']}))
        self.assertNotIn(key,repr(item))
        self.assertNotIn('测试',repr(item))
        self.assertEqual(self.build.call_count,1)
        self.assertEqual(self.build.call_args.args,self.one)
        self.assertEqual(seen,{p:p.stat().st_mtime_ns for p in self.base.rglob('*')})
        self.assertEqual(home_check.screen(self.base,'a'*32)[0]['status'],'ready')

    def test_screen_disallows_unstable_books_and_binding_changes(self):
        folder=self.one[0]
        def read():
            return home_check.screen(self.base,'primary',folder.name)[0]
        (folder/'sync-status.json').write_text('{"busy":true}')
        self.assertEqual(read()['status'],'updating')
        (folder/'sync-status.json').write_text('{}')
        (folder/'collection.db-wal').symlink_to(self.two[0]/'collection.db')
        self.assertEqual(read()['status'],'unavailable')
        (folder/'collection.db-wal').unlink()
        self.assertEqual(self.build.call_count,0)
        def revised(*args):
            info=self.prepared_report(*args)[0]
            (folder/'incremental-v1.json').write_text('{}')
            return info
        with patch.object(desk,'fetch',side_effect=lambda *args:revised(*args[:3])):
            self.assertEqual(read(),dict(ref=home_check.reference('primary',folder.name),status='updating'))
        def revoked(*args):
            info=self.prepared_report(*args[:3])[0]
            with self.db:self.db.execute("update accounts set workspace='unavailable' where mall=1")
            return info
        with patch.object(desk,'fetch',side_effect=revoked),self.assertRaises(ValueError):
            read()

    def test_preload_emits_once_on_change_and_recovers_without_a_sync_run(self):
        self.build.side_effect=self.prepared_report
        folder=self.one[0]
        (folder/'aftercare.db').touch()
        with self.assertLogs(level='INFO') as logs:
            self.run_scan()
            self.clock.return_value+=desk.STABLE_SECONDS+1
            self.run_scan()
            (folder/'aftercare.db').unlink()
            self.run_scan()
        self.assertEqual(len(logs.output),2)
        self.assertIn('1 天未发布',logs.output[0])
        self.assertIn('collect.refund',logs.output[0])
        self.assertIn('全部通过',logs.output[1])
        self.assertNotIn(folder.name,repr(logs.output))
        self.assertNotIn('测试',repr(logs.output))
        self.assertEqual(desk.report_version(*self.one),desk.cached_summary(*self.one)['snapshot'])

    def test_cached_profit_requires_positive_confirmation_or_explicit_open_estimate(self):
        day,today='2026-06-01','2026-06-02'
        original=[dict(day=day,profit=100),dict(day=day,profit=0,profitConfirmed=True),
                  dict(day=day,profit=100,profitConfirmed=1),
                  dict(day=day,profit=100,profitConfirmed=True,accounting=dict(replay='conflict')),
                  dict(day=today,profit=100),dict(day=today,profit=200,profitConfirmed=False),
                  dict(day=today,profit=300,profitConfirmed=False,estimated=True),
                  dict(day=today,profit=400,profitConfirmed=True)]
        result=desk._summary_view(dict(days=original,today=today),'a')
        self.assertEqual([r['profit'] for r in result['days']],[None,0,None,None,None,None,300,None])
        self.assertEqual(original[0]['profit'],100)

    def test_disputed_closed_amount_is_never_served_as_profit_by_any_cache(self):
        # The internal reconciliation keeps its calculation for diagnosis.
        from test_accounting_rules import DailyPolicy
        policy=DailyPolicy()
        days=[]
        for source in ('trade','orders','ads','refunds','debits','bills'):
            row=policy.sample()
            row['available'][source]=False
            self.assertEqual(policy.check(row)['state'],'blocked')
            days.append(row)
        days.append(policy.sample())
        policy.check(days[-1])
        days.append(dict(policy.sample(),day=policy.today))
        self.assertEqual(policy.check(days[-1])['state'],'open')
        self.build.side_effect=lambda *_:(dict(sync={'ok':True},days=days,today=policy.today),{},{})
        self.run_scan()
        (self.two[0]/'health.json').write_text('{}')
        for info in (desk.cached_summary(*self.one),desk.fetch(*self.one,'summary'),
                     desk.fetch(*self.two,'summary'),desk.cached_summary(*self.two)):
            self.assertEqual([row['profit'] for row in info['days']],[None]*6+[220,220])
            self.assertFalse(info['days'][-1]['profitConfirmed'])
        self.assertEqual([row['profit'] for row in days],[220]*8)

    def test_cost_change_rollover_and_registry_reassignment_always_invalidate(self):
        self.run_scan()
        original=desk.cached_summary(*self.one)
        for path in ('pdd.db','collection.db','incremental-v1.json','sync-status.json','aftercare.db'):
            if path.endswith('.json'):
                (self.one[0]/path).write_text('{"ok":true,"revision":1}')
            else:
                with closing(sqlite3.connect(self.one[0]/path)) as db,db:db.execute('create table changed(i)')
            self.assertIsNone(desk.cached_summary(*self.one))
            self.run_scan()
            self.assertNotEqual(original['snapshot'],desk.cached_summary(*self.one)['snapshot'])
        with self.db:self.db.execute("update accounts set status='retry' where id=?",(self.one[0].name,))
        self.assertIsNone(desk.cached_summary(*self.one))
        self.run_scan()
        self.assertIsNone(desk.cached_summary(*self.one))

    def test_failed_busy_foreign_and_linked_shops_do_not_block_others(self):
        self.add_shop('3',3,'b'*32,status='binding')
        self.add_shop('4',4,'c'*32,busy=True)
        self.add_shop('5',5,'bad')
        linked=self.add_shop('6',6,'d'*32)
        (linked[0]/'pdd.db').rename(linked[0]/'saved')
        (linked[0]/'pdd.db').symlink_to(self.one[0]/'pdd.db')
        def fail(folder,mid,label):
            if mid==1:raise ValueError('模拟某店尚未就绪')
            return self.build_book(folder,mid,label)
        self.build.side_effect=fail
        self.run_scan()
        self.assertEqual({c.args[1] for c in self.build.call_args_list},{1,2})
        self.assertIsNone(desk.cached_summary(*self.one))
        self.assertIsNotNone(desk.cached_summary(*self.two))
        self.run_scan()
        self.assertEqual(self.build.call_count,2)  # unchanged failure backs off
        self.build.side_effect=self.build_book
        (self.one[0]/'sync-status.json').write_text('{"ok":true,"revision":2}')
        self.run_scan()
        self.assertIsNotNone(desk.cached_summary(*self.one))

    def test_crossing_a_write_never_publishes_half_a_snapshot(self):
        def revise(folder,mid,label):
            val=self.build_book(folder,mid,label)
            (folder/'incremental-v1.json').write_text('{}')
            return val
        self.build.side_effect=revise
        self.run_scan()
        self.assertIsNone(desk.cached_summary(*self.one))
        self.build.side_effect=self.build_book
        self.run_scan()
        self.assertIsNotNone(desk.cached_summary(*self.one))

    def test_shop_gate_and_expiry_do_not_queue_or_serve_a_stale_result(self):
        key=(str(self.one[0]),*self.one[1:])
        with desk._gates[key]:
            self.run_scan()
            self.assertIsNone(desk.cached_summary(*self.one))
        self.run_scan()
        self.assertIsNotNone(desk.cached_summary(*self.one))
        self.clock.return_value+=desk.STABLE_SECONDS+1
        self.assertIsNone(desk.cached_summary(*self.one))
        self.run_scan()
        self.assertIsNotNone(desk.cached_summary(*self.one))
        (self.one[0]/'sync-status.json').write_text('{"ok":false}')
        self.run_scan()
        self.assertIsNotNone(desk.cached_summary(*self.one))
        self.clock.return_value+=desk.RECHECK_SECONDS+1
        self.assertIsNone(desk.cached_summary(*self.one))


class Inspection(unittest.TestCase):
    def test_no_partial_profit_or_today_in_closed_day_counts(self):
        begin=dt.date(2025,5,1)
        dates=[str(begin+dt.timedelta(days=n)) for n in range(6)]
        states=['verified','beforeCost','conflict','incomplete','verified','open']
        rows=[]
        for day,state in zip(dates,states):
            kinds={'conflict':['conflict','conflict'],'incomplete':['platform','collect'],'beforeCost':['owner']}
            rows.append(dict(day=day,available=dict(traffic=state!='beforeCost'),
                             profitConfirmed=state=='verified',profit=0 if state=='verified' else None,
                             accounting=dict(replay=state,stops=[dict(kind=k) for k in kinds.get(state,[])])))
        result=operations_status.inspect_period(rows,dates[0],dates[-1])
        self.assertEqual((result['expected'],result['verified'],result['beforeCost'],result['replayConflicts']),
                         (5,2,1,1))
        self.assertEqual(result['causes'],dict(collect=1,owner=1,platform=1,conflict=1))
        self.assertEqual(result['missing']['traffic'],1)
        self.assertEqual(result['through'],dates[-2])
        for invalid in (rows[1:],rows+[rows[0]],rows[:-1]+[dict(rows[-1],day=dates[0])]):
            with self.assertRaises(ValueError):operations_status.inspect_period(invalid,dates[0],dates[-1])
