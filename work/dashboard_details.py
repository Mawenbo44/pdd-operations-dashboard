"""Build an offline multi-shop dashboard from verified SQLite rows."""
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import sys

import detail_store as DS

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'work/skills/pdd-sync-shop/scripts'))
import chrome_manager as CM


def payload(c):
    tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    def rows(table):
        return [dict(r) for r in c.execute(f'SELECT * FROM {table} WHERE mall_id>0')] if table in tables else []
    shops={int(s['mall_id']):{'mall_id':int(s['mall_id']),'label':s.get('label') or s['name']} for s in CM.load_shops() if s.get('mall_id')}
    daily={}
    for row in rows('shop_daily'):
        row['legacy']=True
        daily[(row['mall_id'],row['state_date'])]=row
    mapping={'pay_amt':'payOrdrAmt','pay_cnt':'payOrdrCnt','pay_usr_cnt':'payOrdrUsrCnt',
             'uv_rto':'payUvRto','rf_amt':'sucRfOrdrAmt1d','rf_cnt':'sucRfOrdrCnt1d','fav_cnt':'mallFavCnt'}
    for row in rows('detail_daily'):
        raw=json.loads(row['payload'])
        daily[(row['mall_id'],row['state_date'])]={'mall_id':row['mall_id'],'state_date':row['state_date'],
             'legacy':False,**{key:raw.get(source) for key,source in mapping.items()}}
    data={kind:rows('detail_'+kind) for kind in DS.KINDS}
    if 'p_sale' in tables:
        full=[dict(r) for r in c.execute("SELECT mid AS mall_id,sn AS order_sn,trade_time AS order_time,goods_id,goods AS goods_name,spec AS sku_spec,qty AS quantity,income/100.0 AS paid_yuan,status FROM p_sale WHERE day IS NOT NULL")]
        data['orders']=full
    runs=rows('detail_runs')
    if 'p_loaded' in tables:
        for rec in c.execute("select mid,lo,hi,rows from p_loaded where kind='orders'"):
            runs.append(dict(id=10**12,mall_id=rec[0],kind='orders',status='imported',row_count=rec[3],scope=rec[1]+' 至 '+rec[2],message='官方订单对账报表，详情展示已成交记录',finished_at=None))
    for row in [*daily.values(),*runs,*[r for group in data.values() for r in group]]:
        mid=row['mall_id']
        shops.setdefault(mid,{'mall_id':mid,'label':f'店铺 {mid}'})
    latest={}
    for row in runs:
        key=(row['mall_id'],row['kind'])
        if key not in latest or row['id']>latest[key]['id']:
            latest[key]=row
    stamps={r['mall_id']:r['latest'] for r in c.execute('SELECT mall_id,MAX(collected_at) latest FROM sync_snapshot WHERE mall_id>0 GROUP BY mall_id')} if 'sync_snapshot' in tables else {}
    quick=[dict(r) for r in c.execute("select ordered,sn,goods,spec,qty,status from quick_order where mid=? order by ordered desc limit 100",(next(iter(shops)),))] if 'quick_order' in tables and shops else []
    today=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()
    today_orders=[]
    if {'p_loaded','p_sale','p_ref'} <= tables:
        for mid in shops:
            loaded={r[0] for r in c.execute("select kind from p_loaded where mid=? and lo<=? and hi>=?",(mid,today,today))}
            orders,income=c.execute("select count(distinct sn),case when count(income)=count(*) then coalesce(sum(income),0) end from p_sale where mid=? and day=?",(mid,today)).fetchone()
            refund=c.execute("select coalesce(sum(cents),0) from p_ref where mid=? and day=?",(mid,today)).fetchone()[0]
            today_orders.append(dict(mall_id=mid,day=today,orders=orders if 'orders' in loaded else None,income=income if 'orders' in loaded else None,refund=refund if 'refunds' in loaded else None))
    return dict(today_orders=today_orders,quick=quick,shops=list(shops.values()),daily=list(daily.values()),runs=list(latest.values()),
                snapshot_times=stamps,generated_at=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec='seconds'),**data)


def main():
    with DS.connect() as c:
        data=payload(c)
    if not data['shops']:
        raise SystemExit('No verified shop data available')
    template=(ROOT/'work/dashboard_details.html').read_text(encoding='utf-8')
    encoded=json.dumps(data,ensure_ascii=False,allow_nan=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    if os.getenv('PDD_ACCOUNT_PORT'):
        from html import escape
        template=template.replace('127.0.0.1:18764','127.0.0.1:'+os.environ['PDD_ACCOUNT_PORT']).replace('href="/accounts"','href="http://127.0.0.1:18764/accounts"')
        template=template.replace('<h1>多店经营驾驶舱</h1>','<h1>'+escape(os.environ['PDD_ACCOUNT_LABEL'])+' · 店铺经营看板</h1>')
    html=template.replace('__DASHBOARD_DATA__',encoded)
    out=Path(os.environ['PDD_ACCOUNT_DIR'])/'dashboard.html' if os.getenv('PDD_ACCOUNT_DIR') else ROOT/'outputs/live-cockpit.html'
    out.write_text(html,encoding='utf-8')
    print(json.dumps({'ok':True,'report':str(out),'shops':len(data['shops']),
                      'rows':{kind:len(data[kind]) for kind in ('daily',*DS.KINDS)},
                      'note':'Missing/partial sections are labelled; unverified shop records excluded'},ensure_ascii=False))


if __name__=='__main__':
    main()
