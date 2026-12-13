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

    def test_scope_applies_to_all_business_pages(self):
        class Quiet(web.Gateway):
            def log_message(self,*args):pass
        server=web.ThreadingHTTPServer(('127.0.0.1',0),Quiet)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        def query(path,workspace,role,body=None):
            hdr={'X-Pdd-Gateway':'public','X-Pdd-Workspace':workspace,'X-Pdd-Role':role,
                 'Origin':web.ORIGIN,'X-Dashboard':'sync'}
            with closing(HTTPConnection(*server.server_address,timeout=4)) as conn:
                conn.request('GET' if body is None else 'POST',path,None if body is None else json.dumps(body),hdr)
                r=conn.getresponse()
                return r.status,r.read()
        self.assertEqual(query('/accounts/data',self.other,'owner'),(200,b'[]'))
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
