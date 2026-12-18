import datetime as dt
import json
from html import escape
import os
import account_manager
from business_ledger import CASH_ONLY_EXIT
import job_history
import profit_store
import today_profit
from decimal import InvalidOperation
import signal
import sqlite3
from incremental_profit import write_json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from http_limits import BoundedHTTPServer, BodyError, read_body, read_json
from gateway_identity import allow_dashboard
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
STATUS = REPORT.with_name('sync-status.json')
state = {'busy': False, 'message': '', 'revision': 0, 'ok':None}


def resume():
    # Called only after the listening port is owned by this process.
    if PRIMARY:
        account_manager.init()
        return
    if STATUS.is_file():
        try:
            account_manager.recover_interrupted(STATUS.parent)
            previous=json.loads(STATUS.read_text(encoding='utf8'))
            if isinstance(previous,dict):
                state.update(previous)
        except (OSError,sqlite3.Error,ValueError):
            print('上次同步状态暂不可用，请核对店铺任务',file=sys.stderr)


def persist():
    if not PRIMARY:
        try:
            write_json(STATUS,state)
        except OSError:
            print('同步状态写入失败',file=sys.stderr)

def finish(ok,message,failed=(),*,waiting=False):
    with LOCK:
        state.update(busy=False,ok=ok,message=message,failed=list(failed),waiting=waiting,revision=state['revision']+1,
                     finished=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec='seconds'))
        persist()


def update(**values):
    with LOCK:
        state.update(values)
        persist()

def run_stage(args):
    command=[sys.executable,'-X','utf8',str(ROOT/'outputs/pdd-local.py'),*args]
    if args==['order-discounts']:
        command=[sys.executable,'-B','-X','utf8',str(ROOT/'work/collect_phase.py'),'--discounts-only']
    if args==['review-daily']:
        command=[sys.executable,'-B','-X','utf8',str(ROOT/'work/morning_review.py')]
    if os.name!='posix':
        subprocess.run(command,cwd=ROOT,check=True,timeout=900)
        return
    with subprocess.Popen(command,cwd=ROOT,start_new_session=True) as proc:
        try:code=proc.wait(timeout=900)
        except subprocess.TimeoutExpired:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            proc.wait()
            raise
        if code:raise subprocess.CalledProcessError(code,command)

def sync(full,only_today=False,*,locked=False):
    from contextlib import nullcontext
    try:
        with nullcontext() if locked else account_manager.account_operation(os.getenv('PDD_ACCOUNT_DIR')):
            if not PRIMARY and account_manager.get(os.environ['PDD_ACCOUNT_ID'])['status']!='ready':
                raise ValueError('店铺无法同步，请返回店铺列表')
            sync_stages(full,only_today)
    except ValueError as err:
        finish(False,str(err))
    except Exception:
        finish(False,'无法启动同步，请检查店铺绑定和服务状态')

def plan(today,full,only_today):
    if full=='review':
        return [('昨日交易与流量复查',['review-daily']),('生成看板',['report'])]
    if full=='repair':
        return [('推广、流量和资金补采',['phase-data']),('生成看板',['report'])]
    if only_today:
        return [('今日订单、退款和资金流水',['today-sync']),('生成看板',['report'])]
    stages = [('交易日报、商品和推广',['details','--shop','新店铺','--start',str(today-dt.timedelta(days=1)),
              '--end',str(today),'--backfill-days','89' if full else '0'])]
    if full:
        stages.extend([('官方订单报表',['profit-refresh']),('售后分页核对',['refund-refresh'])])
    stages.append(('订单、售后和资金增量',['quick-sync']))
    if full:stages.append(('推广、流量和资金补采',['phase-data']))
    stages.append(('生成看板',['report']))
    return stages

def needs_trade_refresh(folder,today):
    """Reread yesterday only if the morning job did not produce a usable daily report."""
    if not folder:return False
    yesterday=str(today-dt.timedelta(days=1))
    try:
        from contextlib import closing
        import trade_proof
        mid=int(account_manager.get(Path(folder).name)['mall'])
        path=(Path(folder)/'pdd.db').resolve()
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            row=db.execute("""select status,row_count,datetime(updated_at,'+8 hours')>=datetime(day,'+27 hours') from detail_coverage
                where mall_id=? and day=? and kind='daily'""",(mid,yesterday)).fetchone()
            if not row or row[1]!=1 or not row[2]:return True
            if row[0]=='complete':return False
            return not trade_proof.lookup(db,Path(folder),mid).get(yesterday,{}).get('complete')
    except (ValueError,KeyError,OSError,sqlite3.Error):
        return True


def needs_discount_refresh(folder):
    """Continue only this bound shop's incomplete batch before generating the report."""
    if not folder:return False
    from contextlib import closing
    from business_ledger import connect
    root=Path(folder).resolve()
    if not (root/'collection.db').is_file():return False
    account=account_manager.get(root.name)
    if account['status']!='ready' or (account_manager.BASE/account['id']).resolve()!=root:
        raise ValueError('订单优惠补采店铺不符')
    with closing(connect(root,True)) as db:
        if not profit_store.has_table(db,'source_state'):return False
        return bool(db.execute("""select 1 from source_state where mid=?
            and source='order_discounts' and status='more'""",(int(account['mall']),)).fetchone())


def needs_order_refresh(folder,today):
    """A repair should recover a missing export, but never repeat a verified one."""
    if not folder:return False
    from contextlib import closing
    import business_ledger as ledger
    root=Path(folder).resolve()
    account=account_manager.get(root.name)
    if account['status']!='ready' or (account_manager.BASE/account['id']).resolve()!=root:
        raise ValueError('订单补采店铺不符')
    mid=int(account['mall'])
    if not all((root/f).is_file() for f in ('collection.db','pdd.db')):return True
    days=ledger.dates(today-dt.timedelta(days=89),today-dt.timedelta(days=1))
    with closing(ledger.connect(root,True)) as db:
        db.execute('attach database ? as mainshop',((root/'pdd.db').as_uri()+'?mode=ro',))
        db.execute('begin')
        tables={x[0] for x in db.execute("select name from main.sqlite_master where type='table'")}
        if 'source_state' in tables:
            request=db.execute("select stamp from source_state where mid=? and source='order_request'",(mid,)).fetchone()
            if request and dt.datetime.now(ledger.TZ)<ledger.next_request(request[0],ledger.ORDER_EXPORT_INTERVAL):
                return False
        if not {'source_days','parts'}<=tables:return True
        verified=ledger.verified_days(db,mid,'orders')
        if any((verified.get(d) or '')[:10]<=d for d in days):return True
        # Older exports could commit parts before rejecting a multi-line order.
        # An empty verified day needs no sale, but either book showing activity
        # requires a matching, covered result from both books.
        if not db.execute("select 1 from mainshop.sqlite_master where type='table' and name='p_sale'").fetchone():
            return True
        bounds=(mid,days[0],days[-1])
        active={d for d, in db.execute('''select day from parts where mid=? and day between ? and ?
            union select day from mainshop.p_sale where mid=? and day between ? and ?''',bounds+bounds)}
        from payment_evidence import missing_export
        if missing_export(db,mid,days,tables):return True
        if not active:return False
        parts=db.execute('select * from parts where mid=? and day between ? and ?',bounds)
        confirmed,_=ledger.reconcile_sales(db,mid,((r['sn'],r) for r in parts),active,attached=True)
        return not active.issubset(confirmed)


def sync_stages(full,only_today):
    mode='晨间复查' if full=='review' else '补采' if full=='repair' else '全量对账' if full else '今日更新' if only_today else '快速更新'
    folder=os.getenv('PDD_ACCOUNT_DIR')
    def journal(fn,*args):
        try:return fn(folder,*args)
        except (sqlite3.Error,OSError):
            print('任务历史暂时不可写',file=sys.stderr)
    job=journal(job_history.begin,mode)
    try:
        _run_stages(full,only_today,folder,mode,job,journal)
    except Exception:
        if job:journal(job_history.interrupt,job)
        raise


def _run_stages(full,only_today,folder,mode,job,journal):
    started=time.monotonic()
    today=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    failed=[]
    waiting=None
    pending_trade=None
    queue=plan(today,full,only_today)
    if full=='repair' and needs_order_refresh(folder,today):
        queue.insert(0,('官方订单报表',['profit-refresh']))
    if full=='repair' and needs_trade_refresh(folder,today):
        day=str(today-dt.timedelta(days=1))
        queue.insert(0,('昨日交易补采',['details','--shop','新店铺','--start',day,'--end',day,'--backfill-days','0']))
    for n,(label,args) in enumerate(queue,1):
        update(message='正在同步：'+label)
        if job:journal(job_history.step,job,n,mode,label)
        result='完成'
        try:
            run_stage(args)
        except subprocess.TimeoutExpired:
            result='超时'
            failed.append(label)
        except (subprocess.SubprocessError,OSError) as exc:
            pending=args[0] in ('review-daily','details') and getattr(exc,'returncode',None)==3
            denied=(args[0] in ('phase-data','quick-sync','today-sync') and
                    getattr(exc,'returncode',None)==CASH_ONLY_EXIT)
            if args[0]=='details' and getattr(exc,'returncode',None)==5:
                pending_trade=n
                result='待后续凭据核对'
            elif pending:
                waiting=args[0]
                result='待平台发布'
            elif denied:
                result='实时资金受限'
                if '实时资金明细' not in failed:failed.append('实时资金明细')
            else:
                result='未完整'
                failed.append(label)
        if job:journal(job_history.finish,job,n,result)
        if args==['phase-data'] and needs_discount_refresh(folder):
            queue.insert(n,('逐单核对店铺优惠',['order-discounts']))
    if pending_trade is not None:
        # The trade list can legitimately lack zero values. Verify it after
        # the same shop's official order, refund, traffic and statement imports.
        resolved=bool(folder and today==dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
                      and not needs_trade_refresh(folder,today))
        if job:journal(job_history.finish,job,pending_trade,'明细核验通过' if resolved else '昨日日报待核')
        if not resolved:failed.append('昨日日报待核')
    if waiting and not failed:
        if job:journal(job_history.finish,job,0,'待平台发布')
        if waiting=='details':
            finish(False,'昨日日报待平台发布，03:00 后更新，05:00 自动采集。商品与推广步骤已完成。',waiting=True)
        else:
            finish(False,'店铺日报已核，昨日商品流量待平台发布',['昨日交易与流量复查'],waiting=True)
        return
    if waiting:failed.append('昨日日报待发布' if waiting=='details' else '昨日商品流量待发布')
    if job:journal(job_history.finish,job,0,'部分完成' if failed else '完成')
    message='同步任务完成，请查看逐日核验结果' if not failed else '未完成：'+'、'.join(failed)+'。已保留可用数据，请查看缺口后重试'
    finish(not failed,message+'（'+str(round(time.monotonic()-started))+' 秒）',failed)

def status_view(snapshot,folder):
    """Keep the job result intact if the read model is absent or from another run."""
    if not folder or snapshot.get('busy') or snapshot.get('ok') is not False or not snapshot.get('failed'):
        return snapshot
    try:
        import merchant_console
        folder=Path(folder).resolve()
        shop=account_manager.get(folder.name)
        if shop['status']!='ready' or (account_manager.BASE/shop['id']).resolve()!=folder:return snapshot
        sync=merchant_console.fetch(folder,int(shop['mall']),shop['label'],'summary')['sync']
        if (sync.get('notices') and sync.get('finished')==snapshot.get('finished')
                and sync.get('revision')==snapshot.get('revision') and sync.get('failed')==snapshot['failed']):
            return dict(snapshot,message=sync['message'],notices=sync['notices'],
                        sourceProgress=sync.get('sourceProgress'))
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError,InvalidOperation):
        pass
    return snapshot


def account_page(name):
    template=(ROOT/'work'/f'{name}.html').read_text(encoding='utf-8-sig')
    label=escape(os.getenv('PDD_ACCOUNT_LABEL','新店铺'))
    return template.replace('<h1>','<h1>'+label+' · ',1).encode()

class Handler(BaseHTTPRequestHandler):
    def end_headers(self):
        self.send_header('X-Frame-Options','DENY')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','same-origin')
        super().end_headers()

    def reply(self,code,body,kind):
        self.send_response(code)
        self.send_header('Content-Type',kind)
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def registered(self):
        if PRIMARY:return True
        try:account_manager.process_mall()
        except (ValueError,OSError,sqlite3.Error):return False
        if not os.environ.get('PDD_ACCOUNT_ID'):return False
        return True

    def do_GET(self):
        if not allow_dashboard(self):return self.send_error(403)
        if not self.registered():return self.send_error(410)
        if self.headers.get('Host')!=HOST: return self.send_error(403)
        if self.path=='/account-id':return self.reply(200,os.environ.get('PDD_ACCOUNT_ID','main').encode(),'text/plain')
        if self.path=='/accounts' and PRIMARY:return self.reply(200,(ROOT/'work/accounts.html').read_bytes(),'text/html; charset=utf-8')
        if self.path=='/accounts/data' and PRIMARY:return self.reply(200,json.dumps(account_manager.listing()).encode(),'application/json')
        if self.path=='/' and PRIMARY and not COPY.exists():
            self.send_response(303);self.send_header('Location','/accounts');self.end_headers();return
        if self.path=='/':
            if PRIMARY:
                return self.reply(200,COPY.read_bytes(),'text/html; charset=utf-8')
            try:
                import dashboard_details
                mid=account_manager.process_mall()
                data=dashboard_details.read_single(COPY,mid)
                if account_manager.process_mall()!=mid:
                    raise ValueError('店铺身份变化')
                return self.reply(200,data.encode(),'text/html; charset=utf-8')
            except (ValueError,OSError,sqlite3.Error,KeyError,TypeError):
                return self.reply(409,'店铺与报表待核，请重新同步'.encode(),'text/plain; charset=utf-8')
        if self.path=='/today': return self.reply(200,account_page('today'),'text/html; charset=utf-8')
        if self.path in ('/today/data','/profit/data'):
            try:
                if self.path=='/today/data':
                    data=today_profit.snapshot()
                elif PRIMARY:
                    data=profit_store.data()
                else:
                    data=profit_store.data(expected_mid=account_manager.process_mall())
                return self.reply(200,json.dumps(data,ensure_ascii=False,allow_nan=False).encode(),'application/json; charset=utf-8')
            except (ValueError,OSError,sqlite3.Error):
                return self.reply(409,json.dumps({'error':'数据或店铺身份待核，请重新同步'}).encode(),'application/json')
        if self.path=='/profit': return self.reply(200,account_page('profit'),'text/html; charset=utf-8')
        if self.path=='/status':
            with LOCK: snapshot=dict(state)
            if PRIMARY and os.environ.get('PDD_MANAGED_DESKTOP')=='1':
                return self.reply(200,json.dumps({'busy':snapshot['busy']}).encode(),'application/json')
            visible=status_view(snapshot,os.getenv('PDD_ACCOUNT_DIR'))
            with LOCK:
                body=json.dumps(visible if state==snapshot else state).encode()
            return self.reply(200,body,'application/json')
        self.send_error(404)
    def do_POST(self):
        if not allow_dashboard(self):return self.send_error(403)
        try:
            with account_manager.writing():
                return self.submit()
        except BodyError as exc:
            return self.reply(exc.status,json.dumps({'error':str(exc)}).encode(),'application/json')
        except account_manager.MaintenanceBusy as exc:
            return self.reply(503,json.dumps({'error':str(exc)}).encode(),'application/json')

    def submit(self):
        if not self.registered():return self.send_error(410)
        if self.path not in ('/sync','/sync/full','/sync/repair','/sync/review','/sync/today','/profit/save','/accounts/add','/accounts/open') or self.headers.get('Host')!=HOST or self.headers.get('Origin')!='http://'+HOST or self.headers.get('X-Dashboard')!='sync':
            return self.send_error(403)
        if self.path.startswith('/accounts/'):
            if not PRIMARY:return self.send_error(403)
            body=read_json(self,2047)
            try:
                result={'url':account_manager.open_account(body.get('id'))} if self.path.endswith('/open') else {'id':account_manager.add(body.get('label'),body.get('id'))}
                return self.reply(200,json.dumps(result).encode(),'application/json')
            except (ValueError,TypeError,AttributeError) as e:return self.reply(400,json.dumps({'error':str(e)}).encode(),'application/json')
        if self.path=='/profit/save':
            obj=read_json(self,8191)
            try:
                if not isinstance(obj,dict):raise ValueError('操作格式错误')
                with account_manager.account_operation(os.getenv('PDD_ACCOUNT_DIR')):
                    mid=None
                    actor='local'
                    if not PRIMARY:
                        account=account_manager.get(os.environ['PDD_ACCOUNT_ID'])
                        mid=account['mall']
                        if account['status']!='ready' or not mid:
                            raise ValueError('店铺未就绪，请先核对店铺绑定')
                        owner=self.headers.get('X-Pdd-Fee-Owner')
                        if owner is not None:
                            if owner!=account['workspace']:raise ValueError('店铺归属已变化，请刷新')
                            actor='owner/'+owner
                    profit_store.save(obj,expected_mid=mid,actor=actor)
                return self.reply(200,b'{}','application/json')
            except (OSError,sqlite3.Error):
                return self.reply(503,json.dumps({'error':'暂时无法保存，请核对账本后重试'}).encode(),'application/json')
            except (ValueError,KeyError,TypeError,InvalidOperation) as e:
                msg=str(e) if isinstance(e,ValueError) else '请填写完整有效的金额、日期和数量'
                return self.reply(400,json.dumps({'error':msg}).encode(),'application/json')
        read_body(self,8192,allow_empty=True)
        with LOCK:
            if state['busy']:
                return self.reply(409,json.dumps({'error':'已有同步任务正在运行'}).encode(),'application/json')
            mode={'/sync/review':'review','/sync/repair':'repair','/sync/full':True}.get(self.path,False)
            only_today=self.path=='/sync/today'
            def accepted():
                # Wait for the request thread to publish the accepted state.
                with LOCK:
                    pass
                sync(mode,only_today,locked=True)
            try:
                account_manager.start_task(accepted,store=os.getenv('PDD_ACCOUNT_DIR'))
            except account_manager.MaintenanceBusy:
                raise
            except ValueError as exc:
                return self.reply(409,json.dumps({'error':str(exc)}).encode(),'application/json')
            except (OSError,RuntimeError):
                return self.reply(503,json.dumps({'error':'无法启动同步'}).encode(),'application/json')
            state.update(busy=True,message='正在连接店铺',ok=None,failed=[],waiting=False)
            persist()
        self.reply(202,b'{}','application/json')

if __name__=='__main__':
    with BoundedHTTPServer(('127.0.0.1',PORT),Handler) as server:
        resume()
        server.serve_until_stopped()
