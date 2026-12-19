"""Link historical refund SKUs and cross-period receipts without importing sales."""
from contextlib import closing
from collections import defaultdict
import datetime as dt
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from business_ledger import connect,stamp,TZ,next_request,ORDER_EXPORT_INTERVAL
from merchant_exports import provenance,require
from profit_import import read_order_file, beijing_time, verify_mall
from order_page import prepare_control,all_order_filters
import prior_receipts


class ExportCooling(ValueError):
    def __init__(self,until):
        self.until=until
        super().__init__(f'订单报表仍在导出间隔内，{until:%m-%d %H:%M:%S} 后随同步补采历史规格。')


def check_interval(last,times,now):
    """Use the later shop or platform limit, after checking for reusable files."""
    due=[]
    if last:due.append(next_request(last,ORDER_EXPORT_INTERVAL))
    if times:
        latest=dt.datetime.fromisoformat(max(times)).replace(tzinfo=TZ)
        due.append(latest+ORDER_EXPORT_INTERVAL)
    if due and now<max(due):raise ExportCooling(max(due))


def init(db):
    prior_receipts.init(db)
    db.execute("""create table if not exists archive_lines(
        mid integer,sn text,day text,gid text,sku text,spec text,qty integer,
        checked text,digest text,primary key(mid,sn))""")
    db.execute("""create table if not exists archive_fulfilment(
        mid integer not null,sn text not null,day text not null,paid integer not null,
        platform integer not null,received integer not null,status text not null,
        deal_at text not null,shipped text,confirmed_at text,checked text not null,digest text not null,
        primary key(mid,sn),check(paid>=0 and platform>=0 and received>0 and paid+platform=received))""")


def needed(db,folder,mid,first):
    recorded={x[0] for x in db.execute('select sn from parts where mid=?',(mid,))}
    with closing(sqlite3.connect((Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as orig:
        recorded.update(x[0] for x in orig.execute('select sn from p_sale where mid=? and day is not null',(mid,)))
    specs=prior_receipts.specifications(db,mid,str(first))
    stages=prior_receipts.fulfilments(db,mid,str(first))
    if {'mid','sn'}<={r[1] for r in db.execute('pragma main.table_info(payment_orders)')}:
        have_payment={r[0] for r in db.execute('select sn from payment_orders where mid=?',(mid,))}
    else:have_payment=set()
    missing=defaultdict(list)
    # Today's applications can belong to today's sales. Their absence from
    # the last closed export is not a request for a three-month-old order.
    for sn,spec,qty,status in db.execute("""select sn,spec,qty,status from cases
                         where mid=? and coalesce(day,opened)>=? and opened<?""",(mid,str(first),stamp()[:10])):
        if not sn or sn in recorded or not spec or not qty:continue
        if sn not in specs or (status=='退款成功' and sn not in stages and sn not in have_payment):
            missing[sn].append((spec,qty))
    return missing


def _schedule(db,folder,mid,first,*,after_download=False):
    """Defer only missing timestamps, never a new SKU or cross-period receipt."""
    missing=needed(db,folder,mid,first)
    pending=missing.keys() & prior_receipts.specifications(db,mid,str(first)).keys()
    deferred=db.execute("""select 1 from source_state where mid=? and source='archive_fulfilment'
                            and status='waiting' and substr(stamp,1,10)=?""",(mid,stamp()[:10])).fetchone()
    if pending and not after_download:
        if deferred:
            for sn in pending:missing.pop(sn)
        return missing
    with db:
        if pending:
            db.execute("""insert or replace into source_state values(?,'archive_fulfilment','waiting',?,?)""",
                       (mid,stamp(),f'{len(pending)} 笔期前订单缺少完整履约依据，后续自动复查。'))
        else:
            db.execute("""update source_state set status='ok',stamp=?,msg=''
                          where mid=? and source='archive_fulfilment' and status='waiting'""",(stamp(),mid))
    return missing


def select(rows,requested,before):
    grouped=defaultdict(list)
    for row in rows:
        sn=row['订单号'].strip()
        if sn in requested:grouped[sn].append(row)
    result={}
    for sn,lines in grouped.items():
        if len(lines)!=1:continue
        row=lines[0]
        gid,sku,spec=(row[x].strip() for x in ('商品id','样式ID','商品规格'))
        qty=int(row['商品数量(件)'].strip())
        when=beijing_time(row['订单成交时间'])
        if not when or not (all(k.isascii() and k.isdigit() and k.strip('0') for k in (gid,sku))
                            and spec and qty>0):continue
        day=dt.datetime.fromisoformat(when).date()
        if day>=before:continue
        if not all(spec==s and type(q) is int and 0<q<=qty for s,q in requested[sn]):continue
        result[sn]=(str(day),gid,sku,spec,qty)
    return result


def _times(row):
    times=[]
    for key in ('订单成交时间','发货时间','确认收货时间'):
        raw=(row.get(key) or '').strip()
        if raw not in ('','-','--') and not re.match(r'^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d',raw):
            raise ValueError('历史履约时间精度不足')
        times.append(beijing_time(raw))
    return tuple(times)


def _save_fulfilment(db,mid,file,rows,selected,first,start,end):
    found={}
    checked=stamp()
    for row in rows:
        sn=row['订单号'].strip()
        if sn not in selected:continue
        # An older export can prove its SKU even without usable timestamps.
        try:
            times=_times(row)
            values=prior_receipts.select([row],{sn},first).get(sn)
        except (ValueError,OverflowError):
            continue
        if values and prior_receipts.valid_times(values[0],*times,values[-1],checked):
            found[sn]=(*values,*times)
    if not found:return
    verified=prior_receipts.fulfilments(db,mid,str(first))
    digest=provenance(db,mid,'archive_fulfilment',start,end,file,len(found))
    checked=stamp()
    for sn,values in found.items():
        old=db.execute("""select day,paid,platform,received,status,deal_at,shipped,confirmed_at
                         from archive_fulfilment where mid=? and sn=?""",(mid,sn)).fetchone()
        require(not old or tuple(old)==values,'历史订单履约凭证变更，暂停更新')
        if not old:
            db.execute('insert into archive_fulfilment values(?,?,?,?,?,?,?,?,?,?,?,?)',
                       (mid,sn,*values,checked,digest))
        elif sn not in verified:
            db.execute('update archive_fulfilment set checked=?,digest=? where mid=? and sn=?',
                       (checked,digest,mid,sn))
    require(found.keys()<=prior_receipts.fulfilments(db,mid,str(first)).keys(),'历史履约凭据未核实')


def save(db,mid,file,missing,first,start,end,*,credits=()):
    require(start<=end<=first,'历史订单导出范围无效')
    rows=read_order_file(file)
    for row in rows:
        verify_mall(row,mid)
        when=beijing_time(row['订单成交时间'])
        require(not when or str(start)<=when[:10]<=str(end),'历史订单成交日超出导出范围')
    selected=select(rows,missing,first)
    amounts=prior_receipts.select(rows,credits,first) if credits else {}
    if not selected and not amounts:return 0
    with db:
        db.execute('begin immediate')
        if amounts:prior_receipts.save(db,mid,file,amounts,start,end,first)
        if selected:
            verified=prior_receipts.specifications(db,mid,str(first))
            digest=provenance(db,mid,'archive_sku',start,end,file,len(selected))
        for sn,line in selected.items():
            current=db.execute('select day,gid,sku,spec,qty from archive_lines where mid=? and sn=?',(mid,sn)).fetchone()
            require(not current or tuple(current)==line,'历史订单凭证变更，暂停更新')
            if not current:
                db.execute('insert into archive_lines values(?,?,?,?,?,?,?,?,?)',(mid,sn,*line,stamp(),digest))
            elif sn not in verified:
                db.execute('update archive_lines set checked=?,digest=? where mid=? and sn=?',
                           (stamp(),digest,mid,sn))
        if selected:require(selected.keys()<=prior_receipts.specifications(db,mid,str(first)).keys(),
                            '历史规格的来源凭据未核实')
        if selected:_save_fulfilment(db,mid,file,rows,selected,first,start,end)
        if amounts:require(amounts.keys()<=prior_receipts.originals(db,mid,str(first)).keys(),
                           '历史回款的来源凭据未核实')
    return len(selected)


def range_of(text,first):
    dates=re.search(r'拼单成功时间\s*(\d{4}-\d\d-\d\d \d\d:\d\d)\s*到\s*(\d{4}-\d\d-\d\d \d\d:\d\d)',text)
    if (not dates or text.count('拼单成功时间')!=1 or text.count('生成报表时间')>1
            or not all_order_filters(text)):return None
    try:start,end=(dt.datetime.fromisoformat(s).date() for s in dates.groups())
    except ValueError:return None
    if not (0<(end-start).days<=93 and first-dt.timedelta(days=7)<=end<=first):return None
    return start,end


def find_export(history,first):
    """Return a reusable export promptly, but wait out late cards and transient empty states."""
    started=stable=time.monotonic()
    previous=None
    while True:
        address=urlsplit(history.url)
        require((address.scheme,address.netloc,address.path)==('https','mms.pinduoduo.com','/orders/exportExcel'),
                '订单导出页面已跳转')
        body=history.locator('body').inner_text(timeout=5000)
        now=time.monotonic()
        if body!=previous:previous,stable=body,now
        generating='报表生成中' in body
        if not generating and '下载报表' in body:
            for b in history.get_by_text('下载报表',exact=True).all():
                card=b.locator('xpath=ancestor::*[contains(., "拼单成功时间") and contains(., "生成报表时间")][1]')
                if not card.count():continue
                bounds=range_of(card.inner_text(),first)
                if bounds:return b,bounds
        ready=('下载报表' in body and '生成报表时间' in body) or re.search('暂无数据|暂无报表',body)
        if not generating and ready and now-started>=14.5 and now-stable>=2:return None
        require(now-started<(60 if generating else 20),'历史订单报表列表尚未就绪')
        history.wait_for_timeout(350)


def collect(folder,cdp,mid,port,first):
    from statement_sync import portal,download
    from collect_details import resolve_mall_id
    with closing(connect(folder)) as db:
        init(db)
        missing=_schedule(db,folder,mid,first)
        credits=prior_receipts.needed(db,mid,first)
        if not missing and not credits:return
        with portal(cdp,mid,port,'订单查询','mms.pinduoduo.com') as shop:
            history=shop.context.new_page()
            try:
                history.goto('https://mms.pinduoduo.com/orders/exportExcel',wait_until='domcontentloaded',timeout=18000)
                found=find_export(history,first)
                if not found:
                    # Respect the merchant portal's five-minute export interval.
                    from business_ledger import mark
                    last=db.execute("select stamp from source_state where mid=? and source='order_request'",(mid,)).fetchone()
                    times=re.findall(r'生成报表时间[：:]\s*(\d{4}-\d\d-\d\d \d\d:\d\d)',history.locator('body').inner_text())
                    check_interval(last[0] if last else None,times,dt.datetime.now(TZ))
                    archive=shop.get_by_text('3个月前订单',exact=True).filter(visible=True)
                    prepare_control(shop,archive)
                    archive.click(timeout=5000)
                    shop.wait_for_timeout(1800)
                    shop.get_by_role('button',name='批量导出',exact=True).last.press('Enter',timeout=5000)
                    shop.get_by_text('批量导出订单',exact=True).wait_for(timeout=6000)
                    shop.wait_for_timeout(800)
                    tip=shop.get_by_text('我知道了',exact=True).last
                    if tip.is_visible():tip.click(timeout=3500)
                    shop.get_by_text('对账报表',exact=True).last.click(timeout=4000)
                    form=shop.locator('body').inner_text().split('批量导出订单')[-1]
                    require(all_order_filters(form,dialog=True),'旧单查询范围不符')
                    resolve_mall_id(cdp,[],mid)
                    mark(folder,mid,'order_request','ok','')
                    with shop.context.expect_page(timeout=14000) as popup:
                        shop.get_by_role('button',name='生成报表',exact=True).last.press('Enter',timeout=4500)
                    history.close()
                    history=popup.value
                    history.wait_for_url('**/orders/exportExcel**',timeout=15000)
                    found=find_export(history,first)
                require(found is not None,'待生成历史订单明细')
                button,(start,end)=found
                action=button.locator('xpath=ancestor-or-self::button[1]')
                require(action.is_visible() and action.is_enabled(),'历史账单未就绪')
                with download(history,action,('.csv','.zip'),folder,keyboard=True) as path:
                    resolve_mall_id(cdp,[],mid)
                    n=save(db,mid,path,missing,first,start,end,credits=credits)
                    if missing:_schedule(db,folder,mid,first,after_download=True)
                    outstanding=credits-prior_receipts.originals(db,mid,str(first)).keys()
                    print('已核实历史订单 SKU',n,'跨期回款原单',len(credits)-len(outstanding),flush=True)
                    require(n==len(missing) and not outstanding,'历史订单凭证尚未采全')
            finally:history.close()
