"""Reconcile explicit payment timestamps independently of sales, refunds and cash postings."""
from collections import Counter
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3

import business_ledger as ledger
from profit_calc import count, yuan
from profit_import import NO_DEAL_REFUND, UNDATED, check_trade_date, beijing_time, verify_mall
from profit_store import cash, shop
from source_identity import matches_mall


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
    paid = beijing_time(row['支付时间'])
    deal = check_trade_date(row) or None
    shipped = beijing_time(row.get('发货时间'))
    received = beijing_time(row.get('确认收货时间'))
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


def init(db):
    db.executescript("""
        create table if not exists payment_orders(
          mid integer not null,sn text not null,paid_at text,deal_at text,status text,
          buyer integer,platform integer,instant integer,income integer,shipped text,received text,
          checked text,primary key(mid,sn));
        create table if not exists payment_days(
          mid integer not null,day text not null,paid_n integer,deal_n integer,checked text,
          primary key(mid,day));
    """)


def prepare(mid, rows):
    orders = {}
    for raw in rows:
        verify_mall(raw, mid)
        row = _order(raw)
        if orders.setdefault(row[0], row) != row:
            raise ValueError('同一订单的支付、成交或金额字段冲突')
    return orders


def conflicts(db, mid, orders):
    from import_conflicts import Conflict, PAYMENT_CONFLICT
    result = []
    for old in db.execute("select * from payment_orders where mid=?", (mid,)):
        new = orders.get(old['sn'])
        if not new:
            continue
        # Missing columns cannot erase observed shipment or delivery. The
        # order can mature, but an existing event must keep its original time.
        if ((old['shipped'] and old['shipped'] != new[8]) or
                (old['received'] and old['received'] != new[9]) or
                (old['paid_at'] and old['paid_at'] != new[1]) or
                (old['deal_at'] and (old['deal_at'], old['income']) != (new[2], new[7])) or
                (old['paid_at'] and any(old[k] is not None and old[k] != new[i]
                                        for k, i in (('buyer', 4), ('platform', 5)))) or
                (old['status'] == NO_DEAL_REFUND and new[3] != NO_DEAL_REFUND)):
            days = {v[:10] for v in (old['paid_at'], old['deal_at'], new[1], new[2]) if v}
            result.append(Conflict(new[0], new[0], days, PAYMENT_CONFLICT,
                                   (old['buyer'], old['platform'], old['income'], old['shipped'], old['received']),
                                   (new[4], new[5], new[7], new[8], new[9])))
    return result


def write(db, mid, orders, days):
    checked = ledger.stamp()
    if any(d >= checked[:10] for d in days):
        raise ValueError('只接收完整自然日的支付报表')
    paid = Counter(row[1][:10] for row in orders.values() if row[1])
    deals = Counter(row[2][:10] for row in orders.values() if row[2])
    db.executemany("insert or replace into payment_orders values(?,?,?,?,?,?,?,?,?,?,?,?)",
                   ((mid, *row, checked) for row in orders.values()))
    db.executemany("insert or replace into payment_days values(?,?,?,?,?)",
                   ((mid, day, paid[day], deals[day], checked) for day in days))


def save(folder, mid, rows, lo, hi):
    """Caller has verified the shop, full export, original header and whole-day bounds."""
    days = ledger.dates(dt.date.fromisoformat(lo), dt.date.fromisoformat(hi))
    with closing(_open(folder)) as source:
        if shop(source) != mid:
            raise ValueError('支付报表店铺不符')
    orders = prepare(mid, rows)
    with closing(ledger.connect(folder)) as db, db:
        init(db)
        db.execute('begin immediate')
        if conflicts(db, mid, orders):
            raise ValueError('已记录的支付、成交或履约证据发生变化，保留旧记录')
        write(db, mid, orders, days)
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
        if not matches_mall(info, mid):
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
    for schema, table, values, fields in (
            ('facts', 'parts', 'paid,platform,received', 3),
            ('main', 'p_sale', 'income', 1)):
        columns = {col[1] for col in db.execute(f'pragma {schema}.table_info({table})')}
        status = 'status' if 'status' in columns else 'NULL'
        sql = f'select sn,day,{status},{values} from {schema}.{table} where mid=? and day is not null'
        seen = set()
        for sn, day, state, *amounts in db.execute(sql, (mid,)):
            if day not in days and sn not in expected:
                continue
            row = expected.get(sn)
            if (state in UNDATED or sn in seen or row is None or row[0] != day or None in amounts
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
    inconsistent = set()
    invalid_receipts = set()
    for row in db.execute("select * from facts.payment_orders where mid=?", (mid,)):
        pay = (row['paid_at'] or '')[:10]
        deal = (row['deal_at'] or '')[:10]
        if deal and row['status'] in UNDATED:
            # Legacy imports can contain a valid payment but an impossible deal.
            inconsistent.update((pay, deal))
        if deal and (pay in days or deal in days):
            expected[row['sn']] = (deal, row['buyer'], row['platform'], row['income'])
        if pay in days:
            item = days[pay]
            item['paidOrders'] += 1
            if (not row['sn'] or any(type(row[k]) is not int or row[k] < 0
                                     for k in ('buyer', 'platform', 'income'))
                    or row['buyer'] + row['platform'] != row['income']
                    or not deal or row['paid_at'] > row['deal_at']):
                invalid_receipts.add(pay)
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
        item['dealVerified'] = (d in closed and d not in invalid and d not in inconsistent
                                and scope[d]['deal_n'] == item['dealOrders']
                                and item['dealIncome'] is not None)
        if d in inconsistent:
            issues.append('成交时间与订单状态冲突')
        elif not item['dealVerified']:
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
        # This is only a candidate. A second, independent order feed is
        # mandatory for using receipts when the platform metric differs.
        if (issues == ['支付金额不符'] and d not in invalid_receipts
                and item['sameDay'] == n == item['dealOrders'] and n > 0
                and item['dealIncome'] == item['paidAmount'] < amount):
            item['receiptCandidate'] = amount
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
