"""Read-only reconciliation, in cents, of buyer payment, coupon and eventual receipts."""
from collections import defaultdict


def subsidies(orders,receipts):
    groups=defaultdict(list)
    deposits=defaultdict(list)
    for r in orders:
        if r[0] and r[1] and r[9]!='已取消':groups[r[1]].append(r)
    for d,sn,_,cat,v,*_ in receipts:
        if cat in ('订单回款','优惠券补贴'):deposits[sn].append((d,cat,v))
    out=[]
    for sn,lines in groups.items():
        row=lines[0]
        if len(lines)!=1:
            out.append([row[0],sn,*([None]*8),'多行待核'])
            continue
        paid,promo,received=row[6:9]
        entries=deposits.get(sn,[])
        last=max((d for d,_,_ in entries),default=None)
        def part(key,expected,entries=entries):
            values=[v for _,cat,v in entries if key==cat]
            if values and all(type(x) is int and x>0 for x in values):return sum(values)
            if not values and entries and expected==0:return 0
        repayment=part('订单回款',paid)
        coupon=part('优惠券补贴',promo)
        delta=coupon-promo if None not in (coupon,promo) else None
        total=repayment+coupon if None not in (repayment,coupon) else None
        if None in (received,paid,promo):state='订单字段待核'
        elif paid+promo!=received:state='订单构成差异'
        elif not entries:state='退款单未见回款' if '退款' in str(row[9]) else '未见回款'
        elif total is None:state='回款分项待核'
        elif delta or repayment!=paid:state='分项金额差异'
        else:state='核对一致'
        out.append([row[0],sn,paid,promo,received,repayment,coupon,total,delta,last,state])
    return dict(fields='成交日 订单号 买家实付¥ 平台优惠¥ 订单实收¥ 订单回款¥ 优惠券入账¥ 合计入账¥ 券差额¥ 最后入账日 核验状态'.split(),rows=out)


def restriction_changes(balance,limits,verified_empty):
    """Compare observations only. Missing, ambiguous or conflicting details cannot prove release."""
    amounts=defaultdict(lambda:defaultdict(list))
    for day,clock,reason,value,_ in limits:
        amounts[day,clock][reason].append(value)
    previous=None
    prior_time=None
    result=[]
    for row in sorted(balance,key=lambda r:r[:2]):
        key=tuple(row[:2])
        current=amounts[key]
        if (bool(current)!=(row[-1]=='限制中')) or (not current and key not in verified_empty):
            result.append([*key,'快照待核',None,None,None,prior_time])
            continue
        def value(sample,reason):
            group=(sample or {}).get(reason)
            return sum(group) if group and None not in group else None
        for reason in sorted(set(previous or {})|set(current)):
            old,new=value(previous,reason),value(current,reason)
            if previous is None:state='首次观察'
            elif reason not in current:state='本次未见'
            elif reason not in previous:state='新增记录'
            elif len(previous[reason])!=len(current[reason]):state='记录数变化'
            elif old==new:continue
            elif None in (old,new):state='披露情况变化'
            else:state='金额变化'
            result.append([*key,state,reason,old,new,prior_time])
        previous,prior_time=current,' '.join(key)
    return dict(fields='采集日期 采集时间 观察状态 限制原因 上次金额¥ 本次金额¥ 上次有效时间'.split(),rows=result)
