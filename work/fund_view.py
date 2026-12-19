"""Official balance, restrictions and deposit statements. No recipient/bank data is retained."""
from contextlib import closing
import datetime as dt
import re

from business_ledger import connect,stamp,TZ
from merchant_exports import require
from profit_store import cash
from statement_sync import portal


def init(db):
    db.executescript("""
      create table if not exists fund_view(mid integer,checked text,total integer,available integer,
        store_deposit integer,activity_deposit integer,limited integer,primary key(mid,checked));
      create table if not exists fund_limits(mid integer,checked text,idx integer,reason text,amount integer,
        primary key(mid,checked,idx));
      create table if not exists fund_limit_checks(mid integer,checked text,rows_seen integer,
        primary key(mid,checked));
      create table if not exists deposit_rows(mid integer,happened text,account text,kind text,amount integer,
        seq integer,primary key(mid,happened,account,kind,amount,seq));
    """)


def amount(text,signed=False):
    return cash(text.replace(',','').removesuffix('元').strip(),signed)


def activity_deposit(value):
    # The activity card can append a grade directly to the numeric balance.
    match=re.fullmatch(r'([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(\.[0-9]{1,2})?\s*元?\s*(?:[A-Z]档)?',value.strip())
    require(match is not None,'活动保证金金额待核')
    return amount(match[1]+(match[2] or ''))


def snapshot(page):
    def get(selector):
        return page.locator('.finance-'+selector).inner_text(timeout=4500).strip()
    total=amount(get('balance-container-content-main-amount'))
    available=None
    if page.locator('.finance-balance-container-content-main-limit').count():
        match=re.fullmatch(r'含可用余额[：:]\s*([0-9.,]+)',get('balance-container-content-main-limit'))
        if match:available=amount(match[1])
    return (total,available,amount(get('mall-deposit-card-body-amount')),
            activity_deposit(get('act-deposit-card-body-amount')),int(page.locator('.finance-balance-container-lock').count()>0))


def table(page,expected,size):
    if expected==['限制原因','限制金额(元)']:
        # The restriction page also has a table-free empty state. A blank
        # page, a failed request or another widget's placeholder is not one.
        area='.restrict-record-container .restrict-main-wrapper'
        marker=area+' .no-content-info'
        page.locator('thead:visible, '+marker+':visible').first.wait_for(timeout=5400)
        message=page.locator(marker)
        if message.count():
            region=page.locator(area)
            require(region.count()==message.count()==1 and message.is_visible()
                    and not page.locator('table, [aria-busy="true"]:visible').count()
                    and region.inner_text().strip()==message.inner_text().strip()=='暂无相关限制记录',
                    '资金限制空结果不明确')
            return []
    columns=page.locator('thead').first.inner_text(timeout=5400).split()
    require(columns[:len(expected)]==expected,'资金栏目变化')
    rows=page.locator('tbody tr').evaluate_all(
        '(rs,n)=>rs.map(r=>Array.from(r.cells).slice(0,n).map(x=>x.innerText.trim()))',size)
    if not rows or rows==[['暂无数据']]:
        require(page.get_by_text('暂无数据',exact=True).count()>0,'缺少明确空结果')
        return []
    require(all(len(row)==size for row in rows),'资金明细字段缺失')
    return rows


def collect(folder,cdp,mid,port,first):
    from collect_details import resolve_mall_id
    with closing(connect(folder)) as db:
        init(db)
        with portal(cdp,mid,port,'资金中心','cashier.pinduoduo.com') as page:
            data=snapshot(page)
            resolve_mall_id(cdp,[],mid)
            checked=stamp()
        with portal(cdp,mid,port,'资金限制','mms.pinduoduo.com') as page:
            rows=table(page,['限制原因','限制金额(元)'],2)
            resolve_mall_id(cdp,[],mid)
            with db:
                db.execute('insert into fund_view values(?,?,?,?,?,?,?)',(mid,checked,*data))
                db.execute('insert into fund_limit_checks values(?,?,?)',(mid,checked,len(rows)))
                for n,(reason,v) in enumerate(rows):
                    require(reason and len(reason)<150,'限制原因异常')
                    db.execute('insert into fund_limits values(?,?,?,?,?)',(mid,checked,n,reason,None if v=='见限制说明' else amount(v)))
        with portal(cdp,mid,port,'保证金','cashier.pinduoduo.com') as page:
            rows=table(page,['入账时间','保证金类型','账务类型'],4)
            resolve_mall_id(cdp,[],mid)
            from collections import Counter
            counts=Counter()
            with db:
                for when,account,kind,v in rows:
                    if dt.datetime.fromisoformat(when).date()<first:continue
                    key=(mid,when,account,kind,amount(v,True))
                    counts[key]+=1
                    db.execute('insert or ignore into deposit_rows values(?,?,?,?,?,?)',(*key,counts[key]))
            print('资金概览已采，保证金记录',len(rows),flush=True)
