"""Collect merchant list snapshots. Retain only operational fields."""
import os,datetime as dt,json,math,sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
DATA=Path(os.environ.get('PDD_ACCOUNT_DIR',ROOT/'work/live-data'))
os.environ.update(PDD_DATA_DIR=str(DATA),PDD_DB_PATH=str(DATA/'pdd.db'),PDD_HEALTH_PATH=str(DATA/'health.json'),PDD_BUG_REPORT='0')
from collect_details import CM,DS,connect_shop,post,resolve_mall_id
TZ=dt.timezone(dt.timedelta(hours=8))
def run():
    shop=CM.find_shop('新店铺')
    c,mid=connect_shop(shop)
    db=DS.connect()
    end=int(dt.datetime.now(TZ).timestamp())
    start=int((dt.datetime.now(TZ).replace(hour=0,minute=0,second=0,microsecond=0)-dt.timedelta(days=91)).timestamp())
    try:
        for kind,path,key,totalkey,params,fields,pk in [
            ('orders','/mangkhut/mms/recentOrderList','pageItems','totalItemNum',dict(orderType=0,afterSaleType=0,remarkStatus=-1,urgeShippingStatus=-1,groupStartTime=start,groupEndTime=end,hideRegionBlackDelayShipping=False),'order_sn order_time goods_id goods_name spec out_sku_sn goods_number order_amount goods_amount pay_status shipping_time order_status_str','order_sn'),
            ('refunds','/mercury/mms/afterSales/queryList','list','total',dict(orderByCreatedAtDesc=True,startCreatedTime=start,endCreatedTime=end),'id orderSn afterSalesTypeName afterSalesTitle afterSalesStatus closeTime createdAt refundAmount goodsNumber goodsSpec goodsName','id')]:
            if kind=='orders':continue  # Orders come from the official reconciliation report.
            items={}
            page=1
            while True:
                data=post(c,shop['name'],path,dict(params,pageNumber=page,pageSize=50),lambda x:isinstance(x,dict) and isinstance(x.get(key),list) and isinstance(x.get(totalkey),int))
                if page==1: total=data[totalkey]
                if data[totalkey]!=total:raise RuntimeError('分页总数变化')
                for r in data[key]:
                    row={k:r.get(k) for k in fields.split()}
                    if kind=='orders':
                        row['has_extra']=bool(r.get('extraGoodsList') or r.get('supplementItems'))
                    items[str(r[pk])]=row
                if len(items)==total:break
                if not data[key] or page>math.ceil(total/max(1,len(data[key])))+2:raise RuntimeError('分页未取得全部记录')
                page+=1
                if page%10==0:print(kind,len(items),total,flush=True)
            resolve_mall_id(c,[],mid)
            with db:
                db.execute('create table if not exists profit_source(shop integer,kind text,id text,data text,primary key(shop,kind,id))')
                db.executemany('insert or replace into profit_source values(?,?,?,?)',[(mid,kind,k,json.dumps(v,ensure_ascii=False)) for k,v in items.items()])
                db.execute('create table if not exists profit_scope(shop integer,kind text,start integer,end integer,total integer,primary key(shop,kind))')
                db.execute('insert or replace into profit_scope values(?,?,?,?,?)',(mid,kind,start,end,total))
            print(kind,total,flush=True)
    finally:c.close();db.close()
if __name__=='__main__':run()


