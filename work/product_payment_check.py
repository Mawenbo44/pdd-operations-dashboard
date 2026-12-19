"""Locate a payment discrepancy by product without changing an accounting entry."""
from collections import defaultdict
from contextlib import closing
import datetime as dt
from pathlib import Path

from business_ledger import connect,dates,stamp,TZ
from detail_store import report_released
from profit_calc import yuan


def init(db):
    db.execute("""create table if not exists product_payment(
        mid integer not null,day text not null,gid text not null,
        amount_cent integer,amount_yuan text,orders integer,qty integer,
        stamp text,status text not null,attempt text not null,primary key(mid,day,gid))""")
    db.execute("create index if not exists payment_by_product on product_payment(mid,gid,day)")


def _amounts(cent,raw,orders,qty):
    return (all(type(v) is int and 0<=v<2**63 for v in (cent,orders,qty))
            and yuan(raw)==cent and qty>=orders and (orders>0 or qty==cent==0))


def mark_stale(db,mid,gid,first,last):
    """A failed request invalidates only its own window. Keep the last good values."""
    db.execute("""update product_payment set status='stale',attempt=?
                  where mid=? and day between ? and ? and gid=?""",
               (stamp(),mid,str(first),str(last),str(gid)))


def save(db,mid,gid,items,first,last,*,delayed=False):
    """Write within the caller's transaction, independently of UV/PV completeness."""
    if not mid or not gid:raise ValueError('商品支付证据缺少店铺或商品编号')
    scope=set(dates(first,last))
    gid=str(gid)
    now=stamp()
    seen=set()
    rows=[]
    for r in items:
        if any(k in r and str(r[k])!=str(v) for k,v in (('mallId',mid),('mall_id',mid),('goodsId',gid),('goods_id',gid))):
            raise ValueError('商品支付证据与店铺或商品不符')
        d=dt.date.fromisoformat(r['statDate']).isoformat()
        if d not in scope or d in seen:raise ValueError('商品支付日期重复或超出范围')
        seen.add(d)
        values=tuple(r.get(k) for k in ('payOrdrAmtCent','payOrdrAmt','payOrdrCnt','payOrdrGoodsQty'))
        if _amounts(*values):
            rows.append((mid,d,gid,values[0],str(values[1]),values[2],values[3],now,'complete',now))
    # Include missing dates: an older snapshot cannot fill holes in a refresh.
    if delayed:
        # An older window can fill a missing observation. It cannot replace
        # or invalidate a newer snapshot of a different business date.
        known={d for d, in db.execute("select day from product_payment where mid=? and gid=?",(mid,gid))}
        rows=[r for r in rows if r[1] not in known]
        mark_stale(db,mid,gid,last,last)
    elif len(rows)<len(scope):mark_stale(db,mid,gid,first,last)
    db.executemany("insert or replace into product_payment values(?,?,?,?,?,?,?,?,?,?)",rows)
    return len(rows)


def _eligible(payment):
    fields=('orderDelta','amountDelta','paidOrders','reportedOrders','paidAmount','reportedAmount')
    return (all(type(payment.get(k)) is int for k in fields)
            and payment['orderDelta']==0 and payment['amountDelta']!=0
            and payment['paidOrders']==payment['reportedOrders']>0
            and min(payment['paidAmount'],payment['reportedAmount'])>=0
            and payment['paidAmount']-payment['reportedAmount']==payment['amountDelta'])


def _money(value):
    return ('+' if value>0 else '−')+f'{abs(value)//100}.{abs(value)%100:02d} 元'


def _explanation(payment,detail,official):
    if (not detail or set(detail)!=set(official)
            or sum(x[0] for x in detail.values())!=payment['paidOrders']
            or sum(x[2] for x in detail.values())!=payment['paidAmount']
            or sum(x[3] for x in detail.values())!=payment['paidAmount']
            or sum(x[2] for x in official.values())!=payment['reportedAmount']):
        return None
    changes=[]
    for gid,(orders,qty,value,_) in detail.items():
        if (orders,qty)!=official[gid][:2]:return None
        delta=value-official[gid][2]
        if delta:changes.append((gid,orders,delta))
    if not changes or sum(x[2] for x in changes)!=payment['amountDelta']:return None
    changes.sort(key=lambda x:(-abs(x[2]),x[0]))
    amounts='，'.join(f'商品 {gid}（{n} 单）{_money(v)}' for gid,n,v in changes)
    return f'按支付日核对，{len(changes)} 个商品有金额差异（订单明细减商品报表）。{amounts}。'


def _read(db,mid,targets):
    lo,hi=min(targets),max(targets)
    as_of=stamp()
    coverage={r['day']:r for r in db.execute(
        'select day,paid_n,checked from payment_days where mid=? and day between ? and ?',(mid,lo,hi))}
    valid={d for d,p in targets.items() if d in coverage and coverage[d]['paid_n']==p['paidOrders']
           and report_released(d,coverage[d]['checked'],hour=0,as_of=as_of)
           and coverage[d]['checked']==p.get('checked')}
    if not valid:return {}
    products=defaultdict(dict)
    for r in db.execute("select * from product_payment where mid=? and day between ? and ?",(mid,lo,hi)):
        d=r['day']
        if d not in valid:continue
        if r['status']!='complete' or not report_released(d,r['stamp'],as_of=as_of):
            if r['orders'] or r['qty'] or r['amount_cent']:valid.discard(d)
            continue
        if not _amounts(r['amount_cent'],r['amount_yuan'],r['orders'],r['qty']):
            valid.discard(d)
        elif r['orders']:
            products[d][r['gid']]=(r['orders'],r['qty'],r['amount_cent'])
    if not valid:return {}
    # Run a single indexed shop lookup. A missing or repeated line invalidates
    # the entire payment day, even if the sum happens to match.
    detail=defaultdict(lambda:defaultdict(lambda:[0,0,0,0]))
    seen=set()
    for r in db.execute("""select o.sn,o.paid_at,o.deal_at,o.buyer,o.platform,o.income,
                   p.gid,p.qty,p.day,p.paid,p.platform as discount,p.received
            from payment_orders o left join parts p on p.mid=o.mid and p.sn=o.sn
            where o.mid=? and substr(o.paid_at,1,10) between ? and ?""",(mid,lo,hi)):
        d=r['paid_at'][:10]
        if d not in valid:continue
        gid=r['gid']
        if (not r['sn'] or r['sn'] in seen or not gid or gid not in products[d]
                or type(r['qty']) is not int or r['qty']<=0
                or any(type(r[k]) is not int or r[k]<0 for k in ('buyer','platform','income'))
                or (r['buyer'],r['platform'],r['income'])!=(r['paid'],r['discount'],r['received'])
                or ((r['deal_at'] or '')[:10] or None)!=r['day']
                or (r['deal_at'] and r['paid_at']>r['deal_at'])):
            valid.discard(d)
            continue
        seen.add(r['sn'])
        cell=detail[d][gid]
        cell[0]+=1
        cell[1]+=r['qty']
        cell[2]+=r['buyer']+r['platform']
        cell[3]+=r['income']
    result={}
    for d in sorted(valid):
        note=_explanation(targets[d],detail[d],products[d])
        if note:result[d]=note
    return result


def explain(folder,mid,days):
    """Read-only diagnostic. Incomplete evidence leaves the original warning intact."""
    today=str(dt.datetime.now(TZ).date())
    targets={r['day']:r['payment'] for r in days
             if r.get('day') and r['day']<today and _eligible(r.get('payment') or {})}
    if not targets or not folder or not (Path(folder)/'collection.db').is_file():return {}
    with closing(connect(folder,True)) as db:
        db.execute('begin')
        tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        if not {'product_payment','payment_days','payment_orders','parts'}<=tables:return {}
        return _read(db,mid,targets)
