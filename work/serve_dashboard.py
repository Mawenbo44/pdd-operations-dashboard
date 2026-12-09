import datetime as dt
import json
from html import escape
import os
import account_manager
import profit_store
import today_profit
from decimal import InvalidOperation
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / 'outputs/live-cockpit.html'
COPY = REPORT
PORT=int(os.environ.get('PDD_ACCOUNT_PORT','18764'))
PRIMARY=not os.getenv('PDD_ACCOUNT_DIR')
if not PRIMARY:
    REPORT=COPY=Path(os.environ['PDD_ACCOUNT_DIR'])/'dashboard.html'
HOST=f'127.0.0.1:{PORT}'
LOCK = threading.Lock()
state = {'busy': False, 'message': '', 'revision': 0}

def update(**values):
    with LOCK:
        state.update(values)

def sync(full,only_today=False):
    started=time.monotonic()
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    yesterday = today - dt.timedelta(days=1)
    stages = [
        ('日交易、商品/SKU、推广', ['details','--shop','新店铺','--start',str(yesterday),'--end',str(today)]),
        ('全量订单商品及售后报表', ['profit-refresh']) if full else ('近期订单及售后变动', ['quick-sync']),
        ('生成看板', ['report'])]
    if only_today: stages=[('今日订单、退款及推广', ['today-sync'])]
    failed = []
    try:
        for label,args in stages:
            update(message='正在同步：'+label)
            try:
                subprocess.run([sys.executable,'-X','utf8',str(ROOT/'outputs/pdd-local.py'),*args], cwd=ROOT,check=True,timeout=900)
            except (subprocess.SubprocessError,OSError):
                failed.append(label)
        if not only_today and '生成看板' not in failed and COPY!=REPORT:
            temp=COPY.with_suffix('.sync.tmp')
            temp.write_bytes(REPORT.read_bytes())
            temp.replace(COPY)
        message='同步完成' if not failed else '以下步骤未完成：'+'、'.join(failed)+'。请检查专用浏览器的登录状态。'
    except Exception:
        message='更新看板文件失败，请重试。'
    finally:
        with LOCK:
            state.update(busy=False,message=message+'（'+str(round(time.monotonic()-started))+' 秒）',revision=state['revision']+1)

def account_page(name):
    template=(ROOT/'work'/f'{name}.html').read_text(encoding='utf-8-sig')
    label=escape(os.getenv('PDD_ACCOUNT_LABEL','新店铺'))
    return template.replace('<h1>','<h1>'+label+' · ',1).encode()

class Handler(BaseHTTPRequestHandler):
    def reply(self,code,body,kind):
        self.send_response(code)
        self.send_header('Content-Type',kind)
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.headers.get('Host')!=HOST: return self.send_error(403)
        if self.path=='/account-id':return self.reply(200,os.environ.get('PDD_ACCOUNT_ID','main').encode(),'text/plain')
        if self.path=='/accounts' and PRIMARY:return self.reply(200,(ROOT/'work/accounts.html').read_bytes(),'text/html; charset=utf-8')
        if self.path=='/accounts/data' and PRIMARY:return self.reply(200,json.dumps(account_manager.listing()).encode(),'application/json')
        if self.path=='/' and PRIMARY and not COPY.exists():
            self.send_response(303);self.send_header('Location','/accounts');self.end_headers();return
        if self.path=='/': return self.reply(200,COPY.read_bytes(),'text/html; charset=utf-8')
        if self.path=='/today': return self.reply(200,account_page('today'),'text/html; charset=utf-8')
        if self.path=='/today/data': return self.reply(200,json.dumps(today_profit.snapshot()).encode(),'application/json')
        if self.path=='/profit': return self.reply(200,account_page('profit'),'text/html; charset=utf-8')
        if self.path=='/profit/data': return self.reply(200,json.dumps(profit_store.data(),ensure_ascii=False).encode(),'application/json; charset=utf-8')
        if self.path=='/status':
            with LOCK: body=json.dumps(state).encode()
            return self.reply(200,body,'application/json')
        self.send_error(404)
    def do_POST(self):
        if self.path not in ('/sync','/sync/full','/sync/today','/profit/save','/accounts/add','/accounts/open') or self.headers.get('Host')!=HOST or self.headers.get('Origin')!='http://'+HOST or self.headers.get('X-Dashboard')!='sync':
            return self.send_error(403)
        if self.path.startswith('/accounts/'):
            if not PRIMARY:return self.send_error(403)
            try:
                n=int(self.headers.get('Content-Length','0'))
                if not 0<n<2048:raise ValueError('请求大小无效')
                body=json.loads(self.rfile.read(n))
                result={'url':account_manager.open_account(body.get('id'))} if self.path.endswith('/open') else {'id':account_manager.add(body.get('label'),body.get('id'))}
                return self.reply(200,json.dumps(result).encode(),'application/json')
            except (ValueError,TypeError,AttributeError) as e:return self.reply(400,json.dumps({'error':str(e)}).encode(),'application/json')
        if self.path=='/profit/save':
            try:
                n=int(self.headers.get('Content-Length','0'))
                if not 0<n<8192: raise ValueError('输入过长')
                profit_store.save(json.loads(self.rfile.read(n)))
                return self.reply(200,b'{}','application/json')
            except (ValueError,KeyError,TypeError,InvalidOperation) as e:
                msg=str(e) if isinstance(e,ValueError) else '请填写完整有效的金额、日期和数量'
                return self.reply(400,json.dumps({'error':msg}).encode(),'application/json')
        with LOCK:
            if not state['busy']:
                state.update(busy=True,message='正在连接店铺')
                threading.Thread(target=sync,args=(self.path=='/sync/full',self.path=='/sync/today'),daemon=True).start()
        self.reply(202,b'{}','application/json')

if __name__=='__main__':
    if PRIMARY:account_manager.init()
    ThreadingHTTPServer(('127.0.0.1',PORT),Handler).serve_forever()
