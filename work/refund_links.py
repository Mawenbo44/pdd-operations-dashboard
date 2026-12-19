"""Link successful refunds to verified official cash debits independently of posting lag."""
from collections import Counter,defaultdict
from itertools import permutations

from open_settlement import NOTE as SETTLING_NOTE


def _order(row):
    return (row['mid'] if 'mid' in row.keys() else None,row['sn'])


def _separate_vouchers(claims,vouchers,verified):
    """This evidence proves the order's debit but never its allocation to claims."""
    if len(claims)<2 or not vouchers or any(r['coupon']!=0 for r in claims):return False
    first=min(r['day'] for r in claims)
    return all(b['kind']=='优惠券结算' and b['detail']=='退款退优惠券'
               and type(b['amount']) is int and b['amount']<0
               and b['day'] in verified and b['day']>=first for b in vouchers)


def order_vouchers(cases,bills,matched,verified):
    """Unallocated coupon debits for matched orders, from the same shop snapshot."""
    claims=defaultdict(list)
    for r in cases:
        if r['status']=='退款成功' and r['day'] and r['sn']:claims[_order(r)].append(r)
    candidates={key:group for key,group in claims.items() if len(group)>1 and
                all(r['ref'] in matched and matched[r['ref']][:2]==(r['amount'],None)
                    and type(r['amount']) is int and r['amount']>0 for r in group)}
    if not candidates:return {}
    vouchers=defaultdict(list)
    for b in bills:
        if b['detail']=='退款退优惠券' and _order(b) in candidates:vouchers[_order(b)].append(b)
    result={}
    for key,rows in vouchers.items():
        if (not _separate_vouchers(candidates[key],rows,verified)
                or len({str(b['bid']) for b in rows})!=len(rows)):continue
        if key[1] in result:raise ValueError('请分店核验同单退券')
        result[key[1]]=rows
    return result


def verified_order_ids(cases,bills,matched,verified):
    """Return all proven refund posting IDs by order, without inventing claim links."""
    from business_ledger import is_shipping_compensation
    groups=defaultdict(list)
    for r in cases:
        if r['status']=='退款成功' and r['sn']:groups[_order(r)].append(r)
    postings=defaultdict(list)
    ids=Counter()
    for b in bills:
        if (b['kind']!='退款' and b['detail']!='退款退优惠券') or is_shipping_compensation(b):continue
        ids[_order(b)[0],str(b['bid'])]+=1
        postings[_order(b)].append(b)
    result={}
    for key,claims in groups.items():
        rows=postings.get(key)
        if not rows or any(not r['day'] or r['ref'] not in matched or matched[r['ref']][0] is None
                           for r in claims):continue
        if any(b['day'] not in verified or b['bid'] in ('',None) or ids[key[0],str(b['bid'])]!=1
               or type(b['amount']) is not int or b['amount']>=0
               or (b['kind'],b['detail']) not in (('退款','退款'),('优惠券结算','退款退优惠券'))
               for b in rows):continue
        # Recheck the actual group before accepting a bill ID that was deliberately
        # omitted at claim level. A stray debit must stay visible on its own date.
        if any(matched[r['ref']][4] is None or matched[r['ref']][1] is None for r in claims):
            proof=reconcile(claims,rows,verified)
            if any(proof[r['ref']]!=matched[r['ref']] for r in claims):continue
        else:
            direct={bid for r in claims for bid in matched[r['ref']][4].split(' / ')}
            if direct!={str(b['bid']) for b in rows}:continue
            if any(sum(matched[r['ref']][i] for r in claims)!=-sum(b['amount'] for b in rows if b['kind']==kind)
                   for i,kind in enumerate(('退款','优惠券结算'))):continue
        if key[1] in result:raise ValueError('请分店核验退款流水')
        result[key[1]]={b['bid'] for b in rows}
    return result


def posting_dates(cases,bills,matched,verified):
    """Report daily totals and dated movements without assigning ambiguous debits.

    Use every retained claim, including claims completed before the visible
    window. No order number or payment identifier is returned to the client.
    """
    from business_ledger import is_shipping_compensation
    if len({_order(r)[0] for group in (cases,bills) for r in group})>1:
        raise ValueError('请分店核对跨期退款')
    ledger={}
    ambiguous=set()
    blocked=set()
    movements={}
    assigned=Counter()
    totals=defaultdict(lambda:[0,0,0,0])
    for b in bills:
        if is_shipping_compensation(b):continue
        if b['kind']!='退款' and b['detail']!='退款退优惠券':continue
        key=(_order(b)[0],str(b['bid']))
        if key in ledger:
            ambiguous.add(key)
            blocked.add(ledger[key]['day'])
            blocked.add(b['day'])
        ledger[key]=b
    for case in cases:
        if case['status']!='退款成功':continue
        day=case['day']
        link=matched.get(case['ref'])
        if not day or not link or not link[4] or None in link[:2]:
            blocked.add(day)
            continue
        ids=[(_order(case)[0],bid) for bid in link[4].split(' / ')]
        sums=[0,0]
        for key in ids:
            assigned[key]+=1
            b=ledger.get(key)
            if not b or key in ambiguous or _order(b)!=_order(case) or b['day'] not in verified or b['day']<day:
                blocked.add(day)
                if b:blocked.add(b['day'])
                continue
            index=0 if b['kind']=='退款' else 1
            sums[index]-=b['amount']
            totals[b['day']][2+index]-=b['amount']
            if day==b['day']:continue
            entry=movements.setdefault((day,b['day']),dict(completed=day,posted=b['day'],
                                       principal=0,coupon=0,principalCount=0,couponCount=0))
            field=('principal','coupon')[index]
            entry[field]-=b['amount']
            entry[field+'Count']+=1
        if tuple(sums)!=link[:2]:
            blocked.add(day)
            blocked.update(ledger[k]['day'] for k in ids if k in ledger)
        for i in (0,1):totals[day][i]+=sums[i]
    for key,b in ledger.items():
        if assigned[key]!=1:blocked.add(b['day'])
    dated=defaultdict(list)
    for (start,end),entry in sorted(movements.items()):
        dated[start].append(entry)
        dated[end].append(entry)
    return {d:(totals[d],dated[d]) for d in set(verified)-blocked}


def reconcile(cases,bills,verified):
    """Return {reference: (principal, coupon, explanation, posting days, bill IDs)}.

    Only confirmed amounts can carry a zero coupon. A separate coupon debit
    is possible even when the case itself reports zero returned coupons.
    """
    from business_ledger import is_shipping_compensation
    from cash_rules import coupon_kind, classify, PRINCIPAL
    orders=defaultdict(list)
    debits=defaultdict(list)
    coupons=defaultdict(list)
    ids=Counter()
    result={}
    def unresolved(ref,message):
        result[ref]=(None,None,message,None,None)
    for r in cases:
        if r['ref'] in result:
            raise ValueError('售后编号重复，请分店核验')
        if r['status']=='退款成功' and r['day'] and r['sn']:
            orders[_order(r)].append(r)
            unresolved(r['ref'],'未找到唯一扣账')
        else:unresolved(r['ref'],'尚无成功退款或缺少订单号')
    for b in bills:
        key=_order(b)
        if key not in orders or is_shipping_compensation(b):continue
        if b['detail']=='退款退优惠券':coupons[key].append(b)
        elif b['kind']=='退款':debits[key].append(b)
        else:continue
        ids[key[0],str(b['bid'])]+=1
    for key,claims in orders.items():
        rows,vouchers=debits[key],coupons[key]
        def reject(message,claims=claims):
            for case in claims:unresolved(case['ref'],message)
        if not rows:continue
        if any(b['day'] not in verified for b in rows+vouchers):
            reject('扣账日未结或覆盖不完整')
            continue
        if any(b['bid'] in ('',None) or ids[key[0],str(b['bid'])]!=1 for b in rows+vouchers):
            reject('扣账编号缺失或重复')
            continue
        if (any(type(b['amount']) is not int or b['amount']>=0 for b in rows+vouchers)
                or any(b['detail']!='退款' or classify(b['sn'],b['amount'],b['kind'],b['detail'],
                          b['description'] if 'description' in b.keys() else '')!=PRINCIPAL for b in rows)
                or any(not coupon_kind(b['amount'],b['kind'],b['detail'],
                                       b['description'] if 'description' in b.keys() else None)
                       for b in vouchers)):
            reject('退款或退券存在冲回或类型异常，待核')
            continue
        if any(type(r['amount']) is not int or r['amount']<=0 or
               (r['coupon'] is not None and (type(r['coupon']) is not int or r['coupon']<0)) for r in claims):
            reject('售后金额或退券原值待核')
            continue

        def save(r,txs,discounts,label,unique=True,order_only=False):
            all_rows=txs+discounts
            days=sorted(set(t['day'] for t in all_rows))
            if any(day<r['day'] for day in days):
                unresolved(r['ref'],'退款或退券扣账早于退款完成日，待核')
                return
            if any(day!=r['day'] for day in days):label+=' · 跨日'
            ids_text=' / '.join(str(b['bid']) for b in all_rows) if unique else None
            if not unique:label+='，金额已核，流水号未分配'
            coupon=None if order_only else -sum(b['amount'] for b in discounts)
            if order_only:label+='，同单退券待分配'
            result[r['ref']]=(-sum(b['amount'] for b in txs),coupon,label,' / '.join(days),ids_text)
        if len(claims)==1:
            case=claims[0]
            charge=-sum(b['amount'] for b in rows)
            discount=-sum(b['amount'] for b in vouchers)
            if case['coupon'] and case['coupon']!=discount:
                reject('售后退券与资金退券不同')
            elif case['amount']==charge:
                label='同单分笔合计一致' if len(rows)>1 else '同单金额一致'
                save(case,rows,vouchers,label+('，另扣退券' if discount else ''))
            elif discount and case['coupon']==discount and charge+discount==case['amount']:
                save(case,rows,vouchers,'金额一致，含退券')
            else:reject('退款金额与资金扣账不同')
            continue

        # For repeated claims, assign each bill at most once. Match the two
        # types independently so a repeated amount cannot reuse a coupon.
        if len(claims)!=len(rows) or len(rows)>7:
            reject('同单多笔售后，扣账未唯一对应')
            continue
        with_coupon=[r for r in claims if r['coupon']]
        order_only=_separate_vouchers(claims,vouchers,verified)
        if not order_only and len(with_coupon)!=len(vouchers):
            reject('同单多笔售后，退券归属待核')
            continue
        voucher_matches=[seq for seq in permutations([] if order_only else vouchers)
                         if all(r['day']<=b['day'] and r['coupon']==-b['amount']
                                for r,b in zip(with_coupon,seq))]
        if not voucher_matches:
            reject('同单多笔售后，退券金额或日期待核')
            continue
        possible=[seq for seq in permutations(rows)
                  if all(r['day']<=b['day'] and r['amount'] in (-b['amount'],-b['amount']+(r['coupon'] or 0))
                         for r,b in zip(claims,seq))]
        if not possible:
            reject('同单多笔售后，退款金额或日期待核')
            continue
        if order_only and any(len({seq[i]['day'] for seq in possible})>1 for i in range(len(claims))):
            reject('同单多笔售后，分笔扣账日期及退券归属待核')
            continue
        by_ref={r['ref']:[seq[i] for seq in voucher_matches] for i,r in enumerate(with_coupon)}
        for i,r in enumerate(claims):
            candidates=[seq[i] for seq in possible]
            discounts=by_ref.get(r['ref'],[])
            if any(len({(b['day'],b['amount']) for b in group})>1 for group in (candidates,discounts)):
                unresolved(r['ref'],'同单汇总一致，分笔扣账金额或日期待核')
                continue
            unique=all(len({b['bid'] for b in group})<=1 for group in (candidates,discounts))
            save(r,candidates[:1],discounts[:1],'多次售后逐笔匹配' if unique else '同单等额扣账',unique,order_only)
    return result


ACCRUAL_NOTE='退款成功，已冲减应收，尚未见资金扣账'
OFFSET_NOTES=(ACCRUAL_NOTE,SETTLING_NOTE)
OPEN_DEBIT_NOTE='已见当日扣账，待日终确认'


def verified_offset(row,offsets):
    """Only project an accrual if both ledgers certified this exact unposted claim."""
    if (not offsets or len(row)<18 or not row[1] or not row[2] or not row[16]
            or row[10]!='退款成功' or row[14] not in OFFSET_NOTES
            or row[6] is not None or row[7] is not None or type(row[17]) is not int or row[17]!=0
            or type(row[5]) is not int or row[5]<=0):
        return None
    return row[5] if offsets.get(row[1])==(row[2],row[5]) else None


def successful_claims(source, mid, *, attached=False):
    """Require the independent profit source to agree with the official case."""
    if source is None:return {}
    schema='mainshop' if attached else 'main'
    if not source.execute(f"select 1 from {schema}.sqlite_master where type='table' and name='p_ref'").fetchone():
        return {}
    return {ref:(sn,day,cents,kind) for ref,sn,day,cents,kind in source.execute(
        f"select ref,sn,day,cents,kind from {schema}.p_ref where mid=? and status='退款成功'",(mid,))}


def accrual_cutoff(observations,today,conflicts):
    """An open cash snapshot does not become a closed day at midnight.

    Only carry the previous observation for already closed refund days. No
    extra coverage is granted to yesterday, or across a missing calendar day.
    """
    from datetime import date,timedelta
    prior=str(date.fromisoformat(today)-timedelta(days=1))
    seen=observations.get(prior)
    if seen and seen[:10]==prior and prior not in conflicts:
        return seen
    return None


def receivable_refunds(db, mid, cases, bills, cached, settled, payments, today, claims, *, as_of=None,live_claims=None,live_cache=None,settling=None):
    """A completed partial refund reduces an open receivable, never creates a cash posting.

    Require all successful cases on the order, shipped unreceived sale, original payment,
    fresh order recheck and a continuous closed cash ledger. A fully matched pair on
    the open day may preserve a previously proved expense until that day closes.
    """
    from datetime import date, timedelta
    from business_ledger import observed_stamp, stamp
    now=stamp()
    tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    if not {'order_recheck','payment_orders','parts'} <= tables:
        return {}
    from cash_rules import order_posting
    blocked={r['sn'] for r in bills if order_posting(r['amount'] if 'amount' in r.keys() else None,
             r['kind'],r['detail'],r['description'] if 'description' in r.keys() else None)}
    blocked.update(sn for _,sn,value,kind,detail,text in (cached or {}).values()
                   if order_posting(value,kind,detail,text))
    successful=defaultdict(list)
    for r in cases:
        if r['status']=='退款成功':successful[r['sn']].append(r)
    from open_settlement import pairs,continues,SHIPPED
    open_day=as_of[:10] if as_of else today
    moving={}
    if (settling is not None and 'order_recheck_history' in tables and open_day not in settled
            and blocked.intersection(successful)):
        moving=pairs(db,mid,bills,live_cache,open_day,now,blocked.intersection(successful))
    denied=set()
    claim_count=Counter(v[0] for v in claims.values())
    for ref,(_,closed,sn,amount,status) in (live_claims or {}).items():
        official=claims.get(ref)
        if status=='退款成功' or official:
            if status!='退款成功' or not official or official[:3]!=(sn,closed,amount):
                denied.add(sn)
                if official:denied.add(official[0])
    result={}
    for sn,group in successful.items():
        if (not sn or sn in denied or (sn in blocked and sn not in moving)
                or claim_count[sn]!=len(group) or len({r['ref'] for r in group})!=len(group)):
            continue
        if any(not r['ref'] or not r['day'] or r['day'] not in settled
                or ('mid' in r.keys() and r['mid']!=mid)
                or claims.get(r['ref'])!=(sn,r['day'],r['amount'],r['kind'])
                or r['kind'] not in ('退款','退货退款') or type(r['coupon']) is not int or r['coupon']!=0
                or not r['opened'] or r['opened']>r['day'] or type(r['amount']) is not int or r['amount']<=0
                for r in group):
            continue
        day=max(r['day'] for r in group)
        value=sum(r['amount'] for r in group)
        rows=list(db.execute("""select p.day,p.paid,p.platform,p.received,p.status,
            o.deal_at,o.shipped,o.received,o.buyer,o.platform,o.income,o.status,
            q.status,q.received,q.checked
            from parts p join payment_orders o using(mid,sn) join order_recheck q using(mid,sn)
            where p.mid=? and p.sn=?""",(mid,sn)))
        if len(rows)!=1:continue
        sold,buyer,coupon,gross,state,deal,shipped,received,paid,promo,income,status,latest,amount,checked=rows[0]
        checked=observed_stamp(checked)
        if (not sold or not deal or not shipped or not checked or checked>now or checked[:10]<=day
                or not sold==deal[:10]<=min(r['opened'] for r in group) or not deal<=shipped
                or shipped[:10]>min(r['day'] for r in group)
                or state!=status or (sn not in moving and (received or not state==latest==SHIPPED))
                or any(type(v) is not int or v<0 for v in (buyer,coupon,gross,paid,promo,income,amount))
                or not value<buyer==paid or coupon!=promo
                or any(type(r['order_amount']) is not int or r['order_amount']!=buyer for r in group)
                or not buyer+coupon==gross==income==amount
                or (payments or {}).get(sold,{}).get('verified') is not True):
            continue
        if sn in moving and not continues(db,mid,sn,group,moving[sn],buyer,coupon,latest,checked,day,open_day):
            continue
        try:start=date.fromisoformat(sold)
        except ValueError:continue
        end=date.fromisoformat(today)
        if as_of:
            prior=str(end-timedelta(days=1))
            cutoff=observed_stamp(as_of)
            if (not cutoff or cutoff>now or cutoff[:10]!=prior or day>=prior or checked[:10]!=prior):
                continue
            end-=timedelta(days=1)
        n=(end-start).days
        if 0<n<=90 and all(str(start+timedelta(days=i)) in settled for i in range(n)):
            for r in group:result[r['ref']]=(sn,r['day'],r['amount'])
            if sn in moving:settling.add(sn)
    return result
