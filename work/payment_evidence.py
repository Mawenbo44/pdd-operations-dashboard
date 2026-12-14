"""Reconcile explicit payment timestamps independently of sales, refunds and cash postings."""
from collections import Counter
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3

import business_ledger as ledger
from profit_calc import count, yuan
from profit_import import NO_DEAL_REFUND, check_trade_date
from profit_store import cash, shop


def _time(value):
    text = str(value or '').strip()
    if text in ('', '-', '--'):
        return None
    moment = dt.datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=ledger.TZ)
    return moment.astimezone(ledger.TZ).isoformat(timespec='seconds')


def _amount(row, name):
    value = row.get(name+'(元)')
    if value is None or str(value).strip() in ('', '-', '--'):
        return None
    return cash(value)


def _order(row):
    sn = row['订单号'].strip()
    status = row['订单状态'].strip()
    if not sn or not status or '支付时间' not in row:
        raise ValueError('支付报表缺少订单号、状态或支付时间列')
    paid = _time(row['支付时间'])
    deal = _time(check_trade_date(row))
    shipped = _time(row.get('发货时间'))
    received = _time(row.get('确认收货时间'))
    if paid and deal and paid > deal:
        raise ValueError('订单支付晚于成交')
    if not deal and (shipped or received):
        raise ValueError('未成交与履约时点冲突')
    return (sn, paid, deal, status, _amount(row, '用户实付金额'), _amount(row, '平台优惠折扣'),
            _amount(row, '多多支付立减金额'), _amount(row, '商家实收金额'), shipped, received)


def _open(folder):
    db = sqlite3.connect((Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro', uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def save(folder, mid, rows, lo, hi):
    """Caller has verified the shop, full export, original header and whole-day bounds."""
    first, last = map(dt.date.fromisoformat, (lo, hi))
    checked = ledger.stamp()
    if last >= dt.date.fromisoformat(checked[:10]):
        raise ValueError('只接收完整自然日的支付报表')
    days = ledger.dates(first, last)
    with closing(_open(folder)) as source:
        if shop(source) != mid:
            raise ValueError('支付报表店铺不符')
    orders = {}
    for raw in rows:
        row = _order(raw)
        # A repeated order-level amount must never be multiplied by quantity or SKU count.
        if orders.setdefault(row[0], row) != row:
            raise ValueError('同一订单的支付、成交或金额字段冲突')
    paid = Counter(row[1][:10] for row in orders.values() if row[1])
    deals = Counter(row[2][:10] for row in orders.values() if row[2])
    with closing(ledger.connect(folder)) as db, db:
        db.executescript("""
            create table if not exists payment_orders(
              mid integer not null,sn text not null,paid_at text,deal_at text,status text,
              buyer integer,platform integer,instant integer,income integer,shipped text,received text,
              checked text,primary key(mid,sn));
            create table if not exists payment_days(
              mid integer not null,day text not null,paid_n integer,deal_n integer,checked text,
              primary key(mid,day));
        """)
        db.execute('begin immediate')
        for old in db.execute("select * from payment_orders where mid=?", (mid,)):
            new = orders.get(old['sn'])
            if not new:
                continue
            # The order can mature from pending to confirmed or cancelled. Never erase an
            # observed payment, change a confirmed receipt, or move it to a different day.
            if ((old['paid_at'] and old['paid_at'] != new[1]) or
                    (old['deal_at'] and (old['deal_at'], old['income']) != (new[2], new[7])) or
                    (old['paid_at'] and any(old[k] is not None and old[k] != new[i]
                                            for k, i in (('buyer', 4), ('platform', 5)))) or
                    (old['status'] == NO_DEAL_REFUND and new[3] != NO_DEAL_REFUND)):
                raise ValueError('已记录的支付或成交证据发生变化，保留旧记录')
        db.executemany("insert or replace into payment_orders values(?,?,?,?,?,?,?,?,?,?,?,?)",
                       ((mid, *row, checked) for row in orders.values()))
        db.executemany("insert or replace into payment_days values(?,?,?,?,?)",
                       ((mid, day, paid[day], deals[day], checked) for day in days))
    return len(orders)


def _daily(db, mid, lo, hi, folder=None):
    """Original totals or a complete shop-scoped trade proof. Never coalesce a blank to zero."""
    result = {}
    partial = {}
    for day, raw, status in db.execute("""
            select d.state_date,d.payload,c.status from detail_daily d join detail_coverage c
            on c.mall_id=d.mall_id and c.kind='daily' and c.day=d.state_date
            where d.mall_id=? and d.state_date between ? and ? and c.status in ('complete','partial')
            and c.row_count=1 and datetime(c.updated_at,'+8 hours')>=datetime(c.day,'+27 hours')""",
            (mid, lo, hi)):
        try:
            info = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(info, dict) or info.get('stateDate') != day:
            continue
        if any(info.get(k) is not None and str(info[k]) != str(mid) for k in ('mallId', 'mall_id')):
            continue
        if status == 'partial':
            partial[day] = info
        else:
            result[day] = (count(info.get('payOrdrCnt')), yuan(info.get('payOrdrAmt')))
    if not partial or not folder:
        return result
    from trade_proof import lookup
    try:
        proofs = lookup(db, folder, mid)
    except (sqlite3.Error, TypeError, ValueError, AttributeError):
        # Older stores can lack an auxiliary verification table. Keep only complete originals.
        return result
    for day, raw in partial.items():
        proof = proofs.get(day)
        if not proof or proof.get('complete') is not True:
            continue
        effective = proof['payload']
        if effective.get('stateDate') != day:
            continue
        fields = ('payOrdrCnt', 'payOrdrAmt', 'payOrdrUsrCnt')
        if any(effective.get(k) != raw.get(k) for k in fields if raw.get(k) is not None):
            continue
        # A partial refund group can leave the original payment group intact.
        # Payment gaps can only be repaired as a whole group of confirmed zeros.
        if any(raw.get(k) is None for k in fields) and not all(
                raw.get(k) is None and effective.get(k) == 0 for k in fields):
            continue
        result[day] = (count(effective.get('payOrdrCnt')), yuan(effective.get('payOrdrAmt')))
    return result


def _closed_orders(db, mid):
    loaded = list(db.execute("select lo,hi from p_loaded where mid=? and kind='orders' and rows>=0", (mid,)))
    return {d for d, in db.execute("""
        select s.day from facts.source_days s where s.mid=? and s.source='orders'
        and s.status='complete' and substr(s.stamp,1,10)>s.day
        and s.n=(select count(*) from facts.parts p where p.mid=s.mid and p.day=s.day)""", (mid,))
        if any(a and b and a <= d <= b for a, b in loaded)}


def _sales(db, mid, days, expected):
    """Check both official ledgers by order ID, business date and amount, including boundary orders."""
    missing = set()
    unmatched = set()
    for sql, fields in (
            ("select sn,day,paid,platform,received from facts.parts where mid=? and day is not null", 3),
            ("select sn,day,income from p_sale where mid=? and day is not null", 1)):
        seen = set()
        for sn, day, *amounts in db.execute(sql, (mid,)):
            if day not in days and sn not in expected:
                continue
            row = expected.get(sn)
            if (sn in seen or row is None or row[0] != day or None in amounts
                    or tuple(amounts) != row[-fields:]):
                missing.add(day)
                unmatched.add(sn)
            seen.add(sn)
        unmatched.update(expected.keys()-seen)
    for sn in unmatched:
        if sn in expected:
            missing.add(expected[sn][0])
    return missing, unmatched


def _sum(current, value):
    return current + value if current is not None and type(value) is int else None


def _proof(db, mid, scope, folder):
    days = {d: dict(paidOrders=0, paidAmount=0, dealOrders=0, dealIncome=0,
                    sameDay=0, laterDeals=0, priorPaid=0, noDealRefunds=0, pending=0,
                    other=0, missingPayment=0, checked=row['checked']) for d, row in scope.items()}
    lo, hi = min(days), max(days)
    reported = _daily(db, mid, lo, hi, folder)
    closed = _closed_orders(db, mid)
    expected, cross = {}, {}
    for row in db.execute("select * from facts.payment_orders where mid=?", (mid,)):
        pay = (row['paid_at'] or '')[:10]
        deal = (row['deal_at'] or '')[:10]
        if deal and (pay in days or deal in days):
            expected[row['sn']] = (deal, row['buyer'], row['platform'], row['income'])
        if pay in days:
            item = days[pay]
            item['paidOrders'] += 1
            # The platform's payment amount includes platform coupons. Do not add instant
            # payment discounts, subtract successful refunds or substitute merchant receipts.
            item['paidAmount'] = _sum(_sum(item['paidAmount'], row['buyer']), row['platform'])
            if deal:
                item['sameDay' if deal == pay else 'laterDeals'] += 1
                if deal != pay:
                    cross[row['sn']] = pay
            elif row['status'] == NO_DEAL_REFUND:
                item['noDealRefunds'] += 1
            elif row['status'] == '待成交':
                item['pending'] += 1
            else:
                item['other'] += 1
        if deal in days:
            item = days[deal]
            item['dealOrders'] += 1
            item['dealIncome'] = _sum(item['dealIncome'], row['income'])
            if not pay:
                item['missingPayment'] += 1
            elif pay < deal:
                item['priorPaid'] += 1
    invalid, unmatched = _sales(db, mid, days, expected)
    gaps = {cross[sn] for sn in unmatched if sn in cross}
    for d, item in days.items():
        issues = []
        n, amount = reported.get(d, (None, None))
        if None in (n, amount):
            issues.append('支付日报待核')
        elif n != item['paidOrders'] or scope[d]['paid_n'] != item['paidOrders']:
            issues.append('支付订单数不符')
        elif amount != item['paidAmount']:
            issues.append('支付金额不符')
        item['paymentVerified'] = not issues
        item['dealVerified'] = (d in closed and d not in invalid and scope[d]['deal_n'] == item['dealOrders']
                                and item['dealIncome'] is not None)
        if not item['dealVerified']:
            issues.append('成交订单集合或逐单金额待核')
        if d in gaps:
            issues.append('跨日成交订单待核')
        if item['missingPayment']:
            issues.append('成交缺支付时间')
        if item['pending'] or item['other']:
            issues.append('支付后仍有待成交或其他未决状态')
        if (item['paidOrders'] != item['sameDay'] + item['laterDeals'] + item['noDealRefunds']
                or item['dealOrders'] != item['sameDay'] + item['priorPaid']):
            if not issues:
                issues.append('支付与成交分流待核')
        item['verified'] = not issues
        item['reason'] = '；'.join(issues) or '支付日报、逐单成交与跨日分流已核实'
    return days


def read(folder, mid):
    """Read only dates backed by a verified full-range export. Missing stores have no proof."""
    if not folder or not all((Path(folder)/name).is_file() for name in ('pdd.db', 'collection.db')):
        return {}
    with closing(_open(folder)) as db:
        db.execute('attach database ? as facts', ((Path(folder)/'collection.db').resolve().as_uri()+'?mode=ro',))
        db.execute('begin')
        have = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        aux = {r[0] for r in db.execute("select name from facts.sqlite_master where type='table'")}
        if (not {'payment_orders', 'payment_days', 'parts', 'source_days'} <= aux or
                not {'p_sale', 'p_loaded', 'detail_daily', 'detail_coverage'} <= have):
            return {}
        if shop(db) != mid:
            return {}
        scope = {row['day']: row for row in db.execute("select * from facts.payment_days where mid=?", (mid,))}
        return _proof(db, mid, scope, folder) if scope else {}
