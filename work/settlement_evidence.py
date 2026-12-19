"""Reconcile booked sales with independent, closed statement credits. All amounts in fen."""
from collections import Counter, defaultdict
import datetime as dt

from cash_rules import classify, RECEIPT, COUPON_IN, SPLIT, order_posting
from marketing_subsidies import identifier
from receivable_check import receipt_evidence


def _positive_ints(*values):
    return all(type(x) is int and x >= 0 for x in values)


def _credits(bills, wanted, closed):
    """Consume each statement ID once. Invalid legs must not disappear from a sum."""
    ids = Counter(r['bid'] for r in bills)
    groups = defaultdict(list)
    invalid = set()
    for bill in bills:
        sn = bill['sn']
        if sn not in wanted:
            continue
        kind, detail, text = (bill[k] for k in ('kind','detail','description'))
        rule = classify(sn, bill['amount'], kind, detail, text)
        if rule.leg == 'unknown' and kind in ('交易收入','优惠券结算'):
            invalid.add(sn)
        if rule not in (RECEIPT, COUPON_IN):
            continue
        bid = bill['bid']
        if not identifier(bid) or ids[bid] != 1 or bill['day'] not in closed:
            invalid.add(sn)
        groups[sn].append((bill['day'], rule.label, bill['amount'], bid, text))
    for sn in invalid:
        groups.pop(sn, None)
    return groups


def _covered(start,through,closed):
    # A missing intervening statement could contain another credit or reversal.
    try:
        day = dt.date.fromisoformat(start)
        end = dt.date.fromisoformat(through)
    except (TypeError,ValueError):
        return False
    return (0 <= (end-day).days <= 365 and
            all(str(day+dt.timedelta(days=i)) in closed for i in range((end-day).days+1)))


def _tied(line, entries, closed):
    buyer, coupon, gross = (line[k] for k in ('paid','platform','received'))
    if (not identifier(line['sn']) or not line['day'] or not _positive_ints(buyer,coupon,gross)
            or not gross or buyer+coupon != gross or not entries):
        return False
    if receipt_evidence(line, entries, closed) != (gross, ''):
        return False
    return _covered(line['day'],max(x[0] for x in entries),closed)


def split_expenses(bills, parts, closed, orders):
    """A signed share paid out after gross collection is an expense exactly once."""
    deductions = defaultdict(list)
    for bill in bills:
        if bill['kind'] == '分账':
            deductions[bill['sn']].append(bill)
    if not deductions:
        return set()
    ids=Counter(b['bid'] for b in bills)
    entries = _credits(bills, deductions, closed)
    shops=defaultdict(set)
    for bill in bills:
        if bill['sn'] in deductions and bill['kind'] in ('交易收入','优惠券结算','分账'):
            shops[bill['sn']].add(bill['mid'])
    eligible = set()
    for sn, group in deductions.items():
        lines = parts.get(sn, ())
        if len(lines)!=1:
            continue
        line=lines[0]
        if (line['sn']!=sn or line['day'] not in orders or shops[sn]!={line['mid']}
                or not _tied(line,entries.get(sn),closed)):
            continue
        # A late coupon leg is fine. Validate the entire set of debits before
        # recognizing any one of them, including shares paid on a later day.
        first=min(e[0] for e in entries[sn])
        if any(not identifier(b['bid']) or ids[b['bid']]!=1 or b['day'] not in closed
               or b['day']<first or classify(sn,b['amount'],b['kind'],b['detail'],b['description'],
                                            split_verified=True)!=SPLIT for b in group):
            continue
        if (-sum(b['amount'] for b in group)<=line['received']
                and _covered(line['day'],max(b['day'] for b in group),closed)):
            eligible.update(b['bid'] for b in group)
    return eligible


def _reversals(folder,mid,cache,lines,bills,closed):
    """Never mistake a missing, incomplete or invalid credit for a full refund."""
    from contextlib import closing
    from pathlib import Path
    import sqlite3
    from business_ledger import enrich
    unshipped={r['sn'] for r in lines if r['state']=='未发货，退款成功'}
    if not unshipped:return set()
    # A bills-only comparison lacks the sale and refund history needed for
    # this exception. Do not synthesize missing incremental evidence.
    if cache is not None and not {'mid','since','through','sales','refunds','bills'}<=cache.keys():
        return set()
    debited={}
    for bill in bills:
        sn=bill['sn']
        if sn not in unshipped:continue
        if bill['kind']=='退款' or bill['detail']=='退款退优惠券':
            if not order_posting(bill['amount'],bill['kind'],bill['detail'],bill['description']):continue
            debited[sn]=max(debited.get(sn,''),bill['day'])
        elif bill['kind'] in ('交易收入','优惠券结算') or bill['amount'] is None or bill['amount']>0:
            unshipped.discard(sn)
    for day,sn,value,kind,detail,_ in (cache or {}).get('bills',{}).values():
        if sn in unshipped and (type(value) is not int or value>0 or day not in closed):
            unshipped.discard(sn)
    if not unshipped.intersection(debited):return set()
    with closing(sqlite3.connect((Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as sales:
        sales.row_factory=sqlite3.Row
        sales.execute('begin')
        verified=enrich(cache,folder,mid,sales_db=sales,_care_only=True)
    result=set()
    for line in lines:
        sn=line['sn']
        if sn not in unshipped or sn not in verified or sn not in debited:continue
        identity,day,buyer,coupon=verified[sn]
        if (identity==[line['day'],line['income'],line['qty']]
                and (buyer,coupon)==(line['buyer'],line['coupon'])
                and _covered(line['day'],max(day,debited[sn]),closed)):
            result.add(sn)
    return result


def _partition(rows,voided):
    actual=[r for r in rows if r['sn'] not in voided]
    refunds=[r for r in rows if r['sn'] in voided]
    return dict(orders=len(rows),buyer=sum(r['buyer'] for r in actual),coupon=sum(r['coupon'] for r in actual),
                voidOrders=len(refunds),voidBuyer=sum(r['buyer'] for r in refunds),voidCoupon=sum(r['coupon'] for r in refunds))


def settled_days(db, mid, candidates, cache, today, *, folder, source, conflicts):
    """Prove actual gross revenue, never explain a platform metric by subtraction.

    Call after checking both sale ledgers and before publishing a day's proof.
    Verify each linked order once, then partition by payment date and deal date.
    """
    if not candidates:
        return {}
    from business_ledger import bill_conflicts, stamp, verified_days
    from import_conflicts import read
    tables={r[0] for r in db.execute("select name from main.sqlite_master where type='table'")}
    if not {'payment_orders','payment_terms','parts','source_days','bills'}<=tables:
        return {}
    required = {'mid','sn','day','status','qty','paid','platform','received','total','checked'}
    if not required<={x[1] for x in db.execute('pragma table_info(parts)')}:
        return {}
    now=stamp()
    closed={day for day,t in verified_days(db,mid,'bills').items() if day<today and day<t[:10] and t<=now}
    bills=list(db.execute('select * from bills where mid=?',(mid,)))
    closed-=bill_conflicts(bills,(cache or {}).get('bills',{}),closed)
    manifest={d:(n,t) for d,n,t in db.execute("""select day,n,stamp from source_days
        where mid=? and source='payments' and status='complete'""",(mid,))}
    disputed=read(db,mid)['orders']
    wanted={day for day,r in candidates.items() if day in closed and day not in disputed
            and manifest.get(day)==(r['paidOrders'],r['checked'])}
    if not wanted:
        return {}
    groups=defaultdict(list)
    lines=[]
    by_sn=Counter()
    from order_bundles import verified_rows
    carts=verified_rows(db,mid,folder)
    for line in db.execute("""select p.*,o.paid_at,o.deal_at,o.buyer,o.platform as coupon,o.income,
                o.status as state,o.checked as paid_checked,t.freight,t.discount,t.checked as terms_checked,
                s.stamp as order_checked
            from payment_orders o left join parts p using(mid,sn) left join payment_terms t using(mid,sn)
            left join source_days s on s.mid=p.mid and s.day=p.day and s.source='orders'
            where o.mid=? and (substr(o.paid_at,1,10) between ? and ?
                               or substr(o.deal_at,1,10) between ? and ?)""",
                           (mid,min(wanted),max(wanted),min(wanted),max(wanted))):
        paid=(line['paid_at'] or '')[:10]
        sold=(line['deal_at'] or '')[:10]
        if {paid,sold}.isdisjoint(wanted):continue
        if line['sn'] in carts:
            if by_sn[line['sn']]:continue
            line={**line,**carts[line['sn']]}
        for day in {paid,sold} & wanted:groups[day].append(line)
        lines.append(line)
        by_sn[line['sn']]+=1
    entries=_credits(bills,by_sn,closed)
    voided=_reversals(folder,mid,cache,lines,bills,closed)
    booked_days={d for d,t in verified_days(db,mid,'orders').items() if d<t[:10] and t<=now}
    eligible={day for day,r in source.items() if r.get('dealVerified') is True
              and day in booked_days and day<today and day not in disputed and day not in conflicts
              and manifest.get(day)==(r.get('paidOrders'),r.get('checked'))}
    def valid(line):
        sn=line['sn']
        paid=(line['paid_at'] or '')[:10]
        sold=(line['deal_at'] or '')[:10]
        return (identifier(sn) and by_sn[sn]==1 and line['mid']==mid and line['day']==sold
                and {paid,sold}<=eligible and line['paid_at']<=line['deal_at']
                and line['status'] and line['state']==line['status']
                and source[sold]['checked']==line['paid_checked']==line['terms_checked']==line['checked']==line['order_checked']
                and type(line['qty']) is int and line['qty']>0
                and (line['paid'],line['platform'],line['received'])==(line['buyer'],line['coupon'],line['income'])
                and _positive_ints(line['buyer'],line['coupon'],line['income'],line['total'],line['freight'],line['discount'])
                and line['buyer']+line['coupon']==line['income']>0
                and line['total']+line['freight']-line['discount']==line['income']
                and (sn in voided or _tied(line,entries.get(sn),closed)))
    result={}
    for day in wanted:
        info,group=candidates[day],groups[day]
        if not group or not all(valid(r) for r in group):continue
        booked=[r for r in group if r['day']==day]
        same=[r for r in booked if r['paid_at'][:10]==day]
        prior=[r for r in booked if r['paid_at'][:10]!=day]
        later=[r for r in group if r['day']!=day]
        if (len(same),len(prior),len(later))!=(info['sameDay'],info['priorPaid'],info['laterDeals']):continue
        totals=Counter()
        for line in booked:
            for _,label,value,*_ in entries.get(line['sn'],()):
                totals[label]+=value
        proof=dict(day=day,orders=len(booked),buyer=totals[RECEIPT.label],coupon=totals[COUPON_IN.label],
                   total=sum(r['income'] for r in booked),reported=info['settlementCandidate'],
                   goods=sum(r['total'] for r in booked),freight=sum(r['freight'] for r in booked),
                   discount=sum(r['discount'] for r in booked),checked=info['checked'])
        if prior or later or any(r['sn'] in voided for r in group):
            proof['bridge']={key:_partition(rows,voided) for key,rows in (
                ('sameDay',same),('priorPaid',prior),('laterDeals',later))}
            proof['reversed']=sum(r['income'] for r in booked if r['sn'] in voided)
        result[day]=proof
    return result
