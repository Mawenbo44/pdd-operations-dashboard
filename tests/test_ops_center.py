"""Temporary workspaces, synthetic items and a fake publisher. No live shop or model access."""
from contextlib import closing, contextmanager
import datetime as dt
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import native_web
import ops_center as center
from test_ops_product import product


class CenterTests(unittest.TestCase):
    key='a'*32
    second='b'*32
    other='c'*32
    space='1'*32
    outside='2'*32

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        self.folder=self.base/self.key
        with closing(sqlite3.connect(self.base/'registry.db')) as db, db:
            db.execute('create table accounts(id text primary key, workspace text, mall text,label text,status text)')
            for key,space,mid in [(self.key,self.space,101),(self.second,self.space,102),(self.other,self.outside,103)]:
                (self.base/key).mkdir()
                db.execute('insert into accounts values(?,?,?,?,?)',(key,space,str(mid),'同名测试店','ready'))
        self.pub=Mock()
        self.pub.status.return_value={'ready':False}
        self.pub.preview.return_value={'ready':True,'fingerprint':'product-check'}
        self.pub.check.return_value={'ready':True,'fingerprint':'product-check'}
        self.pub.submit.return_value=dict(state='submitted',goodsId='100',commitId='200')
        self.pub.review.return_value={'state':'reviewing'}
        publisher=patch.object(center,'ops_publish',self.pub)
        publisher.start()
        self.addCleanup(publisher.stop)
        self.today=dt.datetime.now(ledger.TZ).date()
        self.now=str(self.today)+'T10:30:00+08:00'
        timer=patch.object(center,'stamp',return_value=self.now)
        self.timer=timer.start()
        self.addCleanup(timer.stop)

    def call(self,op,role='owner',**fields):
        body={'shop':self.key,'mall':'101','op':op,'nonce':uuid.uuid4().hex,**fields}
        return center.perform(self.base,self.space,role,body)

    def view(self,shop=None,qty=1):
        return center.dashboard(self.base,self.space,shop or self.key,qty)

    def draft(self):
        return self.call('draft','operator',input=product(),catId='8',templateId='1',specId='2',
                         image='https://img.pddpic.com/demo.png',singlePrice=4300)

    def request_live(self):
        draft=self.draft()
        self.call('check',id=draft['id'])
        return self.call('request','operator',id=draft['id'])

    @staticmethod
    def confirmation(pending):
        return dict(id=pending['id'],approval=pending['approval'],confirmation='确认发布101',
                    fingerprint=pending['preview']['fingerprint'])

    def test_empty_reads_estimate_and_schedule_do_not_create_operations_or_send(self):
        result=self.view()
        self.assertEqual((result['shop'],result['mall'],result['budget']['available']),(self.key,'101',0))
        self.assertEqual([result[x] for x in ('drafts','tasks','history','feedback','trials')],[[]]*5)
        estimate=self.call('estimate','operator',input=product(),ai=True)
        self.assertEqual(estimate['product']['pricing']['purchase'],2400)
        self.assertEqual(center.scheduled(self.base,self.space,self.key),0)
        self.assertFalse((self.folder/center.FILE).exists())
        self.pub.check.assert_not_called()
        self.pub.submit.assert_not_called()
        self.pub.review.assert_not_called()

    def test_account_scope_role_ready_state_and_stale_binding(self):
        with self.assertRaises(LookupError):
            self.view(self.other)
        with self.assertRaises(LookupError):
            self.call('task',shop=self.other,mall='103',title='不应写入',amount=1,detail='测试')
        with self.assertRaises(LookupError):
            self.view('../'+self.key)
        with self.assertRaises(center.Invalid):
            self.call('budget',mall='102',limit=100,auto=False)
        for op in center.OWNER:
            with self.assertRaises(PermissionError):
                self.call(op,'operator')
        for role in ('viewer','admin',''):
            with self.assertRaises(PermissionError):
                self.call('task',role,title='只读',amount=1,detail='测试')
        @contextmanager
        def rebind(_):
            with closing(sqlite3.connect(self.base/'registry.db')) as db,db:
                db.execute("update accounts set status='removed' where id=?",(self.key,))
            yield
        with patch.object(center.am,'account_operation',rebind),self.assertRaises(LookupError):
            self.call('budget',limit=500,auto=True)
        with self.assertRaises(LookupError):
            self.view()
        self.assertFalse((self.folder/center.FILE).exists())

    @unittest.skipUnless(shutil.which('node'),'Node required for browser script')
    def test_task_retries_resume_unacknowledged_shops(self):
        subprocess.run(['node','tests/ops_task_retry.js'],check=True,timeout=10,
                       cwd=Path(__file__).resolve().parents[1])

    def test_active_draft_limit_releases_capacity_but_keeps_sent(self):
        first=self.request_live()
        self.call('confirm',**self.confirmation(first))
        with closing(sqlite3.connect(self.folder/center.FILE)) as db,db:
            for i in range(299):
                center._put(db,101,'draft',dict(id=str(i),state='draft',product={},image=''))
            center._put(db,101,'draft',dict(id='past',state='simulated',product={},image=''))
        pending=self.request_live()
        with self.assertRaisesRegex(center.Invalid,'活动草稿'):
            self.draft()
        with self.assertRaisesRegex(center.Invalid,'活动草稿'):
            self.call('rehearse',id='past')
        self.call('discard',id='0')
        self.assertEqual(self.draft()['state'],'draft')
        with self.assertRaisesRegex(center.Invalid,'重复发送'):
            self.call('confirm',**self.confirmation(pending))
        self.pub.submit.assert_called_once()

    def test_reservations_retries_and_no_cross_shop_or_workspace_reads(self):
        nonce=uuid.uuid4().hex
        self.call('budget',limit=100,auto=False,nonce=nonce)
        retry=self.call('budget',limit=100,auto=False,nonce=nonce)
        self.assertTrue(retry['duplicate'])
        with self.assertRaises(center.Invalid):
            self.call('budget',limit=101,auto=False,nonce=nonce)
        first=self.call('task','operator',title='测试甲',amount=80,detail='待核')
        second=self.call('task','operator',title='测试乙',amount=21,detail='待核')
        self.assertEqual(self.view()['budget']['pending'],101)
        with self.assertRaises(center.Invalid):
            self.call('finish','operator',id=first['id'],result='提前完成')
        self.call('approve',id=first['id'])
        with self.assertRaises(center.Invalid):
            self.call('approve',id=second['id'])
        with self.assertRaises(center.Invalid):
            self.call('budget',limit=79,auto=False)
        self.call('finish','operator',id=first['id'],result='已完成')
        self.call('reject',id=second['id'],reason='超过可用预算')
        view=self.view()
        self.assertEqual((view['budget']['available'],view['budget']['reserved'],view['budget']['pending']),(20,80,0))
        self.assertEqual(len(view['history']),6)
        self.assertNotIn(nonce,str(view['history']))
        self.assertEqual(self.view(self.second)['tasks'],[])
        self.assertEqual(center.dashboard(self.base,self.outside,self.other)['history'],[])
        with self.assertRaises(center.Invalid):
            self.call('approve',shop=self.second,mall='102',id=first['id'])
        self.timer.return_value=str(self.today+dt.timedelta(days=1))+'T00:01:00+08:00'
        self.call('budget',limit=10,auto=False)
        self.pub.submit.assert_not_called()

    def test_trial_approval_scheduled_review_and_feedback_use_this_shop_only(self):
        start=str(self.today-dt.timedelta(days=3))
        stock=[[str(self.today)+' 05:00','1','s','白砂糖','10斤','在售',20,2700,2400,8]]
        trial=dict(amount=150,title='小额测试',goodsId='1',targetBps=1200,start=start)
        self.call('budget',limit=500,auto=True)
        with patch.object(center.ops_insights,'_read',return_value=(stock,{}, {},[])):
            with self.assertRaises(center.Invalid):
                self.call('trial','operator',**dict(trial,goodsId='未绑定商品'))
            task=self.call('trial','operator',**trial)
            self.assertFalse(self.view()['trials'])
            self.call('approve',id=task['id'])
            approved=self.view()['trials'][0]
            self.assertEqual((approved['id'],approved['stage'],approved['budget']),(task['id'],3,150))
            self.assertEqual(center.scheduled(self.base,self.space,self.key),1)
            self.assertEqual(center.scheduled(self.base,self.space,self.key),0)
            self.assertEqual(self.call('scan')['count'],0)
            duplicate=self.call('trial','operator',**trial)
            with self.assertRaises(center.Invalid):
                self.call('approve',id=duplicate['id'])
            self.assertEqual(self.view()['budget']['reserved'],150)
            with self.assertRaises(center.Invalid):
                self.call('feedback','operator',id=task['id'],verdict='other',note='无效')
            self.call('feedback','operator',id=task['id'],verdict='stop',note='已停止')
            self.assertEqual(self.view()['learning']['stop'],1)
            self.assertEqual(self.call('scan')['count'],0)
            started=self.call('trial','operator',**dict(trial,start=str(self.today)))
            self.call('approve',id=started['id'])
            with self.assertRaises(center.Invalid):
                self.call('feedback','operator',id=started['id'],verdict='keep',note='尚未满一天')
        self.pub.submit.assert_not_called()

    def test_offer_archive_and_amount_validation(self):
        quote=dict(product='白砂糖',sku='2斤',supplier='样例供应商',cost=500,moq=5,shipping=100,lead=3,
                   verified=True,source='样例报价',valid=str(self.today+dt.timedelta(days=3)))
        saved=self.call('offer','operator',offer=quote)
        self.assertEqual(self.view(qty=4)['offers'][0]['landed'],2600)
        self.assertEqual(self.view(qty=8)['offers'][0]['landed'],4100)
        with self.assertRaises(PermissionError):
            self.call('archive','operator',id=saved['id'])
        self.call('archive',id=saved['id'])
        self.assertFalse(self.view()['offers'])
        self.assertEqual(self.view()['archived'][0]['supplier'],quote['supplier'])
        self.call('restore',id=saved['id'])
        self.assertEqual(self.view()['offers'][0]['id'],saved['id'])
        for bad in (-1,True,10.5,'100',10**15):
            with self.assertRaises(center.Invalid):
                self.call('budget',limit=bad,auto=True)
        with self.assertRaises(center.Invalid):
            self.call('task',amount=5,title='<b>错</b>',detail='不应保存')
        with self.assertRaises(center.Invalid):
            self.call('task',nonce='',amount=5,title='缺操作号',detail='不应保存')

    def test_simulation_never_submits_and_stale_approval_cannot_be_reused(self):
        draft=self.draft()
        with self.assertRaises(center.Invalid):
            self.call('request','operator',id=draft['id'])
        first=self.call('rehearse','operator',id=draft['id'])
        with self.assertRaises(center.Invalid):
            self.call('confirm',**self.confirmation(first))
        self.call('reject',kind='draft',id=draft['id'],approval=first['approval'],reason='重新检查')
        pending=self.call('rehearse','operator',id=draft['id'])
        with self.assertRaises(center.Invalid):
            self.call('approve',kind='draft',id=draft['id'],approval=first['approval'])
        result=self.call('approve',kind='draft',id=draft['id'],approval=pending['approval'])
        self.assertEqual(result['state'],'simulated')
        center.scheduled(self.base,self.space,self.key)
        self.pub.submit.assert_not_called()

    def test_confirm_requires_exact_shop_owner_and_snapshot_then_idempotent_receipt(self):
        pending=self.request_live()
        body=self.confirmation(pending)
        for bad in [dict(confirmation='确认发布102'),dict(fingerprint='changed'),dict(approval='changed')]:
            with self.assertRaises(center.Invalid):
                self.call('confirm',**{**body,**bad})
        with self.assertRaises(PermissionError):
            self.call('confirm','operator',**body)
        self.pub.submit.assert_not_called()
        command=dict(body,nonce=uuid.uuid4().hex)
        submitted=self.call('confirm',**command)
        self.assertEqual(submitted['state'],'submitted')
        self.assertTrue(self.call('confirm',**command)['duplicate'])
        with self.assertRaises(center.Invalid):
            self.call('confirm',**body)
        self.assertEqual(center.scheduled(self.base,self.space,self.key),1)
        self.assertEqual(center.scheduled(self.base,self.space,self.key),0)
        self.pub.review.assert_called_once_with(101,dict(mallId=101,goodsId='100',commitId='200'))
        self.assertEqual(self.view()['drafts'][0]['state'],'reviewing')
        self.pub.submit.assert_called_once()

    def test_timeout_persists_tombstone_before_submission_and_blocks_second_draft(self):
        pending=self.request_live()
        observed=[]
        def ambiguous(*args):
            with closing(sqlite3.connect(self.folder/center.FILE)) as db:
                observed.append(db.execute("select state from journal where op='confirm'").fetchone()[0])
                raw=db.execute("select data from items where kind='draft' and mid=101").fetchone()[0]
                observed.append(json.loads(raw)['sent'])
            raise TimeoutError('sensitive upstream error')
        self.pub.submit.side_effect=ambiguous
        body=dict(self.confirmation(pending),nonce=uuid.uuid4().hex)
        response=self.call('confirm',**body)
        self.assertEqual(observed,['uncertain','product-check'])
        self.assertEqual(response['state'],'uncertain')
        self.assertNotIn('sensitive',str(response))
        self.assertTrue(self.call('confirm',**body)['duplicate'])
        with self.assertRaises(center.Invalid):
            self.call('confirm',**self.confirmation(self.request_live()))
        self.assertEqual(center.scheduled(self.base,self.space,self.key),0)
        self.pub.submit.assert_called_once()

    def test_live_approval_requires_ordered_aware_times_even_after_clock_rollback(self):
        draft=self.draft()
        self.call('check',id=draft['id'])
        for bad in ('10:29:59+08:00','10:30:00'):
            self.timer.return_value=f'{self.today}T{bad}'
            with self.assertRaises(center.Invalid):
                self.call('request','operator',id=draft['id'])
        self.timer.return_value=self.now
        pending=self.call('request','operator',id=draft['id'])
        for bad in ('02:29:59+00:00','10:30:00','11:30:00+08:00'):
            self.timer.return_value=f'{self.today}T{bad}'
            with self.assertRaises(center.Invalid):
                self.call('confirm',**self.confirmation(pending))
        self.pub.submit.assert_not_called()
        self.timer.return_value=f'{self.today}T03:29:59+00:00'
        self.assertEqual(self.call('confirm',**self.confirmation(pending))['state'],'submitted')
        self.pub.submit.assert_called_once()

    def test_pending_approval_rechecks_stored_chronology_before_submission(self):
        pending=self.request_live()
        with closing(sqlite3.connect(self.folder/center.FILE)) as db,db:
            db.execute("""update items set data=json_set(data,'$.lastCheck',?)
                          where mid=101 and kind='draft'""",(f'{self.today}T10:30:01+08:00',))
        self.timer.return_value=f'{self.today}T10:30:02+08:00'
        with self.assertRaises(center.Invalid):
            self.call('confirm',**self.confirmation(pending))
        self.pub.submit.assert_not_called()

    def test_expired_confirm_and_image_host_checks(self):
        for url in ('http://img.pddpic.com/a.png','https://example.org/a.png','https://img.pddpic.com/a?signature=123',
                    'https://img.pddpic.com.example.org/a','https://img.pddpic.com/a#x'):
            with self.assertRaises(center.Invalid):
                self.call('draft','operator',input=product(),image=url)
        pending=self.request_live()
        self.timer.return_value=str(self.today)+'T11:30:00+08:00'
        with self.assertRaises(center.Invalid):
            self.call('confirm',**self.confirmation(pending))
        self.pub.submit.assert_not_called()

    def test_ai_first_draft_and_cooldown_without_external_call(self):
        local=center.ops_product.build(product(),ai=False)
        with patch.object(center.ops_product,'build',return_value=local) as build:
            self.call('draft',input=product(),ai=True)
            with self.assertRaises(center.Invalid):
                self.call('draft',input=product(),ai=True)
            build.assert_called_once_with(product(),ai=True,workspace=self.space)
            self.timer.return_value=str(self.today)+'T10:30:05+08:00'
            self.call('draft',input=product(),ai=True)
            self.assertEqual(build.call_count,2)

    def test_http_workspace_read_and_invalid_origin_or_role(self):
        def dispatch(method,role='viewer',space=self.space,origin=native_web.ORIGIN):
            headers=Message()
            for k,v in [('X-Pdd-Workspace',space),('X-Pdd-Role',role),('X-Pdd-Gateway','public'),('X-Pdd-Proxy-Token','a'*64),
                        ('Origin',origin),('X-Dashboard','sync'),('Content-Type','application/json')]:
                headers[k]=v
            raw=json.dumps(dict(op='budget',shop=self.key,mall='101',limit=100,auto=False,nonce=uuid.uuid4().hex)).encode()
            headers['Content-Length']=str(len(raw))
            req=Mock(command=method,headers=headers,rfile=BytesIO(raw),
                     path='/desk/v1/operations'+('?shop='+self.key if method=='GET' else ''))
            with patch.object(native_web.accounts,'BASE',self.base):
                with patch('gateway_identity.credential',return_value='a'*64):native_web.Gateway.dispatch(req)
            return req.send.call_args.args[0] if req.send.called else req.send_error.call_args.args[0]
        self.assertEqual(dispatch('GET'),200)
        self.assertEqual(dispatch('GET',space=self.outside),404)
        self.assertEqual(dispatch('POST'),403)
        self.assertEqual(dispatch('POST','owner',origin='https://example.org'),403)
        self.assertEqual(dispatch('POST','operator'),403)
        self.assertFalse((self.folder/center.FILE).exists())
        self.assertEqual(dispatch('POST','owner'),200)
        self.assertEqual(self.view()['budget']['limit'],100)
