"""Official daily product promotion spreadsheets, including discontinued campaigns."""
from contextlib import closing
import datetime as dt
from pathlib import Path
import re
from urllib.parse import urlsplit
import zipfile

from business_ledger import connect,stamp,dates,TZ,promotions
from detail_store import report_released
from merchant_exports import require,provenance
from profit_store import cash

MONEY=['花费(元)','交易额(元)','净交易额(元)','结算交易额(元)','直接交易额(元)','间接交易额(元)']
COUNTS=['成交笔数','净成交笔数','结算成交笔数','直接成交笔数','间接成交笔数','曝光量','点击量']
COLUMNS=['日期','商品ID','商品名称','推广场景','推广名称','是否已删除']+MONEY+COUNTS
HOST='yingxiao.pinduoduo.com'


def init(db):
    db.executescript("""
    create table if not exists campaign_lines(
        mid integer,day text,idx integer,gid text,title text,scene text,campaign text,removed text,
        spend integer,gmv integer,net integer,settled integer,direct integer,indirect integer,
        orders integer,netorders integer,settledorders integer,directorders integer,indirectorders integer,
        views integer,clicks integer,primary key(mid,day,idx));
    create table if not exists campaign_days(
        mid integer,day text,n integer,amount integer,allocated integer,checked text,digest text,
        primary key(mid,day));
    """)


def number(v):
    value=str(v).strip().replace(',','')
    require(re.fullmatch('[0-9]{1,16}',value),'推广数量无效')
    return int(value)


def promotion_spend(rows):
    # The new workbook splits paid promotion from coupons on every line.
    headers=('总营销花费(元)','推广花费(元)','结算券花费(元)')
    if not rows or not any(k in rows[0] for k in headers):
        return rows
    require('花费(元)' not in rows[0] and set(headers)<=set(rows[0]),'营销商品花费字段不明确')
    result=[]
    for r in rows:
        if not r['日期'].startswith('注：'):
            values=[r[k].strip() for k in headers]
            if '-' not in values:
                total,spend,coupon=[cash(v.replace(',','')) for v in values]
                require(total==spend+coupon,'商品推广与结算券合计不符')
            else:
                require(r.get('推广场景')=='全店托管' and values[1]=='-' and r['日期']!='总计','商品营销花费缺失')
        result.append({**r,'花费(元)':r.get('推广花费(元)','')})
    return result


def parse(rows,start,end,expected):
    rows=promotion_spend(rows)
    require(rows and set(COLUMNS)<=set(rows[0]),'推广商品报表字段变化')
    days=dates(start,end)
    require(all(d in expected for d in days),'推广消耗分天数据未齐')
    grouped={d:[] for d in days}
    totals=[]
    seen=set()
    for row in rows:
        day=row['日期'].strip()
        if day.startswith('注：') and totals:continue
        if day=='总计':
            totals.append(cash(row['花费(元)'].replace(',','')))
            continue
        require(day in grouped and not totals,'报表日期范围不符')
        gid=row['商品ID'].strip()
        require(gid.isdigit() and 0<len(gid)<=22,'报表缺少商品编号')
        key=tuple(row[c] for c in COLUMNS)
        require(key not in seen,'推广商品行重复')
        seen.add(key)
        # The platform explicitly suppresses spend by item for managed campaigns.
        managed=row['推广场景']=='全店托管' and row['花费(元)'].strip()=='-'
        amounts=[None if managed and k=='花费(元)' else cash(row[k].strip().replace(',','')) for k in MONEY]
        counts=[number(row[k]) for k in COUNTS]
        grouped[day].append((gid,row['商品名称'],row['推广场景'],row['推广名称'],row['是否已删除'],*amounts,*counts))
    require(len(totals)==1 and totals[0]==sum(expected[d] for d in days),'推广商品总额与分天支出不符')
    for d,lines in grouped.items():
        require(sum(r[5] for r in lines if r[5] is not None)<=expected[d],'推广商品支出超过当日分天报表')
    return grouped


def save(db,mid,path,start,end):
    from profit_import import read
    require(end<dt.datetime.now(TZ).date(),'当日数据未结')
    require(Path(path).suffix.lower()=='.xlsx','请使用分天推广商品报表')
    with zipfile.ZipFile(path) as xlsx:
        require(sum(f.file_size for f in xlsx.infolist())<80*1024**2,'文件超出范围')
        require('xl/worksheets/sheet2.xml' not in xlsx.namelist(),'报表工作表数量不符')
    rows=read(path)
    with db:
        db.execute('begin immediate')
        expected={day:v for day,v in promotions(db,mid).items() if str(start)<=day<=str(end)}
        usable=valid_days(db,mid)
        grouped=parse(rows,start,end,expected)
        digest=provenance(db,mid,'campaigns',start,end,path,sum(map(len,grouped.values())))
        checked=stamp()
        for day,lines in grouped.items():
            old=db.execute('select allocated,n,amount from campaign_days where mid=? and day=?',(mid,day)).fetchone()
            allocated=sum(x[5] for x in lines if x[5] is not None)
            require(not old or old[0]<=allocated,'推广明细比已核实记录少，待复核')
            if day in usable:
                prior=[tuple(x)[3:] for x in db.execute('select * from campaign_lines where mid=? and day=?',(mid,day))]
                if old[1]==len(prior) and old[2]==expected[day] and keep_previous(prior,lines):continue
            db.execute('delete from campaign_lines where mid=? and day=?',(mid,day))
            db.executemany('insert into campaign_lines values('+','.join(['?']*21)+')',
                           [(mid,day,j,*x) for j,x in enumerate(lines)])
            db.execute('insert or replace into campaign_days values(?,?,?,?,?,?,?)',
                       (mid,day,len(lines),expected[day],allocated,checked,digest))
    return sum(map(len,grouped.values()))


def keep_previous(prior,current):
    """A shorter export can omit inactive campaigns from the same period."""
    from collections import Counter
    before,after=Counter(prior),Counter(current)
    return bool(before-after) and not (after-before) and all(not any(x[5:]) for x in before-after)


def valid_days(db,mid):
    official=promotions(db,mid)
    return {x['day']:dict(x) for x in db.execute("""select d.* from campaign_days d join promotion_report p
        on d.mid=p.mid and d.day=p.day and d.amount=p.amount where d.mid=? and
        d.n=(select count(*) from campaign_lines c where c.mid=d.mid and c.day=d.day) and
        d.allocated=(select coalesce(sum(c.spend),0) from campaign_lines c where c.mid=d.mid and c.day=d.day)""",(mid,))
        if x['day'] in official and x['digest'] and 0<=x['allocated']<=official[x['day']]
        and report_released(x['day'],x['checked'],hour=0)}


def generate(p,start,end):
    from ad_ledger import choose
    p.get_by_text('分天数据',exact=True).first.click(timeout=4500)
    scope=p.get_by_text('推广商品',exact=True).first
    selected="els=>els.map(el=>el.closest('label')?.innerText.trim())"
    if '推广商品' not in p.locator('input:checked').evaluate_all(selected):scope.click(timeout=4500)
    begin=p.get_by_placeholder('开始日期',exact=True).first
    finish=p.get_by_placeholder('结束日期',exact=True).first
    period=(start.strftime('%Y/%m/%d'),end.strftime('%Y/%m/%d'))
    if (begin.input_value(),finish.input_value())!=period:
        begin.click(timeout=5500)
        choose(p,start)
        choose(p,end)
        p.wait_for_timeout(650)
    require((begin.input_value(),finish.input_value())==period,'推广报表日期不符')
    require(p.locator('input:checked').evaluate_all(selected)==['分天数据','推广商品'],'报表范围不符')
    p.get_by_text('生成报表',exact=True).first.click(timeout=5000)
    p.wait_for_timeout(2600)


def collect(folder,cdp,mid,port,first,last):
    from statement_sync import intervals,portal,download
    from collect_details import resolve_mall_id
    with closing(connect(folder)) as db:
        init(db)
        available=set(promotions(db,mid))
        missing=(set(dates(first,last))&available)-set(valid_days(db,mid))
        if not missing:return
        with portal(cdp,mid,port,'推广报表',HOST) as page:
            with page.context.expect_page(timeout=9000) as entered:
                page.get_by_text('报表下载工具',exact=True).first.click(timeout=6000)
            p=entered.value
            try:
                p.get_by_text('报表生成条件',exact=True).first.wait_for(timeout=15000)
                require(urlsplit(p.url).hostname==HOST,'官方报表工具未授权')
                p.wait_for_timeout(1300)
                for n,(start,end) in enumerate(intervals(missing)):
                    if n>=3:break
                    # Refresh recent attribution when yesterday is first collected.
                    if end==last and (end-start).days<6 and set(dates(max(first,end-dt.timedelta(days=6)),end))<=available:
                        start=max(first,end-dt.timedelta(days=6))
                    titles=[f'{prefix}_分天数据_{start:%Y%m%d}至{end:%Y%m%d}' for prefix in ('商品推广','商品营销')]
                    def report_row(titles=titles):
                        matches=p.get_by_text(titles[0],exact=True).or_(p.get_by_text(titles[1],exact=True))
                        return p.locator('tbody tr').filter(has=matches).filter(has_text='推广商品').first
                    resolve_mall_id(cdp,[],mid)
                    if not report_row().count():generate(p,start,end)
                    for attempt in range(6):
                        record=report_row()
                        if record.count() and record.get_by_text('已生成',exact=True).count():break
                        if attempt==5:raise ValueError('推广商品报表生成中，后续补采')
                        p.wait_for_timeout(4500)
                        p.reload(wait_until='domcontentloaded',timeout=20000)
                        p.get_by_text('报表生成条件',exact=True).first.wait_for(timeout=12000)
                        p.wait_for_timeout(900)
                        require(urlsplit(p.url).hostname==HOST,'报表已跳转')
                    with download(p,record.get_by_text('下载',exact=True).first,'.xlsx',folder) as file:
                        resolve_mall_id(cdp,[],mid)
                        require(urlsplit(p.url).hostname==HOST,'报表已跳转')
                        total=save(db,mid,file,start,end)
                        print('推广商品',start,end,total,flush=True)
            finally:p.close()
        require(not (missing-set(valid_days(db,mid))),'推广商品仍有缺口')
