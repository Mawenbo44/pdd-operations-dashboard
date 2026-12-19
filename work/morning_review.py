"""Target yesterday's late merchant releases, leaving verified orders and bills alone."""
from contextlib import closing
import datetime as dt
import os
from pathlib import Path
import sqlite3

import account_manager
import business_ledger as ledger


def trade_ready(folder,mid,day):
    """A coverage marker alone cannot establish that a closed payload still exists."""
    import detail_store,trade_proof
    with closing(sqlite3.connect((Path(folder)/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('begin')
        if not detail_store.pending_days(db,mid,'daily',day,day,0,gaps_only=True):return True
        return bool(trade_proof.lookup(db,folder,mid).get(str(day),{}).get('complete'))


def due(folder,mid,day):
    """Return independent needs for trade, shop traffic and the rolling product report."""
    import traffic
    folder=Path(folder)
    name=str(day)
    try:
        trade=not trade_ready(folder,mid,day)
    except (OSError,sqlite3.Error,ValueError):
        trade=True
    shop=goods=True
    try:
        with closing(ledger.connect(folder,True)) as db:
            db.execute('begin')
            shop=name not in traffic.verified_shop_flow(db,mid,day,day)
            if db.execute("""select 1 from source_state where mid=? and source='product_traffic'
                    and status='ok' and datetime(stamp,'+8 hours')>=datetime(?,'+27 hours')
                    and datetime(stamp)<=datetime(?)""",(mid,name,ledger.stamp())).fetchone():
                expected=set(traffic.catalog(folder,mid))
                missing=expected-traffic.verified_products(db,mid,day)
                goods=bool(missing and missing-traffic.unpublished_for_retry(folder,db,mid,day))
    except (OSError,sqlite3.Error,ValueError):
        # Keep independent decisions for a missing catalog and a valid shop report.
        goods=True
    return trade,shop,goods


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
        if goods and not (trade or shopflow):
            try:
                resolve_mall_id(cdp,[],mid)
                traffic.collect(folder,cdp,mid,retry=True,only_products=True)
            except Exception:
                ledger.mark(folder,mid,'product_traffic','error','商品流量尚未核实，等待下次复查。')
                failed=True
        elif trade or shopflow:
            try:
                resolve_mall_id(cdp,[],mid)
                result=traffic.collect(folder,cdp,mid,retry=True,only_shop=not goods)
                if result=='waiting':
                    ledger.mark(folder,mid,'traffic','waiting','昨日已有支付，访客数仍为零，等待平台更新。')
                else:ledger.mark(folder,mid,'traffic','ok','')
            except Exception:
                ledger.mark(folder,mid,'traffic','error','流量尚未核实，等待下次复查。')
                failed=True
        if trade:
            try:
                resolve_mall_id(cdp,[],mid)
                result=trade_display.collect(folder,cdp,mid,port,day,day)
                if result=='waiting':
                    ledger.mark(folder,mid,'trade_display','waiting','昨日已有支付，日报暂未披露。')
                else:ledger.mark(folder,mid,'trade_display','ok','')
            except Exception:
                ledger.mark(folder,mid,'trade_display','error','昨日交易日报尚未核实。')
                failed=True
        pending=due(folder,mid,day)
        if not failed and any(pending):
            with closing(ledger.connect(folder,True)) as db:
                waiting={r[0] for r in db.execute("""select source from source_state
                        where mid=? and status='waiting' and datetime(stamp,'+8 hours')>=datetime(?,'+27 hours')
                        and datetime(stamp)<=datetime(?)""",(mid,str(day),ledger.stamp()))}
                if all(not needed or source in waiting for needed,source in
                       zip(pending,('trade_display','traffic','product_traffic'))):
                    return 3
        return int(failed or any(pending))
    finally:cdp.close()


if __name__=='__main__':
    raise SystemExit(run())
