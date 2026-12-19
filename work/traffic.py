"""Shop traffic trends and per-product daily reports from the merchant data center."""
from contextlib import closing
import datetime as dt
from pathlib import Path
import sqlite3
import time

from business_ledger import connect,dates,stamp,TZ,record,failure,mark
from profit_import import verify_mall
from source_identity import MallMismatch,observed_stamp
from detail_store import report_released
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
        proof=db.execute("""select paid_n,checked from payment_days where mid=? and day=?
                and typeof(paid_n)='integer' and paid_n>=0""",(mid,day)).fetchone()
        if proof and not report_released(day,proof[1],hour=0,as_of=stamp()):proof=None
        if proof and proof[0]>0:return True
        # Zero payments with later deals are possible for a cross-day group.
        if proof and proof[0]==0 and 'payment_orders' in tables:return False
    return 'parts' in tables and bool(db.execute(
        "select 1 from parts where mid=? and day=? limit 1",(mid,day)).fetchone())


def verified_shop_flow(db,mid,first,last):
    """One published UV/PV observation and one matching closed coverage row per shop day."""
    if not db.execute("select 1 from main.sqlite_master where type='table' and name='traffic'").fetchone():
        return {}
    now=stamp()
    rows=db.execute("""select t.day,t.uv,t.stamp,s.stamp from traffic t join source_days s using(mid,day)
        where t.mid=? and t.day between ? and ? and t.gid='' and s.source='traffic'
        and s.status='complete' and s.n=1 and typeof(t.uv)='integer' and typeof(t.pv)='integer'
        and t.uv>=0 and t.pv>=t.uv""",(mid,str(first),str(last)))
    return {d:(uv,checked) for d,uv,seen,ts in rows if (checked:=observed_stamp(ts))
            and checked<=now and report_released(d,seen,as_of=checked)
            and (uv>0 or not payment_activity(db,mid,d))}


def verified_products(db,mid,last):
    """A cached success cannot suppress retries for a lost or outdated product day."""
    now=stamp()
    day=str(last)
    tomorrow=str(dt.date.fromisoformat(day)+dt.timedelta(days=1))
    rows=db.execute("""select c.gid,t.stamp,c.checked from product_checks c join traffic t using(mid,gid)
        where c.mid=? and t.day=? and c.gid<>'' and c.status in ('complete','latest')
        and typeof(t.uv)='integer' and typeof(t.pv)='integer' and typeof(t.sold)='integer'
        and t.uv>=0 and t.pv>=t.uv and t.sold>=0""",(mid,day))
    return {gid for gid,seen,ts in rows if (checked:=observed_stamp(ts))
            and checked[:10]==tomorrow and checked<=now and report_released(day,seen,as_of=checked)}


def _explicit_blank(row):
    fields=('goodsUv','goodsPv','payOrdrGoodsQty','payOrdrCnt','payOrdrAmtCent','payOrdrAmt')
    return all(k in row and row[k] is None for k in fields)


def _explicit_blanks(items,complete,last):
    """Distinguish two explicit null days from a truncated response or an invalid number."""
    if len(items)!=30:return False
    rows={r['statDate']:r for r in items}
    first=last-dt.timedelta(days=1 if complete else 29)
    return (set(rows)==set(dates(last-dt.timedelta(days=29),last))
            and all(_explicit_blank(rows[d]) for d in dates(first,last)))


def blank_checks(db,mid,today,now):
    """Only today's post-release catalog checks can establish an explicit blank."""
    return {gid:seen for gid,ts in db.execute(
        "select gid,checked from product_checks where mid=? and status='blank'",(mid,))
        if (seen:=observed_stamp(ts)) and seen[:10]==today and seen[11:13]>='03' and seen<=now}


def unpublished_products(db,mid,last,matched_days,paid_units,sales):
    """Keep unreported flow distinct from a published zero. Never infer a delisting date."""
    span=dates(last-dt.timedelta(days=1),last)
    if any(d not in matched_days or d not in paid_units for d in span):
        return set()
    tables={r[0] for r in db.execute("select name from main.sqlite_master where type='table'")}
    if not {'product_checks','product_payment'}<=tables:return set()
    today=str(last+dt.timedelta(days=1))
    now=stamp()
    checks=blank_checks(db,mid,today,now)
    if not checks:return set()
    from collect_details import GOODS_PATH
    # Only the current, complete goods + SKU snapshot establishes off-sale status.
    snapshot=None
    if not {'mall_id','kind','status','row_count','id','finished_at'}<={
            r[1] for r in db.execute('pragma mainshop.table_info(detail_runs)')}:return set()
    for kind in ('goods','skus'):
        fields={'mall_id','goods_id','updated_at','source','is_onsale' if kind=='goods' else 'sku_id'}
        if not fields<={r[1] for r in db.execute(f'pragma mainshop.table_info(detail_{kind})')}:return set()
        run=db.execute("""select status,row_count,finished_at from mainshop.detail_runs
            where mall_id=? and kind=? order by id desc limit 1""",(mid,kind)).fetchone()
        if not run or run[0]!='complete' or not run[1]:return set()
        seen=observed_stamp(run[2])
        if not seen or seen[:10]!=today or seen>now or (snapshot and seen!=snapshot):return set()
        snapshot=seen
        count,good=db.execute(f"""select count(*),sum(updated_at=? and source=?) from mainshop.detail_{kind}
            where mall_id=?""",(run[2],GOODS_PATH,mid)).fetchone()
        if count!=run[1] or good!=count:return set()
    off={g for g, in db.execute("""select goods_id from mainshop.detail_goods where mall_id=? and is_onsale=0
              intersect select goods_id from mainshop.detail_skus where mall_id=?""",(mid,mid))}
    result=set()
    for gid in off & checks.keys():
        checked=checks[gid]
        if snapshot>checked:continue
        if any(gid in paid_units[d] or (d,gid) in sales for d in span):continue
        # A product can remain off sale beyond the rolling 30-day window.
        # Require at least one retained publication and the entire current window.
        prior=db.execute("""select day,stamp from traffic where mid=? and gid=? and day<?
            and typeof(uv)='integer' and typeof(pv)='integer' and typeof(sold)='integer'
            and uv>=0 and pv>=uv and sold>=0 order by day desc""",(mid,gid,span[0]))
        if not any(report_released(d,ts,as_of=checked) for d,ts in prior):continue
        first=last-dt.timedelta(days=29)
        window={d:blank for d,ts,blank in db.execute("""select day,stamp,
            uv is null and pv is null and sold is null from traffic
            where mid=? and gid=? and day between ? and ?""",(mid,gid,str(first),str(last)))
            if report_released(d,ts,as_of=checked)}
        if window.keys()!=set(dates(first,last)) or not all(window[d] for d in span):continue
        if db.execute("""select 1 from product_payment where mid=? and gid=? and day in (?,?)""",
                      (mid,gid,*span)).fetchone():continue
        result.add(gid)
    return result


def unpublished_for_retry(directory,db,mid,last):
    """Use the same reconciled payment and sale units as the dashboard, only for blank reports."""
    if not blank_checks(db,mid,str(last+dt.timedelta(days=1)),stamp()):return set()
    from collection_report import report
    try:
        result=report(Path(directory),mid,'')
    except (sqlite3.Error,OSError,ValueError):
        # During the first sync the order tables may not exist yet. No exemption.
        return set()
    if result['last']!=str(last+dt.timedelta(days=1)):return set()
    return set(result['unpublishedProducts'])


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
            if (not delayed and status=='partial' and _explicit_blanks(items,complete,last)
                    and (complete or not db.execute("""select 1 from traffic where mid=? and gid=?
                        and day between ? and ? and (uv is not null or pv is not null or sold is not null) limit 1""",
                        (mid,gid,str(first),str(last))).fetchone())):
                status='blank'
                # A new full response can replace an unusable observation of a
                # blank, but never a published number or a missing field.
                blank={r['statDate'] for r in items if _explicit_blank(r)}
                prior=db.execute("""select day,stamp from traffic where mid=? and gid=? and day between ? and ?
                    and uv is null and pv is null and sold is null""",(mid,gid,str(first),str(last)))
                renew=[(rows[d][-1],mid,gid,d) for d,ts in prior if d in blank
                       and report_released(d,rows[d][-1]) and not report_released(d,ts,as_of=rows[d][-1])]
                db.executemany("update traffic set stamp=? where mid=? and gid=? and day=?",renew)
            db.execute('insert or replace into product_checks values(?,?,?,?)',
                (mid,gid,stamp(),status))
        else:
            record(db,mid,'traffic',complete)
            for day in scope-set(complete):
                db.execute("insert or replace into source_days values(?,?,?,'partial',NULL,NULL,?)",
                           (mid,'traffic',day,stamp()))
    return len(complete)


def adjustment_products(db,mid):
    """A whole product can be excluded only when every sale is a verified monetary unit."""
    from cost_book import adjustment_sale,adjustment_title,link_rules
    from import_conflicts import read
    if not {'mid','sn','day','sku','goods_id','goods','spec','qty','income'}<={
            r[1] for r in db.execute('pragma mainshop.table_info(p_sale)')}:return set()
    if not {'mid','sn','day','sku','gid','spec','qty','received'}<={
            r[1] for r in db.execute('pragma main.table_info(parts)')}:return set()
    candidates={str(r[0]) for r in db.execute("""select distinct goods_id from mainshop.p_sale
        where mid=? and day is not null and qty=income and qty>0 and goods like '%差价%'""",(mid,))
        if str(r[0]).isascii() and str(r[0]).isdigit() and str(r[0]).strip('0')}
    rules=link_rules(db,mid,'mainshop')
    blocked_links={gid for gid,rule in rules.items() if rule is None}
    if rules:
        candidates.update(str(r[0]) for r in db.execute("select distinct goods_id from mainshop.p_sale where mid=? and day is not null",(mid,))
                          if str(r[0]) in rules)
    if not candidates:return set()
    goods={r[1] for r in db.execute('pragma mainshop.table_info(detail_goods)')}
    if not {'mall_id','goods_id','goods_name'}<=goods:return set()
    for gid,name in db.execute('select goods_id,goods_name from mainshop.detail_goods where mall_id=?',(mid,)):
        if str(gid) in candidates and str(gid) not in rules and not adjustment_title(name):candidates.discard(str(gid))
    conflicts=read(db,mid)['orders']
    candidates.difference_update(blocked_links)
    blocked={sn for ids in conflicts.values() for sn in ids}
    from business_ledger import verified_days
    now=stamp()
    closed={d for d,t in verified_days(db,mid,'orders').items() if d<t[:10] and t<=now}
    sales={}
    for sn,day,gid,sku,name,spec,qty,income in db.execute("""select sn,day,goods_id,sku,goods,spec,qty,income
            from mainshop.p_sale where mid=?""",(mid,)):
        gid=str(gid or '')
        if gid not in candidates:continue
        if day not in closed or sn in blocked or not adjustment_sale(sn,sku,gid,name,qty,income,rules.get(gid)) or sn in sales:
            candidates.discard(gid)
            if sn in sales:candidates.discard(sales[sn][1])
            continue
        sales[sn]=(day,gid,str(sku),str(spec or '').strip(),qty,income)
    for sn,day,gid,sku,spec,qty,received in db.execute("""select sn,day,gid,sku,spec,qty,received
            from main.parts where mid=?""",(mid,)):
        gid=str(gid or '')
        if gid not in candidates and sn not in sales:continue
        expected=sales.pop(sn,None)
        if (not expected or type(qty) is not int or type(received) is not int
                or expected!=(day,gid,str(sku),str(spec or '').strip(),qty,received)):
            candidates.discard(gid)
            if expected:candidates.discard(expected[1])
    return candidates-{v[1] for v in sales.values()}


def catalog(directory,mid):
    directory=Path(directory)
    path=(directory/'pdd.db').resolve().as_uri()+'?mode=ro'
    with closing(connect(directory,True)) as db:
        db.execute('attach database ? as mainshop',(path,))
        db.execute('begin')
        excluded=adjustment_products(db,mid)
        return sorted({str(r[0]) for r in db.execute("""select goods_id from mainshop.detail_goods where mall_id=?
            union select goods_id from mainshop.p_sale where mid=? and day>=?""",
            (mid,mid,str(dt.datetime.now(TZ).date()-dt.timedelta(days=89)))) if str(r[0]).isdigit()}-excluded)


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


def _product_rows(data,mid,gid):
    # Check all provided identities before deciding a malformed item is local.
    items=data.get('dayGoodsDetailList') if isinstance(data,dict) else None
    for row in [data,*(items if isinstance(items,list) else ())]:
        if not isinstance(row,dict):continue
        if any(k in row and str(row[k])!=str(v) for k,v in
               (('mallId',mid),('mall_id',mid),('goodsId',gid),('goods_id',gid))):
            raise MallMismatch('商品流量与店铺或商品不符')
        verify_mall(row,mid)
    if not isinstance(items,list) or not all(isinstance(r,dict) and isinstance(r.get('statDate'),str) for r in items):
        raise ValueError('商品流量字段不完整')
    return items


def collect(directory,cdp,mid,*,retry=False,only_shop=False,only_peers=False,only_products=False,gaps_only=False):
    from collect_details import resolve_mall_id,post,EndpointUnavailable
    now=dt.datetime.now(TZ)
    today=now.date()
    waiting=None
    requested=set()
    with closing(connect(directory)) as db:
        ready=set()
        if not only_peers:
            init(db)
            ready=set(verified_shop_flow(db,mid,today-dt.timedelta(days=89),today-dt.timedelta(days=1)))
        peer_enabled=True
        windows=peer_days=0
        for offset in (() if only_products else (0,30,60)):
            # Never request yesterday's placeholder before the 03:00 publication.
            last=peer_daily.published(now)-dt.timedelta(days=offset)
            first=last-dt.timedelta(days=29)
            # Keep traffic's existing 90-day horizon including today. Peer history
            # uses 90 published days and shares the very same three requests.
            due=set() if only_peers else set(dates(max(today-dt.timedelta(days=89),first),last))
            if not only_peers and (retry or offset):
                due-=ready
                if not gaps_only and not offset and now.hour>=3:due.add(str(last))
            try:
                if not offset:peer_daily.init(db)
                peer_due=peer_enabled and peer_daily.missing(db,mid,first,last)
            except Exception:
                if only_peers:raise
                peer_enabled=peer_due=False
                print('同行对标暂不可用，继续核验本店流量',flush=True)
            if not due and not peer_due:continue
            requested.update(due)
            processed=set()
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
                        processed.add(d)
                        seen+=saved
                        if (not saved and selected and day==today-dt.timedelta(days=1)
                                and number(selected[0].get('uv'))==0 and payment_activity(db,mid,d)):
                            waiting='waiting'
                    print('店铺流量',first,last,seen,flush=True)
            except Exception:
                for d in due-ready-processed:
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
        if requested:
            gaps=requested-verified_shop_flow(db,mid,min(requested),max(requested)).keys()
            if gaps and not (waiting and gaps=={str(today-dt.timedelta(days=1))}):
                waiting=dict(remaining=len(gaps),days=sorted(gaps))
        if now.hour<3 or only_shop:return waiting
        ids=catalog(directory,mid)
        first,last=today-dt.timedelta(days=30),today-dt.timedelta(days=1)
        checked=verified_products(db,mid,last)
        if retry:checked.update(unpublished_for_retry(directory,db,mid,last))
        failed=0
        for gid in ids:
            if gid in checked:continue
            try:
                # Check the response envelope in the shared client and the
                # individual product's schema here. A missing list for one
                # product must not trip the endpoint-wide circuit breaker.
                try:
                    data=post(cdp,'新店铺',GOODS,dict(goodsId=int(gid)),lambda x:isinstance(x,dict),mid=mid)
                except (EndpointUnavailable,TimeoutError) as exc:
                    if isinstance(exc,EndpointUnavailable) and exc.kind!='transient':raise
                    data=None
                resolve_mall_id(cdp,[],mid)
                try:
                    items=_product_rows(data,mid,gid)
                    delayed=not matches_latest(items,last)
                    if delayed:
                        items=[r for r in items if str(first)<=r['statDate']<str(last)]
                    save(db,mid,gid,items,first,last,delayed=delayed)
                except MallMismatch:raise
                except ValueError:
                    _failed_product(db,mid,gid,first,last)
                    failed+=1
                time.sleep(.65)
            except Exception:
                _failed_product(db,mid,gid,first,last)
                mark(directory,mid,'product_traffic','error','商品流量未采全，已保留原始数据。')
                raise

        # Re-read the saved product days before certifying the catalog. A check
        # marker by itself cannot prove that all three metrics survived.
        checked=verified_products(db,mid,last)
        unpublished=unpublished_for_retry(directory,db,mid,last).intersection(ids)
        pending=len(set(ids)-checked-unpublished)
        if pending:
            note=(f'其中 {failed} 个商品请求超时或返回异常。' if failed else '')
            mark(directory,mid,'product_traffic','waiting',f'昨日有 {pending} 个商品未披露完整流量或支付件数，等待复查。'+note)
            if not waiting:waiting=dict(productPending=pending,remaining=0)
        else:
            mark(directory,mid,'product_traffic','ok','')
        print('商品流量核验',len(set(ids)&checked),'已下架未披露',len(unpublished),'待复查',pending,flush=True)
        return waiting


def _failed_product(db,mid,gid,first,last):
    with db:
        product_payment_check.mark_stale(db,mid,gid,first,last)
        db.execute('insert or replace into product_checks values(?,?,?,?)',(mid,gid,stamp(),'failed'))
