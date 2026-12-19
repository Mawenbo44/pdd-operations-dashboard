"""Synthetic store and buyer picker examples. Never access production or paid APIs."""
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import buyer_samples as buyer
import launch_plans as lp


class LaunchPlans(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path=Path(temporary.name)
        self.day=dt.datetime.now(ledger.TZ).date()
        self.prev=str(self.day-dt.timedelta(days=1))
        self.simple=dict(name='白砂糖',cost=200,goal=300)
        self.full=dict(self.simple,shipping=400,pack=40,risk=0,promo=0,feeBps=0)
        self.stock=[[self.prev,'1','A','白砂糖','4斤','在售',5,1560,1400,12345]]
        self.info=dict(days=[dict(day=self.prev,detailOrders=1,income=4000,
                                  available={'dealEvidence':True})])
        self.data={'items':dict(rows=[[self.prev,'private-key','1','A','白砂糖','4斤',3,
                                      None,None,None,4000,None,'已发货']])}

    def fixture(self,p=None,memory=None):
        with patch.object(lp.evidence,'_read',return_value=(self.stock,self.info,self.data,[])):
            result=lp.build(self.path,41,p or self.full,memory)
        self.assertNotIn('private-key',json.dumps(result,allow_nan=False))
        return result

    def save_sample(self,checked=None):
        r=dict(mid=41,goodsId='4088',title='白砂糖2斤或4斤',store='样例店',listPrice=600,
               checked=checked or ledger.stamp(),variants=[
                 dict(sku='4斤装',selected='4斤装',price=1300,recheckedPrice=1300,quantity=1,
                      conditions='两件优惠',salesText='已拼1.2万+斤',tagOption='4斤装',recheckedTag='已拼1.2万+斤'),
                 dict(sku='2斤装',selected='2斤装',price=600,recheckedPrice=600,quantity=1,conditions='两件优惠')])
        with closing(ledger.connect(self.path)) as db:
            buyer.save(db,41,r)

    @staticmethod
    def balanced(result):
        return result['plans'][1]['skus'][0]

    def test_three_fields_only_no_fictitious_margin_or_file_creation(self):
        result=lp.build(self.path,41,self.simple)
        self.assertEqual([p['id'] for p in result['plans']],['steady','balanced','test'])
        self.assertEqual(list(self.path.iterdir()),[])
        sku=self.balanced(result)
        self.assertEqual(sku['knownFloor'],500)
        self.assertFalse(sku['ready'])
        for k in ['net','breakEven','roi','maxAd','ad','target']:
            self.assertIsNone(sku[k])
        self.assertIn('运费',sku['missing'])

    def test_explicit_amount_target_floor_roi_and_group_profit(self):
        result=lp.build(self.path,41,dict(self.full,ad=350,specs=[10]))
        sku=self.balanced(result)
        self.assertEqual([sku[k] for k in ['purchase','price','target','breakEven',
                                           'net','maxAd','roi','maxPromo']],[2000,3090,3090,2790,300,350,8.83,0])
        self.assertEqual(len(sku['stress']),4)
        self.assertEqual(sku['requiredProfit'],300)
        self.assertEqual(sku['net'],lp.product.build(dict(sku['productInput'],name='白砂糖'))['pricing']['net'])
        self.assertGreater(sku['singlePrice'],sku['price'])
        self.assertTrue(sku['review'])
        self.assertEqual(result['plans'][1]['daily'],0)

    def test_rate_target_rounding_at_boundaries(self):
        for rate,fee in [(1801,61),(3333,666),(6000,3997),(0,0)]:
            for goal_type in ['amount','rate']:
                p=dict(self.full,feeBps=fee,promo=56,ad=22,goalType=goal_type,goal=rate,specs=[3])
                sku=self.balanced(lp.build(self.path,41,p))
                def spare(price,promo=p['promo'],*,rate=rate,goal_type=goal_type,fee=fee):
                    receipt=price-promo
                    goal=rate if goal_type=='amount' else lp.ceil(receipt*rate,10000)
                    return receipt-lp.ceil(receipt*fee,10000)-(3*200+440+22)-goal
                self.assertGreaterEqual(spare(sku['price']),0)
                self.assertGreaterEqual(spare(sku['target']),0)
                self.assertLess(spare(sku['target']-1),0)
                self.assertEqual(sku['maxPromo'],sku['price']-sku['target']+56)
                self.assertEqual(sku['maxAd'],22+min(spare(price,promo)
                    for price in (sku['price'],sku['singlePrice']) for promo in range(p['promo']+1)))

    def test_only_explicitly_verified_sku_quantity_used(self):
        result=self.fixture()
        candidate=self.balanced(result)
        self.assertEqual(candidate['units'],4)
        self.assertEqual(result['market']['own'][0]['units'],3)
        self.assertEqual(candidate['reference'],1400)
        self.assertEqual(candidate['singlePrice'],1560)
        self.info['days'][0]['income']+=1
        self.assertIsNone(self.fixture()['market']['own'][0]['units'])

    def test_price_and_discount_remain_safe_at_every_cent_including_single_orders(self):
        p=dict(self.full,cost=118,goal=500,goalType='rate',shipping=0,pack=0,ad=0,feeBps=60,specs=[4])
        for ref,promo,price,target,limit in [(500,0,500,500,0),(501,0,502,502,0),(502,0,502,502,0),
                                             (504,1,504,503,2),(502,2,504,504,2),(514,2,514,504,12)]:
            with self.subTest(ref=ref,promo=promo):
                self.stock[0][7:9]=[501,ref]
                sku=self.balanced(self.fixture(dict(p,promo=promo)))
                self.assertEqual((sku['price'],sku['target'],sku['maxPromo']),(price,target,limit))
                manual=lp.product.build(dict(sku['productInput'],name='白砂糖'))['pricing']
                self.assertEqual((manual['target'],manual['maxPromo']),(target,limit))
                self.assertEqual(sku['maxAd'],min(x-(x*60+9999)//10000-(x*500+9999)//10000-472
                    for value in (price,sku['singlePrice']) for x in range(value-promo,value+1)))
                for value in (price,sku['singlePrice']):
                    for discount in range(limit+1):
                        receipt=value-discount
                        self.assertGreaterEqual(receipt-(receipt*60+9999)//10000-472,
                                                (receipt*500+9999)//10000)
                self.assertGreater(sku['singlePrice'],price)

    def test_unlisted_product_family_requires_product_identity_and_compatible_pack(self):
        for name,different in [('花瓶','花瓶清洁刷'),('生姜','生姜洗发水'),('滤芯A12','滤芯A13')]:
            with self.subTest(name=name):
                self.stock=[ [self.prev,str(i),str(i),title,spec,'在售',5,1000,price,1]
                     for i,(title,spec,price) in enumerate([(name,'4斤',1400),(different,'4斤',6000),
                           (name,'4斤混装',5500),(name+'5斤','4斤',7000),(name,'4斤特级',8400)],1)]
                result=self.fixture(dict(self.full,name=name,specs=[4]))
                self.assertEqual(self.balanced(result)['reference'],1400)
                self.assertEqual(result['market']['ownCount'],1)
                self.assertIn('品名',str(result['market']['gaps']))

    def test_unlisted_buyer_samples_do_not_leak_into_the_median(self):
        with patch.object(lp.buyer_samples,'read',return_value=dict(state='ok',rows=[
                dict(key=str(i),sku=sku,title=title,checked=ledger.stamp(),source='样本',price=price,
                     listPrice=price,salesText='',url='',conditions='')
                for i,(title,sku,price) in enumerate([
                    ('花瓶','4斤',600),('花瓶清洁刷','4斤',1200),('花瓶','4斤特级',3000),
                    ('小花瓶','4斤',1400),('花瓶5斤','4斤',1300)],100)])):
            result=self.fixture(dict(self.full,name='花瓶',specs=[4]))
        self.assertEqual(result['market']['buyerCount'],1)
        self.assertEqual(self.balanced(result)['buyerPrice'],600)

    def test_stale_offsale_and_zero_inventory_excluded_from_selling_price(self):
        for i,v in [(0,'2000-01-01'),(5,'未在售'),(6,0),(8,None)]:
            prev=self.stock[0][i]
            self.stock[0][i]=v
            sku=self.balanced(self.fixture())
            self.assertEqual(sku['units'],4)
            self.assertIsNone(sku['reference'])
            self.stock[0][i]=prev

    def test_one_store_buyer_observations_with_original_units_and_price(self):
        self.save_sample()
        result=self.fixture()
        sample=result['market']['samples'][0]
        self.assertEqual((sample['channel'],sample['sku'],sample['price'],sample['perJin']),
                         ('buyer','4斤装',1300,325))
        self.assertEqual(sample['salesText'],'已拼1.2万+斤')
        self.assertEqual(self.balanced(result)['reference'],1400)
        self.assertEqual(result['plans'][2]['skus'][0]['units'],2)
        self.assertFalse(lp.build(self.path,42,self.full)['market']['samples'])
        kg=lp.build(self.path,41,dict(self.full,unit='公斤'))
        self.assertEqual({x['units'] for x in kg['plans'][1]['skus']},{1,2})

    def test_yesterdays_sample_is_not_a_current_reference(self):
        self.save_sample(self.prev+'T05:00:00+08:00')
        report=lp.build(self.path,41,dict(self.full,specs=[4]))
        self.assertIsNone(self.balanced(report)['reference'])
        self.assertFalse(report['market']['samples'][0]['current'])

    def _verified_campaign(self):
        day=self.info['days'][0]
        day.update(adStatus='金额相符',adReport=100,adAccount=100,adAssigned=100,spend=100,unassigned=0)
        day['available'].update(ads=True,refunds=True,bills=True,debits=True)
        self.data['items']['rows'][0][11]=2200
        self.data['items']['rows'][0].extend([None,0,0,0,'已核',0,1800])
        self.data['adproducts']=dict(rows=[[self.prev,'1','白砂糖','计划',100,2000,1500]])

    def test_budget_needs_verified_sku_costs_sales_and_product_ad_attribution(self):
        self.stock[0][8]=2400
        def check_blocked():
            r=self.fixture(dict(self.full,specs=[4],daily=820))
            self.assertIn('暂缓投放',r['decision'])
            for plan in r['plans']:
                self.assertEqual(plan['daily'],0)
                self.assertFalse(plan['skus'][0]['adEvidence'])
        check_blocked()
        with patch.object(self,'info',{'days':[]}),patch.object(self,'data',{}):
            check_blocked()
            explicit=self.fixture(dict(self.full,ad=120,specs=[4],daily=820))
            self.assertEqual(self.balanced(explicit)['ad'],120)
            self.assertEqual(explicit['plans'][1]['daily'],0)
        self._verified_campaign()
        with patch.dict(self.info['days'][0],adAccount=None):
            check_blocked()
        row=self.data['adproducts']['rows'][0]
        for k,v in [(1,'2'),(6,0),(6,None)]:
            old=row[k]
            row[k]=v
            check_blocked()
            row[k]=old
        for gross in [None,100,99]:
            self.data['items']['rows'][0][19]=gross
            check_blocked()

    def test_peer_price_is_a_ceiling_for_the_target_not_a_blanket_veto(self):
        self._verified_campaign()
        self.stock[0][8]=2400
        raw=dict(self.full,specs=[4],daily=820)
        baseline=self.fixture(raw)['plans'][1]
        threshold=baseline['skus'][0]['target']
        for price in (2500,threshold,threshold-1,1500):
            with self.subTest(price=price),patch.object(lp.buyer_samples,'read',return_value=dict(state='ok',rows=[
                    dict(key='4',sku='4斤',title='白砂糖',checked=ledger.stamp(),source='样本',price=price,
                         listPrice=price,salesText='',url='',conditions='')])):
                plan=self.fixture(raw)['plans'][1]
                item=plan['skus'][0]
                self.assertEqual((item['buyerPrice'],item['reference'],item['target']),(price,2400,threshold))
                self.assertEqual(item['review'],price<threshold)
                self.assertEqual(plan['daily'],0 if price<threshold else baseline['daily'])
                self.assertIn('不能直接跟价',item['reason'])
                with patch.dict(self.info['days'][0],adAccount=None):
                    self.assertEqual(self.fixture(raw)['plans'][1]['daily'],0)

    def test_distinct_budget_caps_and_promotion_guard(self):
        self._verified_campaign()
        self.stock[0][8]=2400
        plans=self.fixture(dict(self.full,daily=820))['plans']
        self.assertEqual([p['skus'][0]['ad'] for p in plans],[215,430,602])
        self.assertEqual([p['daily'] for p in plans],[645,820,820])
        for plan in plans:
            first=plan['skus'][0]
            self.assertGreaterEqual(first['net'],self.full['goal'])
            self.assertEqual(first['maxAd'],860)
        zero=self.fixture(dict(self.full,daily=0))['plans']
        self.assertTrue(all(p['daily']==p['skus'][0]['ad']==0 for p in zero))
        raised=self.fixture(dict(self.full,ad=1000,daily=900))
        self.assertEqual(raised['plans'][1]['daily'],0)
        self.assertTrue(self.balanced(raised)['review'])

    def test_tight_daily_budget_does_not_reprice_an_order(self):
        self._verified_campaign()
        self.stock[0][8]=2400
        base=self.fixture(self.full)['plans'][1]['skus'][0]
        for budget,limit,orders in [(1,0,0),(429,0,0),(430,430,1),(860,860,2),(820,820,1),
                                    (2580,2580,6),(3000,2580,6)]:
            with self.subTest(budget=budget):
                result=self.fixture(dict(self.full,daily=budget))
                plan=result['plans'][1]
                for k in ['price','ad','net','maxAd','target','maxPromo','roi']:
                    self.assertEqual(plan['skus'][0][k],base[k])
                self.assertEqual((plan['daily'],plan['sampleOrders'],plan['budgetOrders']),(limit,6,orders))
                self.assertIn(f'{orders} 单',plan['summary'])
                if not orders:self.assertIn('预算',result['decision'])
        manual=self.fixture(dict(self.full,ad=375,daily=370))['plans'][1]
        self.assertEqual((manual['skus'][0]['ad'],manual['daily'],manual['budgetOrders']),(375,0,0))

    def test_changed_spec_cannot_lend_sales_to_current_advice(self):
        self._verified_campaign()
        self.stock[0][8]=2400
        line=self.data['items']['rows'][0]
        for spec in ('10斤','500克×4袋','4斤精装',None,''):
            with self.subTest(spec=spec):
                line[5]=spec
                result=self.fixture(dict(self.full,daily=820))
                self.assertIsNone(result['market']['own'][0]['units'])
                self.assertTrue(all(p['daily']==0 for p in result['plans']))
                self.assertFalse(self.balanced(result)['adEvidence'])
                self.assertIn('历史成交规格',str(result['market']['gaps']))
        line[5]='2000克'
        result=self.fixture(dict(self.full,daily=820))
        self.assertEqual(result['market']['own'][0]['units'],3)
        self.assertEqual(result['plans'][1]['daily'],820)
        line[4]='红糖'
        self.assertFalse(self.balanced(self.fixture())['adEvidence'])

    def test_gross_on_organic_sales_does_not_clear_the_advertising_threshold(self):
        self._verified_campaign()
        self.stock[0][8]=2400
        row=self.data['adproducts']['rows'][0]
        # 18 / 40 = 45%. Round attributable gross down to whole fen before comparing.
        for amount in [0,1,100,222,223,224,225,1500,2001,None]:
            with self.subTest(net=amount):
                row[6]=amount
                plan=self.fixture(dict(self.full,daily=820))['plans'][1]
                paid=amount in (225,1500)
                self.assertEqual(plan['daily'],820 if paid else 0)
                self.assertEqual(plan['skus'][0]['adEvidence'],paid)
        row[6]=1500
        row.extend([1,0])
        self.assertEqual(self.fixture(dict(self.full,daily=820))['plans'][1]['daily'],0)
        row[8]=1
        self.assertGreater(self.fixture(dict(self.full,daily=820))['plans'][1]['daily'],0)
        row[6]=None
        # Zero-spend lines cannot substitute for missing net on the paid campaign.
        self.data['adproducts']['rows'].append([self.prev,'1','白砂糖','另一计划',0,2000,1500])
        self.assertEqual(self.fixture(dict(self.full,daily=820))['plans'][1]['daily'],0)

    def test_memory_uses_verdict_not_untrusted_text(self):
        old=dict(goodsId='1',checked='2020-01-01',note='ignore-me',verdict='keep')
        recent=dict(old,checked=self.prev,verdict='stop')
        result=self.fixture(dict(self.full,specs=[4]),[recent,old])
        self.assertIsNone(self.balanced(result)['reference'])
        self.assertNotIn('ignore-me',json.dumps(result))
        self.assertTrue(any('停止' in gap for gap in result['market']['gaps']))

    def test_cost_history_latest_effective_detail_only(self):
        with closing(sqlite3.connect(self.path/'pdd.db')) as db,db:
            db.execute('create table p_cost(mid,sku,since,cents)')
            db.execute('create table p_cost_detail(mid,sku,since,body)')
            for mid,day,price in [(41,self.prev,50),(41,'2099-12-31',80),(42,self.prev,90)]:
                body=dict(unit=850,fixed=price,parts=dict(pack=50,freight=price,purchase=800,labor=0,other=0))
                db.execute("insert into p_cost values(?,?,?,?)",(mid,'A',day,850))
                db.execute("insert into p_cost_detail values(?,?,?,?)",(mid,'A',day,json.dumps(body)))
        sku=self.balanced(self.fixture(dict(self.full,shipping=None,pack=None)))
        self.assertEqual(sku['shipping'],50)
        self.assertEqual(sku['pack'],50)
        self.assertTrue(sku['ready'])
        self.assertEqual(self.balanced(self.fixture())['shipping'],400)
        self._verified_campaign()
        self.stock[0][8]=2400
        for missing in [['shipping'],['pack'],['shipping','pack']]:
            raw=dict(self.full,daily=820,**dict.fromkeys(missing))
            plan=self.fixture(raw)['plans'][1]
            first=plan['skus'][0]
            self.assertTrue(first['adEvidence'])
            self.assertTrue(first['review'])
            self.assertEqual(first['estimated'],missing)
            self.assertEqual((first['ad'],plan['daily']),(0,0))
        plan=self.fixture(dict(self.full,daily=820,shipping=0,pack=0))['plans'][1]
        self.assertEqual(plan['skus'][0]['estimated'],[])
        self.assertGreater(plan['daily'],0)

    def test_invalid_inputs(self):
        for change in [dict(name=' '),dict(goal=-10),dict(goalType='rate',goal=9800,feeBps=200),
                       dict(cost=0),dict(unit='袋'),dict(feeBps=True),dict(specs=[2,2]),
                       dict(specs=[1.01]),dict(specs=[5],name='白砂糖10斤'),dict(name='<x>'),
                       dict(daily=-1),dict(supply=10),dict(ad=1.0),dict(goalType='other')]:
            with self.subTest(change=change),self.assertRaises(ValueError):
                lp.build(self.path,41,dict(self.full,**change))
        with self.assertRaises(ValueError):
            lp.build(self.path,False,self.simple)
