"""SQLite detail tables shared by collection, imports, and the local dashboard."""
import csv
import datetime as dt
from decimal import Decimal, InvalidOperation
import json
import math
import os
from pathlib import Path
import sqlite3

if __package__:
    from .source_identity import matches_mall, verify_mall, observed_stamp
else:
    from source_identity import matches_mall, verify_mall, observed_stamp

ROOT = Path(__file__).resolve().parent.parent
DB = Path(os.environ.get('PDD_DB_PATH', ROOT / 'work/live-data/pdd.db'))
TZ = dt.timezone(dt.timedelta(hours=8))
DAILY_REQUIRED = {'payOrdrCnt':1, 'payOrdrAmt':100, 'sucRfOrdrAmt1d':100, 'sucRfOrdrCnt1d':1}
KINDS = ('goods', 'skus', 'orders', 'promotion')
FIELDS = {
    'goods': ('goods_id', 'goods_name', 'is_onsale', 'quantity', 'price_yuan', 'group_price_yuan', 'sold_30d'),
    'skus': ('goods_id', 'sku_id', 'spec', 'quantity', 'price_yuan', 'group_price_yuan'),
    'orders': ('order_sn', 'order_time', 'pay_time', 'goods_id', 'goods_name', 'sku_spec', 'quantity', 'paid_yuan', 'refund_yuan', 'status'),
    'promotion': ('date', 'ad_id', 'goods_id', 'ad_name', 'spend_yuan', 'gmv_yuan', 'order_count', 'impressions', 'clicks', 'roi', 'creative_json'),
}
KEYS = {'goods': ('goods_id',), 'skus': ('goods_id', 'sku_id'),
        'orders': ('order_sn',), 'promotion': ('date', 'ad_id')}
NUMBERS = {'is_onsale', 'quantity', 'price_yuan', 'group_price_yuan', 'sold_30d', 'paid_yuan',
           'refund_yuan', 'spend_yuan', 'gmv_yuan', 'order_count', 'impressions', 'clicks', 'roi'}


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')


def report_released(day,value,*,hour=3,as_of=None):
    """Earliest release is next-day Beijing time. Never use a later observation."""
    seen=observed_stamp(value)
    if not seen or not isinstance(day,str) or seen[:10]<=day:return False
    cutoff=observed_stamp(as_of) if as_of else dt.datetime.now(TZ).isoformat(timespec='seconds')
    if not cutoff or seen>cutoff:return False
    try:
        age=dt.date.fromisoformat(seen[:10])-dt.date.fromisoformat(day)
    except ValueError:
        return False
    return age.days>1 or (age.days==1 and int(seen[11:13])>=hour)


def coverage_rows(db,mid=None):
    """Serve the same closure flag to standalone details and the profit ledger."""
    owner,args=('mall_id>0',()) if mid is None else ('mall_id=?',(mall_id(mid),))
    cutoff=now()
    for shop,kind,day,status,n,checked in db.execute(
            'select mall_id,kind,day,status,row_count,updated_at from detail_coverage where '+owner,args):
        row=dict(kind=kind,day=day,status=status,row_count=n,
                 settled=int(report_released(day,checked,hour=3 if kind=='daily' else 0,as_of=cutoff)))
        if mid is None:row['mall_id']=shop
        yield row


def connect(path=None):
    path = Path(path or DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA journal_mode=PERSIST')
    for kind, fields in FIELDS.items():
        cols = ','.join(f'{f} {"REAL" if f in NUMBERS else "TEXT"}' for f in fields)
        key = ','.join(('mall_id', *KEYS[kind]))
        c.execute(f'CREATE TABLE IF NOT EXISTS detail_{kind} (mall_id INTEGER NOT NULL,{cols},source TEXT,updated_at TEXT,PRIMARY KEY ({key}))')
    c.execute('''CREATE TABLE IF NOT EXISTS detail_runs (
        id INTEGER PRIMARY KEY, mall_id INTEGER NOT NULL, kind TEXT NOT NULL,
        status TEXT NOT NULL, row_count INTEGER, scope TEXT, message TEXT,
        started_at TEXT, finished_at TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS detail_daily (
        mall_id INTEGER NOT NULL, state_date TEXT NOT NULL, payload TEXT NOT NULL,
        updated_at TEXT, PRIMARY KEY (mall_id,state_date))''')
    c.execute('''CREATE TABLE IF NOT EXISTS promotion_day (
        mall_id INTEGER, day TEXT, final INTEGER, PRIMARY KEY (mall_id,day))''')
    c.execute('''CREATE INDEX IF NOT EXISTS detail_runs_by_day
                 ON detail_runs(mall_id,kind,scope,id)''')
    # A row without successful day-level coverage (including a legacy import)
    # is not evidence that this day's source was read in full.
    c.execute('''CREATE TABLE IF NOT EXISTS detail_coverage (
        mall_id INTEGER NOT NULL, kind TEXT NOT NULL, day TEXT NOT NULL,
        status TEXT NOT NULL, row_count INTEGER, message TEXT, updated_at TEXT NOT NULL,
        PRIMARY KEY (mall_id,kind,day))''')
    with c:
        migrate_coverage(c)
    return c


def mall_id(value):
    if not str(value).isdigit() or not 0 < int(value) < 2**63:
        raise ValueError('A positive, verified mall_id is required')
    return int(value)


def normalize(kind, row):
    result = {}
    for field in FIELDS[kind]:
        value = row.get(field)
        if value == '' or value is None:
            value = None
        elif field in NUMBERS:
            value = float(str(value).replace(',', ''))
            if not math.isfinite(value) or value < 0:
                raise ValueError(f'{field} must be a finite nonnegative number')
            if field in ('quantity', 'sold_30d', 'order_count', 'impressions', 'clicks', 'is_onsale') and not value.is_integer():
                raise ValueError(f'{field} must be an integer')
            if field == 'is_onsale' and value not in (0, 1):
                raise ValueError('is_onsale must be 0 or 1')
        else:
            value = str(value).strip()
        result[field] = value
    for key in KEYS[kind]:
        if not result[key]:
            raise ValueError(f'{kind}: missing {key}')
    if kind == 'promotion':
        dt.date.fromisoformat(result['date'])
        if result['creative_json'] is not None:
            if not isinstance(json.loads(result['creative_json']), list):
                raise ValueError('creative_json must be a JSON array')
    if kind == 'orders':
        if result['order_time'] is None:
            raise ValueError('orders: order_time is required (ISO local time, Asia/Shanghai)')
        dt.datetime.fromisoformat(result['order_time'])
        if result['pay_time']:
            dt.datetime.fromisoformat(result['pay_time'])
    return result


def _unique(kind, rows, mid):
    if kind not in KINDS:
        raise ValueError('Unknown detail kind')
    unique = {}
    for item in rows:
        verify_mall(item,mid)
        row = normalize(kind, item)
        key = tuple(row[k] for k in KEYS[kind])
        if key in unique and row != unique[key]:
            raise ValueError('Conflicting duplicate keys; order imports require one row per order, not per item')
        unique[key] = row
    return list(unique.values())


def _write(c, kind, mid, rows, source, stamp, preserve_missing=False):
    fields = ('mall_id', *FIELDS[kind], 'source', 'updated_at')
    changes = ','.join(
        f'{f}=COALESCE(excluded.{f},detail_{kind}.{f})' if preserve_missing else f'{f}=excluded.{f}'
        for f in fields if f != 'mall_id' and f not in KEYS[kind])
    sql = (f'INSERT INTO detail_{kind} ({",".join(fields)}) VALUES ({",".join("?" for _ in fields)}) '
           f'ON CONFLICT(mall_id,{",".join(KEYS[kind])}) DO UPDATE SET {changes}')
    if preserve_missing and kind in ('goods','skus'):
        # Inventory rows share one observation time. Carrying a known stock or
        # price forward would incorrectly renew its freshness.
        sql += ' WHERE ' + ' AND '.join(
            f'(excluded.{f} IS NOT NULL OR detail_{kind}.{f} IS NULL)'
            for f in FIELDS[kind] if f in NUMBERS)
    return c.executemany(sql, ((mid, *(r[f] for f in FIELDS[kind]), source, stamp) for r in rows)).rowcount


def _coverage(c, mid, kind, day, status, count, message, stamp):
    c.execute('''INSERT OR REPLACE INTO detail_coverage
              (mall_id,kind,day,status,row_count,message,updated_at) VALUES (?,?,?,?,?,?,?)''',
              (mid,kind,day,status,count,message,stamp))
    if kind == 'promotion':
        if status == 'complete':
            final = dt.datetime.fromisoformat(stamp).astimezone(TZ).date().isoformat() > day
            c.execute('INSERT OR REPLACE INTO promotion_day VALUES (?,?,?)',(mid,day,int(final)))
        else:
            c.execute('UPDATE promotion_day SET final=0 WHERE mall_id=? AND day=?',(mid,day))


def mark_days(c, mid, kind, days, message, status='failed'):
    mid = mall_id(mid)
    stamp = now()
    with c:
        for day in days:
            _coverage(c, mid, kind, day.isoformat(), status, None, message, stamp)


def _run(c, mid, kind, status, count, scope, message, stamp=None):
    stamp = stamp or now()
    c.execute('''INSERT INTO detail_runs (mall_id,kind,status,row_count,scope,message,started_at,finished_at)
                 VALUES (?,?,?,?,?,?,?,?)''', (mid,kind,status,count,scope,message,stamp,stamp))


def record_run(c, mid, kind, status, count, scope, message=''):
    with c:
        _run(c, mall_id(mid), kind, status, count, scope, message)


def save_rows(c, kind, mid, rows, source, scope, replace=False, status='complete', message='', snapshot_day=None):
    """Merge imports and observations. Never certify a subset as a complete day."""
    mid = mall_id(mid)
    if snapshot_day is not None:
        if kind != 'promotion' or status != 'complete':
            raise ValueError('Invalid promotion snapshot day')
        rows = _unique(kind, rows, mid)
        if not save_promotion_day(c,mid,dt.date.fromisoformat(snapshot_day),rows,source):
            raise ValueError('推广消耗不完整')
        return len(rows)
    rows = _unique(kind, rows, mid)
    stamp = now()
    with c:
        if replace:
            if kind not in ('goods', 'skus') or not rows or status != 'complete':
                raise ValueError('不能用未核实的列表替换店铺数据')
            c.execute(f'DELETE FROM detail_{kind} WHERE mall_id=?', (mid,))
        saved = _write(c, kind, mid, rows, source, stamp, preserve_missing=not replace)
        if saved != len(rows):
            status, message = 'partial', '缺少库存或价格等字段，保留原记录及采集时间'
        if kind == 'promotion':
            for day in {r['date'] for r in rows}:
                _coverage(c,mid,kind,day,'imported',None,'仅导入部分推广数据，待重新对账',stamp)
        _run(c,mid,kind,status,saved,scope,message)
    return saved


def record_failure(c, mid, kind, message, scope='', status='failed',row_count=None):
    record_run(c,mid,kind,status,row_count,scope,message)


def save_catalog(c, mid, goods, skus, complete, source, scope):
    """Commit both halves of an inventory snapshot, or roll them both back."""
    mid = mall_id(mid)
    goods, skus = _unique('goods',goods,mid), _unique('skus',skus,mid)
    ids = {r['goods_id'] for r in goods}
    parents = {r['goods_id'] for r in skus}
    if parents - ids:
        raise ValueError('SKU 关联的商品不在本次清单中')
    complete = (complete and ids == parents and all(r['is_onsale'] is not None for r in goods)
                and all(r['quantity'] is not None for r in skus))
    stamp = now()
    catalog = (('goods', goods), ('skus', skus))
    with c:
        if not goods and c.execute('''SELECT 1 FROM detail_goods WHERE mall_id=?
                                      UNION ALL SELECT 1 FROM detail_skus WHERE mall_id=? LIMIT 1''',
                                    (mid,mid)).fetchone():
            complete = False
        saved = {}
        for kind, rows in catalog:
            saved[kind] = _write(c,kind,mid,rows,source,stamp,preserve_missing=True)
            if saved[kind] != len(rows):
                complete = False
        for kind, rows in catalog:
            if complete:
                # Only a fully validated pair of lists can retire absent keys.
                keys = KEYS[kind]
                seen = {tuple(r[k] for k in keys) for r in rows}
                stale = [tuple(r) for r in c.execute(
                    f'SELECT {",".join(keys)} FROM detail_{kind} WHERE mall_id=?',(mid,)) if tuple(r) not in seen]
                where = ' AND '.join(f'{k}=?' for k in keys)
                c.executemany(f'DELETE FROM detail_{kind} WHERE mall_id=? AND {where}',((mid,*r) for r in stale))
            _run(c,mid,kind,'complete' if complete else 'partial',saved[kind],scope,
                 '' if complete else '商品或规格字段不完整，保留历史记录及原采集时间')
    return complete


def save_promotion_day(c, mid, day, rows, source):
    """Replace one paginated day, including an explicitly verified zero-ad day."""
    mid = mall_id(mid)
    date = day.isoformat()
    rows = _unique('promotion', rows, mid)
    if any(row['date'] != date for row in rows):
        raise ValueError('推广日期不一致')
    if any(not _number(row['spend_yuan'], 100) for row in rows):
        mark_days(c,mid,'promotion',[day],'推广消耗缺失或金额单位不明，保留上次数据','partial')
        return False
    stamp = now()
    with c:
        previous = dict(c.execute('''SELECT ad_id,creative_json FROM detail_promotion
                                   WHERE mall_id=? AND date=?''', (mid,date)))
        missing = sum(r['creative_json'] is None for r in rows)
        for row in rows:
            if row['creative_json'] is None:
                row['creative_json'] = previous.get(row['ad_id'])
        c.execute('DELETE FROM detail_promotion WHERE mall_id=? AND date=?',(mid,date))
        _write(c,'promotion',mid,rows,source,stamp)
        message = f'{missing} 个推广单元未更新创意明细' if missing else ''
        _coverage(c,mid,'promotion',date,'complete',len(rows),message,stamp)
        _run(c,mid,'promotion','complete',len(rows),date,message,stamp)
    return True


def import_csv(c, kind, mid, path):
    # Only canonical business columns are stored; customer addresses/phones are ignored.
    path = Path(path)
    try:
        content = path.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError:
        content = path.read_text(encoding='gb18030')
    import io
    reader = csv.DictReader(io.StringIO(content))
    if not set(KEYS[kind]).issubset(reader.fieldnames or []):
        raise ValueError('Use the supplied CSV headers; monetary columns are in yuan')
    rows = list(reader)
    return save_rows(c, kind, mid, rows, 'CSV import', f'file: {path.name}; imported subset',
                     status='imported', message='Imported subset; not proof of a complete platform export')


def _number(value, scale):
    if value is None or isinstance(value, bool):
        return False
    try:
        n = Decimal(str(value))
        return n.is_finite() and 0 <= n < 10**15 and n*scale == (n*scale).to_integral_value()
    except InvalidOperation:
        return False


def _legacy_promotions(c, mid):
    """Only accept settled snapshots with a matching per-day write in the old service."""
    records = c.execute('''SELECT p.day,r.row_count,r.finished_at FROM promotion_day p
            JOIN detail_runs r ON r.id=(
                SELECT MAX(id) FROM detail_runs WHERE mall_id=p.mall_id
                AND kind='promotion' AND scope=p.day)
            WHERE p.mall_id=? AND p.final=1 AND r.status='complete'
            AND date(r.finished_at,'+8 hours')>p.day''', (mid,))
    for day, count, stamp in records:
        if not report_released(day,stamp,hour=0):continue
        amounts = c.execute('''SELECT spend_yuan,updated_at FROM detail_promotion
                            WHERE mall_id=? AND date=?''',(mid,day)).fetchall()
        if len(amounts)==count and all(t==stamp and _number(v,100) for v,t in amounts):
            yield day, count, stamp


def migrate_coverage(c):
    """Recover verifiable production history without promoting old failures on restart."""
    insert = '''INSERT OR IGNORE INTO detail_coverage
                (mall_id,kind,day,status,row_count,message,updated_at)
                VALUES (?,?,?,'complete',?,'已核对历史快照',?)'''
    shops = c.execute("""SELECT DISTINCT p.mall_id FROM promotion_day p WHERE p.final=1
                        AND p.mall_id>0 AND NOT EXISTS (SELECT 1 FROM detail_coverage v
                        WHERE v.mall_id=p.mall_id AND v.kind='promotion' AND v.day=p.day)""")
    for mid, in shops.fetchall():
        for day,count,stamp in _legacy_promotions(c,mid):
            c.execute(insert,(mid,'promotion',day,count,stamp))
    daily = c.execute("""SELECT mall_id,state_date,payload,updated_at FROM detail_daily d
                         WHERE mall_id>0 AND datetime(updated_at,'+8 hours')>=datetime(state_date,'+27 hours')
                         AND NOT EXISTS (SELECT 1 FROM detail_coverage v WHERE v.mall_id=d.mall_id
                         AND v.kind='daily' AND v.day=d.state_date)""")
    for mid,day,payload,stamp in daily.fetchall():
        if not report_released(day,stamp):continue
        try:
            row = json.loads(payload)
        except (TypeError, ValueError):
            continue
        if (isinstance(row,dict) and row.get('stateDate')==day and
                matches_mall(row,mid) and
                all(_number(row.get(k),scale) for k,scale in DAILY_REQUIRED.items())):
            c.execute(insert,(mid,'daily',day,1,stamp))


def verified_promotion_days(db, mid):
    """Read-only lookup for incremental sync. Values are original UTC snapshot times."""
    mid = mall_id(mid)
    tables = {t for t, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'detail_promotion' not in tables:
        return {}
    if 'detail_coverage' not in tables:
        if not {'promotion_day','detail_runs'} <= tables:
            return {}
        return {day:stamp for day,_,stamp in _legacy_promotions(db,mid)}
    snapshots=db.execute("""SELECT v.day,v.updated_at FROM detail_coverage v
                LEFT JOIN detail_promotion p ON p.mall_id=v.mall_id AND p.date=v.day
                WHERE v.mall_id=? AND v.kind='promotion' AND v.status='complete'
                AND datetime(v.updated_at) IS NOT NULL GROUP BY v.day
                HAVING COUNT(p.date)=v.row_count AND COUNT(p.spend_yuan)=v.row_count
                AND COUNT(CASE WHEN p.spend_yuan<0 OR ROUND(p.spend_yuan,2)<>p.spend_yuan
                           OR typeof(p.spend_yuan) NOT IN ('integer','real')
                           THEN p.date END)=0""",(mid,))
    cutoff=observed_stamp(now())
    return {day:ts for day,ts in snapshots if (seen:=observed_stamp(ts)) and day<=seen[:10] and seen<=cutoff}


def save_daily(c, mid, rows):
    mid = mall_id(mid)
    stamp = now()
    states = {}
    with c:
        for row in rows:
            day = dt.date.fromisoformat(row['stateDate']).isoformat()
            if day in states:
                raise ValueError('日报同一日期重复，保留上次数据')
            verify_mall(row,mid)
            unknown = [key for key,scale in DAILY_REQUIRED.items() if not _number(row.get(key),scale)]
            states[day] = 'partial' if unknown else 'complete'
            previous = {}
            if unknown:
                existing = c.execute('SELECT payload FROM detail_daily WHERE mall_id=? AND state_date=?',
                                     (mid,day)).fetchone()
                if existing:
                    try:
                        previous = json.loads(existing[0])
                    except (TypeError,ValueError):
                        previous = {}
                    if not matches_mall(previous,mid) or previous.get("stateDate",day)!=day:
                        previous = {}
            # A blank intraday row must not hide the next day's known payments
            # while refunds are still pending. Enrich partial rows, but never
            # certify a mixture of snapshots or overwrite a known complete day.
            if not all(_number(previous.get(k),scale) for k,scale in DAILY_REQUIRED.items()):
                payload = dict(row, stateDate=day)
                for key in unknown:
                    old = previous.get(key)
                    payload[key] = old if _number(old,DAILY_REQUIRED[key]) else None
                c.execute('INSERT OR REPLACE INTO detail_daily VALUES (?,?,?,?)',
                          (mid,day,json.dumps(payload,ensure_ascii=False,allow_nan=False),stamp))
            _coverage(c,mid,'daily',day,states[day],1,
                      '日报关键字段待核，已保留可用值' if unknown else '',stamp)
    return states


def pending_days(c, mid, kind, start, end, backfill_days, *, gaps_only=False):
    """Always refresh the requested range. Also repair missing or unclosed days."""
    mid = mall_id(mid)
    oldest = min(start, end-dt.timedelta(days=backfill_days))
    days = {oldest+dt.timedelta(days=i) for i in range((end-oldest).days+1)}
    if oldest == start and not gaps_only:
        return days
    # An intraday snapshot is not a closed day even if it was complete at the time.
    before = end+dt.timedelta(days=1) if gaps_only else start
    if kind=='promotion':
        known = verified_promotion_days(c,mid)
        return days - {dt.date.fromisoformat(day) for day,stamp in known.items()
                       if day<before.isoformat() and dt.datetime.fromisoformat(stamp).astimezone(TZ).date().isoformat()>day}
    # A pre-upgrade "complete" marker can lack the refund count. Recheck
    # the stored payload without rewriting historical coverage on read.
    known = c.execute("""SELECT v.day,d.payload,v.updated_at FROM detail_coverage v JOIN detail_daily d
                       ON v.mall_id=d.mall_id AND v.day=d.state_date
                       WHERE v.mall_id=? AND v.kind='daily' AND v.day>=? AND v.day<?
                       AND v.status='complete'
                       AND v.row_count=1""",(mid,oldest.isoformat(),before.isoformat()))
    for day,payload,checked in known:
        if not report_released(day,checked):continue
        try:
            row=json.loads(payload)
            parsed=dt.date.fromisoformat(day)
        except (ValueError,TypeError):
            continue
        if (isinstance(row,dict) and row.get('stateDate')==day
                and matches_mall(row,mid)
                and all(_number(row.get(k),scale) for k,scale in DAILY_REQUIRED.items())):
            days.discard(parsed)
    return days


def template_files(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    for kind, fields in FIELDS.items():
        with (destination / f'{kind}.csv').open('w',encoding='utf-8-sig',newline='') as f:
            csv.writer(f).writerow(fields)
