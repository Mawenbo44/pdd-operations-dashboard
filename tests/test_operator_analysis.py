from datetime import date, datetime, timedelta
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from test_decisions import sample,dec
import decision_book as book
import decision_cohorts as cohorts
import operator_analysis as op
import shop_assistant as ai
import market_reference as public


class OperatingTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        self.info,self.tabs,self.items,self.stock=sample()
        self.today=date.fromisoformat(self.info['today'])
        for day in self.info['days']:
            day.update(detailOrders=1)
            day['available']['dealEvidence']=True

    def run_report(self,q=''):
        result=dec.analyze(self.info,self.tabs,self.items,self.stock)
        return op.extend(result,self.folder,1,self.info,self.items,self.stock,q)

    def save(self,operation,role='owner',**values):
        body=dict(revision=book.read(self.folder,1)['revision'],op=operation,**values)
        return book.change(self.folder,1,body,lambda:self.info,role,self.today)

    def test_no_writes_on_read_and_missing_coverage(self):
        report=self.run_report()
        self.assertEqual(set(range(18,29)),{r['id'] for r in report['insights']})
        self.assertTrue(report['hold'])
        self.assertEqual(list(self.folder.iterdir()),[])
        self.items[-1][10]+=1
        self.assertIn('6/7',self.run_report()['coverage'])
        self.assertEqual(self.run_report('10斤')['focusedCount'],0)
        json.dumps(report,allow_nan=False)

    def test_state_and_intent(self):
        self.save('profile',goal='促回款',state='计划暂停',resume='2026-01-17')
        self.assertEqual(book.read(self.folder,2)['revision'],0)
        profile=book.read(self.folder,1)['profile']
        self.assertTrue(op.operating(profile,(3,3,'x'),self.today)[0])
        self.assertIn('恢复日',op.operating(profile,None,self.today+2*dec.DAY)[1])
        self.assertIn('冲突',op.operating(dict(profile,state='已确认可购买',resume=''),(0,1,'x'),self.today)[1])
        with self.assertRaises(ValueError):
            self.save('profile',role='operator',state='计划暂停',goal='保利润')
        with self.assertRaises(ValueError):
            book.change(self.folder,1,dict(op='profile',revision=0),None)
        self.assertEqual(self.run_report()['cards'][12]['priority'],10)

    def test_receipt_delta_tracks_new_lost_and_matched_packs(self):
        def item(sku,n,v):
            r=list(self.items[0])
            r[3],r[5],r[6],r[10]=sku,sku,n,v
            return r
        before=[item('A',1,105),item('A',1,106),item('B',1,330),item('C',1,300)]
        after=[item('A',1,100),item('A',2,190),item('C',1,310)]
        result=op.receipt_bridge(before,after)
        self.assertEqual(result['change'],-241)
        self.assertEqual(result['effects'],[-106,5,190,-330])
        self.assertEqual(result['sku'],'B')
        self.assertEqual(result['largest'],-330)
        self.assertIsNone(op.receipt_bridge([],[]))
        self.assertIn('实收变化',self.run_report('实收变化')['research'])
        self.info['days'][0]['available']['dealEvidence']=False
        self.assertNotIn('实收变化',self.run_report('实收变化')['research'])

    def test_plan_frozen_baseline_holdout_and_review(self):
        self.save('profile',state='正常经营',goal='保利润',loss=500)
        plan=dict(scene=22,title='测试不加投',owner='运营',metric='orders',direction='至少',target=8,stopRule='退款增加')
        self.save('plan','operator',**plan)
        stored=book.read(self.folder,1)['actions'][0]
        self.assertEqual(stored['base'],7)
        self.assertIsNone(book.assessment(stored,self.info)['actual'])
        with self.assertRaises(ValueError):self.save('review',id=2,status='已复盘',note='提前')
        for i in range(1,8):
            self.info['days'].append(dict(self.info['days'][-1],day=str(self.today+i*dec.DAY),orders=2,reportedOrders=2,profit=0))
        self.info['today']='2026-01-23'
        self.today=date(2026,1,23)
        self.save('review',id=2,status='已复盘',note='有干扰因素')
        result=book.read(self.folder,1)['actions'][0]['result']
        self.assertTrue(result['met'] and result['stop'])
        self.assertEqual(result['actual'],14)
        with self.assertRaises(ValueError):self.save('review',id=2,status='已停止',note='重复')

    def test_samples_and_corrected_quotes(self):
        data=dict(kind='竞品到手价',sku='s',day='2026-01-14',match='同券同地',source='测试记录')
        for v in (900,990):
            self.save('observe',value=v,**data)
        self.assertEqual(len(book.read(self.folder,1)['observations']),1)
        report=self.run_report()
        self.assertIn('¥9.90',next(c for c in report['insights'] if c['id']==27)['fact'])
        self.save('withdraw',id=2)
        self.assertFalse(book.read(self.folder,1)['observations'])
        with self.assertRaises(ValueError):self.save('observe',value=-5,**data)

    def test_rapid_and_bundles(self):
        days={self.today+dec.DAY*i for i in range(65)}
        source=dict(trades={},requests={},bills={},billDays=days,refundDays=days)
        rows=[]
        for i in range(7):
            d=self.today+i*dec.DAY
            for j in range(80):
                sn=f'{i}-{j}'
                qty=1 if j<60 else 2
                value=800 if qty==1 else 1300
                refund=j<20 and i<5
                status='未发货，退款成功' if refund else '已收货'
                rows.append([str(d),sn,'g','s','测试','10斤',qty,value,value,0,value,None,status])
                t=cohorts.stamp(str(d)+' 10:00:00')
                source['trades'][sn]=(t,'s',qty,value,status)
                if refund:source['requests'][sn]=[(t+timedelta(seconds=300),t+10*dec.DAY)]
                source['bills'][sn]=[(d,value,'交易收入','交易收入'),(d+45*dec.DAY,-100,'退款','退款')]
        self.assertIn('100/300',cohorts.rapid(rows,source)['fact'])
        later=str(self.today+8*dec.DAY)
        more=[[later,'extra'+str(i),*rows[20][2:]] for i in range(60)]
        for r in more:
            source['trades'][r[1]]=(cohorts.stamp(later+' 08:00:00'),'s',1,800,'已收货')
        verified={str(self.today+i*dec.DAY) for i in range(14)}
        self.assertIn('0/60',cohorts.rapid(rows,source,more,verified)['evidence'])
        verified.remove(str(self.today+7*dec.DAY))
        self.assertIn('未完整覆盖',cohorts.rapid(rows,source,more,verified)['evidence'])
        self.assertEqual(cohorts.bundles(rows,source,300)['thresholds'],[300,300])
        self.assertIsNone(cohorts.bundles(rows,dict(source,billDays=days-{self.today+20*dec.DAY})))
        self.assertIsNone(cohorts.rapid(rows,dict(source,requests={})))
        self.assertFalse(op.locate(rows,'1斤')[0])
        self.assertEqual(len(op.locate(rows,'十斤')[0]),560)

    def test_dates_model_safety_and_shop_memory(self):
        self.assertEqual(ai.resolve_period('上月',self.today),('2025-12-01','2025-12-31'))
        self.assertEqual(ai.resolve_period('1月1日至1月6日',self.today),('2026-01-01','2026-01-06'))
        self.assertFalse(ai.supported('赚了1200元',[dict(a='¥35.00')],1))
        self.assertFalse(ai.supported('[3] 无依据',[],1))
        self.assertTrue(ai.supported('[1] 已核35.00元',[dict(a='¥35.00')],1))
        self.save('plan',scene=18,title='内部测试',owner='私有名称',metric='uv',direction='至少',target=90,stopRule='内部限制')
        self.assertNotIn('私有名称',ai.memory(self.run_report()))
        self.assertEqual(ai.investigate('双件省3元',self.run_report(),[])[0],21)

    def test_optional_lookup_bounded_and_scoped(self):
        shop=dict(self.run_report('成交情况'),label='样例店铺',id='a'*32)
        report=dict(shops=[shop],missing=[],comparison=dec.compare([shop],[]))
        body=dict(shops=[shop['id']],question='样例店铺的成交情况？',mode='standard')
        with patch.object(dec,'dashboard',return_value=report),patch.object(ai,'capabilities',return_value={'standard':True}):
            with patch.object(ai,'call_provider',side_effect=['查证|规格排名','先看最高实收规格']) as api:
                result=ai.respond(self.folder,'scope',body,None)
                self.assertEqual(result['provider'],'deepseek')
                self.assertEqual(api.call_count,2)
                self.assertNotIn('样例店铺',str(api.call_args_list))
                self.assertIn('追加证据',str(api.call_args_list[-1]))
            with patch.object(ai,'call_provider',return_value='查证|无此工具') as api:
                self.assertEqual(ai.respond(self.folder,'scope',body,None)['provider'],'local')
                self.assertEqual(api.call_count,1)

    def test_public_reference_keeps_last_valid_copy(self):
        path=self.folder/'market.json'
        day=date(2027,1,12)
        listing='<a href="./202701/t20270111_1000000.htm">中国农产品供需形势分析（CASDE）</a>'
        html='中国农产品供需形势分析 中国食糖供需平衡表 2024/25 2025/26 2026/27 预测 2026/27 预测 万吨 元/吨 国内食糖价格 1 2 3000-4000 3100-4100'
        with patch.object(public,'download',side_effect=[listing,html]):
            self.assertEqual(public.refresh(day,path),'已更新')
        before=path.read_bytes()
        with patch.object(public,'download',side_effect=ValueError()):
            public.refresh(day+40*dec.DAY,path)
        self.assertEqual(before,path.read_bytes())
        self.assertEqual(public.latest(day,path)['low'],3100)
        with self.assertRaises(ValueError):public.download('https://example.invalid')
