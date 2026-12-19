"""Order-detail evidence of merchant discounts. Never synthesize a coupon from a daily gap."""
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
import datetime as dt
import re
import time

from business_ledger import TZ, connect, mark, stamp
from profit_import import NO_DEAL_REFUND
from profit_store import cash


class DetailUnavailable(ValueError):
    """A single visible order's format is unsupported. Never covers identity errors."""


# Only the seller's discount column is eligible. Neither the label nor the
# price gap alone certifies an amount. Bump when adding a supported source.
SOURCE_VERSION=1
STORE_SOURCES={
    **dict.fromkeys(('商家营销优惠','限时立减','店铺限时立减','直播间专属券','店铺直播间专属券',
                     '关注券','收藏券','复购券','店铺关注券','店铺收藏券','店铺复购券'),'marketing'),
    '跨店满减':'threshold',
}


def _label(source):
    # Never echo arbitrary page text, IDs, person names or contact details.
    terms=r'(?:平台|店铺|商家|渠道|新人|新客|老客|会员|专属|尊享|直播间|直播|回购|粉丝|限时|活动|复购|关注|收藏|商品|跨店|首单|优惠|营销|满减|立减|节日|补贴|返现|红包|券)'
    return (source if isinstance(source,str) and len(source)<=18 and re.fullmatch(terms+r'{1,8}',source)
            else '未识别类型')


class UnknownSource(DetailUnavailable):
    def __init__(self,source):
        self.label=_label(source)
        super().__init__(f'尚未识别的店铺优惠来源「{self.label}」')


def init(db):
    db.execute("""create table if not exists discount_attempts(
        mid integer not null,sn text not null,retry text not null,primary key(mid,sn))""")
    db.execute("""create table if not exists discount_source_gaps(
        mid integer not null,sn text not null,paid text not null,day text not null,goods integer not null,
        freight integer not null,received integer not null,revision integer not null,label text not null,
        refresh text not null,primary key(mid,sn))""")
    db.execute("""create table if not exists order_discounts(
        mid integer not null,sn text not null,day text not null,total integer not null,
        received integer not null,marketing integer not null,multi integer not null,
        threshold integer not null,checked text not null,primary key(mid,sn))""")


def parse(lines):
    """Accept only named components in the store discount column, in fen."""
    result = dict(marketing=0, multi=0, threshold=0)
    for value, source in lines:
        if not isinstance(source,str):raise UnknownSource(source)
        source=source.strip()
        if source in STORE_SOURCES:
            kind = STORE_SOURCES[source]
        elif re.fullmatch(r'满[1-9][0-9]*件打[0-9](?:[.][0-9]{1,2})?折',source):
            kind = 'multi'
        elif ((terms:=re.fullmatch(r'满([0-9]+(?:[.][0-9]{1,2})?)元减([0-9]+(?:[.][0-9]{1,2})?)元',source))
              and 0<cash(terms[2])<=cash(terms[1])):
            kind = 'threshold'
        else:
            raise UnknownSource(source)
        result[kind] += cash(value)
    return result


@dataclass(frozen=True)
class Price:
    sn: str
    paid: str
    sold: str | None
    goods: int
    freight: int
    net: int

    @property
    def discount(self):
        return self.goods+self.freight-self.net

    @property
    def key(self):
        # The store detail is identified by order. Undealt payments have no sale date.
        return self.sn,self.sold or self.paid,self.goods,self.net


def _has(db,table):
    return bool(db.execute("select 1 from main.sqlite_master where type='table' and name=?",(table,)).fetchone())


def _price(row):
    (sn,paid_at,deal_at,status,buyer,coupon,income,day,pstatus,total,paid,platform,received,
     shipping,discount)=row
    paid_day,deal=(paid_at or '')[:10],(deal_at or '')[:10] or None
    if (not sn or not paid_day or deal!=day or (buyer,coupon)!=(paid,platform)
            or any(type(v) is not int or v<0 for v in (buyer,coupon,total,shipping))):
        return None
    net=buyer+coupon
    if deal:
        if not paid_at<=deal_at or income!=received or net!=income:
            return None
    elif (not status==pstatus==NO_DEAL_REFUND or income!=received or received not in (None,0,net)):
        return None
    item=Price(sn,paid_day,deal,total,shipping,net)
    if item.discount<0 or (discount is not None and discount!=item.discount):
        return None
    return item


def _lines(db, mid, *, dates=(), sn=None, sale_basis=False, folder=None):
    # Batch by payment date, not the date on the matched product row. A paid
    # order may close tomorrow; an older payment must not be counted again.
    joins=[]
    if _has(db,'payment_terms'):
        joins.append('left join payment_terms t on t.mid=p.mid and t.sn=p.sn')
        # A legacy export has no postage column. In that case the original
        # goods/net identity still has to reconcile exactly with the details.
        terms='case when t.sn is null then 0 else t.freight end,t.discount'
    else:
        terms='0,null'
    if _has(db,'order_discounts'):
        joins.append('left join order_discounts v on v.mid=p.mid and v.sn=p.sn')
        evidence='v.day,v.total,v.received,v.marketing,v.multi,v.threshold'
    else:
        evidence='null,null,null,null,null,null'
    if not sale_basis and _has(db,'payment_orders'):
        source='payment_orders o left join parts p on p.mid=o.mid and p.sn=o.sn'
        columns='o.sn,o.paid_at,o.deal_at,o.status,o.buyer,o.platform,o.income'
        key='o.mid=?'
        target='o.sn' if sn is not None else 'substr(o.paid_at,1,10)'
    else:
        source='parts p'
        columns='p.sn,p.day,p.day,p.status,p.paid,p.platform,p.received'
        key='p.mid=?'
        target='p.sn' if sn is not None else 'p.day'
    if sn is not None:
        key+=' and '+target+'=?'
        values=(mid,sn)
    else:
        if not dates:return
        key+=' and '+target+' between ? and ?'
        values=(mid,min(dates),max(dates))
    sql=f"""select {columns},p.day,p.status,p.total,p.paid,p.platform,p.received,{terms},{evidence}
        from {source} {' '.join(joins)} where {key}"""
    from order_bundles import verified_rows
    carts=verified_rows(db,mid,folder)
    seen=set()
    for row in db.execute(sql,values):
        paid=(row[1] or '')[:10]
        if sn is not None or paid in dates:
            if row[0] in carts:
                if row[0] in seen:continue
                seen.add(row[0])
                cart=carts[row[0]]
                row=tuple(row[:9])+tuple(cart[k] for k in ('total','paid','platform','received'))+tuple(row[13:])
            yield paid,_price(row[:15]),tuple(row[15:])


def save(db, mid, sn, day, total, received, amounts, *, folder=None):
    if (not mid or not sn or set(amounts) != {'marketing','multi','threshold'}
            or any(type(v) is not int or v<0 for v in (total,received,*amounts.values()))):
        raise ValueError('优惠来源与订单金额不符')
    values=(day,total,received,amounts['marketing'],amounts['multi'],amounts['threshold'])
    with db:
        db.execute('begin immediate')
        rows=list(_lines(db,mid,sn=sn,folder=folder))
        if len(rows)!=1 or not rows[0][1] or rows[0][1].key!=(sn,day,total,received):
            raise ValueError('订单或金额已变动')
        _,item,old=rows[0]
        if item.discount<=0 or item.discount!=sum(amounts.values()):
            raise ValueError('优惠来源与订单金额不符')
        if old[0] is not None and old!=values:
            raise ValueError('优惠凭据变化，保留原记录')
        db.execute('delete from discount_attempts where mid=? and sn=?',(mid,sn))
        if _has(db,'discount_source_gaps'):
            db.execute('delete from discount_source_gaps where mid=? and sn=?',(mid,sn))
        if old[0] is None:
            db.execute('insert into order_discounts values(?,?,?,?,?,?,?,?,?)',(mid,sn,*values,stamp()))


@dataclass
class Day:
    seen: set = field(default_factory=set)
    sold: set = field(default_factory=set)
    pending: list = field(default_factory=list)
    unsupported: dict = field(default_factory=dict)
    totals: Counter = field(default_factory=Counter)
    invalid: bool = False
    discounted: int = 0

    def add(self,item,evidence):
        if item is None or item.sn in self.seen:
            self.invalid=True
            return
        self.seen.add(item.sn)
        if item.sold:self.sold.add(item.sold)
        self.totals.update(goods=item.goods,freight=item.freight,net=item.net)
        if not item.discount:
            if evidence[0] is not None:self.invalid=True
            return
        self.discounted+=1
        if evidence[0] is None:
            self.pending.append(item)
            return
        if (evidence[:3]!=item.key[1:] or any(type(v) is not int or v<0 for v in evidence[3:])
                or sum(evidence[3:])!=item.discount):
            self.invalid=True
            return
        self.totals.update(marketing=evidence[3],multi=evidence[4],threshold=evidence[5])

    def proof(self, orders, amount):
        v=self.totals
        if (self.invalid or self.pending or len(self.seen)!=orders or v['net']!=amount or not v['marketing']
                or v['goods']+v['freight']-v['multi']-v['threshold']-v['marketing']!=amount):
            return None
        return dict(goodsTotal=v['goods'],freight=v['freight'],marketingDiscount=v['marketing'],
                    multiDiscount=v['multi'],thresholdDiscount=v['threshold'])


def scan(db,mid,dates,*,sale_basis=False,folder=None):
    groups={d:Day() for d in dates}
    for day,item,evidence in _lines(db,mid,dates=dates,sale_basis=sale_basis,folder=folder):
        groups[day].add(item,evidence)
    if not sale_basis and dates and _has(db,'discount_source_gaps') and any(g.pending for g in groups.values()):
        held={(sn,paid,day,goods,freight,net):_label(label)
              for sn,paid,day,goods,freight,net,label in db.execute("""select sn,paid,day,goods,freight,received,label
                  from discount_source_gaps where mid=? and revision=? and refresh>? and paid between ? and ?""",
                  (mid,SOURCE_VERSION,stamp(),min(dates),max(dates)))}
        for group in groups.values():
            for item in group.pending:
                label=held.get((item.sn,item.paid,item.sold or item.paid,item.goods,item.freight,item.net))
                if label:group.unsupported[item.sn]=label
    return groups


def proof(db, mid, day, orders, income):
    """Compatibility for a single, sale-day evidence check."""
    return scan(db,mid,{day},sale_basis=True)[day].proof(orders,income)


def targets(db, mid, dates):
    groups=scan(db,mid,dates)
    return [item.key for day,group in sorted(groups.items(),reverse=True) if not group.invalid
            for item in sorted(group.pending,key=lambda p:p.sn)]


def _defer(db,mid,sn,delay):
    retry=(dt.datetime.now(TZ)+dt.timedelta(minutes=delay)).isoformat(timespec='seconds')
    with db:
        db.execute("insert or replace into discount_attempts values(?,?,?)",(mid,sn,retry))


def _hold_source(db,mid,item,label):
    # Current format repeated unchanged. Revisit on a rule or order change,
    # or check again after a week in case the platform updated its wording.
    refresh=(dt.datetime.now(TZ)+dt.timedelta(days=7)).isoformat(timespec='seconds')
    with db:
        db.execute("delete from discount_attempts where mid=? and sn=?",(mid,item.sn))
        db.execute("insert or replace into discount_source_gaps values(?,?,?,?,?,?,?,?,?,?)",
                   (mid,item.sn,item.paid,item.sold or item.paid,item.goods,item.freight,item.net,
                    SOURCE_VERSION,label,refresh))


def _work(db,mid,dates,folder):
    groups=scan(db,mid,dates,folder=folder)
    now=stamp()
    retries=dict(db.execute("select sn,retry from discount_attempts where mid=?",(mid,)))
    waiting=0
    due=[]
    invalid=False
    unsupported=set()
    # Finish complete older payment days first. A repeated format error cannot
    # hold up untouched orders, even when a process dies inside the browser.
    for day,group in sorted(groups.items()):
        if group.invalid:
            invalid=True
            continue
        for item in sorted(group.pending,key=lambda i:i.sn):
            if item.sn in group.unsupported:
                unsupported.add(group.unsupported[item.sn])
                continue
            retry=retries.get(item.sn,'')
            if retry>now:
                waiting+=1
            else:
                due.append((bool(retry),day,item.sn,item))
    return [item for _,_,_,item in sorted(due)],waiting,invalid,unsupported


def collect(folder, cdp, mid, port, limit=12, *, budget=90):
    """Bound official requests, keep successful rows and resume per shop."""
    from collect_details import resolve_mall_id
    from payment_evidence import read
    from statement_sync import portal
    today=dt.datetime.now(TZ).date()
    dates={d for d,r in read(folder,mid).items() if r.get('receiptCandidate') is not None
           and str(today-dt.timedelta(days=89))<=d<str(today)}
    if not dates:
        mark(folder,mid,'order_discounts','ok','当前没有需查询的优惠来源。')
        return True
    with closing(connect(folder)) as db:
        init(db)
        due,waiting,invalid,unsupported=_work(db,mid,dates,folder)
        if due:
            deadline=time.monotonic()+budget
            with portal(cdp,mid,port,'订单查询','mms.pinduoduo.com') as page:
                for item in due[:limit]:
                    if time.monotonic()>=deadline:break
                    resolve_mall_id(cdp,[],mid)
                    _defer(db,mid,item.sn,15)
                    try:
                        amounts=read_detail(page,item.sn)
                    except UnknownSource as exc:
                        resolve_mall_id(cdp,[],mid)
                        _hold_source(db,mid,item,exc.label)
                        continue
                    except DetailUnavailable:
                        resolve_mall_id(cdp,[],mid)
                        _defer(db,mid,item.sn,360)
                        continue
                    resolve_mall_id(cdp,[],mid)
                    if item.discount!=sum(amounts.values()):
                        _defer(db,mid,item.sn,360)
                        continue
                    save(db,mid,*item.key,amounts,folder=folder)
            due,waiting,invalid,unsupported=_work(db,mid,dates,folder)
    if due or waiting or invalid or unsupported:
        status='more' if due else 'retry' if waiting else 'conflict'
        note=f'优惠来源待查 {len(due)} 笔，待重试 {waiting} 笔。'
        if invalid:note+='部分订单金额或明细冲突。'
        if unsupported:note+='待识别优惠来源「'+'、'.join(sorted(unsupported)[:3])+'」。'
        mark(folder,mid,'order_discounts',status,note)
        return False
    mark(folder,mid,'order_discounts','ok','优惠来源已取齐，按支付日复算。')
    return True


def _mentions_order(text,sn):
    return re.search(r'(?<![0-9-])'+re.escape(sn)+r'(?![0-9-])',text) is not None


def read_detail(page, sn):
    from urllib.parse import parse_qs, urlsplit
    if not sn or not re.fullmatch(r'[0-9]+(?:-[0-9]+)*',sn):
        raise ValueError('订单编号异常')
    from order_page import prepare_control
    field=page.get_by_placeholder('请输入完整订单编号').filter(visible=True)
    prepare_control(page,field)
    field.fill(sn,timeout=5000)
    page.get_by_text('查询',exact=True).first.click(timeout=5000)
    page.wait_for_timeout(1500)
    if not _mentions_order(page.locator('body').inner_text(),sn):
        raise ValueError('订单查询未匹配')
    view = page.locator('tr').get_by_text('查看详情',exact=True)
    if view.count() != 1:
        raise ValueError('订单详情未唯一匹配')
    with page.context.expect_page(timeout=6000) as new:
        view.click(timeout=5000)
    detail = new.value
    try:
        header = detail.get_by_text('店铺优惠(元)',exact=True).first
        header.wait_for(timeout=13000)
        address = urlsplit(detail.url)
        if (not detail.url.startswith('https://mms.pinduoduo.com/orders/detail?')
                or parse_qs(address.query,keep_blank_values=True).get('sn') != [sn]
                or not _mentions_order(detail.locator('body').inner_text(),sn)):
            raise ValueError('订单详情与店铺记录不符')
        table = header.locator('xpath=ancestor::table[1]')
        columns = [v.strip() for v in table.locator('thead th').all_inner_texts()]
        if columns.count('店铺优惠(元)') != 1 or table.locator('tbody tr').count() != 1:
            raise DetailUnavailable('店铺优惠列或商品行不唯一')
        cell = table.locator('tbody tr td').nth(columns.index('店铺优惠(元)'))
        cell.get_by_text(re.compile('来源：')).first.wait_for(timeout=4200)
        text = cell.inner_text()
        pattern = r'([0-9]+[.][0-9]{1,2})[(]来源：([^()\n]{1,60})[)]'
        try:amounts=parse(re.findall(pattern,text))
        except UnknownSource:raise
        except ValueError as exc:raise DetailUnavailable('店铺优惠来源无法核验') from exc
        extra = re.sub(pattern,'',text).strip()
        total = re.fullmatch(r'合计[:：]\s*([0-9]+[.][0-9]{1,2})',extra)
        if extra and (not total or cash(total[1]) != sum(amounts.values())):
            raise DetailUnavailable('店铺优惠来源格式待核实')
        return amounts
    finally:
        detail.close()
