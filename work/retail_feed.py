"""Optional shop-authorized Duoduo Jinbao retail samples. See docs/RETAIL.md.

Only the approved category word is sent. No browser cookies, order records,
promotion links, SKU inference or fallback to an unapproved data provider.
"""
from contextlib import closing
import datetime as dt
from decimal import Decimal
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlencode

import business_ledger as ledger
import competition


SOURCE = '多多进宝 · 最低拼团标价'
PERIOD = '商品已售，平台未标周期'
_MESSAGES = {
    'disabled': '本店尚未开通零售参考，未调用多多进宝。',
    'limited': '本店零售对标用途、授权期限或保留期限尚未确认，请管理员核实。',
    'missing': '尚无本店可核实的零售样本。',
    'unavailable': '暂未取得有效的多多进宝结果，已有样本按原采集时间显示。',
    'stale': '零售样本超过 7 天，请等待更新。',
    'ok': '仅含多多进宝推广样本。最低拼团标价未对应具体规格，整款已售未标统计周期。',
}
_LIMIT = 40
_BAD = (TypeError, ValueError, OverflowError, RecursionError)
_SCHEMA = """create table if not exists retail_days(
    mid integer not null, day text not null, scope text not null, checked text not null,
    expires integer not null, status text not null, term text not null, items text not null,
    primary key(mid,day))"""


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError()
    return obj


def _hash(*fields):
    return hashlib.sha256(json.dumps(fields, separators=(',', ':')).encode()).hexdigest()


def _number(value, high):
    if type(value) in (str, int) and re.fullmatch(r'[1-9][0-9]{0,18}', str(value)):
        if int(value) <= high:
            return int(value)


def _credentials(mid, now):
    directory = os.environ.get('CREDENTIALS_DIRECTORY')
    if not directory:
        return None, 'disabled'
    if not _number(mid, 2**63 - 1):
        return None, 'limited'
    file = Path(directory) / f'pdd-retail-{mid}.json'
    try:
        if not file.is_absolute() or file.is_symlink():
            return None, 'limited'
        if not file.is_file():
            return None, 'disabled'
        if file.stat().st_size > 16384:
            return None, 'limited'
        cfg = json.loads(file.read_text(encoding='utf-8'), object_pairs_hook=_unique)
        if not isinstance(cfg, dict) or cfg.get('enabled') is not True:
            return None, 'disabled'
        if (str(cfg.get('mallId')) != str(mid) or cfg.get('retailAnalysisApproved') is not True
                or type(cfg.get('expiresAt')) != int or cfg['expiresAt'] <= now.timestamp()
                or type(cfg.get('retentionDays')) != int or not 1 <= cfg['retentionDays'] <= 90
                or any(not isinstance(cfg.get(k), str) or not re.fullmatch('[!-~]{1,512}', cfg[k])
                       for k in ('clientId', 'clientSecret'))):
            return None, 'limited'
        pid = cfg.get('pid', '')
        terms = cfg.get('allowedTerms', [])
        if ((pid != '' and not re.fullmatch(r'[0-9]{1,20}_[0-9]{1,20}', pid))
                or not isinstance(terms, list) or any(not re.fullmatch('[一-龥]{2,8}', t) for t in terms)):
            return None, 'limited'
        cfg['scope'] = _hash('ddk', str(mid), cfg['clientId'], pid)
        return cfg, ''
    except (OSError,) + _BAD:
        return None, 'limited'


def _allowed(cfg, term):
    # Unrecognized phrases from listing names must not leave this process by default.
    return isinstance(term, str) and term in cfg.get('allowedTerms', competition.FAMILIES)


def _search(cfg, term, now):
    """Single signed POST to a fixed official endpoint. Never follow redirects or retry."""
    if not _allowed(cfg, term) or cfg['expiresAt'] <= now.timestamp():
        raise PermissionError()
    fields = dict(client_id=cfg['clientId'], type='pdd.ddk.goods.search', data_type='JSON',
                  page='1', page_size=str(_LIMIT), keyword=term, timestamp=str(int(now.timestamp())))
    if cfg.get('pid'):
        fields['pid'] = cfg['pid']
    secret = cfg['clientSecret']
    plain = secret + ''.join(k + fields[k] for k in sorted(fields)) + secret
    fields['sign'] = hashlib.md5(plain.encode(), usedforsecurity=False).hexdigest().upper()
    conn = http.client.HTTPSConnection('gw-api.pinduoduo.com', timeout=10)
    try:
        conn.request('POST', '/api/router', urlencode(fields).encode(),
                     {'Content-Type': 'application/x-www-form-urlencoded;charset=utf-8'})
        response = conn.getresponse()
        if response.status in (401, 403):
            raise PermissionError()
        if response.status != 200:
            raise OSError()
        raw = response.read(2097153)
    finally:
        conn.close()
    if len(raw) > 2097152:
        raise ValueError()
    result = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    if not isinstance(result, dict) or 'error_response' in result:
        raise ValueError()
    reply = result.get('goods_search_response')
    if not isinstance(reply, dict) or not isinstance(reply.get('goods_list'), list):
        raise ValueError()
    rows = reply['goods_list']
    if len(rows) > _LIMIT or (not rows and reply.get('total_count') not in (0, '0')):
        raise ValueError()
    return rows


def _sales(text):
    """Accept exact units and explicit lower bounds. Rounded abbreviations are ambiguous."""
    if isinstance(text, str):
        m = re.fullmatch(r'(?:已售\s*)?([0-9]{1,10}(?:\.[0-9]{1,4})?)(万?)(\+?)件?', text.strip())
        if m and ('.' not in m[1] or m[2]) and (not m[2] or m[3]):
            return int(Decimal(m[1]) * (10000 if m[2] else 1)), bool(m[3])
    return None, False


def _name(value, term):
    if not isinstance(value, str) or len(value) > 180 or re.search(
            r'[<>\x00-\x1f\ud800-\udfff]|[0-9]{9,}|://|微信|手机号|二维码|联系方式', value):
        return ''
    title = ' '.join(value.split())
    return title if competition.related(title, term) else ''


def _sample(key, title, price, sales, lower, checked):
    return dict(key=key, title=title, channel='retail', source=SOURCE, checked=checked,
                level='goods', sku='', price=price, priceMax=None, sales=sales, salesLower=lower,
                salesUnit='件', period=PERIOD)


def _parse(rows, mid, cfg, term, checked):
    found, conflicts = {}, set()
    for item in rows:
        if not isinstance(item, dict):
            raise ValueError()
        # A price for a restricted audience is not a regular retail reference.
        if (item.get('only_scene_auth', False) is not False or item.get('goods_labels')
                or type(item.get('plan_type', 1)) != int or item.get('plan_type', 1) not in (1, 2)):
            continue
        shop = _number(item.get('mall_id'), 2**63 - 1)
        sign = item.get('goods_sign')
        title = _name(item.get('goods_name'), term)
        if not shop or shop == int(mid) or not title or not isinstance(sign, str):
            continue
        if not re.fullmatch(r'[A-Za-z0-9_=-]{1,512}', sign):
            continue
        key = 'ddk-' + _hash(cfg['scope'], shop, sign)
        price = _number(item.get('min_group_price'), 9999999999)
        sales, lower = _sales(item.get('sales_tip'))
        if price is None and sales is None:
            continue
        row = _sample(key, title, price, sales, lower, checked)
        if key in found and found[key] != row:
            conflicts.add(key)
        found[key] = row
    return [r for k, r in found.items() if k not in conflicts]


def _restore(raw, checked, term):
    """Never expose arbitrary stored response fields or infer a SKU after the fact."""
    rows = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(rows, list) or not 1 <= len(rows) <= _LIMIT:
        raise ValueError()
    keys = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError()
        key, title, price = row.get('key'), row.get('title'), row.get('price')
        sales, lower = row.get('sales'), row.get('salesLower')
        if (not isinstance(key, str) or not re.fullmatch('ddk-[a-f0-9]{64}', key) or key in keys
                or not title or _name(title, term) != title or (price is None and sales is None)
                or (price is not None and (type(price) != int or not 0 < price < 10**10))
                or (sales is not None and (type(sales) != int or not 0 <= sales < 10**14))
                or type(lower) != bool or (lower and sales is None)
                or row != _sample(key, title, price, sales, lower, checked)):
            raise ValueError()
        keys.add(key)
    return rows


def _now():
    return dt.datetime.fromisoformat(ledger.stamp()).astimezone(ledger.TZ)


def _state(status, checked=None, rows=None, term='', attempt=None):
    return dict(state=status, checked=checked, rows=rows or [], term=term, attempt=attempt,
                message=_MESSAGES[status])


def _read(folder, mid, all_days):
    now = _now()
    cfg, status = _credentials(mid, now)
    if not cfg:
        return _state(status)
    file = Path(folder) / 'collection.db'
    if not file.is_file() or file.is_symlink():
        return _state('missing')
    rows, attempt, latest, keyword = [], None, None, ''
    start = str(now.date() - dt.timedelta(days=cfg['retentionDays'] - 1))
    try:
        with closing(ledger.connect(folder, True)) as db:
            tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
            if 'source_state' in tables:
                failure = db.execute("""select stamp from source_state
                      where mid=? and source='retail_feed' and status='error'""", (mid,)).fetchone()
                stamp = competition._local_stamp(failure[0]) if failure else None
                if stamp and start <= stamp <= now.isoformat(timespec='seconds'):
                    status, attempt = 'unavailable', stamp
            if 'retail_days' not in tables:
                return _state(status or 'missing', attempt=attempt)
            for day, stamp, state, term, raw in db.execute("""
                 select day,checked,status,term,items from retail_days
                 where mid=? and scope=? and day between ? and ? and expires>? order by day desc limit 90""",
                 (mid, cfg['scope'], start, str(now.date()), int(now.timestamp()))):
                if not _allowed(cfg, term):
                    continue
                if not status:
                    status = state if state in ('ok', 'missing', 'limited') else 'unavailable'
                checked = competition._local_stamp(stamp)
                if not checked or checked[:10] != day or checked > now.isoformat(timespec='seconds'):
                    if not rows:
                        status = 'unavailable'
                    continue
                attempt = attempt or checked
                if state != 'ok':
                    continue
                try:
                    batch = _restore(raw, checked, term)
                except _BAD:
                    if not rows:
                        status = 'unavailable'
                    continue
                if not rows:
                    latest, keyword = checked, term
                rows.extend(batch)
                if not all_days:
                    break
    except (OSError, sqlite3.Error):
        return _state('unavailable')
    if status == 'ok' and (not latest or now.date() - dt.date.fromisoformat(latest[:10]) > dt.timedelta(days=7)):
        status = 'stale' if latest else 'unavailable'
    result = _state(status or 'missing', latest, rows, keyword, attempt)
    if status == 'missing' and attempt:
        result['message'] = '本次没有匹配的可核实推广样本。' + ('已有样本保留原采集时间。' if rows else '')
    return result


def read(folder, mid):
    return _read(folder, mid, False)


def history(folder, mid):
    return _read(folder, mid, True)['rows']


def _prune(db, mid, now):
    # Keep the reservation until midnight even after the grant expires.
    args = (mid, str(now.date()), int(now.timestamp()))
    db.execute("""update retail_days set items='[]',term='' where mid=? and day=?
                  and expires<=? and items<>'[]'""", args)
    db.execute('delete from retail_days where mid=? and day<? and expires<=?', args)


def _reserve(db, mid, cfg, term, checked):
    """Reserve before issuing the one request, including on concurrent jobs and timeouts."""
    day, scope = checked[:10], cfg['scope']
    now = dt.datetime.fromisoformat(checked)
    stop = dt.date.fromisoformat(day) + dt.timedelta(days=cfg['retentionDays'])
    expires = min(cfg['expiresAt'], int(dt.datetime.combine(stop, dt.time(), ledger.TZ).timestamp()))
    with db:
        db.execute('begin immediate')
        db.execute(_SCHEMA)
        _prune(db, mid, now)
        db.execute('delete from retail_days where mid=? and day<=?',
                   (mid, str(now.date() - dt.timedelta(days=cfg['retentionDays']))))
        cursor = db.execute("""insert or ignore into retail_days values(?,?,?,?,?,'pending',?,'[]')""",
                            (mid, day, scope, checked, expires, term))
        return cursor.rowcount == 1


def _expire(folder, mid, now):
    """Expire previously collected rows even after the service loses its grant."""
    path = Path(folder) / 'collection.db'
    if not _number(mid, 2**63 - 1) or not path.is_file() or path.is_symlink():
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=2)) as db, db:
        if db.execute("select 1 from sqlite_master where type='table' and name='retail_days'").fetchone():
            _prune(db, mid, now)


def collect(folder, cdp, mid, port):
    """Optional daily collection under the existing single-shop lock. Never publishes."""
    now = _now()
    cfg, _ = _credentials(mid, now)
    if not cfg or (Path(folder) / 'collection.db').is_symlink():
        _expire(folder, mid, now)
        return
    term = competition.search_term(folder, mid)
    if not _allowed(cfg, term):
        _expire(folder, mid, now)
        return
    from collect_details import resolve_mall_id
    if str(resolve_mall_id(cdp, [], mid)) != str(mid):
        raise ValueError('当前店铺与零售参考授权不符')
    checked = now.isoformat(timespec='seconds')
    with closing(ledger.connect(folder)) as db:
        if not _reserve(db, mid, cfg, term, checked):
            return
        rows = []
        try:
            sent = _now()
            if sent.date() != now.date() or _credentials(mid, sent)[0] != cfg:
                raise PermissionError()
            raw = _search(cfg, term, sent)
            if str(resolve_mall_id(cdp, [], mid)) != str(mid) or _credentials(mid, _now())[0] != cfg:
                raise PermissionError()
            rows = _parse(raw, mid, cfg, term, checked)
            status = 'ok' if rows else 'missing'
        except PermissionError:
            status = 'limited'
        except (OSError, http.client.HTTPException) + _BAD:
            status = 'unavailable'
        with db:
            db.execute("""update retail_days set status=?,items=?
                          where mid=? and day=? and scope=? and checked=? and status='pending'""",
                       (status, json.dumps(rows, ensure_ascii=False), mid, checked[:10], cfg['scope'], checked))
            db.execute("insert or replace into source_state values(?,'retail_feed',?,?,?)",
                       (mid, status, checked, '' if status == 'ok' else _MESSAGES[status]))
        return len(rows)
