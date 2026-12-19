"""Persist only selected business columns and cross-reference after-sale records."""
from collections import Counter, defaultdict
from contextlib import closing
import datetime as dt
import json
from itertools import chain
from business_ledger import connect,record,dates,stamp
from profit_store import cash
from incremental_profit import day_of

REFUND_FIELDS = ('id orderSn afterSalesTypeName afterSalesTitle afterSalesStatus closeTime createdAt '
                 'refundAmount goodsNumber goodsSpec goodsName afterSalesReasonCode afterSalesReasonDesc '
                 'returnCouponAmount orderAmount').split()

# Only a successful refund requires a financial completion date. These other
# platform outcomes are terminal even when closeTime is absent.
FINAL_WITHOUT_REFUND = ('退款关闭','确认完成补寄','已关闭','已完成','已撤销','售后单失败','换货补寄成功')
FINAL_STATUSES = ('退款成功', *FINAL_WITHOUT_REFUND)


def init(db):
    db.executescript("""
       create table if not exists parts(mid integer,sn text,line integer,day text,gid text,sku text,
        spec text,qty integer,total integer,paid integer,platform integer,received integer,status text,checked text,
        primary key(mid,sn,line));
       create index if not exists parts_daily on parts(mid,day);
       create table if not exists cases(mid integer,ref text,sn text,opened text,day text,amount integer,
        qty integer,spec text,reason text,kind text,status text,coupon integer,order_amount integer,
        checked text,primary key(mid,ref));
       create index if not exists case_orders on cases(mid,sn);
       create table if not exists refund_shipments(
        mid integer,sn text,checked text,rechecked text,deal text,shipped text,buyer integer,
        promo integer,gross integer,replaced text,primary key(mid,sn,rechecked));
       create table if not exists changes(mid integer,sn text,checked text,previous text,current text,
        primary key(mid,sn,checked));
    """)


def money(row,field):
    value=str(row[field]).strip() if row.get(field) is not None else ''
    return cash(value) if value and value not in ('-','--') else None


def prepare_parts(mid, rows, *, observed_at=None):
    from profit_import import check_trade_date, verify_mall
    groups=defaultdict(list)
    now=observed_at or stamp()
    for row in rows:
        verify_mall(row, mid)
        sn=row['订单号'].strip()
        when=check_trade_date(row)
        day=dt.datetime.fromisoformat(when).date().isoformat() if when else None
        if not sn:
            raise ValueError('订单编号或日期不完整')
        qty=int(row['商品数量(件)'])
        if qty<=0:raise ValueError('订单数量异常')
        item=(mid,sn,len(groups[sn])+1,day,row['商品id'].strip(),row['样式ID'].strip(),row['商品规格'].strip(),qty,
              money(row,'商品总价(元)'),money(row,'用户实付金额(元)'),money(row,'平台优惠折扣(元)'),
              money(row,'商家实收金额(元)'),row['订单状态'].strip(),now)
        if day and any(v is None for v in item[8:12]):
            raise ValueError('订单金额字段缺失')
        if any(prev[3]!=day or prev[4:8]==item[4:8] for prev in groups[sn]):
            raise ValueError('同单商品行重复或成交时间冲突')
        groups[sn].append(item)
    return groups


def part_conflicts(db, mid, groups, scope, *, sealed=True):
    from import_conflicts import Conflict
    # The same new row must not satisfy two old rows with different specifications.
    old = defaultdict(list)
    for row in db.execute("""select sn,day,gid,sku,spec,qty,total,paid,platform,received
                             from parts where mid=? and day is not null""", (mid,)):
        if row[0] in groups or row[1] in scope:
            old[row[0]].append(tuple(row[1:]))
    issues = []
    for sn, previous in old.items():
        proposed = [r[3:12] for r in groups.get(sn, ())]
        if (sealed and len(previous) != len(proposed)) or Counter(previous) - Counter(proposed):
            # Only dates, quantities and amounts belong in conflict history.
            def summary(lines):
                return [(r[0], *r[4:]) for r in lines]
            issues.append(Conflict(sn, sn, {r[0] for r in previous+proposed}, '成交商品行或金额变化',
                                   summary(previous), summary(proposed)))
    return issues


def write_parts(db, mid, groups, scope, *, observed_at=None):
    counts = dict.fromkeys(scope, 0)
    for sn, lines in groups.items():
        old = db.execute('select status from parts where mid=? and sn=? limit 1', (mid, sn)).fetchone()
        if old and old[0] != lines[0][-2]:
            db.execute('insert or replace into changes values(?,?,?,?,?)',
                       (mid, sn, lines[0][-1], old[0], lines[0][-2]))
        db.execute('delete from parts where mid=? and sn=?', (mid, sn))
        db.executemany('insert into parts values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)', lines)
        if lines[0][3] in counts:
            counts[lines[0][3]] += len(lines)
    record(db, mid, 'orders', counts, observed_at=observed_at)


def parts(db, mid, rows, lo, hi):
    scope = dates(dt.date.fromisoformat(lo), dt.date.fromisoformat(hi))
    observed = stamp()
    groups = prepare_parts(mid, rows, observed_at=observed)
    with db:
        db.execute('begin immediate')
        # Standalone line collection may add an item before the sale is sealed.
        if part_conflicts(db, mid, groups, scope, sealed=False):
            raise ValueError('历史订单商品行缺失或金额变化')
        write_parts(db, mid, groups, scope, observed_at=observed)
    return {sn for sn, g in groups.items() if len(g)>1}


def case_row(mid,key,r,now):
    from profit_import import refund_row
    _,_,sn,status,closed,amount,_=refund_row(mid,key,r)
    opened=day_of(r['createdAt'])
    if closed and closed<opened:
        raise ValueError('售后结案日早于申请日')
    coupon = r.get('returnCouponAmount')
    if coupon is not None and (type(coupon) is not int or coupon < 0):
        raise ValueError('售后退券金额无效')
    return (mid,key,sn,opened,closed,amount,r.get('goodsNumber'),str(r.get('goodsSpec') or '').strip(),
            r.get('afterSalesReasonDesc'),r.get('afterSalesTypeName'),status,r.get('returnCouponAmount'),
            r.get('orderAmount'),now)


def original_case(mid, stored, payload):
    """A retained application is usable only when the original reproduces every stored field."""
    try:
        item = json.loads(payload)
        ref = stored['ref']
        if (isinstance(item,dict) and str(item.get('id') or '').strip()==ref
                and case_row(mid,ref,item,stored['checked'])==tuple(stored)):
            return item
    except (KeyError,TypeError,ValueError,OverflowError,OSError,RecursionError):
        pass
    return None


def prepare_cases(mid, items, start, end):
    counts = dict.fromkeys(dates(start, end), 0)
    now = stamp()
    rows = {}
    for key, item in items.items():
        row = case_row(mid, key, item, now)
        if row[3] not in counts:
            raise ValueError('售后申请日超出范围')
        rows[key] = row
        counts[row[3]] += 1
    return rows, counts


def carry_pending_coupon(row, coupon, checked):
    """A missing field on an open case is not a fresh observation of zero."""
    if coupon is not None and row[11] is None:
        return row[:11] + (coupon, row[12], checked)
    return row


def disputed_coupons(db, mid, *, attached=False):
    # Legacy databases may not have an import log yet.
    schema = 'evidence' if attached else 'main'
    if not db.execute(f"select 1 from {schema}.sqlite_master where name='import_conflicts'").fetchone():
        return set()
    return {r[0] for r in db.execute(f"""select distinct item from {schema}.import_conflicts
            where mid=? and source='refunds' and reason='退券金额变化' and resolved is null""", (mid,))}


def orphan_rows(db, mid):
    """A missing case row cannot erase an application still present in the original list."""
    import json
    from profit_store import has_table
    if not has_table(db,'profit_source'):
        return
    for ref,sn,raw in db.execute("""select s.id,p.sn,s.data from main.profit_source s
            left join main.p_ref p on p.mid=s.shop and p.ref=s.id
            left join evidence.cases c on c.mid=s.shop and c.ref=s.id
            where s.shop=? and s.kind='refunds' and c.ref is null""",(mid,)):
        row=json.loads(raw)
        if str(row.get('id')).strip()!=ref or (sn is not None and str(row.get('orderSn')).strip()!=sn):
            raise ValueError('售后归档与主账不符')
        yield case_row(mid,ref,row,None)


def orphan_cases(db,mid):
    for old in orphan_rows(db,mid):
        yield old[1],old[2],old[3],old[4],old[5],old[11],old[6],None


def case_conflicts(db, mid, rows, counts, *, disputed=(), archived=()):
    """Validate the batch and retain prior coupon evidence in prepared rows."""
    from import_conflicts import Conflict
    issues = []
    previous = db.execute('select ref,sn,opened,day,amount,coupon,qty,checked from cases where mid=?', (mid,))
    for ref, sn, opened, day, amount, coupon, qty, checked in chain(previous, archived):
        row = rows.get(ref)
        reason = None
        touched = {opened, day}
        if row is None:
            if opened in counts:
                reason = '历史售后缺失'
        else:
            touched.update(row[3:5])
            if (sn, opened) != row[2:4]:
                reason = '售后订单或申请日变化'
            elif day and (day, amount) != row[4:6]:
                reason = '售后完成日或金额变化'
            elif day is None and row[11] is None and ref not in disputed:
                rows[ref] = carry_pending_coupon(row, coupon, checked)
            elif coupon is not None and row[11] != coupon:
                reason = '退券字段缺失' if row[11] is None else '退券金额变化'
            elif day and qty is not None and qty != row[6]:
                reason = '售后件数变化'
        if reason:
            issues.append(Conflict(ref, sn, touched, reason, (opened, day, amount, coupon, qty),
                                   (row[3], row[4], row[5], row[11], row[6]) if row else None))
    return issues


def write_cases(db, mid, rows, counts, *, observed_at=None):
    db.executemany('insert or replace into cases values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)', rows.values())
    record(db, mid, 'refunds', counts, observed_at=observed_at)


def cases(db, mid, items, start, end):
    rows, counts = prepare_cases(mid, items, start, end)
    with db:
        db.execute('begin immediate')
        if case_conflicts(db, mid, rows, counts, disputed=disputed_coupons(db, mid)):
            raise ValueError('已确认售后变化或缺失')
        write_cases(db, mid, rows, counts)


def persist(folder,fn,*args):
    with closing(connect(folder)) as db:
        init(db)
        return fn(db,*args)
