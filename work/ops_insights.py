"""Read-only, one-shop product opportunities, test checkpoints and follow-up reviews."""
from collections import Counter, defaultdict
from contextlib import closing
import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re
import sqlite3
import unicodedata

from business_ledger import TZ
import competition
import decisions
import merchant_console
import peer_daily
import profit_store

DAY = dt.timedelta(days=1)
MILESTONES = (1, 3, 7, 14, 30)
SOLD_BASIS = '平台商品近30天销量（全规格）'
BASIS = '按商品成交日汇总实收，推广按消耗日汇总。推广费率为消耗除以实收，不代表归因收益。'
CATALOG_LIMIT, MATCH_LIMIT = 300, 60


def _day(value):
    try:
        if isinstance(value, dt.datetime):
            return (value.astimezone(TZ) if value.tzinfo else value).date()
        if type(value) is dt.date:
            return value
        if isinstance(value, str) and len(value) == 10:
            return dt.date.fromisoformat(value)
        stamp = dt.datetime.fromisoformat(value)
        return stamp.astimezone(TZ).date() if stamp.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def _number(n):
    return type(n) is int and n >= 0


def _round(value):
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _days(start, n):
    return [str(start+i*DAY) for i in range(n)]


def _conflicting_skus(path, mid, info, tables):
    """A shop income tie-out alone does not verify which SKU and quantity were sold."""
    dates = {d['day'] for d in info.get('days', []) if d.get('available', {}).get('dealEvidence')}
    if not dates:
        return set(), {}
    expected, conflicts = {}, set()
    for r in tables['items']['rows']:
        if r[0] not in dates:
            continue
        if r[1] in expected:
            conflicts.update((r[0], expected[r[1]][0]))
        expected[r[1]] = (r[0], str(r[2]), str(r[3]), r[6], r[10])
    sale_specs = {}
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        for sn, day, gid, sku, qty, income, title, spec in db.execute("""
                select sn,day,goods_id,sku,qty,income,goods,spec from p_sale
                where mid=? and day between ? and ?""", (mid, min(dates), max(dates))):
            if day in dates:
                # Display names can be replaced by the latest catalog title.
                # Preserve each sale's original facts for eligibility checks.
                sale_specs[sn] = (title, spec)
                original = expected.pop(sn, None)
                if not original or original != (day, str(gid), str(sku), qty, income):
                    conflicts.add(day)
                    if original:
                        conflicts.add(original[0])
    conflicts.update(item[0] for item in expected.values())
    return conflicts, sale_specs


def _read(folder, mid):
    """Use the dashboard's verified rows and dated SKU costs, not independent profit formulas."""
    gaps = []
    stock, info, tables = [], {}, {}
    path = folder/'pdd.db'
    if not path.is_file():
        return stock, info, tables, ['尚无店铺商品与订单快照']
    before = merchant_console.fingerprint(folder)
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        # Catalog and daily statements can arrive independently on a first sync.
        if any(profit_store.has_table(db, k) and db.execute(
                f'select 1 from {k} where mall_id>0 limit 1').fetchone()
               for k in ('detail_daily', 'sync_snapshot')):
            if profit_store.shop(db) != mid:
                raise ValueError('店铺目录与绑定身份不符')
    try:
        stock = decisions.stock_table(folder, mid)['rows']
    except sqlite3.Error:
        gaps.append('商品规格快照待更新')
    if (folder/'collection.db').is_file():
        try:
            info = merchant_console.fetch(folder, mid, '', 'summary')
            tables = merchant_console.fetch(folder, mid, '', 'items')
            conflicts, sale_specs = _conflicting_skus(path, mid, info, tables)
            tables = dict(tables, saleSpecs=sale_specs)
            conflicts.update(d['day'] for d in info['days'] if d.get('available',{}).get('dealConflict'))
            if conflicts:
                # Never mutate the console cache when narrowing eligibility for a product analysis.
                info = dict(info, days=[dict(d, available=dict(d['available'], dealEvidence=False))
                                       if d['day'] in conflicts else d for d in info['days']])
                gaps.append(f'{len(conflicts)} 天商品、规格、件数或实收未与成交订单逐单相符')
        except (OSError, sqlite3.Error, ValueError):
            info, tables = {}, {}
            gaps.append('订单与推广明细尚未完成核验')
    if before != merchant_console.fingerprint(folder):
        return [], {}, {}, ['店铺数据正在更新，请刷新后复核']
    if not info or not tables:
        gaps.append('缺少完整经营日报')
    return stock, info, tables, gaps


class _Facts:
    """Collapse each independently checked source once, then query complete periods only."""
    def __init__(self, info, tables, today):
        self.today = today
        days = {d['day']: d for d in info.get('days', []) if d['day'] < str(today)}
        self.sales, self.spend, self.flow = {}, {}, {}
        self.skus, self.titles = Counter(), {}
        self.nonphysical = set()
        supplements = set(tables.get('items', {}).get('supplements', ()))
        self.sale_specs = defaultdict(set)
        lines, campaigns = defaultdict(list), defaultdict(list)
        for r in tables.get('items', {}).get('rows', []):
            if r[0] in days:
                lines[r[0]].append(r)
                if r[1] in supplements:
                    self.nonphysical.add((str(r[2]),str(r[3])))
        for r in tables.get('adproducts', {}).get('rows', []):
            campaigns[r[0]].append(r)
        for day, d in days.items():
            av = d.get('available', {})
            rows = lines[day]
            # Distinct deal IDs, exact income and actual quantities. Reject estimates or unallocated rows.
            if (av.get('dealEvidence') and not d.get('incomeEstimated')
                    and d.get('detailOrders') == len(rows) == len({r[1] for r in rows})
                    and all(r[1] and r[2] and r[3] and _number(r[6]) and r[6] > 0 and
                            _number(r[10]) and r[12] != '成交估算' for r in rows)
                    and d.get('income') == sum(r[10] for r in rows)):
                grouped = defaultdict(list)
                for r in rows:
                    # Verify every receipt first. Price adjustments are money, not stock demand.
                    if r[1] in supplements:continue
                    gid, sku = str(r[2]), str(r[3])
                    self.skus[day, gid, sku] += r[6]
                    self.sale_specs[day, gid, sku].add(tables.get('saleSpecs', {}).get(r[1], (r[4], r[5])))
                    self.titles[gid, sku] = (r[4], r[5])
                    grouped[gid].append(r)
                datesafe = all(av.get(k) for k in ('refunds', 'bills', 'debits'))
                self.sales[day] = {gid: (len(rs), sum(r[6] for r in rs), sum(r[10] for r in rs),
                                        sum(r[19] for r in rs) if datesafe and all(
                                            len(r) > 19 and type(r[19]) is int for r in rs) else None)
                                   for gid, rs in grouped.items()}
            amounts = merchant_console.product_spend(d, campaigns[day])
            if amounts is not None:
                self.spend[day] = amounts
        for r in tables.get('traffic', {}).get('rows', []):
            day, gid = r[0], str(r[1])
            av = days.get(day, {}).get('available', {})
            if not av.get('traffic'):
                continue
            uv = r[2] if _number(r[2]) and _number(r[3]) and r[2]<=r[3] else None
            paid = r[4] if (len(r) >= 9 and _number(r[4]) and av.get('paymentProof')
                            and r[4] == r[7] and r[8] == 0) else None
            self.flow[day, gid] = (uv, paid) if (day, gid) not in self.flow else (None, None)
        # Most recent contiguous verified interval. Do not bridge missing dates.
        self.recent = []
        for n in range(1, 31):
            day = str(today-n*DAY)
            if day in self.sales:
                self.recent.append(day)
            elif self.recent:
                break

    def measure(self, gid, start, n):
        dates = _days(start, n)
        gaps = []
        def complete(values, label):
            known = [v for v in values if type(v) is int]
            if len(known) != n:
                gaps.append(f'{label}已核 {len(known)}/{n} 天')
                return None
            return sum(known)
        metrics = dict(orders=None, units=None, income=None, gross=None, profit=None, rateBps=None)
        rows = [self.sales[d].get(gid, (0, 0, 0, 0)) for d in dates if d in self.sales]
        if len(rows) == n:
            for i, k in enumerate(('orders', 'units', 'income')):
                metrics[k] = sum(r[i] for r in rows)
            metrics['gross'] = complete([r[3] for r in rows], '商品成本与售后')
        else:
            gaps.append(f'成交订单已核 {len(rows)}/{n} 天')
        metrics['spend'] = complete([self.spend[d][gid] for d in dates if d in self.spend], '商品推广消耗')
        flow = [self.flow.get((d, gid), (None, None)) for d in dates]
        metrics['uv'] = complete([r[0] for r in flow], '商品访客')
        metrics['paidUnits'] = complete([r[1] for r in flow], '支付日件数')
        if metrics['income'] and metrics['spend'] is not None:
            metrics['rateBps'] = _round(Decimal(metrics['spend'])*10000/metrics['income'])
        return dict(metrics, start=dates[0], through=dates[-1], gaps=gaps)

    def catalog(self, stock):
        rows = {}
        for checked, gid, sku, title, spec, state, units, unit, group, sold in stock:
            key = (str(gid), str(sku))
            if not gid or not sku or key in self.nonphysical:
                continue
            current = _day((checked or '')[:10])
            if current and current > self.today:
                continue
            def count(n):
                return int(n) if type(n) in (int, float) and 0 <= n < 2**53 and n == int(n) else None
            rows[key] = dict(goodsId=key[0], sku=key[1], title=title or key[0], spec=spec or '',
                             price=group if group is not None else unit,
                             priceBasis='拼团展示价' if group is not None else '单买展示价' if unit is not None else '售价待核',
                             checked=checked, state=state, stock=count(units), sold30=count(sold),
                             fresh=bool(current and self.today-current <= 7*DAY))
        for (gid, sku), (title, spec) in self.titles.items():
            rows.setdefault((gid, sku), dict(goodsId=gid, sku=sku, title=title or gid, spec=spec or '',
                            price=None, priceBasis='售价待核', checked=None, state='待核', stock=None,
                            sold30=None, fresh=False))
        for key, row in rows.items():
            # A reused SKU number does not transfer yesterday's orders to a
            # different pack. Keep raw history for listing and cohort totals.
            observed = {pair for d in self.recent for pair in self.sale_specs.get((d, *key), ())}
            consistent = all(_same_spec(row['title'], row['spec'], title, spec)
                             for title, spec in observed)
            row.update(sold30Basis=SOLD_BASIS, skuDays=len(self.recent), skuFrom=min(self.recent, default=None),
                       skuTo=max(self.recent, default=None), skuUnits=sum(self.skus[d, key[0], key[1]] for d in self.recent)
                       if self.recent and consistent else None, specConflict=not consistent)
        return sorted(rows.values(), key=lambda r: (r['state'] != '在售', not r['fresh'],
                      -(r['skuUnits'] or 0), -(r['sold30'] or 0), r['goodsId'], r['sku']))


def _evidence(m):
    facts = []
    if m['orders'] is not None:
        facts.append(f"成交 {m['orders']} 单、{m['units']} 件，实收 {decisions.cash(m['income'])}")
    if m['spend'] is not None:
        facts.append('推广消耗 '+decisions.cash(m['spend']))
    if m['rateBps'] is not None:
        facts.append(f"费率 {m['rateBps']/100:.2f}%")
    if m['uv'] is not None:
        facts.append(f"访客 {m['uv']} 人次")
    if m['paidUnits'] is not None:
        facts.append(f"按支付日 {m['paidUnits']} 件")
    return '，'.join(facts) or '尚无完整区间数据'


def _opportunities(facts, catalog):
    # Keep a representative of each listing ahead of long variant lists.
    first, remaining = {}, []
    for sku in catalog:
        if sku['goodsId'] not in first:
            first[sku['goodsId']] = sku
        else:
            remaining.append(sku)
    metrics, out = {}, []
    for sku in (list(first.values())+remaining)[:CATALOG_LIMIT]:
        gid = sku['goodsId']
        if gid not in metrics:
            metrics[gid] = facts.measure(gid, facts.today-7*DAY, 7)
        m = metrics[gid]
        gaps = list(m['gaps'])
        if sku['specConflict']:
            gaps.append('成交时的商品规格与当前目录不符或缺失，暂不按当前规格统计销量。')
        if not sku['fresh']:
            gaps.append('商品与库存快照缺失或超过 7 天')
        if not sku['fresh'] or sku['stock'] is None or sku['state'] == '待核':
            status, action = '库存待核', '更新商品、规格和可售数量后再安排测试。'
        elif sku['state'] != '在售' or not sku['stock']:
            status, action = '检查供货', '核实停卖意图、库存和配送范围，恢复可购前暂停新增投放。'
        elif m['gross'] is not None and m['gross'] < 0:
            status, action = '复核毛利', '商品已知毛利为负，先核实成本和售后扣账，不扩大流量。'
        elif m['uv'] and m['paidUnits'] == 0:
            status, action = '检查转化', '有访客但没有支付件数，固定流量入口，逐项核对可购规格、优惠门槛和配送。'
        elif not _number(sku['price']) or not sku['price']:
            status, action = '售价待核', '先确认规格的展示价与可用优惠，再设定预算。'
        elif m['orders'] is None or m['spend'] is None:
            status, action = '数据待核', '先复核商品成交明细与推广分配，暂不据此判断投入回报。'
        elif not m['orders']:
            status, action = '小样测试', '用一款可售规格测试首单，先设累计预算，首日复核曝光入口与支付。'
        elif m['gross'] is None:
            status, action = '成本待核', '补齐成交时点的规格成本与售后，再复核投放空间。'
        elif m['gross'] <= m['spend']:
            status, action = '控制投入', '商品已知毛利尚未覆盖同期推广消耗，先拆解退款和成本，再决定是否测试。'
        else:
            status, action = '候选规格', '保留原款作对照，只改变一个规格或包装条件，按同一入口复核成交和推广费率。'
        out.append(dict(sku, **{k:v for k,v in m.items() if k != 'gaps'}, gaps=gaps, status=status, action=action,
                        evidence='近 7 个已结自然日，商品全规格合计'+_evidence(m)+'。'))
    return out


ACTIONS = {
    1: '查商品是否可购、推广是否启动，记录首日访客与支付件数，先不改变多个条件。',
    3: '对比前三天的流量入口、支付和成交，只挑一个低效环节做下一轮测试。',
    7: '按完整一周复核成交件数和推广费率，核查成本和未分配费用后再决定是否加投。',
    14: '对照前后两周的售后与商品毛利，核查支付与成团是否跨日，复核库存和履约能力。',
    30: '复核整月实收、成本、推广与后续退款，记录保留、调整或停止，后续追踪同口径变化。',
}


def _review(facts, exp, start, n):
    m = facts.measure(exp['goodsId'], start, n)
    checkpoint = max(k for k in MILESTONES if k <= n)
    status, action = ('阶段复盘' if n == 30 else '继续观察'), ACTIONS[checkpoint]
    income, spend = m['income'], m['spend']
    m['afterAds'] = m['gross']-spend if None not in (m['gross'], spend) else None
    budget, limit = exp.get('budget'), exp.get('targetBps')
    if not _number(budget) or not _number(limit):
        m['gaps'].append('测试预算或目标推广费率待确认')
    if spend is not None and _number(budget) and spend > budget:
        status = '预算超限'
        action = '累计推广超出预算 '+decisions.cash(spend-budget)+'。先暂停追加预算，核对计划与商品分配。'
    elif spend and income == 0:
        status, action = '实收为零', '已发生推广消耗但同期实收为零，费率不适用。先核对支付与成团日期，暂缓追加预算。'
    elif income and spend is not None and _number(limit) and spend*10000 > limit*income:
        status = '费率超限'
        action = f'推广费率超过设定上限 {limit/100:.2f}%。先核对消耗计划和成交日差异，暂缓加投。'
    elif spend and spend == budget:
        status, action = '预算已用完', '预算已用完，复核累计消耗与实收后再决定是否续测。'
    elif m['gross'] is not None and m['gross'] < 0:
        status, action = '毛利待复核', '已知商品毛利为负，检查历史成本、售后和退券，暂缓加投。'
    elif spend and m['afterAds'] is not None and m['afterAds'] <= 0:
        status, action = '控制投入', '商品毛利扣除同期推广后没有结余。暂停加投，先复核售后、成交成本和推广归属。'
    elif m['gaps']:
        status, action = '待核', m['gaps'][0]+'，暂不确认测试达标。'+ACTIONS[checkpoint]
    elif not m['orders']:
        status = '尚无成交'
        action = ('先排查库存、优惠和配送条件。' if m['uv'] else '先核实在售状态和商品入口。')+'不把未成团支付当作已实现收入。'
    evidence = _evidence(m)+'。'
    if m['afterAds'] is not None:
        evidence += '商品毛利扣除同期推广后 '+decisions.cash(m['afterAds'])+'，未扣公共费用。'
    if n in (3, 7, 14, 30):
        width = n//2
        left, right = [facts.measure(exp['goodsId'], d, width) for d in (start, start+(n-width)*DAY)]
        if left['orders'] is not None and right['orders'] is not None:
            evidence += f"首尾各 {width} 天成交 {left['orders']} → {right['orders']} 单。"
        if left['rateBps'] is not None and right['rateBps'] is not None:
            evidence += f"对应推广费率 {left['rateBps']/100:.2f}% → {right['rateBps']/100:.2f}%。"
    return dict(m, day=n, due=str(start+n*DAY), status=status, action=action, evidence=evidence)


def _trial(facts, exp, known):
    start = _day(exp.get('start'))
    gid = str(exp.get('goodsId') or '')
    raw = (facts.today-start).days if start else -1
    n = max(0, min(raw, 30))
    stages = []
    for step in MILESTONES:
        if step <= n and gid in known:
            stages.append(_review(facts, dict(exp, goodsId=gid), start, step))
            continue
        state = '待核' if not start or gid not in known else '未到期'
        action = '核实本店商品与起始日期。' if state == '待核' else ACTIONS[step]
        stages.append(dict(day=step, due=str(start+step*DAY) if start else None,
                           status=state, action=action, evidence='尚无可复盘的完整区间。',
                           orders=None, units=None, income=None, gross=None, afterAds=None, profit=None, spend=None, uv=None,
                           paidUnits=None, rateBps=None, gaps=[action] if state == '待核' else []))
    stage = max((x for x in MILESTONES if x <= n), default=0)
    if n and gid in known:
        current = next((s for s in stages if s['day'] == n), None) or _review(facts, dict(exp, goodsId=gid), start, n)
    else:
        current = dict(stages[0])
        if current['status'] == '未到期':
            current['status'] = '未开始' if raw < 0 else '等待首日结束'
    fields = ('status','action','evidence','gaps','orders','units','income','gross','afterAds','profit','spend','uv','paidUnits','rateBps')
    return dict({k:exp.get(k) for k in ('id','title','start','budget','targetBps')},
                **{k:current[k] for k in fields}, goodsId=gid, stages=stages, stage=stage,
                elapsed=max(0,raw), nextDay=next((s['due'] for s in stages if s['day'] > n), None), basis=BASIS)


def _learning(facts, trials, feedback):
    """Only the latest decision per test counts. Compare equal closed windows without claiming lift."""
    lookup = {x['id']: x for x in trials}
    latest, seen, history = {}, set(), []
    for record in sorted(feedback, key=lambda r:str(r.get('checked') or ''), reverse=True):
        key, ref = record.get('id'), record.get('experimentId')
        day = _day(record.get('checked'))
        if (not key or key in seen or ref not in lookup or not day or day > facts.today
                or record.get('verdict') not in ('keep','adjust','stop')):
            continue
        seen.add(key)
        if ref in latest:
            history.append(dict(id=key, experimentId=ref, title=lookup[ref]['title'], verdict=record['verdict'],
                                checked=record['checked'], outcome='已有更新的复盘，这条记录不重复计入汇总。',
                                changeBps=None, latest=False))
        latest.setdefault(ref, record)
    rows, counts = [], Counter()
    improved = compared = 0
    for ref, record in latest.items():
        trial = lookup[ref]
        day = _day(record['checked'])
        counts[record['verdict']] += 1
        change = None
        if not trial['goodsId'] or not _day(trial['start']) or day-7*DAY < _day(trial['start']):
            outcome = '反馈前的测试期不足 7 天，不作前后比较。'
        elif day+8*DAY > facts.today:
            outcome = f'反馈后需满 7 个完整自然日，{day+8*DAY} 再复核。'
        else:
            before, after = [facts.measure(trial['goodsId'], start, 7) for start in (day-7*DAY, day+DAY)]
            if before['rateBps'] is None or after['rateBps'] is None:
                outcome = '反馈前后 7 日实收或推广待核，实收为零时费率不适用。'
            else:
                compared += 1
                change = after['rateBps']-before['rateBps']
                improved += int(change < 0 and after['income'] >= before['income'])
                outcome = (f"前后各 7 天，实收 {decisions.cash(before['income'])} → {decisions.cash(after['income'])}，"
                           f"费率 {before['rateBps']/100:.2f}% → {after['rateBps']/100:.2f}%。")
        rows.append(dict(id=record['id'], experimentId=ref, title=trial['title'], verdict=record['verdict'],
                         checked=record['checked'], outcome=outcome, changeBps=change, latest=True))
    rows = sorted(rows+history, key=lambda r:r['checked'], reverse=True)
    summary = (f'{len(latest)} 个测试按最近反馈去重，{compared} 个可比较。'
               f'其中 {improved} 个费率下降且实收未降。前后变化不能证明因果。' if compared else
               '反馈已保留，暂无完整的前后 7 天可比样本。' if latest else '尚无历史反馈，暂不判断策略效果。')
    action = ('优先复查费率下降且实收未降的商品，保持入口和规格一致后再小规模复测。' if improved else
              '先复核停止测试的预算与售后，再确定下次停止条件。' if counts['stop'] else
              '在到期测试中记录保留、调整或停止，7 个完整自然日后复核。')
    return dict(total=len(seen), reviewed=len(latest), keep=counts['keep'], adjust=counts['adjust'],
                stop=counts['stop'], compared=compared, improved=improved, summary=summary, action=action, rows=rows)


def _text(value):
    return ''.join(unicodedata.normalize('NFKC', str(value or '')).lower().split())


WEIGHT = re.compile(r'(?<![\d.])(\d{1,5}(?:\.\d{1,3})?)(公斤|千克|kg|斤|克|g)(?![a-wyz])')
PACK = r'(?:袋|包|瓶|盒|箱|罐|提|筒|组|卷|套|件|支|枝|朵|束|个|只|枚|份|块|片|入)'
COUNT = re.compile(r'(?<![\d.])(\d{1,4})(?:小|大|独立)?('+PACK+')')
SPLIT = re.compile(r'(?:分为|分成|分装|分|共计?|合计)(\d{1,4})[^\d]{0,4}?('+PACK+')')
MASS = {'公斤':1000, '千克':1000, 'kg':1000, '斤':500, '克':1, 'g':1}
QUALITY = ('优级','一级','二级','三级','特级','精制','优质级','头等')
FLOWERS = ('玫瑰','康乃馨','洋桔梗','百合','绣球','向日葵','菊花','郁金香')


def _size(measure):
    """Distinguish unit multiplication, a split total, and a repeated unit conversion."""
    if re.search(r'买\d+送|赠|随机|混装|任选|含包装|毛重|\d[-~至/]\d+(?:公斤|千克|kg|斤|克|g)', measure):
        return None, None, '', True
    weights = list(WEIGHT.finditer(measure))
    if (any(measure[w.end():].startswith('半') for w in weights)
            or '+' in measure and (len(weights)>1 or len(COUNT.findall(measure))>1)):
        return None, None, '', True
    # Do not quote a partial weight. Reject unsupported pack counts and
    # nested multiplications instead of silently using the first factor.
    if re.search(r'(?:[零〇一二两三四五六七八九十百千万半]|\d{5,}|\d+\.\d+)(?:小|大|独立)?'+PACK, measure):
        return None, None, '', True
    operators = re.findall(r'[×*]|(?:x|乘以?)(?=\d|[零〇一二两三四五六七八九十百千万半])', measure)
    if len(operators) > 1:
        return None, None, '', True
    split = list(SPLIT.finditer(measure))
    pieces = {(int(p[1]),p[2]) for p in [*COUNT.finditer(measure), *split]}
    if len(pieces) > 1:
        return None, None, '', True
    count, unit = next(iter(pieces), (None, ''))
    if not weights:
        return None, count, unit, count == 0 or bool(operators)
    remainder = SPLIT.sub('', WEIGHT.sub('净重', measure))
    if re.search(r'\d+(?:连|联|组合|整)?装|\d+(?:连|联)'+PACK, remainder):
        return None, count, unit, True
    if re.search(r'(?:分为|分成|分装|共计?|合计)[零〇一二两三四五六七八九十百千万半\d]', remainder):
        return None, count, unit, True
    per = re.search(r'(?:[每单]|(?:公斤|千克|kg|斤|克|g)装?/)(?:小|大|独立)?('+PACK+')',measure)
    if not per and count and count>1 and ('每' in measure or re.search(r'(公斤|千克|kg|斤|克|g)装?/',measure)):
        return None, count, unit, True
    if per and unit and (per[1]!=unit or len(weights)!=1):
        return None, count, unit, True
    totals, multipliers = set(), set()
    for w in weights:
        # PDD often inserts the product name between the weight and '*2袋'.
        times = (re.match(r'[^0-9+×*x]{0,18}[x×*](\d{1,4})(?![\d.])', measure[w.end():])
                 or re.search(r'(?<![\d.])(\d{1,4})'+PACK+r'?[x×*]$', measure[:w.start()]))
        factor = int(times[1]) if times else 1
        if times:
            multipliers.add(factor)
        totals.add(Decimal(w[1])*MASS[w[2]]*factor)
    if len(totals)!=1 or len(multipliers)>1 or (operators and not multipliers):
        return None, count, unit, True
    grams = next(iter(totals))
    if multipliers:
        n = next(iter(multipliers))
        if count is not None and count != n:
            return None, count, unit, True
        count = n
    elif count and count > 1:
        # “共10份” specifies only the number of portions. It does not
        # establish whether a preceding weight is per portion or a total.
        total = (any(s[0].startswith('分') for s in split)
                 or re.search(r'总净?重|(?:共计?|合计)(?=\d+(?:\.\d+)?(?:公斤|千克|kg|斤|克|g))',measure))
        if per and not total:
            grams *= count
        elif per or not total:
            return None, count, unit, True
    return grams, 1 if count is None else count, unit, grams <= 0 or count == 0


def _same_spec(title, spec, sold_title, sold_spec):
    """Accept equivalent weight units but preserve pack, grade and variant wording."""
    if not all(_text(v) for v in (title, spec, sold_title, sold_spec)):
        return False
    def canonical(value):
        return WEIGHT.sub(lambda m: format((Decimal(m[1])*MASS[m[2]]).normalize(), 'f')+'g',
                          _text(value))
    return (canonical(title) == canonical(sold_title) and canonical(spec) == canonical(sold_spec)
            and not _size(_text(spec))[3])


def _signature(title, spec):
    name, variant = _text(title), _text(spec)
    both = name+' '+variant
    family = next((k for k in competition.FAMILIES if competition.related(name, k)), '')
    if not family:
        base = re.sub(r'[^一-龥a-z]', '', WEIGHT.sub('', name))
        family = base if len(base) >= 3 else ''
    attrs = frozenset(word for word in (*QUALITY, '绵白糖','甘蔗','甜菜','云南','广西',*FLOWERS,
                      '红色','粉色','白色','紫色','橙色','黄色','蓝色','混色','红玫瑰','白玫瑰','粉玫瑰','单头','多头')
                      if word in both)
    measure = variant if WEIGHT.search(variant) or COUNT.search(variant) else name
    grams, count, unit, ambiguous = _size(measure)
    if family in ('白砂糖','红糖','冰糖','咖啡豆') and not grams:
        ambiguous = True
    variant_name = re.sub(r'[^一-龥a-z]', '', variant)
    tokens = {name[i:i+2] for i in range(len(name)-1)}
    return dict(family=family, attrs=attrs, grams=grams, count=count, unit=unit, variant=variant,
                title=tokens, exact=bool(variant_name and not ambiguous), ambiguous=ambiguous)


def _proximity(a, b):
    # Select context only. _match independently decides whether the prices are comparable.
    def ratio(x,y):
        return float(min(x,y)/max(x,y)) if x and y else 0
    def similarity(key):
        unique = a[key] | b[key]
        return len(a[key] & b[key])/len(unique) if unique else 1
    compatible = (not a['unit'] or not b['unit'] or a['unit']==b['unit'])
    return (ratio(a['grams'],b['grams']), ratio(a['count'],b['count']),
            compatible and a['attrs']==b['attrs'], bool(a['unit'] and a['unit']==b['unit']), similarity('attrs'),
            bool(a['exact'] and a['variant']==b['variant']), similarity('title'))


def _per_jin(price, sig):
    if price and sig['grams'] and not sig['ambiguous']:
        return _round(Decimal(price)*500/sig['grams'])
    return None


def _sample(raw, today):
    title = str(raw.get('title') or '').strip()[:180]
    if not title or raw.get('level') not in ('goods', 'sku'):
        return None
    checked = _day(raw.get('checked'))
    if checked and checked > today:
        return None
    def money(k):
        n = raw.get(k)
        return n if _number(n) and n > 0 else None
    result = {k:str(raw.get(k) or '')[:120] for k in ('sku','salesUnit','period','source','checked','level')}
    price, high = money('price'), money('priceMax')
    if raw.get('priceMax') is not None and (not high or not price or high < price):
        price = high = None
    wholesale = raw.get('channel') == 'wholesale'
    url = str(raw.get('url') or '')
    if not wholesale or not re.fullmatch(r'https://pifa\.pinduoduo\.com/goods/detail/\?gid=[1-9][0-9]{0,19}', url):
        url = ''
    sales = raw.get('sales')
    goods_sales = raw.get('goodsSales')
    if result['level'] == 'goods':
        if not wholesale and goods_sales is None:
            goods_sales = sales
        sales = None
    return dict(result, title=title, price=price, priceMax=high,
                sales=sales if not wholesale and _number(sales) else None,
                channel='wholesale' if wholesale else '', url=url,
                goodsSales=goods_sales if _number(goods_sales) else None,
                salesLower=raw.get('salesLower') is True and _number(goods_sales),
                heat=raw.get('heat'), fresh=bool(checked and today-checked <= 7*DAY))


def _match(own, a, sample, b):
    if not a['family'] or a['family'] != b['family']:
        return None
    family = a['family']
    level = sample['level']
    price = sample['price']
    single = sample['priceMax'] in (None, price)
    wholesale = sample['channel'] == 'wholesale'
    same_pack = (not a['ambiguous'] and not b['ambiguous'] and a['grams'] == b['grams']
                 and a['count'] == b['count'] and bool(a['grams'] or a['count'])
                 and (not a['unit'] or not b['unit'] or a['unit'] == b['unit']))
    if level != 'sku':
        reason = '商品级展示价或区间，未披露对应规格。热度不能换算为销量。'
    elif not sample['sku']:
        reason = '缺少明确的同行 SKU。'
    elif a['ambiguous'] or b['ambiguous']:
        reason = '净含量或包装数量未能确认。'
    elif a['attrs'] != b['attrs'] or (family == '鲜花' and not set(FLOWERS).intersection(a['attrs'])):
        reason = '品种、等级、产地或其他关键属性不一致或未披露。'
    elif a['grams'] != b['grams'] or a['count'] != b['count'] or (a['unit'] and b['unit'] and a['unit'] != b['unit']):
        reason = '净含量、件数或包装单位不一致。'
    elif not a['grams'] and not a['count'] and not (a['exact'] and a['variant'] == b['variant']):
        reason = '未核实净含量、件数或相同规格。'
    else:
        reason = ''
    spec_matched = not reason
    comparable = False
    if spec_matched:
        detail = f"{a['grams']:f} 克、{a['count']} 件" if a['grams'] else (
            f"{a['count']} {a['unit']}" if a['count'] else '规格文本一致')
        reason = f'{family}，{detail}。'
        if not own['fresh'] or not sample['fresh'] or not sample['source']:
            reason += '来源或采集时间不全，或快照已超过 7 天。'
        elif not price or not own['price'] or not single:
            reason += '缺少单一 SKU 售价，价格区间不能取最低价跟价。'
        elif not wholesale:
            comparable = True
            reason += '仅比较展示价，优惠、运费与实际成交条件待核。'
    near_weight = level=='sku' and not spec_matched and _proximity(a,b)[0] >= 0.8
    if level=='sku' and not spec_matched and a['grams'] and b['grams'] and not (a['ambiguous'] or b['ambiguous']):
        def description(sig):
            return f"{sig['grams']:f} 克（{sig['count']}{sig['unit'] or '件'}）"
        reason = f"本店合计 {description(a)}，样本合计 {description(b)}。"+reason+'不能直接比价。'
    if wholesale:
        reason += '批发价仅供采购参考，不能当零售价。已售件数覆盖整款商品，不能归给此规格。'
    match = ('相近批发规格' if wholesale and spec_matched else '相近 SKU' if comparable else
             '同类商品' if level == 'goods' else '仅重量相近' if near_weight else '规格待核')
    keys = ('goodsId','title','sku','spec','price','priceBasis','sold30','sold30Basis','skuUnits','skuDays','skuFrom','skuTo')
    return dict({k:own[k] for k in keys}, ownChecked=own['checked'], perJin=_per_jin(own['price'], a),
                peerTitle=sample['title'], peerSku=sample['sku'], peerPrice=price, peerPriceMax=sample['priceMax'],
                peerPerJin=_per_jin(price, b) if level == 'sku' and single and sample['sku'] else None,
                peerSales=sample['sales'], salesUnit=sample['salesUnit'], period=sample['period'],
                source=sample['source'], checked=sample['checked'], level=level, heat=sample['heat'],
                channel=sample['channel'], goodsSales=sample['goodsSales'], salesLower=sample['salesLower'],
                url=sample['url'], specMatched=spec_matched, samePack=same_pack, match=match,
                peerPriceBasis=('批发' if wholesale else '')+('SKU' if level=='sku' else '商品')+
                               ('展示价' if single else '价格区间'),
                reason=reason, comparable=comparable)


def _market(folder, mid, today, catalog, peers):
    gaps = []
    start, end = today-7*DAY, today-DAY
    try:
        rows = peer_daily.read(folder, mid, str(start), str(end))['rows']
    except (sqlite3.Error, ValueError, OSError):
        rows = []
    ratios = [r for r in rows if r['metric']=='cfmUvRto' and r['own'] is not None and r['mean'] is not None]
    peer = dict(day=max((r['day'] for r in rows), default=None),
                checked=max((r['checked'] for r in rows if r['checked']), default=None),
                comparableDays=len(ratios), selectedDays=7, rows=rows,
                belowDays=sum(r['own'] < r['mean'] for r in ratios))
    if not ratios:
        gaps.append('近 7 日缺少同层成交转化可比数据')
    try:
        data = competition.read(folder, mid, str(start), str(today))
    except (sqlite3.Error, ValueError, OSError):
        data = {}
    if not data or (data.get('day') or '') > str(today):
        data = dict(day=None, checked=None, rows=[], keyword='', state='missing')
    data = dict(data, outsidePeriod=bool(data['day'] and data['day']<str(start)),
                relatedCount=sum(bool(x.get('related')) for x in data['rows']))
    if data['state'] != 'ok' or data['outsidePeriod']:
        gaps.append('机会商品暂无近期有效快照')
    samples = []
    for raw in list(peers or [])[:200]:
        if isinstance(raw, dict) and (str(raw.get('mid', mid)) == str(mid)):
            sample = _sample(raw, today)
            if sample:
                samples.append(sample)
    for r in data['rows']:
        if not r.get('related'):
            continue
        sample = _sample(dict(title=r['title'], price=r['cents'], heat=r['heat'], level='goods',
                               source='拼多多机会商品', checked=data['checked']), today)
        if sample:
            samples.append(sample)
    by_family = defaultdict(list)
    for own in catalog:
        sig = _signature(own['title'], own['spec'])
        if sig['family']:
            by_family[sig['family']].append((own, sig))
    matches = []
    # Keep the closest eligible listing for each sample, never rank a price range by its floor.
    for sample in samples:
        sig = _signature(sample['title'], sample['sku'])
        choices = by_family.get(sig['family'], ())
        if choices:
            own, own_sig = max(choices, key=lambda candidate:_proximity(candidate[1],sig))
            matches.append(_match(own, own_sig, sample, sig))
    matches.sort(key=lambda r:(not r['comparable'],not r['specMatched'],r['level']!='sku'))
    if not any(r['comparable'] for r in matches):
        gaps.append('暂无可直接比价的相近 SKU，商品展示价不能替代规格售价')
    if not any(r['comparable'] and r['peerSales'] is not None and r['salesUnit'] and r['period'] for r in matches):
        gaps.append('缺少明确统计期和单位的相近 SKU 销量，热度不作销量')
    if any(r['channel'] == 'wholesale' and r['goodsSales'] is not None for r in samples):
        gaps.append('批发已售件数覆盖全商品，同一商品的多条规格不能合计销量')
    if len(matches)>MATCH_LIMIT:
        gaps.append(f'共 {len(matches)} 条匹配，仅列出前 {MATCH_LIMIT} 条，优先展示相近规格')
    return dict(peer=peer, competition=data, matches=matches[:MATCH_LIMIT], matchTotal=len(matches),
                samples=samples, gaps=gaps)


def analyze(folder, mid, experiments, feedback, today=None, peers=None):
    """One authorized store. Money in fen. Feedback and peer rows must already belong to this shop."""
    if type(mid) is not int or mid <= 0:
        raise ValueError('需要已核实的店铺')
    today = _day(today) if today is not None else dt.datetime.now(TZ).date()
    if not today:
        raise ValueError('经营日期无效')
    folder = Path(folder)
    stock, info, tables, gaps = _read(folder, mid)
    facts = _Facts(info, tables, today)
    catalog = facts.catalog(stock)
    if len(catalog)>CATALOG_LIMIT:
        gaps.append(f'共 {len(catalog)} 个规格，优先展示 {CATALOG_LIMIT} 个，先覆盖不同商品')
    known = {r['goodsId'] for r in catalog}
    trials = [_trial(facts, e, known) for e in experiments if str(e.get('mid', mid)) == str(mid)]
    return dict(asOf=str(today), gaps=gaps, catalogTotal=len(catalog), opportunities=_opportunities(facts, catalog),
                market=_market(folder, mid, today, catalog, peers), trials=trials,
                learning=_learning(facts, trials, [r for r in feedback if str(r.get('mid',mid))==str(mid)]),
                basis=BASIS)
