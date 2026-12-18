"""One-store, retrospective SKU allocation checks. Actual product totals are supplied, never forecast."""
from collections import Counter, defaultdict
import datetime as dt
from fractions import Fraction
from pathlib import Path

import ops_insights as ops
from business_ledger import TZ

DAY = dt.timedelta(days=1)
HISTORY = '用前 14 个已核日的成交件数份额分配随后 7 天已知商品总件数。连续不足 21 天的区间单列 7+7 天。'
REVIEW = '用同期已核评价条数占比分配已知商品总件数，与同一期间的真实成交件数分布对照。'
ERROR = 'WAPE 为各规格绝对误差之和除以实际总件数。MAE 为绝对误差之和除以规格与窗口的组合数。'
BASE = '仅在样本期出现的规格间等分同一商品总件数。样本中未见的规格分配 0 件。'
LIMIT = 100


def _calendar(today):
    if today is None:
        return dt.datetime.now(TZ).date()
    local = ops._day(today)
    if not local:
        raise ValueError('核验日期无效')
    return local


def _number(x):
    return x.numerator if x.denominator == 1 else float(x)


def _runs(dates):
    result = []
    for day in sorted(dates):
        if not result or ops._day(day)-ops._day(result[-1][-1]) != DAY:
            result.append([])
        result[-1].append(day)
    return result


class _Orders:
    """Use no present-day catalog, inventory, popularity or price in a historical roster."""
    def __init__(self, folder, mid, today):
        if type(mid) is not int or mid <= 0:
            raise ValueError('请核实店铺')
        self.today, self.mid = today, mid
        _, info, tables, gaps = ops._read(Path(folder), mid)
        self.gaps = list(gaps)
        facts = ops._Facts(info, tables, today)
        self.sales = {day: defaultdict(Counter) for day in facts.sales}
        self.names, self.orders = defaultdict(dict), Counter()
        supplements = set(tables.get('items', {}).get('supplements', ()))
        for (day,gid,sku), qty in facts.skus.items():
            if day in self.sales:
                self.sales[day][gid][sku] += qty
        for row in tables.get('items', {}).get('rows', []):
            if row[0] in self.sales and row[1] not in supplements:
                self.orders[row[0],str(row[2]),str(row[3])] += 1
                self.names[row[0]][str(row[2]),str(row[3])] = (
                    str(row[4] or row[2])[:180], str(row[5] or row[3])[:120])
        self.runs = _runs(self.sales)

    def units(self, days):
        counts = defaultdict(Counter)
        for day in days:
            for gid, quantities in self.sales[day].items():
                counts[gid].update(quantities)
        return dict(counts)

    def describe(self, days, gid, sku):
        for day in reversed(days):
            if (gid,sku) in self.names.get(day, {}):
                return self.names[day][gid,sku]
        return gid, sku

    def coverage(self):
        dates = sorted(self.sales)
        ranges = []
        for block in self.runs:
            volume = sum(sum(c.values()) for d in block for c in self.sales[d].values())
            ranges.append({'from':block[0], 'to':block[-1], 'days':len(block), 'units':volume})
        totals = self.units(dates)
        return dict(first=min(dates, default=None), last=max(dates, default=None), days=len(dates),
                    units=sum(r['units'] for r in ranges), ranges=ranges, goodsCount=len(totals),
                    skuCount=sum(len(c) for c in totals.values()),
                    spanGaps=(ops._day(dates[-1])-ops._day(dates[0])).days+1-len(dates) if dates else None)


def _metrics(rows):
    units = sum(r['actual'] for r in rows)
    error = sum((r['absoluteError'] for r in rows), Fraction(0))
    even = sum((r['baselineAbsoluteError'] for r in rows), Fraction(0))
    return dict(goodsCount=len({r['goodsId'] for r in rows}),
                productWindows=len({(r['goodsId'],r['from'],r['to']) for r in rows}),
                skuCount=len(rows), distinctSkus=len({(r['goodsId'],r['sku']) for r in rows}),
                units=units, absoluteError=_number(error) if rows else None, baselineAbsoluteError=_number(even) if rows else None,
                wape=float(error/units) if units else None,
                mae=float(error/len(rows)) if rows else None,
                baselineWape=float(even/units) if units else None,
                baselineMae=float(even/len(rows)) if rows else None,
                newSkuCount=sum(r['newSku'] for r in rows),
                newSkuUnits=sum(r['actual'] for r in rows if r['newSku']),
                zeroActualCount=sum(r['actual']==0 for r in rows),
                reviewCount=sum(r['reviewCount'] or 0 for r in rows))


def _score(orders, train, held, weights, *, review=False, goods=None):
    # Freeze all candidate IDs and denominators BEFORE looking up actual quantities.
    # Never condition the roster or the equal-share baseline on which variants subsequently sold.
    roster = {}
    for gid, parts in weights.items():
        denominator = sum(parts.values())
        if denominator:
            roster[gid] = {k:Fraction(v,denominator) for k,v in parts.items()}
    actual = orders.units(held)
    if goods is not None:
        actual = {gid:actual[gid] for gid in goods if gid in actual}
    rows, changed, single = [], [], []
    for gid, shares in sorted(roster.items()):
        parts, sales = weights[gid], actual.get(gid, {})
        volume = sum(sales.values())
        scored = []
        for sku in sorted(set(parts) | set(sales)):
            seen = sku in parts
            qty = sales.get(sku, 0)
            assigned = volume*shares.get(sku, Fraction(0))
            uniform = Fraction(volume,len(parts)) if seen else Fraction(0)
            # Names are display-only. New variants enter scoring with zero weight in both methods.
            title, spec = orders.describe(train if seen and not review else held, gid, sku)
            scored.append({'goodsId':gid, 'sku':sku, 'title':title, 'spec':spec, 'from':held[0], 'to':held[-1],
                         'trainDays':len(train), 'trainUnits':None if review else parts.get(sku,0),
                         'reviewCount':parts.get(sku,0) if review else None, 'newSku':not seen,
                         'actual':qty, 'productUnits':volume, 'allocated':assigned, 'baseline':uniform,
                         'absoluteError':abs(assigned-qty), 'baselineAbsoluteError':abs(uniform-qty)})
        # Scoring strata are assigned after freezing and allocating the shares.
        # A multi-SKU product with only one reviewed variant stays in the review error.
        if (len(sales) if review else len(parts)) >= 2:
            rows.extend(scored)
        else:
            single.append(gid)
            if not review and len(sales)>1:
                changed.extend(scored)
    metrics = _metrics(rows)
    window = {
        'from':held[0], 'to':held[-1], 'trainDays':len(train), 'trainFrom':train[0] if train else None,
        'trainTo':train[-1] if train else None, 'days':len(held),
        'heldUnits':sum(sum(c.values()) for c in actual.values()),
        'singleUnits':sum(sum(actual.get(g,{}).values()) for g in single),
        'singleGoods':len(single), 'coldUnits':sum(sum(c.values()) for g,c in actual.items() if g not in weights),
        'coldGoods':len(actual.keys()-weights.keys()), **metrics, 'extrapolatable':False,
        'uncertainty':('没有多规格成交件数，WAPE 不适用。' if not metrics['units'] else
                       '仅反映同期已采评价的构成，存在评价延迟和自选择偏差。' if review else
                       '仅用 7 天历史，易受短期活动和缺货影响。' if len(train)==7 else
                       '仅适用于本店本期已知整款总件数，不外推。')}
    return rows, window, changed


def _public(row):
    return {k:_number(v) if isinstance(v,Fraction) else v for k,v in row.items()}


def _report(rows, windows, gaps, *, review=False):
    metrics = _metrics(rows)
    valid = [w['wape'] for w in windows if w['wape'] is not None]
    if not metrics['units']:
        gaps.append('多规格样本无可评分的成交件数，不能据此判断准确度。')
    if any(w['singleGoods'] for w in windows):
        gaps.append('仅出现一个规格的商品单列，未计入多规格误差。')
    if metrics['newSkuCount']:
        gaps.append(f"样本未见的规格在对照期成交 {metrics['newSkuUnits']} 件，以零分配纳入误差。")
    if any(w['coldGoods'] for w in windows):
        gaps.append('样本期整款未出现的商品单列，未将其规格加入分配名单。')
    if len(rows)>LIMIT:
        gaps.append(f'共 {len(rows)} 个规格与窗口组合，明细展示绝对误差最大的 {LIMIT} 条。')
    uncertainty = ('评价延迟可能跨期，且一条评价可能对应多件，不能代表全部购买。' if review else
                   '只用已核历史件数，不使用当前在售清单。历史回补可能修订结果。')
    if len(valid)>1:
        uncertainty += f'各有效窗口 WAPE 在 {min(valid):.1%} 至 {max(valid):.1%} 之间。'
    else:
        uncertainty += '有效对照窗口不足两个，无法判断稳定性。'
    uncertainty += '不外推至其他店铺、商品或未来销量。'
    detail = sorted(rows,key=lambda r:-r['absoluteError'])[:LIMIT]
    groups = []
    if not review:
        for days in (14,7):
            relevant = [w for w in windows if w['trainDays']==days]
            if relevant:
                groups.append(dict(trainDays=days, windowCount=len(relevant),
                                   **_metrics([r for r in rows if r['trainDays']==days])))
    return dict(metrics, status='可复盘' if metrics['units'] else '无可核评价' if review else '样本不足',
                method=REVIEW if review else HISTORY, baselineMethod=BASE, errorBasis=ERROR, groups=groups,
                windows=windows, windowCount=len(windows), scoredWindows=len(valid),
                rows=[_public(r) for r in detail], gaps=gaps, extrapolatable=False, uncertainty=uncertainty)


def _history(orders, coverage):
    rows, windows, gaps, transitions = [], [], [], []
    for block in reversed(orders.runs):
        # Choose the calendar solely by consecutive verified days, never sales size or score.
        # Use 7+7 only in a block too short for even one 14+7 window.
        train_days = 14 if len(block)>=21 else 7
        for end in range(len(block), train_days+6, -7):
            train = block[end-7-train_days:end-7]
            held = block[end-7:end]
            scored, window, changed = _score(orders, train, held, orders.units(train))
            transitions.extend(changed)
            rows.extend(scored)
            windows.append(window)
    if not windows:
        gaps.append('至少需要 14 个连续已核日，不能跨缺失日期拼接。')
    if len(orders.runs)>1:
        gaps.append('已跳过缺数断点，各段分别取完整窗口。')
    if any(w['trainDays']==7 for w in windows):
        gaps.append('部分时段不足 21 天，使用前 7 日与后 7 日单独核对。')
    coverage.update(heldDays=7*len(windows), heldUnits=sum(w['heldUnits'] for w in windows),
                    scoredUnits=sum(w['units'] for w in windows),
                    singleUnits=sum(w['singleUnits'] for w in windows), coldUnits=sum(w['coldUnits'] for w in windows))
    extra = _metrics(transitions)
    if transitions:
        gaps.append(f"训练仅一款规格、后续多规格的 {extra['productWindows']} 个商品窗口另核，WAPE {extra['wape']:.1%}。")
    report = _report(rows,windows,gaps)
    report['singleToMulti'] = extra
    return report, rows


def _valid_date(day):
    return isinstance(day,str) and len(day)==10 and ops._day(day) is not None and str(ops._day(day))==day


def _reviews(orders, snapshot, *, accepted=None):
    """Evaluate deduplicated transaction-linked observations, never buyer text or order numbers."""
    rows, windows, gaps = [], [], []
    meta = dict(state='missing', checked=None, start=None, end=None, seen=0, matched=0, total=None,
                unique=None, matchedRatio=None, eligibleOrders=0, singleReviewProductWindows=0,
                uncoveredReviewUnits=0, reviewCoverage=None, validReviews=0)

    def result():
        report = _report(rows, windows, gaps, review=True)
        if meta['eligibleOrders']:
            meta['reviewCoverage'] = report['reviewCount']/meta['eligibleOrders']
        meta['uncoveredReviewUnits'] = report['newSkuUnits']
        report.update(meta)
        return report

    if not isinstance(snapshot,dict) or snapshot.get('state') not in ('ok','partial'):
        if isinstance(snapshot,dict) and snapshot.get('state')=='unavailable':
            meta['state']='unavailable'
        gaps.append('没有本店近期可核实的订单关联评价，不能以热度或历史销量份额替代。')
        return result()
    checked = ops.competition._local_stamp(snapshot.get('checked'))
    start, end = snapshot.get('start'), snapshot.get('end')
    seen, matched = snapshot.get('seen'), snapshot.get('matched')
    total, unique = snapshot.get('total'), snapshot.get('unique')
    entries = snapshot.get('rows')
    meta['state']='unavailable'
    if (not checked or not 0 <= (orders.today-ops._day(checked)).days <= 7
            or not _valid_date(start) or not _valid_date(end) or not start<=end<=checked[:10]
            or not ops._number(seen) or not ops._number(matched) or not 0<matched<=seen
            or (total is not None and (not ops._number(total) or total<seen))
            or (unique is not None and (not ops._number(unique) or not matched<=unique<=seen))
            or not isinstance(entries,list)):
        gaps.append('评价快照过期、日期或样本总数待核。')
        return result()
    observed = Counter()
    for r in entries:
        if (not isinstance(r,dict) or type(r.get('mid')) is not int or r['mid']!=orders.mid
                or not _valid_date(r.get('day')) or not _valid_date(r.get('reviewDay'))
                or not start<=r['reviewDay']<=end or r['day']>r['reviewDay'] or r['day']>=checked[:10]
                or not all(isinstance(r.get(k),str) and r[k].strip() for k in ('goodsId','sku'))
                or not ops._number(r.get('count')) or r['count']==0):
            gaps.append('评价的店铺、商品、规格或日期不一致，请重新采集。')
            return result()
        observed[r['day'], r['goodsId'], r['sku']] += r['count']
    if matched != sum(observed.values()) or any(n>orders.orders[k] for k,n in observed.items() if k[0] in orders.sales):
        gaps.append('评价与逐日商品规格的可核订单数冲突，不使用本批记录。')
        return result()
    meta.update(state=snapshot['state'], checked=checked, start=start, end=end, seen=seen, matched=matched,
                unique=unique, total=total, matchedRatio=matched/seen)
    if snapshot['state']=='partial' or matched<seen or (total is not None and total>seen):
        meta['state']='partial'
        gaps.append(f'限页、去重或订单匹配限制，已读取 {seen} 条，仅 {matched} 条关联到成交订单。')
    else:
        gaps.append('仅覆盖平台本次返回的评价页，未评价订单不能作为零销量。')
    by_day = defaultdict(list)
    for (day,gid,sku), count in observed.items():
        if day in orders.sales:
            by_day[day].append((gid,sku,count))
            meta['validReviews'] += count
    if accepted is not None:
        accepted.update(by_day)
    if meta['validReviews']<matched:
        gaps.append(f"其中 {matched-meta['validReviews']} 条评价的成交日未完整核实，不纳入评分。")
    for block in reversed(orders.runs):
        days = [d for d in block if d in by_day]
        if not days:
            continue
        # Use all days between the observed deal dates, including days with no review.
        held = [d for d in block if days[0]<=d<=days[-1]]
        weights = defaultdict(Counter)
        for day in days:
            for gid,sku,n in by_day[day]:
                weights[gid][sku] += n
        scored, window, _ = _score(orders, [], held, weights, review=True, goods=set(weights))
        eligible = {r['goodsId'] for r in scored}
        meta['singleReviewProductWindows'] += sum(len(weights[gid])==1 for gid in eligible)
        meta['eligibleOrders'] += sum(orders.orders[d,r['goodsId'],r['sku']] for d in held for r in scored)
        rows.extend(scored)
        windows.append(window)
    if meta['singleReviewProductWindows']:
        gaps.append(f"已保留 {meta['singleReviewProductWindows']} 个只有一种规格获评的多规格商品窗口，未获评规格以零分配计误差。")
    gaps.append('按被评价订单的成交日期区间事后核对。评价延迟、选取偏差和购买件数差异会影响结果，仅作探索，不用于推算同行销量。')
    return result()


def _head_to_head(orders, history_rows, by_day):
    """Post-hoc overlap only. Never refit historical allocations or use truncated display rows."""
    weeks = defaultdict(list)
    for row in history_rows:
        weeks[row['from'],row['to']].append(row)
    past, observed = [], []
    for (start,end), rows in weeks.items():
        held = sorted(day for day in orders.sales if start<=day<=end)
        # History rows already require at least two variants in the training window.
        candidates = {r['goodsId'] for r in rows}
        weights = defaultdict(Counter)
        for day in held:
            for gid,sku,count in by_day.get(day,()):
                if gid in candidates:
                    weights[gid][sku] += count
        if not weights:
            continue
        # Count a whole holdout week even if one variant received just one review.
        # Review scoring requires multiple variants actually sold in that week.
        scored, _, _ = _score(orders, [], held, weights, review=True, goods=set(weights))
        eligible = {r['goodsId'] for r in scored}
        past.extend(r for r in rows if r['goodsId'] in eligible)
        observed.extend(scored)
    base, sample = _metrics(past), _metrics(observed)
    return dict(units=base['units'], goodsCount=base['goodsCount'], productWindows=base['productWindows'],
                historyWape=base['wape'], reviewWape=sample['wape'], baselineWape=base['baselineWape'],
                reviewCount=sample['reviewCount'])


def validate_reviews(folder, mid, reviews, today=None):
    """Standalone review comparison using the same verified deal-day truth as validate()."""
    return _reviews(_Orders(folder,mid,_calendar(today)), reviews)


def validate(folder, mid, reviews=None, today=None):
    """Separate a chronological holdout from a same-period review composition check."""
    local = _calendar(today)
    orders = _Orders(folder, mid, local)
    coverage = orders.coverage()
    history, history_rows = _history(orders, coverage)
    accepted = {}
    review_report = _reviews(orders, reviews, accepted=accepted)
    return dict(asOf=str(local), coverage=coverage, history=history, reviews=review_report,
                headToHead=_head_to_head(orders, history_rows, accepted), gaps=orders.gaps)
