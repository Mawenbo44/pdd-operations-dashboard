"""Authenticated public traffic reaches this loopback gateway through Nginx."""
import datetime
import gzip
import hashlib
import threading
import weakref
from functools import lru_cache
import html
import http.client
import json
import os
import re
from http.server import BaseHTTPRequestHandler
from http_limits import BoundedHTTPServer, BodyError, read_body, read_json
import gateway_identity
from pathlib import Path
from urllib.parse import urlsplit

import account_manager as accounts
import web_binding
import profit_store
from contextlib import closing
import business_ledger
import collection_report
import merchant_console
from reconciliation_rules import display_day
import sqlite3
from urllib.parse import parse_qs

ORIGIN = os.environ.get("PDD_WEB_ORIGIN", "https://pdd.aitianhui.cn")
READ = {"/", "/profit", "/profit/data", "/today", "/today/data", "/status"}
WRITE = {"/sync", "/sync/today", "/sync/full", "/sync/repair", "/profit/save"}


def protect_shop_page(source):
    """Retire sensitive single-shop views on account change and bfcache restore."""
    guard = """<script>
    (() => {
      function retire() {
        document.documentElement.replaceChildren();
        location.replace('/desk');
      }
      addEventListener('storage', e => { if (e.key === 'desk-account-changed') retire() });
      try{new BroadcastChannel('desk-account-changed').onmessage=()=>retire()}catch{}
      addEventListener('pageshow', e => { if (e.persisted) retire() });
    })();
    </script>"""
    # All authenticated shop templates have a title before their inline business data.
    return source.replace('</title>', '</title>' + guard, 1)


def web_html(source, prefix, port, role='viewer'):
    # Business data is JSON and may contain strings resembling links.
    parts = re.split(r'(<script id="data" type="application/json">.*?</script>)', source, flags=re.S)
    for i in range(0, len(parts), 2):
        s = parts[i].replace("http://127.0.0.1:18764/accounts", "/accounts")
        s = s.replace("http://127.0.0.1:" + str(port) + "/", "/")
        s = s.replace("const live='http://127.0.0.1:" + str(port) + "'", "const live=location.origin")
        def scoped(m):
            path = m.group(2)
            if path not in READ | WRITE:
                return m.group(0)
            return m.group(1) + prefix + path + m.group(1)
        parts[i] = re.sub(r"""(['"])(/[^'"\s<>]*)\1""", scoped, s).replace("已保存到本机数据库", "已保存")
    navigation = '<nav aria-label="店铺导航" style="padding:8px 4%;text-align:right;background:#050e1c;border-bottom:1px solid #24415a"><a href="/accounts" style="color:#79f6dc;font:600 15px/2 system-ui">退出当前店铺</a></nav>'
    if role=='owner':
        navigation = navigation.replace('<nav ', '<nav data-cost-owner ', 1)
    parts[0] = re.sub(r"<body\b[^>]*>", lambda m: m.group() + navigation, parts[0], count=1, flags=re.I)
    if navigation not in parts[0]:
        parts[0], count = re.subn(r"(<(?:main|header|h1|div)\b)", lambda m: navigation + m.group(), parts[0], count=1, flags=re.I)
        if not count:
            parts[0] += navigation
    return protect_shop_page("".join(parts))


def hosted_costs(body,key,role):
    # The hosted /profit/save endpoint only accepts fees. Keep the legacy controls
    # in the DOM for the local dashboard's scripts, and show the shop-scoped editor.
    links=('<div class="actions"><a href="/desk?page=costs&amp;shop='+key+'">按商品录入成本</a>'
           '<a href="/desk?page=costs&amp;tab=upload&amp;shop='+key+'">Excel 导入导出</a></div>'
           if role=='owner' else '<p>请联系管理员维护成本。</p>')
    return body.replace('<div id="localCostEditor">',links+'<div id="localCostEditor" hidden>',1)


def entry():
    return Path(__file__).with_name("bind_accounts.html").read_text(encoding="utf-8-sig")


def empty_dashboard():
    data = {k: [] for k in ("shops","daily","orders","promotion","quick","runs","goods","skus","today_orders")}
    data.update(snapshot_times={}, generated_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    template = Path(__file__).with_name("dashboard_details.html").read_text(encoding="utf8")
    template = template.replace("添加新账号", "添加店铺").replace("const live='http://127.0.0.1:18764'", "const live=location.origin")
    template = template.replace("if(location.origin===live){", "if(!DATA.shops.length){syncButton.hidden=true;$('sync-full').hidden=true;syncStatus.textContent='云端尚无店铺数据';}else if(location.origin===live){")
    template = re.sub(r'<a href="http://127.0.0.1:18764/(today|profit)"[^>]*>[^<]*</a>', "", template)
    return template.replace("__DASHBOARD_DATA__", json.dumps(data))


def overview(day,rows=None):
    items=[]
    for row in (accounts.listing() if rows is None else rows):
        if row['status']!='ready' and row.get('mall') in (None,''):
            continue  # an unconfirmed initial scan is not a bound store
        item=dict(id=row['id'],label=row['label'],profit=None,orders=None,income=None,refund=None,
                  spend=None,gaps=['未采集该日数据'],estimated=False,status=row['status'])
        if row['status']!='ready' or not re.fullmatch('[a-f0-9]{32}',row['id']):
            item['gaps']=['店铺正在绑定' if row['status']=='binding' else '店铺未就绪，请核对绑定']
            items.append(item)
            continue
        folder=accounts.BASE/row['id']
        try:
            data=merchant_console.fetch(folder,int(row['mall']),row['label'],'summary')
            summary=next((r for r in data['days'] if r['day']==day),None)
            if summary:
                summary=display_day(summary,data['today'])
                item.update({k:summary.get(k) for k in ('income','cost','refund','spend','orders','fee','other','profit','estimated','gaps','profitConfirmed')})
                if item['profit'] is None and not item['gaps']:
                    item['gaps']=[summary.get('profitPendingReason') or '利润待核']
            item['stamp']=data['stamp']
            state=folder/'sync-status.json'
            if state.exists():
                info=json.loads(state.read_text(encoding='utf8'))
                item['sync']=info.get('message','')
        except (OSError,sqlite3.Error,ValueError,KeyError,TypeError):
            item.update(profit=None,gaps=['店铺数据暂不可用，请核对绑定和同步状态'])
        items.append(item)
    known=[r['profit'] for r in items if type(r['profit']) is int and not r['gaps']]
    complete=bool(items) and len(known)==len(items)
    return dict(day=day,shops=items,total=sum(known) if complete else None,
                coverage=dict(expected=len(items),available=len(known),complete=complete),
                availableSubtotal=sum(known) if known else None,
                profitReferenceOnly=True,profitNote=profit_store.REFERENCE_NOTE,
                estimated=any(r['estimated'] for r in items))


# Concurrent SQLite/Python summaries in one process contend on the GIL.
# Hold the workspace gate only for computation, never during client I/O.
_summary_gates = weakref.WeakValueDictionary()
_summary_guard = threading.Lock()


def summary_gate(workspace):
    with _summary_guard:
        gate = _summary_gates.get(workspace)
        if gate is None:
            gate = threading.Lock()
            _summary_gates[workspace] = gate
        return gate


def report_binding(key,workspace):
    try:row=accounts.get(key)
    except ValueError:return None  # Removed while the report was being prepared.
    if row['workspace']==workspace and row['status']=='ready' and row['mall']:
        return accounts.BASE/key,int(row['mall']),row['label']
    return None


def accepts_gzip(header):
    for item in header.lower().split(','):
        token, _, params = item.partition(';')
        if token.strip() == 'gzip':
            if not params.strip():
                return True
            q = re.fullmatch(r'\s*q\s*=\s*(0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)\s*',params)
            return bool(q and float(q[1]) > 0)
    return False


@lru_cache(maxsize=64)
def static_variant(raw, compress):
    body = gzip.compress(raw, compresslevel=5, mtime=0) if compress else raw
    return body, '"' + hashlib.sha256(body).hexdigest() + '"'


@lru_cache(maxsize=1)
def desk_page():
    """Build the authenticated entry once per server start. No shop data in the cache."""
    root=Path(__file__).parent
    html=(root/'desk.html').read_bytes()
    asset=re.compile(rb'''(?:src|href)=["']/desk/([a-zA-Z0-9_-]+\.(?:js|css))(?=["'])''')
    tags={}
    revision=hashlib.sha256(html)
    for name in sorted(set(asset.findall(html))):
        filename={b'app.js':'desk.js',b'app.css':'desk.css'}.get(name,name.decode('ascii'))
        digest=hashlib.sha256((root/filename).read_bytes()).digest()
        revision.update(digest)
        tags[name]=digest.hex()[:20].encode('ascii')
    version=revision.hexdigest()[:20]
    # Use the same entry URL for preload and execution. Other assets can be
    # revalidated independently when a single stylesheet or script changes.
    tags[b'app.js']=version.encode('ascii')
    return version,asset.sub(lambda m:m[0]+b'?v='+tags[m[1]],html)


class Gateway(BaseHTTPRequestHandler):
    def end_headers(self):
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","same-origin")
        super().end_headers()

    def send(self, status, body, kind="text/html; charset=utf-8"):
        if isinstance(body,str):
            body = body.encode()
        # Revalidate only generic scripts and styles after authorization.
        # Never cache JSON, member identity, exports or any business response.
        path=urlsplit(self.path).path
        static=(status==200 and self.command=='GET' and path.startswith('/desk/')
                and kind.split(';')[0] in ('text/css','application/javascript'))
        summary=(status==200 and self.command=='GET'
                 and re.fullmatch('/shop/[0-9a-f]{32}/desk/summary',path))
        compressed=(static or summary) and len(body)>=1024 and accepts_gzip(self.headers.get('Accept-Encoding',''))
        if static:
            body,tag=static_variant(body,bool(compressed))
            if self.headers.get('If-None-Match')==tag:
                status=304
        elif compressed:
            body=gzip.compress(body,compresslevel=3,mtime=0)
        self.send_response(status)
        if status==200 and self.command=='GET' and (path in ('/accounts/data','/me') or summary):
            self.send_header('X-Desk-Version',desk_page()[0])
            self.send_header('X-Desk-Today',str(datetime.datetime.now(business_ledger.TZ).date()))
        if static or summary:self.send_header('Vary','Accept-Encoding')
        if static:self.send_header('ETag',tag)
        if compressed:self.send_header('Content-Encoding','gzip')
        self.send_header("Content-Type",kind)
        if kind=='application/zip':
            self.send_header("Content-Disposition",'attachment; filename="shop-reports.zip"')
        if kind.endswith('spreadsheetml.sheet'):
            self.send_header("Content-Disposition",'attachment; filename="sku-costs.xlsx"')
        self.send_header("Cache-Control","private, no-cache" if static else "no-store")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        if status==304:return
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass

    def dispatch(self):
        try:
            path = urlsplit(self.path).path
            # The release controller hashes two static assets without business access.
            if (self.command=='GET' and self.path in ('/desk','/desk/app.js')
                    and not any(k.lower().startswith('x-pdd-') for k in self.headers)):
                return Gateway.static_entry(self,path)
            actor = gateway_identity.identity(self.headers,self.command,path)
        except (ValueError,OSError):
            actor = None
        if not actor:
            return self.send_error(403)
        try:
            if self.command=='POST':
                with accounts.writing():
                    return Gateway.route(self,path,*actor)
            return Gateway.route(self,path,*actor)
        except accounts.MaintenanceBusy as exc:
            return self.send(503,json.dumps({'error':str(exc)}),'application/json')
        except BodyError as exc:
            return self.send(exc.status,json.dumps({'error':str(exc)}),'application/json')

    def static_entry(self,path):
        asset,mime={'/desk':('desk.html','text/html'),'/desk/app.css':('desk.css','text/css'),
                    '/desk/app.js':('desk.js','application/javascript')}[path]
        return self.send(200,Path(__file__).with_name(asset).read_bytes(),mime+'; charset=utf-8')

    def route(self,path,source,workspace,role):
        public = source=='public'
        scheduled = source=='schedule'
        if path=='/me' and self.command=='GET':
            return self.send(200,json.dumps(dict(role=role,primary=workspace=='primary',
                today=str(datetime.datetime.now(business_ledger.TZ).date()))),'application/json')
        if path.startswith('/_binding/'):
            key=path.removeprefix('/_binding/')
            if (source=='binding' and self.command=='GET' and role=='owner' and
                    re.fullmatch('[a-f0-9]{32}',key) and accounts.belongs(key,workspace,binding=True)):
                return self.send(204,'')
            return self.send_error(403)
        if role!='owner' and path in ('/accounts/add','/accounts/remove','/accounts/legacy','/accounts/manage'):
            return self.send_error(403)
        if self.command=='GET' and path in ('/desk/desk.webmanifest','/desk/desk-180.png','/desk/desk-192.png','/desk/desk-512.png'):
            mime='image/png' if path.endswith('.png') else 'application/manifest+json; charset=utf-8'
            return self.send(200,Path(__file__).with_name(path.split('/')[-1]).read_bytes(),mime)
        if self.command=='GET' and path in ('/desk/costs.js','/desk/costs.css','/desk/decisions.js','/desk/decisions.css','/desk/assistant.js','/desk/assistant.css',
                                             '/desk/surface.css','/desk/typography.css','/desk/orbit.css','/desk/atmosphere.css',
                                             '/desk/orbit.js','/desk/motion.js','/desk/scene.js',
                                             '/desk/ops.js','/desk/ops.css','/desk/ops_art.js','/desk/ops_art.css',
                                             '/desk/ops_market.js','/desk/ops_market.css','/desk/intel.js','/desk/intel.css',
                                             '/desk/launch.js','/desk/launch.css','/desk/launch_art.js','/desk/launch_art.css'):
            suffix=path.rsplit('.',1)[1]
            return self.send(200,Path(__file__).with_name(path.split('/')[-1]).read_bytes(),
                             ('application/javascript' if suffix=='js' else 'text/css')+'; charset=utf-8')
        if self.command=='GET' and path in ('/','/accounts','/desk','/desk/app.css','/desk/app.js'):
            # The loopback deployment health check still hashes the original
            # HTML via static_entry. Only the authenticated browser gets URLs.
            if path in ('/','/accounts','/desk'):
                return self.send(200,desk_page()[1],'text/html; charset=utf-8')
            return Gateway.static_entry(self,path)
        if self.command=="GET" and path=="/accounts/overview":
            try:
                day=datetime.date.fromisoformat(parse_qs(urlsplit(self.path).query)['day'][0])
            except (ValueError,KeyError):
                return self.send_error(400)
            with summary_gate(workspace):
                rows=accounts.listing(workspace)
                view=overview(str(day),rows)
                if any(r['status']=='ready' and report_binding(r['id'],workspace)!=
                       (accounts.BASE/r['id'],int(r['mall']),r['label']) for r in rows if r.get('mall')):
                    return self.send_error(404)
            return self.send(200,json.dumps(view,allow_nan=False),'application/json')
        if path in ('/desk/v1/launch-photo','/desk/v1/launch-upload'):
            import ops_center,launch_media,ops_publish
            try:
                q=parse_qs(urlsplit(self.path).query,keep_blank_values=True)
                if any(len(v)!=1 for v in q.values()):raise ValueError()
                if self.command=='GET' and path.endswith('/launch-photo'):
                    if set(q)!={'shop','key'} or not re.fullmatch('[0-9a-f]{64}',q['key'][0]):raise ValueError()
                    k=q['shop'][0]
                    scope=ops_center._shop(accounts.BASE,workspace,k)
                    payload=launch_media.library(scope[0],scope[1],q['key'][0])
                    if not payload or scope!=ops_center._shop(accounts.BASE,workspace,k):
                        return self.send_error(404)
                    self.send_response(200)
                    self.send_header('Content-Type',launch_media.kind(payload))
                    self.send_header('Content-Length',str(len(payload)))
                    self.send_header('Cache-Control','private,no-store')
                    self.send_header('Cross-Origin-Resource-Policy','same-origin')
                    self.end_headers()
                    try:self.wfile.write(payload)
                    except (BrokenPipeError,ConnectionResetError):pass
                    return
                if (path.endswith('/launch-upload') and self.command=='POST' and role=='owner'
                        and self.headers.get('Origin')==ORIGIN and self.headers.get('X-Dashboard')=='sync'
                        and self.headers.get('X-Confirm-Upload')=='yes' and self.headers.get_content_type()=='image/jpeg'
                        and set(q)=={'shop','mall','run'}):
                    payload=read_body(self,1048576)
                    if len(payload)<20:return self.send_error(413)
                    link=launch_media.upload(accounts.BASE,workspace,q['shop'][0],q['mall'][0],q['run'][0],payload)
                    return self.send(200,json.dumps(dict(url=link)),'application/json')
                return self.send_error(403)
            except BodyError:raise
            except ops_publish.ImageNotSent:
                return self.send(400,json.dumps(dict(notSent=True,error='本张图片未上传，请核对店铺授权后重试。')),'application/json')
            except (ValueError,TypeError,LookupError):
                return self.send(400,json.dumps(dict(error='请检查素材、店铺授权与平台图片空间。未确认回执前请勿重传。')),'application/json')
            except (sqlite3.Error,OSError):return self.send_error(503)
        if path=='/desk/v1/operations':
            import ops_center
            mime='application/json; charset=utf-8'
            try:
                if self.command=='GET':
                    q=parse_qs(urlsplit(self.path).query,keep_blank_values=True)
                    if set(q)-{'shop','qty','view'} or any(len(v)!=1 for v in q.values()):raise ValueError()
                    result=ops_center.dashboard(accounts.BASE,workspace,q['shop'][0],int(q.get('qty',['1'])[0]),
                                                q.get('view',['all'])[0])
                elif (self.command=='POST' and role!='viewer' and self.headers.get('Origin')==ORIGIN
                      and self.headers.get('X-Dashboard')=='sync' and self.headers.get_content_type()=='application/json'):
                    body=read_json(self,65536)
                    if not isinstance(body,dict):raise ValueError()
                    result=ops_center.perform(accounts.BASE,workspace,role,body)
                else:return self.send_error(403)
                return self.send(200,json.dumps(result,ensure_ascii=False,allow_nan=False),mime)
            except BodyError:raise
            except PermissionError:return self.send_error(403)
            except (KeyError,IndexError,ValueError,TypeError,RecursionError,OverflowError) as exc:
                msg=str(exc) if isinstance(exc,ops_center.Invalid) else '请核对操作参数或稍后重试'
                return self.send(400,json.dumps(dict(error=msg)),mime)
            except LookupError:return self.send_error(404)
            except (sqlite3.Error,OSError):return self.send_error(503)
        if path=='/desk/v1/action':
            if (self.command!='POST' or role=='viewer' or self.headers.get('Origin')!=ORIGIN
                    or self.headers.get('X-Dashboard')!='sync'):
                return self.send_error(403)
            try:
                import decision_book
                body=read_json(self,8192)
                if not isinstance(body,dict):return self.send_error(400)
                key=body.get('shop')
                if (not isinstance(key,str) or not re.fullmatch('[a-f0-9]{32}',key)
                        or not accounts.belongs(key,workspace)):return self.send_error(404)
                if role!='owner' and body.get('op') not in ('plan','review'):return self.send_error(403)
                folder=accounts.BASE/key
                with accounts.account_operation(folder):
                    row=accounts.get(key)
                    if row['workspace']!=workspace or row['status']!='ready':return self.send_error(404)
                    mid=int(row['mall'])
                    if str(mid)!=str(body.get('mall')):return self.send_error(409)
                    result=decision_book.change(folder,mid,body,
                        lambda:merchant_console.fetch(folder,mid,row['label'],'summary'),role)
                return self.send(200,json.dumps(result),'application/json')
            except BodyError:raise
            except (ValueError,TypeError,KeyError,OverflowError,RecursionError) as exc:
                msg=str(exc) if type(exc)==ValueError and str(exc).startswith(('请','前','店铺','尚','输入','数值','当前')) else '请核对表单内容'
                return self.send(400,json.dumps(dict(error=msg)),'application/json')
            except (sqlite3.Error,OSError):return self.send_error(503)
        if path=='/desk/v1/assistant':
            import shop_assistant,assistant_access
            def access():
                return assistant_access.access(accounts.BASE,workspace,role,shop_assistant.capabilities())
            if self.command=='GET':
                return self.send(200,json.dumps(access()[0]),'application/json')
            if self.command!='POST' or self.headers.get('Origin')!=ORIGIN or self.headers.get('X-Dashboard')!='sync':
                return self.send_error(403)
            try:
                body=read_json(self,16384)
                if isinstance(body,dict) and body.get('action')=='access':
                    if role!='owner':return self.send_error(403)
                    try:assistant_access.update(accounts.BASE,workspace,role,body)
                    except assistant_access.Stale:return self.send_error(409)
                    except accounts.MaintenanceBusy:return self.send_error(503)
                    except ValueError:
                        return self.send(400,json.dumps({'error':'请核对在线问答设置和每月请求上限'}),'application/json')
                    return self.send(200,json.dumps(access()[0]),'application/json')
                result=shop_assistant.respond(accounts.BASE,workspace,body,merchant_console.fetch,authorize=access()[1])
                if role=='owner':result['modelStatus']=access()[0]
                return self.send(200,json.dumps(result,ensure_ascii=False,allow_nan=False),'application/json; charset=utf-8')
            except BodyError:raise
            except LookupError:return self.send_error(404)
            except (TypeError,ValueError,RecursionError):
                return self.send(400,json.dumps({'error':'请核对店铺、日期和问题内容（最多 500 字）'}),'application/json')
            except (sqlite3.Error,OSError):return self.send_error(503)
        if self.command=="GET" and path=="/desk/v1/decisions":
            import decisions
            try:
                q=parse_qs(urlsplit(self.path).query,keep_blank_values=True)
                ids=q.pop('shop',[])
                result=decisions.dashboard(accounts.BASE,workspace,ids,decisions.parse_window(q),merchant_console.fetch)
                return self.send(200,json.dumps(result,ensure_ascii=False,allow_nan=False),'application/json; charset=utf-8')
            except LookupError:return self.send_error(404)
            except ValueError:return self.send_error(400)
            except (OSError,sqlite3.Error):return self.send_error(503)
        if self.command=="GET" and path=="/accounts/data":
            rows=accounts.listing(workspace)
            for row in rows:
                if row['status']=='ready' and re.fullmatch('[a-f0-9]{32}',row['id']):
                    folder=accounts.BASE/row['id']
                    try:
                        state=json.loads((folder/'sync-status.json').read_text(encoding='utf8'))
                        if isinstance(state,dict):
                            row['lastRun']=state.get('finished')
                            row['syncBusy']=bool(state.get('busy'))
                    except (ValueError,OSError):pass
                    if row['mall'] and not folder.is_symlink():
                        try:row['reportVersion']=merchant_console.report_version(folder,row['mall'],row['label'])
                        except (ValueError,OSError,TypeError):pass
                    try:
                        with closing(business_ledger.connect(accounts.BASE/row['id'],True)) as db:
                            row['alert']=' '.join(v[0] for v in db.execute(
                                "select msg from source_state where mid=? and status!='ok' order by source='login' desc",(row['mall'],)))
                    except (sqlite3.Error,OSError):
                        row['alert']='等待首次采集核验'
                row["scanOnly"]=workspace!='primary'
                row["window"]=row["status"]=="binding" and (web_binding.SOCKET_DIR/(row["id"]+".sock")).is_socket()
            return self.send(200,json.dumps(rows),"application/json")
        if self.command=="POST" and path in ("/accounts/add","/accounts/remove"):
            if self.headers.get("Origin")!=ORIGIN or self.headers.get("X-Dashboard")!="sync":
                return self.send_error(403)
            try:
                body=read_json(self,2047)
                if not isinstance(body,dict): raise ValueError("请求无效")
                key=body.get("id")
                if key is not None and not re.fullmatch("[0-9a-f]{32}",str(key)): raise ValueError("账号无效")
                if key is not None and (not isinstance(key,str) or not accounts.belongs(key,workspace)):
                    return self.send_error(404)
                if path=="/accounts/remove":
                    if not isinstance(key,str) or not re.fullmatch("[0-9a-f]{32}",key):
                        raise ValueError("账号无效")
                    accounts.remove_account(key,workspace)
                    return self.send(200,"{}","application/json")
                with accounts.LOCK:
                    if any(r["status"]=="binding" for r in accounts.listing(workspace)): raise ValueError("本工作空间的登录窗口正在使用，请稍后重试")
                    key=accounts.add(body.get("label"),key,worker=web_binding.worker,workspace=workspace)
                return self.send(202,json.dumps({"id":key}),"application/json")
            except BodyError:raise
            except (ValueError,TypeError) as err:
                return self.send(400,json.dumps({"error":str(err)}),"application/json")
        if self.command == "GET" and path in ("/accounts/legacy","/accounts/manage"):
            return self.send(200,entry())
        match = re.fullmatch(r"/shop/([a-f0-9]{32})(/.*)",path)
        if not match:
            return self.send_error(404)
        key, endpoint = match.groups()
        post = self.command == "POST"
        if endpoint=='/operations/review':
            if (not post or not scheduled
                or self.headers.get('Origin')!=ORIGIN or self.headers.get('X-Dashboard')!='sync'):
                return self.send_error(403)
            try:
                read_body(self,0,allow_empty=True)
                import ops_center
                count=ops_center.scheduled(accounts.BASE,accounts.get(key)['workspace'],key)
                return self.send(200,json.dumps(dict(updated=count)),'application/json')
            except BodyError:raise
            except (ValueError,LookupError,OSError,sqlite3.Error):return self.send_error(503)
        if not scheduled and not accounts.belongs(key,workspace):
            return self.send_error(404)
        if post and (role=='viewer' or (endpoint=='/profit/save' and role!='owner')):
            return self.send_error(403)
        if endpoint in ('/desk/costs','/desk/costtemplate'):
            if role!='owner':return self.send_error(403)
            if post and (self.headers.get('Origin')!=ORIGIN or self.headers.get('X-Dashboard')!='sync'):
                return self.send_error(403)
            try:
                import cost_book,cost_sheet
                payload=None
                if post:
                    payload=read_json(self,1000000)
                    if not isinstance(payload,dict):raise ValueError('请检查提交内容')
                folder=accounts.BASE/key
                with accounts.account_operation(folder):
                    binding=report_binding(key,workspace)
                    if not binding:return self.send_error(404)
                    mid=binding[1]
                    if endpoint=='/desk/costtemplate':
                        # A posted selection must never be interpreted as a cost edit.
                        result=cost_book.handle(folder,mid)
                    else:
                        if payload and payload.get('op')=='import':
                            payload['rows']=cost_sheet.decode(payload.pop('file',''),mid,with_source=True)
                        result=cost_book.handle(folder,mid,payload)
                # Compress and transfer the snapshot without holding the shop operation lock.
                if endpoint=='/desk/costtemplate':
                    body=cost_sheet.template(result,mid,payload)
                    mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
                else:
                    body=json.dumps(result,ensure_ascii=False,allow_nan=False)
                    mime='application/json'
                if report_binding(key,workspace)!=binding:return self.send_error(404)
                return self.send(200,body,mime)
            except BodyError:raise
            except (ValueError,TypeError,KeyError,OverflowError) as err:
                msg=str(err) if type(err)==ValueError else '请检查成本表、日期与金额'
                return self.send(400,json.dumps({'error':msg}),'application/json')
            except (OSError,sqlite3.Error):
                return self.send(503,'{}','application/json')
        if post and endpoint in ('/desk/care','/desk/purpose'):
            if role!='owner' or self.headers.get("Origin")!=ORIGIN or self.headers.get("X-Dashboard")!="sync":
                return self.send_error(403)
            try:
                import aftercare
                import service_expenses
                body=read_json(self,4096)
                if not isinstance(body,dict):return self.send_error(400)
                with accounts.account_operation(accounts.BASE/key):
                    row=accounts.get(key)
                    if row['status']!='ready' or row['workspace']!=workspace:return self.send_error(404)
                    api=service_expenses if endpoint=='/desk/purpose' else aftercare
                    api.save(accounts.BASE/key,int(row['mall']),body)
                return self.send(200,'{}','application/json')
            except BodyError:raise
            except (ValueError,TypeError) as err:
                return self.send(400,json.dumps({'error':str(err)}),'application/json')
            except (OSError,sqlite3.Error):
                return self.send(503,'{}','application/json')
        if not post and re.fullmatch('/desk/[a-z]+',endpoint):
            if endpoint=='/desk/export' and role!='owner':return self.send_error(403)
            try:
                binding=report_binding(key,workspace)
                if not binding or endpoint=='/desk/decisions':return self.send_error(404)
                if endpoint=='/desk/summary':
                    # An unchanged shop needn't wait for a different shop's ledger.
                    info=merchant_console.cached_summary(*binding)
                    if info is None:
                        with summary_gate(workspace):
                            if report_binding(key,workspace)!=binding:return self.send_error(404)
                            info=merchant_console.fetch(*binding,'summary')
                else:
                    info=merchant_console.fetch(*binding,endpoint.split('/')[-1])
                archive=endpoint=='/desk/export'
                payload=info if archive else json.dumps(info,allow_nan=False,ensure_ascii=False,separators=(',',':'))
                if report_binding(key,workspace)!=binding:return self.send_error(404)
                return self.send(200,payload,'application/zip' if archive else 'application/json; charset=utf-8')
            except (OSError,sqlite3.Error,ValueError,KeyError,TypeError):
                return self.send(503,'{"error":"暂时无法读取数据，请刷新或查看同步情况"}','application/json; charset=utf-8')
        if not post and endpoint in ('/checks','/checks/data'):
            try:
                binding=report_binding(key,workspace)
                if not binding:return self.send_error(404)
                if endpoint=='/checks':
                    return self.send(200,protect_shop_page(Path(__file__).with_name('checks.html').read_text(encoding='utf8')))
                data=collection_report.report(*binding)
                payload=json.dumps(data,allow_nan=False,ensure_ascii=False,separators=(',',':'))
                if report_binding(key,workspace)!=binding:return self.send_error(404)
                return self.send(200,payload,'application/json; charset=utf-8')
            except (OSError,sqlite3.Error,ValueError,KeyError,TypeError):
                return self.send(503,'{}','application/json')
        if endpoint not in (WRITE if post else READ) and not (post and scheduled and endpoint=='/sync/review'):
            return self.send_error(404)
        if post and (self.headers.get("Origin") != ORIGIN or self.headers.get("X-Dashboard") != "sync"):
            return self.send_error(403)
        try:
            if post and endpoint=='/profit/save':
                obj=read_json(self,8191)
                body=json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode('utf8')
                if not isinstance(obj,dict):return self.send_error(400)
                if obj.get('kind')=='cost':
                    return self.send(400,json.dumps({'error':'请到新版财务管理 → 成本管理预览并保存'}),'application/json')
            else:
                body=read_body(self,8192,allow_empty=True) if post else None
            account_url = urlsplit(accounts.open_account(key))
            port = account_url.port
            conn = http.client.HTTPConnection("127.0.0.1",port,timeout=30)
            try:
                headers = {"Origin": f"http://127.0.0.1:{port}", "X-Dashboard":"sync","Content-Type":"application/json"}
                headers.update(gateway_identity.worker_headers(key))
                if public and post and endpoint=='/profit/save':
                    # Membership enforces a single owner per workspace.
                    headers['X-Pdd-Fee-Owner']=workspace
                # The installed 05:00 service sends /sync/full with its job identity.
                # Only that authenticated route selects the private daily worker.
                target='/sync/daily' if scheduled and post and endpoint=='/sync/full' else endpoint
                conn.request(self.command,target,body,headers)
                response = conn.getresponse()
                body = response.read()
                kind = response.getheader("Content-Type","application/octet-stream")
                if kind.startswith("text/html") and response.status == 200:
                    body = web_html(body.decode(),"/shop/"+key,port,role)
                    if endpoint=='/profit':
                        body=hosted_costs(body,key,role)
                self.send(response.status,body,kind)
            finally:
                conn.close()
        except BodyError:raise
        except ValueError:
            self.send_error(400)
        except (OSError,http.client.HTTPException):
            self.send_error(502)
    do_GET = dispatch

    do_POST = dispatch

if __name__ == "__main__":
    # A partial installation must fail before changing any per-shop state.
    keys = {gateway_identity.credential(k) for k in ('proxy','schedule','binding','worker')}
    if len(keys)!=4 or os.environ.get('PDD_MANAGED_DESKTOP')!='1':
        raise SystemExit('需要先安装独立的内部服务凭据和托管网关配置')
    del keys
    accounts.init()
    import desk_preload
    with BoundedHTTPServer(("127.0.0.1",18767),Gateway) as server, desk_preload.running(accounts.BASE):
        server.serve_until_stopped()
