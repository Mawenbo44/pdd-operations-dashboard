"""Synthetic shop-only examples for product decisions. No browser or provider requests."""
import datetime as dt
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'work'))
import competition
import launch_ops
import ops_insights as ops
import peer_daily
import test_payment_reconciliation as fixture


class OperatorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.start = dt.date(2026, 9, 1)
        self.today = self.start + 30*ops.DAY
        self.exp = dict(id='e', title='大包装测试', goodsId='1', start=str(self.start), budget=5000, targetBps=1000)
        self.title = '云南甘蔗一级白砂糖'
        self.stock = [[str(self.today)+' 05:10', '1', 'A', self.title, '10斤', '在售', 40, 3000, 2499, 900]]
        self.days = []
        self.tables = {k:dict(rows=[]) for k in ('items', 'adproducts', 'traffic')}
        for n in range(31):
            d = str(self.start+n*ops.DAY)
            spend = 100 if n<15 else 50
            self.days.append(dict(day=d, income=1200, detailOrders=2, adStatus='金额相符', unassigned=0,
                  adReport=spend+20, adAccount=spend+20, adAssigned=spend+20, spend=spend+20,
                  available=dict.fromkeys(['dealEvidence','bills','debits','refunds','ads','traffic','paymentProof'],True)))
            for gid, sku, amount, promo, qty in [('1','A',1000,spend,2),('2','B',200,20,1)]:
                self.tables['items']['rows'].append([d, 'private-'+d+sku, gid, sku, self.title, '10斤', qty,
                    None,None,None,amount,100,'已发货',None,0,0,0,'已核',0,amount-100])
                self.tables['adproducts']['rows'].append([d,gid,'test','test',promo])
                self.tables['traffic']['rows'].append([d,gid,10,15,qty,qty,0,qty,0,'支付日一致'])

    def test_supplements_validate_receipts_without_inflating_demand_or_stock(self):
        items=self.tables['items']
        items['supplements']=[]
        for row in items['rows']:
            if row[3]=='A':
                row[6]=row[10]
                items['supplements'].append(row[1])
        facts=ops._Facts(dict(days=self.days),self.tables,self.today)
        self.assertEqual(len(facts.sales),30)
        self.assertEqual(sum(facts.skus.values()),30)
        self.assertEqual(set(facts.sales[str(self.start)]),{'2'})
        self.assertTrue(all(r['sku']!='A' for r in facts.catalog(self.stock)))
        items['rows'][0][10]+=1
        self.assertNotIn(str(self.start),ops._Facts(dict(days=self.days),self.tables,self.today).sales)

    def result(self, *, today=None, feedback=None, peers=None, exp=None):
        with patch.object(ops, '_read', return_value=(self.stock,dict(days=self.days),self.tables,[])):
            result = ops.analyze(self.folder,1,[exp or self.exp],feedback or [],today or self.today,peers=peers)
        self.assertNotIn('private-',json.dumps(result,allow_nan=False))
        return result

    def test_managed_dashes_only_bound_by_fully_reconciled_zero(self):
        day=self.days[0]
        day.update(adAssigned=0,spend=0,adAccount=0,adReport=0)
        a,b=self.tables['adproducts']['rows'][:2]
        a[3:]=['全店托管',None]
        b[4]=0
        def first():
            return self.result()['trials'][0]['stages'][0]['spend']
        self.assertEqual(first(),0)
        for field,value in [('adAccount',None),('adReport',1),('adAssigned',1),('unassigned',1),
                            ('adStatus','部分费用未分商品'),('spend',False)]:
            with patch.dict(day,{field:value}):
                self.assertIsNone(first())
        with patch.dict(day,dict(adAssigned=50,spend=50,adAccount=50,adReport=50)):
            b[4]=50
            self.assertIsNone(first())
        b[4]=0
        a[3]='未说明'
        self.assertIsNone(first())

    def test_closed_day_milestones_and_budget_while_between_checkpoints(self):
        trial=self.result()['trials'][0]
        self.assertEqual([s['day'] for s in trial['stages']],[1,3,7,14,30])
        self.assertEqual((trial['stage'],trial['nextDay'],trial['orders'],trial['units']),(30,None,30,60))
        self.assertEqual((trial['income'],trial['spend'],trial['rateBps'],trial['gross']),(30000,2250,750,27000))
        self.assertEqual((trial['uv'],trial['paidUnits']),(300,60))
        self.assertIsNone(trial['profit'])
        self.assertEqual(trial['stages'][0]['status'],'继续观察')
        self.assertEqual(trial['stages'][0]['due'],'2026-09-02')
        t=self.result(today='2026-09-03',exp=dict(self.exp,budget=150))['trials'][0]
        self.assertEqual((t['elapsed'],t['stage'],t['nextDay'],t['spend']),(2,1,'2026-09-04',200))
        self.assertEqual(t['status'],'预算超限')
        self.assertEqual(t['stages'][1]['status'],'未到期')
        self.assertIsNone(t['stages'][1]['orders'])
        self.assertEqual(self.result(today=self.start)['trials'][0]['stage'],0)
        historical=self.result(today=self.today+ops.DAY)['trials'][0]
        self.assertEqual((historical['stage'],historical['elapsed'],historical['orders']),(30,31,30))
        self.assertEqual(self.result(exp=dict(self.exp,targetBps=749))['trials'][0]['status'],'费率超限')

    def test_loss_after_verified_promotion_requires_attention_even_within_budget(self):
        order=self.tables['items']['rows'][0]
        for gross,expected in [(50,'控制投入'),(100,'控制投入'),(101,'继续观察'),(None,'待核')]:
            order[19]=gross
            order[11]=None if gross is None else order[10]-gross
            t=self.result(today=self.start+ops.DAY)['trials'][0]
            self.assertEqual(t['status'],expected)
            self.assertEqual(t['afterAds'],None if gross is None else gross-100)
            self.assertIsNone(t['profit'])
            if expected=='控制投入':
                self.assertIn('暂停加投',t['action'])
                self.assertIn('未扣公共费用',t['evidence'])
        order[19]=50
        self.days[0]['available']['ads']=False
        t=self.result(today=self.start+ops.DAY)['trials'][0]
        self.assertIsNone(t['afterAds'])
        self.assertEqual(t['status'],'待核')

    def test_replay_lost_evidence_recovery_and_expiry_never_shift_window(self):
        original=self.result()['trials'][0]
        saved=dict(replay=original,lessons=[original['evidence']+' '+original['action']],asOf=str(self.today))
        def refresh(today):
            with patch.object(ops,'_read',return_value=(self.stock,dict(days=self.days),self.tables,[])), \
                    patch.object(launch_ops,'stamp',return_value=str(today)):
                launch_ops.refresh_replays(self.folder,1,[saved])
            self.assertEqual(saved['replay']['start'],original['start'])
            self.assertEqual(saved['replay']['goodsId'],original['goodsId'])
            return saved['replay']
        self.days[15]['available']['dealEvidence']=False
        partial=refresh(self.today)
        self.assertEqual(partial['status'],'待核')
        self.assertIsNone(partial['orders'])
        self.assertIn('成交订单已核 29/30 天',partial['gaps'])
        self.assertNotIn('成交 30 单',str(saved['lessons']))
        self.assertEqual(partial['stages'][3]['orders'],14)
        self.days[15]['available']['dealEvidence']=True
        self.assertEqual(refresh(self.today+ops.DAY)['orders'],30)
        expired=refresh(self.today+60*ops.DAY)
        self.assertTrue(expired['stale'])
        self.assertIsNone(expired['orders'])
        self.assertFalse(expired['stages'])
        self.assertEqual(original['orders'],30)
        self.assertNotIn('成交 30 单',str(saved['lessons']))

    @unittest.skipUnless(shutil.which('node'),'需要 Node.js 检查复盘展示')
    def test_latest_trial_and_action_before_history_between_checkpoints(self):
        script=(Path(ops.__file__).parent/'launch.js').read_text(encoding='utf8')
        script=script.replace('return Object.freeze({show,bind,','return Object.freeze({stagePanel,show,bind,')
        fixture="""const window={}, esc=String, money=val=>'money'+val, fmt=String, chip=String;
const assert=require('node:assert/strict');"""
        for day in [2,4,8]:
            t=self.result(today=self.start+day*ops.DAY,exp=dict(self.exp,budget=day*100-50))['trials'][0]
            code=fixture+'\n'+script+'\nconst trial='+json.dumps(t)+""";
const page=window.OpsLaunch.stagePanel(trial,false);
const current=page.split('<details')[0];
assert(current.includes('截至第 '+trial.elapsed+' 天'));
assert(current.includes('money'+trial.spend));
assert(current.includes(trial.action) && current.includes('预算超限'));
assert(!current.includes('继续观察'));
assert(page.includes('查看各复盘节点'));
"""
            run=subprocess.run(['node','-'],input=code,encoding='utf8',capture_output=True,timeout=10)
            self.assertEqual(run.returncode,0,run.stderr)

    def test_no_inference_from_partial_sources(self):
        self.days[26]['available']['dealEvidence']=False
        self.days[28]['unassigned']=5
        self.tables['traffic']['rows'][58][8]=1
        result=self.result()
        trial=result['trials'][0]
        self.assertEqual(trial['status'],'待核')
        for k in ('orders','units','income','spend','rateBps','paidUnits'):
            self.assertIsNone(trial[k],k)
        sku=result['opportunities'][0]
        self.assertEqual((sku['skuUnits'],sku['skuFrom'],sku['skuTo'],sku['skuDays']),(6,'2026-09-28','2026-09-30',3))
        self.assertEqual(sku['sold30'],900)
        self.assertIn('全规格',sku['sold30Basis'])
        self.assertEqual(self.result(exp=dict(self.exp,goodsId='unknown'))['trials'][0]['status'],'待核')

    def test_missing_costs_and_duplicate_or_mispriced_orders(self):
        self.tables['items']['rows'][0][19]=None
        current=self.result()['trials'][0]
        self.assertIsNone(current['gross'])
        self.assertEqual(current['income'],30000)
        self.assertTrue(any('成本' in s for s in current['gaps']))
        self.tables['items']['rows'][0][10]=999
        self.assertIsNone(self.result()['trials'][0]['income'])
        self.tables['items']['rows'][0][10]=1000
        self.tables['items']['rows'][0][1]=self.tables['items']['rows'][1][1]
        self.assertIsNone(self.result()['trials'][0]['income'])

    def test_feedback_uses_deduplicated_tests_and_equal_closed_comparison_days(self):
        entry=dict(id='x',experimentId='e',checked='2026-09-15T14:00:00+08:00',verdict='adjust',note='private-note')
        result=self.result(feedback=[entry,entry,dict(entry,id='old',verdict='keep',checked='2026-09-13'),
                             dict(entry,id='unknown',experimentId='other'),dict(entry,id='mall',mid=2)])
        learn=result['learning']
        self.assertEqual((learn['total'],learn['reviewed'],learn['adjust'],learn['keep']),(2,1,1,0))
        self.assertEqual((learn['compared'],learn['improved'],learn['rows'][0]['changeBps']),(1,1,-500))
        self.assertEqual([r['latest'] for r in learn['rows']],[True,False])
        self.assertIn('不能证明因果',learn['summary'])
        self.assertEqual(self.result(feedback=[entry],today='2026-09-22')['learning']['compared'],0)
        self.days[18]['available']['ads']=False
        self.assertEqual(self.result(feedback=[entry])['learning']['compared'],0)

    def test_weight_price_sku_sales_and_display_ranges_have_distinct_meanings(self):
        row=dict(title='云南甘蔗一级白沙糖',sku='5000g',price=2599,sales=31,salesUnit='件',
                 period='近7天',source='平台可见规格',checked='2026-10-01T08:30:00+08:00',level='sku')
        peers=[row,dict(row,sku='500克×10袋'),dict(row,sku='2斤'),dict(row,priceMax=3100),
               dict(row,level='goods',priceMax=4567),dict(row,checked='2026-09-02',sales=0),
               dict(row,title='木糖醇无糖'),dict(row,mid=2,title='不应出现'),dict(row,price=None,sku='2斤/10斤')]
        market=self.result(peers=peers)['market']
        match=[x for x in market['matches'] if x['comparable']]
        self.assertEqual(len(match),1)
        item=match[0]
        self.assertEqual((item['skuUnits'],item['perJin'],item['peerPerJin'],item['peerSales']),(60,250,260,31))
        self.assertEqual(item['salesUnit'],'件')
        self.assertNotIn('不应出现',str(market))
        self.assertTrue(any(x['title']=='木糖醇无糖' for x in market['samples']))
        self.assertTrue(all(x['peerPerJin'] is None for x in market['matches'] if x['peerPriceMax']))
        self.assertFalse(any(x['comparable'] for x in market['matches'] if x['level']=='goods'))

    def test_wholesale_uses_the_closest_pack_but_never_infers_consumer_price_or_sku_sales(self):
        self.stock.append([str(self.today)+' 05:10', '1', 'C', self.title, '2斤', '在售', 15, 700, 620, 900])
        url='https://pifa.pinduoduo.com/goods/detail/?gid=123456'
        offer=dict(title=self.title,sku='1公斤',price=400,checked='2026-10-01',source='平台批发',
                   level='sku',channel='wholesale',sales=10,goodsSales=500,salesLower=True,url=url)
        market=self.result(peers=[offer,dict(offer,level='goods',url=url+'&bad=1',priceMax=600),
                                  dict(offer,sku='5kg',url='https://pifa.pinduoduo.com.evil.net/',goodsSales=None)])['market']
        match=market['matches'][0]
        self.assertEqual((match['sku'],match['peerPrice'],match['peerPerJin']),('C',400,200))
        self.assertEqual((match['goodsSales'],match['salesLower'],match['url']),(500,True,url))
        self.assertTrue(match['specMatched'])
        self.assertIn('批发价',match['reason'])
        self.assertTrue(all(not r['comparable'] and r['peerSales'] is None for r in market['matches']))
        self.assertTrue(all(not r['url'] and r['sales'] is None for r in market['samples'][1:]))
        self.assertFalse(market['samples'][2]['salesLower'])

    def test_only_explicit_same_package_qualifies_and_goods_sales_are_never_sku_sales(self):
        self.stock[0][3:5]=['云南甘蔗一级白砂糖 500克','2袋']
        other=dict(title='云南甘蔗一级白砂糖 1公斤',sku='2袋',price=500,sales=45,level='sku',
                   source='平台可见规格',checked='2026-10-01')
        market=self.result(peers=[other,dict(other,level='goods')])['market']
        self.assertFalse(any(x['comparable'] for x in market['matches']))
        product=next(x for x in market['matches'] if x['level']=='goods')
        self.assertEqual((product['peerSales'],product['goodsSales']),(None,45))
        self.assertIsNone(product['peerPerJin'])

    def test_wholesale_weights_choose_nearest_but_never_claim_identical_pack_or_origin(self):
        self.stock[0][4]='一级10斤（5公斤）-袋装'
        self.stock.append([str(self.today)+' 05:10', '1', 'C', self.title, '2斤白砂糖', '在售', 15, 700, 620, 900])
        self.stock.append([str(self.today)+' 05:10', '1', 'D', self.title, '一级10斤（5公斤）分10包', '在售', 15, 2800, 2500, 900])
        base=dict(title='广西白砂糖',price=500,level='sku',channel='wholesale',
                  source='平台批发',checked='2026-10-01')
        packs={'白砂糖450g精选白砂糖*2袋':('C',278),'糖70+级/白砂糖共1000g/共1袋':('C',250),
               '20斤白糖-分2袋装':('A',25),'800克*2袋':('C',156),'500克×10包':('D',50)}
        market=self.result(peers=[dict(base,sku=sku) for sku in packs])['market']
        self.assertEqual(len(market['matches']),len(packs))
        for m in market['matches']:
            self.assertEqual((m['sku'],m['peerPerJin']),packs[m['peerSku']],m['peerSku'])
            self.assertFalse(m['comparable'] or m['specMatched'])
            self.assertIn('不能直接比价',m['reason'])
            self.assertNotIn('组合装',m['reason'])
        self.assertEqual(market['matches'][0]['match'],'仅重量相近')

    def test_catalog_first_pass_spans_products_with_many_variants(self):
        self.stock.extend([[str(self.today)+' 05:10','1',str(i),self.title,'1斤','在售',30,400,300,900]
                           for i in range(400)])
        result=self.result()
        self.assertEqual(len(result['opportunities']),ops.CATALOG_LIMIT)
        self.assertIn('2',{r['goodsId'] for r in result['opportunities']})
        self.assertEqual(result['catalogTotal'],402)
        self.assertIn('优先展示',str(result['gaps']))

    def test_real_read_model_with_synthetic_sqlite_daily_traffic_and_opportunities(self):
        shop=fixture.PaymentReconciliation()
        shop.setUp()
        self.addCleanup(shop.doCleanups)
        shop.seed([(1,1)]*30)
        today=dt.date.fromisoformat(shop.a)+30*ops.DAY
        checked=str(today)+'T05:00:00+08:00'
        with shop.db,shop.aux:
            # Keep the historic pack in this positive fixture consistent with the catalog.
            shop.db.execute("update p_sale set spec='2斤',goods='白砂糖' where mid=1")
            shop.aux.execute("update parts set spec='2斤' where mid=1")
            shop.db.execute("""insert into detail_goods(mall_id,goods_id,goods_name,is_onsale,sold_30d,updated_at)
                           values(1,'1','白砂糖',1,200,?)""",(checked,))
            shop.db.execute("""insert into detail_skus(mall_id,goods_id,sku_id,spec,quantity,group_price_yuan,updated_at)
                           values(1,'1','sku','2斤',15,7.65,?)""",(checked,))
            peer_daily.init(shop.aux)
            shop.aux.execute("insert into peer_daily values(1,?,'cfmUvRto',0.07,0.09,0.12,?,null)",
                             (str(today-ops.DAY),checked))
            competition.save(shop.aux,1,checked,'白砂糖',[dict(title='一级白砂糖',cents=799,heat='500+',related=True)])
            competition.save(shop.aux,2,checked,'白砂糖',[dict(title='其他店',cents=300,heat='3',related=True)])
        before=[p.stat().st_mtime_ns for p in (shop.root/'pdd.db',shop.root/'collection.db')]
        result=ops.analyze(shop.root,1,[dict(self.exp,start=shop.a)],[],today)
        self.assertEqual((result['market']['peer']['comparableDays'],result['market']['peer']['belowDays']),(1,1))
        match=result['market']['matches'][0]
        self.assertEqual((match['price'],match['skuUnits'],match['sold30'],match['heat']),(765,30,200,'500+'))
        self.assertFalse(match['comparable'])
        self.assertIsNone(match['peerSales'])
        self.assertNotIn('其他店',str(result))
        self.assertEqual(result['trials'][0]['income'],3600)
        self.assertIsNone(result['trials'][0]['spend'])
        self.assertEqual(before,[p.stat().st_mtime_ns for p in (shop.root/'pdd.db',shop.root/'collection.db')])
        with shop.db:
            shop.db.execute("update p_sale set goods='不同商品' where mid=1 and day=?", (shop.a,))
        mismatch=ops.analyze(shop.root,1,[dict(self.exp,start=shop.a)],[],today)
        self.assertIsNone(mismatch['opportunities'][0]['skuUnits'])
        self.assertEqual(mismatch['trials'][0]['income'],3600)
        with shop.db:
            shop.db.execute("update p_sale set qty=3 where mid=1 and day=?", (shop.a,))
        changed=ops.analyze(shop.root,1,[dict(self.exp,start=shop.a)],[],today)
        self.assertEqual(changed['opportunities'][0]['skuUnits'],29)
        self.assertIsNone(changed['trials'][0]['units'])
        self.assertIn('逐单相符',str(changed['gaps']))
        with self.assertRaises(ValueError):
            ops.analyze(shop.root,2,[],[],today)

    def test_empty_store_does_not_create_data_or_infer_zero(self):
        result=ops.analyze(self.folder,1,[self.exp],[],self.today)
        self.assertEqual(result['opportunities'],[])
        self.assertEqual(result['market']['matches'],[])
        self.assertIsNone(result['trials'][0]['orders'])
        self.assertEqual(list(self.folder.iterdir()),[])
