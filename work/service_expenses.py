"""Optional owner decisions on otherwise unidentified service payments."""
from contextlib import closing
import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3

from aftercare import DB
from business_ledger import TZ,category,connect


LABELS={'business':'经营服务费 · 人工确认','transfer':'非经营支出 · 人工确认'}


def fingerprint(mid,bid,values):
    return hashlib.sha256(json.dumps([mid,bid,*values]).encode()).hexdigest()


def eligible(values):
    _,_,amount,kind,detail,description=values
    return (kind=='服务消费' and type(amount) is int and amount<0
            and category(kind,detail,description or '')=='未分类')


def decisions(folder,mid):
    path=Path(folder)/DB
    if not path.exists():return {}
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as c:
        c.row_factory=sqlite3.Row
        if not c.execute("pragma table_info(service_review)").fetchone():return {}
        return {r['bid']:dict(r) for r in c.execute(
            'select * from service_review where mid=? order by revision',(mid,))}


def match(choices,mid,bid,values):
    row=choices.get(bid)
    if (row and row['purpose'] in LABELS and eligible(values)
            and row['signature']==fingerprint(mid,bid,values)):
        return row['purpose']
    return None


def save(folder,mid,body):
    bid=body.get('bid')
    action=body.get('action')
    memo=body.get('memo','')
    revision=body.get('revision')
    if not isinstance(bid,str) or not 1<=len(bid)<=200:raise ValueError('对账编号无效')
    if type(revision) is not int or action not in ('post','undo'):raise ValueError('请刷新流水再核对')
    if action=='post':
        purpose=body.get('purpose')
        if not isinstance(purpose,str) or purpose not in LABELS:raise ValueError('请核实实际用途')
        if not isinstance(memo,str) or not memo.strip() or len(memo)>100 or any(ord(v)<32 for v in memo):
            raise ValueError('请简要注明判断依据，限 100 字')
        memo=memo.strip()
    else:purpose=memo=None
    with closing(connect(folder,True)) as db:
        row=db.execute('select day,sn,amount,kind,detail,description from bills where mid=? and bid=?',(mid,bid)).fetchone()
        if not row or not eligible(row):raise ValueError('仅可核对用途不明的服务消费')
        signature=fingerprint(mid,bid,row)
        if body.get('signature')!=signature:raise ValueError('原始账单已变化，请刷新后核对')
    with closing(sqlite3.connect(Path(folder)/DB,timeout=6)) as c,c:
        c.execute('begin immediate')
        c.execute("""create table if not exists service_review(
            revision integer primary key,mid integer,bid text,signature text,purpose text,memo text,stamp text)""")
        last=c.execute('select revision,purpose from service_review where mid=? and bid=? order by revision desc limit 1',(mid,bid)).fetchone()
        if revision!=(last[0] if last else 0):raise ValueError('登记已更新，请刷新后重试')
        if action=='undo' and not (last and last[1]):raise ValueError('没有可撤销的记录')
        c.execute('insert into service_review(mid,bid,signature,purpose,memo,stamp) values(?,?,?,?,?,?)',
                  (mid,bid,signature,purpose,memo,dt.datetime.now(TZ).isoformat(timespec='seconds')))
