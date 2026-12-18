"""First-party sign-in for the test dashboard. Only Nginx talks to /check."""
from collections import deque
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs
from http.client import HTTPConnection, HTTPException
from contextlib import closing
if __package__:
    from .admin_password import read_admin, verify_admin
    from .http_limits import BoundedHTTPServer, read_body, BodyError
    from .members import Members, PRIMARY, canonical, digest
else:
    from admin_password import read_admin, verify_admin
    from http_limits import BoundedHTTPServer, read_body, BodyError
    from members import Members, PRIMARY, canonical, digest

ROOT=Path(__file__).resolve().parent
ORIGIN=os.environ.get('PDD_WEB_ORIGIN','https://pdd.aitianhui.cn')
TTL=12*3600
COOKIE='__Host-pdd_session'
MAX_SESSIONS=4096
MAX_PER_ACCOUNT=32
ACCOUNT_WINDOW=60
ACCOUNT_ATTEMPTS=10
MAX_ACCOUNTS=2048
sessions={}
pending_sessions=0
attempts={}
lock=threading.Lock()
work_slots=threading.BoundedSemaphore(2)
login_queue=threading.BoundedSemaphore(6)

def binding_allowed(actor,key):
    if actor['role']!='owner' or not re.fullmatch('[0-9a-f]{32}',key):return False
    try:
        token=(Path(os.environ['CREDENTIALS_DIRECTORY'])/'pdd-binding').read_bytes()
        if not re.fullmatch(rb'[a-f0-9]{64}\n?',token):return False
        headers={'X-Pdd-Workspace':actor['workspace'],'X-Pdd-Role':actor['role'],
                 'X-Pdd-Job-Token':token.strip().decode('ascii')}
        with closing(HTTPConnection('127.0.0.1',18767,timeout=3)) as client:
            client.request('GET','/_binding/'+key,headers=headers)
            return client.getresponse().status==204
    except (KeyError,OSError,HTTPException,ValueError):return False

def admin_record():
    return read_admin(Path(os.environ['CREDENTIALS_DIRECTORY'])/'users')

def admin_identity():
    account,hashed=admin_record()
    return PRIMARY.copy(),digest(account+':'+hashed)

def authenticate(members,user,password):
    if '\0' in user+password:return None
    account,hashed=admin_record()
    if canonical(user)!=canonical(account):
        return members.verify(user,password)
    if (verify_admin(password,hashed) and hmac.compare_digest(user.encode(),account.encode())
            and admin_record()==(account,hashed)):
        return PRIMARY.copy(),digest(account+':'+hashed)

def admit_account(user):
    """Limit a normalized account across clients, including unknown users."""
    key=digest(canonical(user))
    with lock:
        now=time.monotonic()
        if key not in attempts and len(attempts)>=MAX_ACCOUNTS:
            for old in [k for k,q in attempts.items() if q[-1]<=now-ACCOUNT_WINDOW]:
                del attempts[old]
            if len(attempts)>=MAX_ACCOUNTS:return False
        q=attempts.setdefault(key,deque())
        while q and q[0]<=now-ACCOUNT_WINDOW:q.popleft()
        if len(q)>=ACCOUNT_ATTEMPTS:return False
        q.append(now)
        return True

def reserve_session():
    """Check capacity before consuming a single-use invitation."""
    global pending_sessions
    with lock:
        now=time.monotonic()
        for old in [k for k,v in sessions.items() if v[1]<=now]:del sessions[old]
        if len(sessions)+pending_sessions>=MAX_SESSIONS:return False
        pending_sessions+=1
        return True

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
        key=digest(self.token())
        with lock:identity,expiry=sessions.get(key,(None,0))
        if not identity:return None
        actor,_=identity
        if expiry>time.monotonic():
            current=(admin_identity() if actor['id']==PRIMARY['id']
                     else self.server.members.identity(actor['id']))
            if current==identity:return current[0]
        with lock:sessions.pop(key,None)
        return None

    def start_session(self,identity):
        token=secrets.token_urlsafe(32)
        previous=digest(self.token())
        with lock:
            sessions.pop(previous,None)
            # Dict insertion order is the session creation order. Only this
            # account can displace its own oldest device when it signs in.
            uid=identity[0]['id']
            own=[key for key,(record,_) in sessions.items() if record[0]['id']==uid]
            if len(own)>=MAX_PER_ACCOUNT:
                for key in own[:len(own)-MAX_PER_ACCOUNT+1]:del sessions[key]
            sessions[digest(token)]=(identity,time.monotonic()+TTL)
        return {'Set-Cookie':f'{COOKIE}={token}; Path=/; Max-Age={TTL}; HttpOnly; Secure; SameSite=Lax'}

    def do_GET(self):
        try:return self.get_page()
        except (sqlite3.Error,OSError):
            return self.reply(503,{'error':'身份服务暂不可用'})

    def get_page(self):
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
        try:return self.post_form()
        except BodyError as exc:return self.reply(exc.status,{'error':str(exc)})
        except (sqlite3.Error,OSError):
            return self.reply(503,{'error':'身份服务暂不可用'})

    def post_form(self):
        if self.headers.get('Origin')!=ORIGIN:return self.reply(403,{})
        if self.path=='/logout':
            read_body(self,4096,allow_empty=True)
            with lock:sessions.pop(digest(self.token()),None)
            return self.reply(303,Location='/login',**{'Set-Cookie':f'{COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax'})
        if self.path not in ('/login','/join','/team/api'):return self.reply(404)
        data=read_body(self,4096)
        try:
            form={k:v[0] for k,v in parse_qs(data.decode(),max_num_fields=5).items()}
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
        user,password=form.get('username',''),form.get('password','')
        if not admit_account(user):
            return self.reply(429,{'error':'尝试次数过多，请稍后重试'},**{'Retry-After':str(ACCOUNT_WINDOW)})
        # Retain the short queue for normal bursts, without allowing all
        # HTTP workers to block on password hashing.
        if not login_queue.acquire(blocking=False):
            return self.reply(429,{'error':'请求过多，请稍后重试'},**{'Retry-After':'1'})
        try:
            if work_slots.acquire(timeout=1):
                try:result=self.login_or_join(members,form,user,password)
                finally:work_slots.release()
            else:
                result=429,{'error':'请求过多，请稍后重试'},{'Retry-After':'1'}
        finally:login_queue.release()
        # Do not hold a password worker while writing to a slow client.
        status,body,headers=result
        return self.reply(status,body,**headers)

    def login_or_join(self,members,form,user,password):
        global pending_sessions
        if not reserve_session():return 503,{'error':'登录会话已满，请稍后重试'},{}
        try:
            if self.path=='/join':
                try:
                    identity=members.enroll(form.get('invitation',''),user,password,admin_record()[0],
                                            expected_role=form.get('role'),with_identity=True)
                except ValueError as exc:return 400,{'error':str(exc)},{}
                return 201,{'ok':True},self.start_session(identity)
            try:identity=authenticate(members,user,password) if user and password else None
            except ValueError:identity=None
            if not identity:
                page=(ROOT/'login.html').read_text(encoding='utf-8-sig')
                return 401,page.replace('<!--ERROR-->','账号或密码有误，或账号已停用。'),{}
            return 303,'',dict(Location='/',**self.start_session(identity))
        finally:
            with lock:pending_sessions-=1

if __name__=='__main__':
    with BoundedHTTPServer(('127.0.0.1',18768),Handler) as server:
        server.members=Members(Path(os.environ['STATE_DIRECTORY'])/'members.db')
        server.serve_until_stopped()
