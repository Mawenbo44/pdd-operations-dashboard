"""Read the bound merchant account and atomically publish its verified incremental cache."""
import datetime as dt
from contextlib import closing
import os
import time
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from collect_details import CM, CDP, _mms_call, find_pdd_page, resolve_mall_id, unwrap
from profit_import import verify_mall
from incremental_profit import TZ, day_of, read_cache, save_cache, midnight
from business_ledger import CashDenied, allow_cash, cash_recovered, closed_bill_reports, closed_ad_reports, CASH_DENIED_NOTE

def require(condition, message):
    if not condition:
        raise ValueError(message)

def merchant_pages(cdp, endpoint, params, key, total_key, identity, size, *, mid=None):
    rows = {}
    expected = None
    for page in range(1, 1001):
        response = _mms_call(cdp, endpoint, dict(params, pageNumber=page, pageSize=size))
        require(isinstance(response,dict) and response.get('success') is not False,'商家列表未成功返回')
        value = unwrap(response, mid=mid)
        require(isinstance(value, dict) and isinstance(value.get(key), list)
                and type(value.get(total_key)) is int and value[total_key]>=0, '商家列表不可读')
        if expected is None:
            expected = value[total_key]
        require(value[total_key] == expected, '分页期间记录数变化')
        for item in value[key]:
            if mid is not None:
                verify_mall(item, mid)
            pk = str(item[identity] or '').strip()
            require(pk,'列表主键缺失')
            require(pk not in rows, '分页记录重复')
            rows[pk] = item
        if len(rows) == expected:
            return rows
        require(value[key] and len(rows) < expected, '列表不完整')
        time.sleep(.7)
    raise ValueError('列表超出本次读取上限')

def select_day(page, day):
    headers = page.locator('[class*="RPR_panelHeader"]')
    wanted = day.year * 12 + day.month
    visited=set()
    for _ in range(24):
        months = []
        for index in range(headers.count()):
            header = headers.nth(index)
            month = int(header.inner_text().strip().removesuffix('月'))
            year = int(header.locator('input').input_value().removesuffix('年'))
            months.append(year * 12 + month)
        require(months, '资金中心日历不可用')
        if wanted in months:
            panel = page.locator('[class*="RPR_tableWrapper"]').nth(months.index(wanted))
            panel.locator(f'[title="{day.day}"][class*="cell"]:not([class*="outOfMonth"])').click()
            return
        require(tuple(months) not in visited,'资金中心日历未切换')
        visited.add(tuple(months))
        # The two panels can move independently, leaving a gap between months.
        index=next((i for i,m in enumerate(months) if wanted<m),len(months)-1)
        direction='left' if wanted<months[index] else 'right'
        headers.nth(index).locator(f'[data-testid="beast-core-icon-{direction}"]').click(timeout=5000)
        page.wait_for_timeout(400)
    raise ValueError('资金中心日历超出可选范围')

def is_bill_query(request,start,end,number):
    """Ignore preflights and responses for another page or a background default interval."""
    url=urlsplit(request.url)
    if (url.scheme!='https' or url.hostname!='cashier.pinduoduo.com' or request.method!='POST'
            or not url.path.endswith('/bill/pagingQueryMallBalanceBillListForMms')):
        return False
    try:
        payload=request.post_data_json
    except ValueError:
        return False
    return (isinstance(payload,dict) and payload.get('pageNum')==number
            and payload.get('inclusiveBeginTime')==midnight(start)
            and payload.get('exclusiveEndTime') in (midnight(end)+86399,midnight(end)+86400))


def read_bills(port, mid, start, end, *, detail=None):
    from business_ledger import mark
    folder=os.getenv('PDD_ACCOUNT_DIR')
    if folder:allow_cash(folder,mid)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        context = pw.chromium.connect_over_cdp(f'http://127.0.0.1:{port}').contexts[0]
        from statement_sync import menu_link
        link = menu_link(context,'对账中心')
        require(urlsplit(link).scheme=='https' and urlsplit(link).hostname in ('mms.pinduoduo.com','cashier.pinduoduo.com'),
                '资金中心入口不匹配')
        page = context.new_page()
        try:
            page.goto(link, wait_until='domcontentloaded')
            page.get_by_text('入账时间', exact=True).first.wait_for()
            require(urlsplit(page.url).scheme=='https' and urlsplit(page.url).hostname=='cashier.pinduoduo.com',
                    '请在商家后台核实对账中心登录和权限')
            size = page.locator('input[value="20"]')
            if size.count() and size.first.is_visible():
                size.first.click()
                page.get_by_text('100',exact=True).last.click()
            field = page.get_by_placeholder('开始日期-结束日期')
            field.click()
            select_day(page, start)
            select_day(page, end)
            page.get_by_role('button', name='确认', exact=True).click()
            require(field.input_value() == f'{start} 00:00:00 ~ {end} 23:59:59', '资金日期范围不符')
            result = {}
            total = None
            for number in range(1, 1001):
                with page.expect_response(lambda r,number=number:is_bill_query(r.request,start,end,number)) as response:
                    if number == 1:
                        page.get_by_role('button', name='查询', exact=True).click()
                    else:
                        page.locator('li[class*="PGT_next_"]').click()
                if response.value.status in (401,403):
                    if folder:
                        mark(folder,mid,'bills','denied',f'资金中心拒绝访问（{response.value.status}），已保留旧数据。暂停 12 小时后随下次同步检查权限。')
                    raise CashDenied('资金中心拒绝访问')
                require(response.value.ok,'资金中心响应失败')
                body = response.value.json()
                require(body.get('success') is True, '账单未成功返回')
                verify_mall(body, mid)
                data = body['result']
                verify_mall(data, mid)
                if total is None:
                    total = data['total']
                require(type(total) is int and total == data['total'], '资金笔数变化')
                for r in data['billList']:
                    verify_mall(r, mid)
                    day = day_of(r['createdAt']); key = str(r['billId'] or '').strip()
                    require(int(r['mallId']) == mid and key and key not in result and
                            str(start) <= day <= str(end) and type(r['amount']) is int, '账单身份、日期或金额不符')
                    if detail is not None:
                        # Only official business identifiers and timestamps. Exclude free-text notes.
                        detail[key] = {k:r.get(k) for k in ('createdAt','type','classId','financeId','billOutBizCode','billBizCode')}
                    result[key] = [day,str(r.get('orderSn') or ''),r['amount'],r['classIdDesc'],
                                   r['financeIdDesc'],r.get('billOutBizDesc') or '']
                if len(result) == total:
                    return result
                require(data['billList'] and len(result) < total, '资金分页不完整')
                time.sleep(.65)
            raise ValueError('资金分页超出上限')
        finally:
            page.close()

def calendar_days(first, last):
    return {str(first + dt.timedelta(days=i)) for i in range((last-first).days+1)}


def windows(days):
    """Newest first, in contiguous batches of at most 14 days per source."""
    pending = set(days)
    while pending:
        end = start = dt.date.fromisoformat(max(pending))
        while (end-start).days < 13 and str(start-dt.timedelta(days=1)) in pending:
            start -= dt.timedelta(days=1)
        pending -= calendar_days(start,end)
        yield start,end


def confirmed_day(r):
    from profit_import import UNDATED
    stamp=r.get('confirm_time')
    if r['pay_status'] not in (2,4) or r.get('order_status_str') in UNDATED:
        require(not stamp, '成交时间与订单状态冲突')
        return None
    day=day_of(stamp)
    require(day_of(r['order_time'])<=day,'成团早于下单')
    return day


def collect_orders(cdp,cache,start,end):
    # recentOrderList filters by order creation, even though the query
    # fields are named groupStartTime/groupEndTime. Include the prior day
    # for overnight groups, then account strictly on the confirmation day.
    low=start-dt.timedelta(days=1)
    orders = merchant_pages(cdp,'/mangkhut/mms/recentOrderList',
        dict(orderType=0,afterSaleType=0,remarkStatus=-1,urgeShippingStatus=-1,
             groupStartTime=midnight(low),groupEndTime=min(int(time.time()),midnight(end)+86399),
             hideRegionBlackDelayShipping=False),'pageItems','totalItemNum','order_sn',20,mid=cache['mid'])
    quick = {r['sn']:r for r in cache.get('quick',[])}
    compositions=dict(cache.get('orderItems',{}))
    sales = {}
    for sn,r in orders.items():
        verify_mall(r, cache['mid'])
        stamp = r['order_time']
        require(str(low)<=day_of(stamp)<=str(end),'下单日期超出区间')
        quick[sn] = dict(sn=sn,ordered=dt.datetime.fromtimestamp(stamp/1000 if stamp>10**12 else stamp,TZ).isoformat(timespec='seconds'),
                         goods=r.get('goods_name'),spec=r.get('spec'),qty=r.get('goods_number'),status=r.get('order_status_str'))
        day=confirmed_day(r)
        if not day or not str(start)<=day<=str(end):continue
        keys = ('goods_amount','shipping_amount','merchant_discount')
        amount = None
        compositions.pop(sn,None)
        if r.get('extraGoodsList') or r.get('supplementItems'):
            from order_bundles import quick_items
            compositions[sn]=quick_items(r,cache['mid'])
        elif all(type(r.get(k)) is int for k in keys):
            amount = r[keys[0]]+r[keys[1]]-r[keys[2]]
        sales[sn] = [day,amount,str(r['goods_id']),str(r.get('spec') or ''),r.get('goods_number')]
        if sn in cache['sales']:
            prior = cache['sales'][sn]
            require(day==prior[0] and (prior[1] is None or amount is not None),'订单字段缺失或日期变化')
    require(all(k in sales for k,v in cache['sales'].items() if str(start)<=v[0]<=str(end)), '已成交订单缺失')
    cache['sales'].update(sales)
    if compositions or 'orderItems' in cache:cache['orderItems']=compositions
    cache['quick'] = sorted(quick.values(),key=lambda v:(v['ordered'],v['sn']),reverse=True)[:100]


def collect_refunds(cdp,cache,start,end,*,daily=False):
    # The daily phase already follows older applications by ID in the dual ledger.
    # A standalone quick sync still needs its own lookback and pending cases.
    previous = str(start-dt.timedelta(days=1))
    low = start if daily or previous in cache['refund_days'] else start-dt.timedelta(days=30)
    ranges = {(str(low),str(end))}
    for created,_,_,_,status in cache['refunds'].values():
        if not daily and created<str(low) and status not in ('退款成功','已撤销','售后单失败','换货补寄成功','退款关闭'):
            ranges.add((created,created))
    updates = {}
    for a,b in sorted(ranges):
        found = merchant_pages(cdp,'/mercury/mms/afterSales/queryList',
            dict(orderByCreatedAtDesc=True,startCreatedTime=midnight(dt.date.fromisoformat(a)),
                 endCreatedTime=min(int(time.time()),midnight(dt.date.fromisoformat(b))+86399)),
            'list','total','id',50,mid=cache['mid'])
        require(all(k in found for k,v in cache['refunds'].items() if a<=v[0]<=b),'已记录售后缺失')
        for key,r in found.items():
            verify_mall(r, cache['mid'])
            status = r['afterSalesTitle'].split('，')[-1].strip()
            closed = day_of(r['closeTime']) if status=='退款成功' else None
            created = day_of(r['createdAt'])
            require((not closed or closed>=created) and a<=created<=b and type(r['refundAmount']) is int and r['refundAmount']>=0
                    and r.get('orderSn') and status,'退款字段缺失')
            item = [created,closed,str(r['orderSn']),r['refundAmount'],status]
            prior = cache['refunds'].get(key)
            require(not prior or (prior[0],prior[2])==(created,item[2]), '售后申请日或关联订单变化')
            require(not prior or prior[4]!='退款成功' or prior==item,'已完成退款发生变化')
            updates[key] = item
    cache['refunds'].update(updates)
    if daily:
        from order_evidence import REFUND_FIELDS
        return {key:{k:r[k] for k in REFUND_FIELDS if k in r} for key,r in found.items()}


def collect_bills(port,mid,cache,start,end,*,detail=None):
    bills = (read_bills(port,mid,start,end) if detail is None else
             read_bills(port,mid,start,end,detail=detail))
    require(all(k in bills for k,v in cache['bills'].items() if str(start)<=v[0]<=str(end)), '已入账记录缺失')
    require(all(k not in cache['bills'] or tuple(cache['bills'][k][:3])==tuple(r[:3])
                for k,r in bills.items()),'账单日期、关联订单或金额变化')
    cache['bills'].update(bills)
    return bills


def collect_ads(cdp,directory,cache,today,days,last,*,daily=False):
    from collect_details import promotions, PROMOTION_BACKFILL_LIMIT
    from detail_store import verified_promotion_days
    from profit_store import cash
    mid = cache['mid']
    final = set()
    path = directory/'pdd.db'
    if path.exists():
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            for day,updated in verified_promotion_days(db,mid).items():
                stamp = dt.datetime.fromisoformat(updated).astimezone(TZ)
                if day < str(stamp.date()) or (day==str(today) and 0<=time.time()-stamp.timestamp()<=300):
                    final.add(day)
    ads = cache.setdefault('ads',{})
    old = cache.get('ad_days', [] if cache.get('promotion_note') else ads.keys())
    ready = {d for d in old if d in days and d<str(last) and d not in final
             and type(ads.get(d)) is int and ads[d]>=0}
    for d in final:
        ads.pop(d,None)
    # Only enrich() reads the official amounts. A skipped day is not a verified live zero.
    missing = days - ready - final - closed_ad_reports(directory,mid,today)
    if daily:missing.intersection_update({str(today)})
    for i,day in enumerate(sorted(missing,reverse=True)[:PROMOTION_BACKFILL_LIMIT]):
        try:
            if i:
                time.sleep(1.3)
            date = dt.date.fromisoformat(day)
            values = promotions(cdp,'新店铺',mid,date,date,creatives_needed=False)
            if any(value is None for value in values):
                continue
            ads[day] = sum(cash(value) for value in values)
            ready.add(day)
        except Exception:
            # Do not keep requesting after a platform error or rate limit.
            break
    cache['ad_days'] = sorted(ready)
    cache['ad_failed'] = sorted(missing-ready)
    cache.pop('promotion_note',None)
    if cache['ad_failed']:
        cache['promotion_note'] = f"推广有 {len(cache['ad_failed'])} 天待补采"


def collect(directory, mid, port, cache_dir=None, *, daily=False):
    destination = cache_dir or directory
    prior = read_cache(destination, mid)
    today = dt.datetime.now(TZ).date()
    first = dt.date.fromisoformat(prior['since']) if prior else min(today.replace(day=1),today-dt.timedelta(days=8))
    last = dt.date.fromisoformat(prior['through']) if prior else first
    require(first<=last<=today,'缓存日期范围异常')
    cache = prior or dict(mid=mid,since=str(first),sales={},refunds={},bills={})
    days = calendar_days(first,today)
    legacy = calendar_days(first,last) if prior else set()
    refresh = calendar_days(max(first,last-dt.timedelta(days=1)),today)
    info = find_pdd_page(port)
    require(info and urlsplit(info['url']).hostname == 'mms.pinduoduo.com','店铺浏览器未登录')
    cdp = CDP(info['webSocketDebuggerUrl'])
    try:
        resolve_mall_id(cdp, [], mid)
        errors = []
        # The daily phase leaves today's statement to this single authenticated read.
        # Preserve its actual booking times for the subsequent close. Do not
        # modify a shop ledger when collecting an isolated preview.
        detail={} if daily and cache_dir is None and (directory/'collection.db').is_file() else None
        for key,label,reader in (
            ('order_days','订单',lambda a,b:collect_orders(cdp,cache,a,b)),
            ('refund_days','售后',lambda a,b:collect_refunds(cdp,cache,a,b,daily=daily)),
            ('bill_days','资金流水',lambda a,b:collect_bills(port,mid,cache,a,b,detail=detail))):
            # Only replace a source after all pages in this window have passed validation.
            # Retain its prior data on failure but revoke the affected dates.
            covered = (set(cache.get(key,legacy)) & days) - refresh
            missing=days-covered
            if daily:
                # Closed-day coverage comes only from the ledgers at read time.
                # Keep prior observations as independent conflict evidence.
                missing.intersection_update({str(today)})
            if key=='bill_days':
                # The historical ledger participates only at read time. An official
                # statement must never turn a skipped live date into a zero amount.
                # Keep cross-period evidence, but never reopen a day that has
                # aged out of the ledger's rolling 90-day verification window.
                missing.intersection_update(calendar_days(max(first,today-dt.timedelta(days=89)),today))
                closed=closed_bill_reports(directory,mid,today)
                covered-=closed
                missing-=closed
                try:
                    if allow_cash(directory,mid):
                        # Recheck the current day alone. The independent official
                        # statement collector handles any unverified closed days.
                        missing.intersection_update({str(today)})
                except CashDenied:
                    errors.append(CASH_DENIED_NOTE)
                    missing.clear()
            cache[key] = sorted(covered)
            for start,end in windows(missing):
                captured=dt.datetime.now(TZ)
                try:
                    batch=reader(start,end)
                except CashDenied:
                    if key!='bill_days':raise
                    errors.append(CASH_DENIED_NOTE)
                    break
                except Exception:
                    errors.append(f'{label} {start} 至 {end} 待补采')
                    break
                resolve_mall_id(cdp, [], mid)
                if daily and (captured.date()!=today or dt.datetime.now(TZ).date()!=today):
                    errors.append(f'当日{label}读取跨日，等待重新核验')
                    break
                if detail is not None:
                    observed=captured.isoformat(timespec='seconds')
                    if key=='refund_days':
                        from ledger_import import refund_snapshot
                        refund_snapshot(directory,mid,batch,today,today,intraday_at=observed)
                    if key=='bill_days':
                        from business_ledger import connect,save_bills
                        with closing(connect(directory)) as db:
                            save_bills(db,mid,today,today,batch,detail,observed_at=observed)
                covered.update(calendar_days(start,end))
                cache[key] = sorted(covered)
        try:
            collect_ads(cdp,directory,cache,today,days,last,daily=daily)
        except Exception:
            cache.update(ad_days=[],ad_failed=sorted(days),promotion_note='推广状态待复核')
        if cache.get('promotion_note'):
            errors.append(cache['promotion_note'])
        resolve_mall_id(cdp, [], mid)
        finished = dt.datetime.now(TZ)
        if daily and finished.date()!=today:
            # A run across midnight did not cover either whole day.
            for key in ('order_days','refund_days','bill_days','ad_days'):
                if str(today) in cache[key]:cache[key].remove(str(today))
            errors.append(f'每日增量 {today} 跨日待复核')
        elif finished.date()>today and str(today) in cache['bill_days']:
            # A legacy cache can be read without a separate closed-day ledger.
            cache['bill_days'].remove(str(today))
            errors.append(f'资金流水 {today} 跨日待复核')
        cache.update(through=str(today),stamp=finished.isoformat(timespec='seconds'),errors=errors)
        save_cache(destination,cache)
        if destination==directory and str(today) in cache['bill_days']:
            try:
                cash_recovered(directory,mid)
            except (OSError,sqlite3.Error):
                # Never invalidate a verified, published cache for a status write.
                pass
        return cache
    finally:
        cdp.close()

def run(*,daily=False):
    directory = Path(os.environ['PDD_ACCOUNT_DIR'])
    shop = CM.find_shop('新店铺')
    mid = int(shop['mall_id'])
    import account_manager
    account = account_manager.get(directory.name)
    require(account['status']=='ready' and int(account['mall'])==mid and int(account['chrome'])==int(shop['cdp_port']), '绑定店铺身份不符')
    try:
        # A gateway restart may close the account browser. Restore its existing profile
        # and wait for the merchant application to load before opening the cashier page.
        from collect_details import connect_shop
        session, browser_mid = connect_shop(shop)
        session.close()
        require(browser_mid==mid,'店铺身份不符')
        cache=collect(directory,mid,account['chrome'],daily=daily)
    except Exception as ex:
        from incremental_profit import write_json
        reason = str(ex) if isinstance(ex,ValueError) and str(ex) in ('订单增量读取失败','售后增量读取失败','资金流水读取失败','店铺浏览器未登录') else '店铺身份或同步状态待核'
        write_json(directory/'incremental-status.json',dict(mid=mid,error=reason))
        raise ValueError(reason) from None
    from incremental_profit import write_json
    message = '，'.join(cache['errors'])
    write_json(directory/'incremental-status.json',dict(mid=mid,error=message))
    if cache['errors']==[CASH_DENIED_NOTE]:
        raise CashDenied(message)
    if message:
        raise ValueError(message)
