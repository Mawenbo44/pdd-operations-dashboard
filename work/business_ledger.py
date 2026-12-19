"""Auditable, shop-scoped settlement records. SQLite updates commit per complete interval."""
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3

from cash_rules import category, match_key as bill_match_key, shipping as is_shipping_compensation
from source_identity import observed_stamp

TZ = dt.timezone(dt.timedelta(hours=8))
CASH_COOLDOWN = dt.timedelta(hours=12)
BILL_EXPORT_INTERVAL = dt.timedelta(hours=4)
ORDER_EXPORT_INTERVAL = dt.timedelta(minutes=6)
CASH_ONLY_EXIT = 4
CASH_DENIED_NOTE = '实时资金访问受限，历史账单单独核验'


def next_request(when,interval):
    at=dt.datetime.fromisoformat(when)
    if at.tzinfo is None:raise ValueError('申请时间缺少时区')
    return at.astimezone(TZ)+interval


def connect(folder, readonly=False):
    path = (Path(folder)/'collection.db').resolve()
    if readonly:
        db = sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=10)
    else:
        db = sqlite3.connect(path,timeout=20)
        db.executescript("""
        create table if not exists source_state(mid integer,source text,status text,stamp text,msg text,
            primary key(mid,source));
        create table if not exists source_days(
            mid integer,source text,day text,status text,n integer,stamp text,attempt text,
            primary key(mid,source,day));
        create table if not exists bills(
            mid integer,bid text,day text,sn text,amount integer,kind text,detail text,description text,meta text,
            primary key(mid,bid));
        create index if not exists by_trade on bills(mid,sn,day);
        create index if not exists by_date on bills(mid,day);
        """)
    db.row_factory=sqlite3.Row
    return db


def dates(first,last):
    if not 0 <= (last-first).days < 366:
        raise ValueError('日期范围无效')
    return [str(first+dt.timedelta(days=n)) for n in range((last-first).days+1)]


def stamp():
    return dt.datetime.now(TZ).isoformat(timespec='seconds')


def record(db,mid,source,counts,*,observed_at=None):
    now=stamp()
    db.executemany('insert or replace into source_days values(?,?,?,?,?,?,?)',
        [(mid,source,k,'complete',n,observed_at or now,now) for k,n in counts.items()])


def failure(db,mid,source,start,end):
    now=stamp()
    with db:
        db.executemany("""insert into source_days values(?,?,?,'failed',NULL,NULL,?)
            on conflict(mid,source,day) do update set status='failed',attempt=excluded.attempt""",
            [(mid,source,day,now) for day in dates(start,end)])


def _bill_signature(mid,values,meta):
    """The statement has a Beijing booking time to seconds, but no platform ID."""
    if not isinstance(meta,dict) or str(meta.get('mallId',mid))!=str(mid):
        raise ValueError('账单店铺或元数据无效')
    values=bill_match_key(*values)
    if not meta:  # Legacy direct-ID rows only. Never used to match exports.
        return (*values,None)
    at=meta.get('createdAt')
    if type(at) is not int or at<=0:
        raise ValueError('账单入账时间缺失')
    second=at//1000 if at>10**12 else at
    try:
        day=dt.datetime.fromtimestamp(second,TZ).date().isoformat()
    except (ValueError,OverflowError,OSError) as exc:
        raise ValueError('账单入账时间无效') from exc
    if day!=values[0]:
        raise ValueError('账单入账日期不符')
    return (*values,second)


def _verify_bill_ids(db,mid,start,end,incoming):
    """Reserve real IDs first, then match the rest of each exported day one to one."""
    used=set()
    exported=set()
    unknown=set()
    pending={}
    for row in db.execute("""select bid,day,sn,amount,kind,detail,description,meta from bills
                            where mid=? and day between ? and ?""",(mid,str(start),str(end))):
        bid,day=row[:2]
        meta=json.loads(row[-1])
        signature=_bill_signature(mid,row[1:7],meta)
        if signature[-1] is None:
            unknown.add(day)
        key=bid
        if bid.startswith('导出-'):
            if meta.get('source','export')!='export':
                raise ValueError('账单来源不符')
            exported.add(day)
            if 'platformBillId' not in meta:
                if signature in pending:
                    raise ValueError('导出流水重复，无法唯一对应平台编号')
                pending[signature]=(bid,meta)
                continue
            key=meta['platformBillId']
        if not isinstance(key,str) or key in used or incoming.get(key)!=signature:
            raise ValueError('资金流水缺失或发生变化')
        used.add(key)
    if exported & unknown:
        raise ValueError('导出账单核验缺少入账时间')

    # The primary key protects direct IDs only. Also protect platform IDs attached
    # to export rows, even when the previously verified date is outside this pull.
    if incoming:
        for (raw,) in db.execute("""select meta from bills where mid=? and bid glob '导出-*'
                and day not between ? and ? and instr(meta,'"platformBillId"')>0""",(mid,str(start),str(end))):
            if json.loads(raw)['platformBillId'] in incoming:
                raise ValueError('平台流水编号跨日期冲突')
    links=[]
    for key,signature in incoming.items():
        if key in used or signature[0] not in exported:
            continue
        if signature not in pending:
            raise ValueError('导出与实时账单整日流水不一致')
        if db.execute('select 1 from bills where mid=? and bid=?',(mid,key)).fetchone():
            raise ValueError('平台流水编号跨日期冲突')
        bid,meta=pending.pop(signature)
        meta['platformBillId']=key
        links.append((json.dumps(meta,ensure_ascii=False),mid,bid))
        used.add(key)
    if pending:
        raise ValueError('实时账单缺少导出流水')
    # Keep the local key and all six signed fields: manual reviews refer to them.
    db.executemany('update bills set meta=? where mid=? and bid=?',links)
    return used


def check_bill_counts(db,mid,start,end,counts):
    """The previous verified count survives even if stored detail rows were lost."""
    for day,n in db.execute("""select day,n from source_days where mid=? and source='bills'
                               and day between ? and ? and n>0""",(mid,str(start),str(end))):
        if counts[day]<n:
            raise ValueError('账单少于历史核验笔数')


def save_bills(db,mid,start,end,bills,detail,*,observed_at=None):
    counts=dict.fromkeys(dates(start,end),0)
    if type(mid) is not int or mid<=0 or set(detail)!=set(bills):
        raise ValueError('资金字段不完整')
    incoming={}
    for key,values in bills.items():
        day,sn,amount,kind,category,desc=values
        if (not isinstance(key,str) or not key or key.strip()!=key or key.startswith('导出-')
                or day not in counts or type(amount) is not int or not kind
                or not all(isinstance(v,str) for v in (sn,kind,category,desc))):
            raise ValueError('资金范围或字段无效')
        meta=detail[key]
        incoming[key]=_bill_signature(mid,values,meta)
        if str(meta.get('billId',key))!=key or 'platformBillId' in meta or meta.get('source')=='export':
            raise ValueError('平台流水编号无效')
        counts[day]+=1
    with db:
        db.execute('begin immediate')
        check_bill_counts(db,mid,start,end,counts)
        used=_verify_bill_ids(db,mid,start,end,incoming)
        data=((mid,key,*values,json.dumps(detail[key],ensure_ascii=False))
              for key,values in bills.items() if key not in used)
        try:
            db.executemany('insert into bills values(?,?,?,?,?,?,?,?,?)',data)
        except sqlite3.IntegrityError as exc:
            raise ValueError('账单跨日期冲突') from exc
        record(db,mid,'bills',counts,observed_at=observed_at)


def collect_cash(folder,cdp,mid,port,first,last,*,force=False,closed_only=False):
    from incremental_collect import read_bills,windows
    from collect_details import resolve_mall_id
    recheck=allow_cash(folder,mid)
    # On the daily run, the incremental reader owns today's live balance
    # and the first post-cooldown access check. Do not clear a denial here.
    if closed_only and recheck:return 'deferred'
    with closing(connect(folder)) as db:
        done={d for d,t in verified_days(db,mid,'bills').items() if t[:10]>d}
        missing=set(dates(first,last))-(set() if force else done)
        # The next phase covers closed days via verified official statements.
        # Do not page through months of historical activity on the live screen.
        if recheck or (not force and len(missing)>14):
            missing.intersection_update({str(last)})
        if closed_only:missing.discard(str(last))
        for start,end in windows(missing):
            detail={}
            try:
                resolve_mall_id(cdp,[],mid)
                # A last page received after midnight cannot close an intraday first page.
                observed_at=stamp()
                rows=read_bills(port,mid,start,end,detail=detail)
                resolve_mall_id(cdp,[],mid)
                save_bills(db,mid,start,end,rows,detail,observed_at=observed_at)
                print('资金',start,end,len(rows),flush=True)
            except Exception:
                failure(db,mid,'bills',start,end)
                raise

class IncompleteCoverage(ValueError):
    """A bounded collection finished with known gaps. Only include safe counts."""


def mark(folder,mid,source,status,message):
    with closing(connect(folder)) as db,db:
        db.execute('insert or replace into source_state values(?,?,?,?,?)',(mid,source,status,stamp(),message))


class CashDenied(PermissionError):
    pass


def allow_cash(folder,mid):
    """Refuse a request during the cooldown; flag the first recovery check afterwards."""
    if not folder or not (Path(folder)/'collection.db').is_file():return False
    with closing(connect(folder)) as db:
        row=db.execute("select status,stamp from source_state where mid=? and source='bills'",(mid,)).fetchone()
        if not row or row[0]!='denied':return False
        if dt.datetime.now(TZ)<next_request(row[1],CASH_COOLDOWN):
            raise CashDenied('资金中心上次拒绝访问，等待下一轮授权检查')
        return True


def cash_recovered(folder,mid):
    """A successful quick sync can restore access before the next full job."""
    if not (Path(folder)/'collection.db').is_file():return
    now=dt.datetime.now(TZ)
    with closing(connect(folder)) as db,db:
        db.execute("""update source_state set status='ok',stamp=?,msg=''
            where mid=? and source='bills' and status='denied' and datetime(stamp)<=datetime(?)""",
            (now.isoformat(timespec='seconds'),mid,(now-CASH_COOLDOWN).isoformat(timespec='seconds')))


def verified_days(db,mid,source,*,as_of=None):
    """Coverage cannot precede its business day or come from a future snapshot."""
    now=observed_stamp(as_of or stamp())
    table,key={'bills':('bills','day'),'ad_account':('ad_flow','day'),
               'orders':('parts','day'),'refunds':('cases','opened')}[source]
    return {day:checked for day,ts in db.execute(f"""select s.day,s.stamp from source_days s
        where s.mid=? and s.source=? and s.status='complete' and s.n=(
        select count(*) from {table} x where x.mid=s.mid and x.{key}=s.day)""",(mid,source))
            if now and isinstance(day,str) and (checked:=observed_stamp(ts)) and day<=checked[:10] and checked<=now}


def closed_bill_reports(folder,mid,today):
    """Only exclude closed days that enrich() can actually read from this shop."""
    if not folder or not (Path(folder)/'collection.db').is_file():return set()
    try:
        with closing(connect(folder,True)) as db:
            db.execute('begin')
            tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
            if not {'bills','ad_flow','parts','cases','source_days'}<=tables:return set()
            first=str(today-dt.timedelta(days=89))
            return {d for d,t in verified_days(db,mid,'bills').items() if first<=d<str(today) and t and t[:10]>d}
    except sqlite3.Error:
        return set()


def closed_ad_reports(folder,mid,today,*,goods=False):
    """Skip duplicate list requests only. Never write exports into the live snapshot."""
    if not folder or not (Path(folder)/'collection.db').is_file():return set()
    try:
        with closing(connect(folder,True)) as db:
            db.execute('begin')
            days={d for d in promotion_performance(db,mid) if d<str(today)}
            if goods:
                from promotion_goods import valid_days
                days.intersection_update(valid_days(db,mid))
            return days
    except sqlite3.Error:
        # The first sync can run before the export tables have been created.
        return set()


def promotion_conflicts(db,mid):
    return {r[0] for r in db.execute(
        "select day from source_days where mid=? and source='ad_spend_conflict'",(mid,))}


def promotions(db,mid,*,as_of=None):
    now=observed_stamp(as_of or stamp())
    conflicts=promotion_conflicts(db,mid)
    return {d:v for d,v,ts,digest in db.execute(
            'select day,amount,checked,digest from promotion_report where mid=?',(mid,))
            if now and isinstance(d,str) and d not in conflicts and type(v) is int and v>=0 and digest
            and (seen:=observed_stamp(ts)) and d<seen[:10] and seen<=now}


def promotion_performance(db,mid):
    """Use optional metrics only from the same valid file and observation as spend."""
    amounts=promotions(db,mid)
    metrics=('gmv','net','settled','orders','netorders','settledorders','views','clicks')
    result={}
    for row in db.execute("""select a.*,p.checked as captured from ad_performance a
            join promotion_report p using(mid,day,digest) where a.mid=?""",(mid,)):
        day=row['day']
        if (day in amounts and observed_stamp(row['checked'],timespec='auto')==
                observed_stamp(row['captured'],timespec='auto') and
                all(type(row[k]) is int and row[k]>=0 for k in metrics)):
            result[day]=dict(row,amount=amounts[day])
    return result


def promotion_holds(db,mid,reports):
    """A rejected official snapshot cannot be replaced by a matching list total."""
    holds={d:'推广分天报表凭据无效，待补采' for d, in db.execute(
        'select day from promotion_report where mid=?',(mid,)) if d not in reports}
    holds.update(dict.fromkeys(promotion_conflicts(db,mid),'推广报表修订，与已结账户待核对'))
    return holds


def promotion_rechecks(db,mid,accounts):
    """Both sides of a settled disagreement must stay eligible for a new official read."""
    review=promotion_conflicts(db,mid)
    if db.execute("select 1 from sqlite_master where name='promotion_report'").fetchone():
        amounts=promotions(db,mid)
        review.update(day for day,row in accounts.items() if row['settled'] and day in amounts
                      and row['spend']!=amounts[day])
    return review


def ad_days(db,mid,*,as_of=None):
    from ad_ledger import settled
    days={k:dict(cash=0,spend=0,credit=0,unknown=0,settled=settled(k,v))
          for k,v in verified_days(db,mid,'ad_account',as_of=as_of).items()}
    for day,amount,fund,category,direction in db.execute(
            "select day,amount,fund,category,direction from ad_flow where mid=?",(mid,)):
        if day not in days:continue
        d=days[day]
        if (category in ('充值','红包发放') and amount is None):continue
        if type(amount) is not int:
            d['unknown']+=1
        elif category=='推广消耗' and direction=='支出' and amount<=0:
            d['spend']-=amount
            if fund=='现金':d['cash']-=amount
        elif (category in ('活动返款','推广退款') and amount>0) or (category=='账户冲正' and amount):
            d['credit']+=amount
        else:d['unknown']+=1
    return days


SALE_CONFLICT='成交订单与实收账本不一致'


def reconcile_sales(db,mid,parts,closed,*,attached=False):
    """Compare the order, amount and cost basis on every jointly covered day."""
    from collections import defaultdict
    from profit_import import UNDATED
    schema='mainshop' if attached else 'main'
    if not closed or not db.execute(f"select 1 from {schema}.sqlite_master where name='p_loaded'").fetchone():
        return {},{}
    counts=any(r[1]=='rows' for r in db.execute(f'pragma {schema}.table_info(p_loaded)'))
    valid=" and typeof(rows)='integer' and rows>=0" if counts else ''
    spans=list(db.execute(f"select lo,hi from {schema}.p_loaded where mid=? and kind='orders'"+valid,(mid,)))
    eligible={d for d in closed if any(lo and hi and lo<=d<=hi for lo,hi in spans)}
    if not eligible:return {},{}
    # Legacy ledgers contain only amounts. Compare all identity columns that
    # the ledger actually stores, including missing values in modern rows.
    columns={r[1] for r in db.execute(f'pragma {schema}.table_info(p_sale)')}
    fields=[k for k in ('goods_id','sku','qty') if k in columns]
    conflicts=defaultdict(set)
    def index(rows):
        result=defaultdict(dict)
        seen={}
        for sn,d,value,status,*identity in rows:
            if d not in eligible:continue
            if not sn or type(value) is not int or value<0 or sn in seen or status in UNDATED:
                conflicts[d].add(sn)
                if sn in seen:conflicts[seen[sn]].add(sn)
            seen[sn]=d
            result[d][sn]=(value,*identity)
        return result
    import order_bundles
    bundles=order_bundles.load(db,mid,schema)
    if bundles:
        projected=order_bundles.project((r for _,r in parts),bundles)
        parts=((r['sn'],r) for r in projected)
    source=index((sn,r['day'],r['received'],r['status'] if 'status' in r.keys() else None,
                  *(r['gid' if k=='goods_id' else k] for k in fields)) for sn,r in parts)
    projection=','.join(['sn','day','income','status' if 'status' in columns else 'NULL',*fields])
    posted=index(db.execute(f'select {projection} from {schema}.p_sale where mid=? and day between ? and ?',
                            (mid,min(eligible),max(eligible))))
    totals={}
    for d in eligible:
        left,right=source[d],posted[d]
        if left!=right:
            conflicts[d].update(left.keys()^right.keys())
            conflicts[d].update(sn for sn in left.keys()&right.keys() if left[sn]!=right[sn])
        if d not in conflicts:totals[d]=(len(left),sum(v[0] for v in left.values()))
    return totals,dict(conflicts)


def bill_conflicts(evidence, cached, closed):
    """Compare one shop's quick postings to its retained statements, before date filtering."""
    from collections import Counter
    fields=('day','sn','amount','kind','detail','description')
    known={}
    conflicts=set()
    unbound=Counter()
    for row in evidence:
        bid=row['bid']
        facts=bill_match_key(*(row[k] for k in fields))
        keys=[bid]
        if str(bid).startswith('导出-'):
            try:
                meta=json.loads(row['meta'] or '{}')
            except (TypeError,ValueError,RecursionError):
                meta=None
            if not isinstance(meta,dict):
                conflicts.add(row['day'])
                continue
            if 'platformBillId' in meta:
                alias=meta['platformBillId']
                if isinstance(alias,str) and alias.strip():
                    if alias!=bid:keys.append(alias)
                else:
                    conflicts.add(row['day'])
            elif bid not in cached:
                # Reserve rows with a known ID first. Only unbound exports can
                # explain another ID by an exact, one-to-one signed match.
                unbound[facts]+=1
        for key in keys:
            if key in known:
                conflicts.update((row['day'],known[key][0]))
            known[key]=facts
    for bid,values in cached.items():
        actual=known.get(bid)
        values=bill_match_key(*values)
        if actual is not None:
            if values!=actual or type(values[2]) is not int:
                conflicts.update((actual[0],values[0]))
        elif values[0] in closed:
            if type(values[2]) is int and unbound[values]:
                unbound[values]-=1
            else:
                conflicts.add(values[0])
    return conflicts


def enrich(cache,folder,mid,*,sales_db=None,_care_only=False):
    """Add verified historical days at read time. Never expand the live sync cursor."""
    if not (Path(folder)/'collection.db').is_file():return {} if _care_only else cache
    if cache and cache['mid']!=mid:raise ValueError('店铺不匹配')
    with closing(connect(folder,True)) as db:
        tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        if not {'bills','ad_flow','parts','cases','source_days'}<=tables:return {} if _care_only else cache
        db.execute('begin')
        today=dt.datetime.now(TZ).date()
        start=str(today-dt.timedelta(days=89))
        old=cache or dict(mid=mid,stamp=stamp(),since=str(today),through=str(today),
                          sales={},refunds={},bills={},bill_days=[],order_days=[],refund_days=[])
        # The incremental cursor can predate the reporting window by years.
        # Keep transaction history for cross-window settlements, but never
        # enumerate the cursor's lifetime as a single report request.
        if not dt.date.fromisoformat(old['since'])<=dt.date.fromisoformat(old['through'])<=today:
            raise ValueError('缓存日期范围异常')
        window=set(dates(dt.date.fromisoformat(start),today))
        old_dates={d for d in window if old['since']<=d<=old['through']}
        out=dict(old,since=start,through=str(today))
        from payment_reconciliation import read_checked
        # Verify a full reversal independently of the revenue proof requesting
        # it. In-transit receivable estimates are never evidence of a reversal.
        out['payment_proof']={} if _care_only else read_checked(folder,mid,db,cache)
        def closed(source):
            return {d for d,t in verified_days(db,mid,source).items() if t[:10]>d and d<str(today)}
        closed_orders=closed('orders')
        closed_applications=closed('refunds')
        for key,accepted in [('order_days',closed_orders),('refund_days',closed_applications)]:
            covered=set(old.get(key,old_dates)) & old_dates
            out[key]=sorted(covered | (accepted & window))
        # Closed history has a single source of amounts. The cache can
        # challenge that source but can never add another historical posting.
        evidence=list(db.execute("""select mid,bid,day,sn,amount,kind,detail,description,meta
                                    from bills where mid=?""",(mid,)))
        observations=verified_days(db,mid,'bills')
        complete={d for d,t in observations.items() if d<t[:10] and d<str(today)}
        conflicts=bill_conflicts(evidence,old['bills'],complete)
        complete-=conflicts
        out['bill_conflicts']=conflicts
        live=set(old.get('bill_days',old_dates)) & old_dates & {str(today)}
        out['bill_days']=sorted(((complete & window) | live)-conflicts)
        out['bills']={bid:v for bid,v in old['bills'].items() if v[0]==str(today) and v[0] not in conflicts}
        debits=[]
        for r in evidence:
            is_debit=r['kind']=='退款' or r['detail']=='退款退优惠券'
            if is_debit:debits.append(r)
            # Retain prior debits for repeated claims across the window edge.
            if r['day'] in complete and (is_debit or r['day'] in window):
                out['bills'][r['bid']]=list(r[2:8])
        import service_expenses
        choices=service_expenses.decisions(folder,mid)
        out['service_decisions']={bid:service_expenses.match(choices,mid,bid,values)
                                  for bid,values in out['bills'].items() if bid in choices}
        out['account_days']=ad_days(db,mid)
        if 'promotion_report' in tables:
            reports=promotions(db,mid)
            out['ad_holds']=promotion_holds(db,mid,reports)
            out['daily_ads']={d:v for d,v in reports.items() if d<str(today)}
        from refund_links import reconcile,verified_order_ids
        cases=list(db.execute("select * from cases where mid=? and status='退款成功' and day is not null",(mid,)))
        matched=reconcile(cases,debits,complete)
        verified=verified_order_ids(cases,debits,matched,complete)
        # A coupon booking can post later than the refund it accompanies.
        # Require exact agreement with the merged cache before carrying proof.
        from collections import defaultdict,Counter
        grouped=defaultdict(list)
        official=defaultdict(Counter)
        cached=defaultdict(Counter)
        receipts=set()
        for row in cases:grouped[row['sn']].append(row)
        def index(rows,target):
            for d,sn,v,k,t,desc in rows:
                if (k=='退款' or t=='退款退优惠券') and category(k,t,desc)!='售后补偿':
                    target[sn][d,v,k,t]+=1
                elif sn in grouped and type(v) is int and v>0 and (k=='交易收入'
                        or (k,t)==('优惠券结算','优惠券补贴')):
                    receipts.add(sn)
        index((r[2:8] for r in evidence),official)
        index(out['bills'].values(),cached)
        out['principal_orders']={}
        out['included_coupons']={}
        out['case_evidence']={str(r['ref']):(r['sn'],r['day'],r['amount']) for r in cases}
        out['closed_bill_days']=complete
        out['pending_refund_orders']={sn for sn in official.keys()|cached.keys() if sn and
                                      (sn not in verified or official[sn]!=cached[sn])}
        out['pending_refund_orders'].update(sn for d,sn,_,kind,detail,desc in old['bills'].values()
            if sn and d not in complete and (kind=='退款' or detail=='退款退优惠券')
            and category(kind,detail,desc)!='售后补偿')
        for sn,rs in grouped.items():
            if sn not in verified or not official[sn] or official[sn]!=cached[sn]:continue
            # A charge inside the window may settle a case closed before it.
            # Accept the posting proof only for fully explained principal,
            # without creating a covered refund day or moving the refund date.
            if not all(r['day'] in complete or
                       (r['day']<out['since'] and r['coupon']==0 and r['amount']==matched[r['ref']][0])
                       for r in rs):continue
            if not all(d in complete and v<0 and (k,t) in (('退款','退款'),('优惠券结算','退款退优惠券'))
                       for d,v,k,t in official[sn]):continue
            if sum(matched[r['ref']][0] for r in rs)!=-sum(k[1]*n for k,n in official[sn].items() if k[2]=='退款'):continue
            out['principal_orders'][sn]=Counter((r['day'],r['amount']) for r in rs)
            for r in rs:
                delta=r['amount']-matched[r['ref']][0]
                if delta:
                    out['included_coupons'].setdefault(sn,Counter())[r['day'],r['amount'],delta]+=1
        from aftercare import policy,reviews,disputed_refs,prior_unshipped,prior_applications
        # Daily refund coverage is indexed by application date. A later
        # completion and a matched debit cannot repair a failed application
        # export. Older, individually rechecked claims can predate the window.
        incomplete=[r for r in cases if start<=r['day']<str(today) and
                    (not r['opened'] or r['opened']>r['day'] or
                     (r['opened']>=start and r['opened'] not in closed_applications))]
        out['refund_application_gaps']={r['day'] for r in incomplete}
        out['pending_refund_orders'].update(r['sn'] for r in incomplete if r['sn'])
        # Inspect retained postings even outside the live profit window. An
        # absent charge is not proof of how much the platform or shop bore.
        from refund_links import receivable_refunds,successful_claims,accrual_cutoff
        out['receivable_as_of']=accrual_cutoff(observations,str(today),conflicts)
        out['settling_orders']=set()
        accrued=receivable_refunds(db,mid,cases,evidence,old['bills'],complete,out['payment_proof'],str(today),
                                    successful_claims(sales_db,mid),as_of=out['receivable_as_of'],live_claims=old['refunds'],
                                    live_cache=old,settling=out['settling_orders'])
        out['accrued_refunds']=accrued
        out['refund_without_receipt']={r['day'] for r in cases if r['ref'] not in accrued and r['sn'] and r['day'] in complete
                and r['sn'] not in receipts and not official.get(r['sn']) and not cached.get(r['sn'])}
        out['uncertain_refund_coupons']={r['day'] for r in cases if r['coupon']
                and r['sn'] not in out['principal_orders']}
        import import_conflicts
        rejected=import_conflicts.read(db,mid)
        out['rejected_refunds']=rejected['refunds']
        for orders in rejected['refunds'].values():
            out['pending_refund_orders'].update(orders)
        out['sale_conflicts']=rejected['orders']
        import order_bundles
        bundles=order_bundles.load(sales_db,mid) if sales_db is not None else {}
        parts=list(order_bundles.project(db.execute("select * from parts where mid=?",(mid,)),bundles))
        if bundles:
            # An actual-cost override must never revive a lost raw line or payment.
            verified_carts={r['sn'] for r in parts if 'bundle' in r.keys()}
            invalid=order_bundles.payment_mismatches(db,mid,bundles)
            invalid.update(order_bundles.quick_mismatches(bundles,old))
            for sn,b in bundles.items():
                if sn in invalid or sn not in verified_carts or b['day'] not in closed_orders:
                    out['sale_conflicts'].setdefault(b['day'],set()).add(sn)
        out['split_expenses']=set()
        if sales_db is not None:
            # Cost overrides and their previews are available for all retained
            # orders, including dates outside the dashboard's rolling window.
            # A deleted or moved part invalidates the stored row count. Retain
            # the original scope for detecting conflicts, never as coverage.
            recorded={d for d,t in db.execute("""select day,stamp from source_days
                where mid=? and source='orders' and stamp is not null""",(mid,))
                if d and d<str(today) and t[:10]>d}
            sales,disputed=reconcile_sales(sales_db,mid,((r['sn'],r) for r in parts),recorded)
            for d,orders in disputed.items():
                out['sale_conflicts'].setdefault(d,set()).update(orders)
            if any(b['kind']=='分账' for b in evidence):
                from settlement_evidence import split_expenses
                by_sn=defaultdict(list)
                for r in parts:by_sn[r['sn']].append(r)
                out['split_expenses']=split_expenses(evidence,by_sn,complete,
                    (closed_orders & sales.keys())-out['sale_conflicts'].keys())
        import refund_stages
        candidates={r['sn'] for r in cases if r['kind']=='未发货退款'}
        lines=defaultdict(list)
        for row in parts:
            if row['sn'] in candidates:lines[row['sn']].append(row)
        blocked={sn for group in out['sale_conflicts'].values() for sn in group}
        blocked.update(out['pending_refund_orders'])
        # Never substitute a prior export for a sale still present in the live cursor.
        blocked.update((candidates & old['sales'].keys()) - lines.keys())
        if candidates and sales_db is not None:
            from incremental_profit import confirmed_principal,refund_records
            # An additional or conflicting cached claim also invalidates the
            # single full-refund premise of the cost exemption.
            blocked.update(candidates-confirmed_principal(out,refund_records(out,sales_db)))
        stages=refund_stages.classify(db,mid,[r for r in cases if r['sn'] in candidates],lines,matched,
                                      conflicts=blocked,source_db=sales_db,archive_before=start if sales_db is not None else None)
        care_cases=list(db.execute("select * from cases where mid=? and status in ('退款成功','确认完成补寄')",(mid,)))
        disputes=disputed_refs(db,mid,care_cases,cache=old,sales_db=sales_db)
        import return_rules
        care=policy(care_cases,
                    parts,matched,reviews(folder,mid),complete,closed_orders,closed_applications,
                    stages=stages,disputed=disputes,prior=prior_unshipped(db,sales_db,mid,start,cases,parts),
                    prior_apps=prior_applications(db,sales_db,mid,start,cases,old),
                    **return_rules.defaults(folder,mid))
        out['care']=care
        if _care_only:
            return {case['sn']:(care['exempt'][case['sn']],case['day'],*matched[case['ref']][:2])
                    for case in cases if case['sn'] in care['exempt'] and case['ref'] in matched}
        out['unmatched_refunds']={r['day'] for r in cases if r['ref'] not in accrued and r['day'] in complete and r['sn'] not in out['principal_orders']}
        tallies=defaultdict(int)
        for row in parts:tallies[row['day'],row['sn']]+=1
        out['multi_days']={d for (d,sn),n in tallies.items() if n>1}
        return out
