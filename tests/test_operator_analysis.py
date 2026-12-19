from datetime import date, datetime, timedelta
from contextlib import closing
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_decisions import sample,dec
import decision_book as book
import decision_cohorts as cohorts
import operator_analysis as op
import shop_assistant as ai
import market_reference as public
import business_ledger as ledger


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

    def test_primary_sku_uses_proved_margin_including_receivable_offset(self):
        def evidence():
            return next(c for c in self.run_report()['insights'] if c['id']==25)['evidence']
        self.assertIn('单均毛利',evidence())
        for row in self.items:
            row[12]='已发货，退款成功'
            row[14:16]=[None,None]
            row.extend([None,row[10]-row[11]-1800,1800])
        self.assertIn('单均毛利 ¥4,932.00',evidence())
        self.items[-1][19]=None
        self.assertIn('成本或售后未核齐',evidence())

    def test_money_quantities_are_verified_but_never_used_as_pack_sizes(self):
        for row in self.items:row[6]=row[10]
        supplements={r[1] for r in self.items}
        report=dec.analyze(self.info,self.tabs,self.items,[],supplements=supplements)
        report=op.extend(report,self.folder,1,self.info,self.items,[],supplements=supplements)
        self.assertEqual(report['totals']['current']['income'],7420000)
        card=next(r for r in report['cards'] if r['id']==4)
        self.assertIn('只有补差价订单',card['fact'])
        self.assertNotIn('receiptBridge',card)
        days={r['day']:r for r in self.info['days']}
        self.items[0][10]+=1
        rows,good=op.proven(self.items,days,supplements)
        self.assertFalse(rows)
        self.assertEqual(len(good),13)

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

    def test_whole_chinese_size_tokens_never_match_a_suffix_or_all_rows(self):
        rows=[[None,None,'g',code,'白砂糖',spec] for code,spec in
              [('x1','10斤'),('x2','20斤'),('x3','二十斤'),('x4','1.5斤')]]
        for text,codes in [('二十斤',['x2','x3']),('20斤',['x2','x3']),('十斤',['x1']),
                           ('五斤',[]),('5斤',[]),('一百二十斤',[]),('一点五斤',['x4']),
                           ('SKU:x2 二十斤',['x2']),('SKU x2 20 斤',['x2']),
                           ('SKU:x1 二十斤',[]),('重点二十斤',['x2','x3'])]:
            picked,token=op.locate(rows,text+'单均利润')
            self.assertTrue(token)
            self.assertEqual([r[3] for r in picked],codes)
            self.assertEqual(op.locate(rows,op.selector(text))[0],picked)

    def test_goods_and_sku_identifiers_are_distinct_filters(self):
        rows=[['','','101','202','','5斤'],['','','202','303','','2斤']]
        for q,expected in [('SKU:202',rows[:1]),('规格号202',rows[:1]),('商品ID:202',rows[1:]),
                           ('商品 ID:202 SKU:202',[]),('商品ID:101 SKU:202 5斤',rows[:1]),
                           ('商品ID:101 SKU:202 2斤',[])]:
            with self.subTest(q=q):
                self.assertEqual(op.locate(rows,q)[0],expected)
                self.assertEqual(op.locate(rows,op.selector(q))[0],expected)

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

    def platform_report(self,question='',*,day='2026-01-14',uv=80,own=0.15,mean=0.10,reason=None,
                        snapshot='2026-01-14',related=True,state='ok'):
        stamp='2026-01-15T05:00:00+08:00'
        peer_rows=[dict(day=day,metric=key,own=value,mean=average,excellent=best,checked=stamp,
                        reason=reason if key=='cfmUvRto' else None) for key,value,average,best in (
                            ('uv',uv,100,200),('pv',200,300,500),('cfmUvRto',own,mean,0.2))]
        peer_rows.append(dict(day='2026-01-11',metric='cfmUvRto',own=0,mean=0.1,
                               excellent=0.2,checked=stamp,reason=None))
        candidates=[dict(title='不相关样本',cents=10,heat='5',related=False),
                    dict(title='标题不能发给外部模型',cents=1290,heat='未知',related=related),
                    dict(title='同品类',cents=2290,heat='10',related=related)]
        market=Mock(return_value=dict(day=snapshot,checked=stamp,keyword='关键词不能外发',rows=candidates,state=state))
        with patch.object(op.peer_daily,'read',return_value={'rows':peer_rows}) as peers, \
                patch.object(op.competition,'read',market):
            shop=self.run_report(question)
        for source in (peers,market):
            source.assert_called_once_with(self.folder,1,'2026-01-08','2026-01-14')
        return shop

    def test_peer_platform_daily_scope_and_legacy_separation(self):
        self.save('observe',kind='同行支付转化率',sku='',day='2026-01-14',match='历史条件',
                  source='旧来源不可外发',value=3900)
        for uv,own,advice in ((80,0.15,'优先查获客'),(100,0.05,'优先查转化'),(80,0,'暂缓加投'),(120,0.15,'维持')):
            with self.subTest(uv=uv,own=own):
                report=self.platform_report(uv=uv,own=own)
                card=next(c for c in report['insights'] if c['id']==26)
                self.assertEqual(card['peer']['comparableDays'],2)
                self.assertEqual(card['peer']['selectedDays'],7)
                self.assertIn(advice,card['action'])
                self.assertIn('支付转化率 39.00%',card['fact'])
                self.assertIn(f'{100*(own-0.1):+.2f} 个百分点',card['fact'])
                self.assertIn('100 / 200',card['evidence'])
        for reason,explanation in [('zero_uv','访客为零'),('invalid_ratio','超出有效范围')]:
            report=self.platform_report(own=None,reason=reason)
            card=next(c for c in report['insights'] if c['id']==26)
            self.assertIn(explanation,card['fact'])
            self.assertNotIn('百分点',card['fact'])
            self.assertEqual(card['peer']['comparableDays'],1)
            self.assertEqual(card['status'],'样本不足')
        old=self.platform_report(day='2026-01-12')
        self.assertEqual(next(c for c in old['insights'] if c['id']==26)['status'],'待核')

    def test_competition_only_uses_related_display_prices_and_marks_external_day(self):
        old=self.platform_report(snapshot='2026-01-15')
        card=next(c for c in old['insights'] if c['id']==27)
        self.assertTrue(card['competition']['outsidePeriod'])
        self.assertEqual(card['competition']['relatedCount'],2)
        self.assertIn('选期外',card['fact'])
        self.assertIn('¥12.90 至 ¥22.90',card['fact'])
        self.assertNotIn('¥0.10',card['fact'])
        self.assertIn('展示价不能代表成交价',card['evidence'])
        unrelated=self.platform_report(related=False)
        card=next(c for c in unrelated['insights'] if c['id']==27)
        self.assertNotIn('¥',card['fact'])
        self.assertEqual(card['status'],'样本不足')
        self.assertFalse(card['competition']['outsidePeriod'])
        for card in self.run_report()['insights']:
            if card['id'] in (26,27):
                self.assertNotRegex(card['action'],'添加|手填|录入')

    def test_read_both_real_tables_on_the_selected_shop_only(self):
        checked='2026-01-14T05:30:00+08:00'
        day=date.fromisoformat(checked[:10])
        stats=dict(statDate=str(day),uv=10,pv=20,uv1dPln=15,uv1dOst=35,pv1dPln=30,pv1dOst=60,
                   cfmUvRto=0.2,cfmUvRto1dPln=0.1,cfmUvRto1dOst=0.3)
        with closing(ledger.connect(self.folder)) as db:
            op.peer_daily.init(db)
            for mid in (1,2):
                op.peer_daily.save(db,mid,[dict(stats,uv=10*mid)],day,day)
                op.competition.save(db,mid,checked,'测试',[dict(title='测试样品',cents=1234*mid,heat='12',related=True)])
        cards={c['id']:c for c in self.run_report()['insights']}
        actual={r['metric']:r['own'] for r in cards[26]['peer']['rows']}
        self.assertEqual(actual,{'uv':10,'pv':20,'cfmUvRto':0.2})
        self.assertEqual(cards[27]['competition']['relatedCount'],1)
        self.assertIn('¥12.34',cards[27]['fact'])
        self.assertNotIn('¥24.68',cards[27]['fact'])

    def test_platform_assistant_uses_aggregates_only_and_keeps_scope(self):
        question='同行与机会商品如何对标？'
        self.save('observe',kind='竞品到手价',sku='s',day='2026-01-14',match='旧的匹配条件',
                  source='旧的证据来源',value=490)
        shop=dict(self.platform_report(question),label='样例店铺',id='d'*32)
        report=dict(shops=[shop],missing=[],comparison=dec.compare([shop],[]))
        body=dict(shops=[shop['id']],question=question,mode='standard')
        with patch.object(dec,'dashboard',return_value=report), \
                patch.object(ai,'capabilities',return_value={'standard':True}), \
                patch.object(ai,'call_provider',return_value='先核对同层转化[1]。') as api:
            result=ai.respond(self.folder,'peer-synthetic',body,None,authorize=lambda *_:True)
            self.assertEqual(result['provider'],'deepseek')
            self.assertEqual([s['detailScene'] for s in result['sources'][:2]],[26,27])
            sent=str(api.call_args)
            self.assertIn('15.00%',sent)
            self.assertIn('访客数 80 / 100 / 200',sent)
            self.assertIn('¥12.90',sent)
            self.assertNotRegex(sent,'标题不能发|关键词不能外发|旧的匹配条件|旧的证据来源|样例店铺')
            shop.update(focus='10斤',focusedCount=0,focusedSkus=0)
            answer=ai.respond(self.folder,'peer-synthetic',dict(body,question='10斤同款价格？'),None,authorize=lambda *_:True)
            self.assertEqual(answer['provider'],'local')
            self.assertIn('无法确认与指定规格相同',answer['answer'])
            self.assertIn('展示价',answer['answer'])
            self.assertEqual(api.call_count,1)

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
        other={sn:[*bills,(bills[0][0],200,'优惠券结算','未知子类')] for sn,bills in source['bills'].items()}
        self.assertIsNone(cohorts.bundles(rows,dict(source,bills=other)))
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
                result=ai.respond(self.folder,'scope',body,None,authorize=lambda *_:True)
                self.assertEqual(result['provider'],'deepseek')
                self.assertEqual(api.call_count,2)
                self.assertNotIn('样例店铺',str(api.call_args_list))
                self.assertIn('追加证据',str(api.call_args_list[-1]))
            with patch.object(ai,'call_provider',return_value='查证|无此工具') as api:
                self.assertEqual(ai.respond(self.folder,'scope',body,None,authorize=lambda *_:True)['provider'],'local')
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
