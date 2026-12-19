"""Reconcile merchant reports in integer cents. Missing evidence stays unknown."""
from collections import defaultdict
import datetime as dt
from decimal import Decimal, InvalidOperation
import json

from profit_store import cash
from payment_reconciliation import accounting_matches as payment_matches

TZ = dt.timezone(dt.timedelta(hours=8))
PRICE_CONFLICT='商品成本与版本明细复算不符'
FEE_CONFLICT='平台净费用与变更记录复算不符'
ORDER_COST_GAP='多规格订单需补整单实际成本'
SKU_COST_GAP='SKU 成本或件数待核'
SUPPLEMENT_COST_GAP='补差价 SKU 成本计法待确认'


def cost_gap(reason):
    return reason in (ORDER_COST_GAP,SKU_COST_GAP,SUPPLEMENT_COST_GAP) or reason.endswith('件缺成本')


def cents(value, *, signed=False):
    """Read an already-denominated amount without coercing None or bool."""
    return value if type(value) is int and (signed or value >= 0) else None


def yuan(value):
    try:
        return cash(value)
    except (ValueError, InvalidOperation):
        return None


def count(value):
    try:
        number = Decimal(str(value))
        if number.is_finite() and 0 <= number <= 2**63 - 1 and number == int(number):
            return int(number)
    except InvalidOperation:
        pass
    return None


def known_sum(values):
    total = 0
    for value in values:
        if value is None:
            return None
        total += value
    return total


def grouped(rows):
    result = defaultdict(list)
    for row in rows:
        if row['day']:
            result[row['day']].append(row)
    return result


def valid_coverage(row, size):
    # An otherwise complete mid-day snapshot cannot prove a settled day.
    return bool(row and row['status'] == 'complete' and row['row_count'] == size and row['settled'])


def report(trade):
    try:
        raw = json.loads(trade or '{}')
    except (TypeError, ValueError):
        raw = {}
    return raw if isinstance(raw, dict) else {}


def refund_detail(refunds, coupon=0):
    """Compare the whole successful-claim ledger, never a subtotal of matched debits."""
    if any(r['status']!='退款成功' or not r['sn'] or r.get('conflict') for r in refunds):
        return None
    gross=known_sum(cents(r['cents']) for r in refunds)
    return gross-coupon if gross is not None and cents(coupon) is not None and coupon<=gross else None


def report_gaps(trade, day, orders, refund, refund_orders, *, payment_verified=False):
    raw = report(trade)
    gaps = []
    if raw.get('stateDate', day) != day or yuan(raw.get('payOrdrAmt')) is None:
        gaps.append('交易日报待补采')
    paid_orders = count(raw.get('payOrdrCnt'))
    if paid_orders is None:
        gaps.append('支付单数待核')
    elif paid_orders != orders and not payment_verified:
        gaps.append(f'支付 {paid_orders} 单，明细 {orders} 单')
    reported = yuan(raw.get('sucRfOrdrAmt1d'))
    if reported is None:
        gaps.append('退款日报待核')
    elif refund is not None and reported != refund:
        gaps.append(f'退款日报与明细相差 ¥{abs(reported - refund)/100:.2f}')
    # Multiple after-sales references may belong to the same order.
    reported_count=count(raw.get('sucRfOrdrCnt1d'))
    if reported_count is None:
        gaps.append('退款日报单数待核')
    elif refund_orders is not None and reported_count!=refund_orders:
        gaps.append('退款单数与日报不符')
    return gaps


def calculate_day(day, sales, refunds, promos, manual, trade, coverage, loaded, costs, today, inc,*,exemptions=None,line_costs=None):
    gaps = []
    if day >= today:
        gaps.append('当日尚未结算' if day == today else '日期尚未到达')
    if not valid_coverage(coverage.get(('daily', day)), 1):
        gaps.append('交易日报待补采')
    raw = report(trade)

    def imported(kind):
        return any(lo <= day <= hi for lo, hi in loaded.get(kind, ()))

    if not imported('orders'):
        gaps.append('缺订单报表')
    orders = {row['sn'] for row in sales}
    if not all(orders) or len(orders) != len(sales):
        gaps.append('订单号缺失或重复')
    paid_orders = count(raw.get('payOrdrCnt'))

    income = known_sum(cents(row['income']) for row in sales)
    if income is None:
        gaps.append('商家实收待核')
    cost = missing = unmatched = 0
    need_total=need_supplement=False
    exempt=exemptions or (inc or {}).get('exempt',{})
    for row in sales:
        sku, qty = row['sku'], row['qty']
        amount,waived=costs.sale_cost(row['sn'],sku,day,qty,row['income'],exempt)
        if line_costs is not None and day in line_costs:
            line_costs[day][row['sn']]=amount
        if waived and amount==0:continue
        if amount is None and costs.price_conflict(row['sn'],sku,day,qty):
            gaps.append(PRICE_CONFLICT)
            continue
        if costs.bundle(row['sn'],sku,day,qty):
            if amount is None:
                missing_lines=costs.missing_items(row['sn'],day)
                if missing_lines:
                    missing+=sum(i['qty'] for i in missing_lines)
                else:
                    need_total=True
            else:cost+=amount
            continue
        if not sku or type(qty) is not int or qty <= 0:
            unmatched += 1
            continue
        if amount is None and str(sku) in costs.money_skus:
            need_supplement=True
        elif amount is None:
            missing += qty
        else:
            cost += amount
    if unmatched:
        gaps.append(f'{unmatched} 单的 SKU 或件数待核')
    if missing:
        gaps.append(f'{missing} 件缺成本')
    if need_total:gaps.append(ORDER_COST_GAP)
    if need_supplement:gaps.append(SUPPLEMENT_COST_GAP)
    if PRICE_CONFLICT in gaps or need_total or need_supplement or missing or unmatched or not all(orders) or len(orders)!=len(sales):
        cost = None
    if (inc or {}).get('fulfilmentGap'):
        cost=None
        gaps.append('发货前退款履约凭据待核')
    if (inc or {}).get('saleConflict'):
        from business_ledger import SALE_CONFLICT
        gaps.append(SALE_CONFLICT)
        income=cost=None
    payment=(inc or {}).get('paymentProof')
    explained=bool(payment and day<today and not (inc or {}).get('unknown') and inc.get('paymentVerified') is True
                   and valid_coverage(coverage.get(('daily',day)),1) and imported('orders')
                   and len(orders)==len(sales) and all(orders) and raw.get('stateDate',day)==day
                   and payment_matches(payment,paid_orders,yuan(raw.get('payOrdrAmt')),len(orders),income,day))
    if payment and not explained:gaps.append('支付与成交凭据待核')
    if not sales and (not imported('orders') or (paid_orders != 0 and not explained)):
        income = cost = None

    if not imported('refunds'):
        gaps.append('缺售后报表')
    refund = refund_detail(refunds)
    if refund is None:
        gaps.append('退款记录待核')
    reported = yuan(raw.get('sucRfOrdrAmt1d'))
    coupon = inc.get('refund_coupon', 0) if inc else 0
    if coupon:
        # Only reclassify the verified amount. The original after-sales record
        # includes the coupon, also booked once in other operating deductions.
        if refund is not None and refund - coupon == reported and inc['bill_ready']:
            refund -= coupon
        else:
            gaps.append('退款与退券金额待核')
            refund = None
    refund_orders=len({r['sn'] for r in refunds})
    if inc and inc['refundGap']:
        # Incremental and full calculations share the same claims. Carry its
        # comparison and the specific evidence gaps, never its debit subtotal.
        gaps.extend(g for g in inc.get('gaps',()) if '退款' in g or '售后' in g)
        refund = refund_orders = None
    if not imported('refunds'):
        refund = refund_orders = None
    if not refunds and (reported or count(raw.get('sucRfOrdrCnt1d'))):
        gaps.append('日报有退款，未见对应成功售后')
        refund = None
    gaps.extend(report_gaps(trade, day, len(orders), refund, refund_orders,
                            payment_verified=explained))
    if not refunds and (not imported('refunds') or reported != 0):
        refund = None

    spend = known_sum(yuan(row['spend_yuan']) for row in promos)
    if inc and inc.get('adEvidenceGap'):
        spend=None
        gaps.append(inc['adEvidenceGap'])
    elif inc and inc.get('spend_source')=='官方分天报表':
        spend=inc['spend']
    elif not valid_coverage(coverage.get(('promotion', day)), len(promos)) or spend is None:
        if inc and inc.get('spend_source')=='推广账户':
            spend=inc['spend']
        else:
            spend=None
            gaps.append('推广消耗待补采')
    if inc:
        gaps.extend(g for g in inc.get('gaps',[]) if g.startswith(('账户与推广','推广流水有待','推广账户待核','多商品金额')))
    fee, fee_source = manual, 'manual' if manual is not None else None
    other = None
    if inc:
        gaps.extend(inc.get('care_gaps',[]))
        if inc['bill_ready']:
            other = inc['other']
            if manual is None:
                fee, fee_source = inc['fee'], 'bill'
        elif inc.get('billConflict'):
            gaps.append('增量与资金流水不一致')
        else:
            gaps.append('资金流水有待分类项目' if inc['unclassified'] else '资金流水待补采')
        if inc['refundGap']:
            gaps.append('账单与售后待核')
    if fee is None:
        gaps.append('平台净费用待填')

    # A manual platform fee never substitutes for missing statement coverage.
    balance = None if gaps else income - cost - refund - spend - fee
    if other is None and (not inc or inc.get('bill_ready')):
        gaps.append('缺少资金明细，其他经营净扣款未知')
    profit = None if gaps else balance - other
    return dict(day=day, income=income, cost=cost, refund=refund, spend=spend, orders=len(orders),
                paymentVerified=explained,paymentProof=payment,
                balanceBeforeOther=balance if other is None else None,
                fee=fee, fee_source=fee_source, spend_source=inc.get("spend_source") if inc else None, other=other, profit=profit, estimated=False,
                refund_coupon=coupon,appeal=(inc or {}).get('appeal'),recovery=(inc or {}).get('recovery'),extra=(inc or {}).get('extra'),
                gaps=list(dict.fromkeys(gaps)))


def _confirmed_before_cost(row,inc):
    """A missing unit cost does not turn verified historic receipts into estimates."""
    if (row['cost'] is not None or not row['gaps'] or not all(cost_gap(g) for g in row['gaps'])
            or not inc.get('omit') or not inc.get('missingCostOrders') or not inc.get('bill_ready')
            or inc.get('exact')!=row['orders'] or not all(cost_gap(g) for g in inc.get('gaps',()))
            or any(type(row.get(k)) is not int or type(inc.get(k)) is not int or row[k]!=inc[k]
                   for k in ('orders','income','refund','spend','fee','other'))):
        return False
    return inc.get('before_cost')==row['income']-sum(row[k] for k in ('refund','spend','fee','other'))


def reconcile(data, today=None, *, line_costs=None):
    """One result per observed day. The UI flags unobserved days in the range."""
    today = today or dt.datetime.now(TZ).date().isoformat()
    sales, refunds, promos = (grouped(data[key]) for key in ('sales', 'refunds', 'promo'))
    pending = [r for r in data['refunds'] if r['status'] == '退款成功' and not r['day']]
    daily = {row['day']: row['payload'] for row in data['daily']}
    fees = {row['day']: cents(row['cents'], signed=True) for row in data['fees']}
    coverage = {(r['kind'], r['day']): r for r in data['coverage']}
    days = set(daily) | set(sales) | set(refunds) | set(promos) | set(fees) | {d for _, d in coverage}
    from cost_book import Rates
    costs = Rates(data['costs'],data.get('costSettings'),isolate_conflicts=True)

    loaded = defaultdict(list)
    for row in data['loaded']:
        if row['lo'] and row['hi'] and count(row['rows']) is not None:
            loaded[row['kind']].append((row['lo'], row['hi']))

    flow = data.get('incremental', {})
    incremental = flow.get('days', {})
    exemptions=dict(flow.get('care',{}).get('exempt',{}))
    for record in incremental.values():exemptions.update(record.get('exempt',{}))
    pending_cost=set(flow.get('care',{}).get('pendingCostOrders',()))
    conflict_days={record['day'] for r in data['refunds'] if r.get('conflictRecord')
                   for record in (r,r['conflictRecord']) if record['day']}
    summaries = [
        calculate_day(day, sales[day], refunds[day], promos[day], fees.get(day), daily.get(day),
                      coverage, loaded, costs, today, incremental.get(day),exemptions=exemptions,line_costs=line_costs)
        for day in sorted(days)
    ]
    # An import can reject a correction older than the rolling dashboard.
    # The old row remains available for audit, never for a confirmed total.
    for row in summaries:
        day=row['day']
        if day in data.get('feeConflicts',()):
            row.update(fee=None,fee_source=None,balanceBeforeOther=None,profit=None)
            row['gaps'].append(FEE_CONFLICT)
        if day in incremental:continue
        if day in conflict_days:
            row.update(refund=None,profit=None)
            row['gaps'].append('成功售后与退款记录不一致')
        if any(r['sn'] in pending_cost for r in sales[day]):
            row.update(cost=None,profit=None)
            row['gaps'].append('发货前退款履约凭据待核')
        for gap in flow.get('care',{}).get('adjustments',{}).get(day,{}).get('gaps',()):
            row['profit']=None
            row['gaps'].append(gap)
        if day in flow.get('billConflictDays',()):
            row.update(other=None,profit=None)
            row['gaps'].append('增量与资金流水不一致')
        if day in flow.get('saleConflicts',{}):
            from business_ledger import SALE_CONFLICT
            row.update(income=None,cost=None,profit=None)
            row['gaps'].append(SALE_CONFLICT)
        if day in flow.get('rejectedRefundDays',()):
            row.update(refund=None,profit=None)
            row['gaps'].append('售后复采记录冲突，退款待核')
        if len(row['gaps'])>1:
            row['balanceBeforeOther']=None
    # An undated success cannot be charged to a guessed day. Settled history
    # checks the independently reported daily refund amount before computing.
    selected = dict(incremental)
    for row in summaries:
        day = row['day']
        if row['profit'] is not None or day not in incremental:
            selected[day] = row
        elif _confirmed_before_cost(row,incremental[day]):
            # Keep detail, omissions and the authenticated subtotal. Never fill cost or profit.
            selected[day]=dict(incremental[day],**row)
    return dict(today=today, reconciliation=summaries, selected=selected, pending_refunds=len(pending),
                pending_amount=known_sum(cents(r['cents']) for r in pending))
