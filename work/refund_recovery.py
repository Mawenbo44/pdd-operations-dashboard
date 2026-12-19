"""Bounded recovery of closed application days, independent from debit-by-order lookups."""
from collections import Counter
from contextlib import closing
import datetime as dt
from pathlib import Path

import business_ledger as ledger
from order_evidence import FINAL_WITHOUT_REFUND as FINAL, orphan_cases
import profit_store

DAY = dt.timedelta(days=1)
MAX_WINDOWS = 12
WINDOW_DAYS = 14


def _observed(cache, today):
    # Live-only observations cannot certify a day, but a later export may
    # never silently drop them, move them to another order or change a close.
    start=str(today-89*DAY)
    return {ref:v for ref,v in (cache or {}).get('refunds',{}).items() if start<=v[0]<str(today)}


def due(folder, mid, today):
    """Check both books, including positive evidence for zero-application days."""
    root = Path(folder)
    path = root/'collection.db'
    if path.is_symlink() or not path.is_file():
        raise ValueError('售后凭据库不可用')
    from incremental_profit import read_cache
    observed = _observed(read_cache(root,mid),today)
    days = ledger.dates(today-89*DAY, today-DAY)
    start = days[0]
    with closing(profit_store.read_book(root/'pdd.db')) as db:
        db.execute('attach database ? as evidence', (path.resolve().as_uri()+'?mode=ro',))
        db.execute('begin')
        if profit_store.shop(db) != mid or any(profit_store.has_table(db, name)
                for name in ('cases','source_days','import_conflicts')):
            raise ValueError('售后补采账本不符')
        closed = ledger.verified_days(db, mid, 'refunds')
        loaded = dict(db.execute("""select lo,rows from p_loaded
            where mid=? and kind='refunds' and lo=hi""", (mid,)))
        counts = Counter()
        needed = set()
        # Collect by application date, never the date of its later refund or debit.
        for ref, opened, status, completed, sn, amount, same in db.execute("""
                select c.ref,c.opened,c.status,c.day,c.sn,c.amount,
                    (c.sn,c.status,c.day,c.amount,coalesce(c.kind,'')) is
                    (p.sn,p.status,p.day,p.cents,p.kind)
                from evidence.cases c left join main.p_ref p on p.mid=c.mid and p.ref=c.ref
                where c.mid=? and c.opened>=? and c.opened<?""", (mid, start, str(today))):
            counts[opened] += 1
            prior = observed.pop(ref,None)
            if prior and prior != [opened,completed,sn,amount,status]:
                needed.add(prior[0])
            if not same or (not completed and status not in FINAL and
                            (closed.get(opened) or '')[:10] < str(today)):
                needed.add(opened)
        needed.update(row[0] for row in observed.values())
        needed.update(row[2] for row in orphan_cases(db,mid) if start <= row[2] < str(today))
        needed.update(day for day in days if (closed.get(day) or '')[:10] <= day
                      or loaded.get(day) != counts[day])
        if db.execute("select 1 from evidence.sqlite_master where name='import_conflicts'").fetchone():
            # A revised amount can affect both its opening and completion dates.
            needed.update(opened for opened, in db.execute("""select distinct c.opened
                from evidence.import_conflicts i join evidence.cases c on c.mid=i.mid and c.ref=i.item
                where i.mid=? and i.source='refunds' and i.resolved is null and c.opened>=? and c.opened<?""",
                (mid,start,str(today))))
    return {dt.date.fromisoformat(d) for d in needed}


def windows(days):
    """Newest first. Never widen a request over an intact day."""
    group = []
    for day in sorted(days, reverse=True):
        if group and (day+DAY != group[-1] or len(group) == WINDOW_DAYS):
            yield group[-1],group[0]
            group = []
        group.append(day)
    if group:
        yield group[-1],group[0]


def collect(folder, cdp, shop, mid, today):
    """Use the existing session, lock, identity checks and atomic importer."""
    from collect_details import resolve_mall_id
    from incremental_profit import midnight, read_cache, save_cache
    from order_evidence import case_row
    from ledger_import import RefundConflict, refund_snapshot
    from profit_collect import _pages
    if (Path(folder)/'pdd.db').resolve() != Path(profit_store.DB).resolve() or int(shop['mall_id']) != mid:
        raise ValueError('售后补采店铺不符')
    pending = due(folder, mid, today)
    if not pending:
        return
    cache = read_cache(Path(folder),mid)
    observed = _observed(cache,today)
    # Separate retry scheduling from the verified application days. A
    # disputed recent window must not starve an older, untried one.
    with closing(ledger.connect(folder,True)) as db:
        attempts=dict(db.execute("select day,attempt from source_days where mid=? and source='refund_retry'",(mid,)))
    plan=sorted(windows(pending),key=lambda w:min(attempts.get(d) or '' for d in ledger.dates(*w)))
    conflicts=set()
    blocked=0
    for first,last in plan[:MAX_WINDOWS]:
        resolve_mall_id(cdp, [], mid)
        rows = _pages(cdp, shop, mid, midnight(first), midnight(last+DAY)-1)
        try:
            updates = {}
            for ref, prior in observed.items():
                if not str(first)<=prior[0]<=str(last):
                    continue
                if ref not in rows:
                    raise RefundConflict('增量售后未在申请日找到')
                r = case_row(mid,ref,rows[ref],None)
                current = [r[3],r[4],r[2],r[5],r[10]]
                if (current[0]!=prior[0] or current[2]!=prior[2] or
                        (prior[4]=='退款成功' and current!=prior)):
                    raise RefundConflict('申请日与已记录售后不符')
                if prior!=current:
                    updates[ref]=current
            refund_snapshot(folder, mid, rows, first, last)
            if updates:
                # Only a successful, atomic import may advance a pending case.
                # Never promote the live cursor or grant it any historical days.
                cache['refunds'].update(updates)
                save_cache(Path(folder),cache)
        except RefundConflict:
            # A disputed record is local to its window. Authentication, shop
            # identity, page integrity and database failures still stop now.
            conflicts.update(ledger.dates(first,last))
            blocked+=1
    remaining={str(d) for d in due(folder,mid,today)} | conflicts
    if attempts or conflicts:
        with closing(ledger.connect(folder)) as db,db:
            db.executemany("delete from source_days where mid=? and source='refund_retry' and day=?",
                           [(mid,d) for d in attempts.keys()-remaining])
            db.executemany("insert or replace into source_days values(?,'refund_retry',?,'conflict',null,null,?)",
                           [(mid,d,ledger.stamp()) for d in sorted(conflicts)])
    if remaining:
        complete=sum(remaining.isdisjoint(ledger.dates(*w)) for w in plan[:MAX_WINDOWS])
        left=sum(1 for _ in windows({dt.date.fromisoformat(d) for d in remaining}))
        raise ledger.IncompleteCoverage(f'售后申请日待补 {len(remaining)} 天。本轮补齐 {complete} 批，'
                                        f'冲突 {blocked} 批，余 {left} 批，下轮优先补未查日期。')
