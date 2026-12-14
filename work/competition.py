"""Read-only price leads from the bound merchant's 机会商品 search page."""
from contextlib import closing
import datetime as dt
from decimal import Decimal
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

import business_ledger as ledger

HOST='mms.pinduoduo.com'
# Alias matching is for short opportunity titles only, never spec equivalence.
FAMILIES={
    '白砂糖':('白砂糖','白沙糖','白糖','砂糖','白沙甘蔗'),
    '鲜花':('鲜花','花束','鲜切花','玫瑰花','康乃馨','洋桔梗'),
    '雪莲果':('雪莲果','雪莲薯'),
    '红糖':('红糖',),'冰糖':('冰糖',),'绣球花':('绣球花',),
    '水果玉米':('水果玉米',),'蓝莓':('蓝莓',),'沃柑':('沃柑',),
    '多肉植物':('多肉植物','多肉盆栽'),'咖啡豆':('咖啡豆',)
}
BLOCK={'鲜花':('永生','仿真','假花','干花','花茶','花瓶','花盆','苗木','种子','花苗','精油','香皂',
               '包装纸','包花纸','包装袋','包装盒','花泥','鲜花饼','鲜花酱'),
       '白砂糖':('木糖醇','红糖','代糖','冰糖','棒棒糖','无糖','零糖','糖罐','收纳罐','调料罐',
                 '分装盒','糖勺','专用勺','砂糖橘','砂糖桔','砂糖柑')}


def related(title,term):
    title=''.join(title.split())
    return (bool(term) and not any(word in title for word in BLOCK.get(term,()))
            and any(word in title for word in FAMILIES.get(term,(term,))))


def keyword(names):
    """Use one category term only. No shop identifier or order content in search."""
    names=[str(n) for n in names if n]
    scores={k:sum(1 for n in names if related(n,k)) for k in FAMILIES}
    if any(scores.values()):return max(scores,key=scores.get)
    # Unknown categories: use a repeated short Chinese phrase from public listings.
    scores={}
    for name in names:
        terms=set()
        for part in re.findall('[\u4e00-\u9fff]{2,}',name):
            for size in (2,3,4):
                for index in range(len(part)-size+1):
                    word=part[index:index+size]
                    if re.search('专用|旗舰|正宗|特价|正品|包邮|新款|批发|官方|加厚|优选|新鲜|云南|特产|厂家|热销|直发|直销|专卖|同款|专享|严选|促销|发货|补贴|链接|买一|送一',word):continue
                    terms.add(word)
        for term in terms:scores[term]=scores.get(term,0)+1
    return max((s for s,n in scores.items() if n>=2),key=lambda s:(scores[s],len(s),s),default='')


def search_term(folder,mid):
    with closing(sqlite3.connect((Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        names=[x[0] for x in db.execute("""select goods_name from detail_goods where mall_id=? and goods_name is not null
            order by is_onsale desc,goods_id limit 40""",(mid,))]
    return keyword(names)


def parse(cards,term):
    rows=[]
    seen=set()
    for card in cards[:60]:
        if not isinstance(card,str):continue
        parts=[x.strip() for x in card.splitlines() if x.strip()]
        if len(parts)!=4 or parts[3]!='发布同款':continue
        title,price,heat,_=parts
        if not re.fullmatch(r'[\w\u4e00-\u9fff·、（）()，% +./×-]{2,64}',title) or re.search(r'\d{9,}',title):continue
        m=re.fullmatch(r'[¥￥]\s*(\d{1,6}(?:[.]\d{1,2})?)',price)
        h=re.fullmatch(r'热度\s*(\d{1,6}\+?)',heat)
        if not m or not h:continue
        cents=int(Decimal(m[1])*100)
        if cents<=0 or (title,cents) in seen:continue
        seen.add((title,cents))
        rows.append(dict(title=title,cents=cents,heat=h[1],related=related(title,term)))
    return rows


def fetch(page,term):
    current=page
    popup=None
    try:
        if term:
            button=page.get_by_text('查询',exact=True).first
            box=button.locator('xpath=ancestor::*[.//input][1]').locator('input')
            if box.count()!=1 or not box.is_visible():raise ValueError('机会商品查询入口变化')
            box.fill(term,timeout=4000)
            if box.input_value()!=term:raise ValueError('关键词未确认')
            with page.expect_popup(timeout=11500) as opened:
                button.click(timeout=4500)
            current=popup=opened.value
            popup.wait_for_load_state('domcontentloaded',timeout=13000)
        buttons=current.get_by_text('发布同款',exact=True)
        buttons.first.wait_for(state='visible',timeout=11000)
        url=urlsplit(current.url)
        if (url.scheme!='https' or url.hostname!=HOST or
            url.path.rstrip('/')!=('/goods/goods_list/chance/chance_list' if term else '/goods/goods_list/chance')):
            raise ValueError('非机会商品结果页')
        # Only read visible card text. Never invoke the listing button.
        cards=buttons.evaluate_all("""es=>es.filter(e=>e.getClientRects().length).slice(0,60)
            .map(e=>e.parentElement?.parentElement?.parentElement?.innerText||'')""")
        return parse(cards,term)
    finally:
        if popup is not None:popup.close()


def _local_stamp(value):
    """Reject undated or timezone-ambiguous snapshots and normalize to the store calendar."""
    if not isinstance(value,str) or not re.match(r'^\d{4}-\d\d-\d\d[T ]\d\d:\d\d',value):
        return None
    try:
        moment=dt.datetime.fromisoformat(value)
        if moment.tzinfo is not None:
            return moment.astimezone(ledger.TZ).isoformat(timespec='seconds')
    except (ValueError,OverflowError):
        pass
    return None


def save(db,mid,checked,term,rows):
    if not rows or not mid:raise ValueError('无可核实的展示价')
    checked=_local_stamp(checked)
    if not checked:raise ValueError('展示价采集时间缺失或无效')
    day=checked[:10]
    with db:
        db.execute("""create table if not exists opportunity_prices(
            mid integer,day text,checked text,keyword text,title text,cents integer,heat text,related integer,
            primary key(mid,day,title,cents))""")
        db.execute('delete from opportunity_prices where mid=? and day=?',(mid,day))
        db.executemany('insert into opportunity_prices values(?,?,?,?,?,?,?,?)',
                       [(mid,day,checked,term,r['title'],r['cents'],r['heat'],int(r['related'])) for r in rows])
        db.execute("insert or replace into source_state values(?, 'competition','ok',?,'')",(mid,checked))


def read(folder,mid,start,end):
    """Prefer a capture in the selected period; otherwise label the latest as context."""
    out=dict(day=None,checked=None,keyword='',rows=[],state='missing')
    if not folder or not (Path(folder)/'collection.db').is_file():return out
    with closing(ledger.connect(folder,True)) as db:
        tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        if 'source_state' in tables:
            state=db.execute("select status from source_state where mid=? and source='competition'",(mid,)).fetchone()
            if state and state[0]!='ok':out['state']='unavailable'
        if 'opportunity_prices' not in tables:return out
        # Ignore malformed old rows without hiding the last trustworthy snapshot.
        for day,checked in db.execute("""select distinct day,checked from opportunity_prices
                where mid=? and day<=? order by (day between ? and ?) desc,day desc,checked desc""",
                (mid,ledger.stamp()[:10],start,end)):
            local=_local_stamp(checked)
            if local and local[:10]==day:break
        else:return out
        items=db.execute("""select * from opportunity_prices where mid=? and day=? and checked=?
          order by related desc, cents, title limit 60""",(mid,day,checked)).fetchall()
        if not items:return out
        if out['state']=='missing':out['state']='ok'
        first=items[0]
        out.update(day=first['day'],checked=local,keyword=first['keyword'],
                   rows=[dict(title=r['title'],cents=r['cents'],heat=r['heat'],related=bool(r['related'])) for r in items])
    return out


def collect(folder,cdp,mid,port):
    from collect_details import resolve_mall_id
    from statement_sync import portal
    with closing(ledger.connect(folder)) as db:
        last=db.execute("select status,stamp from source_state where mid=? and source='competition'",(mid,)).fetchone()
        now=dt.datetime.now(ledger.TZ)
        recent=_local_stamp(last[1]) if last else None
        if recent and ((last[0]=='ok' and recent[:10]==str(now.date())) or
                       dt.datetime.fromisoformat(recent)+dt.timedelta(hours=3)>now):return
        term=search_term(folder,mid)
        resolve_mall_id(cdp,[],mid)
        with portal(cdp,mid,port,'机会商品',HOST) as page:
            rows=fetch(page,term)
        resolve_mall_id(cdp,[],mid)
        save(db,mid,ledger.stamp(),term,rows)
        return len(rows)
