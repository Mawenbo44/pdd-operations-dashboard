"""One daily profit calculation for the overview, profit ledger and today's view."""
import datetime as dt
import json
import os
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from profit_calc import TZ, cents, count, known_sum, refund_detail, report, report_gaps, yuan
from profit_calc import ORDER_COST_GAP, SKU_COST_GAP, SUPPLEMENT_COST_GAP, cost_gap
from profit_store import has_table, fee_conflicts
from profit_calc import PRICE_CONFLICT, FEE_CONFLICT
from payment_reconciliation import accounting_matches as payment_matches
from source_identity import matches_mall

def midnight(day):
    return int(dt.datetime.combine(day,dt.time(),TZ).timestamp())

def day_of(stamp):
    if type(stamp) is not int or stamp <= 0:
        raise ValueError('有效业务时间缺失')
    return dt.datetime.fromtimestamp(stamp/1000 if stamp>10**12 else stamp,TZ).date().isoformat()

def write_json(path,data):
    with tempfile.NamedTemporaryFile(mode='w',encoding='utf8',dir=path.parent,delete=False) as f:
        tmp=Path(f.name)
        try:
            json.dump(data,f,ensure_ascii=False,separators=(',',':'),allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def read_cache(directory,mid):
    from source_identity import observed_stamp
    path=directory/'incremental-v1.json'
    if not path.exists():
        return None
    data=json.loads(path.read_text(encoding='utf8'))
    if not isinstance(data,dict) or type(data.get('mid')) is not int or data['mid']!=mid:
        raise ValueError('店铺缓存身份不符')
    seen=observed_stamp(data.get('stamp'),timespec='auto')
    now=dt.datetime.now(TZ)
    today=now.date()
    def boundary(key):
        try:day=dt.date.fromisoformat(data.get(key))
        except (TypeError,ValueError):return None
        return day if str(day)==data[key] else None
    first,last=boundary('since'),boundary('through')
    if (not seen or seen>now.isoformat(timespec='microseconds') or
            not first or not last or first>last or seen[:10]<str(last)):
        # Keep original rows for discrepancy checks. Do not reuse a cursor's
        # coverage when its observation time cannot support the declared days.
        data.update(stamp='',order_days=[],refund_days=[],bill_days=[],ad_days=[])
        # Legacy preview-only files may lack bounds altogether. Rebuild a
        # read-only retry range, retaining any usable lower bound and raw rows.
        if not first or first>today:
            first=min(today.replace(day=1),today-dt.timedelta(days=8))
        data['since']=str(first)
        if not last or not first<=last<=today:data['through']=str(today)
        for key in ('sales','refunds','bills'):data.setdefault(key,{})
    else:
        # Downstream checks use the date prefix for the close of a Beijing day.
        data['stamp']=seen
    return data

def save_cache(directory,data):
    write_json(directory/'incremental-v1.json',data)

def refund_records(cache, db):
    """Keep at most one record for each case, and never lose a confirmed close date."""
    rows = {}
    mid = cache['mid']
    for ref, sn, status, day, amount, kind in db.execute(
            'select ref,sn,status,day,cents,kind from p_ref where mid=?', (mid,)):
        rows[ref] = dict(mid=mid, ref=ref, sn=sn, status=status, day=day, cents=amount, kind=kind)
    for ref, (_, closed, sn, amount, status) in cache['refunds'].items():
        old = rows.get(ref)
        item = dict(mid=mid, ref=ref, sn=sn, status=status,
                    day=closed if status == '退款成功' else None, cents=amount,
                    kind=old['kind'] if old else '增量售后')
        if old and old['status'] == '退款成功':
            if old['sn'] != sn or (status == '退款成功' and
                    ((closed and old['day'] and closed != old['day']) or
                     (amount is not None and old['cents'] is not None and amount != old['cents']))):
                old['conflict'] = True
                old['conflictRecord'] = item
                continue
            if old['day'] or status != '退款成功':
                continue
        rows[ref] = item
    return list(rows.values())


def confirmed_principal(cache,records):
    evidence=cache.get('principal_orders',{})
    if not evidence:return set()
    official=cache.get('case_evidence')
    claims=defaultdict(Counter)
    conflicts=set()
    for r in records:
        if r['status']=='退款成功' and r['sn'] in evidence:
            claims[r['sn']][r['day'],r['cents']]+=1
            if r.get('conflict') or (official is not None and
                    official.get(str(r['ref']))!=(r['sn'],r['day'],r['cents'])):
                conflicts.add(r['sn'])
    return {sn for sn,amounts in evidence.items() if sn not in conflicts and claims[sn]==amounts}


def _coupon_matches(cache, db, records):
    """Prove each split by order and date, then reconcile the whole day's principal."""
    coupons, payments, refunds = defaultdict(list), defaultdict(list), defaultdict(list)
    from cash_rules import classify,COUPON_OUT,PRINCIPAL,shipping
    rejected=set()
    for day, sn, amount, kind, detail, desc in cache['bills'].values():
        if detail!='退款退优惠券' and kind!='退款':continue
        # Even an invalid compensation reversal belongs in the cash review.
        # It cannot be used as (or invalidate) a voucher or a refund principal.
        if shipping(dict(kind=kind,detail=detail,description=desc)):continue
        rule=classify(sn,amount,kind,detail,desc)
        if rule==COUPON_OUT:
            coupons[day, sn].append((kind, amount))
        elif rule==PRINCIPAL:
            # Older single-principal rows can have an empty detail. Keep the
            # actual value so only explicit principal rows can prove a split.
            payments[day, sn].append((detail, amount))
        else:
            rejected.add(day)
    if not coupons:
        return {}, rejected
    totals = Counter()
    order_sets = defaultdict(set)
    for row in records:
        if row['status'] != '退款成功' or not row['day']:
            continue
        day, sn = row['day'], row['sn']
        amount = cents(row['cents'])
        if amount is None or not sn or row.get('conflict'):
            rejected.add(day)
            continue
        refunds[day, sn].append(amount)
        totals[day] += amount
        order_sets[day].add(sn)
    candidates = defaultdict(dict)
    separate=confirmed_principal(cache,records)
    for sn in separate:
        for (day,_,discount),number in cache.get('included_coupons',{}).get(sn,{}).items():
            candidates[day][sn]=candidates[day].get(sn,0)+discount*number
    for (day, sn), coupons_for_order in coupons.items():
        if sn in separate:continue
        bills, cases = payments[day, sn], refunds[day, sn]
        if not sn or len(coupons_for_order) != 1 or len(bills) != 1 or len(cases) != 1:
            rejected.add(day)
            continue
        kind, coupon = coupons_for_order[0]
        detail, principal = bills[0]
        # In some stores the after-sales line already excludes coupon returns.
        # The separate coupon is still a bill deduction, never subtract it twice.
        if (kind == '优惠券结算' and detail == '退款' and type(coupon) is int and
                type(principal) is int and coupon < 0 and principal < 0 and -principal == cases[0]):
            continue
        if (kind != '优惠券结算' or detail != '退款' or type(coupon) is not int or
                type(principal) is not int or coupon >= 0 or principal >= 0 or
                -coupon - principal != cases[0]):
            rejected.add(day)
            continue
        candidates[day][sn] = -coupon
    mid = cache['mid']
    today = dt.datetime.now(TZ).date().isoformat()
    verified = {}
    for day, by_order in candidates.items():
        if (day in rejected or day >= today or
                any(key in cache and day not in cache[key] for key in ('bill_days', 'refund_days')) or
                not has_table(db, 'detail_daily')):
            rejected.add(day)
            continue
        row = db.execute('select payload from detail_daily where mall_id=? and state_date=?',
                         (mid, day)).fetchone()
        raw = report(row[0]) if row else {}
        if (not matches_mall(raw, mid) or raw.get('stateDate', day) != day or
                yuan(raw.get('sucRfOrdrAmt1d')) != totals[day] - sum(by_order.values()) or
                (raw.get('sucRfOrdrCnt1d') is not None and
                 count(raw['sucRfOrdrCnt1d']) != len(order_sets[day]))):
            rejected.add(day)
            continue
        if has_table(db, 'detail_coverage'):
            from detail_store import report_released
            coverage=db.execute("""select updated_at from detail_coverage where mall_id=? and kind='daily'
                and day=? and status='complete' and row_count=1""",(mid,day)).fetchone()
            if not coverage or not report_released(day,coverage[0]):
                rejected.add(day)
                continue
        verified[day] = by_order
    return verified, rejected & ({day for day, _ in coupons}|set(candidates))


def refund_coupon_offsets(cache, db):
    """Verified positive cents already booked under other deductions."""
    if not cache or not cache.get('bills') or not has_table(db, 'p_ref'):
        return {}
    verified, _ = _coupon_matches(cache, db, refund_records(cache, db))
    return {day: sum(matches.values()) for day, matches in verified.items()}


def sku_mapping(db, mid):
    mapping = defaultdict(set)
    sources = [('p_sale', 'goods_id,spec,sku', 'mid')]
    if has_table(db, 'detail_skus'):
        sources.append(('detail_skus', 'goods_id,spec,sku_id', 'mall_id'))
    for table, columns, owner in sources:
        for gid, spec, sku in db.execute(f'select distinct {columns} from {table} where {owner}=?', (mid,)):
            if gid and sku:
                mapping[str(gid), str(spec or '')].add(str(sku))
    return mapping


def promotion_amounts(cache, db, today):
    """Only a verified zero-row day or a complete monetary snapshot can be zero."""
    from detail_store import verified_promotion_days
    amounts, updated_at = {}, {}
    cache_stamp = dt.datetime.fromisoformat(cache['stamp']).astimezone(TZ) if cache.get('stamp') else None
    mid = cache['mid']
    if has_table(db, 'detail_promotion'):
        verified = verified_promotion_days(db, mid)
        values = defaultdict(list)
        for day, raw in db.execute('select date,spend_yuan from detail_promotion where mall_id=?',(mid,)):
            if day in verified:
                values[day].append(yuan(raw))
        for day, updated in verified.items():
            stamp = dt.datetime.fromisoformat(updated).astimezone(TZ)
            if day == today or stamp.date().isoformat() > day:
                amounts[day] = known_sum(values[day])
                updated_at[day] = stamp
    # An old carry-forward amount may represent only part of a historical day.
    if not cache_stamp:return amounts
    ads = cache.get('ads', {})
    available = set(cache.get('ad_days', [] if cache.get('promotion_note') else ads.keys()))
    failed = set(cache.get('ad_failed', ()))
    if today in failed and updated_at.get(today, cache_stamp) <= cache_stamp:
        amounts.pop(today, None)
    for day in available - failed:
        value = cents(ads.get(day))
        newer_today = day == today and updated_at.get(day, cache_stamp) <= cache_stamp
        historical = day < cache_stamp.date().isoformat() and day not in amounts
        if value is not None and (newer_today or historical):
            amounts[day] = value
    return amounts


def summarize(cache, db, *, pending_orders=None):
    mid = cache['mid']
    today = dt.datetime.now(TZ).date().isoformat()
    day = dt.date.fromisoformat(cache['since'])
    end = dt.date.fromisoformat(cache['through'])
    days = {}
    while day <= end:
        days[str(day)] = dict(day=str(day), estimated=True, income=0, orders=0, refund=0, refunds=0,
                              spend=None, fee=0, other=0, cash=0, appeal=0, exact=0, matched=0,
                              matchedAmount=0, cost=0, missingCostOrders=0, omit=False, unknown=False, unclassified=False,
                              refundGap=False, refund_coupon=0, subsidy=0, subsidy_return=0, experience_fee=0, unpriced=[], gaps=[])
        day += dt.timedelta(days=1)
    care=cache.get('care',{})
    exempt=care.get('exempt',{})
    pending_cost=set(care.get('pendingCostOrders',()))
    received = Counter()
    live_cases,live_debits=defaultdict(list),defaultdict(list)
    booked, vouchers = defaultdict(Counter), Counter()
    refund_claims = defaultdict(list)
    conflicting_claims = set()
    pending = 0
    records = refund_records(cache, db)
    for r in records:
        if r.get('conflictRecord'):
            # Retain both dates for diagnostics without booking a second claim.
            for entry in (r,r['conflictRecord']):
                if entry['day'] in days:
                    days[entry['day']]['refundGap']=True
                    conflicting_claims.add(entry['day'])
    confirmed=confirmed_principal(cache,records)
    closed_days=cache.get('closed_bill_days',())
    official=cache.get('case_evidence',{})
    if pending_orders is not None:
        # A successful claim can reach the profit book or the live cache before
        # the official claims and cash tables. Empty posting lists do not prove
        # a zero loss, even when the order predates the current reporting day.
        observed={r['sn'] for r in records if r['status']=='退款成功' and r['sn']}
        observed.update(sn for sn,_,_ in official.values() if sn)
        observed.update(sn for _,_,sn,_,status in cache['refunds'].values()
                        if status=='退款成功' and sn)
        pending_orders.update(observed-confirmed)
    for date in cache.get('rejected_refunds',{}):
        if date in days:
            days[date]['refundGap']=True
            days[date]['gaps'].append('售后复采记录冲突，退款待核')
    # The official case can survive a missing or stale profit import. Flag its
    # own completion day as well as the conflicting row's day, even if the
    # statement posts later and a placeholder daily report happens to show zero.
    if official:
        successful={str(r['ref']):(r['sn'],r['day'],r['cents']) for r in records
                    if r['status']=='退款成功' and not r.get('conflict')}
        for ref,facts in official.items():
            date=facts[1]
            if date in days and date in closed_days and successful.get(ref)!=facts:
                days[date]['refundGap']=True
                conflicting_claims.add(date)
    offsets, rejected = _coupon_matches(cache, db, records)
    # Allocate a verified day/order total once, even with several cases.
    applied=defaultdict(Counter)
    for sn in confirmed:
        for (date,value,discount),n in cache.get('included_coupons',{}).get(sn,{}).items():
            if sn in offsets.get(date,{}):
                applied[sn,date,value][discount]+=n
    for date in rejected:
        if date in days:
            days[date]['refundGap'] = True
            days[date]['gaps'].append('退款与退券金额待核')
    for r in records:
        if r['status'] != '退款成功':
            continue
        closed, amount, sn = r['day'], cents(r['cents']), r['sn']
        if not closed:
            pending += 1
            continue
        coupon = offsets.get(closed, {}).get(sn, 0)
        if sn in confirmed:
            matches=applied[sn,closed,amount]
            coupon=next((v for v,n in matches.items() if n>0),0)
            if coupon:matches[coupon]-=1
        if coupon:
            amount -= coupon
        accrued=(sn not in confirmed and not coupon and not r.get('conflict') and
                 cache.get('accrued_refunds',{}).get(r['ref'])==(sn,closed,amount))
        missing=(closed in closed_days and
                 (official.get(str(r['ref']))!=(sn,closed,r['cents']) or (sn not in confirmed and not accrued)))
        if (not accrued and not missing and sn and sn not in confirmed and amount is not None
                and amount>0 and not r.get('conflict')):
            live_cases[sn,amount].append(closed)
        if closed in days:
            d = days[closed]
            # A missing debit must not remove a valid claim from the daily
            # comparison. The debit amount remains unknown until fully linked.
            refund_claims[closed].append(r)
            if (closed in closed_days and official.get(str(r['ref']))!=(sn,closed,r['cents'])):
                conflicting_claims.add(closed)
            if missing or amount is None or not sn or r.get('conflict'):
                d['refundGap'] = True
            else:
                d['refund'] += amount
                if accrued:
                    if cache.get('receivable_as_of'):d['receivableAsOf']=cache['receivable_as_of']
                    d.setdefault('receivableRefunds',{})[r['ref']]=(sn,amount)
                d['refund_coupon'] += coupon
            d['refunds'] += 1

    from business_ledger import SALE_CONFLICT
    from cash_rules import classify
    for bid,(date, sn, amount, kind, detail, desc) in cache['bills'].items():
        if date not in days:continue  # Older postings still participate in refund matching above.
        d = days[date]
        rule=classify(sn,amount,kind,detail,desc,service=cache.get('service_decisions',{}).get(bid),
                      split_verified=bid in cache.get('split_expenses',()))
        leg=rule.leg
        if leg=='unknown':
            d['unclassified']=True
            issues=d.setdefault('cashIssues',{})
            issues[rule.code]=issues.get(rule.code,0)+1
        elif leg in ('cash','coupon'):
            received[sn] += amount
            booked[date][sn] += amount
            if leg=='coupon':vouchers[date] += amount
            d['cash'] += amount
        elif leg=='principal':
            # Never deduct a second time on the posting date.
            if sn in confirmed or sn in cache.get('settling_orders',()):continue
            if date in closed_days or not sn:
                d['refundGap'] = True
            else:
                live_debits[sn,-amount].append(date)
        elif leg=='fee':
            d['fee']-=amount
        elif leg in ('other','experience'):
            d['other']-=amount
            if leg=='experience':d['experience_fee']-=amount
            if rule.code=='subsidy_return':d['subsidy_return']-=amount
        elif leg=='subsidy':
            d['subsidy']+=amount
        elif leg=='appeal':
            d['appeal']+=amount
        elif leg=='ad_transfer':
            d['ad_transfer']=d.get('ad_transfer',0)-amount
        elif leg!='transfer':
            raise ValueError('未知资金核算项目')

    # Intraday evidence is provisional. Match in posting order, independently
    # of pagination order, and never spend a future case or reuse a prior one.
    for key,dates in live_debits.items():
        eligible=sorted(live_cases[key],reverse=True)
        for date in sorted(dates):
            if eligible and eligible[-1]<=date:eligible.pop()
            else:days[date]['refundGap']=True

    from cost_book import Rates
    costs = Rates.from_db(db,mid,isolate_conflicts=True)
    mapping = sku_mapping(db, mid)
    sales = {}
    for sn, (date, amount, gid, spec, qty) in cache['sales'].items():
        skus = mapping[str(gid), str(spec or '')]
        sku = next(iter(skus)) if len(skus) == 1 else None
        sales[sn] = date, amount, sku, qty, False
    # The export controls the sale day as well as the amount. A missing
    # official amount cannot fall back to a positive estimate.
    for sn, date, amount, sku, qty in db.execute(
            'select sn,day,income,sku,qty from p_sale where mid=? and day is not null', (mid,)):
        if date in days or sn in sales or sn in received:
            if sn in sales and sales[sn][4] and date in days:
                days[date]['gaps'].append('订单号重复')
                days[date]['omit']=True
            sales[sn] = date, amount, sku, qty, True
    # Group receipts on the day money arrived, independently of the sale-day
    # income below. Split payments and vouchers can share one order.
    for date, payments in booked.items():
        origins = {}
        for sn, amount in payments.items():
            sold = sales[sn][0] if sn and sn in sales else None
            origin = origins.setdefault(sold, dict(day=sold, orders=0, amount=0))
            origin['orders'] += int(bool(sn))
            origin['amount'] += amount
        days[date]['receipt_origins'] = list(origins.values())
    for sn, (date, amount, sku, qty, official) in sales.items():
        if date not in days:
            continue
        d = days[date]
        d['orders'] += 1
        if cents(amount) is None or not sn:
            d['unknown'] = True
        else:
            d['exact'] += int(official)
            d['income'] += amount
            if sn in received and received[sn] == amount:
                d['matched'] += 1
                d['matchedAmount'] += amount
        price,waived=costs.sale_cost(sn,sku,date,qty,amount,exempt,official=official)
        if waived and price==0:
            d.setdefault('exempt',{})[sn]=exempt[sn]
            continue
        if sn in pending_cost:
            d['fulfilmentGap']=True
            continue
        if price is None and costs.price_conflict(sn,sku,date,qty):
            d['priceConflict']=True
            continue
        if official and costs.bundle(sn,sku,date,qty):
            if price is not None:
                d['cost']+=price
            else:
                d['omit']=True
                d['missingCostOrders']+=1
                missing=costs.missing_items(sn,date)
                if not missing:
                    d['missingOrderTotals']=d.get('missingOrderTotals',0)+1
                else:d['skuGap']=True
                for item in missing:
                    if item['sku'] not in d['unpriced']:d['unpriced'].append(item['sku'])
            continue
        if not sku or price is None or type(qty) is not int or qty <= 0:
            d['omit'] = True
            if str(sku) in costs.money_skus:d['supplementGap']=True
            else:d['skuGap']=True
            if sku and price is None and type(qty) is int and qty>0:
                d['missingCostOrders']+=1
            if sku and price is None and sku not in d['unpriced']:
                d['unpriced'].append(sku)
        else:
            d['cost'] += price

    spend = promotion_amounts(cache, db, today)
    fees = dict(db.execute('select day,cents from p_fee where mid=?', (mid,)))
    disputed_fees = fee_conflicts(db,mid)
    daily = dict(db.execute('select state_date,payload from detail_daily where mall_id=?', (mid,))) if has_table(db, 'detail_daily') else {}
    partial = set()
    if has_table(db, 'detail_coverage'):
        from detail_store import report_released
        complete = {day for day,ts in db.execute("""select day,updated_at from detail_coverage
                    where mall_id=? and kind='daily' and status='complete' and row_count=1""",(mid,))
                    if report_released(day,ts)}
        partial = set(daily)-complete
    # Legacy v1 files published all three sources together. Once any day list
    # exists, the absence of an explicit day is a gap, even for a zero-row day.
    scopes = {key:set(cache.get(key, days)) for key in ('order_days', 'refund_days', 'bill_days')}
    # With a collection ledger, only closed statements can cover past days.
    # On older installations the live cache must at least postdate that day.
    snapshot_day=dt.datetime.fromisoformat(cache['stamp']).astimezone(TZ).date().isoformat() if cache.get('stamp') else ''
    for date, d in days.items():
        gaps = d['gaps']
        if date not in scopes['order_days']:
            gaps.append('订单尚未采全')
            d['unknown'] = True
        if date in cache.get('sale_conflicts',{}):
            gaps.append(SALE_CONFLICT)
            d['saleConflict']=True
            d['unknown']=True
            d['cost']=None
        if d['unknown']:
            d['income'] = None
            gaps.append('商家实收待核')
        if d['omit']:
            d['cost'] = None
            if d.get('missingOrderTotals'):gaps.append(ORDER_COST_GAP)
            if d.get('supplementGap'):gaps.append(SUPPLEMENT_COST_GAP)
            if d.get('skuGap'):gaps.append(SKU_COST_GAP)
        if d.get('priceConflict'):
            d['cost']=None
            gaps.append(PRICE_CONFLICT)
        if d.get('fulfilmentGap'):
            d['cost']=None
            gaps.append('发货前退款履约凭据待核')
        if date not in scopes['refund_days']:
            d['refundGap'] = True
            gaps.append('售后尚未采全')
        if date in cache.get('refund_application_gaps',()):
            d['refundGap']=True
            gaps.append('售后申请日未核，退款明细待核')
        if date in conflicting_claims:
            d['refundConflict']=True
            gaps.append('成功售后与退款记录不一致')
        if date in cache.get('refund_without_receipt',()):
            d['refundGap']=True
            gaps.append('退款成功，已采流水未见原单回款和退款本金扣账，实际承担待核')
        if date in cache.get('uncertain_refund_coupons',()) and date not in rejected:
            d['refundGap']=True
            gaps.append('退款与退券金额待核')
        if pending and date == today:
            d['refundGap'] = True
            gaps.append(f'{pending} 笔成功退款待确认完成日')
        if date in cache.get('unmatched_refunds',()):
            d['refundGap']=True
        if d['refundGap']:
            d['refund'] = None
            gaps.append('账单与售后待核')
        d['spend'] = spend.get(date)
        if date in cache.get('multi_days',()):
            d['income']=d['cost']=None
            gaps.append('多商品金额分摊待核')
        account=cache.get('account_days',{}).get(date)
        ad_gap=cache.get('ad_holds',{}).get(date)
        report_spend=cache.get('daily_ads',{}).get(date)
        if report_spend is not None:
            d['spend']=report_spend
            d['spend_source']='官方分天报表'
            if not account or not account['settled']:gaps.append('推广账户待核')
        if account and account['settled']:
            if account['unknown']:
                gaps.append('推广流水有待分类项目')
            elif d['spend'] is None:
                d['spend']=account['spend']
                d['spend_source']='推广账户'
            elif d['spend']!=account['spend']:
                gaps.append('账户与推广报表相差 ¥%.2f'%(abs(account['spend']-d['spend'])/100))
        if ad_gap:
            d['adEvidenceGap']=ad_gap
            d['spend']=None
            d.pop('spend_source',None)
            gaps.append(ad_gap)
        elif d['spend'] is None:
            gaps.append('推广消耗待补采')
        closed=(date in closed_days if 'closed_bill_days' in cache else date<snapshot_day)
        if date in cache.get('bill_conflicts',()):
            d['billConflict']=True
            gaps.append('增量与资金流水不一致')
        d['bill_ready'] = (date in scopes['bill_days'] and not d['unclassified'] and not d.get('billConflict')
                           and (closed or date==today==snapshot_day))
        d['receipt_coupon'] = vouchers[date] if d['bill_ready'] else None
        if not d['bill_ready']:
            d['receipt_origins'] = []
            d['other'] = d['fee'] = d['cash'] = d['appeal'] = None
            d['experience_fee']=d['subsidy']=d['subsidy_return']=None
            gaps.append('资金流水有待分类项目' if d['unclassified'] else '资金流水待补采')
        d['fee_source'] = 'bill' if d['bill_ready'] else None
        if date in disputed_fees:
            d['fee']=d['fee_source']=None
            gaps.append(FEE_CONFLICT)
        elif date in fees:
            d['fee'] = cents(fees[date], signed=True)
            d['fee_source'] = 'manual'
            if d['fee'] is None:
                gaps.append('平台净费用待核')
        d['paymentVerified']=False
        if date < today:
            trade=daily.get(date)
            raw=report(trade)
            proof=cache.get('trade_proof',{}).get(date)
            # An overlay cannot repair an explicitly foreign source snapshot.
            if not matches_mall(raw,mid):
                raw,trade={},None
            elif proof and proof['complete'] and matches_mall(proof['payload'],mid):
                raw=proof['payload']
                trade=json.dumps(raw)
                partial.discard(date)
            payment=cache.get('payment_proof',{}).get(date)
            if payment:
                d['paymentProof']=payment
                d['paymentVerified']=(date not in partial and raw.get('stateDate',date)==date
                                      and d['exact']==d['orders']
                                      and payment_matches(payment,count(raw.get('payOrdrCnt')),yuan(raw.get('payOrdrAmt')),
                                                          d['orders'],d['income'],date))
                if not d['paymentVerified']:gaps.append('支付与成交凭据待核')
            claims=refund_claims[date]
            missing_claims=not claims and (yuan(raw.get('sucRfOrdrAmt1d')) or count(raw.get('sucRfOrdrCnt1d')))
            if missing_claims:
                d['refundGap']=True
                d['refund']=None
                gaps.append('日报有退款，未见对应成功售后')
            detail=order_count=None
            if (date in scopes['refund_days'] and date not in conflicting_claims
                    and date not in cache.get('refund_application_gaps',())):
                order_count=len({r['sn'] for r in claims})
                if not missing_claims and date not in rejected and date not in cache.get('uncertain_refund_coupons',()):
                    detail=refund_detail(claims,sum(offsets.get(date,{}).values()))
            gaps.extend(report_gaps(trade, date, d['orders'], detail, order_count,
                                    payment_verified=d['paymentVerified']))
            if date in partial and '交易日报待补采' not in gaps:
                gaps.append('交易日报待补采')
        adjustment=care.get('adjustments',{}).get(date,{})
        d['care_gaps']=adjustment.get('gaps',[])
        gaps.extend(d['care_gaps'])
        d['recovery']=adjustment.get('recovery',0)
        d['extra']=adjustment.get('extra',0)
        d['other_gross']=d['other']
        if d['bill_ready']:
            # Explicit credits reduce charges on their actual posting date only.
            d['other']+=d['extra']-d['recovery']-d['appeal']-d['subsidy']
        d['before_cost'] = None
        d['profit'] = None
        if (all(cost_gap(g) for g in gaps)
                and None not in (d['income'], d['refund'], d['spend'], d['fee'], d['other'])):
            d['before_cost'] = d['income'] - d['refund'] - d['spend'] - d['fee'] - d['other']
            if not gaps:
                d['profit'] = d['before_cost'] - d['cost']
    return days


def financials(db,mid,directory,cache=None,proof=None):
    state=directory/'incremental-status.json'
    status=json.loads(state.read_text(encoding='utf8')) if state.exists() else {}
    if cache is None:cache=read_cache(directory,mid)
    if cache is not None and cache['mid'] != mid:
        raise ValueError('店铺缓存身份不符')
    from business_ledger import enrich
    augmented=enrich(cache,directory,mid,sales_db=db)
    conflicts=(augmented or {}).get('sale_conflicts',{})
    if 'sale_conflicts' not in (augmented or {}):
        # An old or missing collection database cannot substantiate a mixed cart.
        import order_bundles
        for sn,b in order_bundles.load(db,mid).items():
            conflicts.setdefault(b['day'],set()).add(sn)
        if augmented and conflicts:augmented=dict(augmented,sale_conflicts=conflicts)
    if augmented and proof:augmented=dict(augmented,trade_proof=proof)
    pending={sn for sn in (augmented or {}).get('pending_refund_orders',()) if sn}
    days=summarize(augmented,db,pending_orders=pending) if augmented else {}
    error=status.get('error','') if status.get('mid')==mid else ''
    if cache and not cache.get('stamp'):
        error='；'.join(filter(None,('增量快照采集时间无效，等待重新同步',error)))
    return dict(days=days,care=(augmented or {}).get('care',{}),stamp=cache['stamp'] if cache else '',
                billConflictDays=sorted((augmented or {}).get('bill_conflicts',())),
                saleConflicts={d:sorted(sn for sn in keys if sn) for d,keys in conflicts.items()},
                rejectedRefundDays=sorted((augmented or {}).get('rejected_refunds',{})),
                pendingRefundOrders=sorted(pending),
                error=error)
