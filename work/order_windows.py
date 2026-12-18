"""Recheck whole business days when a rolling order count shifts during export."""
from collections import defaultdict, Counter
from contextlib import closing
import datetime as dt
import sqlite3

import business_ledger as ledger
import order_evidence as evidence
from payment_evidence import _daily, mixed_export_rows
from profit_import import beijing_time, check_trade_date, check_scope


def missing_coverage(root,mid,today,*,respect_interval=False):
    """Read back both order books. A request cooldown is never evidence of coverage."""
    if not all((root/f).is_file() for f in ('collection.db','pdd.db')):return True
    days=ledger.dates(today-dt.timedelta(days=89),today-dt.timedelta(days=1))
    with closing(ledger.connect(root,True)) as db:
        db.execute('attach database ? as mainshop',((root/'pdd.db').as_uri()+'?mode=ro',))
        db.execute('begin')
        tables={x[0] for x in db.execute("select name from main.sqlite_master where type='table'")}
        if respect_interval and 'source_state' in tables:
            request=db.execute("select stamp from source_state where mid=? and source='order_request'",(mid,)).fetchone()
            if request and dt.datetime.now(ledger.TZ)<ledger.next_request(request[0],ledger.ORDER_EXPORT_INTERVAL):
                return False
        if not {'source_days','parts'}<=tables:return True
        verified=ledger.verified_days(db,mid,'orders')
        now=ledger.stamp()
        if any((verified.get(d) or '')[:10]<=d or verified[d]>now for d in days):return True
        # Older exports could commit parts before rejecting a multi-line order.
        # An empty verified day needs no sale, but either book showing activity
        # requires a matching, covered result from both books.
        if not db.execute("select 1 from mainshop.sqlite_master where type='table' and name='p_sale'").fetchone():
            return True
        bounds=(mid,days[0],days[-1])
        active={d for d, in db.execute('''select day from parts where mid=? and day between ? and ?
            union select day from mainshop.p_sale where mid=? and day between ? and ?''',bounds+bounds)}
        from payment_evidence import missing_export
        if missing_export(db,mid,days,tables):return True
        if not active:return False
        parts=db.execute('select * from parts where mid=? and day between ? and ?',bounds)
        confirmed,_=ledger.reconcile_sales(db,mid,((r['sn'],r) for r in parts),active,attached=True)
        return not active.issubset(confirmed)


def candidate_days(rows):
    days=defaultdict(dict)
    seen=set()
    for row in rows:
        sn=row['订单号'].strip()
        if not sn or sn in seen:raise ValueError('订单号重复或为空，待核对商品行')
        seen.add(sn)
        when=check_trade_date(row)
        if not when:continue
        d=str(dt.datetime.fromisoformat(when).date())
        days[d][sn]=row
    return days


def signature(row):
    fields=('商品总价(元)','用户实付金额(元)','平台优惠折扣(元)','商家实收金额(元)')
    return (row['商品id'].strip(),row['样式ID'].strip(),int(row['商品数量(件)']),
            *(evidence.money(row,k) for k in fields))


def payment_signature(snapshot):
    # signature indices 4 and 5 are buyer payments and platform coupons.
    # Keep all source values so a receipt revision still blocks replacement.
    return {sn: (*sig, sig[4]+sig[5] if None not in sig[4:6] else None)
            for sn,sig in snapshot.items()}


def decide(previous,rows,official,verified):
    """Never accept a partial export as a replacement for a known order or amount."""
    if not official or None in official:
        return '保留' if verified and rows==previous else '待核'
    def matches(snapshot):
        return (len(snapshot)==official[0] and all(r[-1] is not None for r in snapshot.values())
                and sum(r[-1] for r in snapshot.values())==official[1])
    if matches(rows) and all(rows.get(k)==old for k,old in previous.items()):
        return '一致' if verified and rows==previous else '可补'
    if verified and matches(previous) and all(previous.get(k)==v for k,v in rows.items()):return '沿用'
    return '待核'


def outside_count(folder,mid,rows,lo,hi,expected):
    """Use the existing order file only after the normal whole-file checks have run."""
    from ledger_import import order_snapshot
    if type(expected) is not int or expected<0:raise ValueError('全店订单笔数无效')
    check_scope(mid, rows, lo, hi)
    with closing(ledger.connect(folder)) as db:
        evidence.init(db)
        states=dict(db.execute('select sn,status from parts where mid=?',(mid,)))
        prior=db.execute('select sn,day,gid,sku,qty,total,paid,platform,received from parts where mid=?',(mid,)).fetchall()
        by_sn={r['订单号'].strip():r for r in rows}
        if expected in (len(rows),len(by_sn)) and all(x[0] in by_sn for x in prior if x[1] and lo<=x[1]<=hi):
            return False
        # Aggregate payment totals cannot prove a different set of deals.
        # Only a one-to-one, same-day export can fill a rolling-count gap.
        ambiguous = set()
        seen = Counter(r['订单号'].strip() for r in rows)
        for row in rows:
            deal = check_trade_date(row)[:10]
            paid = (beijing_time(row.get('支付时间')) or '')[:10]
            if paid != deal or seen[row['订单号'].strip()] > 1:
                ambiguous.update((deal, paid))
        days=candidate_days([r for r in rows if seen[r['订单号'].strip()]==1])
        previous=defaultdict(dict)
        known={}
        for sn,d,*values in prior:
            if not d:continue
            if sn in known:ambiguous.update((known[sn], d))
            known[sn]=d
            previous[d][sn]=tuple(values)
        verified={d for d,s in ledger.verified_days(db,mid,'orders').items() if s[:10]>d}
        has_payment = bool(rows) and all('支付时间' in row for row in rows)
        tables={r[0] for r in db.execute("select name from main.sqlite_master where type='table'")}
        split={d for d,_ in mixed_export_rows(db,mid,lo,hi,tables)} if has_payment else set()
        with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as main:
            raw = _daily(main, mid, lo, hi, folder)
            ledger_rows=defaultdict(dict)
            for sn,d,amount in main.execute('select sn,day,income from p_sale where mid=? and day between ? and ?',(mid,lo,hi)):
                if sn in ledger_rows[d]:ambiguous.add(d)
                ledger_rows[d][sn]=amount
        results=defaultdict(list)
        for d in ledger.dates(dt.date.fromisoformat(lo),dt.date.fromisoformat(hi)):
            new={sn:signature(r) for sn,r in days[d].items()}
            if (d in ambiguous or any(known.get(sn,d)!=d or None in sig or sig[2]<=0 for sn,sig in new.items())
                    or {sn:x[-1] for sn,x in previous[d].items()}!=ledger_rows[d]):
                results['待核'].append(d)
                continue
            if d in verified and new.keys() < previous[d].keys() and all(
                    previous[d][sn] == value for sn, value in new.items()):
                # The new file omits old deals. Retain the verified snapshot
                # without claiming that this export verified the missing lines.
                results['沿用'].append(d)
                continue
            result=decide(payment_signature(previous[d]),payment_signature(new),raw.get(d),d in verified)
            if result=='一致' and (d in split or any(states.get(sn)!=r['订单状态'].strip()
                                                    for sn,r in days[d].items())):
                result='可补'
            results[result].append(d)
    if rows or results['可补']:
        order_snapshot(folder, mid, rows, lo, hi, payments=has_payment, covered=results['可补'])
    unresolved=results['待核']
    retained=results['保留']+results['沿用']
    note=f"滚动列表 {expected} 笔，导出 {len(rows)} 笔。逐日一致 {len(results['一致'])} 天，补齐 {len(results['可补'])} 天。"
    if retained:note+=f"沿用完整记录 {len(retained)} 天（{', '.join(retained[:3])}）。"
    if unresolved:note+=f"待核 {len(unresolved)} 天。"
    ledger.mark(folder,mid,'order_window','error' if unresolved else 'retained',note)
    if unresolved:raise ValueError('滚动订单报表存在待核日期，保留原始记录')
    return True
