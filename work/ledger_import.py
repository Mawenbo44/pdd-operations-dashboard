"""Commit an official shop report and its independently checked evidence together."""
from contextlib import closing, contextmanager
import json
import datetime as dt
from pathlib import Path

import business_ledger as ledger
import import_conflicts
import order_evidence as evidence
import profit_import
import profit_store


class RefundConflict(ValueError):
    """History changed in this window. Other closed windows can still be read."""


@contextmanager
def transaction(folder, mid, *, payments=False):
    # executescript() can commit implicitly. Finish schema setup before BEGIN.
    root = Path(folder).resolve()
    if (root/'pdd.db') != Path(profit_store.DB).resolve() or (root/'collection.db').is_symlink():
        raise ValueError('报表账本路径不符')
    with closing(profit_store.connect()) as db:
        if profit_store.shop(db) != mid:
            raise ValueError('报表店铺不符')
        with closing(ledger.connect(root)) as aux, aux:
            evidence.init(aux)
            import_conflicts.init(aux)
            if payments:
                import payment_evidence
                payment_evidence.init(aux)
        # Evidence helpers use the same unqualified table names on their own
        # connection. Never fall through to a shadow table in the main file.
        if db.execute("""select 1 from main.sqlite_master where lower(name) in
                ('parts','cases','changes','source_days','payment_orders','payment_days','payment_terms','import_conflicts')""").fetchone():
            raise ValueError('账本表名重叠，暂停导入')
        db.execute('attach database ? as evidence', (str(root/'collection.db'),))
        for schema in ('main', 'evidence'):
            if db.execute(f'pragma {schema}.journal_mode').fetchone()[0] not in ('delete', 'persist', 'truncate'):
                raise ValueError('当前数据库日志模式不支持跨库原子导入')
        with db:
            db.execute('begin immediate')
            if profit_store.shop(db) != mid:
                raise ValueError('报表店铺不符')
            yield db


def refund_snapshot(folder, mid, items, first, last, *, window=None, intraday_at=None):
    """Main list includes today. History lookups include only complete application days."""
    if intraday_at is not None:
        observed = ledger.observed_stamp(intraday_at)
        if window or not observed or first!=last or observed[:10]!=str(first) or observed>ledger.stamp():
            raise ValueError('当日售后快照时间与申请日不符')
    partial = first is None and last is None
    if partial:
        now = ledger.stamp()
        rows = {k: evidence.case_row(mid, k, r, now) for k, r in items.items()}
        counts = {}
    else:
        rows, counts = evidence.prepare_cases(mid, items, first, last)
    with transaction(folder, mid) as db:
        disputed = evidence.disputed_coupons(db, mid, attached=True)
        issues = evidence.case_conflicts(db, mid, rows, counts, disputed=disputed,
                                         archived=evidence.orphan_cases(db,mid))
        # Old copies may contain a main-ledger row without matching evidence.
        for row in rows.values():
            old = db.execute('select sn,day,cents from p_ref where mid=? and ref=?', row[:2]).fetchone()
            if old and (old[0] != row[2] or old[1] and tuple(old[1:]) != row[4:6]):
                issues.append(import_conflicts.Conflict(row[1], old[0], {old[1], row[3], row[4]},
                              '退款主账冲突', tuple(old[1:]), row[4:6]))
        blocked = {issue.item for issue in issues}
        accepted = {k: r for k, r in items.items() if k not in blocked}
        valid = {k: rows[k] for k in accepted}
        # Keep the stored snapshot consistent without mutating the caller's response.
        for ref, row in valid.items():
            if row[11] is not None and accepted[ref].get('returnCouponAmount') is None:
                accepted[ref] = dict(accepted[ref], returnCouponAmount=row[11])
        db.execute("""create table if not exists profit_source(
            shop integer,kind text,id text,data text,primary key(shop,kind,id))""")
        db.executemany("insert or replace into profit_source values(?,'refunds',?,?)",
                       [(mid, k, json.dumps(v, ensure_ascii=False)) for k, v in accepted.items()])
        profit_import.upsert_refunds(db, mid, accepted)
        import_conflicts.update(db, mid, 'refunds', valid if not partial else (), issues)
        for day in import_conflicts.pending_days(db, mid, 'refunds'):
            counts.pop(day, None)
        if counts:
            # If both row stores and the archive were damaged, matching daily
            # counts remain a lower bound. A single bad marker is repairable.
            for day, n in db.execute("""select s.day,s.n from evidence.source_days s join main.p_loaded p
                    on p.mid=s.mid and p.kind=s.source and p.lo=s.day and p.hi=s.day and p.rows=s.n
                    where s.mid=? and s.source='refunds' and s.n>0""", (mid,)):
                if day in counts and counts[day]<n:
                    raise RefundConflict('售后申请数少于两账原有记录，保留上次覆盖')
        evidence.write_cases(db, mid, valid, counts, observed_at=intraday_at)
        if window and not issues:
            db.execute("""create table if not exists profit_scope(
                shop integer,kind text,start integer,end integer,total integer,primary key(shop,kind))""")
            db.execute("insert or replace into profit_scope values(?,'refunds',?,?,?)",
                       (mid, *window, len(rows)))
        if window or intraday_at:
            counts.pop(str(last), None)  # Today is not a closed application day.
        db.executemany("insert or replace into p_loaded values(?,'refunds',?,?,?)",
                       [(mid, day, day, n) for day, n in counts.items()])
    if issues:
        raise RefundConflict('已确认售后变化，保留上次快照并等待复核')


def _boundary_replays(db,mid,scope,sales,orders,terms,observed):
    """A later payment-day file cannot replace a closed sale's financial evidence."""
    from payment_evidence import fulfilment_progress
    keep,advanced=set(),{}
    for sn,sale in sales.items():
        if not sale[6] or sale[6] in scope:continue
        old=db.execute("""select mid,line,sn,sku,goods,spec,day,qty,income,trade_time,goods_id,status
                          from p_sale where mid=? and line=?""",(mid,sn)).fetchone()
        if not old or tuple(old)[:-1]!=sale[:-1]:continue
        previous=old['status']
        parts=list(db.execute('select day,status,checked from parts where mid=? and sn=?',(mid,sn)))
        if not parts or any((d,state)!=(sale[6],previous) for d,state,_ in parts):continue
        if sn in orders:
            paid=db.execute("""select sn,paid_at,deal_at,status,buyer,platform,instant,income,shipped,received,checked
                               from payment_orders where mid=? and sn=?""",(mid,sn)).fetchone()
            if not paid or paid['status']!=previous:continue
            price=db.execute('select freight,discount,checked from payment_terms where mid=? and sn=?',(mid,sn)).fetchone()
            if sn in terms and (not price or tuple(price)[:2]!=terms[sn]):continue
            if tuple(paid)[:-1]!=orders[sn]:
                if not fulfilment_progress(tuple(paid)[:-1],orders[sn],observed):continue
                batch=paid['checked']
                seen=ledger.observed_stamp(batch)
                if (not seen or not sale[6]<seen[:10] or seen>observed or
                        any(ts!=batch for _,_,ts in parts) or (price and price['checked']!=batch)):continue
                if not db.execute("""select 1 from payment_days d
                        join source_days s using(mid,day) join source_days v using(mid,day)
                        where d.mid=? and d.day=? and d.checked=?
                        and s.source='orders' and s.status='complete' and s.stamp=d.checked
                        and v.source='payments' and v.status='complete' and v.stamp=d.checked and v.n=d.paid_n""",
                        (mid,sale[6],batch)).fetchone():continue
                advanced[sn]=previous
        elif previous!=sale[11]:continue
        keep.add(sn)
    return keep,advanced


def _advance_fulfilment(db,mid,advanced,orders,bundles,observed):
    """Update only logistics, preserving original line numbers, amounts and checked stamps."""
    import order_bundles
    for sn,previous in advanced.items():
        status=orders[sn][3]
        db.execute('insert into changes values(?,?,?,?,?)',(mid,sn,observed,previous,status))
        db.execute('update parts set status=? where mid=? and sn=?',(status,mid,sn))
        db.execute('update p_sale set status=? where mid=? and sn=?',(status,mid,sn))
        db.execute('update payment_orders set status=?,shipped=?,received=? where mid=? and sn=?',
                   (status,*orders[sn][8:],mid,sn))
    order_bundles.persist(db,mid,{sn:bundles[sn] for sn in advanced if sn in bundles})


def order_snapshot(folder, mid, rows, lo, hi, *, payments, covered=None):
    """Persist all uncontested orders. A bad order can only invalidate its related days."""
    import payment_evidence
    import order_bundles

    scope = set(ledger.dates(dt.date.fromisoformat(lo), dt.date.fromisoformat(hi)))
    if covered is not None:
        scope.intersection_update(covered)
    profit_import.check_scope(mid, rows, lo, hi)
    # Large files can take several seconds to validate. Both projections of a
    # single accepted file must keep the same observation time across a tick.
    observed = ledger.stamp()
    groups = evidence.prepare_parts(mid, rows, observed_at=observed)
    multi = {sn for sn, lines in groups.items() if len(lines) > 1}
    singles = [row for row in rows if row['订单号'].strip() not in multi]
    sales = profit_import.sale_rows(singles, mid)
    payment_rows = payment_evidence.prepare(mid, singles) if payments else {}
    terms = payment_evidence.price_terms(singles) if payments else {}
    with transaction(folder, mid, payments=payments) as db:
        bundles=order_bundles.certify(db,mid,groups,rows,multi,payment_rows,scope) if payments else {}
        if payments and multi:
            bundles.update(order_bundles.boundary_replays(db,mid,groups,rows,multi,scope,observed))
        for sn,bundle in bundles.items():
            sales[sn],payment_rows[sn],term=order_bundles.projections(bundle)
            if term!=(None,None):terms[sn]=term
        unresolved=multi-bundles.keys()
        issues = evidence.part_conflicts(db, mid, groups, scope)
        issues.extend(profit_import.sale_conflicts(db, mid, sales, scope, unresolved))
        if payments:
            issues.extend(payment_evidence.conflicts(db, mid, payment_rows, terms))
        else:
            # A report without payment columns cannot store fulfilment times.
            # Do not let it certify an unshipped refund against its own evidence.
            for row in singles:
                if row['订单状态'].strip() != '未发货，退款成功':
                    continue
                times = tuple(profit_import.beijing_time(row.get(k)) for k in ('发货时间', '确认收货时间'))
                if any(times):
                    sn = row['订单号'].strip()
                    issues.append(import_conflicts.Conflict(sn, sn, {sales[sn][6]},
                                  import_conflicts.PAYMENT_CONFLICT, None, times))
        blocked = {issue.sn for issue in issues}
        if not payments:
            # A weaker file cannot settle a previously observed payment change.
            blocked.update(import_conflicts.pending_payments(db, mid))
        if covered is not None:
            # Rolling exports still reveal explicit conflicts on retained days.
            # Only insert rows from independently confirmed business days.
            blocked.update(sn for sn, lines in groups.items() if lines[0][3] not in scope)
        # Keep the source lines even when the order-level amount is ambiguous.
        # An unverified re-export must not replace an accepted composition.
        affected = {sn: {groups[sn][0][3]} for sn in unresolved}
        if unresolved:blocked.update(unresolved.intersection(order_bundles.load(db,mid)))
        if payments and affected:
            for row in rows:
                sn = row['订单号'].strip()
                if sn in affected:
                    paid = profit_import.beijing_time(row['支付时间'])
                    if paid:
                        affected[sn].add(paid[:10])
        for sn, days in affected.items():
            issues.append(import_conflicts.Conflict(sn, sn, days, '多商品金额分摊待核', None, len(groups[sn])))
        for sn in blocked:
            groups.pop(sn, None)
            sales.pop(sn, None)
            payment_rows.pop(sn, None)
        # Run conflict detection first. A partial replay may neither change
        # the original timestamps nor resolve an earlier rejected revision.
        retained,advanced=_boundary_replays(db,mid,scope,sales,payment_rows,terms,observed)
        if payments and groups:
            from open_settlement import retain_shipments
            retain_shipments(db,mid,groups,payment_rows,observed)
        if advanced:
            _advance_fulfilment(db,mid,advanced,payment_rows,bundles,observed)
        for sn in retained:
            groups.pop(sn)
            sales.pop(sn)
        import_conflicts.update(db, mid, 'orders',
            {sn for sn,row in sales.items() if not row[6] or row[6] in scope}, issues)
        complete = scope - import_conflicts.pending_days(db, mid, 'orders')
        evidence.write_parts(db, mid, groups, complete, observed_at=observed)
        profit_import.write_sales(db, sales)
        order_bundles.persist(db,mid,{sn:b for sn,b in bundles.items() if sn in sales})
        if payments:
            payment_evidence.write(db, mid, payment_rows, complete, terms, observed_at=observed,retained=retained)
        counts = dict.fromkeys(complete, 0)
        for row in sales.values():
            if row[6] in counts:
                counts[row[6]] += 1
        db.executemany("insert or replace into p_loaded values(?,'orders',?,?,?)",
                       [(mid, day, day, n) for day, n in counts.items()])
    if issues:
        raise ValueError('订单金额、商品行或履约时点待核，已保留历史并单独保存未冲突订单')
