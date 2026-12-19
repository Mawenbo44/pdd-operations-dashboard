"""Estimate today's profit from one consistent, shop-scoped SQLite snapshot."""
from contextlib import closing
import datetime as dt
import json

from profit_calc import TZ, cents, known_sum
from incremental_profit import financials, sku_mapping
from profit_store import read_book, has_table, shop


def current_orders(db, mid, day, items):
    """Use official amounts first, even if the live list omitted an order."""
    orders = {}
    duplicates = False
    for item in items:
        if not isinstance(item, dict) or not item.get('sn'):
            raise ValueError('今日订单缺少订单号')
        sn = str(item['sn'])
        if sn in orders:
            duplicates = True
        orders[sn] = item

    # Match the live list to dated records from other days without scanning
    # the full order table once for each order. Pending exports have no day.
    historical = {sn for sn, in db.execute(
        'select sn from p_sale where mid=? and day is not null and day<>?', (mid, day))}
    for sn in historical:
        orders.pop(sn, None)
    exact = set()
    for row in db.execute('select sn,income,sku,qty from p_sale where mid=? and day=?', (mid, day)):
        sn = row['sn']
        if not sn or sn in exact:
            duplicates = True
        orders[sn] = dict(amount=row['income'], sku=row['sku'], qty=row['qty'])
        exact.add(sn)
    return orders, exact, duplicates


def snapshot():
    import account_manager
    from profit_store import DB
    expected = account_manager.process_mall()

    now=dt.datetime.now(TZ)
    day = now.date().isoformat()
    with closing(read_book(DB)) as db:
        db.execute('BEGIN')
        mid = shop(db)
        if expected is not None and expected != mid:
            raise ValueError('今日账本与登记店铺不符')
        from source_identity import verify_daily_owners
        verify_daily_owners(db,mid)
        finance = financials(db, mid, DB.parent)
        if day in finance['days']:
            return dict(finance['days'][day], day=day, time=finance['stamp'][11:19],
                        incremental=True, error=finance['error'])
        if not has_table(db, 'today_snapshot'):
            return {'day': day}
        row = db.execute('select stamp,spend,items from today_snapshot where mid=? and day=?',
                         (mid, day)).fetchone()
        if not row:
            return {'day': day}
        if type(row['stamp']) is not int or not 0<row['stamp']<=int(now.timestamp()):
            raise ValueError('今日快照采集时间无效，请重新刷新')
        stamp = dt.datetime.fromtimestamp(row['stamp'], TZ)
        items = json.loads(row['items'])
        if stamp.date().isoformat() != day or not isinstance(items, list):
            raise ValueError('今日快照无效，请重新刷新')
        orders, exact, duplicates = current_orders(db, mid, day, items)
        mapping = sku_mapping(db, mid)
        from cost_book import Rates
        costs = Rates.from_db(db,mid,isolate_conflicts=True)
        fee_row = db.execute('select cents from p_fee where mid=? and day=?', (mid, day)).fetchone()
        from profit_store import fee_conflicts
        fee = cents(fee_row[0], signed=True) if fee_row and day not in fee_conflicts(db,mid) else None
        refunds = db.execute('select cents,status from p_ref where mid=? and day=?', (mid, day)).fetchall()
        pending = db.execute("""select count(*) from p_ref
                               where mid=? and status='退款成功' and (day is null or day='')""",
                             (mid,)).fetchone()[0]

    income = cost = missing = unmatched = unknown = 0
    supplement_gap=False
    care = finance.get('care', {})
    held = set(care.get('pendingCostOrders', ())).intersection(orders)
    for sn, item in orders.items():
        if sn in exact:
            sku = item['sku']
        else:
            keys = mapping.get((str(item.get('goods') or ''), str(item.get('spec') or '')), ())
            sku = next(iter(keys)) if len(keys) == 1 and not item.get('extra') else None
        amount = cents(item.get('amount'))
        if amount is None:
            unknown += 1
        else:
            income += amount
        qty = item.get('qty')
        if sn in held:
            continue
        total,waived=costs.sale_cost(sn,sku,day,qty,amount,care.get('exempt',{}),official=sn in exact)
        if waived and total==0:continue
        if sn in exact and costs.bundle(sn,sku,day,qty):
            if total is None:unmatched+=1
            else:cost+=total
        elif not sku or type(qty) is not int or qty <= 0:
            unmatched += 1
        elif total is None:
            if str(sku) in costs.money_skus:supplement_gap=True
            else:missing += qty
        else:
            cost += total

    gaps = []
    if duplicates:
        gaps.append('订单号缺失或重复，等待正式订单明细')
    if held:
        gaps.append('发货前退款履约凭据待核')
    if unknown:
        gaps.append(f'{unknown} 笔订单缺少实收金额')
    if unmatched:
        gaps.append(f'{unmatched} 笔订单的 SKU 或件数待核')
    if missing:
        gaps.append(f'{missing} 件商品待填成本')
    if supplement_gap:
        from profit_calc import SUPPLEMENT_COST_GAP
        gaps.append(SUPPLEMENT_COST_GAP)
    if unknown or duplicates:
        income = None
    if missing or supplement_gap or unmatched or duplicates or held:
        cost = None
    refund = known_sum(cents(r['cents']) if r['status'] == '退款成功' else None for r in refunds)
    if refund is None:
        gaps.append('退款金额或状态待核')
    if pending:
        gaps.append(f'{pending} 笔成功退款缺少完成日')
        refund = None
    spend = cents(row['spend'])
    if spend is None:
        gaps.append('推广金额待核')
    if fee is None:
        gaps.append('今日平台净费用待填')
    before = income - refund - spend if None not in (income, refund, spend) else None
    # A manual technical fee cannot establish coupon reversals, penalties,
    # subsidies or after-sales adjustments. Only the full flow can net them.
    gaps.append('今日资金与售后明细尚未齐全，退券等其他经营净扣款未知，暂不计算利润')
    return dict(day=day, time=stamp.strftime('%H:%M:%S'), orders=len(orders), exact=len(exact),
                income=income, spend=spend, refund=refund, refunds=len(refunds), cost=cost, fee=fee,
                missing=missing, unmatched=unmatched, unknown=unknown, pending_refunds=pending,
                before=before, before_cost=None, other=None, profit=None, incremental=False,
                error=finance.get('error',''), gaps=gaps)
