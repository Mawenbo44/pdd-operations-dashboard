"""Validate a payment-to-deal explanation against the current, shop-scoped books."""
from collections import Counter
from contextlib import closing, contextmanager
from contextvars import ContextVar
from copy import deepcopy
import datetime as dt
from pathlib import Path
import sqlite3


FLOW_FIELDS=('sameDayAmount','laterDealsAmount','noDealRefundAmount','sameDayIncome','priorPaidAmount')


def _flows(row):
    """Partition payment amounts and booked receipts on their own dates."""
    if not any(k in row for k in FLOW_FIELDS):return 'receiptCandidate' not in row
    values=tuple(row.get(k) for k in FLOW_FIELDS)
    if any(type(v) is not int or v<0 for v in values):return False
    same,later,cancelled,earned,prior=values
    return (row['paidAmount']==same+later+cancelled and row['dealIncome']==earned+prior
            and all(row[k] or not amount for k,amount in (
                ('sameDay',same),('sameDay',earned),('priorPaid',prior),('laterDeals',later),
                ('noDealRefunds',cancelled))))


def matches(row,paid_orders,paid_amount,deal_orders,deal_income):
    """All monetary values are integer fen. Payment and settlement are distinct."""
    if row and ('settledReceipts' in row or row.get('settlementVerified')):return False
    if not row or any(row.get(k) is not True for k in ('verified','paymentVerified','dealVerified')):
        return False
    fields=('paidOrders','paidAmount','dealOrders','dealIncome','sameDay','laterDeals',
            'priorPaid','noDealRefunds','pending','other','missingPayment')
    values=(paid_orders,paid_amount,deal_orders,deal_income)
    if any(type(v) is not int or v<0 for v in values+tuple(row.get(k) for k in fields)):return False
    if not _flows(row):return False
    if 'receiptCandidate' in row:
        # Recheck both equations on every consumer's snapshot. A nonzero
        # difference alone can never become an inferred marketing coupon.
        keys=('goodsTotal','freight','marketingDiscount','multiDiscount','thresholdDiscount','receiptCandidate')
        if any(type(row.get(k)) is not int or row[k]<0 for k in keys):return False
        gross,freight,marketing,multi,threshold,reported=(row[k] for k in keys)
        if (not marketing or not paid_orders or paid_amount!=reported
                or reported!=gross+freight-multi-threshold or reported!=row['paidAmount']+marketing
                or row['sameDayIncome']!=row['sameDayAmount']):
            return False
        values=(paid_orders,row['paidAmount'],deal_orders,deal_income)
    return (values==tuple(row[k] for k in fields[:4])
            and row['pending']==row['other']==row['missingPayment']==0
            and paid_orders==row['sameDay']+row['laterDeals']+row['noDealRefunds']
            and deal_orders==row['sameDay']+row['priorPaid']
            and (paid_orders>0 or paid_amount==0) and (deal_orders>0 or deal_income==0))


def _bridge_matches(row,evidence):
    bridge=evidence.get('bridge')
    if not isinstance(bridge,dict) or set(bridge)!={'sameDay','laterDeals','priorPaid'}:return False
    fields={'orders','buyer','coupon','voidBuyer','voidCoupon','voidOrders'}
    for name,part in bridge.items():
        if (not isinstance(part,dict) or set(part)!=fields or
                any(type(v) is not int or v<0 for v in part.values())):return False
        count,void=part['orders'],part['voidOrders']
        actual=part['buyer']+part['coupon']
        reversed_amount=part['voidBuyer']+part['voidCoupon']
        if (count!=row[name] or void>count or bool(void)!=bool(part['voidBuyer'])
                or bool(void)!=bool(reversed_amount) or bool(actual)!=(void<count)
                or actual+reversed_amount!=row[name+'Amount']):return False
    same,prior,later=(bridge[k] for k in ('sameDay','priorPaid','laterDeals'))
    return (type(evidence.get('reversed')) is int
            and evidence['reversed']==sum(g['voidBuyer']+g['voidCoupon'] for g in (same,prior))
            and all(evidence[k]==same[k]+prior[k] for k in ('buyer','coupon','orders'))
            and sum(g['buyer']+g['voidBuyer'] for g in (same,later))<=evidence['reported'])


def settled_matches(row,paid_orders,paid_amount,deal_orders,deal_income,day):
    """A receipt proof certifies revenue, never the raw statistical payment total."""
    if (not row or row.get('verified') is not False or row.get('paymentVerified') is not False
            or row.get('dealVerified') is not True or row.get('settlementVerified') is not True
            or row.get('verification')!='settled' or 'receiptCandidate' in row
            or row.get('marketingDiscount') or row.get('remainingDelta') is not None):
        return False
    evidence=row.get('settledReceipts')
    if (not isinstance(evidence,dict) or not day or evidence.get('day')!=day
            or not row.get('checked') or evidence.get('checked')!=row['checked']):
        return False
    amounts=('orders','buyer','coupon','total','reported','goods','freight','discount')
    fields=('paidOrders','paidAmount','dealOrders','dealIncome','sameDay','laterDeals','noDealRefunds',
            'priorPaid','pending','other','missingPayment','settlementCandidate',*FLOW_FIELDS)
    values=(paid_orders,paid_amount,deal_orders,deal_income)
    if any(type(v) is not int or v<0 for v in (
            *values,*(row.get(k) for k in fields),*(evidence.get(k) for k in amounts))):
        return False
    if 'bridge' in evidence or 'reversed' in evidence or row['laterDeals'] or row['priorPaid']:
        if not _bridge_matches(row,evidence):return False
    elif evidence['buyer']>paid_amount:return False
    return (paid_orders==row['paidOrders']==row['sameDay']+row['laterDeals']>0
            and deal_orders==row['dealOrders']==row['sameDay']+row['priorPaid']==evidence['orders']
            and row['pending']==row['other']==row['missingPayment']==0
            and row['noDealRefunds']==0 and row['sameDayAmount']==row['sameDayIncome'] and _flows(row)
            and paid_amount==evidence['reported']==row['settlementCandidate']<row['paidAmount']
            and deal_income==row['dealIncome']==evidence['total']
            and deal_income==evidence['buyer']+evidence['coupon']+evidence.get('reversed',0)
            and deal_income==evidence['goods']+evidence['freight']-evidence['discount'])


def accounting_matches(row,paid_orders,paid_amount,deal_orders,deal_income,day):
    return (matches(row,paid_orders,paid_amount,deal_orders,deal_income)
            or settled_matches(row,paid_orders,paid_amount,deal_orders,deal_income,day))


def _compare_sales(db,mid,days,cache):
    """Compare raw incremental sales before the historical export replaces estimates."""
    from profit_calc import cents
    sales=(cache or {}).get('sales',{})
    import order_bundles
    compositions=(cache or {}).get('orderItems',{})
    if not isinstance(compositions,dict):compositions={}
    bundles=order_bundles.load(db,mid) if sales else {}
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
        if sn in bundles or sn in compositions:
            if order_bundles.same_quick(bundles.get(sn),sales[sn],compositions.get(sn)):continue
            conflicts.update((date,day))
            disputed.add(sn)
        elif (date!=day or cents(amount) is None or amount!=value or str(goods)!=str(gid)
                or str(variant or '').strip()!=str(spec or '').strip()
                or type(units) is not int or units<=0 or units!=qty):
            conflicts.update((date,day))
            disputed.add(sn)
    for sn,values in sales.items():
        if sn not in seen:
            conflicts.add(values[0])
            disputed.add(sn)
    return counts,totals,conflicts,disputed


_snapshot=ContextVar('payment_snapshot',default=None)


@contextmanager
def shared_read(folder,mid):
    """Share one proof only inside a read whose caller rejects any source change."""
    token=_snapshot.set((Path(folder).resolve(),mid,{}))
    try:yield
    finally:_snapshot.reset(token)


def read_checked(folder,mid,ledger,cache=None):
    scope=_snapshot.get()
    if not scope or scope[:2]!=(Path(folder).resolve(),mid) or not ledger.in_transaction:
        return _read_checked(folder,mid,ledger,cache)
    # The report and profit model read the same shop through separate read-only
    # transactions. Never accept a different database or incremental input.
    path=next((r[2] for r in ledger.execute('pragma database_list') if r[1]=='main'),None)
    if path!=str(scope[0]/'collection.db'):
        return _read_checked(folder,mid,ledger,cache)
    memo=scope[2]
    if not memo or memo['cache']!=cache:
        memo.update(cache=cache,proof=_read_checked(folder,mid,ledger,cache))
    return deepcopy(memo['proof'])


def _read_checked(folder,mid,ledger,cache=None):
    """Do not trust persisted flags or allow a payment file to replace a missing export."""
    tables={r[0] for r in ledger.execute("select name from main.sqlite_master where type='table'")}
    started=('source_state' in tables and ledger.execute(
        "select 1 from source_state where mid=? and source='payment_export'",(mid,)).fetchone())
    manifest={d for d, in ledger.execute("select day from source_days where mid=? and source='payments'",
                                         (mid,))} if 'source_days' in tables else set()
    if not started and not manifest and 'payment_days' not in tables:return {}
    from payment_evidence import read,_daily
    from profit_calc import TZ
    from incremental_profit import read_cache
    source=read(folder,mid)
    # Once a payment export exists for this shop, a missing day must not
    # silently revert to the legacy order-count-only comparison.
    from business_ledger import verified_days
    if not started and not source and 'payment_days' in tables:
        started=ledger.execute('select 1 from payment_days where mid=? limit 1',(mid,)).fetchone()
    if (started or source or manifest) and {'source_days','parts'}<=tables:
        # A day with a verified empty sales export and no recorded
        # payment is still checked independently against the zero daily.
        active=manifest|{d for d, in ledger.execute('select distinct day from parts where mid=?',(mid,))}
        if 'payment_orders' in tables:
            active.update(d for d, in ledger.execute(
                'select distinct substr(paid_at,1,10) from payment_orders where mid=?',(mid,)))
        for day,seen in verified_days(ledger,mid,'orders').items():
            if day in active and day<seen[:10] and day not in source:
                source[day]=dict(verified=False,paymentVerified=False,dealVerified=False,verification='missing',
                                 reason='支付报表当日覆盖缺失，需补采含支付时间的完整订单')
    if not source or all(not i.get('checked') and i.get('verification')=='missing'
                         and i.get('verified') is False for i in source.values()):return source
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
    from discount_evidence import scan
    groups=scan(ledger,mid,{d for d,r in source.items() if r.get('receiptCandidate') is not None},folder=folder)
    covered=set((cache or {}).get('order_days',()))
    closed=(cache or {}).get('stamp','')[:10]
    candidates={d:r for d,r in source.items() if 'settlementCandidate' in r and d not in conflicts}
    if candidates:
        from settlement_evidence import settled_days
        settlements=settled_days(ledger,mid,candidates,cache,today,folder=folder,source=source,conflicts=conflicts)
    else:settlements={}
    for day,info in source.items():
        paid=daily.get(day)
        reason=None
        status='conflict'
        if day>=today or not paid:
            reason='支付日报尚未核实'
            status='missing'
        elif not any(lo and hi and lo<=day<=hi for lo,hi in spans):
            reason='原成交报表覆盖待核'
            status='missing'
        elif day in conflicts:reason='增量与成交报表订单冲突'
        elif day in groups:
            group=groups[day]
            scope=group.sold|{day}
            info=dict(info,discountOrders=group.discounted,discountPending=0)
            if group.invalid or len(group.seen)!=info['paidOrders']:
                reason='支付明细与商品、邮费或优惠凭据冲突'
            elif (not scope<=covered or max(scope)>=min(today,closed)
                  or not all(source.get(d,{}).get('dealVerified') for d in scope)):
                reason='支付日或跨日成交原报表待补齐'
                status='missing'
            elif scope & conflicts:
                reason='跨日成交订单与增量明细冲突'
            elif group.pending:
                reason=f'商家营销优惠待逐单核对，剩余 {len(group.pending)} 笔'
                if group.unsupported:
                    labels='、'.join(sorted(set(group.unsupported.values()))[:3])
                    reason+=f'，待识别的店铺优惠来源「{labels}」'
                info['discountPending']=len(group.pending)
                status='discount_pending'
            else:
                reason='店铺优惠来源与日报差额不符'
                amounts=group.proof(info['paidOrders'],info['paidAmount'])
                if amounts:
                    candidate=dict(info,**amounts,verified=True,paymentVerified=True)
                    if matches(candidate,*paid,counts[day],totals[day]):
                        info=dict(candidate,reason='商家营销优惠已逐单核实，日报与订单金额已对平')
                        reason=None
        elif day in settlements:
            candidate=dict(info,settlementVerified=True,verification='settled',settledReceipts=settlements[day])
            if settled_matches(candidate,*paid,counts[day],totals[day],day):
                note=('逐单核实回款与未发货全退，按成交日计收入、退款日扣回'
                      if settlements[day].get('reversed') else '订单实收、买家回款和平台券入账逐单一致，按实收核算')
                result[day]=dict(candidate,reason=note)
                continue
            reason=info['reason']
        elif not matches(info,*paid,counts[day],totals[day]):
            reason=info.get('reason') if not info.get('verified') else '支付与成交证据不一致'
            reason=reason or '支付与成交证据待核'
            if info.get('verification') in ('missing','platform'):
                status=info['verification']
        result[day]=dict(info,verified=reason is None,verification=status if reason else 'verified')
        if reason:result[day]['reason']=reason
    return result
