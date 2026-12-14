"""Synthetic model replies only. No provider, database or configured key is used."""
import json
import ssl
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from test_decisions import sample, dec
import shop_assistant as ai


class ScopedEvidence(TestCase):
    def test_negative_amount_has_to_stay_negative(self):
        facts=[dict(index=1,shop='店铺1',evidence='利润 −¥3,500.00，转化率变化 -1.20 个百分点')]
        for amount in ('-3500元','−0.35万元','￥-3500','－￥3,500.00'):
            self.assertTrue(ai.supported('利润 '+amount+'[1]',facts,1),amount)
        for amount in ('+3500元','3500元','+¥3,500','￥3500','1.20个百分点'):
            self.assertFalse(ai.supported('利润 '+amount+'[1]',facts,1),amount)
        self.assertFalse(ai.supported('利润 -3500元[1]',[dict(a='¥3,500.00')],1))

    def test_cross_shop_values_and_wrong_source_rejected(self):
        data=[dict(shop='店铺1',values='利润 ¥200',facts=[dict(index=1,fact='利润 ¥200'),
                                                     dict(index=2,fact='推广 ¥80')]),
              dict(shop='店铺2',facts=[dict(index=3,fact='利润 ¥150')]),
              {'追加证据':[dict(index=4,shop='店铺2',fact='履约 7 单')]}]
        self.assertTrue(ai.supported('店铺1利润 200元[1]。店铺2利润150元[3]，履约7单[4]。',data,4))
        for claim in ('店铺1利润150元[1]','店铺1利润150元[3]','店铺1利润150元','店铺1利润200元',
                      '店铺1利润200元[2]','店铺1利润200元[1][3]','店铺3利润200元[1]',
                      '店铺1履约7单[4]','店铺1和店铺2利润分别为150元、200元[1][3]',
                      '利润150元[3]','店铺2利润200元[1]'):
            self.assertFalse(ai.supported(claim,data,4),claim)

    def test_comparison_totals_separate_from_individual_shops(self):
        data=[dict(index=1,comparison='2 店利润 ¥35 → ¥30，变化 −¥5。店铺1 −¥15；店铺2 +¥10')]
        self.assertTrue(ai.supported('利润合计30元[1]。店铺1变化-15元[1]。店铺2变化+10元[1]。',data,1))
        for claim in ('店铺1利润30元[1]','店铺1变化+10元[1]','利润合计10元[1]'):
            self.assertFalse(ai.supported(claim,data,1))


def reply(model='gpt-6.3-astra',text='请核对经营周期',deepseek=False):
    conn=MagicMock()
    response=conn.getresponse.return_value
    response.status=200
    if deepseek:
        msg=dict(content=text,reasoning_content='隐藏字段')
        body=dict(choices=[dict(finish_reason='stop',message=msg)])
    else:
        msg=dict(type='message',content=[dict(type='output_text',text=text)])
        body=dict(status='completed',output=[msg])
    if model is not None:body['model']=model
    response.read.return_value=json.dumps(body).encode()
    return conn


class ModelChecks(TestCase):
    def setUp(self):
        self.shop=dict(dec.analyze(*sample()),id='a'*32,label='样例店铺')
        self.shop['insights']=[
            dict(self.shop['cards'][0],id=19,target='sales.payments'),
            dict(self.shop['cards'][0],id=25,target='products.variants')]
        self.shop['research']={'实收变化':(4,'变化 15 元'),'规格排名':(25,'已成交 8 笔'),
                               '成交波动':(19,'最低 2 单'),'履约去向':(3,'已发货 5 单')}
        self.report=dict(shops=[self.shop],missing=[],comparison=dec.compare([self.shop],[]))
        self.start(patch.object(ai.os,'environ',dict(PDD_DEEP_PROVIDER='openai',
                                                    PDD_DEEP_ON_CONNECT_ERROR='deepseek')))
        self.start(patch.object(ai,'configured_key',return_value='synthetic'))
        self.start(patch.object(dec,'dashboard',return_value=self.report))
        self.connect=self.start(patch.object(ai.http.client,'HTTPSConnection',
                                             side_effect=AssertionError('unexpected request')))

    def start(self,ctx):
        self.addCleanup(ctx.stop)
        return ctx.start()

    def ask(self,q='利润怎么样',mode='deep'):
        return ai.respond(Path('.'),self.id(),dict(shops=[self.shop['id']],question=q,mode=mode),None)

    def test_versioned_models_and_authorized_fallback(self):
        primary=reply('gpt-6.3-astra-2026-12-01')
        failed=MagicMock()
        failed.connect.side_effect=TimeoutError()
        backup=reply('deepseek-flash-2026-12-01',deepseek=True)
        self.connect.side_effect=[primary,failed,backup]
        first=self.ask()
        self.assertEqual((first['provider'],first['model']),('openai','gpt-6.3-astra-2026-12-01'))
        second=self.ask()
        failed.request.assert_not_called()
        self.assertEqual((second['provider'],second['model']),('deepseek','deepseek-flash-2026-12-01'))
        self.assertIn('GPT 未连通',second['reason'])
        self.assertNotIn('隐藏字段',str(second))
        self.assertEqual(json.loads(backup.request.call_args.args[2])['thinking']['type'],'enabled')

    def test_unconfirmed_models_never_relabelled(self):
        for mode,identity in [('standard',None),('standard','wrong'),('standard','deepseek-flash-2026-13-32'),
                              ('deep',None),('deep','gpt-6.3-astra-other'),('deep','gpt-6.3-astra-2026-02-29')]:
            self.connect.side_effect=[reply(identity,'不应展示',mode=='standard')]
            result=self.ask(mode=mode)
            self.assertEqual(result['provider'],'local')
            self.assertNotIn('不应展示',result['answer'])
        failed=MagicMock()
        failed.connect.side_effect=TimeoutError()
        self.connect.side_effect=[failed,reply('wrong','不应展示',True)]
        self.assertEqual(self.ask()['provider'],'local')

    def test_gpt_timeout_after_submission_never_resends(self):
        conn=reply()
        conn.getresponse.side_effect=TimeoutError()
        self.connect.side_effect=[conn]
        self.assertEqual(self.ask()['provider'],'local')
        conn.request.assert_called_once()
        self.assertEqual(self.connect.call_count,1)

    def test_certificate_error_and_follow_up_connection_failure_never_switch(self):
        bad=MagicMock()
        bad.connect.side_effect=ssl.SSLCertVerificationError('synthetic')
        self.connect.side_effect=[bad]
        self.assertEqual(self.ask()['provider'],'local')
        bad.request.assert_not_called()
        first=reply(text='查证|成交波动')
        second=MagicMock()
        second.connect.side_effect=TimeoutError()
        self.connect.side_effect=[first,second]
        self.assertEqual(self.ask()['provider'],'local')
        first.request.assert_called_once()
        second.request.assert_not_called()
        self.assertEqual(self.connect.call_count,3)

    def test_budget_includes_report_and_prevents_late_post(self):
        with patch.object(ai,'ANSWER_SECONDS',0):
            self.assertEqual(self.ask()['provider'],'local')
        self.connect.assert_not_called()
        clock=SimpleNamespace(monotonic=lambda:0)
        conn=reply()
        conn.connect.side_effect=lambda:setattr(clock,'monotonic',lambda:ai.ANSWER_SECONDS+1)
        self.connect.side_effect=[conn]
        with patch.object(ai,'time',clock):
            self.assertEqual(self.ask()['provider'],'local')
        conn.request.assert_not_called()
        self.assertEqual(self.connect.call_count,1)

    def test_follow_up_has_only_remaining_budget(self):
        clock=SimpleNamespace(monotonic=lambda:0)
        first=reply(text='查证|履约去向')
        first.getresponse.side_effect=lambda:(setattr(clock,'monotonic',lambda:ai.ANSWER_SECONDS-2)
                                             or first.getresponse.return_value)
        second=reply('gpt-6.3-astra-2026-12-01','已发货5单')
        self.connect.side_effect=[first,second]
        with patch.object(ai,'time',clock):result=self.ask()
        self.assertEqual(result['model'],'gpt-6.3-astra-2026-12-01')
        self.assertEqual(self.connect.call_args.kwargs['timeout'],2)
        second.sock.settimeout.assert_called_once_with(2)
        self.assertEqual(result['sources'][-1]['target'],'sales.changes')

    def test_blocked_read_returns_locally_without_second_call(self):
        conn=reply()
        waiting,release,done=Event(),Event(),Event()
        def slow_read(limit):
            waiting.set()
            release.wait(3)
            return conn.getresponse.return_value.read.return_value
        conn.getresponse.return_value.read.side_effect=slow_read
        conn.close.side_effect=done.set
        self.connect.side_effect=[conn]
        try:
            with patch.object(ai,'ANSWER_SECONDS',0.2):result=self.ask()
            self.assertTrue(waiting.is_set())
            self.assertFalse(done.is_set())
            self.assertEqual(result['provider'],'local')
            self.assertIn('超时',result['reason'])
        finally:
            release.set()
            self.assertTrue(done.wait(2))
        self.assertEqual(self.connect.call_count,1)

    def test_direct_and_tool_sources_resolve_like_flutter(self):
        cards={c['id']:c for c in self.shop['cards']+self.shop['insights']}
        def check(result,tool):
            scene=self.shop['research'][tool][0]
            source=next(s for s in result['sources'] if s['title'].endswith(tool))
            self.assertEqual((source['shop'],source['detailScene'],source['target']),
                             (self.shop['id'],scene,cards[scene]['target']))
            self.assertEqual(source['query'],cards[scene].get('query',''))
        with patch.object(ai,'configured_key',return_value=''):
            for tool in self.shop['research']:
                check(self.ask('成交及'+tool),tool)
        for tool in self.shop['research']:
            self.connect.side_effect=[reply(text='查证|'+tool),reply()]
            check(self.ask(),tool)
