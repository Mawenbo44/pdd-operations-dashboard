"""Shop-scoped read models for the merchant workbench. Amounts are integer fen."""
import datetime as dt
from collections import Counter, defaultdict, OrderedDict
from contextlib import closing
import json
import sqlite3
from pathlib import Path
import threading
import time
from hashlib import sha256

from business_ledger import TZ, connect, SALE_CONFLICT, promotion_performance, promotions
from source_identity import observed_stamp
import collection_report
import aftercare
import operations_status
import payment_reconciliation
import reconciliation_review
import reconciliation_rules
from refund_links import ACCRUAL_NOTE,SETTLING_NOTE,OFFSET_NOTES,verified_offset
import profit_store
from profit_calc import yuan, cost_gap, SKU_COST_GAP


def payment_view(proof,trade,verified_sales,row):
    """Do not use one verified side or a stale snapshot to explain a gap."""
    proof=proof or {}
    confirmed=(row.get('paymentVerified') is True and row.get('paymentProof')==proof
               and verified_sales==(row.get('orders'),row.get('income'))
               and payment_reconciliation.accounting_matches(proof,trade[2],trade[1],*verified_sales,trade[0]))
    settled=confirmed and proof.get('settlementVerified') is True
    diagnostics={}
    for key in ('pending','other','missingPayment','paidAmount','paidOrders','discountOrders','discountPending'):
        value=proof.get(key)
        diagnostics[key]=value if type(value) is int and value>=0 and proof.get('checked') else None
    # Keep the two displayed sources independent. Deltas are diagnostic only,
    # with the same sign convention for integer fen and order counts.
    for key,raw,detail,delta in [('reportedAmount',trade[1],'paidAmount','amountDelta'),
                                 ('reportedOrders',trade[2],'paidOrders','orderDelta')]:
        diagnostics[key]=raw if type(raw) is int and raw>=0 else None
        diagnostics[delta]=(diagnostics[detail]-diagnostics[key]
                            if None not in (diagnostics[detail],diagnostics[key]) else None)
    parts={k:proof[k] if confirmed else None for k in ('sameDay','laterDeals','priorPaid','noDealRefunds')}
    reason=('支付日报与成交明细均已核对' if confirmed else
            '支付与成交核算来源待重新核对' if proof.get('verified') else
            proof.get('reason') or '待同步含支付时间的官方订单报表')
    status='双向已核' if confirmed else '待核' if proof.get('checked') else '待补采'
    if diagnostics['orderDelta']:
        status='单数及金额待核' if diagnostics['amountDelta'] else '支付单数待核'
        reason+='。系统将在补采后核对订单清单及付款时间。'
    elif settled:
        receipts=proof['settledReceipts']
        reversed_amount=receipts.get('reversed',0)
        status='逐单回款已核'
        diagnostics.update(settledReceipts=receipts,settlementVerified=True,
                           settlementCandidate=proof['settlementCandidate'],
                           receiptDelta=receipts['total']-receipts['buyer']-receipts['coupon']-reversed_amount)
        money=reconciliation_review.money
        reason=(f"{receipts['orders']} 单，买家回款 {money(receipts['buyer'])} 加平台券入账 "
                f"{money(receipts['coupon'])}，逐单等于成交实收 {money(receipts['total'])}。"
                '按成交实收核算。平台日报另列，不将统计差异计作收入或费用。')
        if reversed_amount:
            status='回款与全退已核'
            reason=(f"当日成交 {receipts['orders']} 单，实收 {money(receipts['total'])}。"
                    f"买家回款 {money(receipts['buyer'])}，平台券入账 {money(receipts['coupon'])}，"
                    f"未发货全退冲销 {money(reversed_amount)}。冲销不计回款，退款按实际日期扣一次。")
    elif confirmed and diagnostics['amountDelta']:
        status='营销优惠已核对'
        diagnostics.update({k:proof[k] for k in (
            'goodsTotal','freight','marketingDiscount','multiDiscount','thresholdDiscount')})
        reason=('商品总价加邮费，减满件折扣和满减等于日报金额，再减商家营销优惠等于支付明细。'
                '按成交日实收核算，未成交退款不计收入，营销优惠不再扣减。')
    elif diagnostics['amountDelta']:
        status='单数相符，金额待核' if diagnostics['orderDelta']==0 else '支付金额待核'
        reason+='。系统将逐单核对付款、优惠与回款，未核实的差额不入账。'
    if confirmed and all(k in proof for k in payment_reconciliation.FLOW_FIELDS):
        diagnostics.update({k:proof[k] for k in payment_reconciliation.FLOW_FIELDS})
        if not settled:
            diagnostics['remainingDelta']=diagnostics['amountDelta']+proof.get('marketingDiscount',0)
        if proof['laterDeals'] or proof['priorPaid'] or proof['noDealRefunds'] or proof['sameDayIncome']!=proof['sameDayAmount']:
            money=reconciliation_review.money
            reason=reason.rstrip('。')+(f"。支付中，同日成团 {money(proof['sameDayAmount'])}，以后成团 {money(proof['laterDealsAmount'])}，"
                     f"未成团退款 {money(proof['noDealRefundAmount'])}。成交实收中，同日付款 {money(proof['sameDayIncome'])}，"
                     f"以前付款 {money(proof['priorPaidAmount'])}。")
    verification=('settled' if settled else 'verified' if confirmed else 'missing' if not proof else
                  'conflict' if proof.get('verified') or proof.get('settlementVerified') else proof.get('verification','conflict'))
    return dict(verified=confirmed and not settled,verification=verification,checked=proof.get('checked'),reason=reason,status=status,
                **parts,**diagnostics)


def payment_table(days):
    from merchant_archive import RECEIPT_FIELDS,receipt_columns
    fields='日期 核验状态 支付单数 当日支付当日成团 当日支付后续成团 未成交退款 待成交 状态未知 以前支付当日成团 当日成交单数 成交缺支付时间 日报支付额¥ 订单实收¥ 核验说明 采集时间 商家营销优惠¥ 核对后差额¥ 明细支付单数 支付单数差额 按支付时间订单合计¥ 支付金额差额¥'.split()
    rows=[]
    for day in days:
        p=day['payment']
        rows.append([day['day'],p['status'],day['reportedOrders'],p['sameDay'],p['laterDeals'],
                     p['noDealRefunds'],p['pending'],p['other'],p['priorPaid'],day['detailOrders'],
                     p['missingPayment'],p['reportedAmount'],day['income'],p['reason'],p['checked'],
                     p.get('marketingDiscount'),p.get('remainingDelta'),p['paidOrders'],p['orderDelta'],p['paidAmount'],p['amountDelta']]
                    +receipt_columns(day))
    return dict(title='支付与成交核对',fields=fields+RECEIPT_FIELDS,rows=rows)


def day_model(selected, flows, trade, audit, ad, verified_sales=None, payment_proof=None, *,
              unmatched_posting=None, sale_conflict=False, reductions=None, reduction_at=None):
    """A cash posting never becomes sale-day revenue. Missing evidence stays missing."""
    d=audit[0]
    row=selected.get(d,{})
    inc=flows.get(d,{})
    item={k:row.get(k) for k in ('income','cost','orders','spend','fee','other','refund','profit',
                                   'estimated','spend_source','fee_source','basis')}
    item.update(day=d,gmv=trade[1],buyers=trade[3],uv=trade[7],pv=trade[8],
                reportedOrders=trade[2],refundOrders=trade[6] if trade[6] is not None else trade[10],
                reportedRefund=trade[5],reportedRefundOrders=trade[6],
                detailRefund=trade[9],detailRefundOrders=trade[10],
                debited=trade[11] if not trade[12] else None,refundPending=trade[12],
                cash=inc.get('cash') if inc.get('bill_ready') else None,
                cashback=inc.get('appeal',0) if inc.get('bill_ready') else None,
                subsidy=inc.get('subsidy') if inc.get('bill_ready') else None,
                subsidyReturn=inc.get('subsidy_return') if inc.get('bill_ready') else None,
                experienceFee=inc.get('experience_fee') if inc.get('bill_ready') else None,
                otherGross=inc.get('other_gross',row.get('other')),
                recovery=inc.get('recovery',0),extra=inc.get('extra',0),
                coupon=inc.get('receipt_coupon'),adCash=ad[2],adAccount=ad[1],adReport=ad[4],
                adDelta=ad[5],adCredit=ad[3],audit=audit[1],billBasis=audit[10],
                tradeBasis=audit[11],gaps=list(row.get('gaps',[])))
    if inc.get('cashIssues'):item['cashIssues']=inc['cashIssues'].copy()
    if len(ad)>6 and ad[0]==d and ad[6]=='推广报表修订，与已结账户待核对':
        item['adStatus']=ad[6]
    if len(ad)>6 and ad[0]==d and ad[1] is None and ad[5] is None:
        if ad[6]==collection_report.AD_REVIEW_PENDING:
            official=(item['spend_source']=='官方分天报表' and type(ad[4]) is int and item['spend']==ad[4])
            item['adStatus']=('官方分天报表消耗，' if official else '')+ad[6]
        elif ad[6] in ('账户有未分类流水','推广账户已采，分天报表待补','推广初采与分天报表金额待核'):
            item['adStatus']=ad[6]
    # A missing cost does not turn individually verified receipts into estimates.
    # Platform success and verified expense are separate, including for a missing debit.
    item['success']=trade[5] if trade[5] is not None else trade[9]
    item['refundBasis']='平台日报' if trade[5] is not None else '已采售后明细' if trade[9] is not None else '待补采'
    # Older snapshots did not return a debit for a verified no-refund day.
    if (trade[5:7]==[0,0] and trade[9:11]==[0,0] and trade[11:13]==[None,None]
            and inc.get('bill_ready') and audit[1]=='核心核验通过'):
        item.update(debited=0,refundPending=0)
    conflict=(None not in (trade[6],trade[10]) and trade[6]!=trade[10])
    # A zero daily total is possible even when cash was debited for a prior
    # case. Do not publish profit until that posting is accounted for.
    if unmatched_posting is None:  # Older audit snapshots do not carry a structured flag.
        unmatched_posting='退款扣账待核' in (audit[1] or '').split('；')
    reductions=reductions or {}
    aligned=(reductions==inc.get('receivableRefunds',{})
             and (not reductions or reduction_at==inc.get('receivableAsOf')))
    reduction=sum(v for _,v in reductions.values()) if aligned else 0
    if unmatched_posting or inc.get('refundGap') or (item['debited']==0 and not reduction and
            (trade[5:7]!=[0,0] or trade[9:11]!=[0,0])):
        item['debited']=None
    unresolved=(not aligned or trade[12] or inc.get('refundGap') or conflict or unmatched_posting or
                (any((trade[5],trade[6],trade[9],trade[10])) and item['debited'] is None) or
                (item['debited'] is not None and any(v is not None and v!=item['debited']+reduction
                                                     for v in (trade[5],item['refund']))))
    item['receivableRefund']=None if unresolved or item['debited'] is None else reduction
    if reduction and not unresolved:
        item['refundBasis']='退款本金含未回款订单的应收冲减'
        if reduction_at:item['receivableAsOf']=reduction_at
    if unresolved:
        item['refund']=None
        for gap in inc.get('gaps',()):
            if ('退款' in gap or '售后' in gap) and gap not in item['gaps']:
                item['gaps'].append(gap)
        if not any('退款' in g or '售后' in g for g in item['gaps']):
            item['gaps'].append('退款金额或扣账待核')
    item['incomeEstimated']=bool(row.get('estimated') and not (inc.get('exact')==item.get('orders') and
        item.get('orders') is not None and audit[2]==item.get('orders') and item['income'] is not None))
    if not row:item['gaps'].append('暂无经营数据')
    # A daily payment total and the order export are independent evidence.
    # A missing export must not turn a paid day into a zero-order day.
    if sale_conflict or inc.get('saleConflict'):
        if SALE_CONFLICT not in item['gaps']:item['gaps'].append(SALE_CONFLICT)
        verified_sales=None
    missing=not row or any(g in item['gaps'] for g in ('订单尚未采全','缺订单报表',SALE_CONFLICT))
    item['detailOrders']=None if missing else item['orders']
    confirmed=(trade[0]==d and audit[11] in ('平台完整','明细核验')
               and type(trade[1]) is int and type(trade[2]) is int)
    item['payment']=payment_view(payment_proof,trade,verified_sales,row if confirmed and not missing else {})
    reconciled=item['payment']['verified'] or item['payment'].get('settlementVerified')
    if (payment_proof or row.get('paymentProof')) and not reconciled and '支付与成交凭据待核' not in item['gaps']:
        item['gaps'].append('支付与成交凭据待核')
    conflict=trade[2] is not None and item['orders'] is not None and trade[2]!=item['orders']
    split=(confirmed and verified_sales is not None and verified_sales[0]!=trade[2])
    if conflict and not missing and not split:
        item['gaps'].append('订单数与日报不一致')
    if reconciled:
        # Keep the v1 order count on the payment basis. The underlying ledger,
        # its cost, and its revenue use the separate, verified deal count.
        item.update(orders=trade[2],detailOrders=verified_sales[0],orderSource='支付与成交已核',
                    incomeEstimated=False)
    elif split:
        n,amount=verified_sales
        item.update(orders=trade[2],detailOrders=n,orderSource='支付与成交分列',
                    income=amount,incomeEstimated=False,cost=None,profit=None)
        item['gaps']=[g for g in item['gaps'] if not (g.startswith('支付 ') and '明细' in g)]
        item['gaps'].append(f'支付 {trade[2]} 单，成交 {n} 单，差异待核')
    elif missing or conflict or item['orders'] is None:
        if confirmed:
            item.update(orders=trade[2],orderSource='交易日报')
        else:
            item.update(orders=None,orderSource='待核')
            if conflict:item['gmv']=None
        item.update(income=None,cost=None,profit=None,incomeEstimated=False)
        if not item['gaps']:item['gaps'].append('订单明细待核')
    else:
        item['orderSource']='订单增量' if item['estimated'] else '订单明细'
    # An observed zero cost can mean that every sale was fully reversed
    # before shipping. Disclose the evidence, never infer it from a zero.
    if (type(item['detailOrders']) is int and item['detailOrders']==inc.get('orders')==inc.get('exact')
            and not inc.get('unknown') and not inc.get('saleConflict') and not sale_conflict):
        item['exemptOrders']=len(inc.get('exempt',{}))
        missing_cost=inc.get('missingCostOrders')
        if type(missing_cost) is int and 0<=missing_cost<=item['detailOrders']-item['exemptOrders']:
            item['missingCostOrders']=missing_cost
            if missing_cost:
                item['cost']=None
                if not any(cost_gap(g) for g in item['gaps']):
                    item['gaps'].append(SKU_COST_GAP)
    if ad[5] not in (None,0):item['gaps'].append('推广支出差异')
    # Verify the result against the six displayed ledger components in fen.
    # Net other already includes coupons, recoveries and compensation.
    if not item['gaps'] and item['profit'] is not None:
        legs=[item[k] for k in ('income','cost','refund','spend','fee','other')]
        if not all(type(v) is int for v in [*legs,item['profit']]):
            item['gaps'].append('利润分项缺失或金额格式待核')
        elif legs[0]-sum(legs[1:])!=item['profit']:
            item['gaps'].append('利润与六项收支合计不符')
    if item['gaps']:item['profit']=None
    item['beforeCost']=None
    amounts=[item[k] for k in ('income','refund','spend','fee','other')]
    noncost=[g for g in item['gaps'] if not cost_gap(g)]
    if not noncost and all(type(v) is int for v in amounts):
        item['beforeCost']=amounts[0]-sum(amounts[1:])
    return item


def product_spend(day, rows):
    """None means unavailable. A missing product in a verified map spent zero."""
    if not day.get('available',{}).get('ads') or day.get('adStatus')!='金额相符':
        return None
    total=day.get('spend')
    if (type(total) is not int or total<0 or day.get('unassigned')!=0 or
            any(type(day.get(k)) is not int or day[k]!=total for k in ('adAssigned','adAccount','adReport'))):
        return None
    amounts=Counter()
    for row in rows:
        if not row[1] or row[0]!=day['day']:return None
        value=row[4]
        if value is None and row[3]=='全店托管' and total==0:
            # All amounts are nonnegative. Only a confirmed zero bounds the dash.
            continue
        if type(value) is not int or value<0:return None
        amounts[str(row[1])]+=value
    return amounts if sum(amounts.values())==total else None


def promotion_breakdown(db,mid,first,last):
    """Optional split from a verified file. It can never supply or adjust spend."""
    if not db.execute("select 1 from sqlite_master where name='promotion_components'").fetchone():
        return {}
    result={}
    latest={}
    now=dt.datetime.now(TZ).isoformat()
    amounts=promotions(db,mid,as_of=now)
    for d,total,spend,coupon,stamp,original in db.execute("""
        select c.day,c.total,c.spend,c.coupon,c.checked,p.checked from promotion_components c
        join promotion_report p using(mid,day)
        join verified_files f on f.mid=c.mid and f.kind='promotion' and f.digest=c.digest
            and c.day between f.lo and f.hi
        where c.mid=? and c.day between ? and ? and c.spend=p.amount
        order by c.rowid""",(mid,first,last)):
        seen=observed_stamp(stamp,timespec='auto')
        if (d not in amounts or not seen or seen>now or
                seen<latest.get(d,observed_stamp(original,timespec='auto'))):continue
        if all(type(v) is int and v>=0 for v in (total,spend,coupon)) and total==spend+coupon:
            result[d]=(total,spend,coupon)
            latest[d]=seen
    return result


def ad_tables(folder,mid,report,days,*,today=None):
    from promotion_goods import valid_days
    lines=[]
    verified={}
    performance={}
    totals=defaultdict(Counter)
    with closing(connect(folder,True)) as db:
        db.execute('begin')
        breakdown=promotion_breakdown(db,mid,report['first'],report['last'])
        if db.execute("select 1 from sqlite_master where name='ad_performance'").fetchone():
            performance={d:r for d,r in promotion_performance(db,mid).items()
                         if report['first']<=d<=report['last']}
        if db.execute("select 1 from sqlite_master where name='campaign_days'").fetchone():
            verified=valid_days(db,mid)
            for row in db.execute("""select * from campaign_lines where mid=? and day between ? and ?
                  order by day desc,spend desc,idx""",(mid,report['first'],report['last'])):
                d=row['day']
                if d not in verified:continue
                for k in ('gmv','net','settled','direct','indirect','orders','netorders','views','clicks'):
                    totals[d][k]+=row[k]
                lines.append([d,row['gid'],row['title'],row['scene'],row['spend'],row['gmv'],row['net'],
                              row['orders'],row['netorders'],row['views'],row['clicks'],row['settled'],
                              row['direct'],row['indirect'],row['directorders'],row['indirectorders'],
                              row['settledorders'],row['campaign'],row['removed'] or None])
    report['coverage']['ad_products']=sum(report['first']<=d<report['last'] for d in verified)
    report['stamps']['ad_products']=max((v['checked'] for v in verified.values()),default=None)
    today=today or str(dt.datetime.now(TZ).date())
    closed=[v['checked'] for d,v in performance.items() if d<today]
    report['coverage']['ad_performance']=len(closed)
    report['stamps']['ad_performance']=max(closed,default=None)
    grouped=defaultdict(list)
    for line in lines:grouped[line[0]].append(line)
    for item in days:
        d=item['day']
        item['adByProduct']=None
        if d in breakdown and breakdown[d][1]==item['adReport']:
            item['marketingSpend'],_,item['settlementCoupons']=breakdown[d]
        info=verified.get(d)
        sales=performance.get(d)
        if not info and not sales:continue
        amount=(sales or info)['amount']
        if item['adReport']!=amount or item['adDelta'] not in (None,0):
            item['adStatus']='总额待核'
            continue
        if sales:
            item.update(adRevenue=sales['gmv'],adNet=sales['net'],adOrders=sales['orders'],adNetOrders=sales['netorders'],
                        adSettled=sales['settled'],views=sales['views'],clicks=sales['clicks'])
        if info:
            item.update(adAssigned=info['allocated'],unassigned=amount-info['allocated'])
        if item['adAccount'] is None:item.setdefault('adStatus','分天报表，待账户复核')
        elif not sales:item['adStatus']='推广效果待补'
        elif not info:item['adStatus']='商品明细待补'
        elif any(totals[d][k]!=sales[k] for k in ('gmv','net','settled','orders','netorders','views','clicks')):
            item['adStatus']='商品汇总有差异'
        else:item['adStatus']='部分费用未分商品' if amount!=info['allocated'] else '金额相符'
        item['adByProduct']=product_spend(item,grouped[d])
    return dict(fields='日期 商品ID 商品名称 推广场景 花费¥ 归因交易额¥ 净交易额¥ 成交笔数 净成交笔数 曝光量 点击量 结算交易额¥ 直接交易额¥ 间接交易额¥ 直接成交笔数 间接成交笔数 结算成交笔数 推广名称 是否已删除'.split(),rows=lines)


def order_coupons(tables):
    """A confirmed cash debit can belong to an order without a unique claim."""
    records=tables.get('ordercoupons',{}).get('rows',[])
    ids=Counter(r[3] for r in records)
    groups=defaultdict(list)
    for r in records:groups[r[1]].append(r)
    return {sn:v for sn,v in groups.items() if sn and all(
        r[3] and ids[r[3]]==1 and type(r[2]) is int and r[2]>0 for r in v)}


def refund_timing(item,evidence):
    """Both completion and posting totals must tie to this shop's daily view."""
    available=item['available']
    if (not evidence or not all(available.get(k) for k in ('refunds','debits','bills'))
            or available.get('unmatchedRefundPosting') or item.get('refundPending')
            or item.get('refundUnallocated') or item.get('unallocatedCouponCases')):
        return None
    values=[item.get(k) for k in ('debited','refundCoupon','cashRefund','cashRefundCoupon')]
    if any(type(v) is not int or v<0 for v in values) or evidence[0]!=values:return None
    return evidence[1]


def confirmed_offsets(days,flows,claims,conflicts):
    """Project only the very same accrual used by both books. Keep cash legs blank."""
    expected={r['day']:r['receivableRefund'] for r in days if r.get('receivableRefund')
              and all(r['available'].get(k) for k in ('refunds','debits','bills'))}
    if not expected:return {}
    seen=Counter(r[1] for r in claims)
    by_order=Counter(r[2] for r in claims if r[10]=='退款成功')
    found=defaultdict(dict)
    for r in claims:
        ref,sn,amount,day=r[1],r[2],r[5],r[16]
        if (day in expected and ref and sn and sn not in conflicts and seen[ref]==1
                and type(amount) is int and amount>0 and r[10]=='退款成功' and r[14] in OFFSET_NOTES
                and r[6] is None and r[7] is None and type(r[17]) is int and r[17]==0
                and flows.get(day,{}).get('receivableRefunds',{}).get(ref)==(sn,amount)):
            found[day][ref]=(sn,amount)
    verified={ref:value for day,group in found.items() if group==flows[day]['receivableRefunds']
              and sum(v for _,v in group.values())==expected[day] for ref,value in group.items()}
    confirmed=Counter(sn for sn,_ in verified.values())
    return {ref:value for ref,value in verified.items() if confirmed[value[0]]==by_order[value[0]]}


def refund_table(table,offsets,snapshot):
    rows=[[*r,verified_offset(r,offsets)] for r in table['rows']]
    return dict(table,snapshot=snapshot,fields=[*table['fields'],'应收冲减¥'],rows=rows)


def refund_views(days,tables,*,offsets=None,prior_coupons=None):
    """Match by completion day. Count claims and distinct orders independently."""
    claims=defaultdict(list)
    coupons=order_coupons(tables)
    posted=Counter()
    for entries in coupons.values():
        for entry in entries:posted[entry[0]]+=entry[2]
    def unallocated(case):
        if case[7] is not None or '同单退券待分配' not in (case[14] or ''):return False
        if case[2] in coupons:return True
        return (type(case[5]) is int and type(case[6]) is int and case[5]==case[6]>0
                and type(case[17]) is int and case[17]==0
                and (prior_coupons or {}).get(case[1])==(case[2],case[16],case[6]))
    tables['returns']['fields'].extend(['售后金额减本金¥','差额说明'])
    for case in tables['returns']['rows']:
        delta=note=None
        if case[10]=='退款成功':
            if case[16]:claims[case[16]].append(case)
            if not case[16]:note='退款完成日待核'
            elif verified_offset(case,offsets):
                note=SETTLING_NOTE if case[14]==SETTLING_NOTE else '退款冲减应收，后续结算不重复扣减'
            elif type(case[5]) is not int or type(case[6]) is not int:note='售后金额或商家扣账待核'
            else:
                delta=case[5]-case[6]
                note=('同单退券待分配' if unallocated(case) else '退券待核' if case[7] is None else
                      '本金一致，另扣退券' if not delta and case[7] else
                      '本金一致' if not delta else
                      '售后金额含退券' if delta==case[7] else '差额待核')
        case.extend([delta,note])
    trade={r[0]:r for r in tables['trade']['rows']}
    for row in days:
        d=row['day']
        # Keep the raw trade export in sync with the workbench's all-or-none subtotal.
        trade[d][11:13]=[row['debited'],row['refundPending']]
        group=claims[d]
        row['refundCases']=len(group) if group or row['detailRefundOrders']==0 else None
        row['refundUnallocated']=sum(not r[20] and r[6] is not None for r in group) if row['refundCases'] is not None else None
        row['orderCouponCash']=posted[d] if row['available'].get('bills') else None
        row['unallocatedCouponCases']=sum(unallocated(r) for r in group) if row['refundCases'] is not None else None
        row['refundCoupon']=None
        if (row['detailRefundOrders']==len({r[2] for r in group}) and row['debited'] is not None
                and all(type(r[7]) is int or verified_offset(r,offsets) for r in group)):
            row['refundCoupon']=sum(r[7] for r in group if r[7] is not None)
        if ((row.get('receivableRefund') or 0)!=sum(verified_offset(r,offsets) or 0 for r in group)
                or any(r[14] in OFFSET_NOTES and not verified_offset(r,offsets) for r in group)):
            row['refund']=row['profit']=row['beforeCost']=row['receivableRefund']=None
            row['available']['debits']=False
            if '应收冲减凭据不一致' not in row['gaps']:row['gaps'].append('应收冲减凭据不一致')
        if any(r[6] is not None and r[7] is None and not unallocated(r) for r in group):
            row['refund']=row['profit']=row['beforeCost']=None
            row['available']['debits']=False
            if '退券扣账待核' not in row['gaps']:row['gaps'].append('退券扣账待核')
    return sum(r[10]=='退款成功' and not verified_offset(r,offsets) and (r[6] is None or not r[16] or (r[7] is None and not unallocated(r)))
               for r in tables['returns']['rows'])


def add_live_cash(tables,data,today):
    """Match today's quick postings to ledger rows by ID. Never append a duplicate."""
    from cash_rules import classify,match_key
    live=data.get('liveBills',{})
    flow=data['incremental']['days'].get(today,{})
    if not flow:return
    flow['provisional']=True
    cash=tables['cash']['rows']
    existing={r[8]:r for r in cash}
    pending=[]
    conflict=any(r[0]==today and r[8] not in live for r in cash)
    for bid,(day,sn,amount,kind,detail,desc) in live.items():
        if day!=today:continue
        if bid in existing:
            row=existing[bid]
            if match_key(row[0],row[2] or '',*row[4:7],row[7] or '')!=match_key(day,sn or '',amount,kind,detail,desc or ''):
                conflict=True
            continue
        rule=classify(sn,amount,kind,detail,desc)
        label=rule.label
        if label!='非经营划转':
            pending.append([day,None,sn or None,label,amount,kind,detail,desc,bid,rule.issue or '当日增量，待结账',None])
    if not conflict:
        cash[:0]=pending
        return
    # An unlinked statement ID might duplicate a live row. Keep the ledger
    # details but never certify a subtotal or the absence of a charge.
    flow.update(bill_ready=False,other_gross=None,receipt_coupon=None,billConflict=True)
    row=data['selected'].get(today)
    if row:
        row.update(fee=None,other=None,profit=None,refund=None)
        row.setdefault('gaps',[]).append('今日增量与资金流水不一致')
    data['pendingCompensation']=sorted({r[2] for r in cash if r[0]==today and r[2]}
                                       | {r[1] for r in live.values() if r[1]})


def refund_conflict_rows(tables,data):
    """Keep identifiers in the shop's drilldown, never in aggregate diagnostics."""
    days={d for d,r in data['incremental']['days'].items() if r.get('refundConflict')}
    disputed=set()
    if not days:return disputed
    claims={str(r[1]):r for r in tables['returns']['rows'] if r[10]=='退款成功'}
    book={str(r['ref']):r for r in data['refunds'] if r['status']=='退款成功'}
    rows=tables['exceptions']['rows']
    indexed={(r[0],str(r[2])):r for r in rows}
    for ref in sorted(claims.keys() | book.keys()):
        claim=claims.get(ref)
        record=book.get(ref)
        official=(claim[16],claim[2],claim[5]) if claim else None
        posted=(record['day'],record['sn'],record['cents']) if record else None
        if official==posted and not record.get('conflict'):continue
        alternate=(record or {}).get('conflictRecord')
        cached=(alternate['day'],alternate['sn'],alternate['cents']) if alternate else None
        facts=[v for v in (official,posted,cached) if v]
        if not any(v[0] in days for v in facts):continue
        disputed.update(v[1] for v in facts if v[1])
        reason=('售后库缺少对应成功记录' if not claim else '利润账缺少对应成功记录' if not record else
                '成功售后与利润记录不一致')
        if cached:reason+='，增量售后与利润记录不一致'
        seen=set()
        for day,sn,amount in facts:
            if day not in days or day in seen:continue
            seen.add(day)
            existing=indexed.get((day,ref))
            if existing:
                existing[-1]+='；'+reason
            else:
                rows.append([day,sn,ref,amount,None,None,None,None,reason])
    return disputed


def build(folder,mid,label):
    import profit_replay
    audit_book=profit_replay.ClosedDays(folder)
    report=collection_report.report(folder,mid,label,refund_facts=True,on_evidence=audit_book.observe)
    data=profit_store.data(folder,mid,line_costs=audit_book.costs)
    tables=report['tables']
    add_live_cash(tables,data,report['last'])
    daily=tables['daily']['rows']
    byday={k:{row[0]:row for row in tables[k]['rows']} for k in ('trade','ads')}
    inc=data['incremental']['days']
    days=[]
    for audit in daily:
        d=audit[0]
        proof=report.get('paymentProof',{}).get(d)
        if proof and (proof.get('verified') or proof.get('settlementVerified')) and not report['availability'][d].get('paymentProof'):
            proof=dict(proof,verified=False,settlementVerified=False,verification='missing',reason='支付与成交核验来源待更新')
        days.append(day_model(data['selected'],inc,byday['trade'][d],audit,byday['ads'][d],
                              report.get('saleTotals',{}).get(d),proof,
                              reductions=report.get('receivableRefunds',{}).get(d),reduction_at=report.get('receivableAsOf'),
                              sale_conflict=report['availability'][d].get('dealConflict'),
                              unmatched_posting=report['availability'][d].get('unmatchedRefundPosting')))
    for row in days:
        row['available']=report['availability'][row['day']]
        cutoff=report.get('cashCheckAsOf')
        if cutoff and cutoff[:10]==row['day']:row['cashCheckAsOf']=cutoff
        if inc.get(row['day'],{}).get('refundGap'):
            row['available']['debits']=False
            if inc[row['day']].get('refundConflict'):
                row['available']['refunds']=False
        elif row['day']==report.get('refundReportPending'):
            row['refundReportPending']=True
        if row['day'] < report['last'] and row['reportedRefundOrders'] is None:
            row['refund']=row['debited']=row['beforeCost']=row['profit']=None
            row['available'].update(debits=False,refunds=False)
            if '退款日报单数待核' not in row['gaps']:row['gaps'].append('退款日报单数待核')
        proof=report.get('saleTotals',{}).get(row['day'])
        row['available']['dealEvidence']=bool(proof and proof==(row['detailOrders'],row['income']))
        row['available']['paymentProof']=row['payment']['verified'] or row['payment'].get('settlementVerified',False)
        if row['orderSource'] in ('交易日报','待核','支付与成交分列'):
            row['available']['orders']=False
        if not row['available']['orders'] and row['day']<report['last'] and row['reportedOrders']!=row['orders']:
            row['incomeEstimated']=True
    disputed=refund_conflict_rows(tables,data)
    disputed.update(sn for group in data['incremental'].get('saleConflicts',{}).values() for sn in group)
    disputed.update(report['disputedOrders'])
    offsets=confirmed_offsets(days,inc,tables['returns']['rows'],disputed)
    missing_refunds=refund_views(days,tables,offsets=offsets,prior_coupons=report.get('priorCouponClaims'))
    tables['adproducts']=ad_tables(folder,mid,report,days,today=report['last'])
    ad_split={day['day']:[day.get('marketingSpend'),day.get('settlementCoupons')] for day in days}
    tables['ads']['fields'].extend(['总营销花费¥','其中结算券花费¥'])
    for line in tables['ads']['rows']:
        line.extend(ad_split.get(line[0],[None,None]))
    for day,entry in zip(days,daily,strict=True):
        reconciliation_rules.certify(day,report['last'])
        audit_book.compare(day)
        operations_status.guard_closed_profit(day,report['last'])
        if day['accounting']['replay']=='conflict':
            note=day['profitPendingReason']
            entry[1]=day['audit']=note if entry[1]=='核心核验通过' else entry[1]+'；'+note
    data['costConflicts']=audit_book.conflicts
    tables['payments']=payment_table(days)
    care=data['incremental'].get('care',{})
    tables['care']=dict(title='售后核算',fields=aftercare.FIELDS,rows=[r for r in care.get('rows',[])
        if report['first']<=r[0]<=report['last']])
    signatures=care.get('signatures',{})
    tables['care']['signatures']={r[1]:signatures[r[1]] for r in tables['care']['rows'] if r[1] in signatures}
    tables['care']['zeroReturns']=care.get('zeroReturns') is True
    tables['care']['zeroReships']=care.get('zeroReships') is True
    tables['care']['defaulted']=sorted(set(care.get('defaulted',())).intersection(tables['care']['signatures']))
    tables['expenses']=expense_table(tables['cash']['rows'],days,inc)
    # expense_table populates the two posting-date totals for this comparison.
    for day in days:
        day['refundTiming']=refund_timing(day,report.get('refundTiming',{}).get(day['day']))
    # These are independent views of existing sales and cash entries, never new profit inputs.
    import marketing_subsidies
    import refund_analysis
    tables.update(marketing_subsidies.build(days,tables))
    tables.update(refund_analysis.build(days,tables,report['refundFacts'],conflicts=disputed,
                                        reductions=report.get('receivableRefunds')))
    # Retain private identifiers only in the internal cache, not in the summary.
    data['orderCheckConflicts']=disputed
    data['priorReceipts']=report.get('priorReceipts',{})
    data['verifiedOffsets']=offsets
    state={}
    fp=folder/'sync-status.json'
    if fp.is_file():
        try:
            info=json.loads(fp.read_text(encoding='utf8'))
            state={k:info.get(k) for k in ('busy','ok','message','finished','failed','revision','waiting')}
        except (ValueError,OSError):pass
    latest=sorted(tables['balance']['rows'],key=lambda x:(x[0],x[1]),reverse=True)
    backlog,tables['aging']=operations_status.backlog(tables['pending'],report['last'])
    # A review list is not the provider's settlement balance.
    summary=dict(label=label,days=days,accountingRules=reconciliation_rules.catalog(),first=report['first'],today=report['last'],
                 coverage=report['coverage'],stamps=report['stamps'],warnings=report['warnings'],
                 sync=state,stamp=data['incremental']['stamp'],balance=latest[0] if latest else None,
                 unposted=backlog,
                 carePending=sum('待核' in x[9] or '重新核对' in x[9] for x in tables['care']['rows']),
                 missingRefunds=missing_refunds,
                 missingSku=sum(x[18]=='待核' for x in tables['returns']['rows']))
    summary['inspection']=operations_status.inspect_period(days,report['first'],report['last'])
    summary['home']=operations_status.home_release(days,report['first'],report['last'])
    tables['sources']=operations_status.source_health(folder,mid,summary,
        adjustments=report.get('adjustmentProducts',()),unpublished=report.get('unpublishedProducts',()))
    summary['signals']=operations_status.signals(summary,tables,offsets=offsets)
    summary['reconciliation']=reconciliation_review.review(folder,mid,days,tables,report['last'])
    return summary,tables,data


def expense_table(cash_rows,days,inc):
    totals=defaultdict(Counter)
    for x in cash_rows:
        d,cat,amount=x[0],x[3],x[4]
        if type(amount) is not int:continue
        key={'技术服务费':'fee','技术服务费返还':'back','退款退券':'coupon','售后补偿':'service',
             '消费者体验提升计划':'experience','平台补贴汇入':'subsidy','平台补贴退回':'subsidyReturn',
             '申诉补回':'credit','平台运费补贴与服务费':'freight','平台活动服务费':'event',
             '订单分账支出':'split'}.get(cat)
        if cat.startswith('平台扣款'):key='penalty'
        if cat.startswith('经营服务费'):key='business'
        if cat.startswith(('未分类','服务消费')):
            key='unknown'
            totals[d]['unresolvedCredit' if amount>0 else 'unresolvedDebit']+=amount
        if key:totals[d][key]+=amount
        if cat=='订单退款':totals[d]['principal']+=amount
        if cat=='售后补偿' and len(x)>7 and x[7]=='售后费用-运费补偿':totals[d]['shipping']+=amount
    rows=[]
    for row in days:
        d=row['day']
        detail=inc.get(d,{})
        known=not detail.get('billConflict') and (detail.get('bill_ready') or detail.get('unclassified'))
        parts=totals[d]
        for field,key in (('serviceDebit','service'),('shippingCompensation','shipping'),
                          ('cashRefund','principal'),('cashRefundCoupon','coupon')):
            row[field]=-parts[key] if detail.get('bill_ready') else None
        values=[parts[k] if known else None for k in ('fee','back','coupon','penalty','service','freight','event','credit','business','unknown')]
        if parts['unresolvedCredit'] and parts['unresolvedDebit']:
            values[-1]=None  # Opposite signs must not net to a misleading zero.
        status=('当日增量，待结账' if detail.get('provisional') else '已核账单') if detail.get('bill_ready') else (
                '增量与流水待核' if detail.get('billConflict') else '用途待核' if detail.get('unclassified') else '资金未齐')
        rows.append([d,*values,row['fee'],row['other'],status,
                     parts['experience'] if detail.get('bill_ready') else None,
                     parts['subsidy'] if detail.get('bill_ready') else None,
                     parts['shipping'] if detail.get('bill_ready') else None,
                     parts['subsidyReturn'] if detail.get('bill_ready') else None,
                     parts['unresolvedCredit'] if known else None,parts['unresolvedDebit'] if known else None,
                     parts['split'] if detail.get('bill_ready') else None])
    return dict(fields='日期 技术服务费¥ 服务费返还¥ 退券¥ 平台扣款¥ 售后补偿¥ 平台运费补贴与服务费¥ 活动服务¥ 申诉补回¥ 经营服务费¥ 待分类¥ 平台净费用¥ 其他经营净扣款¥ 核验 消费者体验提升计划¥ 平台补贴汇入¥ 售后补偿中运费补偿¥ 平台补贴退回¥ 待分类收入¥ 待分类支出¥ 订单分账支出¥'.split(),rows=rows)


def item_tables(folder,mid,tables,data):
    from profit_import import UNDATED
    from receivable_check import missing_success
    sales={str(x['sn']):x for x in data['sales'] if x.get('sn')}
    disputed={sn for keys in data['incremental'].get('saleConflicts',{}).values() for sn in keys}
    pending_refunds=set(data['incremental'].get('pendingRefundOrders',()))
    pending_compensation=set(data.get('pendingCompensation',()))
    orders=tables['orders']['rows']
    checked={x[1] for x in orders}
    lines=[]
    names={}
    with closing(sqlite3.connect((folder/'pdd.db').resolve().as_uri()+'?mode=ro',uri=True)) as db:
        available={x[0] for x in db.execute("select name from sqlite_master where type='table'")}
        if 'detail_goods' in available:
            names={str(k):v for k,v in db.execute('select goods_id,goods_name from detail_goods where mall_id=?',(mid,))}
        if 'detail_promotion' in available:
            for d,gid,ad,title,cost,revenue,count,views,clicks in db.execute(
                """select date,goods_id,ad_id,ad_name,spend_yuan,gmv_yuan,order_count,impressions,clicks
                from detail_promotion where mall_id=? order by date desc""",(mid,)):
                lines.append([d,str(gid or ''),str(ad),title,yuan(cost),yuan(revenue),count,views,clicks])
    for x in sales.values():
        if x.get('goods_id') and x.get('goods'):names[str(x['goods_id'])]=x['goods']
    extra=[]
    for x in sales.values():
        if x.get('sn') not in checked and x.get('day') and (x.get('status')=='成交估算' or x.get('sn') in disputed):
            extra.append([x['day'],x['sn'],x.get('goods_id'),x.get('sku'),x.get('qty'),None,None,None,
                          x.get('income'),'账本成交待核' if x['sn'] in disputed else '成交估算','待官方报表'])
    purchased=defaultdict(list)
    for x in orders+extra:
        purchased[x[1]].append(x)
    from cost_book import Rates
    rates=Rates(data['costs'],data.get('costSettings'),isolate_conflicts=True)
    orderRows=[]
    components=[]
    exempt=data['incremental'].get('care',{}).get('exempt',{})
    pending_cost=set(data['incremental'].get('care',{}).get('pendingCostOrders',()))
    associated=defaultdict(list)
    for case in data['incremental'].get('care',{}).get('rows',[]):
        associated[case[2]].append(case)
    reported=defaultdict(list)
    for case in tables.get('returns',{}).get('rows',[]):
        if case[10]=='退款成功':reported[case[2]].append(case)
    # Compensation is an order expense, never a principal refund. A cash entry
    # may lack a claim ID, so attach it once per order, not once per refund.
    compensation=defaultdict(list)
    refund_postings=set()
    for tx in tables.get('cash',{}).get('rows',[]):
        if tx[2] and tx[3]=='售后补偿':compensation[tx[2]].append(tx)
        if tx[2] and tx[3] in ('订单退款','退款退券','售后补偿'):refund_postings.add(tx[2])
    flows=data['incremental'].get('days',{})
    coupons=order_coupons(tables)
    for x in orders+extra:
        d,sn,gid,sku,qty=x[:5]
        sale=sales.get(str(sn),{})
        unique=len(purchased[sn])==1
        label=names.get(str(gid)) or sale.get('goods') or str(gid or '未关联商品')
        spec=sale.get('spec') if unique else None
        bundle=rates.bundle(sn,sku,d,qty) if unique else None
        if bundle and sn not in disputed:
            products={i['goods_id'] for i in bundle['items']}
            for i in bundle['items']:
                if i['goods']:names.setdefault(i['goods_id'],i['goods'])
                components.append([d,sn,i['goods_id'],i['sku'],i['goods'],i['spec'],i['qty']])
            if len(products)==1:
                gid=next(iter(products))
                label=names.get(gid) or gid
                spec='整单 · '+'、'.join(f"{i['spec']}（SKU {i['sku']}）×{i['qty']}" for i in bundle['items'])
            else:
                label='整单 · '+'、'.join(f"{i['goods'] or i['goods_id']} {i['spec']}（SKU {i['sku']}）×{i['qty']}" for i in bundle['items'])
        if not d and x[9] in UNDATED:
            # Preserve evidence of payment, without implying a completed sale,
            # a merchant debit, a zero margin or a missing SKU cost.
            if sn in pending_refunds or sn in refund_postings:
                reason='未成交，售后扣账待核'
            elif sn in disputed or sale.get('day'):
                reason='未成交，成交状态待核'
            else:
                reason='未成交，不计实收及售后损失'
            orderRows.append([d,sn,str(gid or ''),str(sku or ''),label,sale.get('spec') if unique else None,qty,
                              *(x[5:8] if unique else [None]*3),None,None,x[9],reason,None,None,None,reason,None,None,None])
            continue
        cost,waived=rates.sale_cost(sn,sku,d,qty,x[8],exempt,official=x[9]!='成交估算') if unique else (None,False)
        cost_conflict=sn in data.get('costConflicts',()) or (cost is None and rates.price_conflict(sn,sku,d,qty))
        if sn in pending_cost or sn in disputed or cost_conflict:cost=None
        claims=associated[sn]
        refunds=[r for r in claims if r[4]=='退款成功']
        evidence=reported[sn]
        by_ref={r[1]:r for r in refunds}
        aligned=(unique and len(by_ref)==len(refunds) and len({r[1] for r in evidence})==len(evidence)
                 and (bool(refunds) or not any(missing_success(status,None) for status in (x[9],sale.get('status'))))
                 and all(r[1] in by_ref and (len(r)<=16 or r[16]) for r in evidence))
        def matched_sum(i,*,aligned=aligned,refunds=refunds,by_ref=by_ref,evidence=evidence):
            if (not aligned or any(type(r[i]) is not int for r in refunds)
                    or any(r[i+1]!=by_ref[r[1]][i] for r in evidence)):return None
            return sum(r[i] for r in refunds)
        principal,coupon=matched_sum(5),matched_sum(6)
        if sn in coupons:
            verified=(principal is not None and len(evidence)==len(refunds)>1 and
                      all(r[7] is None and '同单退券待分配' in (r[14] or '')
                          and by_ref[r[1]][6] is None for r in evidence))
            coupon=sum(tx[2] for tx in coupons[sn]) if verified else None
        if sn in pending_refunds:
            # A cash debit can precede the successful case import. Do not
            # infer zero from an empty claim list or charge a guessed amount.
            principal=coupon=None
        offset=None
        settling=(x[10]==SETTLING_NOTE and all(r[14]==SETTLING_NOTE for r in evidence))
        if (aligned and len(evidence)==len(refunds)>0 and (sn not in refund_postings or settling)
                and sn not in coupons and sn not in disputed and x[10] in ('已冲减应收，等待资金结算',SETTLING_NOTE)
                and all(verified_offset(r,data.get('verifiedOffsets')) for r in evidence)
                and type(x[6]) is int and sum(r[5] for r in evidence)<x[6]):
            offset=sum(r[5] for r in evidence)
        service=compensation[sn]
        paid=(-sum(tx[4] for tx in service) if unique and sn not in pending_compensation and all(type(tx[4]) is int and tx[4]<0
               and flows.get(tx[0],{}).get('bill_ready') for tx in service) else None)
        pending=paid is None or any('待核' in r[9] or '重新核对' in r[9]
                or (r[3] in ('退货待核','退货或取回','补寄') and type(r[8]) is not int)
                or (r[3] in ('退货待核','退货或取回') and type(r[7]) is not int) for r in claims)
        net=None if pending else paid+sum((r[8] or 0)-(r[7] or 0) for r in claims)
        reason=(SALE_CONFLICT if sn in disputed else '多商品分摊待核' if not unique else
                '商品成本与明细复算不符' if cost_conflict else
                '发货前退款履约凭据待核' if sn in pending_cost else
                '已冲减应收，缺商品成本' if offset and cost is None else
                '已冲减应收，售后成本待核' if offset and pending else
                SETTLING_NOTE if offset and settling else '退款已冲减应收，等待资金结算' if offset else
                '退款或退券扣账待核' if sn in pending_refunds else '退款扣账待核' if principal is None else
                '退券扣账待核' if coupon is None else '售后补偿待核' if paid is None else
                '售后成本待核' if pending else '发货前全额退款' if waived else
                '缺商品成本' if cost is None else '退券按整单扣一次' if sn in coupons else
                '含当日补偿预估' if any(flows.get(tx[0],{}).get('provisional') for tx in service) else
                '已核关联扣账' if claims or service else '无已知退款')
        if sn in rates.supplements:
            reason+=(' · 补差价按元计量' if rates.links.get(str(gid),{}).get('denomination')==100 else ' · 补差价按分计量')
            if rates.anchor_gap(sku,d,exempt):
                reason+='，原计费单已发货前全退，请重新确认一次性成本归属'
            if cost is not None and not waived and rates.orders.get(sn,{}).get('charge')=='once':
                reason+='，本 SKU 一次性成本计入此单'
        income=x[8] if unique and sn not in disputed else None
        deduction=offset if offset else (principal+coupon if type(principal) is int and type(coupon) is int else None)
        margin=(income-cost-deduction-net if all(type(v) is int for v in
                (income,cost,deduction,net)) else None)
        orderRows.append([d,sn,str(gid or ''),str(sku or ''),label,spec,qty,
            x[5] if unique else None,x[6] if unique else None,x[7] if unique else None,
            income,cost,x[9],x[10],principal,coupon,net,reason,paid,margin,offset])
    def table(fields,rows):
        return dict(fields=fields.split(),rows=rows)
    items=table('成交日 订单号 商品ID SKU 商品名称 规格 件数 商品总价¥ 买家实付¥ 平台优惠¥ 订单实收¥ 商品成本¥ 订单状态 回款核验 关联扣账¥ 退券¥ 售后净成本¥ 核算说明 其中售后补偿¥ 商品毛利¥ 应收冲减¥',orderRows)
    if rates.supplements:
        items['supplements']=sorted(r[1] for r in orderRows if r[1] in rates.supplements)
        if rates.links:items['denominations']={k:r['denomination'] for k,r in rates.links.items()}
    return dict(items=items,
                components=table('成交日 订单号 商品ID SKU 商品名称 规格 件数',components),
                campaigns=table('日期 商品ID 推广ID 计划名称 花费¥ 归因成交额¥ 成交单数 展现量 点击量',lines),
                catalog=table('商品ID 商品名称',list(names.items())))


# One shop per cache entry. Never reuse a snapshot after a sync or a calendar rollover.
_cache={}
# Prepared reports hold only the summary, never the order tables or cost history.
_prepared=OrderedDict()
PREPARED_LIMIT=64
_lock=threading.RLock()
_gates=defaultdict(threading.Lock)
STABLE_SECONDS=15*60
RECHECK_SECONDS=45


def fingerprint(folder):
    files=('pdd.db','pdd.db-wal','collection.db','collection.db-wal','incremental-v1.json',
           'incremental-status.json','sync-status.json','health.json',aftercare.DB)
    def signature(path):
        try:
            stat=path.stat()
            return stat.st_dev,stat.st_ino,stat.st_mtime_ns,stat.st_ctime_ns,stat.st_size
        except FileNotFoundError:return None
    # The daily report, scheduled sync and ad review change even without a write.
    now=dt.datetime.now(TZ)
    phase=sum(now.time()>=t for t in (dt.time(3),dt.time(5),dt.time(11,35)))
    return (str(now.date()),phase,*(signature(folder/name) for name in files),
            signature(folder/(aftercare.DB+'-wal')),signature(folder.parent/'registry.db'),
            signature(folder.parent/'registry.db-wal'))


def _ttl(info):
    status=info.get('sync') or {}
    stable=status.get('ok') is True and not any(status.get(k) for k in ('busy','waiting','failed'))
    return STABLE_SECONDS if stable else RECHECK_SECONDS


def _reusable(hit,sig):
    return bool(hit and hit[0]==sig and time.monotonic()-hit[1]<=_ttl(hit[2]))


def _summary_hit(key,sig):
    with _lock:
        hits=(_cache.get(key),_prepared.get(key))
    return max((hit for hit in hits if _reusable(hit,sig)),key=lambda h:h[1],default=None)


def prepare_summary(folder,mid,label,sig):
    """One background attempt. Never wait behind a request or cache a changing book."""
    folder=Path(folder).resolve()
    key=(str(folder),int(mid),label)
    with _lock:gate=_gates[key]
    if not gate.acquire(blocking=False):return None
    try:
        if fingerprint(folder)!=sig:return None
        hit=_summary_hit(key,sig)
        now=time.monotonic()
        if hit and hit[1]+_ttl(hit[2])-now>15:
            return hit[1]+_ttl(hit[2])-15
        with payment_reconciliation.shared_read(folder,int(mid)):
            info,_,_=build(folder,int(mid),label)
        if info.get('sync',{}).get('busy') or fingerprint(folder)!=sig:return None
        created=time.monotonic()
        with _lock:
            _prepared[key]=(sig,created,info)
            _prepared.move_to_end(key)
            if len(_prepared)>PREPARED_LIMIT:_prepared.popitem(last=False)
        return created+_ttl(info)-15
    finally:
        gate.release()


def _snapshot(key,sig):
    return sha256(repr((key,sig)).encode()).hexdigest()


def report_version(folder,mid,label):
    """Fingerprint only. A cost edit can change a report without a new sync job."""
    folder=Path(folder).resolve()
    return _snapshot((str(folder),int(mid),label),fingerprint(folder))


def _summary_view(info,snapshot):
    # Keep diagnostic totals in the calculation only. A client which reads
    # the raw value must never mistake an unconfirmed closed day for profit.
    view=dict(info,snapshot=snapshot)
    if 'days' in info:
        view['days']=[reconciliation_rules.display_day(row,info.get('today')) for row in info['days']]
    return view


def cached_summary(folder,mid,label):
    """Only complete, published summaries may skip the workspace's rebuild queue."""
    folder=Path(folder).resolve()
    key=(str(folder),int(mid),label)
    sig=fingerprint(folder)
    hit=_summary_hit(key,sig)
    if not hit:return None
    info=_summary_view(hit[2],_snapshot(key,sig))
    return info if fingerprint(folder)==sig else None


def fetch(folder,mid,label,section,window=None,*,question=''):
    folder=Path(folder).resolve()
    if section=='history':
        from job_history import read
        return read(folder)
    key=(str(folder),int(mid),label)
    with _lock:gate=_gates[key]
    with gate:
        # A collector may commit between reading the two stores. Retry only the read,
        # checking the lazy order breakdown against the same generation as the totals.
        for attempt in range(3):
            sig=fingerprint(folder)
            if section=='summary':
                hit=_summary_hit(key,sig)
                if hit and fingerprint(folder)==sig:return _summary_view(hit[2],_snapshot(key,sig))
                if hit:continue
            with _lock:hit=_cache.get(key)
            if not _reusable(hit,sig):
                with payment_reconciliation.shared_read(folder,int(mid)):
                    info,tables,data=build(folder,int(mid),label)
                hit=(sig,time.monotonic(),info,tables,data,{})
            _,created,info,tables,data,extra=hit
            if section in ('orderchecks','export') and 'orderchecks' not in tables:
                import order_checks
                tables['orderchecks']=order_checks.build(info['days'],tables,today=info['today'],
                                                         conflicts=data.get('orderCheckConflicts',()),
                                                         prior=data.get('priorReceipts'))
            if section in ('items','export','decisions') and not extra:
                extra=item_tables(folder,int(mid),tables,data)
                hit=(sig,created,info,tables,data,extra)
            if section in ('decisions','stock'):
                import decisions
                stock=decisions.stock_table(folder,mid)
                if section=='decisions':
                    import operator_analysis
                    items=extra['items']['rows']
                    supplements=set(extra['items'].get('supplements',()))
                    excluded={(r[2],r[3]) for r in items if r[1] in supplements}
                    goods=[r for r in stock['rows'] if (r[1],r[2]) not in excluded]
                    analysis=decisions.analyze(info,tables,items,goods,window,
                                               offsets=data['verifiedOffsets'],supplements=supplements)
                    operator_analysis.extend(analysis,folder,int(mid),info,items,goods,question,supplements=supplements)
            if fingerprint(folder)!=sig:
                if attempt<2:time.sleep(.12*(attempt+1))
                continue
            with _lock:
                if key not in _cache and len(_cache)>=12:_cache.pop(next(iter(_cache)))
                _cache[key]=hit
            break
        else:raise ValueError('采集正在更新，稍后刷新')
        if section in ('summary','items','returns'):
            # Stable across cache expiry, but different after a write, day or shop change.
            # Do not expose local directory names or individual file metadata.
            snapshot=_snapshot(key,sig)
            if section=='summary':return _summary_view(info,snapshot)
            returns=refund_table(tables['returns'],data.get('verifiedOffsets',{}),snapshot)
            if section=='returns':return returns
            from refund_analysis import prevention_check
            reasons={str(r[11] or '').strip() or '原因未提供' for r in tables['returns']['rows']
                     if r[10]=='退款成功'}
            return {'causeAdvice':{reason:prevention_check(reason) for reason in sorted(reasons)},
                    **extra,'returns':returns,**{k:tables[k] for k in ('traffic','goods','products','adproducts')},
                    'snapshot':snapshot}
        if section=='stock':return stock
        if section=='decisions':return dict(analysis,snapshot=_snapshot(key,sig))
        if section=='export':
            from merchant_archive import package
            returns=refund_table(tables['returns'],data.get('verifiedOffsets',{}),None)
            return package(info,{**tables,'items':extra['items'],'components':extra['components'],'returns':returns})
        if section in tables:return tables[section]
        raise ValueError('未找到数据表')
