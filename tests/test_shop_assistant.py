import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from test_decisions import sample,dec
import shop_assistant as ai


class ShopAssistant(TestCase):
    def setUp(self):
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
        return ai.respond(Path('.'),'example',dict(shops=[self.shop],question=q,mode=mode,**kw),None)

    def test_missing_configuration_local_only(self):
        with patch.object(ai,'call_provider',side_effect=AssertionError):
            for q in ('昨天赚了多少钱？','近7天哪些店铺值得关注？','推广为什么有消耗却没成交？','哪些商品需要补货？','退款实际扣了多少？','今天的利润是多少？'):
                r=self.ask(q)
                self.assertEqual(r['provider'],'local')
                self.assertTrue(r['sources'])
                self.assertTrue(r['answer'])
            r=self.ask('为什么利润下降')
            self.assertEqual(r['mode'],'deep')
            self.assertIn('¥4,900.00',r['answer'])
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

    def test_response_protocol_without_network(self):
        for mode,body in [('standard',b'{"choices":[{"message":{"content":"test"},"finish_reason":"stop"}]}'),
                          ('deep',b'{"status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"test"}]}]}')]:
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

    def test_overload_falls_back(self):
        with patch.dict(os.environ,{'OPENAI_API_KEY':'test'}),patch.object(ai,'permit',return_value=False):
            self.assertEqual(self.ask('利润原因','deep')['provider'],'local')
