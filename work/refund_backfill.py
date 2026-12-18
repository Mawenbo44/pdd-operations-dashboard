"""Resolve posted debits against the issuing shop's official after-sale cases."""
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import re
import sqlite3

import business_ledger as ledger
from order_evidence import REFUND_FIELDS, case_row
from profit_import import upsert_refunds
from profit_store import shop, has_table
from refund_links import reconcile, verified_order_ids

ENDPOINT = '/mercury/mms/afterSales/queryList'
MAX_ORDERS = 12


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
            and not exists (select 1 from cases c where c.mid=b.mid and c.sn=b.sn
                            and c.status='退款成功' and c.day is not null)
            order by b.day,b.sn""", (mid, str(first), str(last))):
        if (row['day'] in closed and type(row['amount']) is int and not ledger.is_shipping_compensation(row)
                and re.fullmatch(r'[0-9]{6}-?[0-9]{12,20}', row['sn'])):
            pending.setdefault(row['sn'], row['day'])
    return pending


def _save(folder, mid, sn, items):
    """Commit both ledgers together. A single-order lookup never proves a whole day."""
    if not items:
        return 0
    stamp = ledger.stamp()
    records = {}
    cases = []
    for item in items:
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
        confirmed = {r[0] for r in db.execute("""select ref from p_ref where mid=? and sn=?
                          and status='退款成功' and day is not null""", (mid, sn))}
        if confirmed - success.keys():
            raise ValueError('对应订单的历史成功售后未完整返回')
        if db.execute("""select 1 from evidence.cases where mid=? and sn=? and status='退款成功'
                         and day is not null""", (mid, sn)).fetchone():
            return 0
        for i,row in enumerate(cases):
            old = db.execute("select sn,opened,day,coupon,checked from evidence.cases where mid=? and ref=?", row[:2]).fetchone()
            if old and (tuple(old[:2]) != row[2:4] or old['day'] is not None):
                raise ValueError('原售后单与跨期证据冲突')
            if old and old['coupon'] is not None:
                if row[11] is None:
                    cases[i] = row[:11]+(old['coupon'],row[12],old['checked'])
                    success[row[1]]['returnCouponAmount'] = old['coupon']
                elif row[11] != old['coupon']:
                    raise ValueError('跨期退券金额与原售后冲突')
        closed = {day for day, in db.execute("""
            select day from evidence.source_days s where s.mid=? and s.source='bills'
            and s.status='complete' and substr(s.stamp,1,10)>s.day
            and s.n=(select count(*) from evidence.bills b where b.mid=s.mid and b.day=s.day)""", (mid,))}
        bills = list(db.execute("select * from evidence.bills where mid=? and sn=?", (mid, sn)))
        db.executemany("insert or replace into evidence.cases values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", cases)
        saved = list(db.execute("""select * from evidence.cases where mid=? and sn=?
                and status='退款成功'""", (mid, sn)))
        links = reconcile(saved, bills, closed)
        if sn not in verified_order_ids(saved, bills, links, closed):
            db.rollback()
            return 0
        count = upsert_refunds(db, mid, success)
        db.execute("""create table if not exists profit_source(shop integer,kind text,id text,data text,
                     primary key(shop,kind,id))""")
        db.executemany("insert or replace into profit_source values(?,'refunds',?,?)",
                       ((mid, ref, json.dumps(record, ensure_ascii=False)) for ref, record in success.items()))
        return count


def _lookup(cdp, mid, sn):
    from collect_details import post, resolve_mall_id
    resolve_mall_id(cdp, [], mid)
    result = post(cdp, '新店铺', ENDPOINT,
                  dict(orderByCreatedAtDesc=True, searchText=sn, pageNumber=1, pageSize=50),
                  lambda r: isinstance(r, dict) and isinstance(r.get('list'), list) and type(r.get('total')) is int)
    resolve_mall_id(cdp, [], mid)
    # Stop immediately if the filter is ignored. Never page through unrelated orders.
    rows = result['list']
    if not 0 <= result['total'] == len(rows) <= 50 or any(r.get('orderSn') != sn for r in rows):
        raise ValueError('售后查询未返回限定订单的完整结果')
    return rows


def collect(folder, cdp, mid, first, last):
    """Run after the normal application-date list and bank statements, under the shop lock."""
    today = dt.datetime.now(ledger.TZ).date()
    # Normal runs pass today-89. An explicit retry after midnight may include
    # the oldest day of the previous run, still within 90 finalized dates.
    first = max(first, today-dt.timedelta(days=90))
    last = min(last, today-dt.timedelta(days=1))
    result = dict(requested=0, matched=0, cases=0, remaining=0)
    if first > last:
        return result
    with closing(ledger.connect(folder)) as db:
        init(db)
        pending = candidates(db, mid, first, last)
        result['remaining'] = len(pending)
        if not pending:
            return result
        main = (Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro'
        with closing(sqlite3.connect(main, uri=True)) as origin:
            if shop(origin) != mid:
                raise ValueError('跨期售后店铺不符')
        checked = dict(db.execute("select sn,checked from refund_rechecks where mid=?", (mid,)))
        budget = MAX_ORDERS - sum(t[:10] == str(today) for t in checked.values())
        due = [sn for sn in pending if checked.get(sn, '')[:10] < str(today)]
        due.sort(key=lambda sn: (checked.get(sn, ''), pending[sn]))
        for sn in due[:max(0, budget)]:
            with db:
                db.execute("insert or replace into refund_rechecks values(?,?,?,'pending')",
                           (mid, sn, ledger.stamp()))
            result['requested'] += 1
            rows = _lookup(cdp, mid, sn)
            saved = _save(folder, mid, sn, rows)
            result['cases'] += saved
            if saved:
                result['matched'] += 1
                result['remaining'] -= 1
            with db:
                db.execute("update refund_rechecks set status=? where mid=? and sn=?",
                           ('matched' if saved else 'unresolved', mid, sn))
    print('跨期售后核实订单', result['matched'], '仍待核', result['remaining'], flush=True)
    return result
