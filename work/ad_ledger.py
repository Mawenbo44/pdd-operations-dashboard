"""Read the merchant-visible daily account ledger. No balance-changing actions."""
from contextlib import closing
import datetime as dt
import json
import re
from urllib.parse import urlsplit

from business_ledger import connect, dates, record, failure, stamp, TZ
from profit_store import cash

HEADERS=['时间','交易 ID','资金类型','流水类型','交易金额 (元)','余额 (元)','摘要']
HOST='yingxiao.pinduoduo.com'


def init(db):
    db.executescript("""
        create table if not exists ad_flow(
            mid integer, day text, idx integer, happened text, flow_id text, fund text, direction text,
            amount integer, balance integer, category text, summary text,
            primary key(mid,day,idx));

    """)


def money(v):
    return cash(v.replace(',','').strip(),True)


def normalize(cells):
    when,tx,fund,direction,value,left,description=[x.strip() for x in cells]
    at=dt.datetime.strptime(when,'%Y/%m/%d %H:%M:%S')
    amount=money(value)
    if not fund or not description or direction not in ('支出','收入') or (
            direction=='支出' and amount>0 or direction=='收入' and amount<0):
        raise ValueError('推广资金类型或金额异常')
    if direction=='支出' and description.startswith('推广支出'):
        category='推广消耗'
    elif direction=='收入' and description.startswith('现金充值'):
        category='充值'
    elif direction=='收入' and description.startswith('红包发放'):
        category='红包发放'
    elif '冲正' in description:
        category='账户冲正'
    elif direction=='收入' and ('退款' in description or '退回' in description):
        category='推广退款'
    elif direction=='收入' and '返款' in description:
        category='活动返款'
    else:
        category='待分类'
    if category in ('充值','红包发放'):
        # Keep only the day and category needed to verify the platform's pagination count.
        return str(at.date()),None,None,None,None,None,None,category,None
    summary=re.split('[【\\[]',description)[0][:120]
    return (str(at.date()),str(at),None if tx in ('','-') else tx,fund,direction,amount,
            None,category,summary)


def save(db,mid,start,end,rows,expected):
    counts=dict.fromkeys(dates(start,end),0)
    if len(rows)!=expected or not mid:
        raise ValueError('推广流水总数变化')
    values=[]
    from collections import Counter
    seen=Counter()
    for cells in rows:
        row=normalize(cells)
        day=row[0]
        if day not in counts or (row[1] and row in seen):
            raise ValueError('推广流水日期异常或有重复')
        seen[row]+=1
        counts[day]+=1
        values.append((mid,day,counts[day],*row[1:]))
    with db:
        db.execute('begin immediate')
        old=db.execute("""select day,happened,flow_id,fund,direction,amount,NULL,category,summary
            from ad_flow where mid=? and day between ? and ?""",(mid,str(start),str(end)))
        if Counter(tuple(r) for r in old)-seen:
            raise ValueError('既有推广流水发生变化，请复核')
        db.execute('delete from ad_flow where mid=? and day between ? and ?',(mid,str(start),str(end)))
        db.executemany('insert into ad_flow values(?,?,?,?,?,?,?,?,?,?,?)',values)
        record(db,mid,'ad_account',counts)


def choose(page,day):
    cell=page.locator(f'td.anq-picker-cell-in-view[title="{day}"]')
    for _ in range(6):
        if cell.count()==1:
            if 'disabled' in cell.get_attribute('class'):
                raise ValueError('推广日期不可选')
            cell.click(timeout=4000)
            return
        visible=page.locator('td.anq-picker-cell-in-view')
        direction='prev' if str(day)<visible.first.get_attribute('title') else 'next'
        page.locator(f'.anq-picker-header-{direction}-btn:visible').first.click(timeout=4000)
        page.wait_for_timeout(400)
    raise ValueError('推广日历切换失败')


def read_interval(page,start,end):
    begin=page.get_by_placeholder('开始日期',exact=True).first
    finish=page.get_by_placeholder('结束日期',exact=True).first
    period=(start.strftime('%Y/%m/%d'),end.strftime('%Y/%m/%d'))
    def selected():
        return begin.input_value(),finish.input_value()
    if selected()!=period:
        begin.click(timeout=5000)
        choose(page,start)
        choose(page,end)
        if selected()!=period:
            raise ValueError('推广账户查询日期不符')
        page.get_by_text('查询',exact=True).last.click(timeout=5000)
        page.wait_for_timeout(1600)
    result=[]
    expected=None
    for number in range(1,101):
        page.locator('.anq-spin-spinning').first.wait_for(state='hidden',timeout=15000)
        if selected()!=period or page.locator('thead th').all_inner_texts() != HEADERS:
            raise ValueError('推广账户查询条件或字段变化')
        pager=page.locator('.anq-pagination-total-text').first
        if not pager.count():
            # The official daily report omits pagination entirely when it explicitly says 暂无数据.
            empty=page.locator('tbody').get_by_text('暂无数据',exact=True)
            if number==1 and empty.count() and empty.first.is_visible():
                page.wait_for_timeout(1200)
                if (selected()==period and empty.first.is_visible() and
                        not page.locator('.anq-spin-spinning,tbody tr.anq-table-row,.anq-message-error').count()):
                    return [],0
            raise ValueError('推广账户未提供可核对的笔数')
        current=int(re.search(r'共\s*([0-9,]+)\s*条',pager.inner_text())[1].replace(',',''))
        if expected is None:expected=current
        if current!=expected:raise ValueError('推广流水笔数变化')
        rows=page.locator('tbody tr.anq-table-row').evaluate_all('nodes=>nodes.map(r=>Array.from(r.cells).map(t=>t.innerText))')
        result.extend(rows)
        if len(result)==expected:
            return result,expected
        if not rows or len(result)>expected:break
        page.locator('li.anq-pagination-next:not(.anq-pagination-disabled)').click(timeout=4000)
        page.locator(f'li.anq-pagination-item-{number+1}.anq-pagination-item-active').wait_for(timeout=5000)
        page.wait_for_timeout(900)
    raise ValueError('推广流水分页不完整')


def settled(day,when):
    from business_ledger import observed_stamp
    seen=observed_stamp(when)
    if not seen:return False
    t=dt.datetime.fromisoformat(seen)
    return t >= dt.datetime.combine(dt.date.fromisoformat(day)+dt.timedelta(days=1),dt.time(11),TZ)


def checked_days(db,mid):
    from business_ledger import ad_days,promotion_rechecks
    accounts=ad_days(db,mid)
    return {day for day,row in accounts.items() if row['settled'] and not row['unknown']} - promotion_rechecks(db,mid,accounts)


def outstanding(db,mid,first,last):
    """Keep closed and reconciled days out of a missing day's account query."""
    from statement_sync import intervals
    return list(intervals(set(dates(first,last))-checked_days(db,mid)))


def collect(folder,cdp,mid,port,first,last):
    from playwright.sync_api import sync_playwright
    from collect_details import resolve_mall_id
    from contextlib import ExitStack
    with closing(connect(folder)) as db, ExitStack() as resources:
        init(db)
        ranges=outstanding(db,mid,first,last)
        if not ranges:return
        pw=resources.enter_context(sync_playwright())
        ctx=pw.chromium.connect_over_cdp(f'http://127.0.0.1:{port}').contexts[0]
        from statement_sync import menu_link
        resolve_mall_id(cdp,[],mid)
        link=menu_link(ctx,'推广账户')
        if urlsplit(link).hostname!=HOST:raise ValueError('推广账户入口异常')
        page=ctx.new_page()
        try:
            page.goto(link,wait_until='domcontentloaded')
            page.get_by_text('财务流水',exact=True).first.wait_for(timeout=16000)
            page.wait_for_timeout(1800)
            if urlsplit(page.url).hostname!=HOST: raise ValueError('推广账户未授权')
            resolve_mall_id(cdp,[],mid)
            page.get_by_text('财务流水',exact=True).first.click(timeout=7000)
            page.get_by_placeholder('开始日期',exact=True).first.wait_for(timeout=10000)
            page.wait_for_timeout(2200)
            for start,end in ranges[:12]:
                try:
                    rows,n=read_interval(page,start,end)
                    if urlsplit(page.url).hostname!=HOST:raise ValueError('推广账户页面发生变化')
                    resolve_mall_id(cdp,[],mid)
                    save(db,mid,start,end,rows,n)
                    print('推广流水',start,end,n,flush=True)
                except Exception:
                    failure(db,mid,'ad_account',start,end)
                    raise
            if len(ranges)>12:raise ValueError('推广账户仍有缺日，下次继续补采')
        finally:
            page.close()
