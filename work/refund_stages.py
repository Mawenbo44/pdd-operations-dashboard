"""Read-only classification of successful refunds at completion, before date filtering."""
from collections import defaultdict
from dataclasses import dataclass
import datetime as dt
import json
from typing import Optional

from business_ledger import TZ
from profit_import import UNDATED, verify_mall


@dataclass(frozen=True)
class _When:
    """A recorded date or timestamp denotes an interval at its original precision."""
    start: dt.datetime
    end: dt.datetime

    def text(self):
        if self.end - self.start >= dt.timedelta(days=1):
            return None
        return self.start.replace(tzinfo=None).isoformat(' ', timespec=(
            'milliseconds' if self.start.microsecond else 'seconds'))


def _when(value):
    if value is None or value == '':
        return None
    if type(value) is int and value > 0:
        seconds, millis = divmod(value, 1000) if value > 10**12 else (value, 0)
        start = dt.datetime.fromtimestamp(seconds, TZ).replace(microsecond=millis * 1000)
        step = dt.timedelta(milliseconds=1) if value > 10**12 else dt.timedelta(seconds=1)
    elif isinstance(value, str):
        start = dt.datetime.fromisoformat(value)
        start = start.astimezone(TZ) if start.tzinfo else start.replace(tzinfo=TZ)
        # payment_orders stores ISO timestamps to the second. A bare date
        # cannot establish an ordering against another event on that day.
        step = dt.timedelta(days=1) if len(value) == 10 else dt.timedelta(seconds=1)
    else:
        raise ValueError
    return _When(start, start + step)


def _completion(mid, case, payload, *, prior_deal=None):
    day = _when(case['day'])
    if not day or str(day.start.date()) != case['day'] or (case['opened'] and case['opened'] > case['day']):
        raise ValueError
    if payload is None:
        return day
    raw = json.loads(payload)
    verify_mall(raw, mid)
    title = str(raw.get('afterSalesTitle', '退款成功')).split('，')[-1].strip()
    if (title != '退款成功' or str(raw.get('id', case['ref'])).strip() != case['ref']
            or str(raw.get('orderSn', case['sn'])).strip() != case['sn']
            or raw.get('afterSalesTypeName', case['kind']) != case['kind']):
        raise ValueError
    for field, stored in (('refundAmount', 'amount'), ('returnCouponAmount', 'coupon')):
        value = raw.get(field, case[stored])
        if value != case[stored] or (value is not None and _amount(value) is None):
            raise ValueError
    closed = _when(raw.get('closeTime')) or day
    opened = _when(raw.get('createdAt'))
    if (closed.start.date() != day.start.date() or
            opened and (opened.start >= closed.end or prior_deal and opened.end <= prior_deal.start or
                        case['opened'] and str(opened.start.date()) != case['opened'])):
        raise ValueError
    return closed


def _batches(db, sql, mid, keys):
    for offset in range(0, len(keys), 400):
        batch = keys[offset:offset+400]
        yield from db.execute(sql + ' in (' + ','.join('?' * len(batch)) + ')', (mid, *batch))


def _load(db, mid, groups, source_db=None):
    payments, sources = {}, {}
    if db.execute("select 1 from main.sqlite_master where type='table' and name='payment_orders'").fetchone():
        sql = "select * from main.payment_orders where mid=? and sn"
        payments = {row['sn']: row for row in _batches(db, sql, mid, list(groups))}
    # The collection report attaches pdd.db. Profit calculations already hold
    # that shop's independent read transaction and must use the same snapshot.
    source = source_db if source_db is not None else db
    schema = 'main' if source_db is not None else 'mainshop'
    if (any(row[1] == schema for row in source.execute('pragma database_list'))
            and source.execute(f"""select 1 from {schema}.sqlite_master
                                where type='table' and name='profit_source'""").fetchone()):
        refs = [r['ref'] for claims in groups.values() for r in claims]
        sql = f"select id,data from {schema}.profit_source where shop=? and kind='refunds' and id"
        sources = dict(_batches(source, sql, mid, refs))
    return payments, sources


def _amount(value):
    return value if type(value) is int and value >= 0 else None


@dataclass
class _Order:
    paid: Optional[int] = None
    discount: Optional[int] = None
    deal: Optional[_When] = None
    shipped: Optional[_When] = None
    received: Optional[_When] = None
    unshipped: Optional[dt.datetime] = None
    in_transit: Optional[dt.datetime] = None
    issue: str = ''


def _snapshot(rows, status):
    checked = []
    for row in rows:
        if not row or row['status'] != status:
            continue
        try:
            value = _when(row['checked'])
        except (ValueError, TypeError, OverflowError, OSError):
            continue
        if value:
            checked.append(value.start)
    return max(checked, default=None)


def _order(lines, payment):
    if len(lines) > 1:
        return _Order(issue='同单多商品，订单金额与履约待核')
    line = lines[0] if lines else None
    if not line and not payment:
        return _Order(issue='缺少原订单凭据')
    if ((line and (not line['day'] or line['status'] in UNDATED))
            or (payment and payment['status'] in UNDATED)):
        return _Order(issue='原订单成交状态待核')
    if line and payment and any(
            line[a] is not None and payment[b] is not None and line[a] != payment[b]
            for a, b in (('paid', 'buyer'), ('platform', 'platform'), ('received', 'income'))):
        return _Order(issue='订单与支付凭据金额不一致')
    paid = line['paid'] if line else payment['buyer']
    discount = line['platform'] if line else payment['platform']
    result = _Order(_amount(paid), _amount(discount))
    try:
        result.deal = _when(payment['deal_at']) if payment else None
        if line:
            result.deal = result.deal or _when(line['day'])
            if str(result.deal.start.date()) != line['day']:
                raise ValueError
        paid_at = _when(payment['paid_at']) if payment else None
        shipped = _when(payment['shipped']) if payment else None
        received = _when(payment['received']) if payment else None
        states = {r['status'] for r in (line, payment) if r}
        times = [t for t in (paid_at, result.deal, shipped, received) if t]
        if (not result.deal or any(a.start >= b.end for i, a in enumerate(times) for b in times[i+1:])
                or '未发货，退款成功' in states and (shipped or received or len(states) != 1)):
            raise ValueError
        if states == {'未发货，退款成功'}:
            result.unshipped = _snapshot((line, payment), '未发货，退款成功')
        if states <= {'已发货', '已发货，退款成功'} and not received:
            result.in_transit = _snapshot((line, payment), '已发货，退款成功')
        result.shipped, result.received = shipped, received
    except (TypeError, ValueError, OverflowError, OSError):
        return _Order(issue='订单成交或履约时点冲突')
    return result


def _stage(order, case, closed):
    sent, received = order.shipped, order.received
    if sent and closed.end <= sent.start:
        return '未发货', '退款成功早于发货'
    if order.unshipped and order.unshipped >= closed.end and case['kind'] == '未发货退款':
        return '未发货', '未发货退款类型与成功后未发货终态相符'
    if received and received.end <= closed.start:
        return '已收货', '确认收货早于退款成功'
    if not sent:
        return '待核', '缺少发货时点'
    if sent.end > closed.start:
        return '待核', '发货与退款成功先后不明'
    if not received:
        if order.in_transit and order.in_transit >= closed.end:
            return '已发货未收货', '已发货，成功后订单快照仍为已发货退款成功'
        return '待核', '缺少确认收货时点'
    if closed.end <= received.start:
        return '已发货未收货', '退款成功在发货后、确认收货前'
    return '待核', '确认收货与退款成功先后不明'


def _principal(case, link):
    # refund_links separates a verified coupon even when included in the
    # original claim. A separate, order-level voucher is never apportioned.
    if not link or len(link) < 2:
        return None
    principal, coupon = link[:2]
    if not _amount(principal) or not _amount(case['amount']):
        return None
    if (coupon is not None and _amount(coupon) is None) or case['coupon'] not in (None, 0, coupon):
        return None
    if case['amount'] == principal or (_amount(coupon) and coupon == case['coupon']
                                        and case['amount'] == principal + coupon):
        return principal
    return None


def _extent(events, paid):
    """Overlapping completion times cannot be ordered by reference or posting date."""
    events.sort(key=lambda e: e[0].start)
    total = 0
    i = 0
    while i < len(events):
        end = events[i][0].end
        j = i + 1
        while j < len(events) and events[j][0].start < end:
            end = max(end, events[j][0].end)
            j += 1
        for _, principal, _ in events[i:j]:
            total = total + principal if None not in (principal, total) else None
        for _, _, row in events[i:j]:
            if total is None:
                row['extentReason'] = '本笔或此前同单成功退款本金未核实'
            elif j > i + 1:
                row['extentReason'] = '同单多次退款成功先后不明'
            else:
                row['cumulative'] = total
                if not paid:
                    row['extentReason'] = '买家实付缺失或非正数'
                elif total > paid:
                    row['extentReason'] = '累计已核退款本金超过买家实付'
                else:
                    row['extent'] = '全额' if total == paid else '部分'
                    row['extentReason'] = '截至本笔累计已核退款本金' + ('等于' if total == paid else '低于') + '买家实付'
        i = j


def _prior(db, mid, groups, parts, payments, before, source_db=None):
    """Use the historical export only when no current book contains the order."""
    source = source_db if source_db is not None else db
    schema = 'main' if source_db is not None else 'mainshop'
    if not before or not any(r[1]==schema for r in source.execute('pragma database_list')):
        return {}
    candidates = [sn for sn in groups if sn and not parts.get(sn) and sn not in payments]
    if not candidates or not {'mid','sn'} <= {r[1] for r in source.execute(f'pragma {schema}.table_info(p_sale)')}:
        return {}
    import prior_receipts
    prior = prior_receipts.fulfilments(db, mid, str(before))
    if not prior:
        return {}
    sql = f'select sn from {schema}.p_sale where mid=? and sn'
    retained = {r[0] for r in _batches(source, sql, mid, candidates)}
    # A broken full export or a partial payment row is never a missing
    # historical order. Check the raw rows, including ones omitted in projection.
    for table in ('parts','payment_terms','order_recheck','order_recheck_history'):
        if {'mid','sn'} <= {r[1] for r in db.execute(f'pragma main.table_info({table})')}:
            retained.update(r[0] for r in _batches(db,f'select sn from main.{table} where mid=? and sn',mid,candidates))
    recorded = {r[0] for r in db.execute("select day from source_days where mid=? and source='orders'",(mid,))}
    return {sn: prior[sn] for sn in candidates if sn in prior and sn not in retained
            and prior[sn]['deal_at'][:10] not in recorded and all(
        c['spec']==prior[sn]['spec'] and type(c['qty']) is int and 0<c['qty']<=prior[sn]['qty']
        for c in groups[sn])}


def classify(db, mid, cases, parts, links, *, conflicts=(), source_db=None, archive_before=None):
    """Return one record per successful case using all retained orders for this shop.

    The caller supplies collection_report's unfiltered cases, grouped parts and
    refund_links.reconcile result. Amounts are cents. A discount belongs to the
    order and is neither a refund nor evidence that the platform funded it.
    """
    groups = defaultdict(list)
    for case in cases:
        if case['mid'] == mid and case['status'] == '退款成功':
            groups[case['sn']].append(case)
    if not groups:
        return {}
    payments, sources = _load(db, mid, groups, source_db)
    prior = _prior(db, mid, groups, parts, payments, archive_before, source_db)
    result = {}
    for sn, claims in groups.items():
        lines = [r for r in parts.get(sn, ()) if r['mid'] == mid and r['sn'] == sn]
        blocked = not sn or sn in conflicts
        order = (_Order(issue='同单订单或售后凭据冲突') if blocked
                 else _order(lines, payments.get(sn, prior.get(sn))))
        events = []
        for case in claims:
            ref = case['ref']
            row = result[ref] = dict(
                stage='待核', extent='待核', completedAt=None, buyerPaid=order.paid, cumulative=None,
                platformDiscount=order.discount, shippedAt=order.shipped and order.shipped.text(),
                receivedAt=order.received and order.received.text(),
                stageReason=order.issue, extentReason=order.issue)
            if blocked:
                continue
            try:
                closed = _completion(mid, case, sources.get(ref), prior_deal=order.deal if sn in prior else None)
                if order.deal and closed.end <= order.deal.start:
                    raise ValueError
            except (ValueError, TypeError, OverflowError, OSError, RecursionError):
                row['stageReason'] = row['extentReason'] = '退款成功日期或售后原始凭据待核'
                continue
            row['completedAt'] = closed.text()
            if order.issue:
                continue
            row['stage'], row['stageReason'] = _stage(order, case, closed)
            if sn in prior:
                row['stageReason'] = '期前订单报表 · ' + row['stageReason']
                row['priorDay'] = prior[sn]['deal_at'][:10]
                row['priorQty'] = prior[sn]['qty']
                # The event can predate a later shipment. Only a terminal,
                # post-refund unshipped snapshot can clear the accounting hold.
                row['priorUnshipped'] = bool(order.unshipped and order.unshipped >= closed.end
                                             and not order.shipped and not order.received)
            events.append((closed, _principal(case, links.get(ref)), row))
        if len(events) == len(claims):
            _extent(events, order.paid)
        else:
            for _, _, row in events:
                row['extentReason'] = '同单存在成功日期或凭据待核的退款'
    return result
