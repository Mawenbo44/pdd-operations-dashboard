"""Link missing historical refund orders to original SKU IDs without importing sales."""
from contextlib import closing
from collections import defaultdict
import datetime as dt
import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from business_ledger import connect,stamp,TZ
from merchant_exports import provenance,require
from profit_import import read_order_file, beijing_time, verify_mall


def init(db):
    db.execute("""create table if not exists archive_lines(
        mid integer,sn text,day text,gid text,sku text,spec text,qty integer,
        checked text,digest text,primary key(mid,sn))""")


def needed(db,folder,mid,first):
    recorded={x[0] for x in db.execute('select sn from parts where mid=? union select sn from archive_lines where mid=?',(mid,mid))}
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
        if not when or not (gid.isdigit() and sku.isdigit() and int(sku)>0 and spec and qty>0):continue
        day=dt.datetime.fromisoformat(when).date()
        if day>=before:continue
        if not all(spec==s and type(q) is int and 0<q<=qty for s,q in requested[sn]):continue
        result[sn]=(str(day),gid,sku,spec,qty)
    return result


def save(db,mid,file,missing,first,start,end):
    require(start<=end<=first,'历史订单导出范围无效')
    rows=read_order_file(file)
    for row in rows:
        verify_mall(row,mid)
        when=beijing_time(row['订单成交时间'])
        require(not when or str(start)<=when[:10]<=str(end),'历史订单成交日超出导出范围')
    selected=select(rows,missing,first)
    if not selected:return 0
    with db:
        db.execute('begin immediate')
        digest=provenance(db,mid,'archive_sku',start,end,file,len(selected))
        for sn,line in selected.items():
            current=db.execute('select day,gid,sku,spec,qty from archive_lines where mid=? and sn=?',(mid,sn)).fetchone()
            require(not current or tuple(current)==line,'历史订单凭证变更，暂停更新')
            db.execute('insert or ignore into archive_lines values(?,?,?,?,?,?,?,?,?)',(mid,sn,*line,stamp(),digest))
    return len(selected)


def range_of(text,first):
    dates=re.search(r'拼单成功时间\s*(\d{4}-\d\d-\d\d) \d\d:\d\d\s*到\s*(\d{4}-\d\d-\d\d) \d\d:\d\d',text)
    if not dates or not all(re.search(k+r'\s*全部',text) for k in ('订单状态','售后状态','商品ID','订单编号')):return None
    start,end=map(dt.date.fromisoformat,dates.groups())
    if not (0<(end-start).days<=93 and first-dt.timedelta(days=7)<=end<=first):return None
    return start,end


def collect(folder,cdp,mid,port,first):
    from statement_sync import portal,download
    from collect_details import resolve_mall_id
    with closing(connect(folder)) as db:
        init(db)
        missing=needed(db,folder,mid,first)
        if not missing:return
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
                    from business_ledger import next_request,ORDER_EXPORT_INTERVAL,mark
                    last=db.execute("select stamp from source_state where mid=? and source='order_request'",(mid,)).fetchone()
                    if last and dt.datetime.now(TZ)<next_request(last[0],ORDER_EXPORT_INTERVAL):
                        raise ValueError('等待官方报表导出间隔')
                    times=re.findall(r'生成报表时间[：:]\s*(\d{4}-\d\d-\d\d \d\d:\d\d)',history.locator('body').inner_text())
                    if times and dt.datetime.now(TZ)-dt.datetime.fromisoformat(max(times)).replace(tzinfo=TZ)<dt.timedelta(minutes=6):
                        raise ValueError('等待官方报表导出间隔')
                    shop.get_by_text('3个月前订单',exact=True).first.click(timeout=5000)
                    shop.wait_for_timeout(1800)
                    shop.get_by_role('button',name='批量导出',exact=True).last.press('Enter',timeout=5000)
                    shop.get_by_text('批量导出订单',exact=True).wait_for(timeout=6000)
                    shop.wait_for_timeout(800)
                    tip=shop.get_by_text('我知道了',exact=True).last
                    if tip.is_visible():tip.click(timeout=3500)
                    shop.get_by_text('对账报表',exact=True).last.click(timeout=4000)
                    form=shop.locator('body').inner_text().split('批量导出订单')[-1]
                    require(re.search(r'订单状态\s*全部\s*售后状态\s*全部',form) and
                            all(re.search(k+r'\s*--',form) for k in ('订单编号','商品ID')),'旧单查询范围不符')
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
                    n=save(db,mid,path,missing,first,start,end)
                    print('已核实历史订单 SKU',n,flush=True)
                    require(n==len(missing),'历史订单仍需复核')
            finally:history.close()
