"""Persist only selected business columns and cross-reference after-sale records."""
from collections import defaultdict
from contextlib import closing
import datetime as dt
from business_ledger import connect,record,dates,stamp
from profit_store import cash
from incremental_profit import day_of

REFUND_FIELDS = ('id orderSn afterSalesTypeName afterSalesTitle afterSalesStatus closeTime createdAt '
                 'refundAmount goodsNumber goodsSpec goodsName afterSalesReasonCode afterSalesReasonDesc '
                 'returnCouponAmount orderAmount').split()


def init(db):
    db.executescript("""
       create table if not exists parts(mid integer,sn text,line integer,day text,gid text,sku text,
        spec text,qty integer,total integer,paid integer,platform integer,received integer,status text,checked text,
        primary key(mid,sn,line));
       create index if not exists parts_daily on parts(mid,day);
       create table if not exists cases(mid integer,ref text,sn text,opened text,day text,amount integer,
        qty integer,spec text,reason text,kind text,status text,coupon integer,order_amount integer,
        checked text,primary key(mid,ref));
       create index if not exists case_orders on cases(mid,sn);
       create table if not exists changes(mid integer,sn text,checked text,previous text,current text,
        primary key(mid,sn,checked));
    """)


def money(row,field):
    value=str(row.get(field) or '').strip()
    return cash(value) if value and value not in ('-','--') else None


def parts(db,mid,rows,lo,hi):
    from profit_import import check_trade_date
    counts=dict.fromkeys(dates(dt.date.fromisoformat(lo),dt.date.fromisoformat(hi)),0)
    groups=defaultdict(list)
    now=stamp()
    for row in rows:
        sn=row['订单号'].strip()
        when=check_trade_date(row)
        day=dt.datetime.fromisoformat(when).date().isoformat() if when else None
        if not sn:
            raise ValueError('订单编号或日期不完整')
        qty=int(row['商品数量(件)'])
        if qty<=0:raise ValueError('订单数量异常')
        item=(mid,sn,len(groups[sn])+1,day,row['商品id'].strip(),row['样式ID'].strip(),row['商品规格'].strip(),qty,
              money(row,'商品总价(元)'),money(row,'用户实付金额(元)'),money(row,'平台优惠折扣(元)'),
              money(row,'商家实收金额(元)'),row['订单状态'].strip(),now)
        if day and any(v is None for v in item[8:12]):
            raise ValueError('订单金额字段缺失')
        if any(prev[3]!=day or prev[4:8]==item[4:8] for prev in groups[sn]):
            raise ValueError('同单商品行重复或成交时间冲突')
        groups[sn].append(item)
        if day in counts:counts[day]+=1
    with db:
        db.execute('begin immediate')
        old=defaultdict(list)
        for sn,day,sku,qty,status,gid in db.execute('select sn,day,sku,qty,status,gid from parts where mid=?',(mid,)):
            old[sn].append((day,sku,qty,status,gid))
            if day and lo<=day<=hi and sn not in groups:raise ValueError('官方报表缺少历史订单')
        for sn,lines in groups.items():
            for day,sku,qty,status,gid in old[sn]:
                if day and not any((r[3],r[5],r[7],r[4])==(day,sku,qty,gid) for r in lines):
                    raise ValueError('订单商品行缺失')
                if status!=lines[0][-2]:
                    db.execute('insert or replace into changes values(?,?,?,?,?)',(mid,sn,now,status,lines[0][-2]))
            db.execute('delete from parts where mid=? and sn=?',(mid,sn))
            db.executemany('insert into parts values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',lines)
        record(db,mid,'orders',counts)
    return {sn for sn,g in groups.items() if len(g)>1}


def case_row(mid,key,r,now):
    from profit_import import refund_row
    _,_,sn,status,closed,amount,_=refund_row(mid,key,r)
    opened=day_of(r['createdAt'])
    if closed and closed<opened:
        raise ValueError('售后结案日早于申请日')
    return (mid,key,sn,opened,closed,amount,r.get('goodsNumber'),str(r.get('goodsSpec') or '').strip(),
            r.get('afterSalesReasonDesc'),r.get('afterSalesTypeName'),status,r.get('returnCouponAmount'),
            r.get('orderAmount'),now)


def cases(db,mid,items,start,end):
    counts=dict.fromkeys(dates(start,end),0)
    now=stamp()
    values=[]
    for key,r in items.items():
        row=case_row(mid,key,r,now)
        opened=row[3]
        if opened not in counts:
            raise ValueError('售后来源缺少关键字段')
        counts[opened]+=1
        values.append(row)
    with db:
        db.execute('begin immediate')
        for key,opened in db.execute('select ref,opened from cases where mid=?',(mid,)):
            if opened in counts and key not in items:raise ValueError('已记录的售后单缺失')
        for v in values:
            old=db.execute('select sn,day,amount from cases where mid=? and ref=?',v[:2]).fetchone()
            if old and (old[0]!=v[2] or old[1] and (old[1],old[2])!=(v[4],v[5])):
                raise ValueError('已确认售后变化')
        db.executemany('insert or replace into cases values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',values)
        record(db,mid,'refunds',counts)


def persist(folder,fn,*args):
    with closing(connect(folder)) as db:
        init(db)
        return fn(db,*args)
