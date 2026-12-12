"""Collect merchant list snapshots. Retain only operational fields."""
import os,datetime as dt,json,math,sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
DATA=Path(os.environ.get('PDD_ACCOUNT_DIR',ROOT/'work/live-data'))
os.environ.update(PDD_DATA_DIR=str(DATA),PDD_DB_PATH=str(DATA/'pdd.db'),PDD_HEALTH_PATH=str(DATA/'health.json'),PDD_BUG_REPORT='0')
from collect_details import CM,DS,connect_shop,post,resolve_mall_id
TZ=dt.timezone(dt.timedelta(hours=8))

def run():
    """Collect the platform's after-sales list with a stable total, including open cases."""
    from profit_import import connect, save_refunds
    from incremental_profit import midnight
    from contextlib import closing
    shop = CM.find_shop('新店铺')
    c,mid = connect_shop(shop)
    now = dt.datetime.now(TZ)
    today = now.date()
    since = today - dt.timedelta(days=89)
    start, end = midnight(since),int(now.timestamp())
    from business_ledger import connect as open_ledger
    from order_evidence import init
    with closing(open_ledger(DATA)) as evidence:
        init(evidence)
        pending=[dt.date.fromisoformat(day) for day, in evidence.execute(
            """select distinct opened from cases where mid=? and opened<? and day is null
               and status not in ('退款关闭','确认完成补寄','已关闭','已完成') order by opened""",(mid,str(since)))]
    fields = 'id orderSn afterSalesTypeName afterSalesTitle afterSalesStatus closeTime createdAt refundAmount goodsNumber goodsSpec goodsName afterSalesReasonCode afterSalesReasonDesc returnCouponAmount orderAmount'.split()
    try:
        items = {}
        for page in range(1,1001):
            data = post(c,shop['name'],'/mercury/mms/afterSales/queryList',
                        dict(orderByCreatedAtDesc=True,startCreatedTime=start,endCreatedTime=end,
                             pageNumber=page,pageSize=50),
                        lambda x:isinstance(x,dict) and isinstance(x.get('list'),list) and type(x.get('total')) is int)
            if page == 1:
                total = data['total']
            if data['total'] != total:
                raise ValueError('售后分页总数变化')
            for row in data['list']:
                key = str(row.get('id') or '').strip()
                if not key or key in items:
                    raise ValueError('售后分页重复或缺少编号')
                items[key] = {k:row.get(k) for k in fields}
            if len(items) == total:
                break
            if not data['list'] or len(items) > total:
                raise ValueError('售后分页不完整')
        else:
            raise ValueError('售后列表超出本次采集上限')
        resolve_mall_id(c,[],mid)
        with closing(connect()) as db, db:
            db.execute('create table if not exists profit_source(shop integer,kind text,id text,data text,primary key(shop,kind,id))')
            db.executemany('insert or replace into profit_source values(?,?,?,?)',
                           [(mid,'refunds',k,json.dumps(v,ensure_ascii=False)) for k,v in items.items()])
            db.execute('create table if not exists profit_scope(shop integer,kind text,start integer,end integer,total integer,primary key(shop,kind))')
            db.execute('insert or replace into profit_scope values(?,?,?,?,?)',(mid,'refunds',start,end,total))
            # Scope is by application date. Closed-day amounts still need the daily cross-check.
            save_refunds(db,mid,items,str(since),str(today-dt.timedelta(days=1)))
        from order_evidence import persist,cases
        persist(DATA,cases,mid,items,since,today)
        print('售后列表行数',total,flush=True)
        # Refresh the original application dates of unresolved cases that rolled out of the main window.
        for day in pending:
            follow={}
            for page in range(1,1001):
                data=post(c,shop['name'],'/mercury/mms/afterSales/queryList',
                    dict(orderByCreatedAtDesc=True,startCreatedTime=midnight(day),
                         endCreatedTime=midnight(day+dt.timedelta(days=1))-1,pageNumber=page,pageSize=50),
                    lambda x:isinstance(x,dict) and isinstance(x.get('list'),list) and type(x.get('total')) is int)
                if page==1:expected=data['total']
                if data['total']!=expected:raise ValueError('历史售后分页总数变化')
                for row in data['list']:
                    key=str(row.get('id') or '').strip()
                    if not key or key in follow:raise ValueError('历史售后单号缺失或重复')
                    follow[key]={k:row.get(k) for k in fields}
                if len(follow)==expected:break
                if not data['list'] or len(follow)>expected:raise ValueError('历史售后分页未完成')
            else:raise ValueError('历史售后分页超过上限')
            resolve_mall_id(c,[],mid)
            persist(DATA,cases,mid,follow,day,day)
            with closing(connect()) as db,db:
                save_refunds(db,mid,follow,str(day),str(day))
    finally:
        c.close()

if __name__=='__main__':
    run()
