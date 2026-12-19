"""Recover a backlog of closed refund debits without guessing an application date.

Only the order groups that can pass refund_backfill's normal posting proof
are eligible for import. The extra list is never an application-day snapshot.
"""
from collections import defaultdict
from contextlib import closing
import datetime as dt
from pathlib import Path

import business_ledger as ledger
from incremental_profit import midnight
from order_evidence import case_row, original_case, prepare_cases
from profit_store import has_table, read_book, shop


HORIZON = dt.timedelta(days=14)
DAY = dt.timedelta(days=1)


def _reserve(db, mid, source, today):
    """An interrupted network request still counts. No day coverage is written."""
    with db:
        db.execute('begin immediate')
        row = db.execute('select stamp from source_state where mid=? and source=?',(mid,source)).fetchone()
        if row and (ledger.observed_stamp(row[0]) or '')[:10] >= str(today):
            return False
        db.execute("insert or replace into source_state values(?,?,'requested',?,'')",
                   (mid,source,ledger.stamp()))
    return True


def _retained(db, origin, mid, groups, start, end):
    """Merge a different application window only from the original, matching case.

    Do not reconstruct a source payload from the amount or the summary table.
    Missing history inside the requested range is never repaired by this join.
    """
    raw = has_table(origin,'profit_source')
    for old in db.execute("select * from cases where mid=? and status='退款成功'",(mid,)):
        sn,ref = old['sn'],old['ref']
        if sn not in groups:
            continue
        if not old['opened']:
            groups.pop(sn)
            continue
        if start<=old['opened']<=end:
            if not any(str(item['id']).strip()==ref for item in groups[sn]):
                groups.pop(sn)
            continue
        if not raw:
            groups.pop(sn)
            continue
        row = origin.execute("""select p.data from profit_source p join p_ref r
                on r.mid=p.shop and r.ref=p.id where p.shop=? and p.kind='refunds' and p.id=?
                and r.sn=? and r.status='退款成功' and r.day=? and r.cents=?""",
                (mid,ref,sn,old['day'],old['amount'])).fetchone()
        item = original_case(mid,old,row[0]) if row else None
        if not item:
            groups.pop(sn)
            continue
        groups[sn].append(item)


def prior_groups(folder, db, cdp, bound, mid, pending, first, today, budget):
    """Read one bounded prior list only when per-order searches cannot clear the backlog."""
    if len(pending)<=budget:
        return {}
    from collect_details import resolve_mall_id
    from profit_collect import _pages
    from prior_receipts import originals
    with closing(read_book(Path(folder)/'pdd.db')) as origin:
        origin.execute('begin')
        if shop(origin)!=mid:
            raise ValueError('跨期售后账本店铺不符')
        # An application cannot predate the original sale. Do not query
        # older history to mask a missing normal application-day export.
        keys = set(pending)
        for conn,table in ((db,'parts'),(origin,'p_sale')):
            if has_table(conn,table):
                keys.difference_update(r[0] for r in conn.execute(
                    f'select sn from {table} where mid=? and day>=?',(mid,str(first))))
        if len(keys)<=budget:
            return {}
        prior = originals(db,mid,str(first))
        sold = [dt.date.fromisoformat(prior[sn]['day']) for sn in keys if sn in prior]
        # On first login the archive may still be in the export queue.
        if len(sold)<=budget and sum(pending[sn]<str(first+HORIZON) for sn in keys)<=budget:
            return {}
        start = max(first-HORIZON,min(sold)) if len(sold)==len(keys) else first-HORIZON
        end = first-DAY
        if not _reserve(db,mid,'refund_batch_request',today):
            return {}
        resolve_mall_id(cdp,[],mid)
        items = _pages(cdp,bound,mid,midnight(start),midnight(first)-1)
        resolve_mall_id(cdp,[],mid)
        rows,_ = prepare_cases(mid,items,start,end)
        groups = defaultdict(list)
        for ref,r in rows.items():
            if r[2] in keys and r[10]=='退款成功':
                groups[r[2]].append(items[ref])
        _retained(db,origin,mid,groups,str(start),str(end))
    return groups


def recover_cash(folder, db, cdp, bound, mid, first, today, sn, items):
    """A second claim can need an earlier debit. Only read a real missing close day."""
    claims = [case_row(mid,str(item['id']),item,None) for item in items]
    claims = [r for r in claims if r[10]=='退款成功' and r[2]==sn]
    if len(claims)<2 or not any(r[4]>=str(first) for r in claims):
        return False
    dates = {r[4] for r in claims if str(first-HORIZON)<=r[4]<str(first)}
    if not dates:
        return False
    def closed_days():
        return {day for day,seen in ledger.verified_days(db,mid,'bills').items() if day<seen[:10]}
    closed = closed_days()
    dates.difference_update(closed)
    if not dates:
        return False
    totals = list(db.execute("""select * from bills where mid=? and sn=?
                  and (kind='退款' or detail='退款退优惠券')""",(mid,sn)))
    if any(type(b['amount']) is not int or b['amount']>=0 for b in totals):
        return False
    # Count principals separately. An earlier intraday read is not a close,
    # and a separate coupon can equal the missing debit to the cent.
    posted = [b for b in totals if b['day'] in closed and not ledger.is_shipping_compensation(b)]
    principal = [b for b in posted if b['kind']=='退款' and b['detail']=='退款']
    coupons = [b for b in posted if b['detail']=='退款退优惠券']
    # Only choose a day to read here. The full posting proof still runs after it.
    if (len(principal)>=len(claims) and sum(r[5] for r in claims)<=-sum(b['amount'] for b in posted)
            and sum(r[11] or 0 for r in claims)<=-sum(b['amount'] for b in coupons)):
        return False
    if not _reserve(db,mid,'refund_cash_request',today):
        return False
    day = dt.date.fromisoformat(max(dates))
    ledger.collect_cash(folder,cdp,mid,bound['cdp_port'],day,day)
    return str(day) in closed_days()
