from contextlib import closing
from pathlib import Path
from http.client import HTTPConnection
import json
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'work'),str(ROOT/'deploy/login')]
import account_manager as accounts
import native_web as web
from members import Members,PRIMARY


class Registry(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        p=patch.object(accounts,'BASE',self.base)
        p.start()
        self.addCleanup(p.stop)
        self.original='a'*32
        self.other='b'*32
        with closing(sqlite3.connect(self.base/'registry.db')) as c,c:
            c.execute('create table accounts(id text primary key,label text unique,port integer unique,chrome integer unique,status text,message text,mall text)')
            c.execute("insert into accounts values(?,'花店',18333,19500,'ready','完成','1')",(self.original,))
            c.execute('create table removed_accounts as select * from accounts where 0')
        accounts.init()

    def test_legacy_ownership_is_stable(self):
        with patch.object(accounts.threading,'Thread'):
            new=accounts.add('花店',workspace=self.other)
        self.assertTrue(accounts.belongs(new,self.other,True))
        accounts.update(new,'ready','已完成','2')
        accounts.init()
        self.assertEqual([x['id'] for x in accounts.listing('primary')],[self.original])
        self.assertEqual([x['id'] for x in accounts.listing(self.other)],[new])
        self.assertEqual(len(accounts.listing()),2)
        accounts.remove_account(new)
        self.assertTrue(accounts.belongs(new,self.other))
        with self.assertRaises(ValueError):accounts.add('花店',workspace=self.other)
        with self.assertRaises(ValueError):accounts.add('',key=new,workspace='primary')
        accounts.remove_account(new,workspace=self.other)
        self.assertFalse(accounts.belongs(new,self.other))
        with closing(accounts.db()) as c:
            self.assertEqual(c.execute('select workspace from removed_accounts').fetchone()[0],self.other)

    def new_shop(self,workspace='primary',label=None,key=None):
        with patch.object(accounts.threading,'Thread'):
            return accounts.add(label,key=key,workspace=workspace)

    def login(self,key,mid,name):
        def fake_cli(env,args,timeout):
            if args[0]=='sync':
                with closing(sqlite3.connect(self.base/key/'pdd.db')) as db, db:
                    db.execute('create table if not exists sync_snapshot(mall_id integer)')
                    if not db.execute('select 1 from sync_snapshot').fetchone():
                        db.execute('insert into sync_snapshot values(?)',(mid,))
                return dict(ok=True,mall_id=mid,mall_name=name)
            if args[0]=='list':return dict(shops=[])
            if args[0]=='report':
                self.assertEqual(env['PDD_ACCOUNT_LABEL'],accounts.get(key)['label'])
                return {}
            raise AssertionError(args)
        ready=[]
        with patch.object(accounts,'cli',side_effect=fake_cli):
            accounts.bind(accounts.get(key),login=lambda *_:dict(login_persisted=True),after_ready=ready.append)
        row=accounts.get(key)
        self.assertEqual(ready,[row] if row['status']=='ready' else [])
        return row

    def test_auto_label_after_failed_scan_restart_and_relogin(self):
        key=self.new_shop(self.other)
        accounts.bind(accounts.get(key),login=lambda *_:dict(login_persisted=False))
        self.assertEqual(accounts.get(key)['status'],'retry')
        self.new_shop(self.other,key=key)
        row=self.login(key,77,'  青禾鲜花店  ')
        self.assertEqual((row['label'],row['mall'],row['status']),('青禾鲜花店','77','ready'))
        accounts.init()
        self.new_shop(self.other,key=key)
        self.assertEqual(self.login(key,77,'青禾新店')['label'],'青禾新店')
        self.new_shop(self.other,key=key)
        self.assertEqual(self.login(key,77,None)['label'],'青禾新店')
        self.new_shop(self.other,key=key)
        row=self.login(key,78,'另一家店')
        self.assertEqual((row['label'],row['mall'],row['status']),('青禾新店','77','retry'))

    def test_auto_label_workspace_collision_and_duplicate_id(self):
        key=self.new_shop()
        second=self.new_shop(self.other)
        self.assertEqual(self.login(key,2,'花店')['label'],'花店（2）')
        self.assertEqual(self.login(second,3,'花店')['label'],'花店')
        dup=self.login(self.new_shop(self.other),2,'不应保存的名称')
        self.assertEqual((dup['status'],dup['mall']),('retry',None))
        self.assertNotIn('不应保存',dup['label'])
        self.assertEqual(accounts.get(self.original)['label'],'花店')
        accounts.remove_account(key)
        with closing(accounts.db()) as c:
            self.assertIsNone(c.execute('SELECT 1 FROM automatic_labels WHERE account_id=?',(key,)).fetchone())

    def test_missing_name_fallback_and_manual_alias_preserved(self):
        key=self.new_shop(label=' ')
        self.assertEqual(self.login(key,5,None)['label'],'店铺 5')
        self.new_shop(key=key)
        self.assertEqual(self.login(key,5,'五号花店')['label'],'五号花店')
        self.new_shop(key=self.original)
        self.assertEqual(self.login(self.original,1,'平台全称')['label'],'花店')

    def test_continue_a_pre_upgrade_scan_only_after_identity_check(self):
        key=self.new_shop(self.other,label='旧版临时名')
        accounts.update(key,'retry','扫码已过期')
        self.new_shop(self.other,key=key)
        self.assertEqual(accounts.get(key)['label'],'旧版临时名')
        row=self.login(key,67,'新绑定的花店')
        self.assertEqual((row['label'],row['mall'],row['status']),('新绑定的花店','67','ready'))

    def test_scope_applies_to_all_business_pages(self):
        class Quiet(web.Gateway):
            def log_message(self,*args):pass
        self.enterContext(patch('gateway_identity.credential',return_value='a'*64))
        server=web.BoundedHTTPServer(('127.0.0.1',0),Quiet)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        def query(path,workspace,role,body=None):
            hdr={'X-Pdd-Gateway':'public','X-Pdd-Proxy-Token':'a'*64,'X-Pdd-Workspace':workspace,'X-Pdd-Role':role,
                 'Origin':web.ORIGIN,'X-Dashboard':'sync'}
            with closing(HTTPConnection(*server.server_address,timeout=4)) as conn:
                conn.request('GET' if body is None else 'POST',path,None if body is None else json.dumps(body),hdr)
                r=conn.getresponse()
                return r.status,r.read()
        self.assertEqual(query('/accounts/data',self.other,'owner'),(200,b'[]'))
        report='/desk/v1/decisions?shop='+self.original
        self.assertEqual(query(report,self.other,'owner')[0],404)
        endpoint='/desk/v1/action'
        body=dict(shop=self.original,mall='1',op='profile',revision=0,state='计划暂停',goal='稳销量')
        for role in ('viewer','operator'):
            self.assertEqual(query(endpoint,'primary',role,body)[0],403)
        self.assertEqual(query(endpoint,self.other,'owner',body)[0],404)
        (self.base/self.original).mkdir(exist_ok=True)
        self.assertEqual(query(endpoint,'primary','owner',dict(body,mall='7'))[0],409)
        self.assertEqual(query(endpoint,'primary','owner',body)[0],200)
        self.assertEqual(query(endpoint,'primary','owner',body)[0],400)
        self.assertEqual(query(report+'&from=invalid','primary','viewer')[0],400)
        self.assertEqual(query(report+'&shop='+self.original,'primary','viewer')[0],404)
        self.assertEqual(query('/shop/'+self.original+'/desk/stock',self.other,'viewer')[0],404)
        from test_decisions import sample,dec
        model=dec.analyze(*sample())
        ask={'shops':[self.original],'question':'昨天赚了多少钱？','mode':'standard'}
        assistant='/desk/v1/assistant'
        grant=dict(action='access',revision=0,enabled=True,monthlyLimit=2)
        with patch('shop_assistant.configured_key',return_value='synthetic'):
            for role in ('operator','viewer'):
                self.assertEqual(query(assistant,'primary',role,grant)[0],403)
            self.assertFalse(json.loads(query(assistant,'primary','owner')[1])['standard'])
            status,payload=query(assistant,'primary','owner',grant)
            self.assertEqual(status,200)
            access=json.loads(payload)
            self.assertTrue(access['standard'])
            self.assertTrue(access['deep'] and access['access']['enabled'])
            self.assertEqual(query(assistant,'primary','owner',grant)[0],409)
            self.assertFalse(json.loads(query(assistant,self.other,'owner')[1])['standard'])
            self.assertFalse(json.loads(query(assistant,'primary','viewer')[1])['standard'])
            self.assertTrue(json.loads(query(assistant,'primary','operator')[1])['standard'])
            with patch.object(web.merchant_console,'fetch',return_value=model), \
                    patch('shop_assistant.call_provider',return_value='请核对经营周期') as provider:
                for role,kind in [('viewer','notice'),('owner','answer'),('operator','answer'),('owner','notice')]:
                    status,payload=query(assistant,'primary',role,ask)
                    self.assertEqual(status,200)
                    self.assertEqual(json.loads(payload)['kind'],kind)
                    self.assertEqual(json.loads(payload)['model'],'')
                    if role=='viewer':provider.assert_not_called()
                    if role=='owner':
                        self.assertEqual(json.loads(payload)['modelStatus']['access']['used'],provider.call_count)
                    else:self.assertNotIn('modelStatus',json.loads(payload))
                self.assertEqual(provider.call_count,2)
            capped=json.loads(query(assistant,'primary','owner')[1])
            self.assertFalse(capped['standard'])
            self.assertEqual(capped['access']['used'],2)
            denied=dict(grant,revision=access['access']['revision'],enabled=False,monthlyLimit=0)
            self.assertEqual(query(assistant,'primary','owner',denied)[0],200)
        with patch.object(web.merchant_console,'fetch',return_value=model), \
             patch('shop_assistant.capabilities',return_value={'standard':False,'deep':False}), \
             patch('shop_assistant.call_provider',side_effect=AssertionError('模拟测试不得调用外部模型')):
            self.assertEqual(query('/desk/v1/assistant',self.other,'owner',ask)[0],404)
            for role in ('owner','operator','viewer'):
                status,payload=query(report,'primary',role)
                self.assertEqual(status,200)
                self.assertEqual(len(json.loads(payload)['shops'][0]['cards']),16)
                status,payload=query('/desk/v1/assistant','primary',role,ask)
                self.assertEqual(status,200)
                answer=json.loads(payload)
                self.assertEqual(answer['provider'],'local')
                self.assertEqual(answer['sources'][0]['scene'],13)
        self.assertEqual(query('/accounts/data','','')[0],403)
        overview=query('/accounts/overview?day=2026-12-11',self.other,'owner')
        self.assertEqual(json.loads(overview[1])['shops'],[])
        root='/shop/'+self.original
        for path in ('/desk/costs','/desk/costtemplate'):
            self.assertEqual(query(root+path,self.other,'owner')[0],404)
        self.assertEqual(query(root+'/desk/costs',self.other,'owner',{})[0],404)
        for path in ('/desk/summary','/desk/items','/desk/finance','/checks','/checks/data','/profit','/','/today/data','/status'):
            self.assertEqual(query(root+path,self.other,'owner')[0],404)
        for path in ('/accounts/add','/accounts/remove'):
            self.assertEqual(query(path,self.other,'owner',{'id':self.original})[0],404)
            self.assertEqual(query(path,'primary','operator',{})[0],403)
        for role in ('operator','viewer'):
            self.assertEqual(query(root+'/desk/export','primary',role)[0],403)
            self.assertEqual(query(root+'/desk/costs','primary',role)[0],403)
            self.assertEqual(query(root+'/desk/costtemplate','primary',role)[0],403)
            self.assertEqual(query(root+'/desk/costs','primary',role,{'action':'commit'})[0],403)
            self.assertEqual(query(root+'/desk/purpose','primary',role,{})[0],403)
            self.assertEqual(query('/accounts/manage','primary',role)[0],403)
            self.assertEqual(query(root+'/profit/save','primary',role,{})[0],403)
            self.assertEqual(json.loads(query('/accounts/data','primary',role)[1])[0]['id'],self.original)
        self.assertEqual(query(root+'/sync/full','primary','viewer',{})[0],403)
        self.assertTrue(accounts.belongs(self.original,'primary'))
        # The registration lock and one-per-workspace rule must not reject a
        # second merchant or allow them to reach the first merchant's window.
        with patch.object(accounts,'start_task') as jobs:
            first,one=query('/accounts/add','primary','owner',{})
            second,two=query('/accounts/add',self.other,'owner',{})
            self.assertEqual((first,second),(202,202))
            self.assertEqual(query('/accounts/add',self.other,'owner',{})[0],400)
            self.assertEqual(jobs.call_count,2)
            a,b=(json.loads(x)['id'] for x in (one,two))
            self.assertNotEqual(accounts.get(a)['chrome'],accounts.get(b)['chrome'])
            self.assertFalse(accounts.belongs(a,self.other,True))
            self.assertFalse(accounts.belongs(b,'primary',True))


class Teams(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.m=Members(Path(temp.name)/'test.db')
        self.secret=secrets.token_urlsafe(24)
        self.name='原始账号'
    def signup(self,role,user,by=PRIMARY):
        token=self.m.invite(by,role)
        self.assertEqual(self.m.preview(token),role)
        return self.m.enroll(token,user,self.secret,self.name,expected_role=role)

    def test_owner_and_staff_isolation(self):
        merchant=self.signup('owner','花店主')
        staff=self.signup('operator','运营一',merchant)
        viewer=self.signup('viewer','只读一')
        self.assertEqual(merchant['workspace'],staff['workspace'])
        self.assertEqual(viewer['workspace'],'primary')
        self.assertNotEqual(merchant['workspace'],'primary')
        self.assertEqual([r['id'] for r in self.m.roster(merchant)['members']],[staff['id']])
        self.assertEqual({r['id'] for r in self.m.roster(PRIMARY)['members']},{merchant['id'],viewer['id']})
        with self.assertRaises(PermissionError):self.m.invite(merchant,'owner')
        with self.assertRaises(PermissionError):self.m.invite(viewer,'operator')
        with self.assertRaises(PermissionError):self.m.roster(staff)
        with self.assertRaises(ValueError):self.m.disable(merchant,viewer['id'])
        self.assertEqual(self.m.authenticate('运营一',self.secret),staff)
        self.m.disable(PRIMARY,merchant['id'])
        self.assertIsNone(self.m.actor(staff['id']))
        self.assertIsNone(self.m.actor(merchant['id']))
        self.assertEqual(self.m.actor(viewer['id']),viewer)

    def test_single_use_expiry_and_cancellation(self):
        invite=self.m.invite(PRIMARY,'operator')
        with self.assertRaises(ValueError):self.m.enroll(invite,self.name,self.secret,self.name,expected_role='operator')
        self.m.enroll(invite,'运营甲',self.secret,self.name,expected_role='operator')
        with self.assertRaises(ValueError):self.m.enroll(invite,'运营乙',self.secret,self.name,expected_role='operator')
        invite=self.m.invite(PRIMARY,'viewer')
        with patch('members.time.time',return_value=time.time()+86401):
            with self.assertRaises(ValueError):self.m.enroll(invite,'运营丙',self.secret,self.name,expected_role='viewer')
        self.m.revoke(PRIMARY,self.m.roster(PRIMARY)['pending'][0]['id'])
        with self.assertRaises(ValueError):self.m.enroll(invite,'运营丁',self.secret,self.name,expected_role='viewer')

    def test_wrong_or_unconfirmed_invitation_keeps_account_unregistered(self):
        invite=self.m.invite(PRIMARY,'viewer')
        for kind in (None,'owner','operator'):
            with self.assertRaises(ValueError):
                self.m.enroll(invite,'新商家',self.secret,self.name,expected_role=kind)
        self.assertEqual(self.m.preview(invite),'viewer')
        self.assertEqual(self.m.roster(PRIMARY)['members'],[])

    def test_preview_is_not_registration_and_rechecks_revocation(self):
        invite=self.m.invite(PRIMARY,'owner')
        self.assertEqual(self.m.preview(invite),'owner')
        item=self.m.roster(PRIMARY)['pending'][0]
        self.m.revoke(PRIMARY,item['id'])
        with self.assertRaises(ValueError):self.m.preview(invite)
        with self.assertRaises(ValueError):
            self.m.enroll(invite,'新商家',self.secret,self.name,expected_role='owner')

    def test_primary_can_never_be_claimed_by_merchant_invite(self):
        token=self.m.invite(PRIMARY,'owner')
        with self.m.db(True) as c:c.execute("UPDATE invitations SET workspace='primary'")
        with self.assertRaises(ValueError):self.m.preview(token)
        with self.assertRaises(ValueError):
            self.m.enroll(token,'新商家',self.secret,self.name,expected_role='owner')

    def test_moved_issuer_cannot_grant_old_workspace(self):
        merchant=self.signup('owner','商家甲')
        invite=self.m.invite(merchant,'viewer')
        with self.m.db(True) as c:c.execute("UPDATE members SET workspace=? WHERE id=?",('b'*32,merchant['id']))
        with self.assertRaises(ValueError):self.m.preview(invite)
