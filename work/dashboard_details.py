"""Build an offline multi-shop dashboard from verified SQLite rows."""
import datetime as dt
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import tempfile

import detail_store as DS
from profit_calc import cents, count, valid_coverage, yuan

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT/'work/skills/pdd-sync-shop/scripts'))
import chrome_manager as CM


def order_details(c, tables, captured):
    """Keep captured orders, with the official report taking priority per shop/order."""
    orders = {}
    for row in captured:
        row['origin'] = '文件导入' if row.get('source') == 'CSV import' else '页面采集'
        orders[row['mall_id'], row['order_sn']] = row
    if 'p_sale' not in tables:
        return list(orders.values())

    # Some older databases predate the optional trade time and product fields.
    columns = {r[1] for r in c.execute('PRAGMA table_info(p_sale)')}
    optional = ','.join(k if k in columns else 'NULL AS ' + k
                        for k in ('trade_time', 'goods_id', 'status'))
    for r in c.execute(f"""SELECT mid, sn, day, goods, spec, qty, income, {optional}
                           FROM p_sale WHERE mid > 0 AND day IS NOT NULL"""):
        key = (r['mid'], r['sn'])
        row = orders.setdefault(key, dict(mall_id=r['mid'], order_sn=r['sn']))
        row.update(origin='对账报表', order_time=r['trade_time'] or r['day'],
                   paid_yuan=None if r['income'] is None else r['income'] / 100)
        for dest, source in [('goods_id', 'goods_id'), ('goods_name', 'goods'),
                             ('sku_spec', 'spec'), ('quantity', 'qty'), ('status', 'status')]:
            if r[source] not in (None, ''):
                row[dest] = r[source]
    return list(orders.values())


def day_checks(c, tables, daily, promotion, coverage, cache=None):
    """Compare the available sources per shop/day without inferring zeros from absence."""
    checks = {(r['mall_id'], r['day'], r['kind']): r for r in coverage}
    ad_count = Counter((r['mall_id'], r['date']) for r in promotion)
    no_spend = {(r['mall_id'], r['date']) for r in promotion if yuan(r['spend_yuan']) is None}
    days = set(daily) | set(ad_count) | {(m, d) for m, d, _ in checks}
    reports = defaultdict(list)
    if 'p_loaded' in tables:
        for m, kind, lo, hi in c.execute("SELECT mid,kind,lo,hi FROM p_loaded WHERE mid>0 AND lo<=hi AND rows>=0"):
            reports[m, kind].append((lo, hi))
            days.update(((m, lo), (m, hi)))
    counts = {}
    if 'p_sale' in tables:
        counts = {(m, d): n for m, d, n in c.execute("""SELECT mid,day,
                    CASE WHEN count(*)=count(DISTINCT nullif(sn,'')) THEN count(*) END
                    FROM p_sale WHERE mid>0 AND day IS NOT NULL GROUP BY mid,day""")}
    refunds = defaultdict(int)
    refund_orders = defaultdict(set)
    invalid = set()
    if 'p_ref' in tables:
        if cache:
            from incremental_profit import refund_records
            records = refund_records(cache, c)
        else:
            records = (dict(r) for r in c.execute("SELECT * FROM p_ref WHERE mid>0 AND day IS NOT NULL"))
        for item in records:
            alternate=item.get('conflictRecord')
            if alternate and alternate['day']:
                invalid.add((alternate['mid'],alternate['day']))
            if not item['day']:
                continue
            key = (item['mid'], item['day'])
            if (item.get('conflict') or item['status'] != '退款成功' or
                    not item['sn'] or cents(item['cents']) is None):
                invalid.add(key)
                continue
            refunds[key] += item['cents']
            refund_orders[key].add(item['sn'])
    if cache:
        from incremental_profit import refund_coupon_offsets
        for day, amount in refund_coupon_offsets(cache,c).items():
            refunds[cache['mid'],day] -= amount
    days.update(counts)
    days.update(refunds)
    days.update(invalid)

    def result(ok, label):
        return {'ok': ok, 'label': label}

    def collected(kind, n, valid):
        if kind=='promotion' and cache and cache['mid']==mid and day in cache.get('daily_ads',{}):
            account=cache.get('account_days',{}).get(day)
            if not account or not account['settled'] or account['unknown']:
                return result(False,'账户待核')
            if account['spend']!=cache['daily_ads'][day]:
                return result(False,'分天报表与账户不符')
            return result(True,'分天报表与账户一致')
        run = checks.get((mid, day, kind))
        if not run:
            return result(False, '旧数据待复核' if n else '缺采集记录')
        if kind=='daily' and valid and run['status']=='partial' and run['settled'] and raw.get('reconciled'):
            return result(True,'明细交叉核验')
        if run['status'] != 'complete':
            return result(False, {'failed': '采集失败', 'partial': '部分采集',
                                  'imported': '导入待核'}.get(run['status'], '待核'))
        if not run['settled']:
            return result(False, '待日终补采')
        if not valid_coverage(run, n) or not valid:
            return result(False, '条数或字段待核')
        return result(True, '已采集' if kind == 'daily' else f'已采集 {n} 条')

    def compare(kind, source, expected, actual):
        if source not in tables or not any(lo <= day <= hi for lo, hi in reports[mid, kind]):
            return result(False, '缺报表覆盖')
        if not report['ok'] or expected is None:
            return result(False, '待日报核对')
        if kind == 'refunds':
            if key in invalid:
                return result(False, '售后状态或金额待核')
            if raw.get('rf_cnt') is not None and count(raw['rf_cnt']) != len(refund_orders[key]):
                return result(False, '退款单数不符')
        if expected != actual:
            return result(False, '笔数不符' if kind == 'orders' else '金额不符')
        return result(True, '笔数相符' if kind == 'orders' else '金额相符')

    rows = []
    for mid, day in sorted(days):
        key = mid, day
        raw = daily.get(key, {})
        paid, refunded = count(raw.get('pay_cnt')), yuan(raw.get('rf_amt'))
        valid = not raw.get('legacy') and None not in (paid, refunded, yuan(raw.get('pay_amt')))
        report = collected('daily', int(bool(raw)), valid)
        rows.append(dict(mall_id=mid, day=day, daily=report,
                         promotion=collected('promotion', ad_count[key], key not in no_spend),
                         orders=compare('orders', 'p_sale', paid, counts.get(key, 0)),
                         refunds=compare('refunds', 'p_ref', refunded, refunds.get(key, 0))))
    return rows


def payload(c):
    import account_manager
    expected = account_manager.process_mall(binding=True)
    if expected is not None:
        import profit_store
        from shop_backup import verify_store_rows
        if profit_store.shop(c) != expected:
            raise ValueError('店铺快照与登记不符')
        verify_store_rows(c, expected)
    tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    def rows(table):
        return [dict(r) for r in c.execute(f'SELECT * FROM {table} WHERE mall_id>0')] if table in tables else []
    shops={int(s['mall_id']):{'mall_id':int(s['mall_id']),'label':s.get('label') or s['name']} for s in CM.load_shops() if s.get('mall_id')}
    if os.environ.get('PDD_ACCOUNT_ID') and os.environ.get('PDD_ACCOUNT_LABEL') and len(shops)==1:
        next(iter(shops.values()))['label']=os.environ['PDD_ACCOUNT_LABEL']
    daily={}
    for row in rows('shop_daily'):
        row['legacy']=True
        daily[(row['mall_id'],row['state_date'])]=row
    mapping={'pay_amt':'payOrdrAmt','pay_cnt':'payOrdrCnt','pay_usr_cnt':'payOrdrUsrCnt',
             'uv_rto':'payUvRto','rf_amt':'sucRfOrdrAmt1d','rf_cnt':'sucRfOrdrCnt1d','fav_cnt':'mallFavCnt'}
    for row in rows('detail_daily'):
        try:
            raw=json.loads(row['payload'])
        except (ValueError, TypeError):
            raw={}
        if not DS.matches_mall(raw,row['mall_id']) or raw.get('stateDate',row['state_date'])!=row['state_date']:
            raw={}
        daily[(row['mall_id'],row['state_date'])]={'mall_id':row['mall_id'],'state_date':row['state_date'],
             'legacy':False,**{key:raw.get(source) for key,source in mapping.items()}}
    data={kind:rows('detail_'+kind) for kind in DS.KINDS}
    data['orders']=order_details(c, tables, data['orders'])
    coverage = c.execute("""SELECT mall_id,kind,day,status,row_count,
                            datetime(updated_at,'+8 hours')>=datetime(day,case when kind='daily' then '+27 hours' else '+24 hours' end) AS settled
                            FROM detail_coverage WHERE mall_id>0""") if 'detail_coverage' in tables else []
    runs=rows('detail_runs')
    for row in [*daily.values(),*runs,*[r for group in data.values() for r in group]]:
        mid=row['mall_id']
        shops.setdefault(mid,{'mall_id':mid,'label':f'店铺 {mid}'})
    latest={}
    for row in runs:
        key=(row['mall_id'],row['kind'])
        if key not in latest or row['id']>latest[key]['id']:
            latest[key]=row
    stamps={r['mall_id']:r['latest'] for r in c.execute('SELECT mall_id,MAX(collected_at) latest FROM sync_snapshot WHERE mall_id>0 GROUP BY mall_id')} if 'sync_snapshot' in tables else {}
    quick=[]
    if 'quick_order' in tables:
        for mid in shops:
            quick.extend(dict(r) for r in c.execute("select mid mall_id,ordered,sn,goods,spec,qty,status from quick_order where mid=? order by ordered desc limit 100",(mid,)))
    cache = None
    if os.getenv('PDD_ACCOUNT_DIR') and len(shops)==1:
        from incremental_profit import read_cache
        mid = next(iter(shops))
        from business_ledger import enrich
        folder=Path(os.environ['PDD_ACCOUNT_DIR'])
        cache = enrich(read_cache(folder,mid),folder,mid)
        from trade_proof import lookup
        for d,info in lookup(c,folder,mid).items():
            if (mid,d) in daily:
                daily[mid,d].update({k:info['payload'].get(v) for k,v in mapping.items()})
                daily[mid,d].update(reconciled=info['complete'],basis='明细核验 · '+info['reason'])
        if cache:
            if 'quick' in cache:
                quick = [dict(r, mall_id=mid) for r in cache['quick']]
            # A recent sale can precede the downloadable report by a day.
            # Keep it visible with an estimate label, never as proof of coverage.
            existing = {r['order_sn'] for r in data['orders']}
            recent = {r['sn']: r for r in quick}
            for sn, (day, cents, gid, spec, qty) in cache.get('sales', {}).items():
                if sn in existing:
                    continue
                row = recent.get(sn, {})
                data['orders'].append(dict(mall_id=mid, order_sn=sn, order_time=day,
                    goods_id=gid, goods_name=row.get('goods'), sku_spec=spec, quantity=qty,
                    paid_yuan=cents / 100 if type(cents) is int else None,
                    status=row.get('status'), origin='增量预估'))
    checks=day_checks(c, tables, daily, data['promotion'], coverage, cache)
    for row in checks:
        mid=row['mall_id']
        shops.setdefault(mid,{'mall_id':mid,'label':f'店铺 {mid}'})
    today=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()
    today_orders=[]
    if {'p_loaded','p_sale','p_ref'} <= tables:
        for mid in shops:
            verified=next((r for r in checks if r['mall_id']==mid and r['day']==today), None)
            if not verified:
                continue
            orders,income=c.execute("select count(distinct sn),case when count(income)=count(*) then coalesce(sum(income),0) end from p_sale where mid=? and day=?",(mid,today)).fetchone()
            refund=c.execute("select coalesce(sum(cents),0) from p_ref where mid=? and day=? and status='退款成功'",(mid,today)).fetchone()[0]
            today_orders.append(dict(mall_id=mid,day=today,orders=orders if verified['orders']['ok'] else None,
                                     income=income if verified['orders']['ok'] else None,
                                     refund=refund if verified['refunds']['ok'] else None))
    result=dict(checks=checks,today_orders=today_orders,quick=quick,shops=list(shops.values()),daily=list(daily.values()),runs=list(latest.values()),
                snapshot_times=stamps,generated_at=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec='seconds'),**data)

    if expected is not None:
        verify_snapshot(result, expected)
    return result


def verify_snapshot(data, mid):
    """Never serve a copied multi-store or stale foreign HTML snapshot as a single shop."""
    if not isinstance(data,dict) or not isinstance(data.get('shops'),list) or len(data['shops']) != 1:
        raise ValueError('店铺报表缺少唯一身份')
    for name,rows in data.items():
        if name == 'generated_at':
            if not isinstance(rows,str):
                raise ValueError('报表时间不符')
        elif name == 'snapshot_times':
            if not isinstance(rows,dict) or any(str(key)!=str(mid) for key in rows):
                raise ValueError('报表快照与店铺不符')
        elif not isinstance(rows,list) or any(not isinstance(r,dict) or str(r.get('mall_id'))!=str(mid)
                                             for r in rows):
            raise ValueError('报表明细与店铺不符')


def read_single(path, mid):
    # Old files may contain out-of-date presentation logic. Reuse only the checked JSON.
    import profit_store
    if not path.is_file() or path.is_symlink():
        raise ValueError('请核对店铺报表路径')
    with closing(profit_store.read_book(path.parent/'pdd.db')) as db:
        from source_identity import verify_daily_owners
        db.execute('BEGIN')
        verify_daily_owners(db,mid)
        if profit_store.shop(db) != mid:
            raise ValueError('主账与店铺不符')
    source=path.read_text(encoding='utf-8-sig')
    marker='<script id="data" type="application/json">'
    if source.count(marker)!=1:
        raise ValueError('无法核对报表快照')
    data=json.loads(source.split(marker,1)[1].split('</script>',1)[0])
    verify_snapshot(data, mid)
    return render(data)


def render(data):
    template=(ROOT/'work/dashboard_details.html').read_text(encoding='utf-8')
    encoded=json.dumps(data,ensure_ascii=False,allow_nan=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    if os.getenv('PDD_ACCOUNT_PORT'):
        from html import escape
        template=template.replace('127.0.0.1:18764','127.0.0.1:'+os.environ['PDD_ACCOUNT_PORT']).replace('href="/accounts"','href="http://127.0.0.1:18764/accounts"')
        template=template.replace('<h1>多店经营驾驶舱</h1>','<h1>'+escape(os.environ['PDD_ACCOUNT_LABEL'])+' · 店铺经营看板</h1>')
    return template.replace('__DASHBOARD_DATA__',encoded)


def main():
    with closing(DS.connect()) as c, c:
        c.execute('BEGIN')
        data=payload(c)
    if not data['shops']:
        raise SystemExit('No verified shop data available')
    html=render(data)
    out=Path(os.environ['PDD_ACCOUNT_DIR'])/'dashboard.html' if os.getenv('PDD_ACCOUNT_DIR') else ROOT/'outputs/live-cockpit.html'
    # A concurrent request should see either the old or the complete new snapshot.
    temp = tempfile.NamedTemporaryFile(dir=out.parent, delete=False, mode='w', encoding='utf-8')
    try:
        with temp:
            temp.write(html)
        os.replace(temp.name, out)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    print(json.dumps({'ok':True,'report':str(out),'shops':len(data['shops']),
                      'rows':{kind:len(data[kind]) for kind in ('daily',*DS.KINDS)},
                      'note':'Missing/partial sections are labelled; unverified shop records excluded'},ensure_ascii=False))


if __name__=='__main__':
    main()
