"""Read-only catalog/promotion adapters plus passive order-response capture."""
import argparse
import datetime as dt
import json
import math
import os
import sqlite3
from pathlib import Path
import sys
import time
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT / 'work/skills/pdd-sync-shop/scripts'))
import chrome_manager as CM
from cdp_collect import CDP, _mms_call, find_pdd_page, resolve_mall_id
import resilience as R
import detail_store as DS
from source_identity import verify_mall, MallMismatch

GOODS_PATH = '/vodka/v2/mms/query/display/mall/goodsList'
PROMOTION_PATH = '/mms-gateway/venus/api/goods/promotion/v3/list'
CREATIVE_PATH = '/mms-gateway/goodsPromotionQuery/list/v3/creativeJoinReportRefined'
DAILY_PATH = '/sydney/api/mallTrade/queryMallTradeList'
TZ = dt.timezone(dt.timedelta(hours=8))
PROMOTION_BACKFILL_LIMIT = 7


def unwrap(value, *, mid=None):
    for _ in range(4):
        if not isinstance(value,dict):
            break
        if mid is not None:
            verify_mall(value,mid)
        if isinstance(value.get('result'),dict):
            value = value['result']
        elif isinstance(value.get('data'),dict):
            value = value['data']
        else:
            break
    else:
        if mid is not None:
            verify_mall(value,mid)
    return value


class EndpointUnavailable(RuntimeError):
    """Expose the retry category without leaking the platform response."""
    def __init__(self,kind):
        self.kind=kind
        super().__init__(f'{kind}: endpoint unavailable; see local health state')


def post(cdp, shop, endpoint, body, validate, *, mid):
    ok, data, error = R.run(endpoint, lambda: _mms_call(cdp,endpoint,body),
                             validate=lambda r: validate(unwrap(r)), shop=shop)
    if not ok:
        # Never persist the raw body or exception, which may contain credentials.
        raise EndpointUnavailable(error['kind'])
    time.sleep(0.7)
    return unwrap(data,mid=mid)


def catalog(cdp, shop, mid, *, photos=None):
    goods = {}
    for sale in (1,0):
        total = None
        seen = set()
        for page in range(1,61):
            data = post(cdp,shop,GOODS_PATH,{'page':page,'size':50,'is_onsale':sale},
                        lambda r: isinstance(r,dict) and isinstance(r.get('goods_list'),list) and isinstance(r.get('total'),int),mid=mid)
            if type(data['total']) is not int or data['total'] < 0:
                raise ValueError('Invalid catalog total')
            if total is not None and total != data['total']:
                raise ValueError('Catalog changed during pagination; previous snapshot retained')
            total = data['total']
            before = len(seen)
            for g in data['goods_list']:
                verify_mall(g,mid)
                if isinstance(g.get('sku_list'),list):
                    for sku in g['sku_list']:
                        verify_mall(sku,mid)
                gid = g.get('id')
                if not gid or g.get('is_onsale') not in (sale,bool(sale)):
                    raise ValueError('Catalog ID/status schema mismatch')
                if str(gid) in goods:
                    raise ValueError('Catalog item repeated during pagination')
                goods[str(gid)] = g
                seen.add(str(gid))
            if len(seen) == total:
                break
            if len(seen) > total or len(seen) == before or not data['goods_list']:
                raise ValueError('Catalog pagination incomplete; previous snapshot retained')
        else:
            raise ValueError('Catalog exceeds safe page limit; previous snapshot retained')
    rows, skus = [], []
    sku_complete = True
    for g in goods.values():
        def price(field,g=g):
            raw = g.get(field)
            return (raw[0] / 100) if isinstance(raw,list) and raw and isinstance(raw[0],(float,int)) else None
        gid = str(g['id'])
        if photos is not None:
            import launch_media
            link=launch_media.photo(g)
            if link:
                sold=g.get('sold_quantity_for_thirty_days')
                photos.append(dict(gid=gid,title=str(g.get('goods_name') or ''),url=link,
                                   sold=sold if type(sold) is int else 0,active=bool(g.get('is_onsale'))))
        rows.append(dict(goods_id=gid,goods_name=g.get('goods_name'),is_onsale=int(bool(g.get('is_onsale'))),
                         quantity=g.get('quantity'),price_yuan=price('sku_price'),group_price_yuan=price('sku_group_price'),
                         sold_30d=g.get('sold_quantity_for_thirty_days')))
        if not isinstance(g.get('sku_list'),list) or not g['sku_list']:
            sku_complete = False
            continue
        for sku in g.get('sku_list') or []:
            if not sku.get('skuId'):
                sku_complete = False
                continue
            skus.append(dict(goods_id=gid,sku_id=str(sku['skuId']),spec=sku.get('spec') or sku.get('newSpec'),
                             quantity=sku.get('skuQuantity'),price_yuan=sku['normalPrice']/100 if isinstance(sku.get('normalPrice'),(int,float)) else None,
                             group_price_yuan=sku['groupPrice']/100 if isinstance(sku.get('groupPrice'),(int,float)) else None))
    return rows, skus, sku_complete


def metric(report, key, yuan=False):
    item = report.get(key)
    if not isinstance(item,dict):
        return None
    if yuan and item.get('unit') != 'YUAN' and item.get('unitCode') != 'YUAN':
        return None
    value = item.get('value')
    try:
        if isinstance(value,bool) or value is None:
            return None
        value = float(value)
        return value if math.isfinite(value) and value >= 0 else None
    except (ValueError,TypeError):
        return None


def valid_promotion_page(data):
    if not isinstance(data,dict) or type(data.get('totalAdNum')) is not int:
        return False
    total = data['totalAdNum']
    ads = data.get('adInfos')
    # The merchant page returns a nullable list for shops without ads.
    # An error, missing total or missing nonempty list cannot certify zero.
    if data.get('success') is False or total < 0 or 'adInfos' not in data:
        return False
    return (ads is None or ads==[]) if total==0 else isinstance(ads,list) and bool(ads)


def promotions(cdp,shop,mid,start,end,creatives_needed=True,*,include_creatives=True):
    result = []
    day = start
    while day <= end:
        date = day.isoformat()
        seen, total = {}, None
        for page in range(1,101):
            body = dict(clientType=1,blockType=3,withTagsInfo=True,beginDate=date,endDate=date,
                        pageNumber=page,pageSize=50,sortBy=9999,orderBy=9999,filter={},scenesMode=1,
                        showGoodsPromotionHistoryReport=False)
            data = post(cdp,shop,PROMOTION_PATH,body,valid_promotion_page,mid=mid)
            if not valid_promotion_page(data):
                raise ValueError('Invalid promotion response')
            if total is not None and total != data['totalAdNum']:
                raise ValueError('Promotion total changed during pagination')
            total = data['totalAdNum']
            before = len(seen)
            for ad in data.get('adInfos') or []:
                verify_mall(ad,mid)
                if str(ad.get('mallId')) != str(mid) or not ad.get('adId') or not ad.get('goodsId'):
                    raise ValueError('Promotion identity mismatch')
                if str(ad['adId']) in seen:
                    raise ValueError('Promotion repeated during pagination')
                seen[str(ad['adId'])] = ad
            if len(seen) == total:
                break
            if len(seen) > total or len(seen) == before:
                raise ValueError('Promotion pagination incomplete')
        else:
            raise ValueError('Promotion page limit reached')
        for ad in seen.values():
            r = ad.get('reportInfo') or {}
            if not creatives_needed:
                result.append(metric(r,"spend",True))
                continue
            creatives = None
            if include_creatives:
                try:
                    creative = post(cdp,shop,CREATIVE_PATH,dict(adId=ad['adId'],startDate=date,endDate=date,
                                      orderBy=6,sortBy=0,clientType=1,blockType=4),
                                    lambda x: isinstance(x,dict) and isinstance(x.get('creativeListForDisplay'),list),mid=mid)
                    if str(creative.get('mallId'))!=str(mid):
                        raise MallMismatch('推广创意店铺不符')
                    for item in creative['creativeListForDisplay']:
                        verify_mall(item,mid)
                    # Only retain business metrics/creative IDs, not arbitrary response fields.
                    creatives = [dict(creative_id=str(x.get('creativeId') or ''),report=x.get('reportInfo'))
                                 for x in creative['creativeListForDisplay']]
                except RuntimeError as exc:
                    if not str(exc).startswith("transient:"):
                        raise
            result.append(dict(date=date,ad_id=str(ad['adId']),goods_id=str(ad['goodsId']),ad_name=ad.get('adName'),
                               spend_yuan=metric(r,'spend',True),gmv_yuan=metric(r,'gmv',True),
                               order_count=metric(r,'orderNum'),impressions=metric(r,'impressionCnt'),clicks=metric(r,'clickCnt'),
                               roi=metric(r,'orderSpendRoiUnified'),creative_json=json.dumps(creatives,ensure_ascii=False) if creatives is not None else None))
        day += dt.timedelta(days=1)
    return result


def connect_shop(shop):
    CM.ensure_chrome(shop)
    page = find_pdd_page(shop['cdp_port'])
    if not page:
        raise ValueError('No merchant page available')
    if urlparse(page['url']).hostname != 'mms.pinduoduo.com':
        raise ValueError('Unexpected merchant host')
    cdp = CDP(page['webSocketDebuggerUrl'])
    try:
        deadline = time.monotonic()+20
        while not cdp.eval('Boolean(window.__mms?.fetch?.post)'):
            if time.monotonic() >= deadline:
                raise ValueError('Merchant request client not ready; login may be required')
            time.sleep(0.5)
        mid = resolve_mall_id(cdp,[],shop.get('mall_id'))
        return cdp,mid
    except Exception:
        cdp.close()
        raise


def _daily_windows(cdp, shop, mid, c, days, end, *, targeted=False):
    """Request historical windows, accepting only dates actually in each response."""
    outstanding = set(days)
    states = {}
    exclusive = targeted
    today = dt.datetime.now(TZ).date()
    while outstanding:
        if states:
            time.sleep(1.3)
        anchor = max(outstanding)
        window = {day for day in outstanding if (anchor-day).days < 30}
        query_date = min(today,anchor+dt.timedelta(days=1)) if exclusive else anchor
        try:
            data = post(cdp,shop,DAILY_PATH,dict(queryType=2,queryDate=query_date.isoformat()),
                        lambda r: isinstance(r,dict) and isinstance(r.get('dayList'),list),mid=mid)
            rows = []
            for row in data['dayList']:
                verify_mall(row,mid)
                day = dt.date.fromisoformat(row['stateDate'])
                # Keep the normal platform window on a quick sync. For historical
                # requests ignore repeated latest-day lists or unrelated dates.
                if day in outstanding or (not targeted and anchor == end and 0 <= (end-day).days < 30):
                    rows.append(row)
            resolve_mall_id(cdp,[],mid)
            saved = DS.save_daily(c,mid,rows)
        except Exception:
            DS.mark_days(c,mid,'daily',window,'日报读取未完成，保留上次数据')
            raise
        returned = {dt.date.fromisoformat(k) for k in saved}
        if not exclusive and returned and max(returned)==anchor-dt.timedelta(days=1):
            # Some daily lists only contain dates strictly before queryDate.
            exclusive = True
            if anchor < today:
                window.discard(anchor)
        absent = window-returned
        DS.mark_days(c,mid,'daily',absent,'平台未返回该日期的日报','partial')
        states.update({dt.date.fromisoformat(k):v for k,v in saved.items()})
        states.update(dict.fromkeys(absent,'partial'))
        outstanding -= window | returned
    return states


def _promotion_days(cdp, shop, mid, c, days):
    states = {}
    count = 0
    errors = 0
    today = dt.datetime.now(TZ).date()
    for i,day in enumerate(sorted(days,reverse=True)):
        try:
            if i:
                time.sleep(1.3)
            rows = promotions(cdp,shop,mid,day,day,
                              include_creatives=day >= today-dt.timedelta(days=1))
            resolve_mall_id(cdp,[],mid)
            complete = DS.save_promotion_day(c,mid,day,rows,PROMOTION_PATH)
            states[day] = 'complete' if complete else 'partial'
            if complete:
                count += len(rows)
            errors = 0
        except Exception as exc:
            limited = str(exc).startswith(('frequency:', 'cooldown:'))
            reason = '平台限频或冷却中，已暂停补采，保留上次数据' if limited else '推广读取未完成，保留上次数据'
            DS.mark_days(c,mid,'promotion',[day],reason)
            states[day] = 'failed'
            errors += 1
            # A single bad date need not prevent other dates from being repaired.
            # Stop on platform or identity errors and repeated failures.
            if isinstance(exc,MallMismatch) or errors >= 3 or str(exc).startswith(('frequency:', 'auth:', 'drift:', 'cooldown:',
                                                    'mall_id_mismatch','missing_or_conflicting_mall_id',
                                                    'Promotion identity mismatch')):
                raise
    return states, count


def reconciled_daily(c,mid):
    """Use only independent evidence already accepted by the dashboard."""
    folder=os.getenv('PDD_ACCOUNT_DIR')
    if not folder:return set()
    import trade_proof
    try:
        return {dt.date.fromisoformat(d) for d,item in trade_proof.lookup(c,folder,mid).items()
                if item.get('complete')}
    except (sqlite3.Error,ValueError,KeyError,TypeError,OSError):
        return set()


def collect_one(shop,start,end,backfill=False,*,backfill_days=0,daily=False):
    c = DS.connect()
    result = dict(shop=shop['name'],mall_id=shop.get('mall_id'),sections={})
    cdp = None
    try:
        cdp,mid = connect_shop(shop)
        result['mall_id'] = mid
        kinds = ('promotion',) if backfill else ('daily','goods','promotion')
        for kind in kinds:
            scope = '在售及下架商品'
            try:
                if kind=='goods':
                    photos=[]
                    rows,skus,complete = catalog(cdp,shop['name'],mid,photos=photos)
                    resolve_mall_id(cdp,[],mid)
                    complete = DS.save_catalog(c,mid,rows,skus,complete,GOODS_PATH,scope)
                    if photos and complete and os.getenv('PDD_ACCOUNT_DIR'):
                        try:
                            import launch_media
                            launch_media.refresh(Path(os.environ['PDD_ACCOUNT_DIR']),mid,photos)
                        except (ValueError,OSError,sqlite3.Error,TypeError):
                            pass  # Optional photo library must not affect verified inventory.
                    result['sections'][kind] = dict(ok=complete,rows=len(rows),skus=len(skus))
                else:
                    days = DS.pending_days(c,mid,kind,start,end,backfill_days,gaps_only=backfill or daily)
                    if kind=='daily' and days and (backfill_days or daily):
                        days -= {day for day in reconciled_daily(c,mid) if daily or day<start}
                    remaining = 0
                    if kind=='promotion':
                        if not backfill and os.getenv('PDD_ACCOUNT_DIR'):
                            # A manual list backfill still requests list data explicitly.
                            from business_ledger import closed_ad_reports
                            verified = closed_ad_reports(os.environ['PDD_ACCOUNT_DIR'],mid,
                                                         dt.datetime.now(TZ).date(),goods=True)
                            days = {day for day in days if str(day) not in verified}
                        # New dates first, then retry the least recently attempted.
                        # A permanently unavailable day cannot block older gaps.
                        due = sorted((d for d in days if backfill or d<start),reverse=True)
                        attempts = dict(c.execute("""SELECT day,updated_at FROM detail_coverage
                                                   WHERE mall_id=? AND kind='promotion'""",(mid,)))
                        due.sort(key=lambda d:attempts.get(d.isoformat(),''))
                        deferred = due[PROMOTION_BACKFILL_LIMIT:]
                        days.difference_update(deferred)
                        remaining = len(deferred)
                    if not days:
                        result['sections'][kind] = dict(ok=True,rows=0,pending=[],remaining=0)
                        continue
                    scope = f'{min(days)} 至 {end}，本次请求 {len(days)} 天'
                    if kind=='daily':
                        # A shop may renew its login before the platform's 03:00 release.
                        # Do not accept a placeholder or replace an earlier observation.
                        wait = {d for d in days if daily and not DS.report_released(str(d),DS.now())}
                        states = _daily_windows(cdp,shop['name'],mid,c,days-wait,end,targeted=daily)
                        states.update(dict.fromkeys(wait,'partial'))
                        # Recheck against the new snapshot, never reuse pre-refresh proof.
                        if any(s=='partial' for s in states.values()):
                            for day in reconciled_daily(c,mid):
                                if day not in wait and states.get(day)=='partial':states[day]='complete'
                        count = sum(s=='complete' for s in states.values())
                    else:
                        states,count = _promotion_days(cdp,shop['name'],mid,c,days)
                    gaps = sorted(day for day,s in states.items() if s!='complete')
                    gap_dates = [day.isoformat() for day in gaps]
                    message = f'待核 {len(gaps)} 天，含 ' + '、'.join(gap_dates[-5:]) if gaps else ''
                    if remaining:
                        message += f' 尚有 {remaining} 天推广待后续同步补采'
                    DS.record_run(c,mid,kind,'partial' if gaps or remaining else 'complete',count,scope,message)
                    # Today's daily statement often hasn't closed yet. It stays
                    # visibly pending and must not be used for a settled profit.
                    ok = not remaining and (not gaps or (kind=='daily' and gaps==[dt.datetime.now(TZ).date()]))
                    result['sections'][kind]=dict(ok=ok,rows=count,pending=gap_dates,remaining=remaining)
            except Exception as exc:
                # Preserve valid previous data and expose source coverage separately.
                DS.record_failure(c,mid,kind,str(exc),scope)
                if kind=='goods':
                    DS.record_failure(c,mid,'skus','商品与规格未完成同步',scope)
                result['sections'][kind]={'ok':False,'reason':str(exc)}
                if isinstance(exc,MallMismatch) or str(exc).startswith(('frequency:','auth:','mall_id_mismatch','missing_or_conflicting_mall_id')):
                    break
    except Exception as exc:
        result['error']=str(exc)
    finally:
        if cdp:
            cdp.close()
        c.close()
    result['ok']=not result.get('error') and len(result['sections'])==(1 if backfill else 3) and all(x['ok'] for x in result['sections'].values())
    return result


def pending_yesterday_only(result,now):
    """Only the previous day can be rechecked against downstream evidence."""
    if result.get('error') or result.get('ok'):return False
    sections=result.get('sections',{})
    if set(sections)!={'daily','goods','promotion'}:return False
    if any(not sections[k].get('ok') or sections[k].get('remaining') for k in ('goods','promotion')):
        return False
    daily=sections['daily']
    today=now.date()
    yesterday=str(today-dt.timedelta(days=1))
    pending=set(daily.get('pending',()))
    return (not daily.get('reason') and not daily.get('remaining') and yesterday in pending
            and pending<={yesterday,str(today)})


def awaiting_yesterday(result,now):
    return now.hour<3 and pending_yesterday_only(result,now)


def parse_order_rows(value, *, mid=None):
    """Recognize actual order response rows without guessing currency units."""
    output={}
    def walk(node,depth=0):
        if depth>8:
            return
        if isinstance(node,list):
            for item in node:
                walk(item,depth+1)
        elif isinstance(node,dict):
            if mid is not None:
                verify_mall(node,mid)
            sn=node.get('order_sn') or node.get('orderSn')
            date=node.get('order_time') or node.get('orderTime') or node.get('created_at')
            if sn and date:
                try:
                    if isinstance(date,(int,float)):
                        seconds=date/1000 if date>10**12 else date
                        date=dt.datetime.fromtimestamp(seconds,dt.timezone(dt.timedelta(hours=8))).isoformat()
                    else:
                        dt.datetime.fromisoformat(str(date))
                    output[str(sn)]=dict(order_sn=str(sn),order_time=str(date),goods_id=node.get('goods_id') or node.get('goodsId'),
                                         goods_name=node.get('goods_name') or node.get('goodsName'),status=str(node.get('order_status',node.get('orderStatus',''))),
                                         paid_yuan=node.get('paid_yuan'),refund_yuan=node.get('refund_yuan'))
                except (ValueError,OverflowError,OSError):
                    pass
            else:
                for v in node.values():
                    if isinstance(v,(dict,list)):
                        walk(v,depth+1)
    walk(value)
    return list(output.values())


JS=r"""(()=>{const out=[];let last=null;
for(const tr of document.querySelectorAll('tr')){
 const text=tr.innerText;
 const sn=text.match(/\b\d{6}-\d{12,}\b/);
 if(sn && tr.cells.length===2){last={order_sn:sn[0],order_time:text.match(/20\d\d-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?/)?.[0]};out.push(last);}
 if(!last)continue;
 const table=tr.closest('table'),labels=[...document.querySelectorAll('tr')].map(row=>[...row.querySelectorAll('th')].map(c=>c.innerText.trim())).find(a=>a.includes('实收金额(元)'))||[],cells=[...tr.cells];
 if(cells.length!==8 && cells.length!==9)continue;
 const expanded=cells.flatMap(c=>Array(c.colSpan).fill(c)); if(expanded.length!==labels.length)continue; const val=k=>expanded[labels.indexOf(k)]?.innerText.trim();
 const paid=val('实收金额(元)'),qty=val('数量');
 if(/^\d+(\.\d+)?$/.test(paid)) last.paid_yuan=Number(paid);
 if(/^\d+$/.test(qty)) last.quantity=Number(qty);
 if(val('订单/售后状态')) last.status=val('订单/售后状态').slice(0,70);
}
return out})()"""

def capture_orders(shop,seconds):
    """Passive CDP Network observation; no replay of unverified order endpoints."""
    cdp,mid=connect_shop(shop)
    c=DS.connect()
    rows={}
    try:
        cdp.raw('Network.enable',{'maxResourceBufferSize':5_000_000,'maxTotalBufferSize':20_000_000})
        href = cdp.eval("""Array.from(document.links).find(a=>a.origin===location.origin && a.pathname==='/orders/list')?.href || null""")
        if href:
            cdp.raw('Page.navigate',{'url':href})
        elif urlparse(cdp.eval('location.href')).path == '/orders/list':
            cdp.raw('Page.reload',{})
        else:
            raise ValueError('Order query link unavailable')
        # Runtime calls consume events, so observe the socket directly while idle.
        pending={}
        bodies={}
        deadline=time.monotonic()+seconds
        cdp.ws.sock.settimeout(1)
        while time.monotonic()<deadline:
            try:
                event=json.loads(cdp.ws.recv())
            except (TimeoutError,OSError):
                continue
            method=event.get('method')
            params=event.get('params',{})
            if method=='Network.responseReceived':
                response=params.get('response',{})
                url=urlparse(response.get('url',''))
                if url.hostname=='mms.pinduoduo.com' and 'order' in url.path.lower() and 'json' in response.get('mimeType',''):
                    pending[params['requestId']]=True
            elif method=='Network.loadingFinished' and pending.pop(params.get('requestId'),False):
                cdp.i+=1
                bodies[cdp.i]=params['requestId']
                cdp.ws.send(json.dumps({'id':cdp.i,'method':'Network.getResponseBody','params':{'requestId':params['requestId']}}))
            elif event.get('id') in bodies:
                bodies.pop(event['id'])
                body=event.get('result',{})
                if not body.get('base64Encoded'):
                    try:
                        payload=json.loads(body.get('body',''))
                    except (ValueError,TypeError):
                        continue
                    for row in parse_order_rows(payload,mid=mid):
                        rows[row['order_sn']]=row
        cdp.ws.sock.settimeout(10)
        resolve_mall_id(cdp,[],mid)
        for visible in cdp.eval(JS):
            if visible.get('order_time'):
                key=visible['order_sn']
                rows[key]={**rows.get(key,{}),**visible}
        resolve_mall_id(cdp,[],mid)
        count=DS.save_rows(c,'orders',mid,list(rows.values()),'observed merchant page response',
                           'Only visited order pages; amounts unknown unless explicitly in yuan',status='partial',
                           message='Visited pages only; use CSV for full coverage and verified monetary units')
        return {'ok':True,'shop':shop['name'],'rows':count,'status':'partial'}
    finally:
        cdp.close()
        c.close()


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--shop')
    p.add_argument('--backfill-promotion',action='store_true',
                   help='仅补采尚未核实的推广日，跳过已核实的历史日期')
    p.add_argument('--daily',action='store_true',help='只读取指定店铺尚未核实的昨日数据和最新目录')
    p.add_argument('--capture-orders',action='store_true')
    p.add_argument('--seconds',type=int,default=120)
    yesterday=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()-dt.timedelta(days=1)
    p.add_argument('--start',default=yesterday.isoformat())
    p.add_argument('--end',default=yesterday.isoformat())
    p.add_argument('--backfill-days',type=int,default=0,
                   help='额外补齐截止日前 N 天内缺失、待核或尚未跨日复核的数据')
    a=p.parse_args()
    start,end=dt.date.fromisoformat(a.start),dt.date.fromisoformat(a.end)
    if a.daily and (not a.shop or start!=yesterday or end!=yesterday or a.backfill_days
                    or a.backfill_promotion or a.capture_orders):
        p.error('每日采集仅支持单店昨日')
    if not 0 <= (end-start).days <= 89 or not 0 <= a.backfill_days <= 89:
        p.error('Date range must be 1..90 days and --backfill-days must be 0..89')
    if end > dt.datetime.now(TZ).date():
        p.error('Cannot collect a future day')
    shops=[CM.find_shop(a.shop)] if a.shop else CM.load_shops()
    if not shops or any(s is None for s in shops):
        p.error('Registered shop required')
    if a.capture_orders and (not a.shop or not 10 <= a.seconds <= 600):
        p.error('Order capture needs --shop and seconds between 10 and 600')
    results=[]
    for i,shop in enumerate(shops):
        if i:
            time.sleep(8)
        try:
            r=capture_orders(shop,a.seconds) if a.capture_orders else collect_one(
                shop,start,end,a.backfill_promotion,backfill_days=a.backfill_days,daily=a.daily)
        except Exception as exc:
            r={'ok':False,'shop':shop['name'],'error':str(exc)}
            if a.capture_orders and shop.get('mall_id'):
                with DS.connect() as c:
                    DS.record_failure(c,shop['mall_id'],'orders',str(exc),'商家后台订单查询')
        results.append(r)
        print(json.dumps(r,ensure_ascii=False),flush=True)
    now=dt.datetime.now(TZ)
    if len(results)==1 and pending_yesterday_only(results[0],now):
        return 3 if awaiting_yesterday(results[0],now) else 5
    return 0 if all(x['ok'] for x in results) else 1


if __name__=='__main__':
    raise SystemExit(main())
