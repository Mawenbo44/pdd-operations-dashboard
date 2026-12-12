"""Recheck whole business days when a rolling order count shifts during export."""
from collections import defaultdict
from contextlib import closing
import datetime as dt
import json
import sqlite3

import business_ledger as ledger
import order_evidence as evidence
from profit_calc import count,yuan


def candidate_days(rows):
    days=defaultdict(dict)
    seen=set()
    for row in rows:
        sn=row['订单号'].strip()
        if not sn or sn in seen:raise ValueError('订单号重复或为空，待核对商品行')
        seen.add(sn)
        when=row['订单成交时间'].strip()
        if not when:
            if row['订单状态'].strip() not in ('已取消','待付款','待成交'):
                raise ValueError('报表缺少成交时间')
            continue
        d=str(dt.datetime.fromisoformat(when).date())
        days[d][sn]=row
    return days


def signature(row):
    fields=('商品总价(元)','用户实付金额(元)','平台优惠折扣(元)','商家实收金额(元)')
    return (row['商品id'].strip(),row['样式ID'].strip(),int(row['商品数量(件)']),
            *(evidence.money(row,k) for k in fields))


def decide(previous,rows,official,verified):
    """Never accept a partial export as a replacement for a known order or amount."""
    if not official or None in official:
        return '保留' if verified and rows==previous else '待核'
    def matches(snapshot):
        return (len(snapshot)==official[0] and all(r[-1] is not None for r in snapshot.values())
                and sum(r[-1] for r in snapshot.values())==official[1])
    if matches(rows) and all(rows.get(k)==old for k,old in previous.items()):
        return '一致' if verified and rows==previous else '可补'
    if verified and matches(previous) and all(previous.get(k)==v for k,v in rows.items()):return '沿用'
    return '待核'


def outside_count(folder,mid,rows,lo,hi,expected):
    """Use the existing order file only after the normal whole-file checks have run."""
    from profit_import import save_orders
    if type(expected) is not int or expected<0:raise ValueError('全店订单笔数无效')
    with closing(ledger.connect(folder)) as db:
        evidence.init(db)
        states=dict(db.execute('select sn,status from parts where mid=?',(mid,)))
        prior=db.execute('select sn,day,gid,sku,qty,total,paid,platform,received from parts where mid=?',(mid,)).fetchall()
        by_sn={r['订单号'].strip():r for r in rows}
        if expected in (len(rows),len(by_sn)) and all(x[0] in by_sn for x in prior if x[1] and lo<=x[1]<=hi):
            return False
        days=candidate_days(rows)
        previous=defaultdict(dict)
        known={}
        for sn,d,*values in prior:
            if not d:continue
            if sn in known:raise ValueError('原单多行，保留上次核验结果')
            known[sn]=d
            previous[d][sn]=tuple(values)
        verified={d for d,s in ledger.verified_days(db,mid,'orders').items() if s[:10]>d}
        raw={}
        with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as main:
            for day,payload in main.execute("""select d.state_date,d.payload from detail_daily d join detail_coverage c
              on c.mall_id=d.mall_id and c.day=d.state_date and c.kind='daily' where d.mall_id=?
              and c.row_count=1 and c.status in ('partial','complete') and datetime(c.updated_at,'+8 hours')>=datetime(c.day,'+27 hours')""",(mid,)):
                info=json.loads(payload)
                if info.get('stateDate')==day:raw[day]=(count(info.get('payOrdrCnt')),yuan(info.get('payOrdrAmt')))
            ledger_rows=defaultdict(dict)
            for sn,d,amount in main.execute('select sn,day,income from p_sale where mid=? and day between ? and ?',(mid,lo,hi)):
                if sn in ledger_rows[d]:raise ValueError('原单重复，保留上次核验结果')
                ledger_rows[d][sn]=amount
        results=defaultdict(list)
        for d in ledger.dates(dt.date.fromisoformat(lo),dt.date.fromisoformat(hi)):
            new={sn:signature(r) for sn,r in days[d].items()}
            if (any(known.get(sn,d)!=d or None in sig or sig[2]<=0 for sn,sig in new.items())
                    or {sn:x[-1] for sn,x in previous[d].items()}!=ledger_rows[d]):
                results['待核'].append(d)
                continue
            result=decide(previous[d],new,raw.get(d),d in verified)
            if result=='一致' and any(states.get(sn)!=r['订单状态'].strip() for sn,r in days[d].items()):
                result='可补'
            results[result].append(d)
            if result=='可补':
                subset=list(days[d].values())
                save_orders(subset,d,d,mid)
                evidence.parts(db,mid,subset,d,d)
    unresolved=results['待核']
    retained=results['保留']+results['沿用']
    note=f"滚动列表 {expected} 笔，导出 {len(rows)} 笔。逐日一致 {len(results['一致'])} 天，补齐 {len(results['可补'])} 天。"
    if retained:note+=f"沿用完整记录 {len(retained)} 天（{', '.join(retained[:3])}）。"
    if unresolved:note+=f"待核 {len(unresolved)} 天。"
    ledger.mark(folder,mid,'order_window','error' if unresolved else 'retained',note)
    if unresolved:raise ValueError('滚动订单报表存在待核日期，保留原始记录')
    return True
