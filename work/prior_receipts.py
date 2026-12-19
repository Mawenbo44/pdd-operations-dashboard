"""Original sales for cross-period credits. Never synthesize a sales day or add revenue."""
from collections import defaultdict
import datetime as dt
import re

from business_ledger import observed_stamp, stamp, verified_days
from cash_rules import classify, RECEIPT, COUPON_IN
from marketing_subsidies import identifier
from profit_import import check_trade_date, UNDATED


def init(db):
    db.execute("""create table if not exists archive_receipts(
       mid integer not null,sn text not null,day text not null,paid integer not null,
       platform integer not null,received integer not null,status text not null,
       checked text not null,digest text not null,primary key(mid,sn),
       check(paid>=0 and platform>=0 and received>0 and paid+platform=received))""")


def sound(line, first, now):
    buyer, coupon, gross = (line[k] for k in ('paid','platform','received'))
    seen=observed_stamp(line['checked'])
    try:
        sold=dt.date.fromisoformat(line['day']).isoformat()
    except (ValueError,TypeError):
        return False
    return (identifier(line['sn']) and sold<first and seen and sold<seen[:10] and seen<=now
            and line['status'] and line['status'] not in UNDATED
            and all(type(v) is int and v>=0 for v in (buyer,coupon,gross))
            and buyer+coupon==gross and gross>0)


def _archived(db,mid,first,kind):
    """Validate the same file evidence for prior sales and refund specifications."""
    table,fields={
        'archive_receipts':('archive_receipts',{'paid','platform','received','status'}),
        'archive_sku':('archive_lines',{'gid','sku','spec','qty'}),
        'archive_fulfilment':('archive_fulfilment',
                                {'paid','platform','received','status','deal_at','shipped','confirmed_at'}),
    }[kind]
    required={'mid','sn','day','checked','digest'}|fields
    if not required<={r[1] for r in db.execute(f'pragma main.table_info({table})')}:return
    if not {'mid','kind','lo','hi','digest','checked','n'}<={r[1] for r in db.execute(
            'pragma main.table_info(verified_files)')}:return
    now=stamp()
    for r in db.execute(f"""select a.*,v.lo,v.hi,v.checked as imported,v.n
            from main.{table} a join main.verified_files v using(mid,digest)
            where a.mid=? and a.day<? and v.kind=? and v.lo<=a.day and a.day<=v.hi
            and v.hi<=?""",(mid,first,kind,first)):
        observed=observed_stamp(r['checked'])
        imported=observed_stamp(r['imported'])
        if (not identifier(r['sn']) or not observed or not imported or not imported<=observed<=now
                or type(r['n']) is not int or r['n']<=0
                or not isinstance(r['digest'],str) or not re.fullmatch('[0-9a-f]{64}',r['digest'])):
            continue
        try:
            if not all(dt.date.fromisoformat(r[k]).isoformat()==r[k] for k in ('day','lo','hi')):continue
        except (ValueError,TypeError):
            continue
        if r['day']<imported[:10]:yield r


def specifications(db,mid,first):
    return {r['sn']:r for r in _archived(db,mid,first,'archive_sku')
            if all(isinstance(r[k],str) and r[k].isascii() and r[k].isdigit() and r[k].strip('0')
                   for k in ('gid','sku')) and r['spec'] and type(r['qty']) is int and r['qty']>0}


def originals(db,mid,first):
    now=stamp()
    return {r['sn']:r for r in _archived(db,mid,first,'archive_receipts') if sound(r,first,now)}


def valid_times(day,deal,shipped,confirmed,status,checked):
    """Only source timestamps at second precision can establish a historical sequence."""
    events=[t for t in (deal,shipped,confirmed) if t is not None]
    if not deal or not all(observed_stamp(t)==t for t in events):return False
    if deal[:10]!=day or events!=sorted(events) or events[-1]>checked:return False
    if status=='未发货，退款成功':return not shipped and not confirmed
    if status=='已发货，退款成功':return bool(shipped and not confirmed)
    return bool(shipped and confirmed and status in ('已收货','已收货，退款成功'))


def fulfilments(db,mid,first):
    """Prior fulfilment is for refund analysis only. It never proves payment-day coverage."""
    specs=specifications(db,mid,first)
    if not specs:return {}
    credits=originals(db,mid,first)
    stored=set()
    if {'mid','sn'}<={r[1] for r in db.execute('pragma main.table_info(archive_receipts)')}:
        stored={r[0] for r in db.execute('select sn from archive_receipts where mid=?',(mid,))}
    now=stamp()
    result={}
    for r in _archived(db,mid,first,'archive_fulfilment'):
        sn=r['sn']
        if sn not in specs or specs[sn]['day']!=r['day'] or not sound(r,first,now):continue
        if sn in stored:
            credit=credits.get(sn)
            if not credit or any(credit[k]!=r[k] for k in ('day','paid','platform','received')):continue
            # A newer file may reflect receipt after shipment, but it cannot
            # turn a dispatched order into a pre-shipment cancellation.
            if ('未发货，退款成功' in (credit['status'],r['status']) and
                    credit['status']!=r['status']):continue
        if not valid_times(r['day'],r['deal_at'],r['shipped'],r['confirmed_at'],r['status'],r['checked']):continue
        result[sn]=dict(spec=specs[sn]['spec'],qty=specs[sn]['qty'],checked=r['checked'],
                        buyer=r['paid'],platform=r['platform'],income=r['received'],status=r['status'],
                        paid_at=None,deal_at=r['deal_at'],shipped=r['shipped'],received=r['confirmed_at'])
    return result


def needed(db,mid,first):
    """Use the same archive as the SKU recovery. Ignore provisional and unrelated cash rows."""
    start=str(first)
    now=stamp()
    closed={d for d,t in verified_days(db,mid,'bills').items() if start<=d<t[:10] and t<=now}
    if not closed:return set()
    # A failed current export must be recovered from the current order page.
    # Its missing orders cannot all be presumed to predate this window.
    orders={d for d,t in verified_days(db,mid,'orders').items() if start<=d<t[:10] and t<=now}
    if not closed<=orders:return set()
    recorded={r[0] for r in db.execute("select sn from parts where mid=?",(mid,))}
    recorded.update(originals(db,mid,start))
    return {sn for day,sn,v,k,t,desc in db.execute("""select day,sn,amount,kind,detail,description
             from bills where mid=? and day>=?""",(mid,start))
            if day in closed and identifier(sn) and sn not in recorded
            and classify(sn,v,k,t,desc) in (RECEIPT,COUPON_IN)}


def select(rows,wanted,first):
    from order_evidence import money
    groups=defaultdict(list)
    for r in rows:
        sn=r['订单号'].strip()
        if sn in wanted:groups[sn].append(r)
    picked={}
    for sn,lines in groups.items():
        if len(lines)!=1 or not identifier(sn):continue
        r=lines[0]
        sale=check_trade_date(r)
        if not sale or sale[:10]>=str(first):continue
        values=tuple(money(r,k+'(元)') for k in ('用户实付金额','平台优惠折扣','商家实收金额'))
        if (all(type(v) is int and v>=0 for v in values) and values[0]+values[1]==values[2]>0
                and int(r['商品数量(件)'])>0 and r['订单状态'].strip()):
            picked[sn]=(sale[:10],*values,r['订单状态'].strip())
    return picked


def save(db,mid,path,selected,start,end,first):
    from merchant_exports import provenance,require
    verified=originals(db,mid,str(first))
    digest=provenance(db,mid,'archive_receipts',start,end,path,len(selected))
    checked=stamp()
    for sn,values in selected.items():
        old=db.execute("""select day,paid,platform,received,status from archive_receipts
                     where mid=? and sn=?""",(mid,sn)).fetchone()
        require(not old or tuple(old)==values,'历史订单原始金额或状态发生变化')
        if not old:
            db.execute('insert into archive_receipts values(?,?,?,?,?,?,?,?,?)',
                       (mid,sn,*values,checked,digest))
        elif sn not in verified:
            db.execute('update archive_receipts set checked=?,digest=? where mid=? and sn=?',
                       (checked,digest,mid,sn))


def sources(db,mid,first,parts,visible,disputed):
    """Match boundary rows against both retained books or use the original prior export."""
    result={}
    if not visible:return result
    if 'mainshop' not in {r[1] for r in db.execute('pragma database_list')}:return result
    sales_fields={x[1] for x in db.execute('pragma mainshop.table_info(p_sale)')}
    if not {'mid','sn'}<=sales_fields:return result
    archived=originals(db,mid,first)
    for sn in archived.keys() & visible:
        row=archived[sn]
        if sn not in parts and sn not in disputed and not db.execute(
                'select 1 from mainshop.p_sale where mid=? and sn=?',(mid,sn)).fetchone():
            result[sn]=row
    if not {'sn','mid','paid_at','deal_at','status','buyer','platform','income','checked'} <= {
            x[1] for x in db.execute('pragma main.table_info(payment_orders)')}:
        return result
    if not {'status','goods_id','sku','qty','income','day'}<=sales_fields:return result
    now=stamp()
    for sn in visible & parts.keys():
        if sn in disputed or len(parts[sn])!=1:continue
        p=parts[sn][0]
        if not p['day'] or p['day']>=first or not sound(p,first,now):continue
        if sn in archived and any(archived[sn][k]!=p[k] for k in ('day','paid','platform','received')):
            continue
        sales=db.execute("""select day,status,goods_id,sku,qty,income from mainshop.p_sale
                         where mid=? and sn=?""",(mid,sn)).fetchall()
        payments=db.execute("""select substr(deal_at,1,10),status,buyer,platform,income,checked
                  from payment_orders where mid=? and sn=? and paid_at<=deal_at""",(mid,sn)).fetchall()
        if (len(sales)==len(payments)==1 and type(p['qty']) is int and p['qty']>0
                and tuple(sales[0])==tuple(p[k] for k in ('day','status','gid','sku','qty','received'))
                and tuple(payments[0])==tuple(p[k] for k in ('day','status','paid','platform','received','checked'))):
            result[sn]=p
    return result


def matching(line,entries,first,closed,ids):
    """Verify this window's cash only. No assertion about cash outside the window."""
    from receivable_check import receipt_evidence
    if not entries or any(d<first or not identifier(bid) or ids[bid]!=1 for d,_,_,bid,_ in entries):
        return False
    return receipt_evidence(line,entries,closed)==(line['received'],'')
