"""Shop traffic trends and per-product daily reports from the merchant data center."""
from contextlib import closing
import datetime as dt
import sqlite3
import time

from business_ledger import connect,dates,stamp,TZ,record,failure,mark
from profit_import import verify_mall
import peer_daily
import product_payment_check

MALL = '/sydney/api/mallFlow/queryMallFlowOverViewList'
GOODS = '/sydney/api/goodsDataShow/queryGoodsStat'


def init(db):
    db.executescript("""
      create table if not exists traffic(mid integer,day text,gid text,uv integer,pv integer,sold integer,
        stamp text,primary key(mid,day,gid));
      create table if not exists product_checks(mid integer,gid text,checked text,status text,primary key(mid,gid));
    """)
    product_payment_check.init(db)


def number(v):
    return v if type(v) is int and v>=0 else None


def payment_activity(db,mid,day):
    """A zero visitor placeholder cannot describe a shop with actual payments."""
    tables={r[0] for r in db.execute("select name from main.sqlite_master where type='table'")}
    if 'product_payment' in tables and db.execute("""select 1 from product_payment
            where mid=? and day=? and (orders>0 or qty>0 or amount_cent>0) limit 1""",(mid,day)).fetchone():
        return True
    if 'traffic' in tables and db.execute("""select 1 from traffic
            where mid=? and day=? and gid<>'' and sold>0 limit 1""",(mid,day)).fetchone():
        return True
    if 'payment_orders' in tables:
        if db.execute("select 1 from payment_orders where mid=? and paid_at>=? and paid_at<? limit 1",
                      (mid,day,str(dt.date.fromisoformat(day)+dt.timedelta(days=1)))).fetchone():
            return True
    if 'payment_days' in tables:
        proof=db.execute("""select paid_n from payment_days where mid=? and day=?
                and typeof(paid_n)='integer' and paid_n>=0
                and datetime(checked,'+8 hours')>=datetime(day,'+1 day')
                and datetime(checked)<=datetime(?)""",(mid,day,stamp())).fetchone()
        if proof and proof[0]>0:return True
        # Zero payments with later deals are possible for a cross-day group.
        if proof and proof[0]==0 and 'payment_orders' in tables:return False
    return 'parts' in tables and bool(db.execute(
        "select 1 from parts where mid=? and day=? limit 1",(mid,day)).fetchone())


def verified_shop_flow(db,mid,first,last):
    """One published UV/PV observation and one matching closed coverage row per shop day."""
    if not db.execute("select 1 from main.sqlite_master where type='table' and name='traffic'").fetchone():
        return {}
    rows=db.execute("""select t.day,t.uv,s.stamp from traffic t join source_days s using(mid,day)
        where t.mid=? and t.day between ? and ? and t.gid='' and s.source='traffic'
        and s.status='complete' and s.n=1 and typeof(t.uv)='integer' and typeof(t.pv)='integer'
        and t.uv>=0 and t.pv>=t.uv
        and datetime(t.stamp,'+8 hours')>=datetime(t.day,'+27 hours')
        and datetime(s.stamp)>=datetime(t.stamp) and datetime(s.stamp)<=datetime(?)""",
        (mid,str(first),str(last),stamp()))
    return {d:(uv,checked) for d,uv,checked in rows if uv>0 or not payment_activity(db,mid,d)}


def verified_products(db,mid,last):
    """A cached success cannot suppress retries for a lost or outdated product day."""
    return {gid for gid, in db.execute("""select c.gid from product_checks c join traffic t using(mid,gid)
        where c.mid=? and t.day=? and c.gid<>'' and c.status in ('complete','latest')
        and typeof(t.uv)='integer' and typeof(t.pv)='integer' and typeof(t.sold)='integer'
        and t.uv>=0 and t.pv>=t.uv and t.sold>=0
        and datetime(t.stamp,'+8 hours')>=datetime(t.day,'+27 hours')
        and datetime(c.checked)>=datetime(t.stamp) and datetime(c.checked)<=datetime(?)
        and date(c.checked,'+8 hours')=date(t.day,'+1 day')""",(mid,str(last),stamp()))}


def save(db,mid,gid,items,first,last,*,delayed=False):
    scope=set(dates(first,last))
    if gid:items=list(items)
    rows={}
    for r in items:
        verify_mall(r,mid)
        day=dt.date.fromisoformat(r['statDate']).isoformat()
        if day not in scope or day in rows:
            raise ValueError('流量日期重复或超出查询范围')
        uv,pv=(number(r.get(k)) for k in (('goodsUv','goodsPv') if gid else ('uv','pv')))
        if uv is not None and pv is not None and uv>pv:
            raise ValueError('访客数大于浏览量')
        # A missing half of a UV/PV pair cannot describe a coherent observation.
        if None in (uv,pv):
            uv=pv=None
        if not gid and uv==0 and payment_activity(db,mid,day):
            # Leave the original observation intact. A later sync will see
            # partial coverage and request the day again.
            uv=pv=None
        rows[day]=(mid,day,gid,uv,pv,number(r.get('payOrdrGoodsQty')) if gid else None,stamp())
    with db:
        db.executemany("""insert into traffic values(?,?,?,?,?,?,?)
          on conflict(mid,day,gid) do update set uv=excluded.uv,pv=excluded.pv,
          sold=excluded.sold,stamp=excluded.stamp
          where excluded.uv is not null and excluded.pv is not null
            and (?=0 or traffic.uv is null or traffic.pv is null or traffic.sold is null)
            and (excluded.gid='' or excluded.sold is not null or traffic.sold is null
                 or traffic.uv>traffic.pv)""",
          ((*row,int(delayed)) for row in rows.values()))
        complete={day:1 for day,r in rows.items() if None not in (r[3:6] if gid else r[3:5])}
        if gid:
            product_payment_check.save(db,mid,gid,items,first,last,delayed=delayed)
            # Inactive goods often have 29 blank historical rows. Make retries
            # depend on the requested last day, independently of older gaps.
            status='partial' if delayed else 'complete' if len(complete)==len(scope) else 'latest' if str(last) in complete else 'partial'
            db.execute('insert or replace into product_checks values(?,?,?,?)',
                (mid,gid,stamp(),status))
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
    if (max(days)-min(days)).days>=30:raise ValueError('商品流量超出 30 天')
    if max(days)<last:return False
    if min(days)<last-dt.timedelta(days=29):raise ValueError('商品流量超出 30 天')
    return True


def _mall_rows(cdp,mid,first,last,*,optional):
    from collect_details import resolve_mall_id,R,_mms_call
    def request():
        data=_mms_call(cdp,MALL,dict(beginDate=str(first),endDate=str(last)))
        return {'rows':data} if isinstance(data,list) else data

    # Session changes are never optional, even for a peer-only window.
    resolve_mall_id(cdp,[],mid)
    try:
        ok,data,err=R.run(MALL,request,validate=lambda x:isinstance(x.get('rows'),list) and bool(x['rows']),shop='新店铺')
        if not ok:raise RuntimeError(err['kind']+': 店铺流量不可用')
    except Exception:
        if not optional:raise
        print('同行补采暂不可用，保留已有数据',flush=True)
        return None
    time.sleep(1)
    resolve_mall_id(cdp,[],mid)
    verify_mall(data,mid)
    for item in data['rows']:
        verify_mall(item,mid)
    return data['rows']


def collect(directory,cdp,mid,*,retry=False,only_shop=False,only_peers=False):
    from collect_details import resolve_mall_id,post
    now=dt.datetime.now(TZ)
    today=now.date()
    waiting=None
    with closing(connect(directory)) as db:
        ready=set()
        if not only_peers:
            init(db)
            ready=set(verified_shop_flow(db,mid,today-dt.timedelta(days=89),today-dt.timedelta(days=1)))
        peer_enabled=True
        windows=peer_days=0
        for offset in (0,30,60):
            # Never request yesterday's placeholder before the 03:00 publication.
            last=peer_daily.published(now)-dt.timedelta(days=offset)
            first=last-dt.timedelta(days=29)
            # Keep traffic's existing 90-day horizon including today. Peer history
            # uses 90 published days and shares the very same three requests.
            due=set() if only_peers else set(dates(max(today-dt.timedelta(days=89),first),last))
            if not only_peers and (retry or offset):
                due-=ready
                if not offset and now.hour>=3:due.add(str(last))
            try:
                if not offset:peer_daily.init(db)
                peer_due=peer_enabled and peer_daily.missing(db,mid,first,last)
            except Exception:
                if only_peers:raise
                peer_enabled=peer_due=False
                print('同行对标暂不可用，继续核验本店流量',flush=True)
            if not due and not peer_due:continue
            try:
                rows=_mall_rows(cdp,mid,first,last,optional=not due and not only_peers)
                if rows is None:
                    peer_enabled=False
                    continue
                if due:
                    items=[r for r in rows if r['statDate'] in due]
                    if not items:raise ValueError('未返回指定日期')
                    seen=0
                    for d in sorted(due):
                        day=dt.date.fromisoformat(d)
                        selected=[r for r in items if r['statDate']==d]
                        saved=save(db,mid,'',selected,day,day)
                        seen+=saved
                        if (not saved and selected and day==today-dt.timedelta(days=1)
                                and number(selected[0].get('uv'))==0 and payment_activity(db,mid,d)):
                            waiting='waiting'
                    print('店铺流量',first,last,seen,flush=True)
            except Exception:
                for d in due-ready:
                    day=dt.date.fromisoformat(d)
                    failure(db,mid,'traffic',day,day)
                raise
            if peer_enabled:
                try:
                    peer_days+=peer_daily.save(db,mid,rows,first,last)
                    windows+=1
                except Exception:
                    if only_peers:raise
                    print('同行对标未通过校验，保留已有数据',first,last,flush=True)
        if only_peers:return {'windows':windows,'days':peer_days}
        if now.hour<3 or only_shop:return waiting
        ids=catalog(directory,mid)
        pending=0
        first,last=today-dt.timedelta(days=30),today-dt.timedelta(days=1)
        checked=verified_products(db,mid,last)
        for gid in ids:
            if gid in checked:continue
            try:
                data=post(cdp,'新店铺',GOODS,dict(goodsId=int(gid)),
                          lambda x:isinstance(x,dict) and isinstance(x.get('dayGoodsDetailList'),list),mid=mid)
                resolve_mall_id(cdp,[],mid)
                items=data['dayGoodsDetailList']
                # Even a delayed window must belong to the requested shop and product.
                if any(k in row and str(row[k])!=str(v) for row in [data,*items]
                       for k,v in (('mallId',mid),('mall_id',mid),('goodsId',gid),('goods_id',gid))):
                    raise ValueError('商品流量与店铺或商品不符')
                if not matches_latest(items,last):
                    # A delayed 30-day response still contains prior published
                    # days. Fill holes only, and keep the latest day pending.
                    overlap=[r for r in items if str(first)<=r['statDate']<str(last)]
                    save(db,mid,gid,overlap,first,last,delayed=True)
                    pending+=1
                else:
                    save(db,mid,gid,items,first,last)
                    if db.execute('select status from product_checks where mid=? and gid=?',(mid,gid)).fetchone()[0]=='partial':
                        pending+=1
                time.sleep(.65)
            except Exception:
                with db:
                    product_payment_check.mark_stale(db,mid,gid,first,last)
                    db.execute('insert or replace into product_checks values(?,?,?,?)',(mid,gid,stamp(),'failed'))
                mark(directory,mid,'product_traffic','error','商品流量未采全，已保留原始数据。')
                raise

        if pending:
            mark(directory,mid,'product_traffic','waiting',f'昨日有 {pending} 个商品未披露完整流量或支付件数，等待复查。')
        else:
            mark(directory,mid,'product_traffic','ok','')
        print('商品流量核验',len(ids)-pending,'待复查',pending,flush=True)
        return waiting
