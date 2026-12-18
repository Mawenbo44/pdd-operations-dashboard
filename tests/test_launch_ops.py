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

    def test_price_holes_in_single_or_coupon_range_block_stale_drafts(self):
        raw=dict(self.raw,cost=472,goalType='rate',goal=500,feeBps=60,
                 shipping=0,pack=0,risk=0,ad=0,specs=[1])
        for promo,group,single in ((0,500,501),(1,501,504),(2,502,505)):
            with self.subTest(promo=promo):
                p=self.call('plan',input=dict(raw,promo=promo),demo=False)
                r=self.call('selectPlan',id=p['id'],plan='balanced',units=[1])
                d=self.call('launchDraft',id=r['id'],verified=True,variants=[
                    dict(units=1,stock=20,price=group,singlePrice=single)])
                self.assertIn('目标利润',str(d['launchBlocks']))
                run=dict(r,draftId=d['id'])
                with patch.object(launch,'load',return_value=[run]):
                    with self.assertRaises(ops.Invalid):
                        launch.validate_draft(None,1,dict(d,launchBlocks=[]))

    def test_matching_photo_requires_more_than_an_unlisted_substring(self):
        photos=[dict(title='花瓶清洁刷',key='unrelated',goodsId='1'),
                dict(title='花瓶',key='same',goodsId='2')]
        with patch.object(launch.launch_media,'library',return_value=photos):
            p=self.call('plan',input=dict(self.raw,name='花瓶'))
        self.assertEqual(p['photoKeys'],['same'])

    def test_weight_is_fixed_and_fractional_units_keep_whole_pack_stock(self):
        for name,cost,quantity,purchase in [
                ('白砂糖5斤',200,2.5,500), ('白砂糖250克',201,0.25,51),
                ('白砂糖250g×2袋',201,0.5,101), ('白砂糖2公斤（4斤）',201,2,402)]:
            with self.subTest(name=name):
                raw=dict(self.raw,name=name,unit='公斤',cost=cost,specs=[])
                run=self.call('plan',input=raw,demo=True)
                for plan in run['plans']:
                    self.assertEqual([(s['units'],s['purchase']) for s in plan['skus']],[(quantity,purchase)])
                with self.assertRaises(ops.Invalid):
                    self.call('selectPlan',id=run['id'],plan='balanced',units=[1])
                chosen=self.call('selectPlan',id=run['id'],plan='balanced',units=[quantity])
                self.assertNotIn(' 1公斤',chosen['copy']['title'])
                d=self.call('launchDraft',id=run['id'],variants=[dict(units=quantity,stock=7)])
                self.assertEqual(d['preview']['summary']['variants'][0]['quantity'],7)
                self.assertEqual(d['product']['pricing']['net'],raw['goal'])
                p=d['product']['input']
                self.assertEqual(p['cost']*p['units'],purchase)

    def test_reject_ambiguous_or_inconsistent_weight(self):
        for name,unit,specs in [('白砂糖5斤','公斤',[1]),('白砂糖500克','件',[]),
                                ('白砂糖500克+500克','公斤',[]),('白砂糖1斤或3斤','斤',[]),
                                ('白砂糖20.5克','斤',[]),('白砂糖五斤','公斤',[])]:
            with self.subTest(name=name),self.assertRaises(ops.Invalid):
                self.call('plan',input=dict(self.raw,name=name,unit=unit,specs=specs),demo=True)

    def test_complete_pack_weight_is_required_before_pricing(self):
        base=dict(cost=200,goal=300,shipping=400,pack=40,risk=0,promo=0,feeBps=0)
        for label in ['每箱5斤共2箱','总重10斤分2箱','500克×10袋','每盒0.5公斤共10盒','每箱5斤共计2箱']:
            with self.subTest(label=label):
                run=self.call('plan',input=dict(base,name='白砂糖'+label),demo=True)
                sku=run['plans'][1]['skus'][0]
                self.assertEqual((sku['units'],sku['purchase'],sku['price'],sku['net']),(10,2000,2740,300))
        for label in ['500克×十袋','500g*2*10','每箱5斤共两箱','500克×2.5','500克送赠品','每袋5斤共2箱',
                      '每袋5斤×2箱','每箱5斤共2','每篓5斤共2篓','500克乘10']:
            with self.subTest(label=label),self.assertRaises(ops.Invalid):
                self.call('plan',input=dict(base,name='白砂糖'+label),demo=True)

    def test_single_pack_weight_needs_an_explicit_multiplier_or_total(self):
        base=dict(unit='斤',cost=200,goal=300,shipping=400,pack=40,risk=0,promo=0,feeBps=0)
        for label in ('单份5斤，共10份装','单袋5斤共10袋','单小袋5斤共10小袋','5斤装/份共10份'):
            with self.subTest(label=label):
                plan=self.call('plan',input=dict(base,name='白砂糖'+label))
                sku=plan['plans'][1]['skus'][0]
                self.assertEqual((sku['units'],sku['purchase'],sku['price']),(50,10000,10740))
        plan=self.call('plan',input=dict(base,name='白砂糖总重5斤共10袋'))
        self.assertEqual(plan['plans'][1]['skus'][0]['units'],5)
        for label in ('5斤装共10袋','单袋5斤共10份','单袋总重5斤共10袋'):
            with self.subTest(label=label),self.assertRaises(ops.Invalid):
                self.call('plan',input=dict(base,name='白砂糖'+label))

    def test_whole_portion_and_legacy_draft_recheck(self):
        base=dict(cost=200,goal=300,shipping=400,pack=40,risk=0,promo=0,feeBps=0)
        for label in ('5斤/份，10份装','每份5斤，10份装'):
            plan=self.call('plan',input=dict(base,name='白砂糖'+label))
            s=plan['plans'][1]['skus'][0]
            self.assertEqual((s['units'],s['purchase'],s['price'],s['net']),(50,10000,10740,300))
            with self.assertRaises(ops.Invalid):
                self.call('selectPlan',id=plan['id'],plan='balanced',units=[5])
        for name,unit in [('白砂糖1斤半','斤'),('样品10件×2','件'),('白砂糖每篓5斤，10篓','斤'),
                          ('白砂糖十份装','斤'),('白砂糖500克×1袋+1袋','斤')]:
            with self.assertRaises(ops.Invalid):
                self.call('plan',input=dict(base,name=name,unit=unit))
        run=self.call('plan',input=dict(base,name='白砂糖5斤'))
        run=self.call('selectPlan',id=run['id'],plan='balanced',units=[5])
        draft=self.call('launchDraft',id=run['id'],verified=True,variants=[dict(units=5,stock=1)])
        with closing(sqlite3.connect(self.root/self.k/ops.FILE)) as db,db:
            old=launch.load(db,1,run['id'])[0]
            old['input']['name']='白砂糖5斤/份，10份装'
            old.pop('sizeVersion')
            launch._save(db,1,old)
            draft.update(state='pending',launchBlocks=[])
            ops._put(db,1,'draft',draft)
        with patch('ops_publish.submit',side_effect=AssertionError('unexpected submit')):
            with self.assertRaisesRegex(ops.Invalid,'规格不一致'):
                self.call('confirm',id=draft['id'])

    def test_trial_checks_receipt_at_request_and_approval(self):
        run=self.choose(self.plan(False))
        draft=self.call('launchDraft',id=run['id'],verified=True,
                        variants=[dict(units=s['units'],stock=2) for s in run['variants']])
        self.call('budget',limit=1000,auto=False)
        def request(gid):
            return self.call('launchTrial',role='operator',id=run['id'],goodsId=gid,
                             start=ops.stamp()[:10],amount=800,targetBps=500)
        def official(commit):
            receipt=dict(goodsId='101',commitId='1234',mallId='1')
            draft.update(mode='live',state='approved',submission=receipt,
                         report=dict(receipt,state='approved',commitId=commit),launchBlocks=[])
            with closing(sqlite3.connect(self.root/self.k/ops.FILE)) as db,db:
                ops._put(db,1,'draft',draft)
        catalog=dict(opportunities=[dict(goodsId=g) for g in ('101','202')])
        with patch.object(ops,'_analysis',return_value=catalog):
            stale=request('202')
            official('1234')
            with self.assertRaisesRegex(ops.Invalid,'审核回执'):
                self.call('approve',id=stale['id'])
            self.call('reject',id=stale['id'],reason='旧页面申请')
            with self.assertRaisesRegex(ops.Invalid,'审核回执'):
                request('202')
            accepted=request('101')
            official('5678')
            with self.assertRaisesRegex(ops.Invalid,'审核回执'):
                self.call('approve',id=accepted['id'])
            self.assertEqual(ops.dashboard(self.root,'team1',self.k,view='tasks')['budget']['reserved'],0)
            official('1234')
            self.assertEqual(self.call('approve',id=accepted['id'])['state'],'approved')
            self.assertEqual(ops.dashboard(self.root,'team1',self.k,view='tasks')['budget']['reserved'],800)

    def test_generated_fractional_title_roundtrips_through_preview(self):
        today=launch.stamp()[:10]
        stock=[[today,'1',key,'白砂糖',spec,'在售',5,1600,1400,0]
               for key,spec in [('A','4斤'),('B','750克')]]
        for unit,choices in [('斤',[4,1.5]),('公斤',[2,0.75])]:
            with self.subTest(unit=unit),patch.object(launch.insight,'_read',return_value=(stock,{}, {},[])):
                run=self.call('plan',demo=True,input=dict(self.raw,name='白砂糖',unit=unit,specs=[]))
                chosen=self.call('selectPlan',id=run['id'],plan='balanced',units=choices)
                variants=[dict(units=v['units'],stock=5) for v in chosen['variants']]
                draft=self.call('launchDraft',id=run['id'],variants=variants)
                self.assertIn(str(choices[1])+unit,chosen['copy']['title'])
                self.assertNotIn('多规格共用标题',str(draft['preview']['blockers']))
                product=draft['product']
                fake='白砂糖 10斤 / 1.5斤 可选'
                product.update(title=fake,titles=[fake])
                self.assertFalse(launch.publish._bundle_title(product,product['input']))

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
