"""Read the official daily table's missing markers. Never decode or infer its displayed digits."""
from contextlib import closing
import datetime as dt

from business_ledger import TZ,connect,stamp,dates
from merchant_exports import require
from statement_sync import portal,intervals
from source_identity import verify_mall

FIELDS=('payOrdrAmt','payOrdrCnt','payOrdrUsrCnt','payUvRto','sucRfOrdrAmt1d','sucRfOrdrCnt1d')
LABELS=('成交金额(元)','成交订单数','成交买家数','成交转化率','退款金额(元)','退款单数')


def init(db):
    db.execute("""create table if not exists trade_display(
      mid integer,day text,markers text,checked text,primary key(mid,day))""")


def parse(values,start,end):
    expected=dates(start,end)
    mapping={d[5:]:d for d in expected}
    require(len(mapping)==len(expected) and len(values)==len(expected),'表格日期不全')
    result={}
    for label,markers in values:
        day=mapping.get(label)
        require(day and day not in result and len(markers)==6 and set(markers)<={'-','V'},'表格内容不完整')
        result[day]=markers
    return result


def read(page,lo,hi):
    from incremental_collect import select_day
    page.get_by_text('自定义',exact=True).first.evaluate('e=>e.click()')
    page.wait_for_timeout(450)
    select_day(page,lo)
    select_day(page,hi)
    confirm=page.get_by_role('button',name='确认',exact=True).last
    require(confirm.is_enabled(),'交易日报日期尚未开放')
    confirm.click(timeout=6000)
    page.wait_for_timeout(2400)
    return read_table(page,lo,hi)


def read_table(page,lo,hi):
    headers=page.locator('thead').first.inner_text().split()
    require(headers[0]=='统计时间' and all(h in headers for h in LABELS),'交易指标变化')
    indices=[headers.index(h) for h in LABELS]
    table=page.locator('table').nth(1)
    values=table.evaluate("""(t,idx)=>Array.from(t.rows).filter(r=>r.cells[0].innerText.trim()!=='合计')
        .map(r=>[r.cells[0].innerText.trim(),idx.map(i=>{
          const s=r.cells[i]?.innerText.trim();
          return !s?'?':s==='--'?'-':'V'
        }).join('')])""",indices)
    return parse(values,lo,hi)


def collect(folder,cdp,mid,port,first,last):
    """A blank last release cannot prove zero if actual payments exist."""
    import json,sqlite3
    from traffic import payment_activity
    prior=dt.datetime.now(TZ).date()-dt.timedelta(days=1)
    if first<=prior<=last:
        with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as main:
            row=main.execute("select payload from detail_daily where mall_id=? and state_date=?",
                             (mid,str(prior))).fetchone()
        if row:
            raw=json.loads(row[0])
            verify_mall(raw,mid)
            if raw.get('stateDate')==str(prior) and all(raw.get(k) is None for k in FIELDS):
                with closing(connect(folder,True)) as db:
                    delayed=payment_activity(db,mid,str(prior))
                if delayed:
                    if first<prior:_collect(folder,cdp,mid,port,first,prior-dt.timedelta(days=1))
                    return 'waiting'
    return _collect(folder,cdp,mid,port,first,last)


def released_markers(db,mid):
    from detail_store import report_released
    return {d:v for d,v,ts in db.execute("select day,markers,checked from trade_display where mid=?",(mid,))
            if report_released(d,ts)}


def _collect(folder,cdp,mid,port,first,last):
    import sqlite3,json
    from collect_details import resolve_mall_id
    now=dt.datetime.now(TZ)
    if now.hour<3:
        last=min(last,now.date()-dt.timedelta(days=2))
        if first>last:return
    with closing(connect(folder)) as db,closing(sqlite3.connect(
            (folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as main:
        init(db)
        needed=set()
        prior=released_markers(db,mid)
        for day,payload in main.execute('select state_date,payload from detail_daily where mall_id=? and state_date between ? and ?',
                                        (mid,str(first),str(last))):
            raw=json.loads(payload)
            verify_mall(raw,mid)
            expected=''.join('-' if raw.get(k) is None else 'V' for k in FIELDS)
            if '-' in expected and prior.get(day)!=expected:needed.add(day)
        if not needed:return
        with portal(cdp,mid,port,'交易数据','mms.pinduoduo.com') as page:
            # The merchant's seven-day view can be published before the custom calendar opens.
            recent=now.date()-dt.timedelta(days=7)
            recent_end=now.date()-dt.timedelta(days=1)
            use_recent=last==recent_end and any(d>=str(recent) for d in needed)
            if use_recent:
                preset=page.get_by_text('7日',exact=True).first
                preset.wait_for(state='visible',timeout=5500)
                require(preset.is_enabled(),'七日交易数据尚未开放')
                preset.evaluate('e=>e.click()')
                page.wait_for_timeout(2300)
            page.get_by_text('表格',exact=True).first.evaluate('e=>e.click()')
            page.wait_for_timeout(1600)
            if use_recent:
                result=read_table(page,recent,recent_end)
                resolve_mall_id(cdp,[],mid)
                with db:db.executemany('insert or replace into trade_display values(?,?,?,?)',
                     [(mid,d,s,stamp()) for d,s in result.items() if d in needed])
                needed.difference_update(result)
                last=recent-dt.timedelta(days=1)
            if not needed:return
            for lo,hi in intervals(dates(first,last)):
                if not needed.intersection(dates(lo,hi)):continue
                result=read(page,lo,hi)
                resolve_mall_id(cdp,[],mid)
                with db:db.executemany('insert or replace into trade_display values(?,?,?,?)',
                     [(mid,d,s,stamp()) for d,s in result.items()])
                print('交易概况',lo,hi,len(result),sum('-' in v for v in result.values()),flush=True)
