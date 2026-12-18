"""Order-detail evidence of merchant discounts. Never synthesize a coupon from a daily gap."""
from contextlib import closing
import re
import time

from business_ledger import connect, stamp
from profit_store import cash


def init(db):
    db.execute("""create table if not exists order_discounts(
        mid integer not null,sn text not null,day text not null,total integer not null,
        received integer not null,marketing integer not null,multi integer not null,
        threshold integer not null,checked text not null,primary key(mid,sn))""")


def parse(lines):
    """Accept only named components in the store discount column, in fen."""
    result = dict(marketing=0, multi=0, threshold=0)
    for value, source in lines:
        if source == '商家营销优惠':
            kind = 'marketing'
        elif re.fullmatch(r'满[0-9.]+件打[0-9.]+折', source):
            kind = 'multi'
        elif re.fullmatch(r'满[0-9.]+元减[0-9.]+元', source):
            kind = 'threshold'
        else:
            raise ValueError('尚未识别的店铺优惠来源')
        result[kind] += cash(value)
    return result


def save(db, mid, sn, day, total, received, amounts):
    if (not mid or not sn or set(amounts) != {'marketing','multi','threshold'}
            or any(type(v) is not int or v < 0 for v in (total,received,*amounts.values()))
            or not total > received or total-received != sum(amounts.values())):
        raise ValueError('优惠来源与订单金额不符')
    values = (day,total,received,amounts['marketing'],amounts['multi'],amounts['threshold'])
    with db:
        db.execute('begin immediate')
        rows = db.execute('select day,total,received from parts where mid=? and sn=?',(mid,sn))
        if [tuple(r) for r in rows] != [values[:3]]:
            raise ValueError('订单或金额已变动')
        old = db.execute('select day,total,received,marketing,multi,threshold from order_discounts where mid=? and sn=?',
                         (mid,sn)).fetchone()
        if old and tuple(old) != values:
            raise ValueError('优惠凭据变化，保留原记录')
        if not old:
            db.execute('insert into order_discounts values(?,?,?,?,?,?,?,?,?)',(mid,sn,*values,stamp()))


def proof(db, mid, day, orders, income):
    """Recheck all unique sale rows. Non-discounted orders must also balance."""
    if not db.execute("select 1 from sqlite_master where name='order_discounts'").fetchone():
        return None
    lines = db.execute("""select p.sn,p.total,p.received,p.paid,p.platform,
                         v.total,v.received,v.marketing,v.multi,v.threshold
        from parts p left join order_discounts v on v.mid=p.mid and v.sn=p.sn and v.day=p.day
        where p.mid=? and p.day=?""",(mid,day))
    seen = set()
    gross = net = marketing = multi = threshold = 0
    for sn,total,received,paid,platform,original,actual,m,a,b in lines:
        if (not sn or sn in seen or any(type(v) is not int or v < 0 for v in (total,received,paid,platform))
                or paid+platform != received or received > total):
            return None
        seen.add(sn)
        gross += total
        net += received
        if total == received and original is None:
            continue
        if ((original,actual) != (total,received) or any(type(v) is not int or v < 0 for v in (m,a,b))
                or m+a+b != total-received):
            return None
        marketing += m
        multi += a
        threshold += b
    if len(seen) != orders or net != income or not marketing:
        return None
    return dict(goodsTotal=gross,marketingDiscount=marketing,multiDiscount=multi,thresholdDiscount=threshold)


def targets(db, mid, dates):
    if not dates:
        return []
    return [tuple(r) for r in db.execute("""select p.sn,p.day,p.total,p.received from parts p
        left join order_discounts v on v.mid=p.mid and v.sn=p.sn
        where p.mid=? and p.day between ? and ? and p.total>p.received and v.sn is null
        order by p.day desc,p.sn""",(mid,min(dates),max(dates))) if r[1] in dates]


def collect(folder, cdp, mid, port, limit=12):
    """Bound optional lookups. Resume missing rows on the next sync, using the official order search."""
    from collect_details import resolve_mall_id
    from payment_evidence import read
    from statement_sync import portal
    dates = {d for d,r in read(folder,mid).items() if r.get('receiptCandidate') is not None}
    if not dates:
        return False
    with closing(connect(folder)) as db:
        init(db)
        todo = targets(db,mid,dates)[:limit]
        if not todo:
            return True
        deadline = time.monotonic()+90
        with portal(cdp,mid,port,'订单查询','mms.pinduoduo.com') as page:
            for sn,day,total,received in todo:
                if time.monotonic() >= deadline:
                    break
                resolve_mall_id(cdp,[],mid)
                amounts = read_detail(page,sn)
                resolve_mall_id(cdp,[],mid)
                save(db,mid,sn,day,total,received,amounts)
        return not targets(db,mid,dates)


def read_detail(page, sn):
    from urllib.parse import parse_qs, urlsplit
    if not sn or not re.fullmatch(r'[0-9-]+',sn):
        raise ValueError('订单编号异常')
    page.get_by_placeholder('请输入完整订单编号').first.fill(sn,timeout=5000)
    page.get_by_text('查询',exact=True).first.click(timeout=5000)
    page.wait_for_timeout(1500)
    if sn not in page.locator('body').inner_text():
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
                or parse_qs(address.query).get('sn') != [sn] or sn not in detail.locator('body').inner_text()):
            raise ValueError('订单详情与店铺记录不符')
        table = header.locator('xpath=ancestor::table[1]')
        columns = [v.strip() for v in table.locator('thead th').all_inner_texts()]
        if columns.count('店铺优惠(元)') != 1 or table.locator('tbody tr').count() != 1:
            raise ValueError('店铺优惠列或商品行不唯一')
        cell = table.locator('tbody tr td').nth(columns.index('店铺优惠(元)'))
        cell.get_by_text(re.compile('来源：')).first.wait_for(timeout=4200)
        text = cell.inner_text()
        pattern = r'([0-9]+[.][0-9]{1,2})[(]来源：([^()\n]{1,60})[)]'
        amounts = parse(re.findall(pattern,text))
        extra = re.sub(pattern,'',text).strip()
        total = re.fullmatch(r'合计[:：]\s*([0-9]+[.][0-9]{1,2})',extra)
        if extra and (not total or cash(total[1]) != sum(amounts.values())):
            raise ValueError('店铺优惠来源格式待核实')
        return amounts
    finally:
        detail.close()
