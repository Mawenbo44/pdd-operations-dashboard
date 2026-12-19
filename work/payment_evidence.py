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
        create table if not exists payment_terms(
          mid integer not null,sn text not null,freight integer,discount integer,
          checked text not null,primary key(mid,sn));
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


def price_terms(rows):
    """Optional order components are independent of store-coupon attribution."""
    terms={}
    for row in rows:
        if '邮费(元)' not in row and '店铺优惠折扣(元)' not in row:
            continue
        sn=row['订单号'].strip()
        value=(_amount(row,'邮费'), _amount(row,'店铺优惠折扣'))
        if sn in terms and terms[sn]!=value:
            raise ValueError('同一订单的邮费或店铺优惠不一致')
        terms[sn]=value
    return terms


def fulfilment_progress(old, new, observed):
    """Only a later logistics observation of the same sale, never a new refund or price."""
    if old[:3]!=new[:3] or old[4:8]!=new[4:8] or not new[2]:
        return False
    before,after=old[3],new[3]
    stages={'待发货':0,'未发货':0,'已发货':1,'已发货，待收货':1,'已收货':2,
            '已发货，退款成功':1,'已收货，退款成功':2}
    if (before not in stages or after not in stages or stages[after]<stages[before]
            or before.endswith('，退款成功')!=after.endswith('，退款成功')):
        return False
    if any(previous and previous!=current for previous,current in zip(old[8:],new[8:])):
        return False
    shipped,received=new[8:]
    if stages[after]==1 and (not shipped or received):return False
    if stages[after]==2 and not received:return False
    timeline=[t for t in (new[2],shipped,received,observed) if t]
    return stages[after]>0 and timeline==sorted(timeline)


def conflicts(db, mid, orders, terms=None):
    from import_conflicts import Conflict, PAYMENT_CONFLICT
    result = []
    if terms:
        for sn,shipping,discount in db.execute('select sn,freight,discount from payment_terms where mid=?',(mid,)):
            if sn not in orders or sn not in terms:
                continue
            new=terms[sn]
            if any(before is not None and after is not None and before!=after
                   for before,after in zip((shipping,discount),new)):
                dates={v[:10] for v in orders[sn][1:3] if v}
                result.append(Conflict(sn,sn,dates,PAYMENT_CONFLICT,(shipping,discount),new))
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
                                        for k, i in (('buyer', 4), ('platform', 5), ('instant', 6)))) or
                (old['status'] == NO_DEAL_REFUND and new[3] != NO_DEAL_REFUND)):
            days = {v[:10] for v in (old['paid_at'], old['deal_at'], new[1], new[2]) if v}
            result.append(Conflict(new[0], new[0], days, PAYMENT_CONFLICT,
                                   (old['buyer'], old['platform'], old['instant'], old['income'], old['shipped'], old['received']),
                                   new[4:]))
    return result


def write(db, mid, orders, days, terms=None, *, observed_at=None, retained=()):
    checked = observed_at or ledger.stamp()
    if any(d >= checked[:10] for d in days):
        raise ValueError('只接收完整自然日的支付报表')
    paid = Counter(row[1][:10] for row in orders.values() if row[1])
    deals = Counter(row[2][:10] for row in orders.values() if row[2])
    if retained:
        # A later sale on the trailing edge still counts on its full payment day.
        orders={sn:row for sn,row in orders.items() if sn not in retained}
    db.executemany("insert or replace into payment_orders values(?,?,?,?,?,?,?,?,?,?,?,?)",
                   ((mid, *row, checked) for row in orders.values()))
    if terms:
        # Do not mark an older postage/discount pair as observed in a file
        # that supplied only one side. Two partial rows are not a new pair.
        db.executemany("""insert into payment_terms values(?,?,?,?,?)
           on conflict(mid,sn) do update set
           freight=excluded.freight,discount=excluded.discount,checked=excluded.checked
           where (payment_terms.freight is null or excluded.freight is not null)
             and (payment_terms.discount is null or excluded.discount is not null)""",
           ((mid,sn,*terms[sn],checked) for sn in orders if sn in terms))
    db.executemany("insert or replace into payment_days values(?,?,?,?,?)",
                   ((mid, day, paid[day], deals[day], checked) for day in days))
    # Keep the declared export scope independent of the order rows. Old
    # fulfilment-only installations may have payment_orders without a single
    # complete payment export. They must not masquerade as exported days.
    ledger.record(db,mid,'payments',{day:paid[day] for day in days},observed_at=checked)


def save(folder, mid, rows, lo, hi):
    """Caller has verified the shop, full export, original header and whole-day bounds."""
    days = ledger.dates(dt.date.fromisoformat(lo), dt.date.fromisoformat(hi))
    with closing(_open(folder)) as source:
        if shop(source) != mid:
            raise ValueError('支付报表店铺不符')
    rows = list(rows)
    orders = prepare(mid, rows)
    terms = price_terms(rows)
    with closing(ledger.connect(folder)) as db, db:
        init(db)
        db.execute('begin immediate')
        if conflicts(db, mid, orders, terms):
            raise ValueError('已记录的支付、成交或履约证据发生变化，保留旧记录')
        write(db, mid, orders, days, terms)
    return len(orders)


def _daily(db, mid, lo, hi, folder=None):
    """Original totals or a complete shop-scoped trade proof. Never coalesce a blank to zero."""
    from detail_store import report_released
    result = {}
    partial = {}
    for day, raw, status, checked in db.execute("""
            select d.state_date,d.payload,c.status,c.updated_at from detail_daily d join detail_coverage c
            on c.mall_id=d.mall_id and c.kind='daily' and c.day=d.state_date
            where d.mall_id=? and d.state_date between ? and ? and c.status in ('complete','partial')
            and c.row_count=1""",
            (mid, lo, hi)):
        if not report_released(day,checked):continue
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


def _closed(day, checked, now):
    seen=ledger.observed_stamp(checked)
    return bool(seen and day<seen[:10] and seen<=now)


def _closed_orders(db, mid, now):
    loaded = list(db.execute("select lo,hi from p_loaded where mid=? and kind='orders' and rows>=0", (mid,)))
    return {d for d,checked in db.execute("""
        select s.day,s.stamp from facts.source_days s where s.mid=? and s.source='orders'
        and s.status='complete'
        and s.n=(select count(*) from facts.parts p where p.mid=s.mid and p.day=s.day)""", (mid,))
        if _closed(d,checked,now) and any(a and b and a <= d <= b for a, b in loaded)}


def _sales(db, mid, days, expected):
    """Check both official ledgers by order ID, business date and amount, including boundary orders."""
    missing = set()
    unmatched = set()
    import order_bundles
    bundles=order_bundles.load(db,mid)
    unmatched.update(order_bundles.payment_mismatches(db,mid,bundles,'facts') & expected.keys())
    for schema, table, values, fields in (
            ('facts', 'parts', 'paid,platform,received', 3),
            ('main', 'p_sale', 'income', 1)):
        columns = {col[1] for col in db.execute(f'pragma {schema}.table_info({table})')}
        status = 'status' if 'status' in columns else 'NULL'
        sql = f'select sn,day,{status},{values} from {schema}.{table} where mid=? and day is not null'
        seen = set()
        rows=db.execute(sql,(mid,))
        if bundles and table=='parts':
            raw=db.execute("select * from facts.parts where mid=? and day is not null",(mid,))
            rows=((r['sn'],r['day'],r['status'],r['paid'],r['platform'],r['received'])
                  for r in order_bundles.project(raw,bundles))
        for sn, day, state, *amounts in rows:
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


def _term_conflicts(db,mid):
    """Two orders with opposite one-fen errors cannot jointly prove a daily total."""
    if (not db.execute("select 1 from facts.sqlite_master where name='payment_terms'").fetchone()
            or not db.execute("select 1 from facts.payment_terms where mid=? limit 1",(mid,)).fetchone()):
        return set()
    import order_bundles
    bundles=order_bundles.load(db,mid)
    rejected=set()
    for sn,paid,deal,total,freight,discount,income in db.execute("""
        select o.sn,o.paid_at,o.deal_at,p.total,t.freight,t.discount,o.income
        from facts.payment_terms t join facts.payment_orders o using(mid,sn)
        left join facts.parts p using(mid,sn)
        where t.mid=? and o.deal_at is not null and t.freight is not null and t.discount is not null""",(mid,)):
        if sn in bundles:total=bundles[sn]['total']
        if (not all(type(v) is int and v>=0 for v in (total,freight,discount,income))
                or total+freight-discount!=income):
            rejected.update(x[:10] for x in (paid,deal) if x)
    return rejected


def _cancel_conflicts(db,mid,cancelled):
    """A cancelled payment used to explain a discount must be absent from revenue."""
    if not cancelled:return set()
    columns={r[1] for r in db.execute("pragma table_info(p_sale)")}
    if not {'status','income','goods_id','sku','spec','qty'}<=columns:return {v[0] for v in cancelled.values()}
    matched=Counter()
    for sn,status,income,day,gid,sku,spec,qty,pgid,psku,pspec,pqty in db.execute("""
            select s.sn,s.status,s.income,s.day,s.goods_id,s.sku,s.spec,s.qty,p.gid,p.sku,p.spec,p.qty
            from p_sale s join facts.payment_orders o using(mid,sn)
            left join facts.parts p using(mid,sn)
            where s.mid=? and o.deal_at is null and o.paid_at is not null""",(mid,)):
        if sn in cancelled:
            same=(not day and str(gid)==str(pgid) and str(sku or '')==str(psku or '')
                  and str(spec or '').strip()==str(pspec or '').strip() and qty==pqty)
            matched[sn]+=1 if same and status==NO_DEAL_REFUND and income==cancelled[sn][1] else 2
    return {day for sn,(day,_) in cancelled.items() if matched[sn]!=1}


def _proof(db, mid, scope, folder):
    from payment_reconciliation import FLOW_FIELDS
    days = {d: dict(paidOrders=0, paidAmount=0, dealOrders=0, dealIncome=0,
                    sameDay=0, laterDeals=0, priorPaid=0, noDealRefunds=0, pending=0,
                    other=0, missingPayment=0, checked=row['checked']) for d, row in scope.items()}
    lo, hi = min(days), max(days)
    reported = _daily(db, mid, lo, hi, folder)
    now=ledger.stamp()
    closed = _closed_orders(db, mid, now)
    manifest={d:(state,n,stamp) for d,state,n,stamp in db.execute("""
        select day,status,n,stamp from facts.source_days where mid=? and source='payments'""",(mid,))}
    expected, cross = {}, {}
    inconsistent = set()
    invalid_receipts = set()
    term_conflicts=_term_conflicts(db,mid)
    cancelled={}
    flows = {d:Counter() for d in days}
    for row in db.execute("select * from facts.payment_orders where mid=?", (mid,)):
        pay = (row['paid_at'] or '')[:10]
        deal = (row['deal_at'] or '')[:10]
        if deal and (row['status'] in UNDATED or (pay and row['paid_at']>row['deal_at'])
                     or type(row['income']) is not int or row['income']<0):
            # Legacy imports can contain a valid payment but an impossible deal.
            inconsistent.update((pay, deal))
        if deal and (pay in days or deal in days):
            expected[row['sn']] = (deal, row['buyer'], row['platform'], row['income'])
        if pay in days:
            item = days[pay]
            item['paidOrders'] += 1
            if (not row['sn'] or any(type(row[k]) is not int or row[k]<0 for k in ('buyer','platform'))
                    or (not deal and (row['shipped'] or row['received']))):
                inconsistent.add(pay)
            else:
                key='noDealRefundAmount' if not deal else 'sameDayAmount' if deal==pay else 'laterDealsAmount'
                flows[pay][key]+=row['buyer']+row['platform']
                if deal and row['buyer']+row['platform']!=row['income']:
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
                cancelled[row['sn']]=(pay,row['income'])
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
            elif pay==deal and type(row['income']) is int:
                flows[deal]['sameDayIncome']+=row['income']
            elif pay < deal:
                item['priorPaid'] += 1
                if type(row['income']) is int and row['income']>=0:
                    flows[deal]['priorPaidAmount']+=row['income']
                else:
                    invalid_receipts.add(deal)
    invalid, unmatched = _sales(db, mid, days, expected)
    gaps = {cross[sn] for sn in unmatched if sn in cross}
    cancellations=_cancel_conflicts(db,mid,cancelled)
    for d, item in days.items():
        issues = []
        n, amount = reported.get(d, (None, None))
        coverage=(_closed(d,item['checked'],now) and
                  (not manifest or manifest.get(d)==('complete',scope[d]['paid_n'],item['checked'])))
        if not coverage:
            issues.append('支付报表缺少日终后的有效核验时间')
        if None in (n, amount):
            issues.append('支付日报待核')
        elif n != item['paidOrders'] or scope[d]['paid_n'] != item['paidOrders']:
            issues.append('支付订单数不符')
        elif amount != item['paidAmount']:
            issues.append('支付金额不符')
        if d in term_conflicts:
            issues.append('商品总价、邮费、店铺优惠与订单实收不符')
        if d in cancellations and issues==['支付金额不符']:
            issues.append('未成交退款与原订单报表不符')
        item['paymentVerified'] = not issues
        item['dealVerified'] = (coverage and d in closed and d not in invalid and d not in inconsistent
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
                and n>0 and item['paidAmount'] is not None and item['paidAmount']<amount
                and item['dealIncome']==flows[d]['sameDayAmount']+flows[d]['priorPaidAmount']):
            item['receiptCandidate'] = amount
        # A lower platform metric cannot identify an omitted coupon. Include
        # cross-day deals only when both populations are accounted for in full.
        if (issues==['支付金额不符'] and d not in invalid_receipts and n>0
                and n==item['sameDay']+item['laterDeals'] and not item['noDealRefunds']
                and item['dealOrders']==item['sameDay']+item['priorPaid']
                and item['paidAmount']==flows[d]['sameDayAmount']+flows[d]['laterDealsAmount']
                and item['dealIncome']==flows[d]['sameDayAmount']+flows[d]['priorPaidAmount']
                and 0<=amount<item['paidAmount']):
            item['settlementCandidate']=amount
        if not issues or 'receiptCandidate' in item or 'settlementCandidate' in item:
            for key in FLOW_FIELDS:
                item[key]=flows[d][key]
        item['verified'] = not issues
        item['verification']=('verified' if not issues else
            'missing' if not coverage or d not in closed or None in (n,amount) or item['missingPayment'] else
            'platform' if item['pending'] and not item['other'] and item['paymentVerified'] else 'conflict')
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


def mixed_export_rows(db,mid,lo,hi,tables,schema='main'):
    """Check by deal day. A prior payment day may have its own complete export."""
    if schema not in ('main','facts'):raise ValueError('未知支付账本')
    if not {'parts','payment_orders','payment_days','source_days'}<=tables:return
    join=cond=''
    if 'payment_terms' in tables:
        join=f'left join {schema}.payment_terms t on t.mid=p.mid and t.sn=p.sn'
        cond='or (t.sn is not null and t.checked is not p.checked)'
    yield from db.execute(f"""select p.day,p.sn from {schema}.parts p
        left join {schema}.payment_orders o on o.mid=p.mid and o.sn=p.sn
        left join {schema}.payment_days d on d.mid=p.mid and d.day=p.day
        left join {schema}.source_days s on s.mid=p.mid and s.day=p.day and s.source='orders'
        left join {schema}.source_days v on v.mid=p.mid and v.day=p.day and v.source='payments'
        {join} where p.mid=? and p.day between ? and ? and (p.checked is null
            or v.status is not 'complete' or v.n is not d.paid_n or v.stamp is not d.checked
            or p.checked is not o.checked or p.checked is not d.checked or p.checked is not s.stamp {cond})""",
        (mid,lo,hi))


def missing_export(db,mid,days,tables):
    """Cheap local repair preflight. A coupon difference needs detail, not a new CSV."""
    if not {'payment_days','payment_orders'}<=tables:
        if 'payment_orders' in tables or 'payment_days' in tables:return True
        if 'source_state' in tables and db.execute("""select 1 from source_state where mid=?
                and source='payment_export'""",(mid,)).fetchone():return True
        # Pre-payment installations may not have the daily source at all.
        columns={r[1] for r in db.execute('pragma mainshop.table_info(detail_daily)')}
        return {'state_date','payload','mall_id'}<=columns and bool(db.execute(
            'select 1 from mainshop.detail_daily where mall_id=? and state_date between ? and ?',
            (mid,days[0],days[-1])).fetchone())
    now=ledger.stamp()
    records={d:(n,m) for d,n,m,t in db.execute("""select day,paid_n,deal_n,checked from payment_days
        where mid=? and day between ? and ?""",(mid,days[0],days[-1]))
        if _closed(d,t,now)}
    if len(records)!=len(days):return True
    if 'source_days' in tables and db.execute("""select 1 from payment_days p left join source_days s
            on s.mid=p.mid and s.day=p.day and s.source='payments'
            where p.mid=? and p.day between ? and ? and
            (s.status is not 'complete' or s.n is not p.paid_n or s.stamp is not p.checked) limit 1""",
            (mid,days[0],days[-1])).fetchone():return True
    if next(mixed_export_rows(db,mid,days[0],days[-1],tables),None):return True
    # A partial leading day can still supply an original for later credits.
    # Never demand a whole day or re-request trades already outside the window.
    start=dt.datetime.fromisoformat(now)-dt.timedelta(days=90)
    if db.execute("""select 1 from parts p join payment_orders o using(mid,sn)
            where p.mid=? and p.day=? and o.deal_at>=? and p.checked is not o.checked limit 1""",
            (mid,str(start.date()),start.isoformat())).fetchone():return True
    paid,deals=Counter(),Counter()
    for p,d,status,buyer,coupon in db.execute("""select substr(paid_at,1,10),substr(deal_at,1,10),
            status,buyer,platform from payment_orders where mid=?""",(mid,)):
        if p in records:
            if (buyer is None or coupon is None or (not d and status!=NO_DEAL_REFUND)):return True
            paid[p]+=1
        if d in records:
            if not p or p>d:return True
            deals[d]+=1
    if any(records[d]!=(paid[d],deals[d]) for d in days):return True
    import order_bundles
    bundles=order_bundles.load(db,mid,'mainshop')
    if bundles:
        relevant={sn:b for sn,b in bundles.items() if b['day'] in records or b['paid_at'][:10] in records}
        if order_bundles.payment_mismatches(db,mid,relevant):return True
        receipts={r[0]:tuple(r[1:]) for r in db.execute("""select sn,substr(deal_at,1,10),income,buyer,platform
                from payment_orders where mid=?""",(mid,))}
        raw=db.execute('select * from parts where mid=? and day between ? and ?',(mid,days[0],days[-1]))
        return any(receipts.get(r['sn'])!=(r['day'],r['received'],r['paid'],r['platform'])
                   for r in order_bundles.project(raw,bundles))
    return bool(db.execute("""select 1 from parts p left join payment_orders o using(mid,sn)
        where p.mid=? and p.day between ? and ? and (o.sn is null or p.day is not substr(o.deal_at,1,10)
            or o.income is not p.received or o.buyer is not p.paid or o.platform is not p.platform) limit 1""",
        (mid,days[0],days[-1])).fetchone())
