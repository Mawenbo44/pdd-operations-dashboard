"""Shop traffic trends and per-product daily reports from the merchant data center."""
from contextlib import closing
import datetime as dt
import sqlite3
import time

from business_ledger import connect,dates,stamp,TZ,record,failure,mark

MALL = '/sydney/api/mallFlow/queryMallFlowOverViewList'
GOODS = '/sydney/api/goodsDataShow/queryGoodsStat'


def init(db):
    db.executescript("""
      create table if not exists traffic(mid integer,day text,gid text,uv integer,pv integer,sold integer,
        stamp text,primary key(mid,day,gid));
      create table if not exists product_checks(mid integer,gid text,checked text,status text,primary key(mid,gid));
    """)


def number(v):
    return v if type(v) is int and v>=0 else None


def save(db,mid,gid,items,first,last):
    scope=set(dates(first,last))
    rows={}
    for r in items:
        day=dt.date.fromisoformat(r['statDate']).isoformat()
        if day not in scope or day in rows:
            raise ValueError('流量日期重复或超出查询范围')
        uv,pv=(number(r.get(k)) for k in (('goodsUv','goodsPv') if gid else ('uv','pv')))
        if uv is not None and pv is not None and uv>pv:
            raise ValueError('访客数大于浏览量')
        rows[day]=(mid,day,gid,uv,pv,number(r.get('payOrdrGoodsQty')) if gid else None,stamp())
    with db:
        db.executemany("""insert into traffic values(?,?,?,?,?,?,?)
          on conflict(mid,day,gid) do update set uv=coalesce(excluded.uv,traffic.uv),
          pv=coalesce(excluded.pv,traffic.pv),sold=coalesce(excluded.sold,traffic.sold),
          stamp=case when excluded.uv is not null and excluded.pv is not null then excluded.stamp else traffic.stamp end""",
          rows.values())
        complete={day:1 for day,r in rows.items() if None not in r[3:5]}
        if gid:
            db.execute('insert or replace into product_checks values(?,?,?,?)',
                (mid,gid,stamp(),'complete' if len(complete)==len(scope) else 'partial'))
        else:
            record(db,mid,'traffic',complete)
            for day in scope-set(complete):
                db.execute("insert or replace into source_days values(?,?,?,'partial',NULL,NULL,?)",
                           (mid,'traffic',day,stamp()))
    return len(complete)


def catalog(directory,mid):
    with closing(sqlite3.connect((directory/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        return [str(r[0]) for r in db.execute("""select goods_id from detail_goods where mall_id=?
            union select goods_id from p_sale where mid=? and day>=?""",
            (mid,mid,str(dt.datetime.now(TZ).date()-dt.timedelta(days=89)))) if str(r[0]).isdigit()]


def matches_latest(items,last):
    """The platform publishes fixed 30-day windows. Keep the dates it actually returned."""
    days=[dt.date.fromisoformat(r['statDate']) for r in items]
    if not days or len(days)!=len(set(days)) or len(days)>30 or max(days)>last:
        raise ValueError('商品流量日期异常')
    if max(days)<last:return False
    if min(days)<last-dt.timedelta(days=29):raise ValueError('商品流量超出 30 天')
    return True


def collect(directory,cdp,mid,*,retry=False,only_shop=False):
    from collect_details import resolve_mall_id,post,R,_mms_call
    now=dt.datetime.now(TZ)
    today=now.date()
    with closing(connect(directory)) as db:
        init(db)
        ready={d for d, in db.execute("select day from source_days where mid=? and source='traffic' and status='complete' and datetime(stamp,'+8 hours')>=datetime(day,'+27 hours')",(mid,))}
        for offset in (1,31,61):
            last=today-dt.timedelta(days=offset)
            first=max(today-dt.timedelta(days=89),last-dt.timedelta(days=29))
            # Yesterday may be a placeholder zero during the first overnight
            # refresh. Revisit it on the normal morning and midday runs.
            due=set(dates(first,last))
            if retry or offset>1:
                due-=ready
                if offset==1:due.add(str(last))
            if offset==1 and now.hour<3:due.discard(str(last))
            if not due:continue
            try:
                def request():
                    data=_mms_call(cdp,MALL,dict(beginDate=str(first),endDate=str(last)))
                    return {'rows':data} if isinstance(data,list) else data
                ok,data,err=R.run(MALL,request,validate=lambda x:isinstance(x.get('rows'),list) and bool(x['rows']),shop='新店铺')
                if not ok:raise RuntimeError(err['kind']+': 店铺流量不可用')
                # The dashboard returns a fixed 30-day series even for a shorter edge window.
                items=[r for r in data['rows'] if r['statDate'] in due]
                if not items:raise ValueError('未返回指定日期')
                time.sleep(1)
                resolve_mall_id(cdp,[],mid)
                seen=0
                for d in sorted(due):
                    day=dt.date.fromisoformat(d)
                    seen+=save(db,mid,'',[r for r in items if r['statDate']==d],day,day)
                print('店铺流量',first,last,seen,flush=True)
            except Exception:
                for d in due-ready:
                    day=dt.date.fromisoformat(d)
                    failure(db,mid,'traffic',day,day)
                raise
        if now.hour<3 or only_shop:return
        ids=catalog(directory,mid)
        checks={r['gid']:r['checked'] for r in db.execute("select * from product_checks where mid=? and status!='failed'",(mid,))}
        for gid in sorted(ids,key=lambda k:checks.get(k,'')):
            if checks.get(gid,'')[:10]==str(today):continue
            try:
                data=post(cdp,'新店铺',GOODS,dict(goodsId=int(gid)),
                          lambda x:isinstance(x,dict) and isinstance(x.get('dayGoodsDetailList'),list))
                resolve_mall_id(cdp,[],mid)
                if data.get('goodsId') and str(data['goodsId'])!=gid:raise ValueError('商品不符')
                items=data['dayGoodsDetailList']
                if not matches_latest(items,today-dt.timedelta(days=1)):
                    mark(directory,mid,'product_traffic','waiting','商品流量尚未更新至昨日，保留上次结果，待补采。')
                    return
                save(db,mid,gid,items,today-dt.timedelta(days=30),today-dt.timedelta(days=1))
                time.sleep(.65)
            except Exception:
                with db:
                    db.execute('insert or replace into product_checks values(?,?,?,?)',(mid,gid,stamp(),'failed'))
                mark(directory,mid,'product_traffic','error','商品流量未采全，已保留原始数据。')
                raise

        mark(directory,mid,'product_traffic','ok','')
        print('商品流量核验',len(ids),flush=True)
