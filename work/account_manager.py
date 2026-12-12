"""Local account registry. Business data and browser profiles live in separate directories."""
import json,os,re,socket,sqlite3,subprocess,sys,threading,time,uuid
from contextlib import closing,contextmanager
from pathlib import Path
from urllib.request import urlopen

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'work/accounts'
MAIN='http://127.0.0.1:18764'
LOCK=threading.RLock()
SCHEMA="""create table if not exists accounts(
    id text primary key,label text,port integer unique,chrome integer unique,
    status text,message text,mall text,workspace text not null,
    unique(workspace,label))"""

def migrate(c):
    # Atomic first-run migration. Never assign later registrations by fallback.
    c.execute('BEGIN IMMEDIATE')
    c.execute(SCHEMA)
    cols=[r[1] for r in c.execute('pragma table_info(accounts)')]
    if 'workspace' not in cols:
        if cols!=['id','label','port','chrome','status','message','mall']:
            raise ValueError('账号表结构不符，迁移已停止')
        c.execute('alter table accounts rename to accounts_before_workspaces')
        c.execute(SCHEMA)
        c.execute("insert into accounts select *,'primary' from accounts_before_workspaces order by rowid")
        c.execute("drop table accounts_before_workspaces")
    removed=[r[1] for r in c.execute('pragma table_info(removed_accounts)')]
    if removed and 'workspace' not in removed:
        c.execute("alter table removed_accounts add column workspace text not null default 'primary'")

def db():
    BASE.mkdir(exist_ok=True)
    c=sqlite3.connect(BASE/'registry.db',timeout=8)
    c.row_factory=sqlite3.Row
    if not any(r[1]=='workspace' for r in c.execute('pragma table_info(accounts)')):
        try:
            with c:migrate(c)
        except Exception:
            c.close()
            raise
    return c

def init():
    with closing(db()) as c,c:
        c.execute("update accounts set status='retry',message='服务重启，请继续绑定' where status='binding'")

def listing(workspace=None):
    with closing(db()) as c:
        where,params=('',()) if workspace is None else (' where workspace=?',(workspace,))
        return [dict(r) for r in c.execute('select id,label,status,message,mall from accounts'+where+' order by rowid',params)]

def belongs(key,workspace,binding=False):
    with closing(db()) as c:
        row=c.execute('select status from accounts where id=? and workspace=?',(key,workspace)).fetchone()
        return bool(row and (not binding or row['status']=='binding'))

def get(key):
    with closing(db()) as c:r=c.execute('select * from accounts where id=?',(key,)).fetchone()
    if not r:raise ValueError('账号不存在')
    return dict(r)
def update(key,status,message,mall=None):
    with closing(db()) as c,c:
        c.execute('update accounts set status=?,message=?,mall=coalesce(?,mall) where id=?',(status,message,mall,key))
@contextmanager
def account_operation(directory):
    if os.name!='posix' or directory is None:
        yield
        return
    import fcntl
    with (Path(directory)/'operation.lock').open('a+b') as lockfile:
        try:fcntl.flock(lockfile,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('店铺正在采集或登录，请稍后重试') from None
        yield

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
    directory=environment(row)['PDD_ACCOUNT_DIR']
    try:
        with account_operation(directory):
            bind_account(row,login)
    except ValueError as err:
        update(row['id'],'ready' if row.get('mall') else 'retry',str(err))
        return
    if after_ready:
        try:
            if get(row['id'])['status']=='ready':after_ready(row)
        except Exception:update(row['id'],'ready','已绑定，可进入看板点击全量对账。')

def bind_account(row,login):
    key=row['id'];env=environment(row)
    try:
        result=login(row,env) if login else cli(env,['add','新店铺','--port',str(row['chrome']),'--label',row['label']],720)
        if not result.get('login_persisted'):raise ValueError('登录未完成，请点击继续绑定')
        update(key,'binding','已保存登录，正在核对店铺身份')
        result=cli(env,['sync','新店铺'],360)
        mall=str(result.get('mall_id') or '')
        if not result.get('ok') or not mall.isdigit() or int(mall)<=0:raise ValueError('未核实店铺身份，请继续绑定')
        if row.get('mall') and str(row['mall'])!=mall:raise ValueError('登录的店铺与原绑定店铺不符')
        clean=dict(os.environ);clean.pop('PDD_ACCOUNT_DIR',None)
        main=cli(clean,['list'],20)
        with LOCK:
            if any(str(s.get('mall_id'))==mall for s in main['shops']) or any(s['id']!=key and s['mall']==mall for s in listing()):
                raise ValueError('该店铺已绑定，请使用原有看板；添加其他店铺请用新的账号名称')
            update(key,'binding','正在生成独立店铺看板',mall)
        cli(env,['report'],60)
        update(key,'ready','已绑定，可进入看板执行全量对账',mall)
    except Exception as e:
        update(key,'retry',str(e) if isinstance(e,ValueError) and not isinstance(e,json.JSONDecodeError) else '绑定未完成，请检查商家登录窗口并重试')
def remove_account(key,workspace='primary'):
    with LOCK, closing(db()) as c, c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT * FROM accounts WHERE id=? AND workspace=?',(key,workspace)).fetchone()
        if row is None:
            return
        if row['status'] not in ('ready','retry'):
            raise ValueError('请在店铺绑定结束后再删除')
        directory=BASE/row['id']
        with account_operation(directory if directory.is_dir() else None):
            c.execute('CREATE TABLE IF NOT EXISTS removed_accounts AS SELECT * FROM accounts WHERE 0')
            c.execute('INSERT INTO removed_accounts SELECT * FROM accounts WHERE id=?',(key,))
            c.execute('DELETE FROM accounts WHERE id=?',(key,))
            c.commit()

def add(label,key=None,worker=None,workspace='primary'):
    if not re.fullmatch('primary|[a-f0-9]{32}',workspace):
        raise ValueError('工作空间无效')
    with LOCK:
        if key:
            r=get(key)
            if r['workspace']!=workspace:raise ValueError('账号不存在')
            if r['status'] not in ('ready','retry'):raise ValueError('当前状态无需重新绑定')
            with closing(db()) as c,c:
                if not c.execute("UPDATE accounts SET status='binding',message='请在专用浏览器中登录' WHERE id=? AND status IN ('ready','retry')",(key,)).rowcount:
                    raise ValueError('店铺状态已变更，请刷新列表')
        else:
            if not isinstance(label,str) or not 1<=len(label.strip())<=40 or any(ord(c)<32 for c in label):raise ValueError('请输入 1 至 40 字的账号名称')
            label=label.strip();key=uuid.uuid4().hex
            with closing(db()) as c,c:
                c.execute('BEGIN IMMEDIATE')
                used={p for row in c.execute('select port,chrome from accounts') for p in row}
                if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='removed_accounts'").fetchone():
                    used.update(p for row in c.execute('SELECT port,chrome FROM removed_accounts') for p in row)
                if c.execute('select 1 from accounts where label=? and workspace=?',(label,workspace)).fetchone():raise ValueError('账号名称已存在')
                c.execute('insert into accounts values(?,?,?,?,?,?,?,?)',(key,label,available(18800,used),available(19230,used),'binding','请在专用浏览器中登录',None,workspace))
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
