"""First-party sign-in for the test dashboard. Only Nginx talks to /check."""
import hmac
import json
import os
import re
import secrets
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs
from urllib.request import urlopen, Request
from members import Members, PRIMARY, canonical

ROOT=Path(__file__).resolve().parent
ORIGIN=os.environ.get('PDD_WEB_ORIGIN','https://pdd.aitianhui.cn')
TTL=12*3600
COOKIE='__Host-pdd_session'
sessions={}
lock=threading.Lock()
work_slots=threading.BoundedSemaphore(2)

def binding_allowed(actor,key):
    if actor['role']!='owner' or not re.fullmatch('[0-9a-f]{32}',key):return False
    request=Request('http://127.0.0.1:18767/_binding/'+key,
                    headers={'X-Pdd-Workspace':actor['workspace'],'X-Pdd-Role':actor['role']})
    try:
        with urlopen(request,timeout=3) as res:return res.status==204
    except OSError:return False

def admin_record():
    return (Path(os.environ['CREDENTIALS_DIRECTORY'])/'users').read_text().strip().split(':',1)

def authenticate(members,user,password):
    account,hashed=admin_record()
    if canonical(user)!=canonical(account):
        return members.authenticate(user,password)
    import crypt
    if (hmac.compare_digest(crypt.crypt(password,hashed) or '',hashed)
            and hmac.compare_digest(user.encode(),account.encode())):
        return PRIMARY.copy()

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        # Nginx provides access metrics. Never log identifiers or request targets here.
        pass

    def reply(self,status,body='',**headers):
        kind='text/html'
        if isinstance(body,dict):
            kind='application/json'
            body=json.dumps(body,ensure_ascii=False)
        data=body.encode()
        self.send_response(status)
        for key,value in headers.items():self.send_header(key,value)
        self.send_header('Content-Type',kind+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Referrer-Policy','same-origin')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def token(self):
        jar=SimpleCookie()
        try:
            jar.load(self.headers.get('Cookie',''))
            return jar[COOKIE].value
        except (ValueError,KeyError,CookieError):return ''

    def actor(self):
        with lock:uid,expiry=sessions.get(self.token(),(None,0))
        return self.server.members.actor(uid) if expiry>time.monotonic() else None

    def start_session(self,actor):
        token=secrets.token_urlsafe(32)
        now=time.monotonic()
        with lock:
            for old in [k for k,v in sessions.items() if v[1]<=now]:del sessions[old]
            sessions.pop(self.token(),None)
            sessions[token]=(actor['id'],now+TTL)
        return {'Set-Cookie':f'{COOKIE}={token}; Path=/; Max-Age={TTL}; HttpOnly; Secure; SameSite=Lax'}

    def do_GET(self):
        path=self.path.split('?',1)[0]
        actor=self.actor()
        if path=='/check':
            if not actor:return self.reply(401)
            key=self.headers.get('X-Pdd-Bind')
            if key is not None and not binding_allowed(actor,key):return self.reply(403)
            return self.reply(204,**{'X-Pdd-Workspace':actor['workspace'],'X-Pdd-Role':actor['role']})
        if path in ('/team','/team/api'):
            if not actor:return self.reply(303,Location='/login') if path=='/team' else self.reply(401,{})
            if actor['role']!='owner':return self.reply(403,{})
            if path=='/team/api':return self.reply(200,self.server.members.roster(actor))
            return self.reply(200,(ROOT/'team.html').read_text(encoding='utf-8-sig'))
        if path not in ('/login','/join'):return self.reply(404)
        if actor and path=='/login':return self.reply(303,Location='/')
        page=(ROOT/'login.html').read_text(encoding='utf-8-sig')
        self.reply(200,page)

    def do_POST(self):
        if self.headers.get('Origin')!=ORIGIN:return self.reply(403,{})
        if self.path=='/logout':
            with lock:sessions.pop(self.token(),None)
            return self.reply(303,Location='/login',**{'Set-Cookie':f'{COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax'})
        if self.path not in ('/login','/join','/team/api'):return self.reply(404)
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=4096:return self.reply(413,{'error':'请求长度无效'})
            form={k:v[0] for k,v in parse_qs(self.rfile.read(n).decode(),max_num_fields=5).items()}
        except (ValueError,UnicodeError):return self.reply(400,{'error':'请检查表单'})
        members=self.server.members
        if self.path=='/team/api':
            actor=self.actor()
            if not actor or actor['role']!='owner':return self.reply(403,{'error':'请使用管理员账号登录'})
            try:
                op=form.get('op')
                if op in ('invite_merchant','invite_staff'):
                    if op=='invite_merchant':
                        role='owner'
                    else:
                        role=form.get('role')
                        if role not in ('viewer','operator') or form.get('share')!='all_shops':
                            raise ValueError('请确认团队成员可以查看和导出本空间全部店铺数据')
                    token=members.invite(actor,role)
                    return self.reply(201,{'link':ORIGIN+'/join#'+token,'role':role})
                if op=='invite':raise ValueError('邀请方式已更新，请刷新页面后选择邀请类型')
                if op=='revoke':members.revoke(actor,form.get('id'))
                elif op=='disable':members.disable(actor,form.get('id'))
                else:return self.reply(400,{'error':'操作无效'})
                return self.reply(200,{'ok':True})
            except (ValueError,PermissionError) as exc:return self.reply(400,{'error':str(exc)})
        if self.path=='/join' and form.get('op')=='preview':
            try:return self.reply(200,{'role':members.preview(form.get('invitation','')),'switchAccount':self.actor() is not None})
            except ValueError as exc:return self.reply(400,{'error':str(exc)})
        if not work_slots.acquire(timeout=1):return self.reply(429,{'error':'请求过多，请稍后重试'})
        try:
            user,password=form.get('username',''),form.get('password','')
            if self.path=='/join':
                try:
                    actor=members.enroll(form.get('invitation',''),user,password,admin_record()[0],
                                         expected_role=form.get('role'))
                except ValueError as exc:return self.reply(400,{'error':str(exc)})
                return self.reply(201,{'ok':True},**self.start_session(actor))
            try:actor=authenticate(members,user,password) if user and password else None
            except (UnicodeError,ValueError):actor=None
            if not actor:
                page=(ROOT/'login.html').read_text(encoding='utf-8-sig')
                return self.reply(401,page.replace('<!--ERROR-->','账号或密码有误，或账号已停用。'))
            self.reply(303,Location='/',**self.start_session(actor))
        finally:work_slots.release()

if __name__=='__main__':
    server=ThreadingHTTPServer(('127.0.0.1',18768),Handler)
    server.members=Members(Path(os.environ['STATE_DIRECTORY'])/'members.db')
    server.serve_forever()
