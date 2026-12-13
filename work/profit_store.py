from contextlib import closing
import datetime as dt
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import sqlite3

DB=Path(os.environ.get('PDD_ACCOUNT_DIR',Path(__file__).resolve().parent/'live-data'))/'pdd.db'
def connect():
    c=sqlite3.connect(DB,timeout=15);c.row_factory=sqlite3.Row;c.execute('pragma journal_mode=PERSIST')
    c.executescript("""
    CREATE TABLE IF NOT EXISTS promotion_day(mall_id INTEGER,day TEXT,final INTEGER,PRIMARY KEY(mall_id,day));
    CREATE TABLE IF NOT EXISTS p_cost(mid INTEGER,sku TEXT,since TEXT,cents INTEGER,recover INTEGER,PRIMARY KEY(mid,sku,since));
    CREATE TABLE IF NOT EXISTS p_check(mid INTEGER, day TEXT, PRIMARY KEY(mid,day));
    CREATE TABLE IF NOT EXISTS p_fee(mid INTEGER,day TEXT,cents INTEGER,PRIMARY KEY(mid,day));
    CREATE TABLE IF NOT EXISTS p_return(mid INTEGER,ref TEXT,line TEXT,day TEXT,qty INTEGER,PRIMARY KEY(mid,ref,line,day));
    CREATE TABLE IF NOT EXISTS p_sale(mid INTEGER,line TEXT,sn TEXT,sku TEXT,goods TEXT,spec TEXT,day TEXT,qty INTEGER,income INTEGER,PRIMARY KEY(mid,line));
    CREATE TABLE IF NOT EXISTS p_ref(mid INTEGER,ref TEXT,sn TEXT,status TEXT,day TEXT,cents INTEGER,kind TEXT,PRIMARY KEY(mid,ref));
    CREATE TABLE IF NOT EXISTS p_loaded(mid INTEGER,kind TEXT,lo TEXT,hi TEXT,rows INTEGER,PRIMARY KEY(mid,kind,lo,hi));
    """)
    sale_cols={row[1] for row in c.execute('pragma table_info(p_sale)')}
    for col in ('trade_time','goods_id','status'):
        if col not in sale_cols:c.execute(f'alter table p_sale add column {col} text')
    return c
def cash(v,signed=False):
    try:
        x = Decimal(str(v))
        if (not x.is_finite() or x.copy_abs() > 100000000 or
                (x < 0 and not signed) or x.quantize(Decimal('0.01')) != x):
            raise ValueError('金额最多两位小数，请核对金额范围')
    except InvalidOperation as exc:
        raise ValueError('请填写有效金额') from exc
    return int(x*100)

def date(v):return dt.date.fromisoformat(v).isoformat()

def has_table(c, name):
    return bool(c.execute("select 1 from sqlite_master where type='table' and name=?", (name,)).fetchone())

def shop(c):
    # Reject a directory that mixes two verified identities, even if one
    # source did not produce a daily report on the most recent run.
    ids = set()
    for table in ('detail_daily', 'sync_snapshot'):
        if has_table(c, table):
            ids.update(r[0] for r in c.execute(f'select distinct mall_id from {table} where mall_id>0'))
    if len(ids) != 1:
        raise ValueError('需要唯一已核验店铺')
    return ids.pop()

def query(c,sql,*args):return [dict(r) for r in c.execute(sql,args)]
def save(obj):
    with closing(connect()) as c, c:
        c.execute('BEGIN IMMEDIATE')
        mid=shop(c);day=date(obj['day']);kind=obj['kind']
        if kind=='cost':
            sku=str(obj['sku'] or '').strip()
            if not sku:
                raise ValueError('请确认 SKU')
            known = c.execute('select 1 from p_sale where mid=? and sku=? limit 1',(mid,sku)).fetchone()
            if not known and has_table(c, 'detail_skus'):
                known = c.execute('select 1 from detail_skus where mall_id=? and sku_id=? limit 1',(mid,sku)).fetchone()
            if not known:
                raise ValueError('SKU 不存在')
            import cost_book
            key=[sku,day]
            before=cost_book.Rates.from_db(c,mid).get(key)
            rate=dict(unit=cash(obj['cost']),fixed=0)
            if before!=rate:
                cost_book.persist(c,mid,[[key,before,rate]],'legacy','单店录入',{})
        elif kind=='fee':c.execute('insert or replace into p_fee values(?,?,?)',(mid,day,cash(obj['amount'],True)))
        else:raise ValueError('未知操作')
def data(directory=None, expected_mid=None):
    from profit_calc import reconcile
    from incremental_profit import financials, read_cache, refund_records, sku_mapping

    folder = directory or DB.parent
    if directory is not None:
        conn = sqlite3.connect((directory/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True,timeout=3)
        conn.row_factory = sqlite3.Row
    else:
        conn = connect()
    with closing(conn) as c, c:
        # Refunds, sales, coverage and costs must all come from one snapshot.
        c.execute('BEGIN')
        m=shop(c)
        if expected_mid is not None and str(m)!=str(expected_mid):
            raise ValueError('店铺目录与绑定身份不符')
        result = {k:query(c,sql,m) for k,sql in {
          'promo_days':'select day from promotion_day where mall_id=?',
          'costs':'select sku,since,cents from p_cost where mid=? order by since desc',
          'fees':'select * from p_fee where mid=?',
          'sales':'select * from p_sale where mid=?','refunds':'select * from p_ref where mid=?',
          'loaded':'select * from p_loaded where mid=?'}.items()}
        optional = {
            'catalog': (('detail_skus', 'detail_goods'), """
                select s.sku_id sku,s.spec,g.goods_name name from detail_skus s
                left join detail_goods g using(mall_id,goods_id) where s.mall_id=?"""),
            'daily': (('detail_daily',), 'select state_date day,payload from detail_daily where mall_id=?'),
            'promo': (('detail_promotion',), 'select date day,spend_yuan from detail_promotion where mall_id=?'),
            'coverage': (('detail_coverage',), """
                select kind,day,status,row_count,datetime(updated_at,'+8 hours')>=datetime(day,case when kind='daily' then '+27 hours' else '+24 hours' end) as settled
                from detail_coverage where mall_id=?"""),
        }
        for key, (tables, sql) in optional.items():
            result[key] = query(c, sql, m) if all(has_table(c, t) for t in tables) else []
        from cost_book import settings
        result['costSettings']=settings(c,m)
        cache = read_cache(folder, m)
        import trade_proof
        proof=trade_proof.lookup(c,folder,m)
        trade_proof.overlay(result,proof)
        result['incremental'] = financials(c, m, folder, cache=cache,proof=proof)
        if cache:
            result['refunds'] = refund_records(cache, c)
            mapping = sku_mapping(c, m)
    # Reconcile the export before adding estimates to the browsable line items.
    result.update(reconcile(result))
    for day,info in proof.items():
        if day in result['selected']:
            result['selected'][day]['basis']=info['reason']
    if cache:
        existing = {r['sn']: r for r in result['sales']}
        names = {r['sku']: r['name'] for r in result['catalog']}
        for sn, (day, amount, gid, spec, qty) in cache['sales'].items():
            prior = existing.get(sn)
            if prior and prior['day']:
                continue
            keys = mapping[str(gid), str(spec or '')]
            sku = next(iter(keys)) if len(keys) == 1 else ''
            estimated = dict(line=sn, sn=sn, day=day, income=amount, sku=sku,
                             goods=names.get(sku, ''), spec=spec, qty=qty, status='成交估算')
            if prior:
                prior.update(estimated)
            else:
                result['sales'].append(estimated)
    if directory is None:
        # The single-shop views receive this endpoint directly and must include
        # per-order charges, dispatch dates and pre-dispatch exemptions too.
        from cost_book import Rates,cost_orders
        for sale,line in cost_orders(result,Rates(result['costs'],result['costSettings'])):
            sale['resolvedCost']=line['cost']
    return result
