"""Peer benchmarks from a shop's authorized daily traffic report."""
from contextlib import closing
import datetime as dt
from pathlib import Path

from business_ledger import connect, dates, stamp, TZ

METRICS = ('uv', 'pv', 'cfmUvRto')


def published(now):
    local = now.astimezone(TZ)
    return local.date() - dt.timedelta(days=2 if local.hour < 3 else 1)


def init(db):
    db.executescript("""
        create table if not exists peer_daily(
            mid integer not null, day text not null, metric text not null,
            own numeric, mean numeric, excellent numeric, checked text not null, reason text,
            primary key(mid,day,metric));
        create table if not exists peer_checks(
            mid integer not null, day text not null, attempted text not null,
            primary key(mid,day));
    """)


def missing(db, mid, first, last):
    """Backfill independently of traffic. Retry sparse windows at most once per local day."""
    params = (mid, str(first), str(last))
    ready = {day for day, in db.execute("""
        select day from peer_daily where mid=? and day between ? and ?
        and own is not null and mean is not null and excellent is not null and reason is null
        group by day having count(*)=3""", params)}
    attempted = {day for day, in db.execute("""
        select day from peer_checks where mid=? and day between ? and ?
        and substr(attempted,1,10)=?""", (*params, stamp()[:10]))}
    return set(dates(first, last)) - ready - attempted


def _value(metric, value):
    if metric == 'cfmUvRto':
        return float(value) if type(value) in (float, int) and 0 <= value <= 1 else None
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _metrics(row):
    uv, pv = (_value(key, row.get(key)) for key in ('uv', 'pv'))
    if uv is not None and pv is not None and uv > pv:
        raise ValueError('访客数大于浏览量')
    for metric in METRICS:
        own, mean, excellent = (_value(metric, row.get(metric + suffix))
                                for suffix in ('', '1dPln', '1dOst'))
        reason = None
        if metric == 'cfmUvRto':
            if uv is None or uv == 0:
                own = None
                reason = 'missing_uv' if uv is None else 'zero_uv'
            elif own is None:
                reason = 'missing_ratio' if row.get(metric) is None else 'invalid_ratio'
        yield metric, own, mean, excellent, reason


def save(db, mid, items, first, last):
    """Replace each metric as one observation. Never splice values from different checks."""
    checked = stamp()
    last = min(last, published(dt.datetime.fromisoformat(checked)))
    if first > last:
        return 0
    scope = set(dates(first, last))
    seen, rows, blocked = set(), [], []
    for item in items:
        day = item.get('statDate')
        if day not in scope:
            continue  # The platform can return a wider 30-day series.
        if day in seen:
            raise ValueError('同行流量日期重复')
        seen.add(day)
        for metric, own, mean, excellent, reason in _metrics(item):
            rows.append((mid, day, metric, own, mean, excellent, checked, reason))
            if reason in ('zero_uv', 'invalid_ratio'):
                blocked.append((reason, mid, day, checked))
    if not seen:
        raise ValueError('未返回指定日期的同行流量')
    with db:
        db.executemany("""
            insert into peer_daily(mid,day,metric,own,mean,excellent,checked,reason)
            values(?,?,?,?,?,?,?,?) on conflict(mid,day,metric) do update set
            own=excluded.own, mean=excluded.mean, excellent=excluded.excellent,
            checked=excluded.checked, reason=excluded.reason
            where excluded.checked>=peer_daily.checked
            and (peer_daily.own is null or excluded.own is not null)
            and (peer_daily.mean is null or excluded.mean is not null)
            and (peer_daily.excellent is null or excluded.excellent is not null)""", rows)
        # A corrected zero denominator or out-of-range rate invalidates a comparison
        # even when an older complete snapshot has to remain intact for audit.
        db.executemany("""update peer_daily set reason=? where mid=? and day=? and metric='cfmUvRto'
                          and checked<=? and own is not null""", blocked)
        db.executemany("insert or replace into peer_checks(mid,day,attempted) values(?,?,?)",
                       ((mid, day, checked) for day in scope))
    return len(seen)


def read(folder, mid, start, end):
    """Read up to the last 90 selected calendar days without opening a writable database."""
    first, last = (dt.date.fromisoformat(str(v)) for v in (start, end))
    if first > last:
        raise ValueError('日期范围无效')
    first = max(first, last - dt.timedelta(days=89))
    last = min(last, published(dt.datetime.now(TZ)))
    result = {'rows': []}
    if first > last or not (Path(folder) / 'collection.db').is_file():
        return result
    with closing(connect(folder, readonly=True)) as db:
        if not db.execute("select 1 from sqlite_master where type='table' and name='peer_daily'").fetchone():
            return result
        for row in db.execute("""
                select day,metric,own,mean,excellent,checked,reason from peer_daily
                where mid=? and day between ? and ? order by day desc,metric""", (mid, str(first), str(last))):
            item = dict(row)
            for field in ('own', 'mean', 'excellent'):
                item[field] = _value(item['metric'], item[field])
            if item['reason']:
                item['own'] = None
            result['rows'].append(item)
    return result


def collect(folder, cdp, mid):
    """Backfill peers only, using the caller's authorized and locked shop session."""
    from traffic import collect as collect_traffic
    return collect_traffic(folder, cdp, mid, only_peers=True)
