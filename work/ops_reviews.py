"""Read only an authorized store's evaluation list. Persist counts, never order IDs or text."""
from collections import Counter
from contextlib import closing
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

import business_ledger as ledger
import competition


HOST = 'mms.pinduoduo.com'
PAGE = '/goods/evaluation/index'
SIZE = 40
MAX_PAGES = 25
ORDER = re.compile(r'[0-9]{6}-[0-9]{14,16}')
READ = r"""els=>els.map(e=>{
  const t=e.closest('table');
  // Ignore follow-ups and merchant replies. Join only the primary review.
  const dates=[...t.querySelectorAll('[class*=logic_reviewWrapper] > [class*=logic_replyTime]')].map(v=>v.innerText.trim().slice(0,10));
  const orders=[...t.querySelectorAll('[class*=logic_orderInfo]')].flatMap(v=>v.innerText.match(/\b\d{6}-\d{14,16}\b/g)||[]);
  return [dates.length===1?dates[0]:'',orders.length===1?orders[0]:''];
})"""


def _require(ok):
    if not ok:
        raise ValueError('评价范围、分页或归属无法确认，保留上次核验结果')


def _dates(value):
    _require(isinstance(value,str) and re.fullmatch('[0-9]{4}-[0-9]{2}-[0-9]{2}',value))
    return dt.date.fromisoformat(value)


def _check_page(page):
    u = urlsplit(page.url)
    _require(u.scheme == 'https' and u.hostname == HOST and u.path.rstrip('/') == PAGE)
    _require('btn_checked' in (page.get_by_text('近90天', exact=True).first.get_attribute('class',timeout=3000) or ''))


def _total(page):
    value = page.locator('[class*=PGT_totalText]').first.inner_text(timeout=4000)
    match = re.fullmatch(r'共(?:有)?\s*(\d+)\s*条', value.strip())
    _require(match and int(match[1])>0)
    return int(match[1])


def fetch(page):
    _check_page(page)
    total = _total(page)
    headers = page.locator('.evaluation-item-header')
    if total > 10 and page.locator('[class*=PGT_sizeChanger] input').first.input_value() != str(SIZE):
        page.locator('[class*=PGT_sizeChanger]').first.click(timeout=3200)
        page.locator('li[class*=cIL_item]:visible').get_by_text(str(SIZE),exact=True).first.click(timeout=3500)
        headers.nth(min(total,SIZE)-1).wait_for(state='visible',timeout=7000)
    rows = []
    signatures = set()
    for index in range(min(MAX_PAGES, (total+SIZE-1)//SIZE)):
        if index:
            page.wait_for_timeout(950)
            page.locator('li[class*=PGT_next]').first.click(timeout=3400)
        for _ in range(25):
            page.wait_for_timeout(180)
            current = headers.evaluate_all(READ)
            if len(current)==min(SIZE,total-index*SIZE) and current:
                # A first row without a visible identifier may be identical across
                # valid pages. Detect repeats across the whole run, including A-B-A.
                pairs=sorted((day or '',order or '') for day,order in current)
                signature=hashlib.sha256(json.dumps(pairs).encode()).digest()
                if signature not in signatures:
                    signatures.add(signature)
                    break
        else:
            raise ValueError('评价页未完成切换')
        _check_page(page)
        _require(total==_total(page))
        rows.extend(current)
    return rows,total


def aggregate(folder,mid,checked,rows,total):
    checked=competition._local_stamp(checked)
    _require(checked and type(mid) is int and mid>0 and type(total) is int and 0<len(rows)<=total)
    now=_dates(checked[:10])
    dates,refs=[],{}
    for day,order in rows:
        if not day:
            continue
        when=_dates(day)
        _require(0<=(now-when).days<=90 and (not dates or dates[-1]>=when))
        dates.append(when)
        if isinstance(order,str) and ORDER.fullmatch(order):
            refs.setdefault(order,day)
    _require(refs and len(dates)*10>=9*len(rows))
    # Resolve order references only in memory. No sale quantity, review content or customer fields enter features.
    lookup={}
    with closing(sqlite3.connect((Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        for sn,day,goods,sku in db.execute('select sn,day,goods_id,sku from p_sale where mid=? and day>=?',
                                         (mid,str(now-dt.timedelta(days=89)))):
            if sn not in refs:
                continue
            if sn in lookup or not goods or not sku or not day or day>refs[sn] or day>=str(now):
                lookup[sn]=None
            else:
                lookup[sn]=(day,refs[sn],str(goods),str(sku))
    counts=Counter(v for v in lookup.values() if v)
    _require(counts)
    return dict(start=str(min(dates)),end=str(max(dates)),checked=checked,total=total,seen=len(rows),
                unique=len(refs),matched=sum(counts.values()),
                state='ok' if total==len(refs)==len(rows)==sum(counts.values()) and total<2000 else 'partial',
                rows=[dict(mid=mid,day=d,reviewDay=r,goodsId=goods,sku=sku,count=n)
                      for (d,r,goods,sku),n in sorted(counts.items())])


def _clean(mid,report):
    """Whitelist aggregates both before storage and when reading historical snapshots."""
    _require(type(mid) is int and mid>0 and isinstance(report,dict))
    keys=('state','checked','start','end','total','seen','unique','matched')
    out={k:report.get(k) for k in keys}
    checked=out['checked']
    _require(checked and competition._local_stamp(checked)==checked and out['state'] in ('ok','partial'))
    today=_dates(checked[:10])
    start,end=_dates(out['start']),_dates(out['end'])
    _require(today-dt.timedelta(days=90)<=start<=end<=today)
    _require(all(type(out[k]) is int for k in ('matched','unique','seen','total')) and
             0<out['matched']<=out['unique']<=out['seen']<=out['total'] and
             (out['state']=='partial' or out['matched']==out['total']))
    _require(isinstance(report.get('rows'),list))
    groups=set()
    rows=[]
    for r in report['rows']:
        _require(isinstance(r,dict) and type(r.get('mid')) is int and r['mid']==mid and
                 type(r.get('count')) is int and r['count']>0)
        day,review=_dates(r.get('day')),_dates(r.get('reviewDay'))
        _require(today-dt.timedelta(days=89)<=day<today and day<=review and start<=review<=end)
        _require(all(isinstance(r.get(k),str) and re.fullmatch('[a-zA-Z0-9_-]{1,64}',r[k])
                     and not ORDER.search(r[k]) for k in ('goodsId','sku')))
        key=(day,review,r['goodsId'],r['sku'])
        _require(key not in groups)
        groups.add(key)
        rows.append({k:r[k] for k in ('mid','day','reviewDay','goodsId','sku','count')})
    _require(out['matched']==sum(r['count'] for r in rows))
    return dict(out,rows=rows)


def save(db,mid,report):
    report=_clean(mid,report)
    checked=report['checked']
    _require(checked<=ledger.stamp())
    with db:
        db.execute("""create table if not exists review_mix(
                   mid integer, day text, checked text, report text, primary key(mid,day))""")
        old=db.execute('select checked,report from review_mix where mid=? and day=?',(mid,checked[:10])).fetchone()
        if old:
            try:
                previous=_clean(mid,json.loads(old[1]))
                if (previous['checked']==old[0] and old[0]<=ledger.stamp() and
                        (old[0]>=checked or previous['matched']>report['matched'])):
                    return
            except (ValueError,TypeError,RecursionError):
                pass  # A corrupt older row must not prevent a verified refresh.
        db.execute('insert or replace into review_mix values (?,?,?,?)',
                   (mid,checked[:10],checked,json.dumps(report,ensure_ascii=False)))
        db.execute("insert or replace into source_state values(?,'review_mix','ok',?,'')",(mid,checked))
        db.execute("delete from review_mix where mid=? and day<date(?,'-89 day')",(mid,checked[:10]))


def read(folder,mid):
    out=dict(state='missing',checked=None,rows=[],matched=0,seen=0)
    if not (Path(folder)/'collection.db').is_file():
        return out
    with closing(ledger.connect(folder,True)) as db:
        tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        if 'source_state' in tables:
            last=db.execute("select status from source_state where mid=? and source='review_mix'",(mid,)).fetchone()
            if last and last[0]!='ok':
                out['state']='unavailable'
        if 'review_mix' not in tables:
            return out
        now=ledger.stamp()
        for day,checked,raw in db.execute("select day,checked,report from review_mix where mid=? and checked<=? order by day desc limit 8",
                                      (mid,now)):
            try:
                rep=_clean(mid,json.loads(raw))
                _require(checked==rep['checked'] and day==checked[:10])
                if out['state']=='unavailable' or (_dates(now[:10])-_dates(checked[:10])).days>7:
                    rep['state']='unavailable'
                return rep
            except (KeyError,TypeError,ValueError,RecursionError):
                out['state']='unavailable'
    return out


def collect(folder,cdp,mid,port):
    from collect_details import resolve_mall_id
    from statement_sync import portal
    with closing(ledger.connect(folder)) as db:
        last=db.execute("select status,stamp from source_state where mid=? and source='review_mix'",(mid,)).fetchone()
        checked=ledger.stamp()
        if last and competition._local_stamp(last[1]):
            if last[0]=='ok' and last[1][:10]==checked[:10]:
                return
            if dt.datetime.fromisoformat(last[1])+dt.timedelta(hours=6)>dt.datetime.fromisoformat(checked):
                return
        resolve_mall_id(cdp,[],mid)
        with portal(cdp,mid,port,'评价管理',HOST) as page:
            rows,total=fetch(page)
        resolve_mall_id(cdp,[],mid)
        report=aggregate(folder,mid,checked,rows,total)
        save(db,mid,report)
        return report['matched']
