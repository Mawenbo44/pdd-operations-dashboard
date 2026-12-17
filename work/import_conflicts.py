"""Preserve rejected official revisions separately from the last accepted snapshots."""
from dataclasses import dataclass
import json

from business_ledger import stamp

PAYMENT_CONFLICT = '历史支付凭据冲突'
SALE_REVISION = '历史实收、成交日或商品变化'


def pending_days(db, mid, source):
    return {r[0] for r in db.execute("""select distinct day from import_conflicts
        where mid=? and source=? and resolved is null""", (mid, source))}


def pending_payments(db, mid):
    return {r[0] for r in db.execute('''select distinct item from import_conflicts
        where mid=? and source='orders' and reason=? and resolved is null''', (mid, PAYMENT_CONFLICT))}


def init(db):
    db.execute("""create table if not exists import_conflicts(
        mid integer not null, source text not null, item text not null, sn text not null,
        day text not null, reason text not null, previous text not null, proposed text not null,
        detected text not null, attempt text not null, resolved text)""")
    db.execute("""create unique index if not exists open_import_conflicts
        on import_conflicts(mid,source,item,day,reason,previous,proposed) where resolved is null""")


def read(db, mid, *, receipt_changes=None):
    """Read only. Older collection databases have no conflict log."""
    affected = {'orders': {}, 'refunds': {}}
    if not db.execute("select 1 from sqlite_master where type='table' and name='import_conflicts'").fetchone():
        return affected
    for source, day, sn, reason, previous, proposed in db.execute(
            """select source,day,sn,reason,previous,proposed from import_conflicts
               where mid=? and resolved is null order by rowid""", (mid,)):
        affected[source].setdefault(day, set()).add(sn)
        if receipt_changes is not None and source == 'orders' and reason == SALE_REVISION:
            try:
                old, new = json.loads(previous), json.loads(proposed)
            except (TypeError, ValueError):
                continue
            if (all(isinstance(v, list) and len(v) == 3 and type(v[2]) is int for v in (old, new))
                    and old[2] != new[2]):
                cents = abs(old[2] - new[2])
                receipt_changes[day, sn] = f'实收修订待核，差额 {cents//100}.{cents%100:02d} 元'
    return affected


@dataclass(frozen=True)
class Conflict:
    item: str
    sn: str
    days: set
    reason: str
    previous: object
    proposed: object


def update(db, mid, source, accepted, conflicts):
    """Called within the import transaction. An omission never resolves an old conflict."""
    now = stamp()
    if accepted:
        pending = {r[0] for r in db.execute("""select distinct item from import_conflicts
            where mid=? and source=? and resolved is null""", (mid, source))}
        db.executemany("""update import_conflicts set resolved=?
            where mid=? and source=? and item=? and resolved is null""",
            [(now, mid, source, key) for key in pending.intersection(accepted)])
    for issue in conflicts:
        old, new = (json.dumps(v, ensure_ascii=False, sort_keys=True) for v in (issue.previous, issue.proposed))
        db.executemany("""insert into import_conflicts values(?,?,?,?,?,?,?,?,?,?,NULL)
            on conflict do update set attempt=excluded.attempt""",
            [(mid, source, issue.item, issue.sn, day, issue.reason, old, new, now, now)
             for day in issue.days if day])
    # Preserve the last successful coverage and timestamp as evidence only.
    db.execute("""insert into source_days(mid,source,day,status,attempt)
        select distinct mid,source,day,'partial',? from import_conflicts
        where mid=? and source=? and resolved is null
        on conflict(mid,source,day) do update set status='partial',attempt=excluded.attempt""",
        (now, mid, source))
