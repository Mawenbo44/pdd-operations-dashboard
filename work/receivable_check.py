"""Recheck unposted sales in the merchant order book, separate from bank settlements."""
from collections import Counter
from contextlib import closing
import datetime as dt
from itertools import groupby
import time

from business_ledger import connect,stamp,TZ,verified_days,observed_stamp
from incremental_profit import midnight,day_of
from source_identity import matches_mall


def init(db):
    db.execute("""create table if not exists order_recheck(
        mid integer,sn text,checked text,status text,received integer,primary key(mid,sn))""")
    db.execute("""create table if not exists order_recheck_history(
        mid integer,sn text,checked text,status text,received integer,replaced text,
        primary key(mid,sn,replaced))""")


def save_checks(db,rows):
    """Retain the previous observation when a status or amount actually changes."""
    db.executemany("""insert into order_recheck_history
        select mid,sn,checked,status,received,? from order_recheck
        where mid=? and sn=? and (status is not ? or received is not ?)""",
        [(at,mid,sn,status,amount) for mid,sn,at,status,amount in rows])
    db.executemany("insert or replace into order_recheck values(?,?,?,?,?)",rows)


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


UNVERIFIED='回款凭据待核'
OPEN_PAID='当日回款分项相符，等待日终结算'
OPEN_RETURN='当日回款及全额退回相符，等待日终结算'
OPEN_PARTIAL='当日部分退回，尚未回款，等待日终结算'


def delivery_progress(order, fresh, day, scopes, now):
    """A later confirmation of delivery can explain a status change, never a settlement."""
    if (order['status'] not in ('已发货，待收货','已发货') or not fresh or fresh['status']!='已收货'
            or 'bundle' in order.keys() or type(fresh['received']) is not int
            or fresh['received']!=order['received']):
        return False
    original=observed_stamp(order['checked'])
    latest=observed_stamp(fresh['checked'])
    bills=scopes['bills'].get(day)
    refunds=scopes['refunds'].get(day)
    return bool(original and latest and bills and refunds and
                latest[:10]==bills[:10]==refunds[:10]==day and
                order['day']<=original[:10] and original<latest and
                max(bills,refunds)<=latest<=now.isoformat(timespec='seconds'))


def receipt_evidence(order,entries,settled):
    """Compare observed gross cash and its two components, independently of refunds."""
    from marketing_subsidies import coupon_kind
    if not entries:return None,''
    if any(type(x[2]) is not int for x in entries):
        return None,UNVERIFIED+'，入账金额缺失'
    if any(x[2]<=0 or (x[1]=='优惠券补贴' and
           not coupon_kind(x[2],'优惠券结算',x[1],x[4] if len(x)>4 else None)) for x in entries):
        return None,UNVERIFIED+'，回款或券入账方向、描述异常'
    total=sum(x[2] for x in entries)
    if any(x[0] not in settled for x in entries):
        return total,UNVERIFIED+'，入账日账单未结或不完整'
    if not order or not order['day']:
        return total,UNVERIFIED+'，未关联唯一成交订单'
    if any(x[0]<order['day'] for x in entries):
        return total,UNVERIFIED+'，入账早于成交'
    received,buyer,promo=order['received'],order['paid'],order['platform']
    if received is None:return total,UNVERIFIED+'，实收金额缺失'
    if total>received:return total,'超额回款待核'
    if total==received:
        if None in (buyer,promo):return total,UNVERIFIED+'，订单分项缺失'
        if buyer+promo!=received:return total,'订单构成差异待核'
        if sum(x[2] for x in entries if x[1]=='订单回款')!=buyer:
            return total,'回款分项差异待核'
        first=min(x[0] for x in entries)
        last=max(x[0] for x in entries)
        if first<last:
            cursor=dt.date.fromisoformat(first)
            end=dt.date.fromisoformat(last)
            while cursor<end:
                if str(cursor) not in settled:
                    return total,UNVERIFIED+'，已见分项相符，分笔回款期间账单缺失'
                cursor+=dt.timedelta(days=1)
    return total,''


def missing_success(status,successful):
    return successful is None and any(s in (status or '') for s in ('退款成功','部分退款'))


def review_due(status,received,paid,successful,charged,issue=''):
    """Share the same decision between the report and automated order rechecks."""
    if type(received) is not int or received<0:
        return False,None
    if issue or (paid is not None and paid>received) or missing_success(status,successful):
        return True,None
    if received==0 or paid==received:return False,None
    if successful is None:
        # A failed, pending or even claimed successful refund in an order's
        # status cannot replace a confirmed after-sale and its debit.
        return True,None
    if charged is not None:
        net=received-charged
        return (True,net) if net>0 else (False,None)
    # No trusted net until the actual debit is known. A smaller successful
    # refund is still a reason to retrieve the order's current status.
    return 0<successful<received,None


def candidates(db,mid,first):
    from refund_links import reconcile,order_vouchers
    from cash_rules import classify,RECEIPT,COUPON_IN
    last=str(dt.datetime.now(TZ).date())
    settled={d for d,t in verified_days(db,mid,'bills').items() if t and t[:10]>d}
    # The date range selects sales. Look up receipts by the indexed shop/order
    # key, including any earlier posting that needs a date check.
    rows=db.execute("""select p.sn,p.day,p.status,p.received,p.paid,p.platform,
            b.day as posted,b.amount,b.kind,b.detail,b.bid,b.description from parts p
        left join bills b on b.mid=p.mid and b.sn=p.sn and b.day<=?
            and b.kind in ('交易收入','优惠券结算')
        where p.mid=? and p.day between ? and ? and p.received>=0 and p.sn<>''
        and (select count(*) from parts x where x.mid=p.mid and x.sn=p.sn)=1
        order by p.sn""",(last,mid,str(first),last))
    parts={}
    for sn,group in groupby(rows,lambda r:r['sn']):
        lines=list(group)
        r=lines[0]
        entries=[]
        for x in lines:
            if not x['posted']:continue
            rule=classify(sn,x['amount'],x['kind'],x['detail'],x['description'])
            if rule.leg=='unknown':
                paid,issue=None,UNVERIFIED
                break
            if rule in (RECEIPT,COUPON_IN):
                entries.append((x['posted'],rule.label,x['amount'],x['bid'],x['description']))
        else:
            paid,issue=receipt_evidence(r,entries,settled)
        # The status endpoint only returns the gross amount. Legacy rows with
        # no component fields need a new export, not another gross recheck.
        if paid==r['received'] and None in (r['paid'],r['platform']):continue
        if review_due(r['status'],r['received'],paid,None,None,issue)[0]:
            parts[sn]=(r,paid,issue)
    if not parts:return {}
    def related(keys,sql):
        keys=list(keys)
        for i in range(0,len(keys),400):
            batch=keys[i:i+400]
            yield from db.execute(sql+' and sn in ('+','.join('?'*len(batch))+')',(mid,*batch))
    cases=list(related(parts,"select * from cases where mid=? and status='退款成功' and day is not null"))
    refunded,charged={},{}
    if cases:
        bills=list(related({r['sn'] for r in cases},"select * from bills where mid=? and (kind='退款' or detail='退款退优惠券')"))
        links=reconcile(cases,bills,settled)
        refunded,charged,_=refund_totals(cases,links,order_vouchers(cases,bills,links,settled))
    return {sn:r['day'] for sn,(r,paid,issue) in parts.items()
            if review_due(r['status'],r['received'],paid,refunded.get(sn),charged.get(sn),issue)[0]}


def verify_record(order,day,*,sn=None,mid=None):
    if sn is not None and str(order.get('order_sn') or '').strip()!=sn:
        raise ValueError('最新订单编号不匹配')
    if mid is not None and not matches_mall(order,mid):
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
                save_checks(db,output)
            remaining.difference_update(item[1] for item in output)
            time.sleep(1.5)
        print('回款订单复核',len(needed)-len(remaining),'/',len(needed),flush=True)
        if remaining:raise ValueError('部分待核回款订单尚未返回')
