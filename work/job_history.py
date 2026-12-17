"""Durable per-store job history. Only task labels and outcome codes are persisted."""
from contextlib import closing
import datetime as dt
from pathlib import Path
import sqlite3
import uuid
from business_ledger import TZ

def stamp():
    return dt.datetime.now(TZ).isoformat(timespec='seconds')


def write(folder,sql,params,*,reset=False):
    if folder is None:return
    with closing(sqlite3.connect(Path(folder)/'jobs.db',timeout=8)) as c,c:
        c.execute("""create table if not exists job_log(
            job text,step integer,mode text,title text,started text,finished text,outcome text,
            primary key(job,step))""")
        if reset:
            c.execute("update job_log set outcome='中断',finished=? where outcome='进行中'",(stamp(),))
        c.execute(sql,params)


def begin(folder,mode):
    job=uuid.uuid4().hex
    write(folder,"insert into job_log values(?,0,?,'整次任务',?,null,'进行中')",(job,mode,stamp()),reset=True)
    return job


def step(folder,job,num,mode,title):
    write(folder,"insert into job_log values(?,?,?,?,?,null,'进行中')",(job,num,mode,title,stamp()))


def finish(folder,job,num,outcome):
    write(folder,"update job_log set finished=?,outcome=? where job=? and step=?",(stamp(),outcome,job,num))


def interrupt(folder,job):
    """Close this attempt only, keeping terminal outcomes of previous steps."""
    write(folder,"""update job_log set finished=?, outcome=case
        when step=0 and not exists(select 1 from job_log where job=? and step>0)
        then '准备失败' else '中断' end
        where job=? and outcome='进行中'""",(stamp(),job,job))


def read(folder):
    path=Path(folder)/'jobs.db'
    result=[]
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
            records=db.execute("""select started,mode,title,outcome,finished from job_log
                order by started desc,rowid desc limit 600""")
            for start,mode,title,outcome,end in records:
                seconds=round((dt.datetime.fromisoformat(end)-dt.datetime.fromisoformat(start)).total_seconds()) if end else None
                result.append([start[:10],start[11:19],mode,title,outcome,end[11:19] if end else None,seconds])
    return dict(fields=['日期','开始时间','任务类型','执行步骤','执行状态','完成时间','耗时（秒）'],rows=result)
