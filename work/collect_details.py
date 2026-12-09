"""Read-only catalog/promotion adapters plus passive order-response capture."""
import argparse
import datetime as dt
import json
import os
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

GOODS_PATH = '/vodka/v2/mms/query/display/mall/goodsList'
PROMOTION_PATH = '/mms-gateway/venus/api/goods/promotion/v3/list'
CREATIVE_PATH = '/mms-gateway/goodsPromotionQuery/list/v3/creativeJoinReportRefined'


def unwrap(value):
    for _ in range(4):
        if not isinstance(value,dict):
            break
        if isinstance(value.get('result'),dict):
            value = value['result']
        elif isinstance(value.get('data'),dict):
            value = value['data']
        else:
            break
    return value


def post(cdp, shop, endpoint, body, validate):
    ok, data, error = R.run(endpoint, lambda: _mms_call(cdp,endpoint,body),
                             validate=lambda r: validate(unwrap(r)), shop=shop)
    if not ok:
        # Never persist the raw body or exception, which may contain credentials.
        raise RuntimeError(f'{error["kind"]}: endpoint unavailable; see local health state')
    time.sleep(0.7)
    return unwrap(data)


def catalog(cdp, shop, mid):
    goods = {}
    for sale in (1,0):
        total = None
        seen = set()
        for page in range(1,61):
            data = post(cdp,shop,GOODS_PATH,{'page':page,'size':50,'is_onsale':sale},
                        lambda r: isinstance(r,dict) and isinstance(r.get('goods_list'),list) and isinstance(r.get('total'),int))
            if total is not None and total != data['total']:
                raise ValueError('Catalog changed during pagination; previous snapshot retained')
            total = data['total']
            before = len(seen)
            for g in data['goods_list']:
                gid = g.get('id')
                if not gid or g.get('is_onsale') not in (sale,bool(sale)):
                    raise ValueError('Catalog ID/status schema mismatch')
                if g.get('mall_id') and str(g['mall_id']) != str(mid):
                    raise ValueError('Catalog shop identity mismatch')
                if str(gid) in goods and goods[str(gid)].get('is_onsale') != g.get('is_onsale'):
                    raise ValueError('Catalog status changed during pagination')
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
        def price(field):
            raw = g.get(field)
            return (raw[0] / 100) if isinstance(raw,list) and raw and isinstance(raw[0],(float,int)) else None
        gid = str(g['id'])
        rows.append(dict(goods_id=gid,goods_name=g.get('goods_name'),is_onsale=int(bool(g.get('is_onsale'))),
                         quantity=g.get('quantity'),price_yuan=price('sku_price'),group_price_yuan=price('sku_group_price'),
                         sold_30d=g.get('sold_quantity_for_thirty_days')))
        if not isinstance(g.get('sku_list'),list):
            sku_complete = False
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
        return float(value) if value is not None else None
    except (ValueError,TypeError):
        return None


def promotions(cdp,shop,mid,start,end,creatives_needed=True):
    result = []
    day = start
    while day <= end:
        date = day.isoformat()
        seen, total = {}, None
        for page in range(1,101):
            body = dict(clientType=1,blockType=3,withTagsInfo=True,beginDate=date,endDate=date,
                        pageNumber=page,pageSize=50,sortBy=9999,orderBy=9999,filter={},scenesMode=1,
                        showGoodsPromotionHistoryReport=False)
            data = post(cdp,shop,PROMOTION_PATH,body,
                        lambda r: isinstance(r,dict) and isinstance(r.get('adInfos'),list) and isinstance(r.get('totalAdNum'),int))
            if total is not None and total != data['totalAdNum']:
                raise ValueError('Promotion total changed during pagination')
            total = data['totalAdNum']
            before = len(seen)
            for ad in data['adInfos']:
                if str(ad.get('mallId')) != str(mid) or not ad.get('adId') or not ad.get('goodsId'):
                    raise ValueError('Promotion identity mismatch')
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
            try:
                creative = post(cdp,shop,CREATIVE_PATH,dict(adId=ad['adId'],startDate=date,endDate=date,
                                  orderBy=6,sortBy=0,clientType=1,blockType=4),
                                lambda x: isinstance(x,dict) and str(x.get('mallId'))==str(mid) and isinstance(x.get('creativeListForDisplay'),list))
                # Only retain business metrics/creative IDs, not arbitrary response fields.
                creatives = [dict(creative_id=str(x.get('creativeId') or ''),report=x.get('reportInfo'))
                             for x in creative['creativeListForDisplay']]
            except RuntimeError as exc:
                if not str(exc).startswith("transient:"):
                    raise
                creatives = None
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


def collect_one(shop,start,end):
    c = DS.connect()
    result = dict(shop=shop['name'],mall_id=shop.get('mall_id'),sections={})
    cdp = None
    try:
        cdp,mid = connect_shop(shop)
        result['mall_id'] = mid
        for kind in ('daily','goods','promotion'):
            scope = f'{start}..{end}' if kind=='promotion' else 'platform 30 days' if kind=='daily' else 'on-sale + off-sale'
            try:
                if kind=='daily':
                    body = dict(queryType=2,queryDate=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat())
                    data = post(cdp,shop['name'],'/sydney/api/mallTrade/queryMallTradeList',body,
                                lambda r: isinstance(r,dict) and isinstance(r.get('dayList'),list))
                    DS.save_daily(c,mid,data['dayList'])
                    count=len(data['dayList'])
                    DS.record_failure(c,mid,kind,'Original fields retained; missing values remain unknown',scope,status='complete')
                elif kind=='goods':
                    rows,skus,complete = catalog(cdp,shop['name'],mid)
                    count=DS.save_rows(c,'goods',mid,rows,GOODS_PATH,scope,replace=True)
                    DS.save_rows(c,'skus',mid,skus,GOODS_PATH,scope,replace=complete,
                                 status='complete' if complete else 'partial',message='' if complete else 'Some products lack sku_list; use a platform SKU export')
                else:
                    count=0
                    day=start
                    while day<=end:
                        rows=promotions(cdp,shop['name'],mid,day,day)
                        count+=DS.save_rows(c,kind,mid,rows,PROMOTION_PATH,day.isoformat())
                        day+=dt.timedelta(days=1)
                    with c:
                        c.execute('UPDATE detail_runs SET scope=?,row_count=? WHERE id=(SELECT MAX(id) FROM detail_runs WHERE mall_id=? AND kind=?)',(scope,count,mid,kind))
                result['sections'][kind]={'ok':True,'rows':count}
            except Exception as exc:
                # Preserve valid previous data and expose source coverage separately.
                DS.record_failure(c,mid,kind,str(exc),scope)
                result['sections'][kind]={'ok':False,'reason':str(exc)}
                if str(exc).startswith(('frequency:','auth:')):
                    break
    except Exception as exc:
        result['error']=str(exc)
    finally:
        if cdp:
            cdp.close()
        c.close()
    result['ok']=not result.get('error') and len(result['sections'])==3 and all(x['ok'] for x in result['sections'].values())
    return result


def parse_order_rows(value):
    """Recognize actual order response rows without guessing currency units."""
    output={}
    def walk(node,depth=0):
        if depth>8:
            return
        if isinstance(node,list):
            for item in node:
                walk(item,depth+1)
        elif isinstance(node,dict):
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
                        for row in parse_order_rows(json.loads(body.get('body',''))):
                            rows[row['order_sn']]=row
                    except (ValueError,TypeError):
                        pass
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
    p.add_argument('--capture-orders',action='store_true')
    p.add_argument('--seconds',type=int,default=120)
    yesterday=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()-dt.timedelta(days=1)
    p.add_argument('--start',default=yesterday.isoformat())
    p.add_argument('--end',default=yesterday.isoformat())
    a=p.parse_args()
    start,end=dt.date.fromisoformat(a.start),dt.date.fromisoformat(a.end)
    if not 0 <= (end-start).days <= 30:
        p.error('Date range must be 1..31 days')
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
            r=capture_orders(shop,a.seconds) if a.capture_orders else collect_one(shop,start,end)
        except Exception as exc:
            r={'ok':False,'shop':shop['name'],'error':str(exc)}
            if a.capture_orders and shop.get('mall_id'):
                with DS.connect() as c:
                    DS.record_failure(c,shop['mall_id'],'orders',str(exc),'商家后台订单查询')
        results.append(r)
        print(json.dumps(r,ensure_ascii=False),flush=True)
    return 0 if all(x['ok'] for x in results) else 1


if __name__=='__main__':
    raise SystemExit(main())
