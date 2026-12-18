"""Link historical refund SKUs and cross-period receipts without importing sales."""
from contextlib import closing
from collections import defaultdict
import datetime as dt
import re
import sqlite3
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


def needed(db,folder,mid,first):
    recorded={x[0] for x in db.execute('select sn from parts where mid=?',(mid,))}
    recorded.update(prior_receipts.specifications(db,mid,str(first)))
    with closing(sqlite3.connect((Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as orig:
        recorded.update(x[0] for x in orig.execute('select sn from p_sale where mid=? and day is not null',(mid,)))
    missing=defaultdict(list)
    for sn,spec,qty in db.execute('select sn,spec,qty from cases where mid=? and coalesce(day,opened)>=?',(mid,str(first))):
        if sn and sn not in recorded and spec and qty:missing[sn].append((spec,qty))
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


def collect(folder,cdp,mid,port,first):
    from statement_sync import portal,download
    from collect_details import resolve_mall_id
    with closing(connect(folder)) as db:
        init(db)
        missing=needed(db,folder,mid,first)
        credits=prior_receipts.needed(db,mid,first)
        if not missing and not credits:return
        with portal(cdp,mid,port,'订单查询','mms.pinduoduo.com') as shop:
            history=shop.context.new_page()
            try:
                history.goto('https://mms.pinduoduo.com/orders/exportExcel',wait_until='domcontentloaded',timeout=18000)
                def find():
                    # A loading placeholder cannot prove there is no matching
                    # export, and must not trigger a second generation request.
                    history.wait_for_function("""() => /下载报表|暂无数据|暂无报表|报表生成中/.test(document.body.innerText)""",
                                              timeout=14500)
                    history.wait_for_function("()=>!document.body.innerText.includes('报表生成中')",timeout=60000)
                    require(urlsplit(history.url).hostname=='mms.pinduoduo.com','订单导出页面已跳转')
                    for b in history.get_by_text('下载报表',exact=True).all():
                        card=b.locator('xpath=ancestor::*[contains(., "拼单成功时间") and contains(., "生成报表时间")][1]')
                        if not card.count():continue
                        bounds=range_of(card.inner_text(),first)
                        if bounds:return b,bounds
                    return None
                found=find()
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
                    history.wait_for_function("()=>!document.body.innerText.includes('报表生成中')",timeout=60000)
                    found=find()
                require(found is not None,'待生成历史订单明细')
                button,(start,end)=found
                action=button.locator('xpath=ancestor-or-self::button[1]')
                require(action.is_visible() and action.is_enabled(),'历史账单未就绪')
                with download(history,action,('.csv','.zip'),folder,keyboard=True) as path:
                    resolve_mall_id(cdp,[],mid)
                    n=save(db,mid,path,missing,first,start,end,credits=credits)
                    outstanding=credits-prior_receipts.originals(db,mid,str(first)).keys()
                    print('已核实历史订单 SKU',n,'跨期回款原单',len(credits)-len(outstanding),flush=True)
                    require(n==len(missing) and not outstanding,'历史订单凭证尚未采全')
            finally:history.close()
