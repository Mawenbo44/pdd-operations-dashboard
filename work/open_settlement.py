"""Protect an existing, closed refund accrual during the open settlement day.

A current posting can corroborate an earlier expense. It cannot prove a
settled debit, create a new expense or provide coverage for the open day.
"""
from collections import Counter, defaultdict
import datetime as dt
import json

from business_ledger import TZ, verified_days, bill_conflicts
from cash_rules import classify, RECEIPT, PRINCIPAL, COUPON_IN, order_posting
from marketing_subsidies import identifier
from source_identity import observed_stamp

NOTE='原退款已冲减应收，当日回款与退款扣账相符，待日终核销'
SHIPPED='已发货，退款成功'
DELIVERED='已收货，退款成功'


def retain_shipments(db,mid,groups,payments,observed):
    """A new official export can show delivery before the next order recheck."""
    if not db.execute("select 1 from evidence.sqlite_master where name='order_recheck'").fetchone():
        return
    targets=[(observed,mid,sn,SHIPPED) for sn,parts in groups.items()
             if len(parts)==1 and sn in payments and payments[sn][3]==DELIVERED and payments[sn][9]]
    # Read the old batch inside the same transaction that replaces it. A
    # same-status re-export or an unproved shipment is never an origin.
    db.executemany("""insert or ignore into evidence.refund_shipments
        select p.mid,p.sn,p.checked,q.checked,o.deal_at,o.shipped,p.paid,p.platform,p.received,?
        from evidence.parts p join evidence.payment_orders o using(mid,sn)
        join evidence.order_recheck q using(mid,sn)
        where p.mid=? and p.sn=? and p.status=? and p.status=o.status and p.status=q.status
          and p.checked=o.checked and p.day=substr(o.deal_at,1,10)
          and o.shipped is not null and o.received is null and p.received=q.received
          and p.paid=o.buyer and p.platform=o.platform and p.received=o.income
          and (select count(*) from evidence.parts x where x.mid=p.mid and x.sn=p.sn)=1""",targets)


def pairs(db,mid,bills,cache,day,now,wanted):
    """Exact live and retained components by store, order and platform bill ID."""
    if not cache or cache.get('mid')!=mid or cache.get('through')!=day:return {}
    seen=observed_stamp(cache.get('stamp'))
    if not seen or seen[:10]!=day or seen>now or day not in cache.get('bill_days',()):return {}
    captured=verified_days(db,mid,'bills').get(day)
    if not captured or captured[:10]!=day or captured>now:return {}
    live=cache.get('bills',{})
    if ({r['bid'] for r in bills if r['day']==day}!={k for k,v in live.items() if v[0]==day}
            or day in bill_conflicts(bills,live,{day})):return {}
    groups=defaultdict(list)
    invalid={sn for d,sn,value,kind,detail,text in live.values() if sn in wanted and d!=day
             and order_posting(value,kind,detail,text)}
    for r in bills:
        sn=r['sn']
        if sn not in wanted or not order_posting(r['amount'],r['kind'],r['detail'],r['description']):
            continue
        bid=r['bid']
        values=[r[k] for k in ('day','sn','amount','kind','detail','description')]
        rule=classify(sn,*values[2:])
        if (r['mid']!=mid or r['day']!=day or not identifier(bid) or str(bid).startswith('导出-')
                or live.get(bid)!=values or type(live[bid][2]) is not int
                or rule not in (RECEIPT,PRINCIPAL,COUPON_IN) or not r['detail']):
            invalid.add(sn)
            continue
        try:
            when=json.loads(r['meta'])['createdAt']
            if type(when) is not int:raise ValueError
            at=dt.datetime.fromtimestamp(when//1000 if when>10**12 else when,TZ).isoformat(timespec='seconds')
            if at[:10]!=day or at>min(captured,seen):raise ValueError
        except (ValueError,TypeError,KeyError,OverflowError,OSError):
            invalid.add(sn)
            continue
        groups[sn].append((rule,r['amount'],at))
    return {sn:group for sn,group in groups.items() if sn not in invalid}


def continues(db,mid,sn,group,postings,buyer,promo,latest,checked,closed,day):
    """Require the actual pre-delivery check, not merely matching daily totals."""
    if not postings or latest!=DELIVERED or checked[:10]!=day:return False
    expected=Counter((PRINCIPAL,-r['amount']) for r in group)
    expected[RECEIPT,buyer]+=1
    if promo:expected[COUPON_IN,promo]+=1
    if expected!=Counter((rule,value) for rule,value,_ in postings):return False
    first=min(at for _,_,at in postings)
    if max(at for _,_,at in postings)>checked:return False
    history=db.execute("""select h.checked,h.status,h.received,h.replaced,p.checked,o.checked,
        p.status,o.deal_at,o.shipped,o.received
        from order_recheck_history h join parts p using(mid,sn) join payment_orders o using(mid,sn)
        where h.mid=? and h.sn=? order by h.replaced desc limit 1""",(mid,sn)).fetchone()
    if not history:return False
    previous,state,amount,changed,sold,paid,status,deal,shipped,received=history
    previous,changed,sold,paid=map(observed_stamp,(previous,changed,sold,paid))
    if (state!=SHIPPED or type(amount) is not int or amount!=buyer+promo or not previous
            or not changed or not sold or sold!=paid or not previous<first<=changed<=checked
            or changed[:10]!=day):return False
    if status==SHIPPED:
        return not received and closed<sold[:10] and sold<=previous
    delivered=observed_stamp(received)
    if (status!=DELIVERED or not delivered or delivered[:10]!=day or not delivered<=first
            or not db.execute("select 1 from sqlite_master where name='refund_shipments'").fetchone()):
        return False
    origin=db.execute("""select checked,replaced from refund_shipments where mid=? and sn=?
        and rechecked=? and deal=? and shipped=? and buyer=? and promo=? and gross=?""",
        (mid,sn,previous,deal,shipped,buyer,promo,amount)).fetchone()
    if not origin:return False
    exported,replaced=map(observed_stamp,origin)
    delivery_seen=sold
    if exported==sold and replaced:
        # An adjacent export carries delivery without issuing a new sale batch.
        # Require its exact observation as well as the pre-delivery snapshot.
        if not db.execute("select 1 from sqlite_master where name='changes'").fetchone():return False
        if not db.execute("""select 1 from changes where mid=? and sn=? and checked=?
                and previous=? and current=?""",(mid,sn,origin[1],SHIPPED,DELIVERED)).fetchone():return False
        delivery_seen=replaced
    return bool(exported and replaced and closed<exported[:10] and exported<=previous<delivered
                and delivered<=replaced<=delivery_seen<=checked)
