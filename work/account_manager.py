"""Local account registry. Business data and browser profiles live in separate directories."""
import json,os,socket,sqlite3,subprocess,sys,threading,time,uuid
from contextlib import closing
from pathlib import Path
from urllib.request import urlopen

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'work/accounts'
MAIN='http://127.0.0.1:18764'
LOCK=threading.RLock()
def db():
    BASE.mkdir(exist_ok=True)
    c=sqlite3.connect(BASE/'registry.db',timeout=8)
    c.row_factory=sqlite3.Row
    c.execute('create table if not exists accounts(id text primary key,label text unique,port integer unique,chrome integer unique,status text,message text,mall text)')
    return c

def init():
    with closing(db()) as c,c:
        c.execute("update accounts set status='retry',message='服务重启，请继续绑定' where status='binding'")

def listing():
    with closing(db()) as c:
        return [dict(r) for r in c.execute('select id,label,status,message,mall from accounts order by rowid')]
def get(key):
    with closing(db()) as c:r=c.execute('select * from accounts where id=?',(key,)).fetchone()
    if not r:raise ValueError('账号不存在')
    return dict(r)
def update(key,status,message,mall=None):
    with closing(db()) as c,c:
        c.execute('update accounts set status=?,message=?,mall=coalesce(?,mall) where id=?',(status,message,mall,key))
def environment(row):
    directory=BASE/row['id']
    directory.mkdir(exist_ok=True)
    return dict(os.environ,PDD_ACCOUNT_DIR=str(directory),PDD_ACCOUNT_PORT=str(row['port']),PDD_ACCOUNT_LABEL=row['label'],PDD_ACCOUNT_ID=row['id'])
def cli(env,args,timeout):
    proc=subprocess.run([sys.executable,'-X','utf8',str(ROOT/'outputs/pdd-local.py'),*args],env=env,cwd=ROOT,capture_output=True,encoding='utf8',timeout=timeout)
    if proc.returncode:raise ValueError('商家后台读取失败，请确认登录后重试')
    return json.loads(proc.stdout.strip().splitlines()[-1]) if args[0]!='list' else json.loads(proc.stdout)
def available(start,used):
    for port in range(start,start+500):
        if port in used:continue
        with socket.socket() as sock:
            try:sock.bind(('127.0.0.1',port));return port
            except OSError:continue
    raise ValueError('没有可用的本地端口')
def bind(row, login=None, after_ready=None):
    key=row['id'];env=environment(row)
    try:
        result=login(row,env) if login else cli(env,['add','新店铺','--port',str(row['chrome']),'--label',row['label']],720)
        if not result.get('login_persisted'):raise ValueError('登录未完成，请点击继续绑定')
        update(key,'binding','已保存登录，正在核对店铺身份')
        result=cli(env,['sync','新店铺'],360)
        mall=str(result.get('mall_id') or '')
        if not result.get('ok') or not mall.isdigit() or int(mall)<=0:raise ValueError('未核实店铺身份，请继续绑定')
        clean=dict(os.environ);clean.pop('PDD_ACCOUNT_DIR',None)
        main=cli(clean,['list'],20)
        with LOCK:
            if any(str(s.get('mall_id'))==mall for s in main['shops']) or any(s['id']!=key and s['mall']==mall for s in listing()):
                raise ValueError('该店铺已绑定，请使用原有看板；添加其他店铺请用新的账号名称')
            update(key,'binding','正在生成独立店铺看板',mall)
        cli(env,['report'],60)
        update(key,'ready','已绑定，正在启动首次采集' if after_ready else '已绑定；首次使用请在店铺首页执行全量对账',mall)
        if after_ready:
            try: after_ready(row)
            except Exception: update(key,'ready','已绑定。首次采集启动失败，可进入看板点击全量对账。',mall)
    except Exception as e:
        update(key,'retry',str(e) if isinstance(e,ValueError) and not isinstance(e,json.JSONDecodeError) else '绑定未完成，请检查商家登录窗口并重试')
def add(label,key=None,worker=None):
    with LOCK:
        if key:
            r=get(key)
            if r['status']!='retry':raise ValueError('当前状态无需重新绑定')
            update(key,'binding','请在专用浏览器中登录')
        else:
            if not isinstance(label,str) or not 1<=len(label.strip())<=40 or any(ord(c)<32 for c in label):raise ValueError('请输入 1 至 40 字的账号名称')
            label=label.strip();key=uuid.uuid4().hex
            with closing(db()) as c,c:
                used={p for row in c.execute('select port,chrome from accounts') for p in row}
                if c.execute('select 1 from accounts where label=?',(label,)).fetchone():raise ValueError('账号名称已存在')
                c.execute('insert into accounts values(?,?,?,?,?,?,?)',(key,label,available(18800,used),available(19230,used),'binding','请在专用浏览器中登录',None))
        threading.Thread(target=worker or bind,args=(get(key),),daemon=True).start()
    return key
def open_account(key):
    row=get(key)
    if row['status']!='ready':raise ValueError('请先完成绑定')
    url=f"http://127.0.0.1:{row['port']}"
    def running():
        try:
            with urlopen(url+'/account-id',timeout=.5) as r:return r.read(100).decode()==key
        except OSError:return False
    with LOCK:
        if not running():
            proc=subprocess.Popen([sys.executable,'-X','utf8',str(ROOT/'work/serve_dashboard.py')],cwd=ROOT,env=environment(row),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            for _ in range(40):
                if running():break
                if proc.poll() is not None:raise ValueError('账号看板端口被占用或服务启动失败')
                time.sleep(.15)
            else:raise ValueError('账号看板启动超时，请重试')
    return url+'/'
