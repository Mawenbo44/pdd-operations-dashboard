"""Refresh recent order-list data and refund changes without requesting exports."""
import datetime as dt
import json
from profit_collect import TZ,CM,DS,connect_shop,post,resolve_mall_id
from profit_store import connect

def pages(cdp,name,path,params,key,total_key,size):
    seen=set()
    page=1
    while True:
        result=post(cdp,name,path,dict(params,pageNumber=page,pageSize=size),
                    lambda x:isinstance(x,dict) and isinstance(x.get(key),list) and isinstance(x.get(total_key),int))
        if page==1:total=result[total_key]
        if result[total_key]!=total:raise ValueError('列表发生变化，请重新快速更新')
        batch=result[key]
        for item in batch:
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
        for r in pages(cdp,name,'/mangkhut/mms/recentOrderList',dict(orderType=0,afterSaleType=0,remarkStatus=-1,urgeShippingStatus=-1,groupStartTime=int(midnight.timestamp()) if today_only else start,groupEndTime=cutoff,hideRegionBlackDelayShipping=False),'pageItems','totalItemNum',20):
            ordered=dt.datetime.fromtimestamp(r['order_time'],TZ).isoformat(timespec='seconds')
            order_rows.append((mid,str(r['order_sn']),ordered,r.get('goods_name'),r.get('spec'),r.get('goods_number'),r.get('order_status_str')))
            if today_only and r.get('pay_status') in (2,4) and r.get('order_status_str') not in ('待付款','待成交','已取消'):
                estimate.append(dict(sn=str(r['order_sn']),goods=str(r['goods_id']),spec=str(r.get('spec') or ''),qty=r.get('goods_number'),amount=(r['goods_amount']+r['shipping_amount']-r['merchant_discount']) if all(isinstance(r.get(k),int) for k in ('goods_amount','shipping_amount','merchant_discount')) else None,extra=bool(r.get('extraGoodsList') or r.get('supplementItems'))))
        ranges={(start,cutoff)}
        for record, in db.execute("select s.data from profit_source s join p_ref r on r.mid=s.shop and r.ref=s.id where s.shop=? and s.kind='refunds' and r.status not in ('退款成功','已撤销','售后单失败','换货补寄成功','退款关闭')",(mid,)):
            stamp=json.loads(record)['createdAt']
            if stamp>=start:continue
            day=dt.datetime.fromtimestamp(stamp,TZ).replace(hour=0,minute=0,second=0,microsecond=0)
            ranges.add((int(day.timestamp()),min(start-1,int(day.timestamp())+86399)))
        refs={};sources={}
        for lo,hi in sorted(ranges):
            for r in pages(cdp,name,'/mercury/mms/afterSales/queryList',dict(orderByCreatedAtDesc=True,startCreatedTime=lo,endCreatedTime=hi),'list','total',50):
                key=str(r['id']);title=r['afterSalesTitle'];stamp=r.get('closeTime');when=None
                status=title.split('，')[-1].strip()
                if status=='退款成功':
                    if not stamp:raise ValueError('退款成功记录缺少结案时间')
                    when=dt.datetime.fromtimestamp(stamp/(1000 if stamp>10**12 else 1),TZ).date().isoformat()
                refs[key]=(mid,key,str(r['orderSn']),status,when,r['refundAmount'],r['afterSalesTypeName'])
                fields=('id','orderSn','afterSalesTypeName','afterSalesTitle','afterSalesStatus','closeTime','createdAt','refundAmount','goodsNumber','goodsSpec','goodsName')
                sources[key]=(mid,'refunds',key,json.dumps({k:r.get(k) for k in fields},ensure_ascii=False))
        today=midnight.date()
        if today_only:
            from collect_details import promotions
            from profit_store import cash
            amounts=promotions(cdp,name,mid,today,today,creatives_needed=False)
            spend=sum(cash(v) for v in amounts) if all(v is not None for v in amounts) else None
        resolve_mall_id(cdp,[],mid)
        with db:
            db.executemany('insert or replace into quick_order values(?,?,?,?,?,?,?)',order_rows)
            db.executemany('insert or replace into p_ref values(?,?,?,?,?,?,?)',refs.values())
            db.executemany('insert or replace into profit_source values(?,?,?,?)',sources.values())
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
        try:update_finance()
        except CashDenied:raise SystemExit(CASH_ONLY_EXIT)
    else:
        run('--today' in sys.argv)
