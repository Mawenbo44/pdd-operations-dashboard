"""Read the portal's built-in store reports. Only requested merchant data goes to SQLite."""
import datetime as dt
from contextlib import closing,contextmanager
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
import time

from business_ledger import TZ,connect,dates,verified_days,stamp,BILL_EXPORT_INTERVAL,next_request
from merchant_exports import init,require,save_promotion,save_statement
from order_page import ORDER_LIST


@contextmanager
def download(page,button,suffix,folder,*,keyboard=False):
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        session=page.context.new_cdp_session(page)
        session.send('Browser.setDownloadBehavior',{'behavior':'allow','downloadPath':tmp})
        try:
            if keyboard:button.press('Enter',timeout=6500)
            else:button.click(timeout=6500)
            for _ in range(46):
                page.wait_for_timeout(500)
                found=[p for p in Path(tmp).iterdir() if p.name.lower().endswith(suffix)]
                if len(found)==1 and not list(Path(tmp).glob('*.crdownload')):
                    yield found[0]
                    return
            raise ValueError('官方文件未返回，请检查商家后台导出权限')
        finally:
            session.send('Browser.setDownloadBehavior',{'behavior':'default'})
            session.detach()


MMS='mms.pinduoduo.com'
ADS='yingxiao.pinduoduo.com'
CASH='cashier.pinduoduo.com'
MENU_HOSTS={'推广账户':(ADS,), '推广报表':(MMS,ADS), '批发采购':('pifa.pinduoduo.com',),
            '对账中心':(MMS,CASH), '资金中心':(MMS,CASH), '保证金':(MMS,CASH)}


def _allowed(url,hosts):
    try:
        address=urlsplit(url)
        return (address.scheme=='https' and address.hostname in hosts and address.username is None
                and address.port in (None,443))
    except ValueError:
        return False


def menu_link(ctx,label):
    # A report tab can precede the home page and contain an identically
    # named heading. Only a real merchant navigation link can open a report.
    allowed=MENU_HOSTS.get(label,(MMS,))
    for home in ctx.pages:
        if not _allowed(home.url,(MMS,)):continue
        if label=='订单查询':
            # Badges and split text nodes vary by shop. The home page also
            # has filtered shortcuts (?type=...). Only take its unfiltered link.
            if home.locator('a[href]').evaluate_all(
                    '(links, target) => links.some(link => link.href === target)',ORDER_LIST):
                return ORDER_LIST
            continue
        links=home.get_by_text(label,exact=True).evaluate_all(
            "es=>es.map(e=>e.closest('a')?.href).filter(Boolean)")
        for link in links:
            if _allowed(link,allowed):return link
    raise ValueError('商家后台未找到授权入口')


@contextmanager
def portal(cdp,mid,port,label,host):
    from playwright.sync_api import sync_playwright
    from collect_details import resolve_mall_id
    with sync_playwright() as pw:
        ctx=pw.chromium.connect_over_cdp(f'http://127.0.0.1:{port}',timeout=16000).contexts[0]
        resolve_mall_id(cdp,[],mid)
        link=menu_link(ctx,label)
        require(urlsplit(link).hostname in ('mms.pinduoduo.com',host),'商家后台入口发生变化')
        page=ctx.new_page()
        try:
            page.goto(link,wait_until='domcontentloaded',timeout=24000)
            page.wait_for_timeout(3300)
            require(_allowed(page.url,(host,)),'请在商家后台核实登录和权限')
            if label=='订单查询':
                require(page.url==ORDER_LIST,'订单入口已跳转或带筛选')
            resolve_mall_id(cdp,[],mid)
            yield page
        finally:
            page.close()


def fetch_promotion(page,db,folder,cdp,mid,start,end):
    from ad_ledger import choose
    from collect_details import resolve_mall_id
    target='yingxiao.pinduoduo.com'
    require(urlsplit(page.url).hostname==target,'推广报表未授权')
    # The portal hides the daily XLS download for a single date. Include
    # one closed neighbor for the UI, without claiming coverage for it.
    today=dt.datetime.now(TZ).date()
    require(start<=end<today,'只采集已结束日期的推广分天报表')
    target_day=None
    if start==end:
        target_day=start
        delta=dt.timedelta(days=1)
        if end+delta<today:end+=delta
        else:start-=delta
    begin=page.get_by_placeholder('开始日期',exact=True).first
    finish=page.get_by_placeholder('结束日期',exact=True).first
    begin.click(timeout=5500)
    choose(page,start)
    choose(page,end)
    page.wait_for_timeout(750)
    period=(start.strftime('%Y/%m/%d'),end.strftime('%Y/%m/%d'))
    require((begin.input_value(),finish.input_value())==period,'分天报表日期不符')
    query=page.get_by_text('查询',exact=True)
    if query.count() and query.last.is_visible():
        query.last.click(timeout=5200)
    page.wait_for_timeout(2600)
    button=page.get_by_text('下载分天数据',exact=True).first
    with download(page,button,'.xls',folder) as path:
        require(urlsplit(page.url).hostname==target,'报表页面已跳转')
        resolve_mall_id(cdp,[],mid)
        return save_promotion(db,mid,path,start,end,target_day=target_day)


def intervals(missing,maximum=30):
    todo=set(missing)
    while todo:
        end=start=dt.date.fromisoformat(max(todo))
        while (end-start).days<maximum-1 and str(start-dt.timedelta(days=1)) in todo:
            start-=dt.timedelta(days=1)
        todo-=set(dates(start,end))
        yield start,end


def spend_windows(missing):
    """Within the export limit, cover sparse missing days without starving older ones."""
    todo={dt.date.fromisoformat(day) for day in missing}
    while todo:
        end=max(todo)
        start=min(day for day in todo if (end-day).days<30)
        yield start,end
        todo={day for day in todo if day<start}


def _report_gaps(db,mid,requested):
    from business_ledger import promotions,ad_days,promotion_rechecks,promotion_performance
    done=set(promotion_performance(db,mid))
    attempts=dict(db.execute("""select day,attempt from source_days
        where mid=? and source='ad_performance' and status!='complete'""",(mid,)))
    done-=attempts.keys()
    accounts=ad_days(db,mid) if db.execute("select 1 from sqlite_master where name='ad_flow'").fetchone() else {}
    recheck=promotion_rechecks(db,mid,accounts)
    recheck.update(d for d, in db.execute("""select day from source_days
        where mid=? and source='ad_spend_recheck'""",(mid,)))
    done-=recheck
    spend=requested & (promotions(db,mid).keys()-recheck)
    return requested-spend,spend-done,done,attempts


def collect_reports(folder,cdp,mid,port,first,last):
    from merchant_exports import PromotionConflict
    with closing(connect(folder)) as db:
        init(db)
        requested=set(dates(first,last))
        missing,metrics,done,attempts=_report_gaps(db,mid,requested)
        batches=list(spend_windows(missing))
        covered={day for a,b in batches for day in dates(a,b)}
        batches.extend(sorted(intervals(metrics-covered),
                              key=lambda w:min(attempts.get(d) or '' for d in dates(*w))))
        if not batches:return
        disputed=False
        with portal(cdp,mid,port,'推广报表','yingxiao.pinduoduo.com') as page:
            for n,(start,end) in enumerate(batches[:3]):
                if n:time.sleep(2)
                if end==last and (end-start).days<6:
                    anchor=max(first,end-dt.timedelta(days=6))
                    # A compact range is easier to select, but a repeated
                    # checkpoint must not displace any missing spend.
                    if set(dates(anchor,start))-{str(start)}<=done:start=anchor
                try:
                    count=fetch_promotion(page,db,folder,cdp,mid,start,end)
                except PromotionConflict:
                    disputed=True
                    continue
                print('推广分天',start,end,count,flush=True)
        if disputed:raise PromotionConflict('推广分天金额发生修订，已保留原凭据')
        missing,metrics,_,_=_report_gaps(db,mid,requested)
        if missing or metrics:
            return dict(remaining=len(missing|metrics),spend=len(missing),performance=len(metrics),
                        days=sorted(missing|metrics))


def bill_wait(db,mid,start,end,now):
    """Keep the pending-request guard unless a different export was verified in full."""
    row=db.execute("select stamp,msg from source_state where mid=? and source='export_request'",(mid,)).fetchone()
    if not row:return None
    until=next_request(row[0],BILL_EXPORT_INTERVAL)
    if now>=until:return None
    if not db.execute("select 1 from sqlite_master where name='verified_files'").fetchone():return until
    # Older installations stored only the request time. Do not infer completion
    # from an unrelated file, an older batch or a timestamp alone.
    files=db.execute("""select lo,hi,n from verified_files where mid=? and kind='bills'
       and datetime(checked)>=datetime(?) order by checked desc""",(mid,row[0])).fetchall()
    if len(files)!=1:return until
    lo,hi,n=files[0]
    if row[1] and row[1]!=f'{lo}~{hi}':return until
    if not (hi<str(start) or lo>str(end)):return until
    verified=verified_days(db,mid,'bills')
    days=dates(dt.date.fromisoformat(lo),dt.date.fromisoformat(hi))
    if not all(verified.get(d,'')[:10]>d for d in days):return until
    if n!=db.execute("select count(*) from bills where mid=? and day between ? and ?",(mid,lo,hi)).fetchone()[0]:
        return until
    return None


def repair_closed_days(folder,cdp,mid,port,first,last):
    """Stop on any unconfirmed request. Continue only with a distinct missing batch."""
    for attempt in range(3):
        if attempt:time.sleep(8)
        if not repair_batch(folder,cdp,mid,port,first,last):return
    raise ValueError('还有其他区间待补')


def pending_statement(db,mid,first,last,missing,now):
    """Only resume our own recorded request. Never submit another during cooldown."""
    row=db.execute("""select msg,stamp from source_state where mid=? and source='export_request'
                      and status='ok'""",(mid,)).fetchone()
    if not row:return None
    try:
        start,end=map(dt.date.fromisoformat,row[0].split('~'))
        requested=dt.datetime.fromisoformat(row[1])
    except (AttributeError,TypeError,ValueError):return None
    if (not requested.tzinfo or not requested<=now<requested+BILL_EXPORT_INTERVAL
            or not first<=start<=end<=last or (end-start).days>=30
            or row[0]!=f'{start}~{end}' or not missing.intersection(dates(start,end))):
        return None
    return start,end


def _bill_card(history,start,end):
    """Locate one unfiltered card, not merely the first available download."""
    buttons=history.get_by_text('下载账单',exact=True)
    found=None
    for i in range(buttons.count()):
        link=buttons.nth(i)
        text=link.evaluate("""(e)=>{for(let n=0;n<12;n++,e=e.parentElement){
          if(!e)break;
          const s=e.innerText||'';
          if(s.includes('入账时间')&&s.includes('商户订单号')) return s;
        }return ''}""")
        compact=''.join(text.split())
        if (text.count('入账时间')==1 and f'{start} 00:00:00' in text and f'{end} 23:59:59' in text
                and all(compact.count(k+'：')==1 and k+'：全部' in compact
                        for k in ('资金流向','账务类型','金额','商户订单号'))):
            require(found is None,'相同日期存在多份账单，无法确认唯一文件')
            found=link
    return found


def _receive_statement(history,folder,cdp,db,mid,start,end):
    from collect_details import resolve_mall_id
    try:
        history.wait_for_url('https://cashier.pinduoduo.com/main/bills/export-history*',timeout=12000)
        for n in range(3):
            history.wait_for_timeout(4000)
            require(_allowed(history.url,(CASH,)) and urlsplit(history.url).path.rstrip('/')=='/main/bills/export-history',
                    '账单页面发生变化')
            resolve_mall_id(cdp,[],mid)
            link=_bill_card(history,start,end)
            if link is not None:
                with download(history,link,'.zip',folder) as path:
                    resolve_mall_id(cdp,[],mid)
                    new,seen=save_statement(db,mid,path,start,end)
                    print('官方货款账单',start,end,'新增',new,'核对',seen,flush=True)
                return
            # Empty or still loading is different from a verified empty file.
            if n<2 and '生成中' in history.locator('body').inner_text():
                history.wait_for_timeout(7000)
                history.reload(wait_until='domcontentloaded')
        raise ValueError('未收到与导出范围相符的账单')
    finally:
        history.close()


def repair_batch(folder,cdp,mid,port,first,last):
    """Only request a missing range from the separate merchant export service."""
    from collect_details import resolve_mall_id
    from incremental_collect import select_day
    with closing(connect(folder)) as db:
        init(db)
        verified={d for d,when in verified_days(db,mid,'bills').items() if when[:10]>d}
        missing=set(dates(first,last))-verified
        if not missing:return
        start,end=next(intervals(missing,30))
        now=dt.datetime.now(TZ)
        resume=pending_statement(db,mid,first,last,missing,now)
        if resume:
            start,end=resume
        elif bill_wait(db,mid,start,end,now):
            raise ValueError('等待账单生成，稍后再查')
        with portal(cdp,mid,port,'对账中心',CASH) as page:
            if resume:
                link=page.get_by_text('导出历史',exact=False)
                require(link.count()==1,'未能确认原账单的导出历史入口')
                resolve_mall_id(cdp,[],mid)
                with page.context.expect_page(timeout=12000) as popup:
                    link.click(timeout=5500)
                _receive_statement(popup.value,folder,cdp,db,mid,start,end)
                return bool(missing-set(dates(start,end)))
            page.get_by_text('货款明细导出',exact=True).click(timeout=7000)
            field=page.get_by_placeholder('开始日期-结束日期')
            field.click(timeout=5500)
            select_day(page,start)
            select_day(page,end)
            page.get_by_role('button',name='确认',exact=True).click(timeout=5000)
            require(field.input_value()==f'{start} 00:00:00 ~ {end} 23:59:59','货款导出日期未选中')
            resolve_mall_id(cdp,[],mid)
            with db:
                db.execute('insert or replace into source_state values(?,?,?,?,?)',
                    (mid,'export_request','ok',stamp(),f'{start}~{end}'))
            with page.context.expect_page(timeout=12000) as popup:
                page.get_by_role('button',name='导出',exact=True).click(timeout=5000)
            _receive_statement(popup.value,folder,cdp,db,mid,start,end)
            return bool(missing-set(dates(start,end)))
