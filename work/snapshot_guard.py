"""One write lock for both ledgers. Keep rejected evidence outside the data savepoint."""
from contextlib import closing, contextmanager
import json
from pathlib import Path

import business_ledger as ledger
import profit_store


def init(db):
    db.executescript("""
        create table if not exists snapshot_conflicts(
          mid integer, source text, item text, sn text, day text, field text,
          prior text, incoming text, detected text, resolved text);
        create index if not exists pending_snapshots
          on snapshot_conflicts(mid,source,item) where resolved is null;
        create index if not exists pending_days
          on snapshot_conflicts(mid,source,day) where resolved is null;
    """)


class Conflict(ValueError):
    def __init__(self, source, item, sn, days, field, prior, incoming):
        self.entries = [(source,item,sn,d,field,json.dumps(prior),json.dumps(incoming))
                        for d in set(days) if d]
        message = '已确认退款发生变化' if source=='refunds' else '历史订单金额或日期变化'
        if field=='income' and type(prior) is int and type(incoming) is int:
            message += f'，实收差额 ¥{abs(incoming-prior)/100:.2f}'
        super().__init__(message+'，保留原凭据，等待复核')


def reject_all(conflicts):
    """Reject the batch once, recording every disputed item and affected day."""
    if conflicts:
        first = conflicts[0]
        first.entries = [entry for conflict in conflicts for entry in conflict.entries]
        raise first


def mark_pending(db,mid):
    db.execute("""update source_days set status='conflict',attempt=?
        where mid=? and status='complete' and exists(
            select 1 from snapshot_conflicts c where c.mid=source_days.mid
            and c.source=source_days.source and c.day=source_days.day and c.resolved is null)""",
        (ledger.stamp(),mid))


@contextmanager
def transaction(db, mid):
    db.execute('begin immediate')
    db.execute('savepoint snapshot')
    try:
        yield
    except Conflict as exc:
        db.execute('rollback to snapshot')
        now = ledger.stamp()
        db.executemany("""insert into snapshot_conflicts
            values(?,?,?,?,?,?,?,?,?,NULL)""", [(mid,*row,now) for row in exc.entries])
        mark_pending(db,mid)
        db.commit()
        raise
    except BaseException:
        db.rollback()
        raise
    else:
        mark_pending(db,mid)
        db.commit()


@contextmanager
def paired(folder, mid):
    import order_evidence
    folder = Path(folder).resolve()
    if Path(profit_store.DB).resolve()!=folder/'pdd.db':
        raise ValueError('主账与采集目录不一致')
    with closing(ledger.connect(folder)) as evidence:
        order_evidence.init(evidence)
    with closing(profit_store.connect()) as db:
        db.execute('attach database ? as evidence',(str(folder/'collection.db'),))
        for schema in ('main','evidence'):
            if db.execute(f'pragma {schema}.journal_mode').fetchone()[0] not in ('delete','persist','truncate'):
                raise ValueError('跨库提交需要 SQLite 回滚日志')
        with transaction(db,mid):
            if profit_store.shop(db)!=mid:
                raise ValueError('报表店铺不符')
            yield db


def resolve(db,mid,source,item,*,coupon_present=True):
    db.execute("""update snapshot_conflicts set resolved=?
        where mid=? and source=? and item=? and resolved is null and (field!='coupon' or ?)""",
        (ledger.stamp(),mid,source,item,coupon_present))


def pending(db,mid,source):
    if not db.execute("select 1 from sqlite_master where name='snapshot_conflicts'").fetchone():
        return {}
    result = {}
    for day,sn in db.execute("""select day,sn from snapshot_conflicts
            where mid=? and source=? and resolved is null""",(mid,source)):
        result.setdefault(day,set()).add(sn)
    return result


def block_links(cases,links,blocked):
    orders = {sn for keys in blocked.values() for sn in keys}
    for row in cases:
        if row['sn'] in orders:
            links[row['ref']] = (None,None,'售后复采冲突，待核',None,None)
    return orders
