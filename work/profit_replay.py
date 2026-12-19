"""A second, read-only journal for the workbench's closed-day release decision.

Use the collection-side order lines, approved case links and signed postings.
Share evidence eligibility (including cart and split proofs), never the main
engine's daily totals, cost resolver, cost exemptions or profit calculation.
This journal can veto publication, never grant coverage or repair a book.
"""
from collections import Counter, defaultdict
import json

import aftercare
import cash_rules
from cost_book import read_version
import order_bundles
import return_rules
import service_expenses


def _nonnegative(value):
    return type(value) is int and value >= 0


def _details(db, mid, tables, table, keys):
    if table not in tables:
        return {}
    decode = read_version if table == 'p_cost_detail' else json.loads
    return {tuple(key): decode(body) for *key, body in db.execute(
        f"select {keys},body from mainshop.{table} where mid=?", (mid,))}


class CostEvidence:
    """Resolve components from their effective versions, independently of Rates."""
    def __init__(self, db, mid, tables):
        rates = _details(db, mid, tables, 'p_cost_detail', 'sku,since')
        self.orders = _details(db, mid, tables, 'p_cost_order', 'sn')
        self.policies = _details(db, mid, tables, 'p_cost_policy', 'kind,subject,since')
        self.rates = defaultdict(dict)
        for sku, since, base in db.execute('select sku,since,cents from mainshop.p_cost where mid=?', (mid,)):
            self.rates[sku][since] = rates.get((sku, since), dict(unit=base, fixed=0))
        # The current projection must agree with the last applicable change,
        # including undo. Older unversioned rates still use their stored price.
        if 'p_cost_log' in tables:
            latest = {}
            for body, in db.execute('select changes from mainshop.p_cost_log where mid=? order by seq', (mid,)):
                for key, _, new in json.loads(body):
                    latest[tuple(key)] = new
            for key, new in latest.items():
                if len(key) == 2:
                    sku, since = key
                    if self.rates[sku].get(since) != new:
                        self.rates[sku][since] = None
                else:
                    group = self.orders if len(key) == 1 else self.policies
                    if group.get(key) != new:
                        group[key] = None

    def _rate(self, sku, day):
        versions = self.rates.get(sku, {})
        return versions.get(max((d for d in versions if d <= day), default=None))

    def _components(self, items, day):
        since = max((d for kind, subject, d in self.policies
                     if kind == 'bundleFees' and subject == 'shop' and d <= day), default=None)
        rule = self.policies.get(('bundleFees', 'shop', since), {'mode': 'strict'})
        if not rule and len(items) > 1:
            return None
        total = 0
        charges = defaultdict(set)
        for item in items:
            qty = item['qty']
            rate = self._rate(item['sku'], day)
            if not rate or rate.get('charge') or not _nonnegative(qty) or qty == 0:
                return None
            if 'parts' not in rate:
                if not _nonnegative(rate.get('unit')) or rate.get('fixed') != 0:
                    return None
                total += qty * rate['unit']
                continue
            parts, once = rate['parts'], rate.get('once')
            if (not isinstance(parts, dict) or not isinstance(once, list)
                    or not _nonnegative(rate.get('fixed')) or not _nonnegative(rate.get('unit'))
                    or not all(k in ('pack', 'freight') for k in once)):
                return None
            fixed = set(once)
            if (set(parts) != {'purchase', 'pack', 'freight', 'labor', 'other'}
                    or len(fixed) != len(once) or not all(map(_nonnegative, parts.values()))
                    or sum(parts[k] for k in fixed) != rate['fixed']
                    or sum(parts.values()) != rate['unit'] + rate['fixed']):
                return None
            for name, value in parts.items():
                if name in fixed:
                    charges[name].add(value)
                else:
                    total += value * qty
        for values in charges.values():
            if len(values) > 1 and rule['mode'] != 'max':
                return None
            total += max(values)
        return total

    def amount(self, line, cart, waived):
        sn, sku, day, qty = (line[k] for k in ('sn', 'sku', 'day', 'qty'))
        override = self.orders.get((sn,), {})
        if override is None:
            return None
        if override and ((override.get('sku'), override.get('day'), override.get('qty')) != (sku, day, qty)
                         or override.get('composition') != (order_bundles.identity(cart) if cart else None)):
            return None
        if sn in waived:
            return None if override.get('charge') == 'once' else 0
        if 'total' in override and 'charge' not in override:
            return override['total'] if _nonnegative(override['total']) else None
        effective = override.get('dispatch', day)
        if cart:
            return self._components(cart['items'], effective)
        rate = self._rate(sku, effective)
        if not rate or not rate.get('charge'):
            return self._components([line], effective)
        # Monetary quantities are never physical units. A once-only fee must
        # have both a version and a matching, non-exempt posting.
        link = self.policies.get(('supplementLink', line['gid'], 'all'), {'denomination': 1})
        if not link or link['denomination'] * qty != line['received'] or rate['unit'] != 0:
            return None
        if rate['charge'] == 'none' and rate['fixed'] == 0:
            return 0
        if rate['charge'] == 'order' and _nonnegative(rate['fixed']):
            return rate['fixed']
        anchor = rate.get('anchor')
        posting = self.orders.get((anchor,))
        if (rate['charge'] == 'once' and posting and posting.get('sku') == sku and anchor not in waived
                and posting.get('charge') == 'once' and _nonnegative(rate.get('total'))
                and posting.get('total') == rate['total']):
            return rate['total'] if sn == anchor else 0
        return None


def _after_sales(folder, mid, days, cases, links, accrued, stages, parts):
    reviews = aftercare.reviews(folder, mid)
    defaults = return_rules.defaults(folder, mid)
    waived = set()
    claims = Counter(c['sn'] for c in cases if c['status'] == '退款成功')
    for case in cases:
        sn, ref = case['sn'], case['ref']
        day = case['day'] or case['opened']
        if case['status'] == '退款成功' and case['day'] in days:
            record = days[day]
            principal, coupon = links.get(ref, (None, None))[:2]
            if accrued.get(ref) == (sn, day, case['amount']) and principal is None:
                record['receivableRefund'] += case['amount']
            elif _nonnegative(principal) and ref not in accrued:
                record['debited'] += principal
            else:
                record['invalid'].add('refund')
            if case['kind'] == '未发货退款' and len(parts.get(sn, ())) == 1:
                line = parts[sn][0]
                fact = stages.get(ref, {})
                if (claims[sn] == 1 and fact.get('stage') == '未发货' and fact.get('extent') == '全额'
                        and line['status'] == '未发货，退款成功' and line['qty'] == case['qty']
                        and _nonnegative(principal) and principal > 0 and _nonnegative(coupon)
                        and line['received'] == principal + coupon):
                    waived.add(sn)
                elif line['day'] in days:
                    days[line['day']]['invalid'].add('cost')
        mode = aftercare.kind(case)
        if mode not in ('退货待核', '补寄'):
            continue
        review = reviews.get(ref, {})
        record = days.get(review.get('day') or day)
        if not record:
            continue
        if review.get('day'):
            if (review['signature'] == aftercare.signature(case) and _nonnegative(review['recovery'])
                    and _nonnegative(review['extra']) and review['day'] >= day
                    and (mode != '补寄' or not review['recovery'])):
                record['recovery'] += review['recovery']
                record['extra'] += review['extra']
            else:
                record['invalid'].add('other')
        elif not defaults['zero_reships' if mode == '补寄' else 'zero_returns']:
            record['invalid'].add('other')
    return waived


def _postings(db, mid, tables, days, bills, shares, choices):
    for bill in bills:
        day, bid = bill['day'], bill['bid']
        if day not in days:
            continue
        record = days[day]
        values = [bill[k] for k in ('day', 'sn', 'amount', 'kind', 'detail', 'description')]
        purpose = service_expenses.match(choices, mid, bid, values) if bid in choices else None
        rule = cash_rules.classify(*values[1:], service=purpose, split_verified=bid in shares)
        if rule.leg == 'fee':
            record['fee'] -= bill['amount']
        elif rule.leg in ('other', 'experience'):
            record['otherGross'] -= bill['amount']
        elif rule.leg == 'appeal':
            record['cashback'] += bill['amount']
        elif rule.leg == 'subsidy':
            record['subsidy'] += bill['amount']
        elif rule.leg not in ('principal', 'cash', 'coupon', 'transfer', 'ad_transfer'):
            record['invalid'].update(('fee', 'other'))
    overrides = dict(db.execute('select day,cents from mainshop.p_fee where mid=?', (mid,)))
    revisions = {}
    if 'p_fee_log' in tables:
        revisions = dict(db.execute('select day,new_cents from mainshop.p_fee_log where mid=? order by revision', (mid,)))
    for day, record in days.items():
        if day in revisions and revisions[day] != overrides.get(day):
            record['invalid'].add('fee')
        if day in overrides:
            if type(overrides[day]) is int:
                record.update(fee=overrides[day], fee_source='manual')
            else:
                record['invalid'].add('fee')
    for day, amount, direction in db.execute(
            "select day,amount,direction from ad_flow where mid=? and category='推广消耗'", (mid,)):
        if day in days:
            if type(amount) is int and direction == '支出' and amount <= 0:
                days[day]['spend'] -= amount
            else:
                days[day]['invalid'].add('spend')


def journal(db, mid, folder, dates, parts, carts, cases, links, accrued, stages, bills, shares, choices):
    """Build from one attached read transaction. No identifiers leave this in-memory comparison."""
    tables = {r[0] for r in db.execute("select name from mainshop.sqlite_master where type='table'")}
    days = {d: dict(income=0, detailOrders=0, cost=0, debited=0, receivableRefund=0, spend=0,
                    fee=0, fee_source='bill', otherGross=0, cashback=0, subsidy=0, recovery=0, extra=0,
                    invalid=set(), lines={}) for d in dates}
    _postings(db, mid, tables, days, bills, shares, choices)
    waived = _after_sales(folder, mid, days, cases, links, accrued, stages, parts)
    prices = CostEvidence(db, mid, tables)
    for sn, group in parts.items():
        for line in group:
            record = days.get(line['day'])
            if not record:
                continue
            if len(group) != 1 or not sn or not _nonnegative(line['received']):
                record['invalid'].add('income')
                continue
            record['detailOrders'] += 1
            record['income'] += line['received']
            amount = prices.amount(line, carts.get(sn), waived)
            record['lines'][sn] = amount
            if amount is None:
                record['invalid'].add('cost')
            else:
                record['cost'] += amount
    for record in days.values():
        record['refund'] = record['debited'] + record['receivableRefund']
        record['other'] = (record['otherGross'] + record['extra'] - record['recovery']
                           - record['cashback'] - record['subsidy'])
        record['beforeCost'] = record['income'] - record['refund'] - record['other'] - record['spend'] - record['fee']
        record['profit'] = record['beforeCost'] - record['cost']
    return days


_FIELDS = {
    'income': ('deal', '成交单数或实收', ('income', 'detailOrders')),
    'cost': ('cost', '商品成本', ('cost',)),
    'refund': ('refund', '成功退款本金或应收冲减', ('refund', 'debited', 'receivableRefund')),
    'spend': ('ads', '推广消耗', ('spend',)),
    'fee': ('cash', '平台净费用', ('fee', 'fee_source')),
    'other': ('cash', '其他净扣款或售后调整', ('other', 'otherGross', 'cashback', 'subsidy', 'recovery', 'extra')),
}


class ClosedDays:
    """Private per-build evidence. Never share a reference journal across shop snapshots."""
    def __init__(self, folder):
        self.folder = folder
        self.days = {}
        self.costs = {}
        self.conflicts = set()

    def observe(self, db, mid, dates, *evidence):
        self.days = journal(db, mid, self.folder, dates, *evidence)
        self.costs = {day: {} for day in dates}

    def compare(self, row):
        day = row['day']
        expected = self.days.get(day)
        costs = self.costs.get(day, {})
        if expected and (row['profitConfirmed'] or row.get('beforeCost') is not None):
            lines = expected['lines']
            self.conflicts.update(sn for sn, value in costs.items()
                                  if value is not None and (not _nonnegative(value) or lines.get(sn) != value))
        compare(row, expected, costs)


def compare(row, expected, costs):
    """Only veto already eligible figures. Never replace a blocked result with an estimate."""
    audit = row['accounting']
    if audit['state'] == 'open':
        audit['replay'] = 'open'
        return
    from profit_calc import PRICE_CONFLICT, FEE_CONFLICT
    if any(g in (PRICE_CONFLICT, FEE_CONFLICT) for g in row['gaps']):
        audit['replay'] = 'conflict'
        return
    confirmed = row['profitConfirmed']
    audit['replay'] = 'incomplete'
    if not confirmed and not (audit.get('reference') and row.get('beforeCost') is not None):
        return
    errors = []
    if expected is None:
        errors.append(('profit', '缺少当日复算依据'))
    else:
        for key, (domain, title, fields) in _FIELDS.items():
            if key == 'cost' and not confirmed:
                continue
            if (key in expected['invalid'] or (key == 'cost' and costs != expected['lines'])
                    or any(type(row.get(k)) is not type(expected[k]) or row[k] != expected[k] for k in fields)):
                errors.append((domain, title + '与明细复算不符'))
                row[key] = None
                if key == 'income':
                    row['available'].update(orders=False, dealEvidence=False)
                elif key == 'fee':
                    row['fee_source'] = None
        if not errors and (row.get('beforeCost') != expected['beforeCost']
                           or (confirmed and row.get('profit') != expected['profit'])):
            errors.append(('profit', '经营收支与明细复算不符'))
    if not errors:
        audit['replay'] = 'verified' if confirmed else 'beforeCost'
        return
    audit.pop('reference', None)
    audit.update(state='blocked', replay='conflict')
    for domain, reason in errors:
        audit['stops'].append(dict(domain=domain, kind='conflict', reason=reason))
        row['gaps'].append(reason)
    row.update(profit=None, beforeCost=None, profitConfirmed=False, profitPendingReason='、'.join(row['gaps']))
