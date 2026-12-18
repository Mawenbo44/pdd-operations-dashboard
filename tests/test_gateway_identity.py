"""End-to-end loopback checks with fresh, temporary service identities."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from deploy import gateway_credentials as config
from deploy.login import auth
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'work'))
import daily_sync
import gateway_identity as identity
import native_web as web
import serve_dashboard as dashboard
import web_binding


class GatewayTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.keys=self.root/'keys'
        config.generate(self.keys)
        self.shop='a'*32
        self.other='b'*32
        self.enterContext(patch.dict(os.environ,CREDENTIALS_DIRECTORY=str(self.keys),
                                     PDD_MANAGED_DESKTOP='1'))
        self.enterContext(patch.object(web.accounts,'BASE',self.root))
        self.enterContext(patch.object(web.accounts,'MAINTENANCE',self.root/'gate'))
        self.hdr={'X-Pdd-Gateway':'public','X-Pdd-Proxy-Token':identity.credential('proxy'),
                  'X-Pdd-Workspace':'primary','X-Pdd-Role':'owner','Origin':web.ORIGIN,'X-Dashboard':'sync'}
        self.addr=self.serve(web.Gateway)
        self.url='/shop/'+self.shop

    def serve(self,handler):
        class Quiet(handler):
            def log_message(self,*args):pass
        server=web.BoundedHTTPServer(('127.0.0.1',0),Quiet)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever,args=(0.02,),daemon=True).start()
        return server.server_address

    def call(self,path,headers=None,body=None,addr=None):
        with closing(HTTPConnection(*(addr or self.addr),timeout=3)) as c:
            c.request('GET' if body is None else 'POST',path,body,headers or {})
            with c.getresponse() as r:
                self.assertEqual(r.getheader('X-Content-Type-Options'),'nosniff')
                return r.status,r.read()

    def test_credentials_and_unit_scope(self):
        config.check(self.keys,self.keys/config.INCLUDE)
        with self.assertRaises(FileExistsError):config.generate(self.keys)
        (self.keys/config.INCLUDE).write_text('invalid')
        with self.assertRaises(ValueError):config.check(self.keys,self.keys/config.INCLUDE)
        for name,scope in [('native-web',config.NAMES),('web-login',('binding',)),
                           ('operations-daily',('schedule',)),('operations-repair',('schedule',)),
                           ('operations-review',('schedule',))]:
            unit=(ROOT/'deploy/systemd'/f'pdd-{name}.service').read_text()
            for token in config.NAMES:
                self.assertEqual(f'LoadCredential=pdd-{token}:/etc/pdd-gateway/pdd-{token}\n' in unit,
                                 token in scope)

    def test_default_denial_and_anonymous_release_health(self):
        for path in ('/desk','/desk/app.js'):
            self.assertEqual(self.call(path)[0],200)
        for path in ('/me','/accounts/data',self.url+'/desk/summary','/desk/v1/assistant'):
            self.assertEqual(self.call(path)[0],403)
            self.assertEqual(self.call(path,{'X-Pdd-Gateway':'public'})[0],403)
        self.assertEqual(self.call('/me',self.hdr)[0],200)
        for field in ('X-Pdd-Gateway','X-Pdd-Proxy-Token','X-Pdd-Workspace','X-Pdd-Role'):
            self.assertEqual(self.call('/me',{k:v for k,v in self.hdr.items() if k!=field})[0],403)
        for token in ('binding','schedule','worker'):
            self.assertEqual(self.call('/me',{**self.hdr,'X-Pdd-Proxy-Token':identity.credential(token)})[0],403)
        (self.keys/'pdd-proxy').write_text('')
        self.assertEqual(self.call('/me',self.hdr)[0],403)

    def test_binding_owner_only_and_bound_to_workspace(self):
        with patch.object(auth,'HTTPConnection',side_effect=lambda *a,**kw:HTTPConnection(*self.addr,**kw)), \
                patch.object(web.accounts,'belongs',side_effect=lambda k,w,binding=False:w=='primary' and binding):
            actor={'workspace':'primary','role':'owner'}
            self.assertTrue(auth.binding_allowed(actor,self.shop))
            self.assertFalse(auth.binding_allowed(dict(actor,workspace=self.other),self.shop))
            self.assertFalse(auth.binding_allowed(dict(actor,role='operator'),self.shop))
            self.assertEqual(self.call('/_binding/'+self.shop,self.hdr)[0],403)
            self.assertEqual(self.call('/me',{'X-Pdd-Job-Token':identity.credential('binding'),
                'X-Pdd-Role':'owner','X-Pdd-Workspace':'primary'})[0],403)

    def test_checks_revalidate_ownership_before_read(self):
        with patch.object(web.accounts,'belongs',return_value=True), \
                patch.object(web.accounts,'get',return_value=dict(workspace=self.other,status='ready',mall='1')), \
                patch.object(web.collection_report,'report') as read:
            for ep in ('/checks','/checks/data','/desk/summary'):
                self.assertEqual(self.call(self.url+ep,self.hdr)[0],404)
            read.assert_not_called()

    def test_scheduled_and_manual_requests_to_real_shop_handler(self):
        worker=self.serve(dashboard.Handler)
        host='127.0.0.1:'+str(worker[1])
        self.enterContext(patch.dict(os.environ,PDD_ACCOUNT_ID=self.shop,PDD_ACCOUNT_DIR=str(self.root/self.shop)))
        self.enterContext(patch.object(dashboard,'HOST',host))
        self.enterContext(patch.object(dashboard,'PRIMARY',False))
        self.enterContext(patch.dict(dashboard.state,busy=False,ok=True,revision=5))
        self.enterContext(patch.object(dashboard,'persist'))
        self.enterContext(patch.object(web.accounts,'process_mall',return_value=1))
        web.accounts.init()
        with closing(web.accounts.db()) as db,db:
            db.execute("INSERT INTO accounts VALUES(?,'demo',?,19001,'ready','','1','primary')",(self.shop,worker[1]))
        self.enterContext(patch.object(daily_sync,'HTTPConnection',
                                       side_effect=lambda *a,**kw:HTTPConnection(*self.addr,**kw)))
        task=self.enterContext(patch.object(web.accounts,'start_task'))
        self.assertEqual(self.call('/status',addr=worker)[0],403)
        self.assertEqual(self.call('/status',identity.worker_headers(self.other),addr=worker)[0],403)
        self.assertEqual(daily_sync.read_status(self.shop)['revision'],5)
        for i,path in enumerate(('/sync/full','/sync/review','/sync/repair'),1):
            dashboard.state['busy']=False
            self.assertEqual(daily_sync.request(self.shop,path),{})
            self.assertEqual(task.call_count,i)
        for path in ('/sync/today','/sync','/sync/full'):
            dashboard.state['busy']=False
            self.assertEqual(self.call(self.url+path,self.hdr,b'')[0],202)
        dashboard.state['busy']=False
        web_binding.first_sync({'id':self.shop})
        self.assertEqual(task.call_count,7)
        hdr={'X-Pdd-Schedule':'1','X-Pdd-Job-Token':identity.credential('schedule'),
             'X-Dashboard':'sync','Origin':web.ORIGIN}
        for uri,body in [(self.url+'/profit/save',b'{}'),('/accounts/add',b'{}'),
                         (self.url+'/desk/items',None),(self.url+'/sync/today',b''),('/me',None)]:
            self.assertEqual(self.call(uri,hdr,body)[0],403)
        with patch('ops_center.scheduled',return_value=1) as review:
            self.assertEqual(daily_sync.request(self.shop,'/operations/review'),{'updated':1})
            review.assert_called_once_with(self.root,'primary',self.shop)
            self.assertEqual(self.call(self.url+'/operations/review',self.hdr,b'')[0],403)

    def test_managed_primary_only_exposes_deployment_checks(self):
        worker=self.serve(dashboard.Handler)
        self.enterContext(patch.object(dashboard,'HOST','127.0.0.1:'+str(worker[1])))
        self.enterContext(patch.object(dashboard,'PRIMARY',True))
        self.assertEqual(self.call('/account-id',addr=worker),(200,b'main'))
        self.assertEqual(set(json.loads(self.call('/status',addr=worker)[1])),{'busy'})
        self.assertEqual(self.call('/accounts/data',addr=worker)[0],403)
        self.assertEqual(self.call('/sync/full',body=b'',addr=worker)[0],403)

    def test_incomplete_or_conflicting_request_has_no_side_effect(self):
        with patch.object(web.accounts,'add') as add, patch.object(web.accounts,'listing',return_value=[]):
            for extra in ({'Content-Length':'3'},{'Transfer-Encoding':'chunked','Content-Length':'2'}):
                with closing(HTTPConnection(*self.addr,timeout=3)) as client:
                    client.request('POST','/accounts/add',b'{}',{**self.hdr,**extra})
                    client.sock.shutdown(1)
                    with client.getresponse() as response:self.assertEqual(response.status,400)
            self.assertEqual(self.call('/accounts/add',self.hdr,b'x'*2048)[0],413)
            add.assert_not_called()
