"""Successful refunds grouped by completion day, with independent order and posting evidence."""
from collections import defaultdict

from marketing_subsidies import COUPON, PLATFORM

STAGE_FIELDS = '退款成功日 退款分类 退款笔数 退款订单数 售后金额¥ 已核本金¥ 退券扣账¥ 核验'.split()
LINK_FIELDS = (
    '退款成功日 退款分类 订单号 售后编号 售后金额¥ 已核本金¥ 退券扣账¥ 买家实付¥ 累计退款本金¥ '
    '履约阶段 退款范围 退款成功时间 发货时间 确认收货时间 原单平台优惠¥ 同单券入账¥ 同单退券¥ '
    '同单平台补贴净额¥ 分类依据 资金核验 同单补贴流水号'
).split()
CATEGORIES = ('未发货退款', '已发货全额退款', '已发货部分退款', '已收货全额退款', '已收货部分退款', '待核')


def category(stage, extent):
    if stage == '未发货':
        return '未发货退款'
    prefix = {'已发货未收货': '已发货', '已收货': '已收货'}.get(stage)
    return prefix + extent + '退款' if prefix and extent in ('全额', '部分') else '待核'


def _linked_funds(tables):
    """Match existing scoped bill records only. Never infer an order from amount or date."""
    groups = defaultdict(list)
    for row in tables['marketingflows']['rows']:
        if row[2]:
            groups[row[2]].append(row)
    result = {}
    coverage = tables['marketing']['coverage']
    for sn, rows in groups.items():
        ids = [r[8] for r in rows if r[8]]
        amounts = defaultdict(int)
        pending = set()
        for row in rows:
            label = row[3]
            family = 'coupon' if label in COUPON or label == '优惠券待核' else 'platform'
            verified = coverage.get(row[0], {})
            if (label not in COUPON + PLATFORM or not verified.get(family, verified.get('bills'))
                    or type(row[4]) is not int or not row[8]):
                pending.add(family)
            else:
                amounts[label] += row[4]
        # A repeated bill number can affect both sides of the comparison.
        if len(set(ids)) != len(ids):
            pending.update(('coupon', 'platform'))
        net = credit = returned = None
        if 'platform' not in pending and any(k in amounts for k in PLATFORM):
            net = sum(amounts[k] for k in PLATFORM)
        if 'coupon' not in pending:
            credit = amounts.get(COUPON[0])
            returned = -amounts[COUPON[1]] if COUPON[1] in amounts else None
        note = '近90日同单已见流水，仅供对照'
        if pending:
            note += '，同单补贴流水待核'
        result[sn] = (credit, returned, net, note, ' / '.join(ids) or None)
    return result


def _detail(claim, fact, funds):
    # 'returns' distinguishes claim amount, verified principal and actual voucher debit.
    sn, ref, day = claim[2], claim[1], claim[16]
    stage = fact.get('stage', '待核')
    extent = fact.get('extent', '待核')
    reason = '；'.join(dict.fromkeys(filter(None, [fact.get('stageReason'), fact.get('extentReason')])))
    credit, returned, subsidies, status, ids = funds.get(sn, (None, None, None, '近90日未见同单补贴流水', None))
    return [
        day, category(stage, extent), sn, ref, *claim[5:8], fact.get('buyerPaid'), fact.get('cumulative'),
        stage, extent, fact.get('completedAt'), fact.get('shippedAt'), fact.get('receivedAt'),
        fact.get('platformDiscount'), credit, returned, subsidies, reason or '分类凭据待核',
        '；'.join(filter(None, [claim[14], status])), ids,
    ]


def _total(rows, column):
    values = [row[column] for row in rows]
    if all(type(value) is int and value >= 0 for value in values):
        return sum(values)


def _summary(day, label, rows, complete, today, verified, reductions):
    if not complete and not rows:
        return [day, label, None, None, None, None, None, '今日未结' if today else '售后待核']
    notes = []
    if not complete:
        notes.append('今日未结，仅列已见' if today else '售后待核，仅列已见')
    if any(r[1] == '待核' for r in rows):
        notes.append('含分类待核')
    orders = len({r[2] for r in rows}) if all(r[2] for r in rows) else None
    # A single unknown debit must not become a partial, seemingly final sum.
    posted = [r for r in rows if r[3] not in reductions]
    amounts = [_total(rows, 4), _total(posted, 5), _total(posted, 6)]
    if len(rows) != len(posted):
        notes.append(f'{len(rows)-len(posted)} 笔已冲减应收，另列实际扣账')
    for index, known in enumerate(verified, 1):
        if not known:
            amounts[index] = None
    if None in amounts:
        notes.append('金额待核')
    return [day, label, len(rows), orders, *amounts, '；'.join(notes) or '已核']


def build(days, tables, facts, *, conflicts=(), reductions=None):
    """One row per successful case. An order can contribute to more than one bucket."""
    groups = defaultdict(list)
    funds = _linked_funds(tables)
    window = {d['day'] for d in days}
    for claim in tables['returns']['rows']:
        if claim[10] != '退款成功' or claim[16] not in window:
            continue
        facts_for_claim = facts.get(claim[1], {})
        if claim[2] in conflicts:
            facts_for_claim = {'stageReason': '订单或退款凭据冲突，待核'}
            claim = list(claim)
            claim[6:8] = [None, None]
            claim[14] = '订单或退款凭据冲突，扣账待核'
        groups[claim[16]].append(_detail(claim, facts_for_claim, funds))

    totals, links, coverage = [], [], {}
    for d in days:
        day = d['day']
        items = groups[day]
        items.sort(key=lambda r: (r[11] or '', str(r[2]), str(r[3])))
        links.extend(items)
        today = d.get('billBasis') == '当日未结'
        complete = bool(
            not today and d.get('available', {}).get('refunds') and d.get('refundCases') == len(items)
            and d.get('reportedRefundOrders') == len({r[2] for r in items})
            and all(r[2] for r in items) and d.get('detailRefund') is not None
            and _total(items, 4) == d['detailRefund']
        )
        coverage[day] = {'refunds': complete}
        # A verified reduction identifies a partial refund before collection.
        # Keep the absent cash amounts empty on the case and sum posted rows separately.
        offsets = (reductions or {}).get(day, {})
        if offsets:
            candidates = [r for r in items if r[3] in offsets]
            if (not complete or len(candidates)!=len(offsets)
                    or len({r[3] for r in candidates})!=len(offsets)
                    or any(offsets[r[3]]!=(r[2],r[4]) or r[5:7]!=[None,None]
                           or r[9]!='已发货未收货' or type(r[7]) is not int
                           or type(r[4]) is not int or not 0<r[4]<r[7] for r in candidates)
                    or _total(candidates,4)!=d.get('receivableRefund')):
                offsets = {}
            else:
                for row in candidates:
                    row[1], row[8], row[10] = category(row[9],'部分'), row[4], '部分'
                    row[18] = '已发货未收货，唯一成功退款低于买家实付，按成功日冲减应收'
        posted = [r for r in items if r[3] not in offsets]
        verified = tuple(type(d.get(key)) is int and _total(posted, index) == d[key]
                         for key, index in (('debited', 5), ('refundCoupon', 6)))
        totals.append(_summary(day, '合计', items, complete, today, verified, offsets))
        buckets = defaultdict(list)
        for row in items:
            buckets[row[1]].append(row)
        for label in CATEGORIES:
            totals.append(_summary(day, label, buckets[label], complete, today, verified, offsets))
    return {
        'refundstages': dict(title='退款分类', fields=STAGE_FIELDS, rows=totals, coverage=coverage),
        'refundlinks': dict(title='退款订单关联', fields=LINK_FIELDS, rows=links),
    }


def prevention_check(reason):
    """A buyer's reported reason suggests a check, not an established cause."""
    patterns = (
        (('破损','压坏','漏液','碎裂','包装损坏'), '抽查破损照片和打包记录，按批次、承运商分组。先给同规格试用加固包装，再比较破损单数和每单包装成本。'),
        (('错发','漏发','少件','发错','少发','缺件'), '核对拣货单、出库称重和同款相邻货位，试行扫码复核，跟踪错漏发订单数和补寄运费。'),
        (('尺码','尺寸','偏大','偏小','不合身'), '抽测对应规格的实物尺寸，对照详情页和买家反馈。修订尺码表后，跟踪同规格尺码退款订单。'),
        (('质量','瑕疵','故障','坏了','无法使用'), '抽查退件和出库批次，区分使用问题与产品缺陷。针对高发批次抽检，记录返工和退换成本。'),
        (('色差','描述','不符','图片','不一致'), '逐项核对实物、主图、规格名和包装清单。先修正一处容易误解的描述，再复查同原因退款。'),
        (('物流','快递','未收到','发货慢','未发货','延迟'), '比对承诺发货、实际揽收和签收时间，区分仓内延误与运输延误，按仓库和线路复查超时订单。'),
        (('不想要','不需要','拍错','多拍','无理由'), '区分发货前取消与签收后退货，检查规格选择和数量提示，分别跟踪取消单数和退回运费。'),
    )
    for tokens, action in patterns:
        if any(token in (reason or '') for token in tokens):
            return action
    return '抽查售后单和履约记录，先补全具体原因，再按规格复查重复问题。'
