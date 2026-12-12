"""Recheck unposted sales in the merchant order book, separate from bank settlements."""
from contextlib import closing
import datetime as dt
import time

from business_ledger import connect,stamp,TZ
from incremental_profit import midnight,day_of
from statement_sync import intervals


def init(db):
    db.execute("""create table if not exists order_recheck(
        mid integer,sn text,checked text,status text,received integer,primary key(mid,sn))""")


def candidates(db,mid,first):
    return {sn:day for sn,day in db.execute("""select p.sn,p.day from parts p
        where p.mid=? and p.day>=? and p.received>0
        and (select count(*) from parts x where x.mid=p.mid and x.sn=p.sn)=1
        and coalesce((select sum(amount) from bills b where b.mid=p.mid and b.sn=p.sn and
        (kind='交易收入' or detail='优惠券补贴')),0)<p.received
        and (p.status not like '%退款%' or exists(select 1 from cases r where r.mid=p.mid and r.sn=p.sn
             and r.day is not null and not exists(select 1 from bills b where b.mid=p.mid and b.sn=p.sn and b.kind='退款')))""",
        (mid,str(first)))}


def verify_record(order,day):
    if order.get('pay_status') not in (2,4) or day_of(order['confirm_time'])!=day or not order.get('order_status_str'):
        raise ValueError('最新订单状态或日期不匹配')
    v=None
    if not order.get('extraGoodsList') and not order.get('supplementItems') and all(
            type(order.get(k)) is int for k in ('goods_amount','shipping_amount','merchant_discount')):
        v=order['goods_amount']+order['shipping_amount']-order['merchant_discount']
    return order['order_status_str'],v


def collect(folder,cdp,mid,first):
    from incremental_collect import merchant_pages
    from collect_details import resolve_mall_id
    with closing(connect(folder)) as db:
        init(db)
        needed=candidates(db,mid,first)
        seen=0
        for a,b in intervals(set(needed.values()),7):
            resolve_mall_id(cdp,[],mid)
            orders=merchant_pages(cdp,'/mangkhut/mms/recentOrderList',
                dict(orderType=0,afterSaleType=0,remarkStatus=-1,urgeShippingStatus=-1,
                     groupStartTime=midnight(a),groupEndTime=min(int(time.time()),midnight(b)+86399),
                     hideRegionBlackDelayShipping=False),'pageItems','totalItemNum','order_sn',20)
            output=[]
            for sn,r in orders.items():
                if sn in needed and str(a)<=needed[sn]<=str(b):
                    output.append((mid,sn,stamp(),*verify_record(r,needed[sn])))
            resolve_mall_id(cdp,[],mid)
            with db:
                db.executemany("insert or replace into order_recheck values(?,?,?,?,?)",output)
            seen+=len(output)
            time.sleep(1.5)
        print('回款订单复核',seen,'/',len(needed),flush=True)
        if seen!=len(needed):raise ValueError('部分待核回款订单尚未返回')
