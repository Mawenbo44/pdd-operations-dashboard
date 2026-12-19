"""Resolve posted debits against the issuing shop's official after-sale cases."""
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import re
import sqlite3

import business_ledger as ledger
from order_evidence import (FINAL_WITHOUT_REFUND, REFUND_FIELDS, case_row, carry_pending_coupon,
                            disputed_coupons, orphan_rows)
from profit_import import upsert_refunds, verify_mall
from profit_store import shop, has_table, read_book
from refund_links import reconcile, verified_order_ids

ENDPOINT = '/mercury/mms/afterSales/queryList'
MAX_ORDERS = 12
ORDER_SN = re.compile(r'[0-9]{6}-?[0-9]{12,20}')


def init(db):
    db.execute("""create table if not exists refund_rechecks(
        mid integer, sn text, checked text, status text, primary key(mid,sn))""")


def candidates(db, mid, first, last):
    """Only look up actual negative principal from a reconciled, closed cash day."""
    closed = {day for day, at in ledger.verified_days(db, mid, 'bills').items() if at and at[:10] > day}
    pending = {}
    for row in db.execute("""
            select b.* from bills b
            where b.mid=? and b.day between ? and ? and b.kind='退款' and b.detail='退款'
            and b.amount<0 and b.sn<>'' and b.bid<>''
            order by b.day,b.sn""", (mid, str(first), str(last))):
        if (row['day'] in closed and type(row['amount']) is int and not ledger.is_shipping_compensation(row)
                and ORDER_SN.fullmatch(row['sn'])):
            pending.setdefault(row['sn'], row['day'])
    # An earlier successful case may explain only one of several postings.
    # Match the whole retained order, including prior-window debits, before
    # spending any of the daily lookup budget. Do not split a verified refund.
    keys=list(pending)
    for i in range(0,len(keys),400):
        batch=keys[i:i+400]
        scope=' where mid=? and sn in ('+','.join('?'*len(batch))+')'
        cases=list(db.execute('select * from cases'+scope+" and status='退款成功'",(mid,*batch)))
        if not cases:continue
        bills=list(db.execute('select * from bills'+scope+" and (kind='退款' or detail='退款退优惠券')",
                              (mid,*batch)))
        links=reconcile(cases,bills,closed)
        for sn in verified_order_ids(cases,bills,links,closed):
            pending.pop(sn,None)
    return pending


def _save(folder, mid, sn, items):
    """Commit both ledgers together. A single-order lookup never proves a whole day."""
    if not items:
        return 0
    stamp = ledger.stamp()
    records = {}
    cases = []
    for item in items:
        verify_mall(item,mid)
        ref = str(item.get('id') or '').strip()
        if not ref or ref in records or item.get('orderSn') != sn:
            raise ValueError('跨期售后编号或订单号不匹配')
        record = {key: item.get(key) for key in REFUND_FIELDS}
        row = case_row(mid, ref, record, stamp)
        records[ref] = record
        if row[10] == '退款成功':
            cases.append(row)
    if not cases:
        return 0
    success = {row[1]: records[row[1]] for row in cases}
    main = (Path(folder)/'pdd.db').resolve().as_uri()+'?mode=rw'
    aux = (Path(folder)/'collection.db').resolve().as_uri()+'?mode=rw'
    with closing(sqlite3.connect(main, uri=True, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("attach database ? as evidence", (aux,))
        db.execute('begin immediate')
        if shop(db) != mid or not has_table(db, 'p_ref'):
            raise ValueError('跨期售后店铺或账本不符')
        confirmed = {ref:(day,cents) for ref,day,cents in db.execute(
            """select ref,day,cents from p_ref where mid=? and sn=?
               and status='退款成功' and day is not null""", (mid, sn))}
        history={r[0] for r in db.execute("""select ref from evidence.cases where mid=? and sn=?
                           and status='退款成功' and day is not null""",(mid,sn))}
        if (confirmed.keys() | history) - success.keys():
            raise ValueError('对应订单的历史成功售后未完整返回')
        if success.keys() & disputed_coupons(db, mid, attached=True):
            return 0  # Only a complete report can resolve a recorded revision.
        additions=[]
        for row in cases:
            if row[1] in confirmed and confirmed[row[1]] != row[4:6]:
                raise ValueError('已确认退款发生变化，保留上次快照并等待复核')
            old = db.execute("""select sn,opened,day,amount,qty,kind,status,coupon,checked
                                from evidence.cases where mid=? and ref=?""", row[:2]).fetchone()
            if old and (tuple(old[:2]) != row[2:4] or
                        (old['day'] is not None and old[:8]!=row[2:7]+row[9:12])):
                raise ValueError('原售后单与跨期证据冲突')
            if old and old['day'] is None and old['coupon'] is not None:
                row = carry_pending_coupon(row, old['coupon'], old['checked'])
                if row[11] != old['coupon']:
                    raise ValueError('跨期退券金额与原售后冲突')
                success[row[1]]['returnCouponAmount'] = row[11]
            if not old or old['day'] is None:
                additions.append(row)
        new_refs=success.keys()-(confirmed.keys() & history)
        if not new_refs:
            return 0
        closed = {day for day,at in db.execute("""
            select day,stamp from evidence.source_days s where s.mid=? and s.source='bills'
            and s.status='complete'
            and s.n=(select count(*) from evidence.bills b where b.mid=s.mid and b.day=s.day)""", (mid,))
                  if (seen:=ledger.observed_stamp(at)) and day<seen[:10] and seen<=stamp}
        bills = list(db.execute("select * from evidence.bills where mid=? and sn=?", (mid, sn)))
        db.executemany("insert or replace into evidence.cases values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", additions)
        saved = list(db.execute("""select * from evidence.cases where mid=? and sn=?
                and status='退款成功'""", (mid, sn)))
        links = reconcile(saved, bills, closed)
        if sn not in verified_order_ids(saved, bills, links, closed):
            db.rollback()
            return 0
        # Preserve previously verified rows, timestamps and original payloads.
        upsert_refunds(db, mid, {ref:row for ref,row in success.items() if ref not in confirmed})
        db.execute("""create table if not exists profit_source(shop integer,kind text,id text,data text,
                     primary key(shop,kind,id))""")
        db.executemany("insert or replace into profit_source values(?,'refunds',?,?)",
                       ((mid, ref, json.dumps(record, ensure_ascii=False)) for ref, record in success.items()
                        if ref in new_refs))
        return len(new_refs)


def _lookup(cdp, mid, sn):
    from collect_details import post, resolve_mall_id
    resolve_mall_id(cdp, [], mid)
    result = post(cdp, '新店铺', ENDPOINT,
                  dict(orderByCreatedAtDesc=True, searchText=sn, pageNumber=1, pageSize=50),
                  lambda r: isinstance(r, dict) and isinstance(r.get('list'), list) and type(r.get('total')) is int, mid=mid)
    resolve_mall_id(cdp, [], mid)
    # Stop immediately if the filter is ignored. Never page through unrelated orders.
    verify_mall(result,mid)
    rows = result['list']
    refs=set()
    for row in rows:
        verify_mall(row,mid)
        ref=str(row.get('id') or '').strip()
        if not ref or ref in refs:raise ValueError('跨期售后编号缺失或重复')
        refs.add(ref)
    if not 0 <= result['total'] == len(rows) <= 50 or any(r.get('orderSn') != sn for r in rows):
        raise ValueError('售后查询未返回限定订单的完整结果')
    return rows


def _older_applications(db,mid,today,cache):
    """An old application may still close now. Never request its entire application day."""
    first=str(today-dt.timedelta(days=89))
    def relevant(opened,closed,status):
        return opened<first and ((not closed and status not in FINAL_WITHOUT_REFUND) or (closed or '')>=first)
    follow={}
    live={ref:r for ref,r in (cache or {}).get('refunds',{}).items() if relevant(r[0],r[1],r[4])}
    verified=ledger.verified_days(db,mid,'refunds')
    for ref,sn,opened,closed,status in db.execute("""select ref,sn,opened,day,status
            from evidence.cases where mid=? and opened<?""",(mid,first)):
        prior=live.pop(ref,None)
        if prior and (prior[0],prior[2])!=(opened,sn):
            raise ValueError('跨期售后申请日或订单号变化')
        if not closed and status not in FINAL_WITHOUT_REFUND and (verified.get(opened) or '')[:10]<str(today):
            follow.setdefault(sn,{})[ref]=opened
    for r in orphan_rows(db,mid):
        if relevant(r[3],r[4],r[10]):
            follow.setdefault(r[2],{})[r[1]]=r[3]
    for ref,(opened,_,sn,_,_) in live.items():
        follow.setdefault(sn,{})[ref]=opened
    return follow


def _follow(folder,mid,sn,expected,rows,cache):
    """Only update known applications and never grant closed-day coverage."""
    from incremental_profit import save_cache
    from ledger_import import refund_snapshot
    items={}
    updates={}
    finished=True
    for row in rows:
        ref=str(row.get('id') or '').strip()
        if ref not in expected:continue
        item={k:row[k] for k in REFUND_FIELDS if k in row}
        r=case_row(mid,ref,item,None)
        if ref in items or (r[2],r[3])!=(sn,expected[ref]):
            raise ValueError('跨期售后编号、订单或申请日不符')
        if not r[4] and r[10] not in FINAL_WITHOUT_REFUND:finished=False
        prior=(cache or {}).get('refunds',{}).get(ref)
        current=[r[3],r[4],r[2],r[5],r[10]]
        if prior and prior!=current:
            if prior[4]=='退款成功' or (prior[0],prior[2])!=(r[3],sn):
                raise ValueError('跨期售后与已记录增量不符')
            updates[ref]=current
        items[ref]=item
    if items.keys()!=expected.keys():
        raise ValueError('跨期售后缺少原申请记录')
    refund_snapshot(folder,mid,items,None,None)
    if updates:
        cache['refunds'].update(updates)
        save_cache(Path(folder),cache)
    return len(items) if finished else 0


def collect(folder, cdp, mid, first, last, *, bound_shop=None):
    """Run after the normal application-date list and bank statements, under the shop lock."""
    today = dt.datetime.now(ledger.TZ).date()
    # Normal runs pass today-89. An explicit retry after midnight may include
    # the oldest day of the previous run, still within 90 finalized dates.
    first = max(first, today-dt.timedelta(days=90))
    last = min(last, today-dt.timedelta(days=1))
    result = dict(requested=0, matched=0, cases=0, remaining=0)
    if first > last:
        return result
    if bound_shop is not None and (int(bound_shop['mall_id'])!=mid or not bound_shop.get('cdp_port')):
        raise ValueError('跨期售后绑定店铺不符')
    with closing(ledger.connect(folder)) as db:
        init(db)
        from incremental_profit import read_cache
        pending = candidates(db, mid, first, last)
        cache=read_cache(Path(folder),mid)
        with closing(read_book(Path(folder)/'pdd.db')) as origin:
            origin.execute('attach database ? as evidence',((Path(folder)/'collection.db').resolve().as_uri()+'?mode=ro',))
            origin.execute('begin')
            if shop(origin)!=mid or any(has_table(origin,t) for t in ('cases','source_days','import_conflicts')):
                raise ValueError('跨期售后店铺不符')
            older=_older_applications(origin,mid,today,cache)
        def save(sn,rows):
            n=_save(folder,mid,sn,rows)
            if not n and bound_shop is not None:
                from refund_batch import recover_cash
                if recover_cash(folder,db,cdp,bound_shop,mid,first,today,sn,rows):
                    n=_save(folder,mid,sn,rows)
            return n
        if bound_shop is not None and len(pending)>MAX_ORDERS:
            from refund_batch import prior_groups
            groups=prior_groups(folder,db,cdp,bound_shop,mid,
                                {sn:d for sn,d in pending.items() if sn not in older},first,today,MAX_ORDERS)
            for sn,rows in groups.items():
                saved=save(sn,rows)
                if saved:
                    result['cases']+=saved
                    result['matched']+=1
            if groups:
                pending=candidates(db,mid,first,last)
        result['remaining'] = len(pending.keys() | older.keys())
        if not result['remaining']:
            return result
        checked = dict(db.execute("select sn,checked from refund_rechecks where mid=?", (mid,)))
        budget = MAX_ORDERS - sum(t[:10] == str(today) for t in checked.values())
        # Closed debits have priority. Both paths share the per-shop daily
        # quota, and an order is never queried twice for different purposes.
        due = [sn for sn in pending.keys() | older.keys()
               if isinstance(sn,str) and ORDER_SN.fullmatch(sn) and checked.get(sn, '')[:10] < str(today)]
        due.sort(key=lambda sn: (sn not in pending, checked.get(sn, ''), pending.get(sn,''),sn))
        for sn in due[:max(0, budget)]:
            with db:
                db.execute("insert or replace into refund_rechecks values(?,?,?,'pending')",
                           (mid, sn, ledger.stamp()))
            result['requested'] += 1
            rows = _lookup(cdp, mid, sn)
            saved = (save(sn,rows) if sn in pending
                     else _follow(folder,mid,sn,older[sn],rows,cache))
            result['cases'] += saved
            if saved:
                result['matched'] += 1
                result['remaining'] -= 1
            with db:
                db.execute("update refund_rechecks set status=? where mid=? and sn=?",
                           ('matched' if saved else 'unresolved', mid, sn))
    print('跨期售后核实订单', result['matched'], '仍待核', result['remaining'], flush=True)
    return result
