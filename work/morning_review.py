"""Target yesterday's late merchant releases, leaving verified orders and bills alone."""
from contextlib import closing
import datetime as dt
import os
from pathlib import Path
import sqlite3

import account_manager
import business_ledger as ledger


def due(folder,mid,day):
    """Return independent needs for trade, shop traffic and the rolling product report."""
    import trade_proof
    folder=Path(folder)
    name=str(day)
    try:
        with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
            entry=db.execute("""select status,row_count,datetime(updated_at,'+8 hours')>=datetime(day,'+27 hours')
                from detail_coverage where mall_id=? and kind='daily' and day=?""",(mid,name)).fetchone()
            trade=not (entry and entry[1]==1 and entry[2] and (entry[0]=='complete' or
                trade_proof.lookup(db,folder,mid).get(name,{}).get('complete')))
        with closing(ledger.connect(folder,True)) as db:
            shop=not db.execute("""select 1 from traffic t join source_days d using(mid,day)
                where t.mid=? and t.day=? and t.gid='' and d.source='traffic' and d.status='complete'
                and datetime(d.stamp,'+8 hours')>=datetime(d.day,'+27 hours')
                and t.pv>=t.uv and t.uv>=0 and (t.uv>0 or not exists
                (select 1 from parts p where p.mid=t.mid and p.day=t.day))""",(mid,name)).fetchone()
            goods=not db.execute("""select 1 from source_state where mid=? and source='product_traffic'
                and status='ok' and datetime(stamp,'+8 hours')>=datetime(?,'+27 hours')""",(mid,name)).fetchone()
        return trade,shop,goods
    except (OSError,sqlite3.Error,ValueError):return True,True,True


def run():
    import traffic,trade_display
    folder=Path(os.environ['PDD_ACCOUNT_DIR']).resolve()
    account=account_manager.get(folder.name)
    mid=int(account['mall'])
    port=int(account['chrome'])
    if account['status']!='ready' or (account_manager.BASE/account['id']).resolve()!=folder:
        raise ValueError('当前店铺暂不可用')
    os.environ.update(PDD_DATA_DIR=str(folder),PDD_DB_PATH=str(folder/'pdd.db'),
                      PDD_HEALTH_PATH=str(folder/'health.json'),PDD_BUG_REPORT='0',PDD_CH_URL='')
    from profit_import import verify_mall
    from collect_details import CM,DS,DAILY_PATH,connect_shop,resolve_mall_id,post
    day=dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=1)
    trade,shopflow,goods=due(folder,mid,day)
    if not any((trade,shopflow,goods)):return 0
    shop=CM.find_shop('新店铺')
    if not shop or int(shop['mall_id'])!=mid or int(shop['cdp_port'])!=port:
        raise ValueError('店铺绑定不符')
    cdp,actual=connect_shop(shop)
    failed=False
    try:
        if int(actual)!=mid:raise ValueError('店铺身份不符')
        if trade:
            try:
                data=post(cdp,'新店铺',DAILY_PATH,dict(queryType=2,queryDate=str(day+dt.timedelta(days=1))),
                          lambda r:isinstance(r,dict) and isinstance(r.get('dayList'),list),mid=mid)
                for item in data['dayList']:
                    verify_mall(item,mid)
                rows=[x for x in data['dayList'] if x.get('stateDate')==str(day)]
                if len(rows)!=1:raise ValueError('昨日数据尚未发布')
                resolve_mall_id(cdp,[],mid)
                with closing(DS.connect(folder/'pdd.db')) as db:DS.save_daily(db,mid,rows)
            except Exception:
                failed=True
        if trade or shopflow or goods:
            try:
                resolve_mall_id(cdp,[],mid)
                traffic.collect(folder,cdp,mid,retry=True,only_shop=not goods)
                ledger.mark(folder,mid,'traffic','ok','')
            except Exception:
                ledger.mark(folder,mid,'traffic','error','流量尚未核实，等待下次复查。')
                failed=True
        if trade:
            try:
                resolve_mall_id(cdp,[],mid)
                trade_display.collect(folder,cdp,mid,port,day,day)
                ledger.mark(folder,mid,'trade_display','ok','')
            except Exception:
                ledger.mark(folder,mid,'trade_display','error','昨日交易日报尚未核实。')
                failed=True
        pending=due(folder,mid,day)
        if not failed and pending==(False,False,True):
            with closing(ledger.connect(folder,True)) as db:
                if db.execute("""select 1 from source_state where mid=? and source='product_traffic'
                        and status='waiting'""",(mid,)).fetchone():
                    return 3
        return int(failed or any(pending))
    finally:cdp.close()


if __name__=='__main__':
    raise SystemExit(run())
