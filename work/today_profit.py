import datetime as dt
import json
from contextlib import closing
from profit_store import connect,shop

TZ=dt.timezone(dt.timedelta(hours=8))
def snapshot():
    day=dt.datetime.now(TZ).date().isoformat()
    with closing(connect()) as db:
        mid=shop(db)
        if not db.execute("select 1 from sqlite_master where name='today_snapshot'").fetchone():return {'day':day}
        row=db.execute('select stamp,spend,items from today_snapshot where mid=? and day=?',(mid,day)).fetchone()
        if not row:return {'day':day}
        # Only unique (goods ID, specification) mappings may use SKU costs.
        mapping={}
        for gid,spec,sku in db.execute("select goods_id,spec,sku_id from detail_skus where mall_id=? union select goods_id,spec,sku from p_sale where mid=?",(mid,mid)):
            mapping.setdefault((str(gid),str(spec)),set()).add(sku)
        costs=dict(db.execute('select sku,cents from p_cost where mid=? and since<=? order by since',(mid,day)))
        fee=db.execute('select cents from p_fee where mid=? and day=?',(mid,day)).fetchone()
        nref,rf=db.execute('select count(*),coalesce(sum(cents),0) from p_ref where mid=? and day=?',(mid,day)).fetchone()
        income=cogs=missing=unmatched=unknown=orders=exact=0
        for item in json.loads(row['items']):
            official=db.execute('select day,income,sku,qty from p_sale where mid=? and sn=?',(mid,item['sn'])).fetchone()
            if official and official['day'] and official['day']!=day:continue
            if official and official['day']==day:
                amount,sku,qty=official['income'],official['sku'],official['qty'];exact+=1
            else:
                keys=mapping.get((item['goods'],item['spec']),set())
                sku=next(iter(keys)) if len(keys)==1 and not item['extra'] else None
                amount,qty=item['amount'],item['qty']
            orders+=1
            if amount is None:unknown+=1
            else:income+=amount
            if not sku or not isinstance(qty,int) or qty<=0:unmatched+=1
            elif sku not in costs:missing+=qty
            else:cogs+=costs[sku]*qty
        spend=row['spend'];before=income-rf-spend if spend is not None and not unknown else None
        profit=before-cogs-fee[0] if before is not None and fee and not (missing or unmatched) else None
        return dict(day=day,time=dt.datetime.fromtimestamp(row['stamp'],TZ).strftime('%H:%M:%S'),orders=orders,exact=exact,income=None if unknown else income,spend=spend,refund=rf,refunds=nref,cost=None if missing or unmatched else cogs,fee=fee[0] if fee else None,missing=missing,unmatched=unmatched,unknown=unknown,before=before,profit=profit)
