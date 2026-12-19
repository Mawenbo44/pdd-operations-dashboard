"""Read-only evidence tables. All amounts use integer cents, all days use China time."""
import datetime as dt
import json
import sqlite3
from collections import Counter,defaultdict
from contextlib import closing
from business_ledger import TZ,connect,ad_days,verified_days,dates,reconcile_sales,SALE_CONFLICT
from profit_calc import count,yuan
from cash_rules import classify
from detail_store import verified_promotion_days,report_released
from refund_links import reconcile as refund_links,order_vouchers
from payment_reconciliation import accounting_matches as payment_matches,read_checked
from source_identity import matches_mall


AD_REVIEW_PENDING='推广账户已采，待 11:35 复核'


def awaiting_ad_review(day,stamp,now):
    """Only describe the scheduled follow-up while a next-day snapshot is current."""
    if day!=str(now.date()-dt.timedelta(days=1)) or now.time()>=dt.time(11,35):return False
    captured=dt.datetime.fromisoformat(stamp)
    return (captured.tzinfo is not None and captured<=now
            and captured.astimezone(TZ).date()==now.date())


def coverage(db,mid,*,as_of=None):
    return {source:verified_days(db,mid,source,as_of=as_of) for source in ('bills','orders','refunds','ad_account')}


def sale_totals(db,mid,parts,closed,*,conflicts=None):
    """Match order evidence to the sales ledger independently of the payment date."""
    rows=((sn,r) for sn,lines in parts.items() for r in lines)
    totals,disputed=reconcile_sales(db,mid,rows,closed,attached=True)
    if conflicts is not None:
        for d,orders in disputed.items():conflicts.setdefault(d,set()).update(orders)
    return totals


def payment_units(db,mid,parts,payments,sale_totals,days):
    """Return whole payment-day product counts, never a subtotal of mapped orders."""
    from profit_import import NO_DEAL_REFUND
    if not days:return {}
    coverage={d:(n,m) for d,n,m in db.execute(
        'select day,paid_n,deal_n from payment_days where mid=?',(mid,))}
    # Require the same unique order, product, units and amounts in both order
    # imports. The payment export contains timestamps, not product quantities.
    sales={}
    for r in db.execute('select sn,day,goods_id,sku,qty,income,status from mainshop.p_sale where mid=?',(mid,)):
        sn=r['sn']
        sales[sn]=r if sn not in sales else None
    totals=defaultdict(Counter)
    units=defaultdict(Counter)
    invalid=set()
    for row in db.execute('select * from payment_orders where mid=?',(mid,)):
        pay=(row['paid_at'] or '')[:10]
        deal=(row['deal_at'] or '')[:10] or None
        if pay not in days and deal not in days:continue
        sn=row['sn']
        lines=parts.get(sn,())
        entry=lines[0] if len(lines)==1 else None
        sale=sales.get(sn)
        if (not sn or not pay or not entry or not sale
                or entry['day']!=deal or sale['day']!=deal
                or (not (entry['gid'] or '').strip() and 'bundle' not in entry.keys()) or entry['gid']!=sale['goods_id']
                or (entry['sku'] or '')!=(sale['sku'] or '')
                or type(entry['qty']) is not int or entry['qty']<=0 or entry['qty']!=sale['qty']
                or any(type(row[k]) is not int or row[k]<0 for k in ('buyer','platform'))
                or (entry['paid'],entry['platform'])!=(row['buyer'],row['platform'])
                or not entry['received']==sale['income']==row['income']
                or (deal and (deal not in sale_totals or row['paid_at']>row['deal_at']))
                or (not deal and not row['status']==entry['status']==sale['status']==NO_DEAL_REFUND)):
            invalid.update((pay,deal))
            continue
        if pay in days:
            if 'bundle' in entry.keys():
                for item in entry['bundle']:units[pay][item['goods_id']]+=item['qty']
            else:
                units[pay][entry['gid']]+=entry['qty']
            totals[pay]['paidOrders']+=1
            totals[pay]['paidAmount']+=row['buyer']+row['platform']
            totals[pay]['noDealRefunds' if not deal else 'sameDay' if pay==deal else 'laterDeals']+=1
        if deal in days:
            totals[deal]['dealOrders']+=1
            totals[deal]['dealIncome']+=row['income']
            if pay!=deal:totals[deal]['priorPaid']+=1
    # payment_orders is unique by shop/order. Each deal must be a member of
    # the reconciled sales set, so matching its size proves full membership.
    keys=('paidOrders','paidAmount','dealOrders','dealIncome','sameDay','laterDeals','priorPaid','noDealRefunds')
    return {d:units[d] for d in days-invalid
            if coverage.get(d)==(totals[d]['paidOrders'],totals[d]['dealOrders'])
            and sale_totals[d]==(totals[d]['dealOrders'],totals[d]['dealIncome'])
            and all(totals[d][k]==payments[d].get(k) for k in keys)}


def split_refund(case,ledger,unique,verified):
    """Separate a merchant debit only with unambiguous evidence; discounts are not platform liabilities."""
    if case['status']!='退款成功':return None,None,'未完成退款'
    if not verified:return None,None,'资金未齐'
    if not unique:return None,None,'同日多售后待核'
    principal=[-a for cat,a in ledger if cat=='订单退款']
    coupon=[-a for cat,a in ledger if cat=='退款退券']
    if len(principal)!=1 or len(coupon)>1 or min(principal+coupon)<=0:
        return None,None,'无唯一同日退款扣账'
    p=principal[0];v=sum(coupon)
    if case['amount'] not in (p,p+v):return None,None,'售后与扣账不同'
    return p,v,('退款已含退券' if v and p+v==case['amount'] else '同日扣账匹配')


def report(folder,mid,label,*,refund_facts=False,on_evidence=None):
    with closing(connect(folder,True)) as db:
        db.execute('attach database ? as mainshop',((folder/'pdd.db').resolve().as_uri()+'?mode=ro',))
        db.execute('begin')
        if {r[0] for r in db.execute('select distinct mall_id from detail_daily where mall_id>0')}!={mid}:
            raise ValueError('店铺身份不符')
        with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as source:
            import service_expenses
            from incremental_profit import read_cache
            cache=read_cache(folder,mid)
            return build(db,mid,label,verified_promotion_days(source,mid),service_expenses.decisions(folder,mid),
                         read_checked(folder,mid,db,cache),refund_facts=refund_facts,
                         on_evidence=on_evidence,live_cache=cache,
                         cached_bills=(cache or {}).get('bills',{}),cached_refunds=(cache or {}).get('refunds',{}))


def build(db,mid,label,official,choices=None,payments=None,*,refund_facts=False,cached_bills=None,cached_refunds=None,on_evidence=None,live_cache=None):
    import service_expenses as services
    from business_ledger import is_shipping_compensation
    from receivable_check import OPEN_PAID,OPEN_RETURN,OPEN_PARTIAL,delivery_progress
    from receivable_check import refund_totals,review_due,receipt_evidence,missing_success,UNVERIFIED
    choices=choices or {}
    service_reviews={}
    now=dt.datetime.now(TZ)
    today=now.date()
    awaiting=str(today-dt.timedelta(days=1)) if now.hour<3 else None
    start=today-dt.timedelta(days=89)
    span=dates(start,today)
    lo,hi=span[0],span[-1]
    def query(sql):
        return db.execute(sql,(mid,))
    def rows(table):
        return query('select * from '+table+' where mid=?')
    def recent(table,field):
        # Only for display rows previously discarded before lo. The order,
        # claim and bill evidence below deliberately retains the prior history.
        return db.execute(f'select * from {table} where mid=? and {field}>=?',(mid,lo))
    result=dict(shop=label,first=lo,last=hi,tables={},warnings=[],paymentProof={})
    def table(key,title,fields):
        result['tables'][key]=dict(title=title,fields=fields.split(),rows=[])
        return result['tables'][key]['rows']
    daily=table('daily','逐日核验','日期 核验结果 订单行数 退款单数 资金笔数 推广账户支出¥ 推广报表¥ 支出差额¥ 店铺UV 店铺PV 资金依据 日报依据')
    cash=table('cash','资金流水','入账日期 时间 订单号 分类 金额¥ 原始类型 业务项目 业务描述 对账编号 核验 原扣款候选编号')
    balance=table('balance','资金概览','采集日期 采集时间 货款余额¥ 可用余额¥ 店铺保证金¥ 活动保证金¥ 资金限制')
    limits=table('limits','资金限制','采集日期 采集时间 限制原因 限制金额¥ 核验')
    deposits=table('deposits','保证金变动','日期 入账时间 保证金类型 账务类型 金额¥')
    moves=table('moves','提现与划转','入账日 时间 账务类型 金额¥ 业务描述 对账编号')
    pending=table('pending','待核回款','成交日 订单号 订单报表实收¥ 已见回款¥ 部分回款差额¥ 订单状态 最新状态 复查时间 成交金额复核 退款成功金额¥ 扣退款后参考额¥ 资金核验')
    exceptions=table('exceptions','退款复核','退款完成日 订单号 售后编号 售后金额¥ 已核商家扣账¥ 当日待结扣账¥ 扣账日 扣账编号 说明')
    ordercoupons=table('ordercoupons','按订单核实的退券','退券入账日 订单号 退券扣账¥ 扣账编号 核验')
    evidence=table('evidence','日报补核','日期 明细核验 成交额¥ 成交单数 成交买家数 转化率 成功退款¥ 退款单数 访客数 原始成交额¥ 原始成交单数 原始买家数 原始转化率 原始退款额¥ 原始退款单数')
    orders=table('orders','订单与结算','成交日 订单号 商品ID SKU 件数 商品总价¥ 用户实付¥ 平台优惠¥ 商家实收¥ 订单状态 结算核对')
    receipts=table('receipts','分笔回款','入账日 订单号 成交日 项目 金额¥ 对账编号 本单累计回款¥ 官方实收¥ 差额¥ 核验')
    returns=table('returns','退款与售后','归档日 售后编号 订单号 SKU 商品件数 售后金额¥ 商家退款扣账¥ 退券扣账¥ 平台承担¥ 类型 状态 售后原因 同单售后数 部分退款 核验 申请日 完成日 售后退券原值¥ SKU依据 实际扣账日 扣账对账编号 候选SKU 候选依据')
    ads=table('ads','推广核验','日期 账户总消耗¥ 现金实际消耗¥ 返款退款及冲正净额¥ 分天报表¥ 账户减报表¥ 核验 商品列表汇总¥ 账户减列表¥')
    adjustments=table('adjustments','推广返款','日期 时间 类别 资金类型 金额¥ 摘要')
    trade=table('trade','交易与流量','日期 支付金额¥ 支付单数 支付买家数 转化率原值 日报成功退款¥ 日报退款单数 店铺UV 店铺PV 售后成功金额¥ 退款订单数 已核商家扣账¥ 待核退款笔数 明细核验')
    products=table('products','商品汇总','日期 商品ID 销售件数 退款涉及件数 售后金额¥ 核验')
    goods=table('goods','SKU 汇总','日期 商品ID SKU 销售件数 退款涉及件数 售后金额¥ 核验')
    traffic=table('traffic','商品流量','日期 商品ID 商品UV 商品PV 平台支付件数 订单成交件数 差异 订单支付件数 支付日差异 核验')
    changes=table('changes','订单变化','发现日期 订单号 之前状态 最新状态')
    tables={x[0] for x in db.execute("select name from sqlite_master where type='table'")}
    if 'fund_view' in tables:
        for r in recent('fund_view','checked'):
            balance.append([r['checked'][:10],r['checked'][11:19],r['total'],r['available'],r['store_deposit'],r['activity_deposit'],'限制中' if r['limited'] else '未显示限制'])
        for r in recent('fund_limits','checked'):
            limits.append([r['checked'][:10],r['checked'][11:19],r['reason'],r['amount'],'金额见平台说明' if r['amount'] is None else '平台明示金额'])
        for r in recent('deposit_rows','happened'):
            deposits.append([r['happened'][:10],r['happened'][11:],r['account'],r['kind'],r['amount']])
    from cash_review import restriction_changes,subsidies
    empty={(r['checked'][:10],r['checked'][11:19]) for r in rows('fund_limit_checks')
           if r['rows_seen']==0} if 'fund_limit_checks' in tables else set()
    result['tables']['fundchanges']=dict(title='限制变化',**restriction_changes(balance,limits,empty))
    from business_ledger import promotions,promotion_holds
    as_of=now.isoformat(timespec='seconds')
    reports=promotions(db,mid,as_of=as_of) if 'promotion_report' in tables else {}
    ad_holds=promotion_holds(db,mid,reports) if 'promotion_report' in tables else {}
    exported=set()
    if 'verified_files' in tables:
        for r in rows('verified_files'):
            if r['kind']=='bills':
                exported.update(dates(dt.date.fromisoformat(r['lo']),dt.date.fromisoformat(r['hi'])))
    from trade_proof import derive
    proof=derive(db,db,mid)
    checked={r['sn']:r for r in rows('order_recheck')} if 'order_recheck' in tables else {}
    from business_ledger import bill_conflicts
    all_bills=list(rows('bills'))
    scopes=coverage(db,mid,as_of=as_of)
    conflicts_in_bills=bill_conflicts(all_bills,cached_bills or {},
        {d for d,t in scopes['bills'].items() if d<hi and t[:10]>d})
    for d in conflicts_in_bills:
        scopes['bills'].pop(d,None)
    def complete(k,d):
        return d in scopes[k] and scopes[k][d][:10]>d
    sources={r['source']:r for r in rows('source_state')}
    result['warnings']=[r['msg'] for r in sources.values() if r['status']!='ok']
    result['stamps']={s:max(v.values(),default=None) for s,v in scopes.items()}
    result['coverage']={s:sum(complete(s,d) for d in span) for s in scopes}
    account=ad_days(db,mid,as_of=as_of)
    result['coverage']['ad_account']=sum(bool(account.get(d,{}).get('settled')) for d in span)
    product_spend=Counter()
    for d,v in query('select date,spend_yuan from detail_promotion where mall_id=?'):
        if d in official and yuan(v) is not None:product_spend[d]+=yuan(v)
    for r in recent('ad_flow','day'):
        if r['category'] in ('推广消耗','充值','红包发放'):continue
        adjustments.append([r['day'],r['happened'][11:],r['category'],r['fund'],r['amount'],r['summary']])
    parts=defaultdict(list)
    missing=defaultdict(list)
    from traffic import adjustment_products
    adjustments_only=adjustment_products(db,mid)
    result['adjustmentProducts']=sorted(adjustments_only)
    order_count=Counter();order_lines=Counter();q=Counter();saleqty=Counter()
    for r in rows('parts'):
        parts[r['sn']].append(r)
        d=r['day']
        if d and lo<=d<=hi:
            for counter,key in ((q,(d,r['gid'],r['sku'])),(saleqty,(d,r['gid']))):
                if type(r['qty']) is not int or r['qty']<=0:
                    counter[key]=None
                    missing[d].append('订单件数待核')
                elif counter[key] is not None:counter[key]+=r['qty']
            order_lines[d]+=1
    import order_bundles
    # Unit counts above use the actual lines. The following money, refund,
    # order-count and settlement checks each need just one verified order.
    carts=order_bundles.load(db,mid,'mainshop')
    order_bundles.collapse(parts,carts)
    refunds=defaultdict(list)
    by_sn=defaultdict(list)
    broken_receipts=set()
    bill_count=Counter()
    shares=set()
    if any(b['kind']=='分账' for b in all_bills):
        from settlement_evidence import split_expenses
        from import_conflicts import read
        sale_dates={d for d in scopes['orders'] if d<hi and complete('orders',d)}
        accepted=sale_totals(db,mid,parts,sale_dates).keys()-read(db,mid)['orders'].keys()
        shares=split_expenses(all_bills,parts,{d for d in scopes['bills'] if d<hi and complete('bills',d)},accepted)
    # Reuse the shop's ledger already needed for cross-day refund matching.
    # Only retain older receipts for orders relevant to the visible window.
    visible={b['sn'] for b in all_bills if lo<=b['day']<=hi and b['sn']
             and b['kind'] in ('交易收入','优惠券结算')}
    for r in all_bills:
        d,sn=r['day'],r['sn']
        if d>hi:continue
        if d<lo and sn not in visible and not (parts.get(sn) and (parts[sn][0]['day'] or '')>=lo):continue
        rule=classify(sn,r['amount'],r['kind'],r['detail'],r['description'],split_verified=r['bid'] in shares)
        cat=rule.label
        if sn and rule.leg=='unknown' and r['kind'] in ('交易收入','优惠券结算'):
            broken_receipts.add(sn)
        if sn and cat in ('订单回款','优惠券补贴'):
            by_sn[sn].append((d,cat,r['amount'],r['bid'],r['description']))
        if d<lo:continue
        bill_count[d]+=1
        if rule.code=='service_review':
            values=[r[k] for k in ('day','sn','amount','kind','detail','description')]
            if services.eligible(values):
                bid=r['bid']
                choice=choices.get(bid,{})
                purpose=services.match(choices,mid,bid,values)
                if purpose:
                    rule=classify(*values[1:],service=purpose)
                    cat=rule.label
                service_reviews[bid]=dict(signature=services.fingerprint(mid,bid,values),
                    revision=choice.get('revision',0),purpose=purpose,memo=choice.get('memo') if purpose else None)
        if rule.leg=='unknown':missing[d].append('资金未分类')
        when=json.loads(r['meta']).get('createdAt')
        t=dt.datetime.fromtimestamp(when/1000 if when>10**12 else when,TZ).strftime('%H:%M:%S') if when else None
        if cat=='非经营划转':
            moves.append([d,t,r['kind'],r['amount'],r['description'],r['bid']])
            continue
        note=rule.issue or ('来源缺订单号' if not sn else '可关联' if sn in parts else '订单不在当前报表')
        cash.append([d,t,sn or None,cat,r['amount'],r['kind'],r['detail'],r['description'],r['bid'],note])
    debits=defaultdict(list)
    for entry in cash:
        if entry[2] and entry[4]<0 and entry[5]=='扣款':
            debits[entry[2],-entry[4]].append(entry)
    candidate_count=Counter()
    for entry in cash:
        linked=None
        if entry[3]=='申诉补回':
            candidates=[x for x in debits[entry[2],entry[4]] if (x[0],x[1] or '')<=(entry[0],entry[1] or '')]
            if len(candidates)==1:
                linked=candidates[0][8]
                candidate_count[linked]+=1
                entry[9]='同单等额扣款，关联待确认'
            else:entry[9]='未唯一对应原扣款'
        entry.append(linked)
    result['tables']['cash']['serviceReviews']=service_reviews
    cases=list(rows('cases'))
    settled={d for d in scopes['bills'] if complete('bills',d)}
    from refund_links import receivable_refunds,successful_claims,ACCRUAL_NOTE,accrual_cutoff
    claims=successful_claims(db,mid,attached=True)
    aftersale_orders={r['sn'] for r in cases} | {claim[0] for claim in claims.values()}
    result['receivableAsOf']=accrual_cutoff(scopes['bills'],hi,conflicts_in_bills)
    from refund_links import SETTLING_NOTE
    settling=set()
    accrued=receivable_refunds(db,mid,cases,all_bills,cached_bills,settled,payments,hi,claims,
                               as_of=result['receivableAsOf'],live_claims=cached_refunds,
                               live_cache=live_cache,settling=settling)
    result['receivableRefunds']=defaultdict(dict)
    reductions_by_order=Counter()
    for ref,(sn,day,amount) in accrued.items():
        reductions_by_order[sn]+=amount
        result['receivableRefunds'][day][ref]=(sn,amount)
    links=refund_links(cases,all_bills,settled)
    from refund_links import posting_dates
    result['refundTiming']=posting_dates(cases,all_bills,links,settled)
    order_only=order_vouchers(cases,all_bills,links,settled)
    refunded_sn,charged_sn,unresolved=refund_totals(cases,links,order_only)
    success_count=Counter()
    unverified_openings=set()
    assigned={}
    order_bids=set()
    for sn,vouchers in order_only.items():
        for b in vouchers:
            order_bids.add(b['bid'])
            if lo<=b['day']<=hi:
                ordercoupons.append([b['day'],sn,-b['amount'],b['bid'],'同单退券待分配'])
    for item in cases:
        if item['day'] and item['status']=='退款成功':
            sn=item['sn']
            success_count[sn]+=1
            if (not item['opened'] or item['opened']>item['day'] or
                    (lo<=item['opened']<hi and not complete('refunds',item['opened']))):
                unverified_openings.add(item['day'])
            bill_ids=links[item['ref']][4]
            if bill_ids:
                for bid in bill_ids.split(' / '):assigned[bid]=item['ref']
    principal=defaultdict(list)
    unknown_postings=set()
    unknown_orders=set()
    for b in all_bills:
        if is_shipping_compensation(b):continue
        if b['kind']=='退款' or b['detail']=='退款退优惠券':
            if b['sn'] not in charged_sn or b['sn'] in unresolved:
                unknown_postings.add(b['day'])
                if b['sn']:unknown_orders.add(b['sn'])
            if b['kind']=='退款' and b['detail']=='退款' and b['amount']<0:
                principal[b['sn']].append(b)
    for entry in cash:
        sn,cat,bid=entry[2],entry[3],entry[8]
        if cat=='申诉补回' and entry[10] and candidate_count[entry[10]]>1:
            entry[9:11]=['多笔申诉补回对应同一笔扣款，待核',None]
        elif cat in ('订单退款','退款退券'):
            if sn in settling:entry[9]=SETTLING_NOTE
            elif bid in assigned:entry[9]='已核售后 '+str(assigned[bid])
            elif bid in order_bids:entry[9]='订单已核，同单退券待分配'
            elif not sn:entry[9]='来源缺订单号，扣账待核'
            elif not success_count[sn]:entry[9]='未见对应成功售后，扣账待核'
            elif sn in unresolved:entry[9]='售后与扣账未唯一对应，待核'
            else:entry[9]='同单金额已核，流水号未分配'
    import import_conflicts
    receipt_changes={}
    rejected=import_conflicts.read(db,mid,receipt_changes=receipt_changes)
    conflicts=rejected['orders']
    import prior_receipts
    disputed={sn for dates_by_source in rejected.values() for group in dates_by_source.values() for sn in group}
    prior_orders=prior_receipts.sources(db,mid,lo,parts,visible,disputed)
    bill_ids=Counter(b['bid'] for b in all_bills)
    result['priorReceipts']={}
    unverified_openings.update(rejected['refunds'])
    result['saleTotals']=sale_totals(db,mid,parts,{d for d in span if d<hi and complete('orders',d)},
                                     conflicts=conflicts)
    facts={}
    if refund_facts or carts:
        import refund_stages
        # Keep all earlier successful refunds for each displayed order, even before the window.
        targets={r['sn'] for r in cases if r['status']=='退款成功' and lo<=(r['day'] or '')<=hi}
        if not refund_facts:targets.intersection_update(carts)
        facts=refund_stages.classify(
            db,mid,[r for r in cases if r['sn'] in targets],parts,links,conflicts=disputed,
            archive_before=lo if refund_facts else None)
        if refund_facts:
            result['disputedOrders']=disputed
            result['refundFacts']=facts
            # A later claim can outlive every voucher of the same order in
            # the rolling window. Keep only its proof, never repost old cash.
            prior={sn for sn,rows in order_only.items() if sn not in disputed and rows
                   and all(b['day']<lo for b in rows)}
            if prior:
                result['priorCouponClaims']={r['ref']:(r['sn'],r['day'],r['amount']) for r in cases
                    if r['sn'] in prior and r['status']=='退款成功' and lo<=(r['day'] or '')<=hi}
    if on_evidence is not None:
        # Keep the raw inputs in this read transaction, out of report responses.
        on_evidence(db,mid,span[:-1],parts,carts,cases,links,accrued,facts,all_bills,shares,choices)
    for d in conflicts:
        result['saleTotals'].pop(d,None)
    history_start=start
    while str(history_start-dt.timedelta(days=1)) in settled:history_start-=dt.timedelta(days=1)
    # Only the most recent, jointly observed open cash and after-sale
    # snapshots may set a prior review cutoff. Never mark them settled.
    post_day=hi
    open_ready=hi not in unverified_openings
    observed=result['receivableAsOf']
    if observed:
        prior=observed[:10]
        refunds_at=scopes['refunds'].get(prior)
        if refunds_at and refunds_at[:10]==prior and prior not in rejected['refunds']:
            # A case opened and closed inside the same live snapshot is
            # provisional, not a missing earlier application file.
            open_ready=all(r['opened'] and (r['opened']==prior or (
                r['opened']<prior and (r['opened']<lo or complete('refunds',r['opened']))))
                for r in cases if r['day']==prior and r['status']=='退款成功')
            post_day=prior
            result['cashCheckAsOf']=min(observed,refunds_at)
    last_gap=max((d for d in span if d<post_day and d not in settled),default='')
    last_refund_gap=max((d for d in span if d<post_day and not complete('refunds',d)),default='')
    # Current-day receipts are provisional even if both components already match.
    # Never add the open day to the settled set used by accounting.
    same_day={r['sn']:r for r in cases if r['day']==post_day and r['status']=='退款成功'
              and success_count[r['sn']]==1 and r['coupon']==0 and type(r['amount']) is int and r['amount']>0
              and claims.get(r['ref'])==(r['sn'],post_day,r['amount'],r['kind'])}
    receipt_checks={sn:(None,UNVERIFIED+'，回款或券结算项目异常') for sn in broken_receipts}
    for sn,entries in by_sn.items():
        lines=parts.get(sn,())
        r=lines[0] if len(lines)==1 else None
        # A prior sale is evidence for this period's receipt only. Its date
        # and amount never enter the current order, cost or profit totals.
        prior=prior_orders.get(sn)
        matched=(prior is not None and sn not in broken_receipts and
                 prior_receipts.matching(prior,entries,lo,settled,bill_ids))
        if matched:
            r=prior
            result['priorReceipts'][sn]=[r['day'],sn,None,None,None,None,r['paid'],r['platform'],
                                         r['received'],r['status'],'跨期回款']
        total,issue=receipt_checks.get(sn) or receipt_evidence(r,entries,settled)
        sale=r['day'] if r else None
        received=r['received'] if r else None
        if sale and sale<str(history_start) and not matched:issue=UNVERIFIED+'，窗口前账单覆盖不足'
        receipt_checks[sn]=(total,issue)
        verified=not issue.startswith(UNVERIFIED)
        delta=total-received if verified and received is not None else None
        note=issue or ('一致' if delta==0 else '入账差异')
        if matched:note='跨期回款，本期入账分项与原单一致'
        if any(x[0]<lo for x in entries):note+='，含窗口前回款'
        for d,cat,amount,bid,_ in entries:
            if d>=lo:
                receipts.append([d,sn,sale,cat,amount,bid,total if verified else None,received,delta,note])
    for sn,lines in parts.items():
        r=lines[0];d=r['day']
        if d and lo<=d<=hi:
            order_count[d]+=1
            if len(lines)>1:missing[d].append('多行金额待核')
        paid,issue=receipt_checks.get(sn,(None,''))
        successful=refunded_sn.get(sn)
        if missing_success(r['status'],successful):
            issue=UNVERIFIED+'，订单显示退款，未见对应成功售后'+('，'+issue if issue else '')
        note=issue or ('待回款核对' if paid is None else '一致' if paid==r['received'] else '入账差异')
        if len(lines)>1:note='多行原值，勿重复汇总'
        due,net=review_due(r['status'],r['received'],paid,successful,charged_sn.get(sn),issue)
        partial_refund=due and successful is not None
        if sn in reductions_by_order and (not issue or sn in settling):
            note=SETTLING_NOTE if sn in settling else '已冲减应收，等待资金结算'
            net=r['received']-reductions_by_order[sn]
        elif sn in unresolved or sn in unknown_orders:
            note+='，退款扣账待核'
        if sn in conflicts.get(d,()):note+='，'+SALE_CONFLICT
        if (d,sn) in receipt_changes:note+='，'+receipt_changes[d,sn]
        if d and lo<=d<=hi and sn and len(lines)==1 and due:
            fresh=checked.get(sn)
            state=fresh['status'] if fresh else None
            stamp=fresh['checked'][:19].replace('T',' ') if fresh and fresh['checked'] else None
            verification='金额待核' if not fresh or fresh['received'] is None else '一致' if fresh['received']==r['received'] else '金额有变化'
            unpaid='截至昨日未见入账' if post_day==hi else '截至上次账单未见入账，等待结算'
            reason='成交当日未结' if d>=post_day else unpaid if paid is None else '部分回款待核'
            if partial_refund:reason='部分退款，回款及扣账均待核' if net is None else '部分退款，回款待核'
            if sn in reductions_by_order:reason='已冲减应收，等待资金结算'
            if not issue and d<=last_gap:
                issue=UNVERIFIED+'，成交后有账单缺失'
            if issue:reason=issue
            changed=state!=r['status']
            if (last_gap<d<post_day and verification=='一致' and state
                    and sn not in disputed and (d,sn) not in receipt_changes and open_ready):
                entries=by_sn.get(sn,[])
                current=same_day.get(sn)
                posted=(issue==UNVERIFIED+'，入账日账单未结或不完整'
                        and entries and all(e[0]==post_day for e in entries)
                        and receipt_evidence(r,entries,{post_day})==(r['received'],''))
                delivered=(changed and posted and d>last_refund_gap and complete('orders',d)
                           and sn not in aftersale_orders and delivery_progress(r,fresh,post_day,scopes,now))
                if posted and successful is None and sn not in unknown_orders and (not changed or delivered):
                    reason=OPEN_PAID
                elif not changed and current and posted and len(principal[sn])==1 and principal[sn][0]['day']==post_day and (
                        -principal[sn][0]['amount']==successful==r['received']):
                    reason=OPEN_RETURN
                elif (not changed and current and not issue and not entries and sn not in unknown_orders
                      and state=='已发货，退款成功' and current['order_amount']==r['paid']
                      and type(r['paid']) is int and 0<successful<r['paid']):
                    reason=OPEN_PARTIAL
            if sn in settling and sn not in disputed:reason=SETTLING_NOTE
            elif state and changed and reason!=OPEN_PAID:reason+='，订单状态变化'
            delta=r['received']-paid if paid is not None and not issue.startswith(UNVERIFIED) else None
            pending.append([d,sn,r['received'],paid,delta,r['status'],
                            state,stamp,verification,successful,net if partial_refund else None,reason])
        for x in lines:
            if (d and d<lo) or (not d and (x['checked'] or '')[:10]<lo):continue
            orders.append([d,sn,x['gid'],x['sku'],x['qty'],x['total'],x['paid'],x['platform'],x['received'],x['status'],note])
    subsidy_table=subsidies(orders,receipts)
    for row in subsidy_table['rows']:
        issue=receipt_checks.get(row[1],(None,''))[1]
        if issue.startswith(UNVERIFIED) and row[-1]!='多行待核':
            row[5:9]=[None]*4
            row[-1]=issue
    result['tables']['subsidies']=dict(title='优惠对账',**subsidy_table)
    for r in recent('changes','checked'):
        changes.append([r['checked'][:10],r['sn'],r['previous'],r['current']])
    history=defaultdict(list)
    hints=defaultdict(set)
    originals=defaultdict(list)
    if 'archive_lines' in tables:
        for sn,item in prior_receipts.specifications(db,mid,lo).items():
            if not parts.get(sn) and sn not in disputed:history[sn].append(item)
    for item in query('select sn,goods_id as gid,sku,spec,qty,day,goods from mainshop.p_sale where mid=? and day is not null'):
        if item['sku'] and item['gid']:originals[item['sn']].append(item)
        if item['sku'] and item['goods'] and item['spec']:
            hints[item['goods'],item['spec']].add(item['sku'])
        if not parts.get(item['sn']) and item['sku'] and item['gid'] and item['day']<lo:
            if len(originals[item['sn']])==1:history[item['sn']].clear()
            history[item['sn']].append(item)
    titles={}
    refund_sources={}
    if db.execute("select 1 from mainshop.sqlite_master where type='table' and name='profit_source'").fetchone():
        cart_refs={r['ref'] for r in cases if r['sn'] in carts} if carts else set()
        columns="id,json_extract(data,'$.goodsName')"
        if cart_refs:
            columns+=""",json_extract(data,'$.orderSn'),json_extract(data,'$.id'),
                    json_extract(data,'$.goodsSpec'),json_extract(data,'$.goodsNumber')"""
        for ref,title,*source in query(f"""select {columns} from mainshop.profit_source
                where shop=? and kind='refunds' and json_valid(data)"""):
            titles[ref]=title
            if ref in cart_refs:refund_sources[ref]=(title,*source)
    refs=Counter(r['sn'] for r in cases)
    refund_amount=Counter();refqty=Counter();unknown_qty=set()
    whole_skus=set()
    whole_products=Counter()
    cross_products=set()
    claimed_qty=Counter()
    touched=defaultdict(set)
    uncertain=set()
    for r in cases:
        sn,d=r['sn'],r['day'] if r['status']=='退款成功' else None
        if (d or r['opened'])<lo:continue
        candidates=parts.get(sn) or history[sn]
        matches=[p for p in candidates if p['spec']==r['spec'] and p['sku'] and r['spec']]
        line=matches[0] if len(matches)==1 else None
        hint=basis=exact=None
        debit,v,reason,booking,refid=links[r['ref']]
        whole=()
        if len(candidates)==1 and 'bundle' in candidates[0].keys():
            order=candidates[0]
            if sn not in disputed and sn not in conflicts.get(order['day'],()):
                full=(d in settled and complete('refunds',r['opened']) and success_count[sn]==1
                      and order['day'] in result['saleTotals'] and order['day']<=r['opened']<=d
                      and (payments or {}).get(order['day'],{}).get('verified')
                      and order_bundles.full_refund(order,r,facts.get(r['ref'],{}),debit,v))
                items=order_bundles.refund_items(order,r,refund_sources.get(r['ref']),full=full)
                if len(items)==1:
                    line=dict(items[0],gid=items[0]['goods_id'])
                    exact='多规格订单，已匹配原商品行'
                elif items:
                    whole=items
                    exact='多规格整单退款'
        elif not line and len(candidates)==1 and len(originals.get(sn,()))==1:
            single=candidates[0];source=originals[sn][0]
            # No specification exists on either source. Require the order's own
            # explicit SKU, matching quantities and an exact after-sale title.
            if (not r['spec'] and not single['spec'] and not (source['spec'] or '').strip() and single['sku']
                    and str(single['sku']).isdigit() and int(single['sku'])>0
                    and single['qty']==r['qty']==source['qty'] and type(r['qty']) is int and r['qty']>0
                    and str(source['sku'])==str(single['sku']) and str(source['gid'])==str(single['gid'])
                    and source['goods'] and titles.get(r['ref'])==source['goods']):
                line=single
                exact='同单唯一 SKU，商品名与件数一致'
        if not line:
            by_title=hints.get((titles.get(r['ref']),r['spec']),set())
            if len(candidates)==1 and not r['spec'] and not candidates[0]['spec'] and candidates[0]['qty']==r['qty']:
                hint,basis=candidates[0]['sku'],'同单单行且件数相符，规格为空'
            elif not candidates and len(by_title)==1:
                hint,basis=next(iter(by_title)),'同店商品名与规格唯一对应，缺原单'
        if r['ref'] in accrued:
            reason=SETTLING_NOTE if sn in settling else ACCRUAL_NOTE
        elif d and (debit is None or v is None or not refid):
            provisional=[b for b in principal[sn] if b['day']==hi and b['day']>=d and -b['amount']==r['amount']]
            seen=provisional[0] if len(provisional)==len(principal[sn])==1 and success_count[sn]==1 and not debit else None
            if seen:
                from refund_links import OPEN_DEBIT_NOTE
                reason=OPEN_DEBIT_NOTE
            elif not principal[sn] and reason=='未找到唯一扣账':reason='已确认退款成功，未见资金扣账'
            exceptions.append([d,sn,r['ref'],r['amount'],debit,-seen['amount'] if seen else None,
                               seen['day'] if seen else booking,seen['bid'] if seen else refid,reason])
        partial='待核'
        paid=parts[sn][0]['paid'] if (line or whole) and len(parts.get(sn,()))==1 else None
        if paid and r['amount'] is not None and d:
            partial='低于实付，待核' if r['amount']<paid else '与实付相同' if r['amount']==paid else '高于实付，待核'
        if r['ref'] in accrued:
            partial='部分退款，已冲减应收'
        elif partial=='低于实付，待核' and debit==r['amount'] and v==0 and refid:
            partial='部分退款，扣账一致'
        if d:
            refunds[d].append((sn,r['amount'],debit,r['coupon']))
            if whole:
                # The units are explicit. The refund is a single amount, even
                # when a repeated order price appears on every SKU line.
                gids={i['goods_id'] for i in whole}
                for i in whole:
                    key=(d,i['goods_id'],i['sku'])
                    refqty[key]+=i['qty']
                    whole_skus.add(key)
                if len(gids)==1:whole_products[d,next(iter(gids))]+=r['amount']
                else:cross_products.update((d,gid) for gid in gids)
            elif not line:
                missing[d].append('退款 SKU 待核')
                uncertain.add(d)
            else:
                key=(d,line['gid'],line['sku'])
                refund_amount[key]+=r['amount']
                item=(sn,line['gid'],line['sku'])
                touched[item].add(key)
                if type(r['qty']) is int and r['qty']>0 and type(line['qty']) is int:
                    claimed_qty[item]+=r['qty']
                    refqty[key]+=r['qty']
                    if claimed_qty[item]>line['qty']:unknown_qty.update(touched[item])
                else:unknown_qty.add(key)
        match=exact or ('待核' if not line else '历史订单' if sn in history else '本期订单')
        returns.append([d or r['opened'],r['ref'],sn,line['sku'] if line else None,r['qty'],r['amount'],debit,v,None,r['kind'],r['status'],r['reason'],refs[sn],partial,reason,r['opened'],d,r['coupon'],match,booking,refid,hint,basis])
    raw_ref={}
    for d,v in query('select state_date,payload from detail_daily where mall_id=?'):
        raw=json.loads(v)
        if matches_mall(raw,mid) and raw.get('stateDate',d)==d:
            raw_ref[d]=raw
    for day,item in proof.items():
        rawday=raw_ref[day]
        raw_ref[day]=item['payload']
        info=item['payload']
        current=info.get('payUvRto') if not item['na'] else '不适用'
        evidence.append([day,item['reason'],yuan(info.get('payOrdrAmt')),info.get('payOrdrCnt'),info.get('payOrdrUsrCnt'),
                         current,yuan(info.get('sucRfOrdrAmt1d')),info.get('sucRfOrdrCnt1d'),None,
                         yuan(rawday.get('payOrdrAmt')),rawday.get('payOrdrCnt'),rawday.get('payOrdrUsrCnt'),
                         rawday.get('payUvRto'),yuan(rawday.get('sucRfOrdrAmt1d')),rawday.get('sucRfOrdrCnt1d')])
    summary=defaultdict(list)
    for d,gid,sku in sorted(set(q)|set(refund_amount)|whole_skus):
        s=(d,gid,sku)
        qty=q.get(s,0 if complete('orders',d) else None)
        zero=0 if complete('refunds',d) and d not in uncertain and count(
            raw_ref.get(d,{}).get('sucRfOrdrCnt1d'))==len({x[0] for x in refunds[d]}) else None
        rc=refqty.get(s,zero)
        if s in unknown_qty:rc=None
        goods.append([d,gid,sku,qty,rc,refund_amount.get(s,zero),
                      '售后商品件数待核' if s in unknown_qty else '按成交日和退款完成日分别汇总'])
        if s in whole_skus:goods[-1][5:]=[None,'含多规格整单退款，金额未分摊到 SKU']
        if d in uncertain:goods[-1][-1]='当日有无法匹配的售后，仅列已匹配记录'
        if str(gid) in adjustments_only:
            goods[-1][3:5]=[0,0]
            goods[-1][-1]='补差价按金额计量，不计实物件数。'+goods[-1][-1]
        summary[d,gid].append(goods[-1])
    for (d,gid),lines in summary.items():
        values=[sum(x[i] for x in lines) if all(x[i] is not None for x in lines) else None for i in (3,4,5)]
        if (d,gid) in whole_products:
            values[2]=whole_products[d,gid]+sum(refund_amount[d,gid,x[2]] for x in lines)
        if (d,gid) in cross_products:values[2]=None
        products.append([d,gid,*values,'当日有未匹配售后' if d in uncertain else '部分数据待核' if None in values else '已匹配记录汇总'])
        if (d,gid) in cross_products and d not in uncertain:
            products[-1][-1]='含跨商品整单退款，金额未分摊到商品'
        if str(gid) in adjustments_only:
            products[-1][-1]='补差价按金额计量，不计实物件数。'+products[-1][-1]
    shopflow={}
    product_flow=defaultdict(list)
    from traffic import verified_shop_flow,unpublished_products
    good_traffic=set(verified_shop_flow(db,mid,lo,hi))
    for r in db.execute("select * from traffic where mid=? and day between ? and ?",(mid,lo,hi)):
        d,gid=r['day'],r['gid']
        if not gid:
            if (d not in good_traffic or (d==awaiting and r['uv']==0)
                    or None in (r['uv'],r['pv']) or not 0<=r['uv']<=r['pv']):
                good_traffic.discard(d)
            else:
                shopflow[d]=(r['uv'],r['pv'])
        else:
            if str(gid) in adjustments_only:continue
            sold=saleqty.get((d,gid),0 if complete('orders',d) else None)
            released=report_released(d,r['stamp'],as_of=as_of)
            pair=released and None not in (r['uv'],r['pv']) and 0<=r['uv']<=r['pv']
            actual=r['sold'] if released and (pair or (r['uv'] is None and r['pv'] is None)) else None
            diff=sold-actual if sold is not None and actual is not None else None
            traffic.append([d,gid,r['uv'] if pair else None,r['pv'] if pair else None,actual,sold,diff])
            product_flow[d].append((traffic[-1],released))
    # The 03:00 publication window applies to the acquisition timestamp.
    # An early placeholder must not become a final value merely as time passes.
    premature=set()
    day_ok=set()
    for d,state,n,ts in query("""select day,status,row_count,updated_at from mainshop.detail_coverage
                                 where mall_id=? and kind='daily'"""):
        if not report_released(d,ts,as_of=as_of):premature.add(d)
        elif state=='complete' and n==1:day_ok.add(d)
    day_ok.intersection_update(raw_ref)
    day_ok.update(d for d,v in proof.items() if v['complete'])
    result['availability']={}
    # Use the same current evidence for product counts and the daily audit.
    # Receipt-backed orders deliberately keep the raw payment flag false.
    daily_source={d:{} if d in premature and d<hi else raw_ref.get(d,{}) for d in span}
    matched_days=set()
    for d,day in daily_source.items():
        payment=(payments or {}).get(d)
        deals=result['saleTotals'].get(d)
        if (payment and d in day_ok and deals and deals[0]==order_count[d]
                and payment_matches(payment,count(day.get('payOrdrCnt')),yuan(day.get('payOrdrAmt')),*deals,d)):
            matched_days.add(d)
    paid_units=(payment_units(db,mid,parts,payments,result['saleTotals'],matched_days.intersection(product_flow))
                if payments and {'payment_orders','payment_days'}<=tables else {})
    for d in reversed(span):
        a=account.get(d)
        final=a and a['settled']
        debit=a['spend'] if final and not a['unknown'] else None
        verified=d in official and dt.datetime.fromisoformat(official[d]).astimezone(TZ).date().isoformat()>d
        listing=product_spend[d] if verified else None
        promo=reports.get(d)
        diff=debit-promo if debit is not None and promo is not None else None
        if d in ad_holds:note=ad_holds[d]
        elif a and a['unknown']:note='账户有未分类流水'
        elif a and not final and awaiting_ad_review(d,scopes['ad_account'][d],now):
            if promo is None:note='推广账户已采，分天报表待补'
            elif promo!=a['spend']:note='推广初采与分天报表金额待核'
            else:note=AD_REVIEW_PENDING
        elif not final:note='账户未结或待补采'
        elif promo is None:note='仅账户已核验'
        elif diff:note='推广范围或金额有差异'
        else:note='金额相符'
        if diff!=0:missing[d].append(note)
        if d==hi:missing[d].append('当日未结')
        if d in conflicts_in_bills:missing[d].append('增量与资金流水不一致')
        ads.append([d,debit,a['cash'] if final else None,a['credit'] if final else None,promo,diff,note,listing,debit-listing if debit is not None and listing is not None else None])
        day=daily_source[d]
        paid=count(day.get('payOrdrCnt'))
        rf=yuan(day.get('sucRfOrdrAmt1d'))
        rc=count(day.get('sucRfOrdrCnt1d'))
        values=[yuan(day.get('payOrdrAmt')),paid,count(day.get('payOrdrUsrCnt')),day.get('payUvRto'),rf,rc]
        payment=(payments or {}).get(d)
        explained=d in matched_days
        flow=shopflow.get(d,(None,None))
        if (order_count[d] and flow[0]==0
                and not (explained and paid==0 and payment['priorPaid']==order_count[d])):
            missing[d].append('已成交但访客数为零，流量待核')
            shopflow.pop(d,None)
            flow=(None,None)
        if None in flow or d not in good_traffic:missing[d].append('店铺流量待补')
        for row,published in product_flow.get(d,()):
            # Keep the original deal-day delta for traceability only.
            qty=paid_units[d][row[1]] if explained and d in paid_units else None
            delta=qty-row[4] if published and qty is not None and row[4] is not None else None
            if delta is None:
                note=('平台支付件数待补' if not published or row[4] is None else
                      '订单商品或件数待核' if explained else '支付与成交分流待核')
                # The platform also emits blank rows for inactive catalogue
                # items. Keep the blank on that row without blocking the day.
                if row[6] or (explained and (row[4] is not None or qty or row[5])):
                    missing[d].append('商品支付件数待核')
            elif delta:
                note='支付日件数不符'
                missing[d].append('商品销量有差异')
            else:
                note='支付日一致，成交日件数不同' if row[6] else '支付日一致'
            row.extend([qty,delta,note])
        source=proof.get(d)
        if source and source['na']:values[3]='不适用'
        seen=len({x[0] for x in refunds[d]})
        amount=sum(x[1] for x in refunds[d]) if seen else (0 if rc==0 and rf==0 and complete('refunds',d) else None)
        known_debits=[x[2] for x in refunds[d] if x[2] is not None]
        reductions=result['receivableRefunds'].get(d,{})
        reduction=sum(value for _,value in reductions.values())
        unlinked=len(refunds[d])-len(known_debits)-len(reductions)
        detail=[source['reason']] if source else []
        if (d==awaiting or (d in premature and d<hi)) and d not in day_ok:
            notice='昨日日报 03:00 后更新，05:00 开始采集'
            detail.append(notice)
            missing[d].append(notice)
        if paid is None and complete('orders',d):detail.append(f'已采到 {order_count[d]} 笔成交')
        if rc is None and complete('refunds',d):detail.append(f'已采到 {seen} 单成功退款')
        # A subtotal from the linked claims cannot represent the entire day.
        # A verified zero needs both sources and an independently verified report.
        if d in rejected['refunds']:
            detail.append('售后复采记录冲突，退款待核')
            missing[d].append(detail[-1])
        elif d in unverified_openings:
            detail.append('售后申请日未核，退款明细待核')
            missing[d].append('售后申请日未核，退款明细待核')
        # When the case includes a returned coupon, the raw case amount may
        # include the coupon or exclude it. Only a linked principal resolves it.
        coupon_pending=any(debit is None and coupon for _,_,debit,coupon in refunds[d])
        if coupon_pending:
            detail.append('售后退款本金与退券拆分待核')
            missing[d].append('售后退款本金与退券拆分待核')
        debit_ok=(d not in unverified_openings and complete('refunds',d) and complete('bills',d) and d in day_ok
                  and not unlinked and d not in unknown_postings and rc==seen and rf==sum(known_debits)+reduction)
        trade.append([d,*values,*flow,amount,seen if amount is not None else None,
                      sum(known_debits) if debit_ok else None,unlinked if seen or debit_ok else None,'；'.join(detail) or None])
        if None in values:missing[d].append('日报缺'+ '、'.join(k for k,v in zip(('支付额','订单数','买家数','转化率','退款额','退款单数'),values) if v is None))
        elif d not in day_ok:missing[d].append('日报快照未核实')
        for k,name in [('orders','订单'),('refunds','售后申请'),('bills','资金')]:
            if not complete(k,d):missing[d].append(name+'未结或待补')
        if payment:
            item=dict(payment,verified=explained and payment.get('verified') is True)
            if payment.get('settlementVerified') and not explained:
                item.update(settlementVerified=False,verification='conflict',reason='回款与成交依据已变化，需重新同步')
            if not explained:
                if payment.get('verified'):item['reason']='当日支付与成交凭据不一致'
                missing[d].append(item.get('reason') or '支付与成交凭据待核')
            result['paymentProof'][d]=item
        if d in conflicts:missing[d].append(SALE_CONFLICT)
        if complete('orders',d) and paid is not None and paid!=order_count[d] and not explained:
            missing[d].append(f'支付 {paid} 单，成交 {order_count[d]} 单，差异待核')
        refcount=len({x[0] for x in refunds[d]})
        if complete('refunds',d) and rc is not None and rc!=refcount:missing[d].append(f'退款差 {refcount-rc:+d} 单')
        comparable=(d in day_ok and d not in unverified_openings and not coupon_pending and complete('refunds',d)
                    and rc==refcount and rf is not None)
        # The latest empty daily release does not erase an already verified
        # period. Never shorten the audit for a mismatch or an actual ledger gap.
        if (d==span[-2] and d in raw_ref and d not in day_ok and all(v is None for v in values)
                and complete('refunds',d) and complete('bills',d) and d not in unverified_openings
                and d not in unknown_postings and d not in conflicts_in_bills and not unlinked
                and not coupon_pending):
            result['refundReportPending']=d
        known=sum(x[2] if x[2] is not None else x[1] for x in refunds[d]) if comparable else None
        if reductions and not debit_ok:
            missing[d].append('退款与应收冲减待核')
        if comparable and known!=rf:missing[d].append('退款差 %+.2f 元'%((known-rf)/100))
        if unlinked or d in unknown_postings:missing[d].append('退款扣账待核')
        issues=list(dict.fromkeys(missing[d]))
        # Coverage belongs to a source and a business date, never the whole run.
        result['availability'][d]=dict(
            trade=d in day_ok and paid is not None and values[0] is not None,
            dealConflict=d in conflicts,
            orders=d not in conflicts and complete('orders',d) and (explained or (not payment and paid==order_count[d])),
            paymentProof=explained,
            refunds=comparable and rf==known,
            bills=complete('bills',d), traffic=d in good_traffic and None not in flow,
            ads=diff==0, debits=debit_ok, unmatchedRefundPosting=d in unknown_postings)
        daily.append([d,'；'.join(issues) if issues else '核心核验通过',
                      order_lines[d] if complete('orders',d) or order_lines[d] else None,
                      refcount if amount is not None else None,
                      bill_count[d] if complete('bills',d) else None,debit,promo,diff,*flow,
                      ('官方导出' if d in exported else '线上明细') if complete('bills',d) else '当日未结' if d==hi else '待补',
                      '明细核验' if source and source['complete'] else '平台完整' if d in day_ok else '待补'])
    for row in evidence:row[8]=shopflow.get(row[0],(None,None))[0]
    result['coverage']['trade']=sum(day in day_ok for day in span if day<hi)
    result['coverage']['traffic']=sum(d in good_traffic and None not in shopflow.get(d,(None,None)) for d in span)
    yesterday=today-dt.timedelta(days=1)
    off=unpublished_products(db,mid,yesterday,matched_days,paid_units,saleqty)-adjustments_only
    result['unpublishedProducts']=sorted(off)
    for row,_ in product_flow.get(str(yesterday),()):
        if row[1] in off:row[-1]='当前已下架，平台未披露，空值保留'
    return result
