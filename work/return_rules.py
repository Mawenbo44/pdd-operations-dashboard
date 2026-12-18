"""Workspace instructions for return recovery, off-ledger expenses and reshipments."""
from contextlib import closing
import datetime as dt
from pathlib import Path
import re
import sqlite3


def _registry(folder):
    folder=Path(folder)
    path=folder.parent/'registry.db'
    if (not re.fullmatch('[a-f0-9]{32}',folder.name) or not folder.is_dir()
            or folder.is_symlink() or path.is_symlink() or not path.is_file()):
        return None
    return path.resolve()


def _workspace(db,folder,mid):
    if type(mid) is not int or mid<=0:return None
    if not {'id','mall','workspace','status'}<={r[1] for r in db.execute('pragma table_info(accounts)')}:
        return None
    rows=db.execute("""select workspace from accounts where id=? and cast(mall as text)=?
                       and status='ready'""",(Path(folder).name,str(mid))).fetchall()
    if len(rows)==1 and re.fullmatch('primary|[a-f0-9]{32}',rows[0][0] or ''):
        return rows[0][0]


def _latest(db,workspace):
    cols={r[1] for r in db.execute('pragma table_info(return_cost_rules)')}
    if not cols:return None
    # A return-only instruction never authorizes zero-cost reshipments.
    reships='zero_reships' if 'zero_reships' in cols else '0'
    return db.execute(f"""select revision,enabled,{reships} from return_cost_rules
                          where workspace=? order by revision desc limit 1""",(workspace,)).fetchone()


def defaults(folder,mid):
    """Read through the current binding, never infer a tenant from a name or a missing registry."""
    path=_registry(folder)
    last=None
    if path:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
            db.execute('begin')
            workspace=_workspace(db,folder,mid)
            if workspace:last=_latest(db,workspace)
    return dict(zero_returns=bool(last and last[1]==1),zero_reships=bool(last and last[2]==1))


def active(folder,mid):
    return defaults(folder,mid)['zero_returns']


def configure(folder,mid,workspace,*,enabled,revision,zero_reships=None):
    """Append only after an owner instruction. Preserve an omitted reshipment policy."""
    path=_registry(folder)
    if (path is None or not workspace or type(enabled) is not bool or type(revision) is not int or revision<0
            or (zero_reships is not None and type(zero_reships) is not bool)):
        raise ValueError('退货规则参数无效')
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=6)) as db,db:
        db.execute('begin immediate')
        if _workspace(db,folder,mid)!=workspace:raise ValueError('退货规则店铺归属不符')
        db.execute("""create table if not exists return_cost_rules(
            revision integer primary key, workspace text not null,
            enabled integer not null check(enabled in (0,1)),stamp text not null,
            zero_reships integer not null default 0 check(zero_reships in (0,1)))""")
        last=_latest(db,workspace)
        if (last[0] if last else 0)!=revision:raise ValueError('退货规则版本已变化')
        reships=(last[2] if last else 0) if zero_reships is None else int(zero_reships)
        if last and last[1:]==(int(enabled),reships):return revision
        if 'zero_reships' not in {r[1] for r in db.execute('pragma table_info(return_cost_rules)')}:
            db.execute("""alter table return_cost_rules add column zero_reships
                          integer not null default 0 check(zero_reships in (0,1))""")
        now=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec='seconds')
        return db.execute('insert into return_cost_rules(workspace,enabled,stamp,zero_reships) values(?,?,?,?)',
                          (workspace,int(enabled),now,reships)).lastrowid
