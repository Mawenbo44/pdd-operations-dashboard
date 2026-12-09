from pathlib import Path
from contextlib import closing
import sqlite3,json,datetime as dt
from decimal import Decimal,InvalidOperation
from collections import defaultdict

import os
DB=Path(os.environ.get('PDD_ACCOUNT_DIR',Path(__file__).resolve().parent/'live-data'))/'pdd.db'
def connect():
    c=sqlite3.connect(DB,timeout=15);c.row_factory=sqlite3.Row;c.execute('pragma journal_mode=PERSIST')
    c.executescript("""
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
    x=Decimal(str(v))
    if not x.is_finite() or abs(x)>100000000 or (x<0 and not signed) or x*100!=int(x*100):raise ValueError('金额最多两位小数，请核对金额范围')
    return int(x*100)
def date(v):return dt.date.fromisoformat(v).isoformat()
def shop(c):
    rows=c.execute('select distinct mall_id from detail_daily where mall_id>0').fetchall()
    if not rows and c.execute("select 1 from sqlite_master where name='sync_snapshot'").fetchone():
        rows=c.execute('select distinct mall_id from sync_snapshot where mall_id>0').fetchall()
    if len(rows)!=1:raise ValueError('需要唯一已核验店铺')
    return rows[0][0]
def query(c,sql,*args):return [dict(r) for r in c.execute(sql,args)]
def save(obj):
    with closing(connect()) as c, c:
        mid=shop(c);day=date(obj['day']);kind=obj['kind']
        if kind=='cost':
            sku=str(obj['sku'])
            if not c.execute('select 1 from detail_skus where mall_id=? and sku_id=? union select 1 from p_sale where mid=? and sku=?',(mid,sku,mid,sku)).fetchone():raise ValueError('SKU 不存在')
            c.execute('insert into p_cost(mid,sku,since,cents) values(?,?,?,?) on conflict(mid,sku,since) do update set cents=excluded.cents',(mid,sku,day,cash(obj['cost'])))
        elif kind=='fee':c.execute('insert or replace into p_fee values(?,?,?)',(mid,day,cash(obj['amount'],True)))
        else:raise ValueError('未知操作')
def data():
    with closing(connect()) as c, c:
        m=shop(c)
        return {k:query(c,sql,m) for k,sql in {
          'catalog':"""select s.sku_id sku,s.spec,g.goods_name name from detail_skus s left join detail_goods g using(mall_id,goods_id) where s.mall_id=?""",
          'daily':'select state_date day,payload from detail_daily where mall_id=?',
          'promo':'select date day,spend_yuan from detail_promotion where mall_id=?',
          'costs':'select sku,since,cents from p_cost where mid=? order by since desc',
          'fees':'select * from p_fee where mid=?',
          'sales':'select * from p_sale where mid=?','refunds':'select * from p_ref where mid=?',
          'loaded':'select * from p_loaded where mid=?'}.items()}


