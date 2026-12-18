"""Reconcile booked sales with independent, closed statement credits. All amounts in fen."""
from collections import Counter, defaultdict
import datetime as dt

from cash_rules import classify, RECEIPT, COUPON_IN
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


def _tied(line, entries, closed):
    buyer, coupon, gross = (line[k] for k in ('paid','platform','received'))
    if (not identifier(line['sn']) or not line['day'] or not _positive_ints(buyer,coupon,gross)
            or not gross or buyer+coupon != gross or not entries):
        return False
    if receipt_evidence(line, entries, closed) != (gross, ''):
        return False
    # A missing intervening statement could contain another credit or reversal.
    try:
        day = dt.date.fromisoformat(line['day'])
        end = dt.date.fromisoformat(max(x[0] for x in entries))
    except (TypeError,ValueError):
        return False
    return (0 <= (end-day).days <= 365 and
            all(str(day+dt.timedelta(days=i)) in closed for i in range((end-day).days+1)))


def split_expenses(bills, parts, closed, orders):
    """A signed share paid out after gross collection is an expense exactly once."""
    deductions = defaultdict(list)
    for bill in bills:
        if bill['kind'] == '分账':
            deductions[bill['sn']].append(bill)
    if not deductions:
        return set()
    entries = _credits(bills, deductions, closed)
    eligible = set()
    for sn, group in deductions.items():
        lines = parts.get(sn, ())
        if len(lines)!=1 or len(group)!=1:
            continue
        line, debit = lines[0], group[0]
        amount, day = debit['amount'], debit['day']
        if (line['day'] not in orders or day not in closed or line['mid'] != debit['mid']
                or not identifier(debit['bid']) or type(amount) is not int or amount>=0
                or debit['detail']!='分账' or debit['description']!='其他支出-分账支出'
                or not _tied(line, entries.get(sn), closed) or -amount > line['received']
                or any(e[0]!=day for e in entries[sn])):
            continue
        eligible.add(debit['bid'])
    return eligible


def settled_days(db, mid, candidates, cache, today):
    """Prove actual gross revenue, never explain a platform metric by subtraction.

    Call after checking both sale ledgers and before publishing a day's proof.
    Restrict this path to unique, fully paid, same-day deals with complete terms.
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
    by_sn=Counter()
    for line in db.execute("""select p.*,o.paid_at,o.deal_at,o.buyer,o.platform as coupon,o.income,
                o.status as state,o.checked as paid_checked,t.freight,t.discount,t.checked as terms_checked
            from payment_orders o left join parts p using(mid,sn) left join payment_terms t using(mid,sn)
            where o.mid=? and substr(o.paid_at,1,10) between ? and ?""",(mid,min(wanted),max(wanted))):
        day=line['paid_at'][:10]
        if day in wanted:
            groups[day].append(line)
            by_sn[line['sn']]+=1
    entries=_credits(bills,by_sn,closed)
    def valid(line, day, checked):
        sn=line['sn']
        return (by_sn[sn]==1 and line['mid']==mid and line['day']==day
                and (line['deal_at'] or '')[:10]==day and line['paid_at']<=line['deal_at']
                and line['status'] and line['state']==line['status']
                and checked==line['paid_checked']==line['terms_checked']==line['checked']
                and type(line['qty']) is int and line['qty']>0
                and (line['paid'],line['platform'],line['received'])==(line['buyer'],line['coupon'],line['income'])
                and _positive_ints(line['total'],line['freight'],line['discount'])
                and line['total']+line['freight']-line['discount']==line['income']
                and _tied(line,entries.get(sn),closed))
    result={}
    for day in wanted:
        info, group=candidates[day],groups[day]
        if len(group)!=info['paidOrders'] or not all(valid(line,day,info['checked']) for line in group):
            continue
        totals=Counter()
        for line in group:
            for _,label,value,*_ in entries[line['sn']]:
                totals[label]+=value
        result[day]=dict(day=day,orders=len(group),buyer=totals[RECEIPT.label],coupon=totals[COUPON_IN.label],
                         total=sum(line['income'] for line in group),reported=info['settlementCandidate'],
                         goods=sum(line['total'] for line in group),freight=sum(line['freight'] for line in group),
                         discount=sum(line['discount'] for line in group),checked=info['checked'])
    return result
