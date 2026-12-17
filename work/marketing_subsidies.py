"""Single-shop, read-only promotion evidence. All amounts are integer fen."""

from collections import Counter, defaultdict

from profit_import import UNDATED

FIELDS = (
    '日期 订单平台优惠¥ 优惠券入账¥ 退款退券¥ 券净额¥ 平台补贴汇入¥ '
    '平台补贴退回¥ 平台补贴净额¥ 订单核验 资金核验'
).split()
FLOW_FIELDS = '入账日 时间 订单号 统计项目 金额¥ 原始类型 业务项目 业务描述 对账编号 核验 成交日 同单成功售后编号'.split()

COUPON = ('优惠券入账', '退款退券')
PLATFORM = ('平台补贴汇入', '平台补贴退回')
HINTS = ('活动补贴', '营销补贴', '现金补贴', '报名补贴', '平台补贴')


def coupon_kind(amount, kind, detail, text):
    """Identify a coupon from the signed posting, never from a net order total."""
    if type(amount) is not int or kind != '优惠券结算':
        return None
    if detail == '优惠券补贴' and amount > 0 and text in (None, '', '交易收入-优惠券结算', '优惠券补贴'):
        return COUPON[0]
    if detail == '退款退优惠券' and amount < 0 and text in (None, '', '交易退款-优惠券结算', '退款退优惠券'):
        return COUPON[1]
    return None


def flow_kind(row):
    """Identify only explicit signed cash entries. Never infer a reversal from the sign."""
    if len(row) < 8 or type(row[4]) is not int:
        return None
    amount, kind, detail, text = row[4:8]
    if kind == '优惠券结算':
        return coupon_kind(amount, kind, detail, text)
    if kind == '其他':
        if detail in ('其他', '其他收入') and text == '平台补贴-补贴汇入' and amount > 0:
            return PLATFORM[0]
        if detail in ('其他', '其他支出') and text == '平台补贴-补贴退回' and amount < 0:
            return PLATFORM[1]
    return None


def flow_family(row):
    # Only flow_kind can confirm money. These broader labels are search leads
    # for a merchant comparing the posting to an activity settlement statement.
    if row[5] == '优惠券结算' or row[3] in ('优惠券补贴', '退款退券') or row[6] == '退款退优惠券':
        return '优惠券'
    if row[5] in ('交易收入', '退款', '转账', '提现', '服务消费'):
        return None
    text = ' '.join(str(value or '') for value in row[5:8])
    if any(term in text for term in (
        '运费', '包邮', '服务费', '手续费', '广告费', '推广费', '优惠券', '申诉补回', '保证金',
    )):
        return None
    if row[3] in PLATFORM or any(term in text for term in HINTS):
        return '平台补贴'
    return None


def _index(rows, key=0):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row[key]].append(row)
    return grouped


def identifier(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and value == value.strip() and value not in ('', '-', '--'):
        return value
    return None


def _orders(day, rows, counts, checks, expected):
    """The coupon settlement date and amount never enter the deal-day calculation."""
    available = day.get('available', {})
    if available.get('dealConflict') or day.get('incomeEstimated'):
        return None, '成交明细待核'
    if not any(available.get(k) is True for k in ('dealEvidence', 'orders')):
        return None, '订单待补采'
    count = day.get('detailOrders')
    if (type(count) is not int or count != len(rows) or type(day.get('income')) is not int
            or checks is not None and expected != count):
        return None, '成交明细待核'
    total = discount = 0
    for row in rows:
        sn = row[1]
        paid, promo, received, status = row[6:10]
        if (
            not identifier(sn) or counts[sn] != 1 or not status or status in UNDATED or status == '成交估算'
            or any(type(v) is not int or v < 0 for v in (paid, promo, received))
            or paid + promo != received
        ):
            return None, '成交明细待核'
        # Only compare the order fields of 优惠对账. Its receipts can still be pending.
        if checks is not None:
            matches = checks.get(sn, ())
            if len(matches) != 1 or tuple(matches[0][:5]) != (row[0], sn, paid, promo, received):
                return None, '成交明细待核'
        total += received
        discount += promo
    if total != day['income']:
        return None, '成交明细待核'
    return discount, '成交已核'


def _bill_issue(day, cash, audit, moves):
    if '今日增量与资金流水不一致' in day.get('gaps', ()):
        return '增量与流水待核'
    if day.get('billBasis') == '当日未结' or any(
        len(row) > 9 and row[9] == '当日增量，待结账' for row in cash
    ):
        return '当日未结'
    if day.get('billBasis') == '待补' or day.get('available', {}).get('bills') is not True:
        return '资金待补采'
    # 逐日核验 counts transfers too, although they live in a separate table.
    if audit is not None:
        if (len(audit) != 1 or len(audit[0]) < 5 or type(audit[0][4]) is not int
                or audit[0][4] != len(cash) + moves):
            return '资金笔数待核'
    return None


def _cash(day, rows, ids, issue, sales, refunds, flows):
    totals = Counter()
    pending = set()
    details = []
    for row in rows:
        family = flow_family(row)
        if not family:
            continue
        label = flow_kind(row)
        amount, bid = row[4], identifier(row[8])
        reason = None
        if not bid or ids[bid] != 1:
            reason = '对账编号缺失或重复'
        elif not label:
            reason = ('疑似活动补贴，需核对活动结算凭据' if family == '平台补贴'
                      and row[7] not in ('平台补贴-补贴汇入', '平台补贴-补贴退回')
                      else '类型、金额或收支方向待核')
        if reason:
            pending.add(family)
        else:
            totals[label] += abs(amount)
        details.append((row, family, label, reason))

    # Reconcile comparable totals independently. An unclassified platform posting
    # may suppress profit-store amounts without invalidating a complete raw ledger.
    for key, label, family in (
        ('coupon', COUPON[0], '优惠券'),
        ('cashRefundCoupon', COUPON[1], '优惠券'),
        ('subsidy', PLATFORM[0], '平台补贴'),
    ):
        expected = day.get(key)
        if expected is not None and (type(expected) is not int or totals[label] != expected):
            pending.add(family)

    for row, family, label, reason in details:
        d, clock, sn, _, amount, kind, detail, text, bid = row[:9]
        sn = identifier(sn)
        dates = sales.get(sn, ())
        sold = next(iter(dates)) if len(dates) == 1 else None
        cases = ' / '.join(sorted(refunds.get(sn, ()))) or None
        state = '；'.join(filter(None, (issue, reason))) or (family + '待核' if family in pending else '已核账单')
        if label in PLATFORM:
            state += '，未确认具体活动'
        flows.append([
            d, clock, sn, label or family + '待核', amount if type(amount) is int else None,
            kind, detail, text, identifier(bid), state, sold, cases,
        ])

    def values(family, labels):
        if issue or family in pending:
            return [None] * 3
        credit, debit = (totals[k] for k in labels)
        return [credit, debit, credit - debit]

    status = issue or ('已核账单' if details else '已核账单，无相关流水')
    if pending and not issue:
        status = '、'.join(k for k in ('优惠券', '平台补贴') if k in pending) + '待核'
    return values('优惠券', COUPON), values('平台补贴', PLATFORM), status


def build(days, tables):
    """Read the same snapshot as merchant_console. No writes to day or source rows."""
    def rows(name):
        return tables.get(name, {}).get('rows', ())

    orders = _index(rows('orders'))
    counts = Counter(row[1] for row in rows('orders'))
    checks = _index(rows('subsidies'), 1) if 'subsidies' in tables else None
    expected = Counter(row[0] for row in rows('subsidies'))
    audit = _index(rows('daily'))
    moves = Counter(row[0] for row in rows('moves'))
    ids = Counter(identifier(row[5]) for row in rows('moves') if len(row) >= 6)
    cash = defaultdict(list)
    for row in rows('cash'):
        if len(row) < 9:
            row = list(row) + [None] * (9 - len(row))
        cash[row[0]].append(row)
        ids[identifier(row[8])] += 1
    sales = defaultdict(set)
    for row in rows('orders'):
        if identifier(row[1]) and row[0] and row[9] not in UNDATED:
            sales[str(row[1])].add(row[0])
    # A receipt may explicitly identify an older sale outside the order window.
    for row in rows('receipts'):
        if identifier(row[1]) and row[2]:
            sales[str(row[1])].add(row[2])
    refunds = defaultdict(set)
    window = {day['day'] for day in days}
    for row in rows('returns'):
        if row[0] in window and identifier(row[1]) and identifier(row[2]) and row[10] == '退款成功':
            refunds[str(row[2])].add(str(row[1]))

    daily, flows, coverage = [], [], {}
    for day in days:
        d = day['day']
        discount, order_status = None, '订单待补采'
        if 'rows' in tables.get('orders', {}):
            discount, order_status = _orders(day, orders[d], counts, checks, expected[d])
        issue = _bill_issue(day, cash[d], audit[d] if 'daily' in tables else None, moves[d])
        if 'rows' not in tables.get('cash', {}):
            issue = '资金待补采'
        coupon, platform, bill_status = _cash(day, cash[d], ids, issue, sales, refunds, flows)
        coverage[d] = dict(
            orders=discount is not None, coupon=None not in coupon, platform=None not in platform,
            ledger=issue is None, bills=None not in coupon + platform,
        )
        daily.append([d, discount, *coupon, *platform, order_status, bill_status])
    return dict(
        marketing=dict(title='营销补贴日报', fields=FIELDS.copy(), rows=daily, coverage=coverage),
        marketingflows=dict(title='补贴流水', fields=FLOW_FIELDS.copy(), rows=flows),
    )
