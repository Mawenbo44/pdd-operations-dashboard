"""Work queues and evidence timestamps for the merchant dashboard."""
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3

from business_ledger import TZ,connect,CASH_COOLDOWN,BILL_EXPORT_INTERVAL,next_request


def guard_closed_profit(row,today):
    """Withhold a contradictory release on this date before building any totals."""
    if row['day']==today:return
    audit=row['accounting']
    state=audit.get('replay')
    verified=state=='verified'
    if (state in ('verified','beforeCost','incomplete','conflict') and row.get('profitConfirmed') is verified
            and audit.get('state')==('verified' if verified else 'blocked')
            and (not verified or (type(row.get('profit')) is int and not row.get('gaps')
                                   and not row.get('estimated') and not row.get('incomeEstimated')))
            and (state!='conflict' or row.get('profitPendingReason'))):return
    reason='经营利润与复算状态不符'
    audit.pop('reference',None)
    audit.update(state='blocked',replay='conflict')
    audit['stops'].append(dict(domain='profit',kind='conflict',reason=reason))
    row['gaps'].append(reason)
    row.update(profit=None,beforeCost=None,profitConfirmed=False,profitPendingReason='、'.join(row['gaps']))


def _calendar(days,first,today):
    from business_ledger import dates
    end = dt.date.fromisoformat(today)
    expected = dates(dt.date.fromisoformat(first), end)
    if not expected or sorted(d['day'] for d in days) != expected:
        raise ValueError('巡检日期缺失或重复，暂停展示该店汇总')
    return expected


def home_release(days,first,today):
    """Explicitly release closed days, even on first import and after a cost-only change."""
    from reconciliation_rules import home_issues
    expected=_calendar(days,first,today)
    index={row['day']:row for row in days}
    ready,blocked=[],{}
    for day in expected[:-1]:
        issues=home_issues(index[day])
        if issues:blocked[day]=issues
        else:ready.append(day)
    return dict(version=1,ready=ready,blocked=blocked)


def inspect_period(days, first, today):
    """Read back every date, including days with no orders. Causes can overlap."""
    expected=_calendar(days,first,today)
    end=dt.date.fromisoformat(today)
    causes = dict.fromkeys(('collect','platform','owner','conflict'),0)
    missing = dict.fromkeys(('trade','orders','refunds','debits','bills','ads','traffic'),0)
    counts = dict.fromkeys(('verified','beforeCost','incomplete','conflict'),0)
    for row in days:
        if row['day']==today:continue
        audit=row['accounting']
        state=audit['replay']
        confirmed = state=='verified'
        if state not in counts or row['profitConfirmed'] is not confirmed or (confirmed and type(row['profit']) is not int):
            raise ValueError('经营利润与复算状态不符')
        counts[state]+=1
        for key in missing:
            if row['available'].get(key) is not True:missing[key]+=1
        for kind in {s['kind'] for s in audit['stops']}:
            causes[kind]+=1
    return dict(first=first,through=str(end-dt.timedelta(days=1)),expected=len(expected)-1,
                verified=counts['verified'],beforeCost=counts['beforeCost'],incomplete=counts['incomplete'],
                replayConflicts=counts['conflict'],missing=missing,causes=causes)


def explain_sync(folder,mid,summary,sources,now):
    """Annotate the latest incomplete job from independent shop-scoped evidence."""
    sync=summary.get('sync',{})
    if sync.get('busy') or sync.get('ok') is not False or not sync.get('failed') or sync.get('waiting'):
        return
    if sync['failed']==['昨日交易与流量复查']:return
    notes=[]
    if summary.get('needsLogin'):
        notes.append('店铺授权需要检查，请在店铺管理中确认登录。')
    for key in ('refund_days','trade_days','refund_backfill','traffic','ad_report'):
        source=sources.get(key)
        if source and source['status']=='partial' and source['msg']:
            notes.append(source['msg'])
    missing_orders=sum(row.get('orderSource')=='交易日报' and (row.get('reportedOrders') or 0)>0
                       for row in summary['days'] if row['day']<summary['today'])
    if missing_orders:
        notes.append(f'{missing_orders} 天有成交但订单明细待核。支付金额和单数取自交易日报，实收、成本和利润暂不合计。')
    elif ('官方订单报表' in sync['failed'] and
          ('order_export' not in sources or sources['order_export']['status']!='ok')):
        notes.append('本次官方订单报表未完整导入，系统将在后续同步时补采。')
    split=sum(r.get('orderSource')=='支付与成交分列' for r in summary['days'])
    differences=[r['payment']['amountDelta'] for r in summary['days'] if r['day']<summary['today']
                 and (r.get('payment') or {}).get('orderDelta')==0 and not r['payment'].get('verified')
                 and r.get('accounting',{}).get('paymentBasis')!='settlement' and r['payment'].get('amountDelta')]
    if differences:
        total=sum(abs(v) for v in differences)
        notes.append(f'{len(differences)} 天支付笔数一致、金额不同，逐日绝对差额合计 ¥{total//100}.{total%100:02d}。系统将逐单复核，差额未入账。')
    if split:
        notes.append(f'{split} 天支付与成交单数不同。交易日报已分列，订单实收按成交日统计，利润待核。')
    export=sources.get('order_export')
    if export and export['status'] in ('error','read_timeout') and '官方订单报表' in sync['failed']:
        notes.append(export['msg'])
    bill=sources.get('bills')
    if bill and bill['status']=='denied':
        reason=next((str(code) for code in (403,401) if f'（{code}）' in bill['msg']),None)
        title='实时资金访问受限'+(f'（{reason}）' if reason else '')
        try:
            until=dt.datetime.fromisoformat(bill['stamp']).astimezone(TZ)+CASH_COOLDOWN
            title+=f'，{until:%m-%d %H:%M:%S} 后随下次同步复查' if until>now else '，下次同步复查'
        except (ValueError,TypeError):pass
        notes.append(title+'。')
    try:
        data=json.loads((Path(folder)/'health.json').read_text(encoding='utf8'))
        item=data.get('/mms-gateway/venus/api/goods/promotion/v3/list#新店铺',{})
        if str(item.get('last_error','')).startswith('frequency:'):
            until=dt.datetime.fromtimestamp(item['cooldown_until'],TZ)
            if until>now:
                notes.append(f'推广列表限频，{until:%m-%d %H:%M:%S} 后可快速更新。')
    except (OSError,AttributeError,TypeError,KeyError,ValueError,OverflowError):pass
    closed=[row for row in summary['days'] if row['day']<summary['today']]
    bills_covered=summary.get('coverage',{}).get('bills')
    if bill and bill['status']=='denied' and closed and type(bills_covered) is int and bills_covered==len(closed):
        notes.append('已结日资金账单已核齐。实时明细受限期间，今日余额不能代替今日流水。')
    if type(bills_covered) is int and 0<=bills_covered<len(closed):
        wait=''
        if 'export_request' in sources:
            try:
                until=next_request(sources['export_request']['stamp'],BILL_EXPORT_INTERVAL)
                if until>now and (Path(folder)/'collection.db').is_file():
                    from statement_sync import bill_wait,intervals,verified_days
                    with closing(connect(folder,True)) as db:
                        seen={d for d,t in verified_days(db,mid,'bills').items() if t[:10]>d}
                        missing={r['day'] for r in closed}-seen
                        if missing:until=bill_wait(db,mid,*next(intervals(missing)),now)
                if until and until>now:wait=f'，{until:%m-%d %H:%M:%S} 后可再次申请'
            except (KeyError,ValueError,TypeError,sqlite3.Error):pass
        notes.append(f'历史货款还缺 {len(closed)-bills_covered} 天，每批最多 30 天{wait}。')
    # The last job never changes retroactively. A later independent recovery
    # can, however, close the data gap without another full run.
    inspection=summary.get('inspection')
    if closed and inspection and inspection['expected']==len(closed):
        labels={'trade':'交易日报','orders':'成交明细','refunds':'退款记录','debits':'退款扣账',
                'bills':'资金账单','ads':'推广消耗','traffic':'店铺流量'}
        missing=inspection['missing']
        if missing.keys()==labels.keys():
            gaps=[f'{label}缺 {missing[key]} 天' for key,label in labels.items() if missing[key]]
            notes.append('当前账本'+('、'.join(gaps) if gaps else '七项资料已齐')+'。')
        counts=[f"已确认利润 {inspection['verified']} 天"]
        for key,text in [('beforeCost','仅核到扣商品成本前'),('incomplete','依据未齐'),('replayConflicts','明细复算不符')]:
            if inspection[key]:counts.append(f'{inspection[key]} 天{text}')
        notes.append('，'.join(counts)+'。')
    if not notes:return
    if closed:
        passed=sum(row.get('audit')=='核心核验通过' for row in closed)
        through=max(row['day'] for row in closed)
        total=len(closed)
        coverage=summary.get('coverage',{})
        fields=(('trade','交易日报'),('orders','订单报表'),('bills','资金账单'),
                ('refunds','售后记录'),('ad_report','推广消耗'),('traffic','店铺流量'))
        progress=[dict(label=label,days=coverage[k]) for k,label in fields
                  if type(coverage.get(k)) is int and 0<=coverage[k]<=total]
        if progress:
            sync['sourceProgress']=dict(through=through,total=total,passed=passed,rows=progress)
            complete='、'.join(x['label'] for x in progress if x['days']==total)
            missing=[f"{x['label']} {x['days']}/{total} 天" for x in progress if x['days']<total]
            if complete:missing.insert(0,f'{complete}已覆盖 {total} 天')
            notes.insert(0,f'截至 {through}，'+ '，'.join(missing)+'。')
        else:
            notes.insert(0,f"截至 {through}，{passed}/{total} 天通过核心核验。")
    live=next((d for d in summary['days'] if d['day']==summary['today']),None)
    if live:
        missing=[label for name,label in (('cash','资金流水'),('spend','推广消耗')) if live.get(name) is None]
        if missing:notes.append('今日'+'、'.join(missing)+'待核，不计作零。')
    sync.update(message='部分完成。'+''.join(notes),notices=notes)


def backlog(table,today):
    """Keep refunded orders visible without counting them as ordinary receivables."""
    rows=[]
    for r in table['rows']:
        if not r[0]:continue
        age=(dt.date.fromisoformat(today)-dt.date.fromisoformat(r[0])).days
        if age<0:continue
        group='15 天及以上' if age>=15 else '8 至 14 天' if age>=8 else '4 至 7 天' if age>=4 else '0 至 3 天'
        refund=r[9] is not None
        incomplete=(r[11] or '').startswith('回款凭据待核')
        outstanding=None if refund or incomplete or type(r[2]) is not int else max(0,r[2]-(r[3] or 0))
        note=r[11]+'，部分退款满 15 天' if refund and age>=15 else r[11]
        rows.append([r[0],r[1],age,'单列退款' if refund else group,r[6] or r[5],r[2],r[3],outstanding,r[9],r[10],r[7],r[8],note])
    rows.sort(key=lambda r:(-r[2],r[1]))
    ordinary=[r for r in rows if r[8] is None]
    partial=[r for r in rows if r[8] is not None]
    amount=sum(r[7] for r in ordinary) if all(type(r[7]) is int for r in ordinary) else None
    summary=dict(orders=len(ordinary),income=amount,partial=len(partial),
                 partialOlder=sum(r[2]>=15 for r in partial),partialLongest=max((r[2] for r in partial),default=0),
                 partialUnverified=sum(r[9] is None for r in partial),
                 older=sum(r[2]>=15 for r in ordinary),longest=max((r[2] for r in ordinary),default=0))
    return summary,dict(fields='成交日 订单号 已过天数 账龄分组 最新订单状态 实收报表¥ 已见回款¥ 待核差额¥ 已退款¥ 退款后参考额¥ 最近复查时间 金额复核 资金核验'.split(),rows=rows)


def source_health(folder,mid,summary,now=None,*,adjustments=(),unpublished=()):
    from detail_store import observed_stamp,report_released
    from business_ledger import promotions
    now=now or dt.datetime.now(TZ)
    as_of=now.isoformat(timespec='seconds')
    stamps=dict(summary['stamps'])
    with closing(connect(folder,True)) as db:
        sources={r['source']:r for r in db.execute('select * from source_state where mid=?',(mid,))}
        if db.execute("select 1 from sqlite_master where name='traffic'").fetchone():
            excluded=set(adjustments)
            db.create_function('released',2,lambda day,ts:report_released(day,ts,as_of=as_of))
            current=[r for r in db.execute("""select gid,min(day),max(day),count(*),
                sum(case when uv>=0 and pv>=uv and released(day,stamp) then 1 else 0 end)
                from traffic where mid=? and gid<>'' and day>=? and day<? group by gid""",
                (mid,summary['first'],summary['today'])) if str(r[0]) not in excluded]
            summary['productTraffic']=dict(first=min((r[1] for r in current),default=None),
                through=max((r[2] for r in current),default=None),goods=len(current),adjustments=len(excluded),
                unpublished=len(unpublished),
                lines=sum(r[3] for r in current),published=sum(r[4] for r in current),
                waiting=bool('product_traffic' in sources and sources['product_traffic']['status']=='waiting'))
            state=sources.get('product_traffic')
            if state and state['status']=='ok' and db.execute(
                    "select 1 from sqlite_master where name='product_checks'").fetchone():
                # A newer listing or a changed order invalidates yesterday's off-sale exception.
                from traffic import blank_checks
                blank=set(blank_checks(db,mid,summary['today'],as_of))
                stale=blank-excluded-set(unpublished)
                if stale:
                    from traffic import catalog
                    if stale.intersection(catalog(folder,mid)):summary['productTraffic']['waiting']=True
        from traffic import verified_shop_flow
        observed=verified_shop_flow(db,mid,summary['first'],summary['today'])
        stamps['traffic']=max((s for _,s in observed.values()),default=None)
        pending_ads=db.execute("""select count(*) from source_days where mid=? and source='ad_performance'
            and day>=? and day<? and status!='complete'""",(mid,summary['first'],summary['today'])).fetchone()[0]
        if db.execute("select 1 from sqlite_master where name='promotion_report'").fetchone():
            accepted=promotions(db,mid,as_of=as_of)
            stamps['ad_report']=max((observed_stamp(ts) for d,ts in db.execute(
                'select day,checked from promotion_report where mid=?',(mid,)) if d in accepted),default=None)
    with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        stamps['trade']=max((observed_stamp(ts) for d,ts in db.execute("""select day,updated_at from detail_coverage
            where mall_id=? and kind='daily' and status in ('partial','complete')""",(mid,))
            if report_released(d,ts,as_of=as_of)),default=None)
    summary['stamps']=stamps
    days=[x for x in summary['days'] if x['day']<summary['today']]
    expected=len(days)
    coverage=summary['coverage']
    coverage['ad_report']=sum(x['adReport'] is not None for x in days)
    coverage['profit']=sum(x.get('profitConfirmed') is True and type(x.get('profit')) is int for x in days)
    summary['onlineDenied']='bills' in sources and sources['bills']['status']=='denied'
    summary['needsLogin']='login' in sources and sources['login']['status']!='ok'
    rows=[]
    for k,title in [('orders','订单报表'),('refunds','售后记录'),('bills','历史资金账单'),('trade','交易日报'),
                    ('traffic','店铺流量'),('ad_account','推广账户'),('ad_report','推广消耗'),
                    ('ad_performance','推广效果'),('ad_products','推广商品'),('profit','经营利润')]:
        n=coverage.get(k,0)
        state='已覆盖' if n==expected else '需核对'
        if k=='profit':state='已核算' if n==expected else '待核算'
        elif n==expected-1 and days:
            yesterday=max(days,key=lambda x:x['day'])
            metric={'orders':'orders','refunds':'refund','bills':'cash','trade':'gmv','traffic':'uv',
                    'ad_account':'adAccount','ad_report':'adReport','ad_performance':'adNet','ad_products':'adAssigned'}[k]
            if yesterday.get(metric) is None:
                if now.hour<5:state='等待 05:00 同步'
                elif k=='ad_account' and now.hour*60+now.minute<695:state='等待 11:35 复核'
        if k=='ad_performance' and pending_ads:
            state=f'{pending_ads} 天效果待补，保留已核记录'
        stamp=(stamps.get(k) or '')[:19].replace('T',' ') or None
        rows.append([title,n,expected,n/expected if expected else None,stamp,state])
    for k,title in [('bills','实时资金明细'),('fund_view','资金概览'),('receivables','待收款复查'),
                    ('product_traffic','商品流量'),('login','店铺授权')]:
        source=sources.get(k)
        result='待采集'
        if source:
            result='正常' if source['status']=='ok' else '需核对'
            if source['status']=='denied':result='实时权限受限，历史使用官方账单'
            if k=='product_traffic':
                if source['status']=='waiting' or summary.get('productTraffic',{}).get('waiting'):
                    through=summary.get('productTraffic',{}).get('through')
                    result=('记录至 '+through+'，' if through else '')+'昨日部分指标待补'
                    show_waiting(summary)
                elif source['status']=='ok':result='已取近期明细，空值保留'
                if unpublished:result+=f'，{len(unpublished)} 个已下架商品昨日未披露'
        rows.append([title,None,None,None,source['stamp'][:19].replace('T',' ') if source else None,result])
    inspection=summary.get('inspection')
    if inspection:
        n=inspection['verified']
        text='逐项相符' if n==expected else '已核算 '+str(n)+' 天'
        if inspection['beforeCost']:text+=f"，另有 {inspection['beforeCost']} 天仅核到扣商品成本前"
        if inspection['incomplete']:text+=f"，{inspection['incomplete']} 天凭据未齐"
        if inspection['replayConflicts']:text+=f"，{inspection['replayConflicts']} 天复算不符"
        rows.append(['利润明细复算',n,expected,n/expected if expected else None,None,text])
    for name,label in [('refund_days','售后申请日补采'),('trade_days','历史交易日报补采'),
                       ('refund_backfill','跨期售后补采'),('traffic','店铺流量补采'),('ad_report','推广报表补采')]:
        source=sources.get(name)
        if source and source['status']!='ok':
            rows.append([label,None,None,None,source['stamp'][:19].replace('T',' '),source['msg']])
    window=sources.get('order_window')
    discounts=sources.get('order_discounts')
    pending=[n for r in days if type(n:=(r.get('payment') or {}).get('discountPending')) is int and n>0]
    if discounts or pending:
        remaining=sum(pending)
        summary['discountProgress']=dict(days=len(pending),remaining=remaining)
        seen=discounts['stamp'][:19].replace('T',' ') if discounts else None
        note=f'{len(pending)} 天共 {remaining} 笔优惠待补采' if pending else '当前无待补采优惠'
        rows.append(['订单优惠来源',None,None,None,seen,note])
    export=sources.get('order_export')
    if export and export['status'] in ('error','read_timeout'):
        rows.append(['官方订单导出',None,None,None,export['stamp'][:19].replace('T',' '),export['msg']])
        msg=export['msg']
        if export['status']=='read_timeout' or '超时' in msg and ('查询' in msg or '列表' in msg or '全部订单' in msg):
            summary['orderExportIssue']='全店订单查询超时。'
        elif '登录' in msg or '限频' in msg or '平台验证' in msg:
            summary['orderExportIssue']='平台需要验证登录或暂时限制访问。'
        elif '回读' in msg:
            summary['orderExportIssue']='已下载订单，导入后的逐日检查未通过。'
        else:
            summary['orderExportIssue']='官方订单报表未完整导入。'
    for source,label in (('archive_sku','历史订单规格'),('archive_fulfilment','历史订单履约')):
        history=sources.get(source)
        if history and history['status'] in ('waiting','error'):
            rows.append([label,None,None,None,history['stamp'][:19].replace('T',' '),history['msg']])
    if window and window['status']!='ok':
        rows.append(['滚动订单导出',None,None,None,window['stamp'][:19].replace('T',' '),
                     '需核对' if window['status']=='error' else '沿用已核记录'])
        summary['orderWindow']=window['msg']
    explain_sync(folder,mid,summary,sources,now)
    return dict(fields='来源 已覆盖天数 应覆盖天数 完整率% 最近记录时间 核验状态'.split(),rows=rows)


def show_waiting(summary):
    sync=summary.get('sync',{})
    if (not sync.get('busy') and sync.get('failed')==['昨日交易与流量复查']
            and all(summary['coverage'].get(k)==len(summary['days'])-1 for k in ('traffic','trade'))):
        sync['waiting']=True
        sync['message']='交易日报、店铺流量已核。昨日部分商品流量或支付件数待补，等待后续复查。'


def quiet_ad_days(days,today):
    week=str(dt.date.fromisoformat(today)-dt.timedelta(days=7))
    recently=[]
    for d in days:
        d['spentWithoutNet']=bool(d['day']<today and d.get('adStatus') in ('金额相符','部分费用未分商品')
            and (d.get('spend') or 0)>0 and d.get('adAccount')==d['spend']==d.get('adReport')
            and d.get('adNet')==0)
        if d['spentWithoutNet'] and d['day']>=week:recently.append(d)
    return recently


def signals(summary,tables,*,offsets=None):
    from refund_links import verified_offset,OPEN_DEBIT_NOTE
    items=[]
    def add(title,why,page,tab,query='',severity='warn'):
        items.append(dict(title=title,why=why,page=page,tab=tab,query=query,severity=severity))
    conflicts=summary.get('inspection',{}).get('replayConflicts')
    if conflicts:
        add(f'{conflicts} 天利润明细复算不符','相关日期已暂停计入利润。系统将随数据更新重新核验。',
            'health','reconciliation','明细复算',severity='loss')
    if summary.get('needsLogin'):
        add('店铺授权需要更新','请管理员在店铺管理重新登录','tasks','history',severity='loss')
    if summary.get('orderWindow'):
        add('订单报表按日核对',summary['orderWindow'],'health','sources','滚动订单',severity='neutral')
    unresolved=[]
    open_debits=0
    for x in tables['returns']['rows']:
        if x[10]!='退款成功' or x[6] is not None or verified_offset(x,offsets):continue
        if len(x)>16 and x[16] and x[16]==summary.get('today') and x[14]==OPEN_DEBIT_NOTE:
            open_debits+=1
        else:unresolved.append(x)
    if unresolved:
        add(f'{len(unresolved)} 笔退款缺少扣账凭证','系统将随同步复查本金和退券，未核实部分不计入已确认利润','returns','exceptions',
            unresolved[0][2] if len(unresolved)==1 else '',severity='loss')
    if open_debits:
        add(f'{open_debits} 笔退款已见扣账，待日终','系统将在账单结清后复核','returns','returns',
            OPEN_DEBIT_NOTE,severity='neutral')
    unknown=[x for x in tables['cash']['rows'] if x[3].startswith(('服务消费','未分类'))]
    if unknown:
        add(f'{len(unknown)} 笔资金用途待核','核对平台业务描述，未计入确定利润','funds','cash',unknown[0][3] if len(unknown)==1 else '')
    old=summary['unposted']
    if old['older']:
        add(str(old['older'])+' 单满 15 天仍需核对回款',f"最长 {old['longest']} 天，按成交日期计算",'funds','aging','15 天及以上')
    if old.get('partialOlder'):
        add(f"{old['partialOlder']} 笔部分退款订单满 15 天仍需核对回款",
            f"最长 {old['partialLongest']} 天，单独核对退款扣账和分笔回款",'funds','aging','部分退款满 15 天')
    if summary['carePending']:
        system=sum(('待核' in r[9] or '重新核对' in r[9]) and
                   (r[3] not in ('退货待核','补寄') or '冲突' in r[9])
                   for r in tables.get('care',{}).get('rows',()))
        owner=summary['carePending']-system
        reships=sum(r[3]=='补寄' and r[9]=='补寄日期与额外成本待核' for r in tables.get('care',{}).get('rows',()))
        if owner>0:
            tip='登记补寄日期和实际新增的商品、包装与运费' if owner==reships else '补充退货回收价值、额外费用或补寄开销'
            add(f'{owner} 笔售后成本待确认',tip,'returns','care','待核')
        if system:add(f'{system} 笔售后等待平台凭据','系统将复查发货、退款与实际扣回记录','returns','care','待核',severity='neutral')
    if summary['missingSku']:
        add(str(summary['missingSku'])+' 条售后未关联 SKU','仅凭商品名或相近金额不自动分配','returns','returns','待核')
    mismatches=[x for x in summary['days'] if x['adDelta'] not in (None,0)]
    if mismatches:add(str(len(mismatches))+' 天推广花费有差异','核对分天报表与账户流水','ads','ads','差异',severity='loss')
    if summary['balance'] and summary['balance'][6]=='限制中':
        add('平台显示资金限制','可查看平台列明的原因与限制金额','funds','limits',severity='neutral')
    gaps=[x[0] for x in tables.get('sources',{}).get('rows',[]) if x[-1]=='需核对' and x[0]!='店铺授权']
    if gaps and not summary.get('sync',{}).get('busy'):
        add(f'{len(gaps)} 项数据来源待检查','、'.join(gaps[:4]),'health','sources','需核对')
    if summary.get('today'):
        recent=quiet_ad_days(summary['days'],summary['today'])
        if recent:
            spend=sum(r['spend'] for r in recent)
            add(f'近 7 天有 {len(recent)} 天推广净成交为零',f'这些日期共消耗 ¥{spend/100:.2f}，已核推广账户','compare','quietAds',severity='neutral')
            end=dt.date.fromisoformat(summary['today'])
            items[-1].update(lo=str(end-dt.timedelta(days=7)),hi=str(end-dt.timedelta(days=1)))
    return items
