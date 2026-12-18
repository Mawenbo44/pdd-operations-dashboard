"""Read-time reconciliation of missing merchant daily fields. Source snapshots stay immutable."""
import datetime as dt
from contextlib import closing
from pathlib import Path
import json

from business_ledger import connect,TZ,verified_days
from trade_display import FIELDS
from source_identity import matches_mall


def resolve(raw,markers,uv,empty_orders,empty_refunds,*,zero_export=False):
    """Fill only whole, empty metric groups with independent business evidence."""
    if not isinstance(raw,dict) or not isinstance(markers,str) or len(markers)!=6 or set(markers)-{'-','V'}:return None
    if any((raw.get(k) is None)!=(m=='-') for k,m in zip(FIELDS,markers)):return None
    effective=dict(raw)
    updates=[]
    if empty_orders and markers[:3]=='---' and type(uv) is int:
        if ((uv==0 and raw.get('payUvRto') is None)
                or ((uv>0 or (uv==0 and zero_export)) and type(raw.get('payUvRto')) in (float,int)
                    and raw['payUvRto']==0)):
            effective.update({k:0 for k in FIELDS[:3]})
            updates.append('无成交')
    if empty_refunds and markers[4:]=='--':
        effective.update({k:0 for k in FIELDS[4:]})
        updates.append('无成功退款')
    if not updates:return None
    na=uv==0 and '无成交' in updates
    if na:updates.append('无访客，转化率不适用')
    complete=all(effective.get(k) is not None or (k=='payUvRto' and na) for k in FIELDS)
    return dict(payload=effective,reason='、'.join(updates),complete=complete,na=na)


def lookup(main,folder,mid):
    if not (Path(folder)/'collection.db').is_file():return {}
    tables={r[0] for r in main.execute("select name from sqlite_master where type='table'")}
    if not {'detail_daily','detail_coverage','p_loaded','p_sale','p_ref'}<=tables:return {}
    with closing(connect(folder,True)) as db:
        db.execute('begin')
        return derive(main,db,mid)


def derive(main,db,mid):
    from refund_links import reconcile
    if not db.execute("select 1 from sqlite_master where name='trade_display'").fetchone():return {}
    today=dt.datetime.now(TZ).date()
    lo,hi=str(today-dt.timedelta(days=89)),str(today)
    def closed(source):
        return {d for d,t in verified_days(db,mid,source).items() if lo<=d<hi and t[:10]>d}
    bills=closed('bills')
    orders=closed('orders')
    refunds=closed('refunds')
    display={d:v for d,v in db.execute("select day,markers from trade_display where mid=? and datetime(checked,'+8 hours')>=datetime(day,'+27 hours')",(mid,))}
    if not display:return {}
    required={'p_sale','p_loaded','p_ref','detail_daily','detail_coverage'}
    schema='mainshop' if db is main else 'main'
    if not required<={r[0] for r in main.execute(f"select name from {schema}.sqlite_master where type='table'")}:return {}
    uv=dict(db.execute("""select t.day,t.uv from traffic t join source_days s on t.mid=s.mid and t.day=s.day
        where t.mid=? and t.gid='' and t.pv>=t.uv and t.uv>=0 and s.source='traffic' and s.status='complete' and datetime(s.stamp,'+8 hours')>=datetime(t.day,'+27 hours')""",(mid,)))
    loaded=list(main.execute("select kind,lo,hi from p_loaded where mid=? and rows>=0",(mid,)))
    def covered(kind,d):
        return any(k==kind and a<=d<=b for k,a,b in loaded)
    sales={x[0] for x in main.execute('select distinct day from p_sale where mid=?',(mid,))}
    sales.update(x[0] for x in db.execute('select distinct day from parts where mid=?',(mid,)))
    # A payment can precede the deal or end in a refund without a deal.
    # Either the exported payment count or an individual row rules out zero.
    tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    paid=set()
    if any(col[1]=='sold' for col in db.execute('pragma table_info(traffic)')):
        paid.update(d for d, in db.execute("""select distinct day from traffic
            where mid=? and day>=? and day<? and gid<>'' and sold>0""",(mid,lo,hi)))
    if 'product_payment' in tables:
        # SKU-independent payment evidence may have refreshed when UV/PV did
        # not. Even a retained positive observation prevents inferring zero.
        paid.update(d for d, in db.execute('''select distinct day from product_payment
            where mid=? and day>=? and day<? and (orders>0 or qty>0 or amount_cent>0)''',(mid,lo,hi)))
    if 'payment_orders' in tables:
        paid.update(d for d, in db.execute(
            "select distinct substr(paid_at,1,10) from payment_orders where mid=? and paid_at is not null",(mid,)))
    zero_days=set()
    if 'payment_days' in tables:
        if 'payment_orders' in tables:
            zero_days={r[0] for r in db.execute('''select day from payment_days where mid=? and paid_n=0
                and deal_n=0 and datetime(checked,'+8 hours')>=datetime(day,'+27 hours')''',(mid,))}
        paid.update(d for d, in db.execute(
            "select day from payment_days where mid=? and paid_n is not 0",(mid,)))
    cases=list(db.execute("select * from cases where mid=? and status='退款成功'",(mid,)))
    successful={x['day'] for x in cases}
    successful.update(x[0] for x in main.execute("select distinct day from p_ref where mid=? and status='退款成功'",(mid,)))
    from business_ledger import is_shipping_compensation
    charges=[b for b in db.execute("select * from bills where mid=? and (kind='退款' or detail='退款退优惠券')",(mid,))
             if not is_shipping_compensation(b)]
    links=reconcile(cases,charges,bills)
    from refund_links import verified_order_ids
    tied={bid for ids in verified_order_ids(cases,charges,links,bills).values() for bid in ids}
    # A later bank posting belongs to its verified earlier refund, not to a new refund on posting day.
    unknown={r['day'] for r in charges if r['bid'] not in tied}
    proof={}
    for day,payload in main.execute("""select d.state_date,d.payload from detail_daily d
        join detail_coverage c on d.mall_id=c.mall_id and d.state_date=c.day and c.kind='daily'
        where d.mall_id=? and d.state_date>=? and d.state_date<? and c.row_count=1
        and c.status='partial' and datetime(c.updated_at,'+8 hours')>=datetime(c.day,'+27 hours')""",(mid,lo,hi)):
        if day not in display or day not in bills:continue
        raw=json.loads(payload)
        if not matches_mall(raw,mid) or raw.get('stateDate')!=day:continue
        pay=day in orders and covered('orders',day) and day not in sales and day not in paid
        ref=(day in refunds and covered('refunds',day) and None not in successful and day not in successful
             and day not in unknown)
        item=resolve(raw,display[day],uv.get(day),pay,ref,zero_export=day in zero_days)
        if item:proof[day]=item
    return proof


def overlay(report,proof):
    """Use effective values for calculations; keep raw data and labels for inspection."""
    for r in report['daily']:
        info=proof.get(r['day'])
        if info:
            r['original_payload']=r['payload']
            r['payload']=json.dumps(info['payload'],ensure_ascii=False)
            r['basis']=info['reason']
    for row in report['coverage']:
        d=row['day']
        if row['kind']=='daily' and d in proof and proof[d]['complete'] and row['status']=='partial':
            row['source_status']=row['status']
            row['status']='complete'
