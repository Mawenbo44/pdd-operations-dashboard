"""SQLite detail tables shared by collection, imports, and the local dashboard."""
import csv
import datetime as dt
import json
import math
import os
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parent.parent
DB = Path(os.environ.get('PDD_DB_PATH', ROOT / 'work/live-data/pdd.db'))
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


def connect(path=None):
    path = Path(path or DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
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
    c.commit()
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
        if result[key] is None:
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


def save_rows(c, kind, mid, rows, source, scope, replace=False, status='complete', message=''):
    mid = mall_id(mid)
    if kind not in KINDS:
        raise ValueError('Unknown detail kind')
    normalized = [normalize(kind, row) for row in rows]
    unique = {}
    for row in normalized:
        key = tuple(row[k] for k in KEYS[kind])
        if key in unique and row != unique[key]:
            raise ValueError('Conflicting duplicate keys; order imports require one row per order, not per item')
        unique[key] = row
    stamp = now()
    fields = ('mall_id', *FIELDS[kind], 'source', 'updated_at')
    sql = f'INSERT OR REPLACE INTO detail_{kind} ({",".join(fields)}) VALUES ({",".join("?" for _ in fields)})'
    with c:
        if replace:
            c.execute(f'DELETE FROM detail_{kind} WHERE mall_id=?', (mid,))
        c.executemany(sql, [[mid, *(r[f] for f in FIELDS[kind]), source, stamp] for r in unique.values()])
        c.execute('''INSERT INTO detail_runs (mall_id,kind,status,row_count,scope,message,started_at,finished_at)
                     VALUES (?,?,?,?,?,?,?,?)''', (mid,kind,status,len(unique),scope,message,stamp,stamp))
    return len(unique)


def record_failure(c, mid, kind, message, scope='', status='failed'):
    stamp = now()
    with c:
        c.execute('''INSERT INTO detail_runs (mall_id,kind,status,row_count,scope,message,started_at,finished_at)
                     VALUES (?,?,?,NULL,?,?,?,?)''', (mall_id(mid),kind,status,scope,message,stamp,stamp))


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


def save_daily(c, mid, rows):
    mid = mall_id(mid)
    values = []
    for row in rows:
        day = row.get('stateDate')
        dt.date.fromisoformat(day)
        values.append((mid,day,json.dumps(row,ensure_ascii=False),now()))
    with c:
        c.executemany('INSERT OR REPLACE INTO detail_daily VALUES (?,?,?,?)',values)


def template_files(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    for kind, fields in FIELDS.items():
        with (destination / f'{kind}.csv').open('w',encoding='utf-8-sig',newline='') as f:
            csv.writer(f).writerow(fields)
