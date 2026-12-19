"""Shop-scoped order reconciliation. Compare independent legs, never net across orders."""
from collections import Counter, defaultdict
import datetime as dt

from marketing_subsidies import COUPON, PLATFORM, flow_family, flow_kind, identifier
from profit_import import UNDATED
from receivable_check import UNVERIFIED, missing_success, OPEN_PAID, OPEN_RETURN, OPEN_PARTIAL
from refund_links import ACCRUAL_NOTE,SETTLING_NOTE

FIELDS = (
    '核对日 订单号 核验状态 差异原因 成交日 买家实付¥ 订单回款¥ 回款差额¥ 平台优惠¥ 券入账¥ 券差额¥ '
    '订单实收¥ 成功退款笔数 对照本金¥ 退款扣账¥ 本金差额¥ 应退券¥ 退券扣账¥ 退券差额¥ '
    '补贴汇入¥ 补贴退回¥ 平台补贴净额¥ 售后编号 对账编号 核对建议'
).split()
REFUND = '订单退款'
RECEIPT = '订单回款'
LEGS = (RECEIPT, COUPON[0], REFUND, COUPON[1])
DEBITS = (REFUND, COUPON[1], PLATFORM[1])


def _valid(value):
    return type(value) is int and value >= 0


def _sum(values):
    return sum(values) if all(_valid(v) for v in values) else None


def _refund_basis(claims, unallocated, pending, has_coupon):
    """Use reconciled principal. A raw amount may itself contain a coupon."""
    principal, coupons = [], []
    for r in claims:
        if not r[16] or not _valid(r[6]):
            pending.append('成功售后未匹配扣账')
        unambiguous = r[17] == 0 and not has_coupon
        principal.append(r[6] if _valid(r[6]) else r[5] if unambiguous else None)
        # Missing source evidence cannot be reconstructed from the debit
        # being tested. Explicit zero can coexist with a separate voucher.
        raw,posted=r[17],r[7]
        if not _valid(raw) and (has_coupon or posted!=0):
            pending.append('售后退券原值缺失')
            coupons.append(None)
        elif raw==0:
            coupons.append(posted if posted==0 or (r[16] and _valid(r[6]) and r[5]==r[6]) else None)
        else:
            coupons.append(raw if raw is not None else posted)
    if unallocated:
        if all(r[7] is None and r[17] == 0 for r in claims) and len(claims) > 1:
            coupons = [r[2] for r in unallocated]
        else:
            pending.append('整单退券与售后凭据待核')
            coupons = [None]
    return _sum(principal), _sum(coupons)


def _postings(entries, counts, coverage, pending):
    """Only sum distinct signed source rows, even for repeated refund claims."""
    sums, unknown = Counter(), set()
    for row, label in entries:
        amount, bid = row[4], identifier(row[8])
        if label not in LEGS + PLATFORM:
            pending.append('补贴或券流水类型待核')
            unknown.update(COUPON if flow_family(row) == '优惠券' else PLATFORM)
            continue
        if not bid or counts[bid] != 1:
            pending.append('对账编号缺失或重复')
            unknown.add(label)
        elif (type(amount) is not int or not amount or (amount < 0) != (label in DEBITS)
              or label == REFUND and row[6] != '退款'):
            pending.append('账务类型或收支方向异常')
            unknown.add(label)
        else:
            if label in COUPON + PLATFORM:
                family = 'coupon' if label in COUPON else 'platform'
                proof = coverage.get(row[0], {})
                if not proof.get(family, proof.get('bills')):
                    pending.append('券结算待核' if family == 'coupon' else '平台补贴待核')
                    unknown.add(label)
            sums[label] += abs(amount)
    return sums, unknown


def _compare(sn, day, sale, claims, entries, vouchers, counts, proof, last_gap, today, disputed, open_reason,
             *, carried=False, refund_cutoff=None):
    pending, differences, waiting = [], [], []
    sold = sale[0] if sale else None
    buyer, discount, income = sale[6:9] if sale else (None, None, None)
    if not sale:
        pending.append('窗口内缺少唯一成交订单')
    elif not all(_valid(v) for v in (buyer, discount, income)):
        pending.append('成交金额不完整')
    elif buyer + discount != income:
        differences.append('实付加平台优惠与订单实收不符')
    if disputed:
        pending.append('订单或退款凭据冲突')
    sale_verified = bool(sale and (carried or proof.get(sold, {}).get('orders')))
    if sale and not sale_verified:
        pending.append('成交明细待核')
    missing_claim = not claims and (sale and missing_success(sale[9], None)
                                    or any(k in (REFUND, COUPON[1]) for _, k in entries))
    if missing_claim:
        pending.append('缺对应成功售后')
    early = sale and any(r[0] < sold for r, _ in entries)
    issue = sale and len(sale) > 10 and UNVERIFIED in str(sale[10])
    if issue:
        pending.append(sale[10])
    if early:
        pending.append('入账早于成交')
    if sale and any(r[16] and r[16] < sold for r in claims):
        pending.append('退款早于成交')
    intraday = day >= today or any(r[0] >= today for r, _ in entries) or any(r[0] >= today for r in claims)
    if intraday:
        pending.append('当日未结')
    late=bool(refund_cutoff and (day>=refund_cutoff or any(r[0]>=refund_cutoff for r in claims) or
               any(r[0]>=refund_cutoff and k in (REFUND,COUPON[1]) for r,k in entries)))
    if late:
        pending.append('昨日退款日报待发布')
    if day <= last_gap:
        pending.append('成交后有售后或账单缺日')
    refs = [identifier(r[1]) for r in claims]
    bad_refs = None in refs or len(refs) != len(set(refs))
    if bad_refs:
        pending.append('售后编号缺失或重复')
    sums, unknown = _postings(entries, counts, proof, pending)
    covered = sale_verified and day > last_gap and not (disputed or intraday or early or issue or late)
    count = len(claims) if claims or (covered and not missing_claim) else None
    accrued = (covered and count and not entries and not vouchers and not bad_refs
               and all(r[14]==ACCRUAL_NOTE and type(r[17]) is int and r[17]==0
                       and r[6] is None and r[7] is None and _valid(r[5]) and r[5]>0 for r in claims)
               and _valid(buyer) and sum(r[5] for r in claims)<buyer)
    if accrued:
        principal, coupon = sum(r[5] for r in claims), 0
    elif count is None or disputed or bad_refs:
        principal = coupon = None
    else:
        principal, coupon = _refund_basis(claims, vouchers, pending,
                                          COUPON[1] in sums or COUPON[1] in unknown)
        if principal is None or coupon is None:
            pending.append('退款本金或退券待核')
        if _valid(principal) and _valid(buyer) and principal > buyer:
            differences.append('累计退款本金超出实付')
        if _valid(coupon) and _valid(discount) and coupon > discount:
            differences.append('退券超出原单优惠')
    comparisons = []
    for label, expected in zip(LEGS, (buyer, discount, principal, coupon)):
        actual = None
        if label not in unknown:
            if label in sums:
                actual = sums[label]
            elif covered and expected == 0:
                actual = 0
            elif expected:
                if accrued and label == REFUND:
                    waiting.append('退款已冲减应收，未见资金扣账')
                elif label in LEGS[:2]:
                    waiting.append('未见' + label)
                else:
                    pending.append('未见' + label + '扣账')
        delta = actual - expected if covered and None not in (actual, expected) else None
        if delta:
            differences.append(label + '差异')
        comparisons.extend((actual, delta))
    subsidy = [None] * 3
    if not unknown.intersection(PLATFORM) and any(k in sums for k in PLATFORM):
        credit, debit = (sums[k] for k in PLATFORM)
        subsidy = [credit, debit, credit - debit]
    # Do not report an intraday receipt as final or use it to fill a cash delta.
    # Only recognise the exact, independently checked open-day components.
    open_day = False
    carried_refund = (open_reason==SETTLING_NOTE and sold and len(sale)>10 and sale[10]==SETTLING_NOTE
        and claims and all(r[14]==SETTLING_NOTE and r[16] and sold<=r[16]<today
            and type(r[17]) is int and r[17]==0 and r[6] is None and r[7] is None
            and _valid(r[5]) and r[5]>0 for r in claims))
    if (intraday and _valid(buyer) and _valid(discount) and _valid(income) and sale_verified and last_gap < day < today and not differences and not disputed
            and not bad_refs and not vouchers and all(r[0] == today for r, _ in entries)
            and (carried_refund or all(r[16] == today and r[17] == 0 for r in claims))):
        errors = []
        observed, invalid = _postings(entries, counts, {today: {'bills': True}}, errors)
        if not errors and not invalid:
            expected = Counter({RECEIPT: buyer, COUPON[0]: discount})
            if carried_refund:
                expected[REFUND]=sum(r[5] for r in claims)
                open_day=(expected[REFUND]<buyer and observed==expected and
                          Counter(-r[4] for r,k in entries if k==REFUND)==Counter(r[5] for r in claims))
            elif open_reason == OPEN_PAID and not claims:
                open_day = observed == expected
            elif open_reason == OPEN_RETURN and count == 1 and claims[0][5] == income:
                expected[REFUND] = income
                open_day = observed == expected
            elif open_reason == OPEN_PARTIAL and count == 1 and not entries:
                open_day = _valid(claims[0][5]) and 0 < claims[0][5] < buyer
    if open_day:
        # The daily coupon total is still open. Show only the independently
        # observed posting, alongside the buyer receipt, with both deltas unset.
        if COUPON[0] in observed:
            comparisons[2] = observed[COUPON[0]]
        state, action = '待日终', '以日终资金账单复核，未计为已结算'
        pending, waiting = [open_reason], []
    elif differences and covered:
        state, action = '有差异', '系统保留分项差异，后续同步时逐单复核'
    elif pending==['昨日退款日报待发布'] and not differences:
        state, action = '待发布', '平台发布后系统自动复核退款与扣账'
    elif pending:
        state, action = '待核', '系统将在补采后复核订单、售后及入账凭据'
    elif waiting:
        state, action = '待回款', '系统将在后续同步时核对结算入账'
    else:
        state, action = '已核对', '按对账编号查阅截至昨日的流水'
    if any(label in PLATFORM for _, label in entries):
        action += '，活动归属另核'
    if carried:
        action = '跨期回款，仅核对本期流水，成交归原日。'+action
    reason = '；'.join(dict.fromkeys(differences + pending + waiting)) or None
    ids = [str(r[8]) for r, _ in entries if identifier(r[8])]
    return [day, sn, state, reason, sold, buyer, *comparisons[:2], discount, *comparisons[2:4],
            income, count, principal, *comparisons[4:6], coupon, *comparisons[6:], *subsidy,
            ' / '.join(sorted(filter(None, refs))) or None, ' / '.join(sorted(ids)) or None, action]


def build(days, tables, *, today, conflicts=(), prior=None):
    """One row per order in one shop, including orphan postings but no fabricated order IDs."""
    def rows(name):
        return tables.get(name, {}).get('rows', ())

    available = {d['day']: d.get('available', {}) for d in days}
    proof = tables['marketing']['coverage']
    last_gap = ''
    # No verified zero through yesterday if an intervening date is absent.
    cursor = dt.date.fromisoformat(today)
    carried_orders=prior or {}
    prior = cursor-dt.timedelta(days=1)
    last = next((r for r in days if r['day']==str(prior)),{})
    snapshot = last.get('cashCheckAsOf')
    from business_ledger import observed_stamp
    delayed = (last.get('refundReportPending') is True and last['available'].get('bills')
               and not last['available'].get('refunds') and proof.get(str(prior),{}).get('ledger') is True)
    if (observed_stamp(snapshot) or '')[:10]==str(prior) and not available[str(prior)].get('bills'):
        cursor=prior
    elif delayed:
        cursor=prior
    cutoff=str(cursor)
    start = min(available, default=today)
    while str(cursor) > start:
        cursor -= dt.timedelta(days=1)
        flags = available.get(str(cursor), {})
        if (not flags.get('bills') or not flags.get('refunds')
                or proof.get(str(cursor), {}).get('ledger') is not True):
            last_gap = str(cursor)
            break

    sales, claims, postings, vouchers = (defaultdict(list) for _ in range(4))
    for r in rows('orders'):
        if r[0] in available and identifier(r[1]) and r[9] not in UNDATED:
            sales[str(r[1])].append(r)
    for r in rows('returns'):
        if r[0] in available and identifier(r[2]) and r[10] == '退款成功':
            claims[str(r[2])].append(r)
    for r in rows('ordercoupons'):
        vouchers[str(r[1])].append(r)
    open_reasons = {r[1]:r[11] for r in rows('pending') if r[8]=='一致'
                    and r[11] in (OPEN_PAID, OPEN_RETURN, OPEN_PARTIAL, SETTLING_NOTE)}
    counts = Counter(identifier(r[8]) for r in rows('cash'))
    counts.update(identifier(r[5]) for r in rows('moves'))
    for r in rows('cash'):
        sn = identifier(r[2])
        if not sn or r[0] not in available:
            continue
        if r[3] in (RECEIPT, REFUND):
            label = r[3]
        elif flow_family(r):
            label = flow_kind(r)
        else:
            continue
        postings[sn].append((r, label))
    out = []
    for sn in sales.keys() | claims.keys() | postings.keys():
        orders, cases, entries = sales[sn], claims[sn], postings[sn]
        day = min(r[0] for r in orders) if orders else min(
            [r[0] for r in cases] + [r[0] for r, _ in entries])
        old=carried_orders.get(sn)
        carried=bool(not orders and entries and old and old[0]<start and old[1]==sn and sn not in conflicts)
        sale=old if carried else orders[0] if len(orders)==1 else None
        out.append(_compare(sn, day, sale, cases, entries, vouchers[sn], counts, proof, last_gap,
                            today if delayed else cutoff, sn in conflicts, open_reasons.get(sn),
                            carried=carried,refund_cutoff=cutoff if delayed else None))
        if cutoff!=today:
            through=prior-dt.timedelta(days=1)
            message=out[-1][-1].replace('截至昨日的流水','已核流水')
            label='退款日报待发布' if delayed else '账单待日终核实'
            basis=f'资金核至 {cutoff}，退款核至 {through}' if delayed else f'历史核验截至 {through}'
            out[-1][-1]=f'{basis}。{cutoff} {label}。'+message
    out.sort(key=lambda r: (r[0], r[1]))
    return dict(title='逐单对账', fields=FIELDS.copy(), rows=out)
