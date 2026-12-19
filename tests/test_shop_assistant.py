import json
import datetime as dt
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from test_decisions import sample,dec
import shop_assistant as ai


class ShopAssistant(TestCase):
    def setUp(self):
        self.enterContext(patch.object(ai,'_calls',ai.defaultdict(ai.deque)))
        self.shop='a'*32
        self.data=dict(dec.analyze(*sample()),id=self.shop,label='测试店铺')
        report=dict(shops=[self.data],comparison=dec.compare([self.data],[]),missing=[])
        ctx=patch.object(dec,'dashboard',return_value=report)
        self.read=ctx.start()
        self.addCleanup(ctx.stop)
        ctx=patch.dict(os.environ,{},clear=True)
        ctx.start()
        self.addCleanup(ctx.stop)

    def ask(self,q,mode='auto',**kw):
        return ai.respond(Path('.'),'example',dict(shops=[self.shop],question=q,mode=mode,**kw),None,
                          authorize=lambda *_:True)

    def test_no_grant_is_a_notice_not_a_business_answer(self):
        os.environ['DEEPSEEK_API_KEY']='synthetic'
        with patch.object(ai,'call_provider',return_value='不应调用') as provider:
            result=ai.respond(Path('.'),'example',dict(shops=[self.shop],question='昨天利润',mode='standard'),None)
        provider.assert_not_called()
        self.assertEqual((result['provider'],result['kind']),('local','notice'))
        self.assertNotIn('¥',result['answer'])

    def test_missing_configuration_blocks_generation_but_keeps_evidence_links(self):
        with patch.object(ai,'call_provider',side_effect=AssertionError):
            for q in ('昨天赚了多少钱？','近7天哪些店铺值得关注？','推广为什么有消耗却没成交？','哪些商品需要补货？','退款实际扣了多少？','今天的利润是多少？'):
                r=self.ask(q)
                self.assertEqual(r['provider'],'local')
                self.assertTrue(r['sources'])
                self.assertEqual(r['kind'],'notice')
                self.assertTrue(r['answer'])
                self.assertNotRegex(json.dumps(r,ensure_ascii=False),r'(?i)¥|deepseek|gpt|openai|本地分析')
            r=self.ask('为什么利润下降')
            self.assertEqual(r['mode'],'deep')
            self.assertIn('暂不可用',r['answer'])
            self.assertEqual(r['sources'][0]['scene'],13)
            self.assertEqual(self.ask('营业额多少')['mode'],'standard')
            self.assertIn('尚未结账',self.ask('今日赚多少')['reason'])

    def test_provider_choice_and_no_shop_identifiers_in_request(self):
        for mode,(provider,_,env) in ai.MODELS.items():
            with patch.dict(os.environ,{env:'test'}),patch.object(ai,'call_provider',return_value='检查同期报表') as api:
                q='测试店铺的利润下降，为什么？' if mode=='deep' else '测试店铺的成交额？'
                r=self.ask(q)
                self.assertEqual(r['provider'],provider)
                self.assertNotIn(self.shop,str(api.call_args))
                self.assertNotIn('测试店铺',str(api.call_args))
                self.assertEqual(api.call_args.args[0],mode)
                self.assertEqual(r['sources'][0]['shop'],self.shop)
        self.assertEqual(self.ask('比较销售额和利润','standard')['mode'],'standard')

    def test_wrong_units_from_provider_block_the_answer(self):
        card=next(c for c in self.data['cards'] if c['id']==13)
        card['fact']='本期利润-200元，本期销量200件，本期实收200元。'
        reply='本期利润200件[1]。'
        self.enterContext(patch.dict(ai._calls,{'example':ai.deque()}))
        with patch.dict(os.environ,{ai.MODELS['deep'][2]:'test'}),patch.object(
                ai,'call_provider',return_value=reply) as api:
            answer=self.ask('为什么利润下降','deep')
        api.assert_called_once()
        self.assertIn('本期销量200件',str(api.call_args))
        self.assertEqual(answer['provider'],'local')
        self.assertNotIn(reply,answer['answer'])

    def test_response_protocol_without_network(self):
        for mode in ('standard','deep'):
            body=b'{"model":"deepseek-flash","choices":[{"message":{"content":"test"},"finish_reason":"stop"}]}'
            with patch.dict(os.environ,{ai.MODELS[mode][2]:'test'}),patch.object(ai.http.client,'HTTPSConnection') as connect:
                reply=connect.return_value.getresponse.return_value
                reply.status=200
                reply.read.return_value=body
                self.assertEqual(ai.call_provider(mode,'问题',{}),'test')
                reply.status=503
                self.assertEqual(self.ask('营业额多少',mode)['provider'],'local')

    def test_context_errors_and_denied_scope(self):
        answer=self.ask('那应该怎么办',previous='近7天的退款多吗')
        self.assertEqual(answer['sources'][0]['scene'],11)
        self.assertNotEqual(answer['first'],answer['last'])
        for invalid in ('','x'*501):
            with self.assertRaises(ValueError):self.ask(invalid)
        self.read.side_effect=LookupError
        with self.assertRaises(LookupError):self.ask('成交额')

    def test_named_scope_includes_missing_shops_before_narrowing(self):
        ok=dict(self.data,label='北方店')
        missing=dict(id='b'*32,label='北方店旗舰店',reason='暂不可读')
        report=dict(shops=[ok],missing=[missing],comparison=dec.compare([ok],[missing]))
        self.read.return_value=report
        def ask(q,prev=''):
            body=dict(shops=[ok['id'],missing['id']],question=q,previous=prev)
            return ai.respond(Path('.'),'test',body,None,authorize=lambda *_:True)
        with patch.object(ai,'call_provider',side_effect=AssertionError('不得向模型发送其他店铺数据')):
            for q,prev in [('北方店旗舰店昨天利润多少',''),
                           ('那退款呢？','北方店旗舰店昨天利润多少'),
                           ('北方店和北方店旗舰店哪家利润高？',''),
                           ('那北方店旗舰店呢？','北方店利润是多少？')]:
                with self.subTest(q=q):
                    result=ask(q,prev)
                    self.assertEqual(result['sources'],[])
                    self.assertEqual(result['provider'],'local')
                    self.assertIn('北方店旗舰店',result['answer'])
                    self.assertNotIn('¥',result['answer'])
            for q,prev in [('北方店昨天利润多少',''),('那北方店呢？','北方店旗舰店利润多少')]:
                result=ask(q,prev)
                self.assertEqual([s['shop'] for s in result['sources']],[ok['id']])
                self.assertNotIn('北方店旗舰店',result['answer'])
            self.assertIn('暂不可读',ask('昨天利润多少')['answer'])
            missing['label']=ok['label']
            result=ask('北方店利润多少')
            self.assertEqual(result['sources'],[])
            self.assertIn('同名',result['answer'])
            report.update(shops=[ok,dict(ok,id=missing['id'])],missing=[])
            self.assertIn('同名',ask('那退款呢？','北方店利润多少')['answer'])

    def test_numeric_date_does_not_inherit_page_or_follow_up(self):
        today=dt.datetime.now(ai.TZ).date()
        first=today-5*dec.DAY
        last=today-dec.DAY
        q=f'{first.year}/{first.month}/{first.day}利润多少'
        initial=self.ask(q)
        self.assertEqual((initial['first'],initial['last']),(str(first),str(first)))
        changed=self.ask(f'那{last.year}-{last.month}-{last.day}呢',context=initial['context'])
        self.assertEqual((changed['first'],changed['last']),(str(last),str(last)))
        self.assertEqual(ai.resolve_period('2026/2/28至2026-3-1',today),('2026-02-28','2026-03-01'))
        self.assertIsNone(ai.resolve_period('SKU:2026-01-02利润超过1000.00元吗',today))
        with patch.object(ai,'call_provider',side_effect=AssertionError('unexpected provider')), \
                patch.object(ai,'configured_key',return_value='synthetic'):
            for bad in ('2026/2/29','2026/12-11','2026-13-1','12/11','2026/12/','2026/1/2或昨天'):
                out=self.ask('那'+bad+'利润呢',context=initial['context'])
                self.assertEqual(out['sources'],[],bad)
                self.assertIn('日期',out['answer'])
        self.assertEqual(self.ask('利润多少')['first'],str(today-7*dec.DAY))

    def test_date_range_uses_complete_endpoints(self):
        today=dt.date(2026,12,15)
        for text,expected in [
            ('12月11日到13日营业额',('2026-12-11','2026-12-13')),
            ('12月11到12月13号',('2026-12-11','2026-12-13')),
            ('12 月 11 至 13',('2026-12-11','2026-12-13')),
            ('12月11利润怎么样',('2026-12-11','2026-12-11')),
            ('11月30日—12月2日退款',('2026-11-30','2026-12-02')),
            ('12月的10斤糖',('2026-12-01','2026-12-14')),
            ('本月的利润',('2026-12-01','2026-12-14')),
            ('12月10斤装的利润',('2026-12-01','2026-12-14')),
            ('2024年2月28日到29日',('2024-02-28','2024-02-29')),
            ('2026-11-30 至 2026-12-01',('2026-11-30','2026-12-01')),
        ]:
            self.assertEqual(ai.resolve_period(text,today),expected,text)
        for text in ('12月31日到1月2号','2025年12月31至1月2日','12月31到2026年1月2日'):
            self.assertEqual(ai.resolve_period(text,dt.date(2026,1,7)),('2025-12-31','2026-01-02'))
        for text in ('2025年2月29日','12月13日到11日','12月1日到32日','今天和昨天的利润',
                     '12月11日到','12月11号和13号','12月11日至昨天','12月11日至13日至14日',
                     '12月11日至今','11日到13日营业额','12月11日的营业额和13日的对比','上周和这周'):
            with self.assertRaises(ValueError,msg=text):
                ai.resolve_period(text,today)
        with patch.object(ai,'call_provider',side_effect=AssertionError):
            result=self.ask('2025年2月29日利润多少')
            self.assertEqual(result['sources'],[])
            self.assertIn('日期',result['answer'])
            self.assertNotIn('¥',result['answer'])

    def test_deepseek_explicit_thinking_and_output_only(self):
        with patch.dict(os.environ,{'PDD_DEEP_PROVIDER':'deepseek','DEEPSEEK_API_KEY':'synthetic-key'}), \
                patch.object(ai.http.client,'HTTPSConnection') as connect:
            caps=ai.capabilities()
            self.assertTrue(caps['standard'] and caps['deep'])
            self.assertEqual((caps['deepProvider'],caps['deepModel'],caps['deepEffort']),
                             ('deepseek','','high'))
            self.assertNotIn('synthetic-key',str(caps))
            response=connect.return_value.getresponse.return_value
            response.status=200
            answer={'content':'核查同期订单','reasoning_content':'private-placeholder'}
            response.read.return_value=json.dumps({'model':'deepseek-flash','choices':[{'finish_reason':'stop','message':answer}]}).encode()
            for mode in ('standard','deep','auto'):
                result=self.ask('为什么利润下降',mode)
                sent=json.loads(connect.return_value.request.call_args.args[2])
                self.assertEqual(connect.call_args.args[0],'api.deepseek.com')
                self.assertEqual(sent['model'],'deepseek-flash')
                self.assertEqual(result['model'],'')
                self.assertEqual((result['provider'],result['kind']),('deepseek','answer'))
                self.assertNotIn('private-placeholder',str(result))
                self.assertNotIn('synthetic-key',str(result))
                if mode=='standard':
                    self.assertEqual(sent['thinking']['type'],'disabled')
                    self.assertNotIn('reasoning_effort',sent)
                else:
                    self.assertEqual((sent['thinking']['type'],sent['reasoning_effort']),('enabled','high'))
                    self.assertEqual(result['mode'],'deep')

    def test_legacy_routing_cannot_select_a_different_provider(self):
        os.environ.update(OPENAI_API_KEY='old',PDD_DEEP_PROVIDER='openai',PDD_DEEP_ON_CONNECT_ERROR='deepseek')
        with patch.object(ai.http.client,'HTTPSConnection') as connect:
            for mode in ('standard','deep','auto'):
                self.assertEqual(self.ask('利润原因',mode)['kind'],'notice')
            connect.assert_not_called()
            os.environ['DEEPSEEK_API_KEY']='synthetic'
            connect.return_value.connect.side_effect=TimeoutError()
            for mode in ('standard','deep','auto'):
                outcome=self.ask('利润原因',mode)
                self.assertEqual(outcome['kind'],'notice')
                self.assertNotRegex(outcome['answer'],r'¥|4,900|本地')
            self.assertEqual([c.args[0] for c in connect.call_args_list],['api.deepseek.com']*3)
            connect.return_value.request.assert_not_called()

    def test_client_cannot_select_a_route_and_dispatch_rechecks_the_granted_model(self):
        os.environ['DEEPSEEK_API_KEY']='test'
        request=dict(shops=[self.shop],question='昨天利润',mode='deep')
        def change_model(provider,model):
            self.assertEqual((provider,model),ai.ROUTE[:2])
            ai.MODELS['deep']=(provider,'unexpected',ai.ROUTE[2])
            return True
        with patch.dict(ai.MODELS),patch.object(ai.http.client,'HTTPSConnection') as connect:
            for field in ('provider','model','backup'):
                with self.assertRaises(ValueError):
                    ai.respond(Path('.'),self.id(),dict(request,**{field:'other'}),None,authorize=lambda *_:True)
            result=ai.respond(Path('.'),self.id(),request,None,authorize=change_model)
            self.assertEqual(result['kind'],'notice')
            connect.assert_not_called()

    def test_reply_text_is_not_combined_with_local_warnings_or_labels(self):
        self.data['hold']=True
        os.environ['DEEPSEEK_API_KEY']='test'
        with patch.object(ai,'call_provider',return_value='核对暂停原因。'):
            out=self.ask('为什么利润下降')
        self.assertEqual(out['kind'],'answer')
        self.assertEqual(out['answer'],'核对暂停原因。')
        self.assertIn('暂缓增长实验',out['warning'])
        self.assertEqual(out['legend'],'店铺1 = 测试店铺')

    def test_incomplete_or_branded_text_is_not_presented_as_a_reply(self):
        os.environ['DEEPSEEK_API_KEY']='test'
        with patch.object(ai.http.client,'HTTPSConnection') as connect:
            response=connect.return_value.getresponse.return_value
            response.status=200
            for finish,text in [('length','残缺答案'),('stop','我是 DeepSeek。'),('stop','我是Ｄｅｅｐ Ｓｅｅｋ。'),
                                ('stop','我是深度求索。'),('stop','来自 GPT。'),('stop','OpenAI 提供。')]:
                response.read.return_value=json.dumps(dict(model='deepseek-flash',choices=[
                    dict(finish_reason=finish,message=dict(content=text))])).encode()
                out=self.ask('利润原因','deep')
                self.assertEqual(out['kind'],'notice')
                self.assertNotIn(text,out['answer'])
                self.assertNotRegex(out['answer']+out['reason'],r'(?i)¥|deepseek|gpt|openai|本地分析')

    def test_followup_is_always_authorized_for_the_same_model(self):
        os.environ.update(OPENAI_API_KEY='old',PDD_DEEP_PROVIDER='openai',DEEPSEEK_API_KEY='test')
        self.data['research']={'实收变化':(4,'经核对的收入')}
        tried=[]
        def authorize(provider,model):
            tried.append((provider,model))
            return len(tried)==1
        with patch.object(ai,'call_provider',side_effect=['查证|实收变化','不应发送']) as provider:
            result=ai.respond(Path('.'),self.id(),dict(shops=[self.shop],question='为什么利润下降',mode='deep'),
                              None,authorize=authorize)
        self.assertEqual(tried,[('deepseek','deepseek-flash')]*2)
        self.assertEqual(provider.call_count,1)
        self.assertEqual(result['kind'],'notice')
        self.assertNotIn('查证|',result['answer'])

    def test_evidence_preserves_units_but_allows_decimal_formatting(self):
        facts=[dict(a='退款 ¥8,260.00，增加 ¥1,260.00，7 笔，转化率 1.20%')]
        self.assertTrue(ai.supported('合计8260元，另有7笔，增加1,260元，转化率1.2％[1]',facts,1))
        for answer in ('8260.01元','8260单','7元','12%','1.2个百分点','8260万元'):
            self.assertFalse(ai.supported(answer,facts,1),answer)

    def test_overload_withholds_the_answer(self):
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'test'}),patch.object(ai,'permit',return_value=False):
            self.assertEqual(self.ask('利润原因','deep')['provider'],'local')
