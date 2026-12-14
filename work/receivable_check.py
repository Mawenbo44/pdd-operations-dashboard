"""Recheck unposted sales in the merchant order book, separate from bank settlements."""
from collections import Counter
from contextlib import closing
import datetime as dt
import time

from business_ledger import connect,stamp,TZ,verified_days
from incremental_profit import midnight,day_of


def init(db):
    db.execute("""create table if not exists order_recheck(
        mid integer,sn text,checked text,status text,received integer,primary key(mid,sn))""")


def refund_totals(cases,links,order_only):
    """Aggregate once per order. An unknown debit cannot be treated as zero."""
    successful=Counter()
    charged=Counter({sn:-sum(b['amount'] for b in rows) for sn,rows in order_only.items()})
    unresolved=set()
    for r in cases:
        if not r['day'] or r['status']!='退款成功':continue
        sn=r['sn']
        successful[sn]+=r['amount']
        debit,coupon=links[r['ref']][:2]
        if debit is None or (coupon is None and sn not in order_only):
            unresolved.add(sn)
            continue
        charged[sn]+=debit
        if coupon is not None:charged[sn]+=coupon
    for sn in unresolved:charged.pop(sn,None)
    return successful,charged,unresolved


def review_due(status,received,paid,successful,charged):
    """Share the same decision between the report and automated order rechecks."""
    if type(received) is not int or received<=0 or (paid is not None and paid>=received):
        return False,None
    if successful is None:
        return '退款' not in (status or ''),None
    if charged is not None:
        net=received-charged
        return (True,net) if net>0 else (False,None)
    # No trusted net until the actual debit is known. A smaller successful
    # refund is still a reason to retrieve the order's current status.
    return 0<successful<received,None


def candidates(db,mid,first):
    from refund_links import reconcile,order_vouchers
    last=str(dt.datetime.now(TZ).date())
    parts=list(db.execute("""select * from (select p.sn,p.day,p.status,p.received,
            (select sum(amount) from bills b where b.mid=p.mid and b.sn=p.sn
             and b.day between ? and ? and (kind='交易收入' or (kind='优惠券结算' and detail='优惠券补贴'))) as seen
        from parts p where p.mid=? and p.day between ? and ? and p.received>0 and p.sn<>''
        and (select count(*) from parts x where x.mid=p.mid and x.sn=p.sn)=1)
        where coalesce(seen,0)<received""",(str(first),last,mid,str(first),last)))
    if not parts:return {}
    pending={r[0] for r in parts}
    cases=[r for r in db.execute("select * from cases where mid=? and status='退款成功' and day is not null",
                                 (mid,)) if r['sn'] in pending]
    refunded,charged={},{}
    if cases:
        bills=[b for b in db.execute("select * from bills where mid=? and (kind='退款' or detail='退款退优惠券')",
                                     (mid,)) if b['sn'] in pending]
        settled={d for d,t in verified_days(db,mid,'bills').items() if t and t[:10]>d}
        links=reconcile(cases,bills,settled)
        refunded,charged,_=refund_totals(cases,links,order_vouchers(cases,bills,links,settled))
    return {sn:day for sn,day,status,received,paid in parts
            if review_due(status,received,paid,refunded.get(sn),charged.get(sn))[0]}


def verify_record(order,day,*,sn=None,mid=None):
    if sn is not None and str(order.get('order_sn') or '').strip()!=sn:
        raise ValueError('最新订单编号不匹配')
    if mid is not None and any(str(order[k])!=str(mid) for k in ('mallId','mall_id') if k in order):
        raise ValueError('最新订单店铺不匹配')
    status=order.get('order_status_str')
    if (type(order.get('pay_status')) is not int or order['pay_status'] not in (2,4)
            or day_of(order.get('confirm_time'))!=day or not isinstance(status,str) or not status.strip()):
        raise ValueError('最新订单状态或日期不匹配')
    v=None
    amounts=[order.get(k) for k in ('goods_amount','shipping_amount','merchant_discount')]
    if not order.get('extraGoodsList') and not order.get('supplementItems') and all(type(x) is int for x in amounts):
        v=order['goods_amount']+order['shipping_amount']-order['merchant_discount']
        if min(amounts)<0 or v<0:raise ValueError('最新订单金额异常')
    return status.strip(),v


def search_days(db,mid,needed):
    """The portal filters on order creation. Keep confirmation dates authoritative."""
    def context(day):
        return {str(day),str(day-dt.timedelta(days=1))}
    dates={sn:context(dt.date.fromisoformat(day)) for sn,day in needed.items()}
    if not dates or not db.execute("select 1 from sqlite_master where name='payment_orders'").fetchone():
        return dates
    for sn,paid,deal in db.execute("select sn,paid_at,deal_at from payment_orders where mid=? and paid_at is not null",(mid,)):
        if sn not in dates:continue
        try:
            moment=dt.datetime.fromisoformat(paid)
            if moment.tzinfo is None:moment=moment.replace(tzinfo=TZ)
            when=moment.astimezone(TZ).date()
        except (ValueError,TypeError):continue
        if str(when)>needed[sn] or (deal and deal[:10]!=needed[sn]):continue
        dates[sn].update(context(when))
    return dates


def collect(folder,cdp,mid,first):
    from incremental_collect import merchant_pages
    from collect_details import resolve_mall_id
    from statement_sync import intervals
    with closing(connect(folder)) as db:
        init(db)
        with db:
            db.execute('begin')
            needed=candidates(db,mid,first)
            dates=search_days(db,mid,needed)
        remaining=set(needed)
        for a,b in intervals({d for group in dates.values() for d in group},7):
            lo,hi=str(a),str(b)
            targets={sn for sn in remaining if any(lo<=day<=hi for day in dates[sn])}
            if not targets:continue
            resolve_mall_id(cdp,[],mid)
            orders=merchant_pages(cdp,'/mangkhut/mms/recentOrderList',
                dict(orderType=0,afterSaleType=0,remarkStatus=-1,urgeShippingStatus=-1,
                     groupStartTime=midnight(a),groupEndTime=min(int(time.time()),midnight(b)+86399),
                     hideRegionBlackDelayShipping=False),'pageItems','totalItemNum','order_sn',20)
            output=[]
            for sn,r in orders.items():
                if sn in targets:
                    output.append((mid,sn,stamp(),*verify_record(r,needed[sn],sn=sn,mid=mid)))
            resolve_mall_id(cdp,[],mid)
            with db:
                db.executemany("insert or replace into order_recheck values(?,?,?,?,?)",output)
            remaining.difference_update(item[1] for item in output)
            time.sleep(1.5)
        print('回款订单复核',len(needed)-len(remaining),'/',len(needed),flush=True)
        if remaining:raise ValueError('部分待核回款订单尚未返回')
