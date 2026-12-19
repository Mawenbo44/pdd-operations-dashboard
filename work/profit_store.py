from contextlib import closing
import datetime as dt
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path
import sqlite3

DB=Path(os.environ.get('PDD_ACCOUNT_DIR',Path(__file__).resolve().parent/'live-data'))/'pdd.db'
REFERENCE_NOTE='此处利润仅供参考，可能包含尚未核对推广账户或分天报表的日期。正式结果请查看工作台的利润分析。'
def connect(path=None):
    c=sqlite3.connect(DB if path is None else path,timeout=15);c.row_factory=sqlite3.Row;c.execute('pragma journal_mode=PERSIST')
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
def fee_conflicts(c,mid):
    """Only an exact copy of the most recent manual change can supersede a bill."""
    if not has_table(c,'p_fee_log'):return set()
    return {d for d, in c.execute("""select l.day from p_fee_log l
        left join p_fee f on f.mid=l.mid and f.day=l.day
        where l.mid=? and l.revision in (select max(revision) from p_fee_log where mid=? group by day)
        and (l.new_cents is not f.cents or (f.day is not null and typeof(f.cents)!='integer'))""",(mid,mid))}


def save_fee(c,mid,day,obj,actor):
    # Keep the legacy override readable. The audit and its effect share a transaction.
    c.execute("""CREATE TABLE IF NOT EXISTS p_fee_log(
        revision INTEGER PRIMARY KEY AUTOINCREMENT,mid INTEGER NOT NULL,day TEXT NOT NULL,
        old_cents INTEGER,new_cents INTEGER,actor TEXT NOT NULL,memo TEXT NOT NULL,
        stamp TEXT NOT NULL,undo_of INTEGER UNIQUE REFERENCES p_fee_log(revision))""")
    c.execute('CREATE INDEX IF NOT EXISTS fee_versions ON p_fee_log(mid,day,revision)')
    last=c.execute("""SELECT * FROM p_fee_log WHERE mid=? AND day=?
                      ORDER BY revision DESC LIMIT 1""",(mid,day)).fetchone()
    revision=obj.get('revision')
    if type(revision) is not int or revision!=(last['revision'] if last else 0):
        raise ValueError('该日费用版本已变化，请刷新后核对')
    memo=obj.get('memo')
    if not isinstance(memo,str) or not 1<=len(memo.strip())<=200:
        raise ValueError('请填写 1 至 200 字的费用变更依据')
    row=c.execute('SELECT cents FROM p_fee WHERE mid=? AND day=?',(mid,day)).fetchone()
    old=row[0] if row else None
    if last and old!=last['new_cents']:
        raise ValueError('费用与变更记录不一致，请先核对账本')
    undo=obj['kind']=='feeUndo'
    if undo:
        if not last or last['undo_of'] is not None:
            raise ValueError('当前没有可撤销的费用变更')
        new=last['old_cents']
    else:
        new=cash(obj['amount'],True)
        if new==old:return
    if new is None:
        c.execute('DELETE FROM p_fee WHERE mid=? AND day=?',(mid,day))
    else:
        c.execute('INSERT OR REPLACE INTO p_fee VALUES(?,?,?)',(mid,day,new))
    from business_ledger import TZ
    c.execute("""INSERT INTO p_fee_log(mid,day,old_cents,new_cents,actor,memo,stamp,undo_of)
                 VALUES(?,?,?,?,?,?,?,?)""",(mid,day,old,new,actor,memo.strip(),
                 dt.datetime.now(TZ).isoformat(timespec='seconds'),revision if undo else None))


def save(obj,*,expected_mid=None,actor='local'):
    with closing(connect()) as c, c:
        c.execute('BEGIN IMMEDIATE')
        mid=shop(c);day=date(obj['day']);kind=obj['kind']
        if expected_mid is not None and str(mid)!=str(expected_mid):
            raise ValueError('店铺目录与绑定身份不符')
        if kind=='cost':
            sku=str(obj['sku'] or '').strip()
            if not sku:
                raise ValueError('请确认 SKU')
            known = c.execute('select 1 from p_sale where mid=? and sku=? limit 1',(mid,sku)).fetchone()
            if not known and has_table(c, 'detail_skus'):
                known = c.execute('select 1 from detail_skus where mall_id=? and sku_id=? limit 1',(mid,sku)).fetchone()
            if not known and has_table(c,'p_sale_bundle'):
                import order_bundles
                known=any(i['sku']==sku for b in order_bundles.load(c,mid).values() for i in b['items'])
            if not known:
                raise ValueError('SKU 不存在')
            import cost_book
            key=[sku,day]
            before=cost_book.Rates.from_db(c,mid).get(key)
            rate=dict(unit=cash(obj['cost']),fixed=0)
            if before!=rate:
                cost_book.persist(c,mid,[[key,before,rate]],'legacy','单店录入',{})
        elif kind in ('fee','feeUndo'):save_fee(c,mid,day,obj,actor)
        else:raise ValueError('未知操作')
def read_book(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('缺少可信店铺账本')
    conn = sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=3)
    conn.row_factory = sqlite3.Row
    return conn


def data(directory=None, expected_mid=None, *, line_costs=None):
    from profit_calc import reconcile
    from incremental_profit import financials, read_cache, refund_records, sku_mapping

    folder = directory or DB.parent
    conn = read_book(directory/'pdd.db' if directory is not None else DB)
    with closing(conn) as c, c:
        # Refunds, sales, coverage and costs must all come from one snapshot.
        c.execute('BEGIN')
        m=shop(c)
        if expected_mid is not None and str(m)!=str(expected_mid):
            raise ValueError('店铺目录与绑定身份不符')
        from source_identity import verify_daily_owners
        verify_daily_owners(c,m)
        result = {k:query(c,sql,m) for k,sql in {
          'promo_days':'select day from promotion_day where mall_id=?',
          'costs':'select sku,since,cents from p_cost where mid=? order by since desc',
          'fees':'select * from p_fee where mid=?',
          'sales':'select * from p_sale where mid=?','refunds':'select * from p_ref where mid=?',
          'loaded':'select * from p_loaded where mid=?'}.items()}
        conflicts=fee_conflicts(c,m)
        if conflicts:result['feeConflicts']=sorted(conflicts)
        if directory is None:
            result['feeRevisions']={}
            if has_table(c,'p_fee_log'):
                for r in c.execute("""SELECT day,revision,undo_of FROM p_fee_log WHERE revision IN
                      (SELECT max(revision) FROM p_fee_log WHERE mid=? GROUP BY day)""",(m,)):
                    result['feeRevisions'][r['day']]=dict(revision=r['revision'],canUndo=r['undo_of'] is None)
        optional = {
            'catalog': (('detail_skus', 'detail_goods'), """
                select s.sku_id sku,s.goods_id,s.spec,g.goods_name name from detail_skus s
                left join detail_goods g using(mall_id,goods_id) where s.mall_id=?"""),
            'daily': (('detail_daily',), 'select state_date day,payload from detail_daily where mall_id=?'),
            'promo': (('detail_promotion',), 'select date day,spend_yuan from detail_promotion where mall_id=?'),
        }
        for key, (tables, sql) in optional.items():
            result[key] = query(c, sql, m) if all(has_table(c, t) for t in tables) else []
        from detail_store import coverage_rows
        result['coverage']=list(coverage_rows(c,m)) if has_table(c,'detail_coverage') else []
        from cost_book import settings
        result['costSettings']=settings(c,m)
        cache = read_cache(folder, m)
        import trade_proof
        proof=trade_proof.lookup(c,folder,m)
        trade_proof.overlay(result,proof)
        result['incremental'] = financials(c, m, folder, cache=cache,proof=proof)
        if cache and directory is not None:
            # Use the same cache generation for the workbench's current-day
            # line items. Historical days must use the verified ledger only.
            from business_ledger import TZ
            today=str(dt.datetime.now(TZ).date())
            result['liveBills']={bid:v for bid,v in cache['bills'].items() if v[0]==today}
        if cache:
            result['refunds'] = refund_records(cache, c)
            mapping = sku_mapping(c, m)
    # Reconcile the export before adding estimates to the browsable line items.
    result.update(reconcile(result,line_costs=line_costs))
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
            estimated = dict(line=sn, sn=sn, day=day, income=amount, sku=sku, goods_id=str(gid or ''),
                             goods=names.get(sku, ''), spec=spec, qty=qty, status='成交估算')
            if prior:
                prior.update(estimated)
            else:
                result['sales'].append(estimated)
    if directory is None:
        result.update(profitReferenceOnly=True,profitNote=REFERENCE_NOTE)
        # The single-shop views receive this endpoint directly and must include
        # per-order charges, dispatch dates and pre-dispatch exemptions too.
        from cost_book import Rates,cost_orders,product_catalog
        lines=[]
        for sale,line in cost_orders(result,Rates(result['costs'],result['costSettings'],isolate_conflicts=True)):
            sale['resolvedCost']=line['cost']
            lines.append(line)
        result['catalog']=product_catalog(result,lines)
    return result
