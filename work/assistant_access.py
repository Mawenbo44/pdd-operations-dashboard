"""Workspace opt-in and monthly limits. No questions or business payloads are persisted."""
from contextlib import closing
import datetime as dt
import os
from pathlib import Path
import re
import sqlite3

from account_manager import writing
from business_ledger import TZ
from shop_assistant import ROUTE


class Stale(ValueError):
    pass


def _db(base,workspace,*,create=False,write=False):
    path=Path(base)/'assistant-access.db'
    if not isinstance(workspace,str) or not re.fullmatch('primary|[a-f0-9]{32}',workspace) or path.is_symlink():
        raise ValueError('工作空间授权无效')
    if create:
        try:os.close(os.open(path,os.O_CREAT|os.O_EXCL|os.O_RDWR,0o600))
        except FileExistsError:pass
    if not path.is_file() or path.is_symlink():
        if create:raise ValueError('授权记录无效')
        return None
    mode='rw' if create or write else 'ro'
    return sqlite3.connect(path.resolve().as_uri()+'?mode='+mode,uri=True,timeout=2)


def _state(db,workspace,stamp):
    grant=db.execute("""select revision,deepseek,openai,monthly_limit from grants
        where workspace=? order by revision desc limit 1""",(workspace,)).fetchone()
    revision,deepseek,openai,cap=grant or (0,0,0,0)
    if (type(cap) is not int or not 0<=cap<=1_000_000 or type(revision) is not int or revision<0
            or deepseek not in (0,1) or openai not in (0,1) or (grant and not revision)
            or bool(cap)!=bool(deepseek or openai)):
        raise ValueError('授权记录无效')
    used=db.execute('select count(*) from attempts where workspace=? and month=?',(workspace,stamp[:7])).fetchone()[0]
    # A legacy grant for another provider must never authorize this service.
    # Count all earlier attempts towards the original workspace budget.
    return dict(revision=revision,monthlyLimit=cap if deepseek else 0,used=used,
                enabled=bool(deepseek),providers=[ROUTE[0]] if deepseek else [])


def _now():
    return dt.datetime.now(TZ).isoformat(timespec='seconds')


def update(base,workspace,role,body):
    if role!='owner':raise PermissionError()
    fields={'action','monthlyLimit','revision'}
    if set(body)==fields|{'enabled'}:
        enabled=body['enabled']
    elif set(body)==fields|{'providers'} and body['providers'] in ([],[ROUTE[0]]):
        enabled=bool(body['providers'])  # Existing v1 clients.
    else:raise ValueError()
    limit,revision=body['monthlyLimit'],body['revision']
    if (body['action']!='access' or type(enabled) is not bool
            or type(limit) is not int or not 0<=limit<=1_000_000 or enabled!=bool(limit)
            or type(revision) is not int or revision<0):raise ValueError()
    with writing(),closing(_db(base,workspace,create=True)) as db,db:
        db.execute('begin immediate')
        db.execute("""create table if not exists grants(workspace text,revision integer,stamp text,
            deepseek integer,openai integer,monthly_limit integer,primary key(workspace,revision))""")
        db.execute("""create table if not exists attempts(workspace text,month text,stamp text,
            revision integer,role text,provider text,model text)""")
        db.execute('create index if not exists attempts_month on attempts(workspace,month)')
        stamp=_now()
        if _state(db,workspace,stamp)['revision']!=revision:raise Stale()
        db.execute('insert into grants values(?,?,?,?,?,?)',
                   (workspace,revision+1,stamp,enabled,0,limit))


def access(base,workspace,role,capabilities):
    """Filter advertised providers and authorize each dispatch against the same grant."""
    state=dict(revision=0,monthlyLimit=0,used=0,enabled=False,providers=[])
    ready=True
    if role in ('owner','operator'):
        try:
            connection=_db(base,workspace)
            if connection is not None:
                with closing(connection) as db:
                    db.execute('begin')
                    state=_state(db,workspace,_now())
        except (OSError,ValueError,sqlite3.Error):
            ready=False
    active=state['providers'] if state['used']<state['monthlyLimit'] else []
    result=dict(capabilities)
    for mode in ('standard','deep'):
        result[mode]=bool(result.get(mode) and result.get(mode+'Provider') in active)
    if not result['deep']:result['deepEffort']=None
    result['deepFallback']=None
    if role=='owner' and ready:result['access']=dict(state,providers=list(state['providers']))

    def reserve(provider,model):
        if (provider,model)!=ROUTE[:2] or provider not in active or role not in ('owner','operator'):return False
        try:
            with writing():
                connection=_db(base,workspace,write=True)
                if connection is None:return False
                with closing(connection) as db,db:
                    db.execute('begin immediate')
                    stamp=_now()
                    current=_state(db,workspace,stamp)
                    if (current['revision']!=state['revision'] or provider not in current['providers']
                            or current['used']>=current['monthlyLimit']):return False
                    db.execute('insert into attempts values(?,?,?,?,?,?,?)',
                        (workspace,stamp[:7],stamp,current['revision'],role,provider,model))
                return True
        except (OSError,ValueError,sqlite3.Error):
            return False

    return result,reserve if active else None
