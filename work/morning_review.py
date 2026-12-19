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


def released_sources(db,mid,day,status):
    """A source marker can suppress a retry only after the Beijing release time."""
    from detail_store import report_released
    now=ledger.stamp()
    return {name for name,stamp in db.execute(
        'select source,stamp from source_state where mid=? and status=?',(mid,status))
        if report_released(str(day),stamp,as_of=now)}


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
            if 'product_traffic' in released_sources(db,mid,day,'ok'):
                expected=set(traffic.catalog(folder,mid))
                missing=expected-traffic.verified_products(db,mid,day)
                goods=bool(missing and missing-traffic.unpublished_for_retry(folder,db,mid,day))
    except (OSError,sqlite3.Error,ValueError):
        # Keep independent decisions for a missing catalog and a valid shop report.
        goods=True
    return trade,shop,goods


def repair_prior(folder,cdp,mid,today):
    """Repair older holes only. Yesterday has its own publication and retry schedule."""
    import detail_store,profit_store,trade_proof
    from collect_details import DAILY_PATH,post,resolve_mall_id
    from source_identity import verify_mall
    first,last=today-dt.timedelta(days=89),today-dt.timedelta(days=2)

    def gaps(db):
        if profit_store.shop(db)!=mid:
            raise ValueError('当前交易日报与绑定店铺不符')
        missing=detail_store.pending_days(db,mid,'daily',first,last,0,gaps_only=True)
        if not missing:return set()
        proof=trade_proof.lookup(db,folder,mid)
        return {day for day in missing if not proof.get(str(day),{}).get('complete')}

    path=Path(folder)/'pdd.db'
    with closing(profit_store.read_book(path)) as db:
        db.execute('begin')
        pending=gaps(db)
    if not pending:return
    # A platform response can contain an entire month. Do not rewrite the
    # other closed days, even when a verified day falls inside that month.
    with closing(detail_store.connect(path)) as db:
        untried=pending.copy()
        returned=set()
        while untried:
            end=max(untried)
            window={d for d in untried if (end-d).days<28}
            resolve_mall_id(cdp,[],mid)
            data=post(cdp,'新店铺',DAILY_PATH,dict(queryType=2,queryDate=str(end+dt.timedelta(days=1))),
                      lambda r:isinstance(r,dict) and isinstance(r.get('dayList'),list),mid=mid)
            rows=[]
            for row in data['dayList']:
                verify_mall(row,mid)
                if dt.date.fromisoformat(row['stateDate']) in window:
                    rows.append(row)
            resolve_mall_id(cdp,[],mid)
            detail_store.save_daily(db,mid,rows)
            returned.update(dt.date.fromisoformat(row['stateDate']) for row in rows)
            # One attempt per window. Only the final ledger read proves coverage.
            untried-=window
        remaining=gaps(db)
    with closing(ledger.connect(folder)) as db,db:
        db.execute("delete from source_days where mid=? and source='trade_retry'",(mid,))
        db.executemany("insert into source_days values(?,'trade_retry',?,?,null,null,?)",
            [(mid,str(d),'incomplete' if d in returned else 'missing',ledger.stamp()) for d in sorted(remaining)])
    if remaining:
        raise ledger.IncompleteCoverage(f'历史日报缺行 {len(remaining-returned)} 天，字段未核实 {len(remaining&returned)} 天，保留有效凭据。')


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
                elif isinstance(result,dict) and result.get('remaining'):
                    failed=True
                    ledger.mark(folder,mid,'traffic','partial',f"店铺流量尚有 {result['remaining']} 天待补。")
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
                waiting=released_sources(db,mid,day,'waiting')
                if all(not needed or source in waiting for needed,source in
                       zip(pending,('trade_display','traffic','product_traffic'))):
                    return 3
        return int(failed or any(pending))
    finally:cdp.close()


if __name__=='__main__':
    raise SystemExit(run())
