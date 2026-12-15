"""Shop isolation, immutable approval and rollback-safe demo. Synthetic shop only."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import launch_ops as launch
import ops_center as ops


class TestLaunch(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root=Path(d.name)
        self.k='1'*32
        self.other='2'*32
        with closing(sqlite3.connect(self.root/'registry.db')) as db,db:
            db.execute('create table accounts(id,workspace,mall,label,status)')
            for i,k in enumerate([self.k,self.other],1):
                db.execute('insert into accounts values(?,?,?,?,?)',(k,'team'+str(i),str(i),'测试店','ready'))
                (self.root/k).mkdir()
        self.raw=dict(name='样本白砂糖',cost=200,goal=300,unit='斤',specs=[6,10],shipping=300,feeBps=100,
                      pack=50,risk=50,promo=0,ad=300,daily=3000)
        c=patch.dict('os.environ',{'CREDENTIALS_DIRECTORY':''})
        c.start()
        self.addCleanup(c.stop)

    def call(self,op,key=None,role='owner',nonce=None,**body):
        return ops.perform(self.root,'team1' if key is None else 'team2',role,
                           dict(op=op,shop=key or self.k,mall='2' if key else '1',nonce=nonce or uuid.uuid4().hex,**body))

    def plan(self,demo=True):
        return self.call('plan',demo=demo,input=self.raw)

    def choose(self,p):
        return self.call('selectPlan',id=p['id'],plan='balanced',units=[6,10])

    def test_three_inputs_read_only_and_roles(self):
        out=ops.dashboard(self.root,'team1',self.k,view='launch')
        self.assertFalse(out['launch']['runs'])
        self.assertFalse(list((self.root/self.k).iterdir()))
        with self.assertRaises(PermissionError):
            self.call('plan',role='viewer',input=self.raw)
        with self.assertRaises(LookupError):
            ops.dashboard(self.root,'team2',self.k,view='launch')
        p=self.call('plan',input=dict(name='白砂糖',cost=200,goal=300))
        self.assertEqual(len(p['plans']),3)
        self.assertIsNone(p['plans'][0]['skus'][0]['net'])
        self.assertEqual(ops.dashboard(self.root,'team2',self.other,view='launch')['launch']['runs'],[])
        with self.assertRaises(ops.Invalid):
            self.call('selectPlan',key=self.other,id=p['id'],plan='steady',units=[1])

    def test_nonce_and_immutable_options(self):
        nonce=uuid.uuid4().hex
        p=self.call('plan',input=self.raw,nonce=nonce)
        self.assertTrue(self.call('plan',input=self.raw,nonce=nonce)['duplicate'])
        with self.assertRaises(ops.Invalid):
            self.call('plan',input=dict(self.raw,cost=999),nonce=nonce)
        for units in ([4],[10,10],[True],[]):
            with self.assertRaises(ops.Invalid):
                self.call('selectPlan',id=p['id'],plan='balanced',units=units)
        r=self.choose(p)
        self.assertTrue(all(s['sku'] in r['copy']['title'] for s in r['variants']))
        with self.assertRaises(ops.Invalid):
            self.choose(p)
        with self.assertRaises(ops.Invalid):
            self.call('launchDraft',id=p['id'],variants=[{'units':6}])
        with self.assertRaises(ops.Invalid):
            self.call('launchTrial',id=p['id'],goodsId='245')

    def test_profit_goal_guard_for_changed_price_and_quantity(self):
        r=self.choose(self.plan(False))
        lines=[dict(units=s['units'],stock=5,price=s['price']-1,singlePrice=s['singlePrice']) for s in r['variants']]
        d=self.call('launchDraft',id=r['id'],variants=lines,verified=True)
        self.assertEqual([v['pricing']['net'] for v in d['product']['variants']],[299,299])
        self.assertEqual([v['quantity'] for v in d['preview']['summary']['variants']],[5,5])
        self.assertTrue(any('目标利润' in m for m in d['launchBlocks']))
        with self.assertRaises(ops.Invalid):
            self.call('request',id=d['id'])

    def test_dry_run_never_writes_to_marketplace(self):
        r=self.choose(self.plan())
        with self.assertRaisesRegex(ops.Invalid,'演练方案'):
            self.call('launchTrial',id=r['id'],goodsId='245')
        lines=[dict(units=s['units'],stock=None) for s in r['variants']]
        with patch('ops_publish.submit',side_effect=AssertionError('unexpected outbound write')):
            d=self.call('launchDraft',id=r['id'],variants=lines,demo=False)
            self.assertTrue(d['demo'])
            self.assertEqual(self.call('rehearse',id=d['id'])['mode'],'simulation')
            q=ops.dashboard(self.root,'team1',self.k,view='launch')
            done=self.call('approve',id=d['id'],kind='draft',approval=q['drafts'][0]['approval'])
            self.assertEqual(done['state'],'simulated')
            self.assertNotIn('submission',done)
        self.assertEqual(q['launch']['runs'][0]['draftId'],d['id'])
        self.assertFalse((self.root/self.k/'pdd.db').exists())

    def test_memory_uses_latest_feedback_per_trial(self):
        analysis=dict(trials=[dict(id='t',title='试验',stage=7,goodsId='9')],
                      learning=dict(rows=[dict(id='b',experimentId='t',latest=True,outcome='证据待核',changeBps=None)]))
        log=[dict(experimentId='t',id=i,verdict=v,checked='2026-01-01',note='复核结果')
             for i,v in [('b','stop'),('a','keep')]]
        result=launch._memory(dict(feedback=log),analysis)
        self.assertEqual([(r['goodsId'],r['verdict']) for r in result],[('9','stop')])
