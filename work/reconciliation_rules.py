"""One release decision per shop and Beijing business day. All values are integer fen."""
from payment_reconciliation import matches,settled_matches
from profit_calc import ORDER_COST_GAP, SUPPLEMENT_COST_GAP, PRICE_CONFLICT, cost_gap

VERSION='pdd-daily-v4'

# The labels, routes and explanations are shared by the workbench and archive.
_DOMAINS={
    'payment':('支付','sales','payments','按支付日核对买家实付和平台优惠，逐单核对商家营销优惠。同日成交和跨日成团均按成交日核算实收。逐单核对买家回款和券入账时，已核实的未发货全退按冲销处理。'),
    'deal':('成交','funds','orderchecks','按成团日计算商家实收。跨日成团归成交日，未成团退款不计收入或售后损失。'),
    'refund':('退款','returns','exceptions','按退款成功日扣本金。符合条件的部分退款先冲减应收，实际扣款后不重复扣减。'),
    'cash':('资金','funds','cash','回款和充值不增加利润。退券、补偿和服务费按入账日计算，申诉补回及独立补贴按方向冲抵。'),
    'ads':('推广','ads','ads','按消耗日核对已结推广账户与官方分天花费。充值和结算券不重复算作推广花费。'),
    'cost':('商品成本','profit','costGaps','按成交日、规格和件数匹配生效成本。缺少成本不按零元计算。'),
    'orderCost':('整单成本','costs','orders','多规格订单按各规格件数计成本。按单费用不一致时，用实际整单成本替换，保留变更记录。'),
    'care':('售后成本','returns','care','按确认的实际回收价值和额外支出核算。未发货全退需有履约凭据才免成本。'),
    'profit':('经营利润','health','reconciliation','订单实收减商品成本、退款本金、推广消耗、平台净费用和其他经营净扣款。按订单和账单明细逐店逐日复算到分，分项差异不能相互抵消。'),
}
_KINDS={'collect':'同步补采','owner':'需商家补充','platform':'等待平台结算','conflict':'凭据不一致'}


def catalog():
    return dict(version=VERSION,kinds=dict(_KINDS),domains={
        key:dict(label=name,page=page,tab=tab,basis=basis)
        for key,(name,page,tab,basis) in _DOMAINS.items()})


def display_day(row,today):
    """One release rule for cached, archived and compatibility views. Never mutate the ledger."""
    day=row.get('day')
    audit=row.get('accounting') or {}
    if day and today and type(row.get('profit')) is int and not row.get('gaps'):
        if (day<today and row.get('profitConfirmed') is True and not row.get('estimated')
                and not row.get('incomeEstimated') and audit.get('state','verified')=='verified'
                and audit.get('replay','verified')=='verified'):
            return row
        if (day==today and row.get('profitConfirmed') is False
                and (row.get('estimated') is True or audit.get('state')=='open')
                and audit.get('state','open')=='open' and audit.get('replay','open')=='open'):
            return dict(row,estimated=True)
    if row.get('profit') is None and row.get('profitConfirmed') is False:return row
    return dict(row,profit=None,profitConfirmed=False,
                profitPendingReason=row.get('profitPendingReason') or '利润待核')


def profit_pending_reason(row, today):
    """Return the shared reason a shop-day cannot certify operating profit."""
    if not row:return '日期未覆盖'
    if row['day']>=today:return '当日未结'
    if row.get('profitConfirmed') is False:return row.get('profitPendingReason') or '利润待核'
    if row.get('gaps'):return '、'.join(row['gaps'])
    reason=_coverage(row)
    if reason:return reason
    if type(row.get('profit')) is not int:return '利润待核'
    return None


def _coverage(row):
    available=row.get('available',{})
    if (available.get('dealConflict') or not available.get('trade') or not available.get('orders')
            or row.get('reportedOrders')!=row.get('orders') or row.get('gmv') is None
            or (not available.get('dealEvidence') and row.get('detailOrders',row.get('orders'))!=row.get('orders'))):
        return '交易与订单待核'
    if not available.get('ads'):
        return row.get('adStatus') or '推广账户与分天报表待核'
    if not all(available.get(k) for k in ('refunds','debits','bills')):
        return '退款与资金待核'
    if row.get('estimated') or row.get('incomeEstimated'):return '仅有预估数据'
    return None


def _paid(row,p):
    """Use the original validator again on the final representation, after all joins."""
    paid=row['gmv']
    count=row['reportedOrders']
    net=p.get('paidAmount')
    if (any(type(v) is not int for v in (paid,count,net,p.get('amountDelta'),p.get('orderDelta')))
            or p.get('reportedAmount')!=paid or p.get('reportedOrders')!=count
            or p['amountDelta']!=net-paid or p['orderDelta']!=0):
        return False
    receipt=dict(p,dealOrders=row['detailOrders'],dealIncome=row['income'],paymentVerified=True,dealVerified=True)
    if 'settledReceipts' in p or p.get('settlementVerified'):
        receipt['paymentVerified']=False
        return (type(p.get('receiptDelta')) is int and p['receiptDelta']==0
                and row['available'].get('dealEvidence') is True
                and settled_matches(receipt,count,paid,row['detailOrders'],row['income'],row['day']))
    for field in ('pending','other','missingPayment'):
        receipt.setdefault(field,0)
    if 'remainingDelta' in p or p.get('marketingDiscount') or p['amountDelta']:
        if type(p.get('remainingDelta')) is not int or p['remainingDelta']!=0:return False
    if p.get('marketingDiscount') or p['amountDelta']:
        receipt['receiptCandidate']=paid
    return matches(receipt,count,paid,row['detailOrders'],row['income'])


def _check_inputs(row):
    """No daily or multi-store aggregate can clear a one-fen disagreement."""
    p=row.get('payment') or {}
    if ((row['available'].get('paymentProof') or p.get('verified') or p.get('checked')) and
            (not row['available'].get('paymentProof') or not _paid(row,p))):
        return 'payment','支付日分流金额、营销优惠或成交日实收不一致'
    if (any(type(row.get(k)) is not int or row[k]<0 for k in ('spend','adAccount','adReport','adDelta'))
            or row['adDelta']!=0 or not row['spend']==row['adAccount']==row['adReport']):
        return 'ads','利润扣除的推广消耗与已结账户、分天报表不一致'
    if (any(type(row.get(k)) is not int or row[k]<0 for k in ('refund','debited','receivableRefund','reportedRefund'))
            or not row['refund']==row['reportedRefund']==row['debited']+row['receivableRefund']):
        return 'refund','核算退款与日报、已扣本金及冲减应收不一致'
    parts=('otherGross','extra','recovery','cashback','subsidy')
    if (any(type(row.get(k)) is not int for k in parts)
            or row['otherGross']+row['extra']-row['recovery']-row['cashback']-row['subsidy']!=row['other']):
        return 'cash','其他净扣款与经营扣款、售后成本及补回金额不一致'
    return None


def _check(row):
    failure=_check_inputs(row)
    if failure:return failure
    legs=('income','cost','refund','spend','fee','other')
    if (any(type(row.get(k)) is not int for k in legs) or min(row['income'],row['cost'])<0
            or row['income']-sum(row[k] for k in legs[1:])!=row['profit']):
        return 'profit','利润与六项收支合计不符'
    return None


def home_issues(row):
    """Return only bounded reason codes. A verified profit alone is not a complete overview."""
    audit=row.get('accounting') or {}
    available=row.get('available') or {}
    problems={s['kind']+'.'+s['domain'] for s in audit.get('stops',())
              if s.get('kind') in _KINDS and s.get('domain') in _DOMAINS}
    sources={'trade':'payment','orders':'deal','paymentProof':'payment','dealEvidence':'deal',
             'refunds':'refund','debits':'refund','bills':'cash','ads':'ads','traffic':'traffic'}
    for source,domain in sources.items():
        if available.get(source) is not True and not any(p.endswith('.'+domain) for p in problems):
            problems.add('collect.'+domain)
    if audit.get('replay')=='conflict':problems.add('conflict.profit')
    if problems:return sorted(problems)
    if (audit.get('state')!='verified' or audit.get('replay')!='verified' or audit.get('stops')!=[]
            or audit.get('paymentBasis') not in ('direct','discount','settlement')
            or row.get('profitConfirmed') is not True or row.get('gaps')!=[] or _coverage(row)
            or type(row.get('missingCostOrders')) is not int or row['missingCostOrders']!=0
            or row.get('profitPendingReason')):
        return ['conflict.profit']
    if row.get('audit')!='核心核验通过':return ['conflict.source']
    payment=row.get('payment') or {}
    if audit['paymentBasis']!=_payment_basis(payment):return ['conflict.payment']
    for domain,keys in [('payment',('gmv','orders','reportedOrders','buyers')),
                        ('deal',('detailOrders',)),('traffic',('uv','pv')),
                        ('refund',('success','reportedRefundOrders','detailRefundOrders'))]:
        if any(type(row.get(k)) is not int or row[k]<0 for k in keys):return ['conflict.'+domain]
    if (row['success']!=row.get('reportedRefund') or row['reportedRefundOrders']!=row['detailRefundOrders']):
        return ['conflict.refund']
    if any(type(row.get(k)) is not int for k in ('cash','cashback','other')):return ['conflict.cash']
    if type(row.get('profit')) is not int:return ['conflict.profit']
    failure=_check(row)
    return ['conflict.'+failure[0]] if failure else []


def _reference(row,stops):
    """Display just the substantiated facts of a blocked day. Never estimate a missing leg."""
    def money(fen):
        return ('-' if fen<0 else '')+f'¥{abs(fen)//100:,}.{abs(fen)%100:02d}'
    account,report,delta=(row.get(k) for k in ('adAccount','adReport','adDelta'))
    if (all(type(v) is int for v in (account,report,delta)) and min(account,report)>=0
            and delta and account-report==delta):
        return (f'推广账户 {money(account)}，分天报表 {money(report)}，'
                f'账户{"多" if delta>0 else "少"} {money(abs(delta))}。系统随同步复核，当天未计入利润。')
    count=row.get('missingCostOrders')
    if (not stops or any(s['domain'] not in ('cost','orderCost') for s in stops)
            or not all(cost_gap(g) for g in row.get('gaps',()))
            or type(count) is not int or type(row.get('detailOrders')) is not int
            or not 0<count<=row['detailOrders'] or row.get('cost') is not None
            or _coverage(row) or _check_inputs(row)):return None
    legs=[row.get(k) for k in ('income','refund','spend','fee','other')]
    before=row.get('beforeCost')
    if (all(type(v) is int for v in [before,*legs]) and legs[0]>=0 and before==legs[0]-sum(legs[1:])):
        reason=(f'{count} 单成本待确认，含补差价 SKU 计费方式' if SUPPLEMENT_COST_GAP in row.get('gaps',())
                else f'仅缺 {count} 单商品成本')
        return f'{reason}。扣商品成本前余额 {money(before)}，未计入利润。'


def _stops(row,reason):
    a=row.get('available') or {}
    p=row.get('payment') or {}
    grouped={}
    def add(domain,kind,text):
        notes=grouped.setdefault((domain,kind),[])
        if text and text not in notes:notes.append(text)
    if not a.get('trade'):
        add('payment','collect','平台交易日报尚未完整核实')
    elif not (p.get('verified') or p.get('settlementVerified')) and (p.get('checked') or p.get('orderDelta') or p.get('amountDelta')
                                    or '支付与成交凭据待核' in row.get('gaps',())):
        if p.get('verification')=='platform':mode='platform'
        elif p.get('verification')=='conflict':mode='conflict'
        elif p.get('verification') in ('missing','discount_pending'):mode='collect'
        elif p.get('pending'):mode='platform'
        elif p.get('discountPending') or not p.get('checked') or p.get('missingPayment'):mode='collect'
        else:mode='conflict'
        add('payment',mode,p.get('reason') or '支付与成交凭据待核')
    if a.get('dealConflict'):
        add('deal','conflict','成交明细与实收账本不一致')
    elif not a.get('orders') and not any(k[0]=='payment' for k in grouped):
        add('deal','collect','缺少可核对的完整成交明细')
    if a.get('unmatchedRefundPosting'):
        add('refund','conflict','资金扣账与原单退款未对应')
    elif not a.get('refunds') or not a.get('debits'):
        add('refund','collect','退款日报、成功售后或本金扣账未核齐')
    if not a.get('bills'):add('cash','collect','资金账单缺少整日凭据')
    issues=row.get('cashIssues') or {}
    if issues:
        from cash_rules import SERVICE,UNKNOWN,DIRECTION,AMOUNT,AMBIGUOUS
        labels={r.code:r.issue for r in (SERVICE,UNKNOWN,DIRECTION,AMOUNT,AMBIGUOUS)}
        for code,count in sorted(issues.items()):
            kind='owner' if code==SERVICE.code else 'conflict'
            add('cash',kind,f'{count} 笔{labels.get(code,UNKNOWN.issue)}')
    if not a.get('ads'):
        note=row.get('adStatus') or '推广账户或分天花费待补采'
        if row.get('adDelta') not in (None,0) or '未分类' in note or '修订' in note:mode='conflict'
        elif '复核' in note or '未结' in note:mode='platform'
        else:mode='collect'
        add('ads',mode,note)
    for gap in row.get('gaps',()):
        if '回收价值' in gap or '额外成本' in gap:add('care','owner',gap)
        elif gap==PRICE_CONFLICT:add('cost','conflict',gap)
        elif gap==ORDER_COST_GAP:add('orderCost','owner',gap)
        elif cost_gap(gap) or 'SKU 成本' in gap:add('cost','owner',gap)
        elif '资金流水有待分类' in gap and not issues:add('cash','conflict',gap)
        elif '增量与资金流水' in gap or '净费用' in gap:add('cash','conflict',gap)
        elif '退款' in gap or '售后' in gap:
            if '缺' in gap or '待补' in gap or '未见' in gap:kind='collect'
            elif '不符' in gap or '不一致' in gap or '冲突' in gap:kind='conflict'
            else:kind='collect'
            add('refund',kind,gap)
        elif '履约' in gap or '发货' in gap or '多商品' in gap:add('deal','conflict',gap)
        elif '六项' in gap or '利润分项' in gap:add('profit','conflict',gap)
    if not grouped:add('profit','collect',reason)
    return [dict(domain=d,kind=k,reason='。'.join(v)) for (d,k),v in grouped.items()]


def _payment_basis(payment):
    return 'settlement' if payment.get('settlementVerified') else 'discount' if payment.get('marketingDiscount') else 'direct'


def certify(row,today):
    """Seal the display, decision and export views on the same immutable inputs."""
    reason=profit_pending_reason(row,today)
    stops=[]
    if reason is None:
        failure=_check(row)
        if failure:
            domain,reason=failure
            row.update(profit=None,beforeCost=None)
            row['gaps']=[reason]
            stops=[dict(domain=domain,kind='conflict',reason=reason)]
    elif row['day']<today:
        stops=_stops(row,reason)
        if '支付与成交凭据待核' in reason:
            precise=next((s['reason'] for s in stops if s['domain']=='payment'),None)
            if precise:reason=reason.replace('支付与成交凭据待核',precise)
    p=row.get('payment') or {}
    # A different gap (such as costs) may have stopped profit certification
    # before the payment proof was checked. Do not reuse an upstream flag.
    a=row.get('available') or {}
    basis='unverified'
    if (a.get('paymentProof') and a.get('trade') and a.get('orders') and not a.get('dealConflict')
            and not row.get('incomeEstimated') and row.get('orders')==row.get('reportedOrders')
            and all(type(row.get(k)) is int for k in ('gmv','reportedOrders','detailOrders','income'))
            and _paid(row,p)):
        basis=_payment_basis(p)
    elif reason is None and not a.get('paymentProof'):
        basis='legacy'
    state='verified' if reason is None else 'open' if row['day']>=today else 'blocked'
    row.update(profitConfirmed=reason is None,profitPendingReason=reason,
               accounting=dict(state=state,paymentBasis=basis,stops=stops))
    if state=='blocked':
        reference=_reference(row,stops)
        if reference:row['accounting']['reference']=reference
