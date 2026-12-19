"""Synthetic model replies only. No provider, database or configured key is used."""
import json
import socket
import sqlite3
import ssl
import tempfile
from contextlib import closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from test_decisions import sample, dec
import shop_assistant as ai


class ScopedEvidence(TestCase):
    def test_same_digits_cannot_swap_metric_unit_sign_or_inherited_period(self):
        fact=('本期利润−200元，本期销量200件，上期利润300元，上期退款120元，'
              '本期退款70元，本期实收200元，本期转化率20%。')
        data=[dict(shop='店铺1',facts=[dict(index=1,fact=fact)])]
        for text in ('本期利润200件','本期利润20%','本期利润率20%','本期净利率20%',
                     '本期净利200元','本期盈利200元','本期客单价200元','本期销量200元',
                     '本期利润-200元，退款120元','上期利润300元，退款70元','利润300元',
                     '本期利润200元','本期利润+200元','本期点击率20%'):
            with self.subTest(text=text):
                self.assertFalse(ai.supported(text+'[1]',data,1))
        for text in ('本期亏损200元','本期净利润-200元，退款70元','上期利润300元，退款120元',
                     '本期转化率20%，实收200元，销量200件','本期利润-200元，上期退款120元'):
            self.assertTrue(ai.supported(text+'[1]',data,1),text)

    def test_adjacent_references_cannot_be_swapped_within_a_sentence(self):
        data=[dict(shop='店铺1',facts=[dict(index=1,fact='本期利润-200元'),
                                     dict(index=2,fact='本期实收200元')])]
        for text in ('本期利润-200元[2]，实收200元[1]','[2]本期利润-200元，[1]实收200元'):
            self.assertFalse(ai.supported(text,data,2),text)
        for text in ('本期利润-200元[1]，实收200元[2]','[1]本期利润-200元，[2]实收200元',
                     '本期利润-200元，实收200元[1][2]'):
            self.assertTrue(ai.supported(text,data,2),text)

    def test_units_before_amounts_losses_and_unclassified_numbers(self):
        data=[dict(shop='店铺1',facts=[dict(index=1,fact='本期利润200元')]),
              dict(shop='店铺2',facts=[dict(index=2,fact='本期利润150元')])]
        for value in ('是（99999）元','是(99999元)','(元) 99999','为负200元',
                      '亏损200元','为200 万','为200 万 元','（万元）200',
                      '是（200）元','是99999左右','是 200 千元','约¥200万','(元) 150',
                      '为200（万元）','为200元（亏损）','亏损（元）200','为负的200元',
                      '为亏损金额200元','（万元）约200元','为200w'):
            claim='店铺1本期利润'+value+'[1]。'
            self.assertFalse(ai.supported(claim,data,2),claim)
        for value in ('(元) 200','（万元）0.02','是 0.02 万','为0.02 万 元'):
            claim='店铺1本期利润'+value+'[1]。'
            self.assertTrue(ai.supported(claim,data,2),claim)
        data[0]['facts'][0]['fact']='本期利润-200元'
        for value in ('为负200元','亏损200元','为负 0.02 万','(元) -200'):
            claim='店铺1本期利润'+value+'[1]。'
            self.assertTrue(ai.supported(claim,data,2),claim)

    def test_formatted_amounts_must_match_sign_shop_and_source(self):
        data=[dict(shop='店铺1',facts=[dict(index=1,fact='本期利润200元，本期退款−3500元')]),
              dict(shop='店铺2',facts=[dict(index=2,fact='本期利润150元')])]
        for claim in ('店铺1本期利润 **200** 元[1]。','店铺1本期退款 −`3,500` 元[1]。',
                      '店铺1本期利润 __¥200__[1]。','店铺2本期利润 **１５０** 元[2]。'):
            self.assertTrue(ai.supported(claim,data,2),claim)
        for claim in ('店铺1本期利润 **150** 元[1]。','店铺1本期利润 **99999** 元[1]。',
                      '店铺1本期利润 `150`[1]。','店铺1本期退款 **3,500** 元[1]。',
                      '店铺1本期利润 **200** 元[2]。','店铺1本期利润 ¥?200 [1]。'):
            self.assertFalse(ai.supported(claim,data,2),claim)

    def test_period_and_metric_must_match_the_cited_amount(self):
        card=next(c for c in dec.analyze(*sample())['cards'] if c['id']==13)
        for fact in ('上期利润8400元，本期利润4900元，变化-3500元。',card['fact']):
            facts=[dict(shop='店铺1',facts=[dict(index=1,fact=fact+'本期退款800元。')])]
            for answer in ('本期利润4900元，上期利润8400元[1]。',
                           '利润 ¥8400 → ¥4900[1]。本期退款800元[1]。'):
                self.assertTrue(ai.supported(answer,facts,1),answer)
            for answer in ('本期利润8400元，上期利润4900元[1]。',
                           '利润 ¥4900 → ¥8400[1]。','利润从4900元升至8400元[1]。',
                           '本期利润8400，上期利润4900[1]。','利润4900元 -> 8400元[1]。',
                           '本期利润800元，本期退款4900元[1]。',
                           '上期退款800元[1]。','本期利润-4900元[1]。'):
                self.assertFalse(ai.supported(answer,facts,1),answer)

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


class FollowUpScope(TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        self.a,self.b,self.other='a'*32,'b'*32,'c'*32
        self.ids=[self.a,self.b]
        with closing(sqlite3.connect(self.base/'registry.db')) as db,db:
            db.execute('create table accounts(id,label,mall,status,workspace)')
            db.executemany('insert into accounts values(?,?,?,?,?)',[
                (self.a,'甲店',1,'ready','mine'),(self.b,'乙店',2,'ready','mine'),
                (self.other,'丙店',3,'ready','other')])
        self.report=dec.analyze(*sample())
        self.read=[]
        for ctx in (patch.object(ai,'configured_key',return_value=''),
                    patch.object(ai,'call_provider',side_effect=AssertionError('unexpected model'))):
            ctx.start()
            self.addCleanup(ctx.stop)

    def fetch(self,path,mall,label,section,window,question=''):
        self.read.append((path.name,question))
        return self.report

    def ask(self,question,**kwargs):
        body=dict(shops=self.ids,question=question)
        body.update(kwargs)
        return ai.respond(self.base,'mine',body,self.fetch,authorize=lambda *_:True)

    def test_local_answer_and_comparison_recheck_after_assembling_the_report(self):
        for module,func in ((ai,'format_metrics'),(dec,'compare')):
            with self.subTest(func=func),closing(sqlite3.connect(self.base/'registry.db')) as db:
                with db:db.execute("update accounts set status='ready' where id=?",(self.a,))
                original=getattr(module,func)
                def remove(*args,**kwargs):
                    with db:db.execute("update accounts set status='retry' where id=?",(self.a,))
                    return original(*args,**kwargs)
                with patch.object(module,func,side_effect=remove) as handler,self.assertRaises(LookupError):
                    if module is ai:self.ask('甲店的利润是多少',mode='standard')
                    else:dec.dashboard(self.base,'mine',self.ids,None,self.fetch)
                handler.assert_called_once()

    def test_model_response_cannot_outlive_store_binding_even_with_the_same_name(self):
        def reply(*args,**kwargs):
            with closing(sqlite3.connect(self.base/'registry.db')) as db,db:
                db.execute('update accounts set mall=9 where id=?',(self.a,))
            return '结合本期报表复盘。'
        with (patch.object(ai,'configured_key',return_value='test'),
              patch.object(ai,'call_provider',side_effect=reply) as api):
            with self.assertRaises(LookupError):
                self.ask('甲店的利润是多少',mode='standard')
            api.assert_called_once()

    def test_follow_ups_keep_shop_dates_and_sku_until_explicit_override(self):
        query='甲店昨天二十斤利润多少'
        result=self.ask(query)
        yesterday=str(ai.dt.datetime.now(ai.TZ).date()-dec.DAY)
        for next_q,target,token in [('那售后呢',self.a,'20斤'),('那推广呢',self.a,'20斤'),
                                    ('那退款呢',self.a,'20斤'),('那乙店十斤呢',self.b,'10斤'),
                                    ('那利润呢',self.b,'10斤'),('那全部规格呢',self.b,'')]:
            result=self.ask(next_q,previous=query,context=result['context'])
            self.assertEqual(result['context'],dict(shops=[target],selector=token,
                                                    **{'from':yesterday,'to':yesterday}))
            self.assertEqual((result['first'],result['last']),(yesterday,yesterday))
            self.assertEqual({s['shop'] for s in result['sources']},{target})
            query=next_q
        result=self.ask('全部店铺的利润呢',previous=query,context=result['context'])
        self.assertEqual(result['context']['shops'],self.ids)
        self.assertEqual({s['shop'] for s in result['sources']},set(self.ids))
        result=self.ask('那甲店前天退款呢',context=result['context'])
        before=str(ai.dt.date.fromisoformat(yesterday)-dec.DAY)
        self.assertEqual((result['first'],result['last']),(before,before))
        self.assertEqual(result['context']['shops'],[self.a])

    def test_fullwidth_calendar_does_not_inherit_page_or_previous_turn(self):
        day=str(ai.dt.datetime.now(ai.TZ).date()-dec.DAY)
        old=self.ask('甲店前天利润多少')['context']
        for sep in ('／','－','．'):
            date=day.replace('-',sep)
            for reply in (self.ask(date+'甲店利润多少'),self.ask('那'+date+'利润呢',context=old)):
                self.assertEqual((reply['first'],reply['last']),(day,day))
                self.assertTrue(reply['sources'])
            bad=self.ask('那'+date[:-2]+'32呢',context=old)
            self.assertEqual(bad['sources'],[])
            self.assertIn('日期待确认',bad['reason'])

    def test_goods_selector_survives_follow_up(self):
        result=self.ask('甲店昨天商品 ID:202 的利润')
        self.assertEqual(result['context']['selector'],'商品id:202')
        follow=self.ask('那退款呢',context=result['context'])
        self.assertEqual(follow['context']['selector'],'商品id:202')
        self.assertIn('商品id:202',self.read[-1][1])
        changed=self.ask('那SKU:101呢',context=follow['context'])
        self.assertEqual(changed['context']['selector'],'sku:101')

    def test_selection_and_current_permissions_rechecked_every_time(self):
        result=self.ask('乙店昨天利润多少',shops=[self.a])
        self.assertEqual(result['sources'],[])
        self.assertIn('不在选中范围',result['answer'])
        self.assertEqual([key for key,_ in self.read],[self.a])
        q='甲店昨天利润多少'
        scope=self.ask(q)['context']
        for invalid in (dict(scope,shops=[self.other]),dict(scope,shops=[]),
                        dict(scope,selector='利润是多少'),dict(scope,facts=['0元'])):
            with self.assertRaises((ValueError,LookupError)):
                self.ask('那推广呢',previous=q,context=invalid)
        with closing(sqlite3.connect(self.base/'registry.db')) as db,db:
            db.execute("update accounts set status='expired' where id=?",(self.a,))
        with self.assertRaises(LookupError):
            self.ask('那推广呢',previous=q,context=scope)

    def test_decision_and_answer_share_only_identical_evidence(self):
        answer=self.ask('甲店昨天利润多少')
        decisions=dec.dashboard(self.base,'mine',self.ids,(answer['first'],answer['last']),self.fetch)
        source=answer['sources'][0]
        card=next(c for c in decisions['shops'][0]['cards'] if c['id']==source['detailScene'])
        digest=source['evidenceHash']
        self.assertRegex(digest,r'^[0-9a-f]{64}$')
        self.assertEqual(digest,card['evidenceHash'])
        self.assertNotIn('evidenceHash',self.report['cards'][0])
        for key in ('fact','sample','evidence','query','action'):
            self.assertNotEqual(digest,dec.evidence_hash(dict(card,**{key:'变更'}),[self.a]))
        self.assertNotEqual(digest,dec.evidence_hash(card,self.ids))
        comparison=self.ask('昨天哪家店铺利润高')['sources'][0]
        self.assertEqual(comparison['evidenceHash'],decisions['comparison']['evidenceHash'])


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
        return ai.respond(Path('.'),self.id(),dict(shops=[self.shop['id']],question=q,mode=mode),None,authorize=lambda *_:True)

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

    def test_tool_queries_charge_each_request_with_workspace_isolation_and_expiry(self):
        clock=SimpleNamespace(monotonic=lambda:0)
        with patch.object(ai,'time',clock),patch.object(ai,'call_provider',
                side_effect=['查证|实收变化','请核对经营周期']*5+['核对同店','再次核对']) as provider:
            for _ in range(5):
                self.assertEqual(self.ask()['provider'],'openai')
            self.assertIn('繁忙',self.ask()['reason'])
            self.assertEqual(provider.call_count,10)
            isolated=ai.respond(Path('.'),self.id()+'.other',
                                dict(shops=[self.shop['id']],question='利润怎么样',mode='deep'),None,authorize=lambda *_:True)
            self.assertEqual(isolated['provider'],'openai')
            clock.monotonic=lambda:60
            self.assertEqual(self.ask()['provider'],'openai')
            self.assertEqual(provider.call_count,12)

    def test_last_attempt_cannot_trigger_backup_or_tool_beyond_limit(self):
        for answer in ('查证|成交波动',ai.BeforeRequestError()):
            with patch.object(ai,'_calls',ai.defaultdict(ai.deque)), \
                    patch.object(ai,'_slots',ai.threading.BoundedSemaphore(1)), \
                    patch.object(ai,'call_provider',side_effect=['核对周期']*9+[answer]) as provider:
                for _ in range(9):
                    self.assertEqual(self.ask()['provider'],'openai')
                self.assertIn('繁忙',self.ask()['reason'])
                self.assertEqual(provider.call_count,10)
                self.assertTrue(ai._slots.acquire(blocking=False))
                ai._slots.release()

    def test_unclassified_amount_falls_back_without_showing_the_claim(self):
        self.connect.side_effect=[reply(text='店铺1本期利润是（99999）元[1]。')]
        result=self.ask()
        self.assertEqual(result['provider'],'local')
        self.assertNotIn('99999',result['answer'])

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
        self.assertEqual([c.args[0] for c in second.sock.settimeout.call_args_list],[2,2,2])
        self.assertEqual(result['sources'][-1]['target'],'sales.changes')

    def test_cancellation_while_connecting_prevents_late_send(self):
        io=ai._ProviderIO()
        conn=reply()
        conn.connect.side_effect=io.cancel
        self.connect.side_effect=[conn]
        with self.assertRaises(TimeoutError):
            ai.call_provider('deep','示例',{},io=io)
        conn.request.assert_not_called()
        conn.close.assert_called_once()

    def test_headers_and_body_use_remaining_budget(self):
        clock=SimpleNamespace(monotonic=lambda:0)
        conn=reply()
        conn.request.side_effect=lambda *args:setattr(clock,'monotonic',lambda:8)
        conn.getresponse.side_effect=lambda:(setattr(clock,'monotonic',lambda:11)
                                            or conn.getresponse.return_value)
        self.connect.side_effect=[conn]
        with patch.object(ai,'time',clock):
            ai.call_provider('deep','示例',{},deadline=12)
        self.assertEqual([c.args[0] for c in conn.sock.settimeout.call_args_list],[12,4,1])

    def test_deadline_interrupts_detached_response_and_preserves_slot_until_exit(self):
        # A nonpersistent HTTP response keeps reading its file after http.client
        # has detached the connection. Use a local socket pair, never a provider.
        conn=reply()
        response=conn.getresponse.return_value
        reading,interrupted,finish=Event(),Event(),Event()
        slots=ai.threading.BoundedSemaphore(1)
        client,peer=socket.socketpair()
        with client,peer,client.makefile('rb') as stream,patch.object(ai,'_slots',slots):
            conn.sock=client
            def detach():
                conn.sock=None
                client.close()
                return response
            def read(limit):
                client.settimeout(3)
                reading.set()
                if not stream.read(1):interrupted.set()
                finish.wait(3)
                return b''
            conn.getresponse.side_effect=detach
            response.read.side_effect=read
            self.connect.side_effect=[conn]
            try:
                with patch.object(ai,'ANSWER_SECONDS',0.25):result=self.ask()
                self.assertEqual(result['provider'],'local')
                self.assertIn('超时',result['reason'])
                self.assertTrue(reading.is_set())
                self.assertTrue(interrupted.wait(1))
                self.assertFalse(slots.acquire(blocking=False))
            finally:
                finish.set()
                peer.close()
            self.assertTrue(slots.acquire(timeout=2))
            slots.release()
        conn.request.assert_called_once()
        self.assertEqual(self.connect.call_count,1)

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

    def test_supplement_digest_binds_details_selector_and_window(self):
        def source(text):
            return next(s for s in self.ask(text)['sources'] if s['title'].endswith('规格排名'))
        with patch.object(ai,'configured_key',return_value=''):
            q='昨天主力规格排名'
            first=source(q)
            self.assertTrue(first['supplemental'])
            self.shop['research']['规格排名']=(25,'已成交 888 笔')
            changed=source(q)
            self.assertNotEqual(first['evidenceHash'],changed['evidenceHash'])
            self.assertNotEqual(source('前天主力规格排名')['evidenceHash'],changed['evidenceHash'])
            self.assertNotEqual(source(q+' SKU:203')['evidenceHash'],changed['evidenceHash'])
        self.connect.side_effect=[reply(text='查证|规格排名'),reply()]
        self.assertEqual(source('昨天利润多少')['evidenceHash'],changed['evidenceHash'])

    def test_direct_and_tool_sources_resolve_like_flutter(self):
        cards={c['id']:c for c in self.shop['cards']+self.shop['insights']}
        def check(result,tool):
            scene=self.shop['research'][tool][0]
            source=next(s for s in result['sources'] if s['title'].endswith(tool))
            self.assertEqual((source['shop'],source['detailScene'],source['target']),
                             (self.shop['id'],scene,cards[scene]['target']))
            self.assertEqual(source['query'],cards[scene].get('query',''))
            self.assertTrue(source['supplemental'])
            self.assertNotEqual(source['evidenceHash'],dec.evidence_hash(cards[scene],[self.shop['id']]))
        with patch.object(ai,'configured_key',return_value=''):
            for tool in self.shop['research']:
                check(self.ask('成交及'+tool),tool)
        for tool in self.shop['research']:
            self.connect.side_effect=[reply(text='查证|'+tool),reply()]
            check(self.ask(),tool)
