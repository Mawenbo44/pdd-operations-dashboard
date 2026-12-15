"""Public product cards in the merchant's 批发采购 menu. No cart or order actions."""
import datetime as dt
import json
import re
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import business_ledger as ledger
import competition

HOST = 'pifa.pinduoduo.com'
BASE = 'https://' + HOST + '/goods/detail/?gid='


def _page(url, path):
    from statement_sync import _allowed
    return _allowed(url, (HOST,)) and urlsplit(url).path.rstrip('/') == path


def _name(value):
    s = ' '.join(str(value or '').split())
    if re.search(r'[<>\x00-\x1f]|\d{9,}|微信|手机号|://', s) or len(s)>150:
        return ''
    return s


def _price(s):
    m = re.fullmatch(r'[¥￥]\s*(\d{1,7}(?:\.\d{1,2})?)', s.strip())
    if m:
        return int(Decimal(m[1])*100) or None


def parse(card, term, checked):
    if not _page(card['link'], '/goods/detail'):
        return
    gids = parse_qs(urlsplit(card['link']).query).get('gid', [])
    if len(gids)!=1 or not re.fullmatch(r'[1-9]\d{0,18}',gids[0]):
        return
    parts = [s.strip() for s in card['text'].splitlines() if s.strip()]
    if not 2<=len(parts)<=6:
        return
    title = _name(parts[0])
    amounts = [x for x in map(_price, parts[1:]) if x]
    if not competition.related(title,term) or len(amounts)!=1:
        return
    sold, moq = set(), None
    for line in parts[1:]:
        m = re.fullmatch(r'已售\s*(\d{1,10}(?:\.\d{1,2})?)(万?)(\+?)件',line)
        if m and ('.' not in m[1] or m[2]):
            sold.add((int(Decimal(m[1])*(10000 if m[2] else 1)), bool(m[3])))
        elif line.startswith('已售'):
            sold.add((None, False))
        batch = re.match(r'全店([1-9]\d{0,5})件起批', line)
        if batch:
            moq = int(batch[1])
    sales, lower = next(iter(sold)) if len(sold)==1 else (None, False)
    return dict(title=title, sku='', price=amounts[0], level='goods', checked=checked,
                source='拼多多批发 · 搜索展示价', channel='wholesale', url=BASE+gids[0],
                supplier='', moq=moq, sales=None, goodsSales=sales, salesLower=lower,
                period='商品已售，平台未标周期', salesUnit='件')


def variants(row, detail):
    # The listing and price must belong to one visible SKU row on the same product.
    if row['title']!=_name(detail.get('title')):
        return []
    supplier = _name(detail.get('supplier'))
    result = {}
    for name, price in detail['skus'][:15]:
        spec, amount = _name(name), _price(price)
        if not spec or not amount:
            continue
        if spec in result and result[spec]['price']!=amount:
            return []
        result[spec] = dict(row, level='sku', price=amount, sku=spec,
                            source='拼多多批发 · 规格批发价', supplier=supplier)
    return list(result.values())


def _detail(page, link, row):
    tab = page.context.new_page()
    try:
        tab.goto(link, wait_until='domcontentloaded', timeout=11000)
        tab.locator('.sku-list-row .sku-price:visible').first.wait_for(timeout=4500)
        if not _page(tab.url,'/goods/detail') or parse_qs(urlsplit(tab.url).query).get('gid')!=[row['url'].split('=')[-1]]:
            return []
        info = tab.evaluate("""()=> {
          const text=(p,s)=>p.querySelector(s)?.innerText||'';
          return {title:text(document,'.goods-n-title'),supplier:text(document,'.store-name'),
            skus:[...document.querySelectorAll('.sku-list-row')].filter(e=>e.getClientRects().length)
             .map(e=>[text(e,'.sku-title'),text(e,'.sku-price')])}
        }""")
        return variants(row,info)
    finally:
        tab.close()


def search(page,term,checked):
    from playwright.sync_api import TimeoutError as WaitTimeout
    if not _page(page.url,'') or not re.fullmatch('[一-龥]{2,8}',term):
        raise ValueError('未找到批发采购搜索入口')
    box = page.locator('input:visible')
    box.fill(term,timeout=3500)
    if box.input_value()!=term:
        raise ValueError('关键词不一致')
    opened = []
    page.on('popup',lambda p: opened.append(p))
    try:
        page.get_by_text('搜索',exact=True).click(timeout=4500)
        page.wait_for_timeout(2400)
        result = opened[0] if opened else page
        goods = result.locator('a.goods-cont:visible')
        goods.first.wait_for(timeout=8500)
        if not _page(result.url,'/search'):
            raise ValueError('批发搜索未授权')
        cards = goods.evaluate_all('els=>els.slice(0,20).map(e=>({link:e.href,text:e.innerText}))')
        seen, rows, attempts = set(), [], 0
        for card in cards:
            row = parse(card,term,checked)
            if not row or row['url'] in seen:
                continue
            seen.add(row['url'])
            details = []
            if attempts<4:
                attempts+=1
                try:
                    details = _detail(result,card['link'],row)
                except WaitTimeout:
                    attempts=4
            rows.extend(details or [row])
        return rows
    finally:
        for tab in opened:
            tab.close()


def _snapshot(rows,term,checked):
    """Rebuild only the public offer fields, keeping product sales off SKU metrics."""
    if (not isinstance(term,str) or not re.fullmatch('[一-龥]{2,8}',term)
            or not isinstance(rows,list) or not 1<=len(rows)<=80):
        raise ValueError('批发快照范围无效')
    items = []
    seen = set()
    for row in rows:
        if (not isinstance(row,dict) or competition._local_stamp(row.get('checked'))!=checked
                or any(not isinstance(row.get(k,''),str) for k in ('title','sku','supplier'))):
            raise ValueError('批发快照时点不符')
        title, sku = _name(row.get('title')), _name(row.get('sku'))
        level, price, url = (row.get(k) for k in ('level','price','url'))
        sales, lower, moq = (row.get(k) for k in ('goodsSales','salesLower','moq'))
        if (row.get('channel')!='wholesale' or not competition.related(title,term)
                or level not in ('goods','sku') or (level=='sku')!=bool(sku)
                or type(price) is not int or not 0<price<10**9
                or not isinstance(url,str) or not re.fullmatch(re.escape(BASE)+r'[1-9][0-9]{0,18}',url)
                or (url,sku) in seen
                or (sales is not None and (type(sales) is not int or not 0<=sales<10**14))
                or type(lower) is not bool or (lower and sales is None)
                or (moq is not None and (type(moq) is not int or not 1<=moq<10**6))):
            raise ValueError('批发商品字段无效')
        seen.add((url,sku))
        items.append(dict(title=title, sku=sku, price=price, level=level, checked=checked,
                          source='拼多多批发 · '+('规格批发价' if level=='sku' else '搜索展示价'),
                          channel='wholesale', url=url, supplier=_name(row.get('supplier')),
                          moq=moq, sales=None, goodsSales=sales, salesLower=lower,
                          period='商品已售，平台未标周期', salesUnit='件'))
    return items


def save(db,mid,term,checked,rows):
    checked = competition._local_stamp(checked)
    if not checked or checked>ledger.stamp() or not mid:
        raise ValueError('无可核实的商品')
    rows = _snapshot(rows,term,checked)
    with db:
        if not db.in_transaction:
            db.execute('begin immediate')
        db.execute("""create table if not exists supply_snapshot(
            mid integer,day text,term text,checked text,items text,primary key(mid,day))""")
        if db.execute("""select 1 from supply_snapshot where mid=? and day=?
                         and datetime(checked)>datetime(?) and datetime(checked)<=datetime(?)""",
                      (mid,checked[:10],checked,ledger.stamp())).fetchone():
            return
        db.execute('insert or replace into supply_snapshot values(?,?,?,?,?)',
                   (mid,checked[:10],term,checked,json.dumps(rows,ensure_ascii=False)))
        db.execute("insert or replace into source_state values(?,'wholesale','ok',?,'')",(mid,checked))


def read(folder,mid):
    out = dict(checked=None,term='',rows=[],state='missing')
    if not (Path(folder)/'collection.db').is_file():
        return out
    with closing(ledger.connect(folder,True)) as db:
        tables = {x[0] for x in db.execute("select name from sqlite_master where type='table'")}
        if 'source_state' in tables:
            last = db.execute("select status from source_state where mid=? and source='wholesale'",(mid,)).fetchone()
            if last and last[0]!='ok':
                out['state']='unavailable'
        if 'supply_snapshot' in tables:
            now=ledger.stamp()
            for term,stamp,raw in db.execute("""select term,checked,items from supply_snapshot
                    where mid=? and datetime(checked)<=datetime(?) order by datetime(checked) desc""",(mid,now)):
                checked=competition._local_stamp(stamp)
                if not checked:
                    continue
                try:
                    rows=_snapshot(json.loads(raw),term,checked)
                except (TypeError, ValueError, RecursionError):
                    out['state']='unavailable'
                    continue
                if out['state']=='missing':
                    age=dt.date.fromisoformat(now[:10])-dt.date.fromisoformat(checked[:10])
                    out['state']='stale' if age>dt.timedelta(days=7) else 'ok'
                out.update(term=term,checked=checked,rows=rows)
                break
    return out


def collect(folder,cdp,mid,port):
    from collect_details import resolve_mall_id
    from statement_sync import portal
    with closing(ledger.connect(folder)) as db:
        last=db.execute("select status,stamp from source_state where mid=? and source='wholesale'",(mid,)).fetchone()
        checked=ledger.stamp()
        if last and competition._local_stamp(last[1]):
            if last[0]=='ok' and last[1][:10]==checked[:10]:
                return
            if dt.datetime.fromisoformat(last[1])+dt.timedelta(hours=6)>dt.datetime.fromisoformat(checked):
                return
        term=competition.search_term(folder,mid)
        if not term:
            return
        resolve_mall_id(cdp,[],mid)
        with portal(cdp,mid,port,'批发采购',HOST) as page:
            rows=search(page,term,checked)
        resolve_mall_id(cdp,[],mid)
        save(db,mid,term,checked,rows)
        return len(rows)
