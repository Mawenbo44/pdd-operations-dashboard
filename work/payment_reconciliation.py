"""Validate a payment-to-deal explanation against the current, shop-scoped books."""
from collections import Counter
from contextlib import closing
import datetime as dt
from pathlib import Path
import sqlite3


def matches(row,paid_orders,paid_amount,deal_orders,deal_income):
    """All monetary values are integer fen. Payment and settlement are distinct."""
    if not row or any(row.get(k) is not True for k in ('verified','paymentVerified','dealVerified')):
        return False
    fields=('paidOrders','paidAmount','dealOrders','dealIncome','sameDay','laterDeals',
            'priorPaid','noDealRefunds','pending','other','missingPayment')
    values=(paid_orders,paid_amount,deal_orders,deal_income)
    if any(type(v) is not int or v<0 for v in values+tuple(row.get(k) for k in fields)):return False
    if 'receiptCandidate' in row:
        # Recheck both equations on every consumer's snapshot. A nonzero
        # difference alone can never become an inferred marketing coupon.
        gross,marketing,multi,threshold=(row.get(k) for k in
            ('goodsTotal','marketingDiscount','multiDiscount','thresholdDiscount'))
        if (any(type(v) is not int or v<0 for v in (gross,marketing,multi,threshold,row['receiptCandidate']))
                or not marketing or not paid_orders==deal_orders==row['sameDay']>0
                or paid_amount!=row['receiptCandidate'] or paid_amount!=gross-multi-threshold
                or deal_income+marketing!=paid_amount):
            return False
        values=(paid_orders,deal_income,deal_orders,deal_income)
    return (values==tuple(row[k] for k in fields[:4])
            and row['pending']==row['other']==row['missingPayment']==0
            and paid_orders==row['sameDay']+row['laterDeals']+row['noDealRefunds']
            and deal_orders==row['sameDay']+row['priorPaid']
            and (paid_orders>0 or paid_amount==0) and (deal_orders>0 or deal_income==0))


def _compare_sales(db,mid,days,cache):
    """Compare raw incremental sales before the historical export replaces estimates."""
    from profit_calc import cents
    sales=(cache or {}).get('sales',{})
    covered=set((cache or {}).get('order_days',()))
    stamp=(cache or {}).get('stamp','')[:10]
    conflicts=set()
    disputed=set()
    seen={}
    totals=Counter()
    counts=Counter()
    columns={row[1] for row in db.execute('pragma table_info(p_sale)')}
    fields=','.join(k if k in columns else 'null' for k in ('goods_id','spec','qty'))
    for sn,day,value,gid,spec,qty in db.execute(f"""select sn,day,income,{fields}
            from p_sale where mid=? and day is not null""",(mid,)):
        if sn in seen:
            conflicts.update((day,seen[sn]))
            disputed.add(sn)
        seen[sn]=day
        if day in days:
            if not sn or cents(value) is None:conflicts.add(day)
            else:
                totals[day]+=value
                counts[day]+=1
        if sn not in sales:
            if day in covered and day<stamp:
                conflicts.add(day)
                disputed.add(sn)
            continue
        date,amount,goods,variant,units=sales[sn]
        if (date!=day or cents(amount) is None or amount!=value or str(goods)!=str(gid)
                or str(variant or '').strip()!=str(spec or '').strip()
                or type(units) is not int or units<=0 or units!=qty):
            conflicts.update((date,day))
            disputed.add(sn)
    for sn,values in sales.items():
        if sn not in seen:
            conflicts.add(values[0])
            disputed.add(sn)
    return counts,totals,conflicts,disputed


def read_checked(folder,mid,ledger,cache=None):
    """Do not trust persisted flags or allow a payment file to replace a missing export."""
    if not ledger.execute("select 1 from sqlite_master where name='payment_days'").fetchone():return {}
    from payment_evidence import read,_daily
    from profit_calc import TZ
    from incremental_profit import read_cache
    source=read(folder,mid)
    if not source:return {}
    if cache is None:cache=read_cache(Path(folder),mid)
    if cache and cache['mid']!=mid:raise ValueError('增量订单与支付报表店铺不符')
    with closing(sqlite3.connect((Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('begin')
        spans=list(db.execute("select lo,hi from p_loaded where mid=? and kind='orders' and rows>=0",(mid,)))
        # Reuse the same strict evidence policy on this second snapshot. A
        # partial row qualifies only when trade_proof independently resolves it.
        daily=_daily(db,mid,min(source),max(source),folder)
        counts,totals,conflicts,disputed=_compare_sales(db,mid,source,cache)
    # A changed receipt can invalidate the earlier payment day's explanation
    # as well as the day it was booked. Never move the sale to the payment day.
    if disputed:
        for sn,paid,deal in ledger.execute('select sn,paid_at,deal_at from payment_orders where mid=?',(mid,)):
            if sn in disputed:
                conflicts.update(t[:10] for t in (paid,deal) if t)
    today=dt.datetime.now(TZ).date().isoformat()
    result={}
    from discount_evidence import proof
    covered=set((cache or {}).get('order_days',()))
    closed=(cache or {}).get('stamp','')[:10]
    for day,info in source.items():
        paid=daily.get(day)
        reason=None
        if day>=today or not paid:reason='支付日报尚未核实'
        elif not any(lo and hi and lo<=day<=hi for lo,hi in spans):reason='原成交报表覆盖待核'
        elif day in conflicts:reason='增量与成交报表订单冲突'
        elif info.get('receiptCandidate') is not None:
            reason='商家营销优惠与日报差额待逐单核对'
            if day in covered and day<closed:
                amounts=proof(ledger,mid,day,counts[day],totals[day])
                if amounts:
                    candidate=dict(info,**amounts,verified=True,paymentVerified=True)
                    if matches(candidate,*paid,counts[day],totals[day]):
                        info=dict(candidate,reason='商家营销优惠已逐单核实，日报与订单金额已对平')
                        reason=None
        elif not matches(info,*paid,counts[day],totals[day]):
            reason=info.get('reason') if not info.get('verified') else '支付与成交证据不一致'
            reason=reason or '支付与成交证据待核'
        result[day]=dict(info,verified=reason is None)
        if reason:result[day]['reason']=reason
    return result
