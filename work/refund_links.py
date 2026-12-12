"""Link successful refunds to unique official cash debits, independent of posting lag."""
from collections import defaultdict
from itertools import permutations


def reconcile(cases,bills,verified):
    """Returns {reference: (principal, coupon, explanation, dates, references)}.

    Independent evidence of a platform contribution is required. A returned
    coupon or a difference between dates alone says nothing about it.
    """
    orders=defaultdict(list)
    debits=defaultdict(list)
    coupons=defaultdict(list)
    result={}
    def unresolved(ref,message):
        result[ref]=(None,None,message,None,None)
    for r in cases:
        if r['status']=='退款成功' and r['day']:
            orders[r['sn']].append(r)
        else:unresolved(r['ref'],'尚无成功退款')
    for b in bills:
        if not b['sn'] or b['amount']>=0:continue
        if b['detail']=='退款退优惠券':coupons[b['sn']].append(b)
        elif b['kind']=='退款':debits[b['sn']].append(b)
    for sn,claims in orders.items():
        rows=debits[sn]
        for case in claims:unresolved(case['ref'],'未找到唯一扣账')
        if not rows:continue
        if any(b['day'] not in verified for b in rows+coupons[sn]):
            for case in claims:unresolved(case['ref'],'扣账日未结或覆盖不完整')
            continue
        def save(r,txs,coupon,label):
            days=sorted(set(t['day'] for t in txs))
            if any(day<r['day'] for day in days):return
            if any(day!=r['day'] for day in days):label+=' · 跨日'
            result[r['ref']]=(-sum(b['amount'] for b in txs),coupon,label,
                               ' / '.join(days),' / '.join(str(b['bid']) for b in txs))
        if len(claims)==1:
            case=claims[0]
            charge=-sum(b['amount'] for b in rows)
            discount=-sum(b['amount'] for b in coupons[sn])
            if case['amount']==charge:
                save(case,rows,discount if discount else None,'同单分笔合计一致' if len(rows)>1 else '同单金额一致')
            elif (discount>0 and case['coupon']==discount and charge+discount==case['amount']
                    and all(b['day']>=case['day'] for b in coupons[sn])):
                save(case,rows,discount,'金额一致，含退券')
            else:unresolved(case['ref'],'退款金额与资金扣账不同')
            continue
        if len(claims)!=len(rows) or len(rows)>7:continue
        possible=[]
        for seq in permutations(rows):
            if all(r['day']<=b['day'] and r['amount']==-b['amount'] for r,b in zip(claims,seq)):
                possible.append(seq)
        for i,r in enumerate(claims):
            if possible and len({seq[i]['bid'] for seq in possible})==1:
                save(r,[possible[0][i]],None,'多次售后逐笔匹配')
            elif (possible and not coupons[sn] and all(c['coupon']==0 for c in claims)
                  and len({(seq[i]['day'],seq[i]['amount']) for seq in possible})==1):
                # The debit and day agree under every valid matching, but a specific ID is unknowable.
                result[r['ref']]=(r['amount'],None,'同单等额扣账，金额已核，流水号未分配',
                                  possible[0][i]['day'],None)
            elif sum(c['amount'] for c in claims)==-sum(b['amount'] for b in rows):
                unresolved(r['ref'],'同单汇总一致，分笔未唯一对应')
    return result
