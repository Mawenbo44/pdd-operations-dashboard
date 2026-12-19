"""Bounded recovery of closed application days, independent from debit-by-order lookups."""
from collections import Counter
from contextlib import closing
import datetime as dt
from pathlib import Path

import business_ledger as ledger
from order_evidence import orphan_cases
import profit_store

DAY = dt.timedelta(days=1)
MAX_WINDOWS = 12
WINDOW_DAYS = 14
FINAL = ('退款关闭', '确认完成补寄', '已关闭', '已完成')


def due(folder, mid, today):
    """Check both books, including positive evidence for zero-application days."""
    root = Path(folder)
    path = root/'collection.db'
    if path.is_symlink() or not path.is_file():
        raise ValueError('售后凭据库不可用')
    days = ledger.dates(today-89*DAY, today-DAY)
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
        for opened, status, completed, same in db.execute("""
                select c.opened,c.status,c.day,
                    (c.sn,c.status,c.day,c.amount,coalesce(c.kind,'')) is
                    (p.sn,p.status,p.day,p.cents,p.kind)
                from evidence.cases c left join main.p_ref p on p.mid=c.mid and p.ref=c.ref
                where c.mid=? and c.opened<?""", (mid, str(today))):
            counts[opened] += 1
            if not same or (not completed and status not in FINAL and
                            (closed.get(opened) or '')[:10] < str(today)):
                needed.add(opened)
        needed.update(row[2] for row in orphan_cases(db,mid) if row[2] < str(today))
        needed.update(day for day in days if (closed.get(day) or '')[:10] <= day
                      or loaded.get(day) != counts[day])
        if db.execute("select 1 from evidence.sqlite_master where name='import_conflicts'").fetchone():
            # A revised amount can affect both its opening and completion dates.
            needed.update(opened for opened, in db.execute("""select distinct c.opened
                from evidence.import_conflicts i join evidence.cases c on c.mid=i.mid and c.ref=i.item
                where i.mid=? and i.source='refunds' and i.resolved is null and c.opened<?""",
                (mid,str(today))))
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
    from incremental_profit import midnight
    from ledger_import import RefundConflict, refund_snapshot
    from profit_collect import _pages
    if (Path(folder)/'pdd.db').resolve() != Path(profit_store.DB).resolve() or int(shop['mall_id']) != mid:
        raise ValueError('售后补采店铺不符')
    pending = due(folder, mid, today)
    if not pending:
        return
    conflict = False
    for index, (first,last) in enumerate(windows(pending)):
        if index >= MAX_WINDOWS:
            break
        resolve_mall_id(cdp, [], mid)
        rows = _pages(cdp, shop, mid, midnight(first), midnight(last+DAY)-1)
        try:
            refund_snapshot(folder, mid, rows, first, last)
        except RefundConflict:
            # A disputed record is local to its window. Authentication, shop
            # identity, page integrity and database failures still stop now.
            conflict = True
    if due(folder, mid, today) or conflict:
        raise ValueError('售后申请日仍缺完整凭据，保留已采结果')
