"""Refresh recent order-list data and refund changes without requesting exports."""
import datetime as dt
import json
from profit_collect import TZ,CM,DS,connect_shop,post,resolve_mall_id
from profit_store import connect, shop as stored_shop
from profit_import import verify_mall
from incremental_collect import confirmed_day

def pages(cdp,name,path,params,key,total_key,size,mid):
    seen=set()
    page=1
    while True:
        result=post(cdp,name,path,dict(params,pageNumber=page,pageSize=size),
                    lambda x:isinstance(x,dict) and isinstance(x.get(key),list) and isinstance(x.get(total_key),int),mid=mid)
        verify_mall(result, mid)
        if page==1:total=result[total_key]
        if result[total_key]!=total:raise ValueError('列表发生变化，请重新快速更新')
        batch=result[key]
        for item in batch:
            verify_mall(item, mid)
            identity=str(item['order_sn'] if key=='pageItems' else item['id'])
            if identity in seen:raise ValueError('分页重复')
            seen.add(identity)
            yield item
        if len(seen)==total:return
        if not batch or len(seen)>total:raise ValueError('列表不完整')
        page+=1

def run(today_only=False):
    shop=CM.find_shop('新店铺');name=shop['name']
    cdp,mid=connect_shop(shop);db=connect()
    try:
        if stored_shop(db) != mid:raise ValueError("快照店铺不符")
        db.executescript("""CREATE TABLE IF NOT EXISTS quick_cursor(mid integer primary key,stamp integer);
        CREATE TABLE IF NOT EXISTS quick_order(mid integer,sn text,ordered text,goods text,spec text,qty integer,status text,primary key(mid,sn));""")
        now=dt.datetime.now(TZ)
        cutoff=int(now.timestamp())
        midnight=now.replace(hour=0,minute=0,second=0,microsecond=0)
        cursor=db.execute('select stamp from quick_cursor where mid=?',(mid,)).fetchone()
        baseline=db.execute("select max(hi) from p_loaded where mid=? and kind='orders'",(mid,)).fetchone()[0]
        if not baseline:raise ValueError('请先执行全量对账')
        start=max(cursor[0] if cursor else 0,int(dt.datetime.fromisoformat(baseline).replace(tzinfo=TZ).timestamp()))
        start=min(start-600,int((midnight-dt.timedelta(days=1)).timestamp()))
        if cutoff-start>89*86400:raise ValueError('请先执行全量对账')
        estimate=[]
        order_rows=[]
        # The platform filters creation time, not the actual group completion.
        low=int((midnight-dt.timedelta(days=1)).timestamp()) if today_only else start
        for r in pages(cdp,name,'/mangkhut/mms/recentOrderList',dict(orderType=0,afterSaleType=0,remarkStatus=-1,urgeShippingStatus=-1,groupStartTime=low,groupEndTime=cutoff,hideRegionBlackDelayShipping=False),'pageItems','totalItemNum',20,mid):
            created=r['order_time']
            if type(created) is not int:raise ValueError('下单时间缺失')
            created=created//1000 if created>10**12 else created
            if not low<=created<=cutoff:raise ValueError('下单日期超出区间')
            ordered=dt.datetime.fromtimestamp(created,TZ).isoformat(timespec='seconds')
            order_rows.append((mid,str(r['order_sn']),ordered,r.get('goods_name'),r.get('spec'),r.get('goods_number'),r.get('order_status_str')))
            if today_only and confirmed_day(r)==str(now.date()):
                estimate.append(dict(sn=str(r['order_sn']),goods=str(r['goods_id']),spec=str(r.get('spec') or ''),qty=r.get('goods_number'),amount=(r['goods_amount']+r['shipping_amount']-r['merchant_discount']) if all(isinstance(r.get(k),int) for k in ('goods_amount','shipping_amount','merchant_discount')) else None,extra=bool(r.get('extraGoodsList') or r.get('supplementItems'))))
        ranges={(start,cutoff)}
        from order_evidence import FINAL_STATUSES, REFUND_FIELDS
        for record,status in db.execute("""select s.data,r.status from profit_source s join p_ref r
                on r.mid=s.shop and r.ref=s.id where s.shop=? and s.kind='refunds'""",(mid,)):
            if status in FINAL_STATUSES:continue
            stamp=json.loads(record)['createdAt']
            if stamp>10**12:stamp//=1000
            if stamp>=start:continue
            day=dt.datetime.fromtimestamp(stamp,TZ).replace(hour=0,minute=0,second=0,microsecond=0)
            ranges.add((int(day.timestamp()),min(start-1,int(day.timestamp())+86399)))
        refs={}
        for lo,hi in sorted(ranges):
            for r in pages(cdp,name,'/mercury/mms/afterSales/queryList',dict(orderByCreatedAtDesc=True,startCreatedTime=lo,endCreatedTime=hi),'list','total',50,mid):
                key=str(r.get('id') or '').strip()
                created=r['createdAt']
                if not key or key in refs or type(created) is not int or not lo<=(created//1000 if created>10**12 else created)<=hi:
                    raise ValueError('售后编号或申请区间不符')
                refs[key]={k:r[k] for k in REFUND_FIELDS if k in r}
        today=midnight.date()
        if today_only:
            from collect_details import promotions
            from profit_store import cash
            amounts=promotions(cdp,name,mid,today,today,creatives_needed=False)
            spend=sum(cash(v) for v in amounts) if all(v is not None for v in amounts) else None
        resolve_mall_id(cdp,[],mid)
        if refs:
            from ledger_import import refund_snapshot
            import profit_store
            refund_snapshot(profit_store.DB.parent, mid, refs, None, None)
        with db:
            db.executemany('insert or replace into quick_order values(?,?,?,?,?,?,?)',order_rows)
            if today_only:
                db.execute('create table if not exists today_snapshot(mid integer,day text,stamp integer,spend integer,items text,primary key(mid,day))')
                db.execute('insert or replace into today_snapshot values(?,?,?,?,?)',(mid,today.isoformat(),cutoff,spend,json.dumps(estimate,ensure_ascii=False)))
            else:db.execute('insert or replace into quick_cursor values(?,?)',(mid,cutoff))
        print('快照订单',len(order_rows),'复核售后',len(refs),flush=True)
    finally:cdp.close();db.close()
if __name__=='__main__':
    import sys
    import os
    if os.environ.get('PDD_ACCOUNT_DIR'):
        from incremental_collect import run as update_finance
        from business_ledger import CashDenied,CASH_ONLY_EXIT
        try:update_finance(daily=sys.argv[1:]==['--daily'])
        except CashDenied:raise SystemExit(CASH_ONLY_EXIT)
    else:
        run('--today' in sys.argv)
