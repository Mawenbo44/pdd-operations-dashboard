"""One shop, one source snapshot. Explanations never create balancing entries."""
from collections import Counter, defaultdict
from profit_calc import ORDER_COST_GAP, SUPPLEMENT_COST_GAP
from contextlib import closing
import datetime as dt
from pathlib import Path

from receivable_check import OPEN_PAID,OPEN_RETURN,OPEN_PARTIAL
from business_ledger import connect
from profit_import import NO_DEAL_REFUND

FIELDS='日期 类别 状态 核对依据 金额/笔数 处理建议'.split()


def money(v):
    if type(v) is not int:return '待核'
    return ('−' if v<0 else '')+f'¥{abs(v)//100}.{abs(v)%100:02d}'


def review(folder,mid,days,tables,today):
    from product_payment_check import explain
    notes=explain(folder,mid,days)
    targets={r['day']:r['payment'] for r in days if r['day']<today
             and r.get('payment',{}).get('orderDelta')==0 and r['payment'].get('amountDelta')}
    if targets and (Path(folder)/'collection.db').is_file():
        with closing(connect(folder,True)) as db:
            db.execute('begin')
            if db.execute("select 1 from sqlite_master where type='table' and name='payment_orders'").fetchone():
                paid=db.execute("""select sn,substr(paid_at,1,10),substr(deal_at,1,10),status,buyer,platform,income
                         from payment_orders where mid=? and substr(paid_at,1,10) between ? and ?""",
                                (mid,min(targets),max(targets)))
                for d,msg in payments_to_cash(targets,paid,tables['receipts']['rows']).items():
                    notes[d]=notes.get(d,'')+msg
    return details(days,tables,today,notes)


def payments_to_cash(targets,orders,receipts):
    """Independently explain a pay-day population, without netting different orders."""
    cash=defaultdict(Counter)
    invalid=set()
    for r in receipts:
        if len(r)<10 or not r[9].startswith('一致') or r[8]!=0 or type(r[4]) is not int:
            invalid.add(r[1])
        else:
            cash[r[1],r[2]][r[3]]+=r[4]
    groups=defaultdict(Counter)
    skipped=set()
    for sn,d,deal,status,buyer,platform,income in orders:
        if d not in targets:continue
        if any(type(v) is not int or v<0 for v in (buyer,platform,income)) or income!=buyer+platform:
            skipped.add(d)
            continue
        g=groups[d]
        g['amount']+=income
        g['n']+=1
        if not deal and status==NO_DEAL_REFUND:
            g['cancelled']+=1
            g['discount']+=platform
        elif deal and sn not in invalid and (sn,deal) in cash:
            lines=cash[sn,deal]
            if lines['订单回款']==buyer and lines['优惠券补贴']==platform:g['verified']+=1
    notes={}
    for d,g in groups.items():
        p=targets[d]
        if d in skipped or (g['n'],g['amount'])!=(p['paidOrders'],p['paidAmount']):continue
        unresolved=g['n']-g['verified']-g['cancelled']
        msg=f"其中 {g['verified']} 笔成交的实付和补贴分别与回款相符。"
        if g['cancelled']:
            msg+=f"{g['cancelled']} 笔未成交退款，涉及平台优惠 {money(g['discount'])}。"
            if g['discount'] and g['discount']==p['amountDelta']:
                msg+='优惠合计与差额同额，尚无逐笔日报依据。'
        if unresolved:msg+=f'另有 {unresolved} 笔回款或状态待核。'
        notes[d]=msg
    return notes


def details(days,tables,today,products):
    from collection_report import AD_REVIEW_PENDING
    rows=[]
    def lines(k):return tables.get(k,{}).get('rows',[])
    def add(d,category,status,proof,value,next_step):
        rows.append([d,category,status,proof,value,next_step])

    claims=defaultdict(list)
    for r in lines('returns'):
        if r[10]=='退款成功':claims[r[16] or r[0]].append(r)
    cash_orders={r[2] for r in lines('cash') if r[3] in ('订单回款','优惠券补贴')}
    vouchers=defaultdict(list)
    for r in lines('ordercoupons'):vouchers[r[0]].append(r)
    delays=defaultdict(list)
    for r in lines('pending'):
        if r[0]:delays[r[0],r[11],r[6] or r[5] or '状态待核'].append(r)
    pending={r[1]:r for r in lines('pending')}
    managed={r[0] for r in lines('adproducts') if r[3]=='全店托管' and r[4] is None}
    costs=Counter(r[0] for r in lines('care') if '待核' in r[9] or '重新核对' in r[9])
    reships=Counter(r[0] for r in lines('care') if r[3]=='补寄' and r[9]=='补寄日期与额外成本待核')
    unknown=defaultdict(list)
    for r in lines('cash'):
        if r[3].startswith(('未分类','服务消费')):unknown[r[0]].append(r)

    for day in days:
        d=day['day']
        if d>=today:continue
        a=day['available']
        if day.get('accounting',{}).get('replay')=='conflict':
            add(d,'明细复算','待核',day['profitPendingReason'],'利润未计入',
                '系统将按原始明细重新核验。保留原始凭据，差额不作调整。')
        p=day.get('payment') or {}
        if p.get('settlementVerified') and day.get('accounting',{}).get('paymentBasis')=='settlement':
            add(d,'支付','已核实',p['reason'],f"订单与回款差额 {money(p['receiptDelta'])}",
                f"日报 {money(p['reportedAmount'])}，支付明细 {money(p['paidAmount'])}。按已核实收核算。")
        elif not p.get('verified'):
            if p.get('amountDelta') is not None and p.get('orderDelta') is not None:
                msg=(f"支付日订单 {p['paidOrders']} 笔，实付加平台优惠 {money(p['paidAmount'])}。"
                     f"日报 {p['reportedOrders']} 笔，{money(p['reportedAmount'])}。")
                if p.get('orderDelta')==0 and p.get('amountDelta'):
                    msg+=products.get(d,'笔数相同，金额统计范围仍需平台确认。')
                elif not p['orderDelta'] and not p['amountDelta']:
                    msg+=p.get('reason','')
                add(d,'支付','待核',msg,f"明细减日报 {money(p['amountDelta'])}，{p['orderDelta']:+d} 笔",
                    '系统将复查支付时间、平台优惠和成交状态。差额不作收入或损失。')
            else:
                add(d,'支付','缺资料',p.get('reason') or '日报或支付订单未齐。','待核',
                    '等待日报更新并补采含支付时间的订单报表。')
        elif p.get('marketingDiscount') and p.get('remainingDelta')==0:
            add(d,'支付','已解释',f"日报 {money(p['reportedAmount'])}，减商家营销优惠 {money(p['marketingDiscount'])}，"
                f"等于支付明细 {money(p['paidAmount'])}。成交日实收 {money(day.get('income'))}。",'核对后差额 ¥0.00','按商家实收核算，优惠不重复扣除。')
        elif any(p.get(k) for k in ('priorPaid','laterDeals','noDealRefunds')):
            add(d,'支付','已解释',f"当日支付后续成团 {p['laterDeals']} 笔，未成交退款 {p['noDealRefunds']} 笔，"
                f"此前支付当日成团 {p['priorPaid']} 笔。",f"支付 {p['paidOrders']} 笔，成交 {day['detailOrders']} 笔",
                '支付日看转化，成交日核收入。未成交退款不重复扣减。')
        if a.get('dealConflict') or not a.get('dealEvidence'):
            conflict=a.get('dealConflict')
            add(d,'成交','待核' if conflict else '缺资料',
                '成交订单、商品规格、件数或逐单实收冲突。' if conflict else '缺少已核成交明细。','实收待核',
                '系统在补采后按订单号核实，收入按成交日归属。')
        if not a.get('bills'):
            add(d,'账单','缺资料','资金流水尚未完整核验。','待核','补采当日资金，等待整日账单核齐。')
        group=claims[d]
        # Only show included vouchers for the exact cases linked by refund_views.
        # The same-day aggregate can contain both inclusive and exclusive amounts.
        included=[r for r in group if r[16]==d and r[20] and r[-1]=='售后金额含退券'
                  and all(type(r[i]) is int for i in (5,6,7)) and r[7]>0 and r[5]==r[6]+r[7]]
        if included:
            total,principal,coupon=(sum(r[i] for r in included) for i in (5,6,7))
            add(d,'退券','已解释',f'{len(included)} 笔售后原值 {money(total)} 已包含退券。'
                f'其中资金退款本金 {money(principal)}，退券 {money(coupon)}。',
                '原值含券 '+money(coupon),'只对这几笔拆分，退款按本金核算，退券在资金日单列一次。')
        if day.get('receivableRefund'):
            cutoff=day.get('receivableAsOf')
            note=f"已核至 {cutoff[:16].replace('T',' ')}，等待新账单。" if cutoff else ''
            add(d,'退款','已解释','已发货未回款的部分退款，按退款成功日冲减应收，实际资金流水单独核对。'+note,
                '冲减应收 '+money(day['receivableRefund']),'资金结算后核销，不重复扣减。')
        if not a.get('debits') or not a.get('refunds') or a.get('unmatchedRefundPosting'):
            missing=[r for r in group if r[6] is None]
            no_receipt=sum(r[2] in pending and r[2] not in cash_orders and pending[r[2]][3] is None for r in missing)
            msg=f"日报退款 {money(day.get('reportedRefund'))}，成功售后原值 {money(day.get('detailRefund'))}。"
            if missing:msg+=f'{len(missing)} 笔退款未核实本金。'
            if no_receipt:msg+=f'{no_receipt} 笔原单也未见回款。'
            if a.get('unmatchedRefundPosting'):msg+='有扣账未能关联唯一售后。'
            if not missing and not a.get('unmatchedRefundPosting'):
                notes=list(day.get('gaps',()))+day.get('audit','').split('；')
                msg+=next((t for t in notes if '退款' in t or '售后' in t),'核对申请日、成功日及资金覆盖。')
            add(d,'退款','待核' if group or a.get('unmatchedRefundPosting') else '缺资料',msg,'实际承担待核',
                '系统按原单复核成功售后、回款、退款和退券。未核部分不当零，也不按成功金额推定扣款。')
        ambiguous=sum(r[6] is not None and not r[20] for r in group)
        if ambiguous:
            add(d,'退款','按单已核' if a.get('debits') and a.get('refunds') else '待核','同单退款总额可核，扣款编号无法唯一分配到每笔售后。',f'{ambiguous} 笔',
                '按订单核对总额，保留逐笔待分配状态。')
        if vouchers[d]:
            add(d,'退券','按单已核' if a.get('debits') and a.get('bills') else '待核','同一订单存在多笔退款，退券只能核准到原单。',
                f"按单已核 {money(sum(r[2] for r in vouchers[d]))}",'保留订单级退券，避免逐笔重复扣减。')
        for t in day.get('refundTiming') or []:
            # A movement is present on both dates. List it once, on its cash date.
            if t['posted']!=d:continue
            add(d,'跨日扣款','已解释',f"{t['completed']} 售后成功，{d} 资金扣回。",
                f"本金 {money(t['principal'])}，退券 {money(t['coupon'])}",'核算按各自业务日归属，无需补扣。')
        if unknown[d]:
            groups=defaultdict(list)
            for row in unknown[d]:
                direction=('金额不完整' if type(row[4]) is not int or not row[4]
                           else '收入' if row[4]>0 else '支出')
                issue=row[9] if len(row)>9 and row[9] else '未分类流水'
                groups[direction,issue].append(row[4])
            for (direction,issue),values in groups.items():
                amount=sum(values) if all(type(v) is int for v in values) else None
                action=('对照平台服务订单或发票确认用途后归类。' if '服务消费' in issue
                        else '系统按账务类型、项目、描述和收支方向逐笔复核，暂不计入利润。')
                add(d,'费用','待核',f'账单有 {len(values)} 笔{direction}，{issue}。',money(amount),action)
        if day.get('adDelta') is None and AD_REVIEW_PENDING in (day.get('adStatus') or ''):
            add(d,'推广','待核',AD_REVIEW_PENDING+'。','等待复核','等待当日定时复核，暂不重复申请报表。')
        elif not a.get('ads') and day.get('adDelta') is None:
            add(d,'推广','缺资料',day.get('adStatus') or '推广账户或分天报表待核。','差额待核','系统在下次同步时复查推广账户与分天报表。')
        elif day.get('adDelta') not in (None,0):
            add(d,'推广','待核','推广账户与分天报表未核平。',money(day.get('adDelta')),'补采账户流水和分天报表。')
        elif day.get('unassigned'):
            add(d,'推广','已解释' if d in managed and day.get('adStatus')=='部分费用未分商品' else '待核',
                '店铺总额已核。全店托管未披露单品花费。' if d in managed else '店铺总额已核，商品花费合计有差异。',
                '未分商品 '+money(day['unassigned']),'店铺只扣一次。不要按销量摊到单品。')
        elif day.get('adStatus') in ('商品汇总有差异','商品明细待补','推广效果待补'):
            add(d,'推广','缺资料',day['adStatus'],'总额已核','补充分商品推广报表再看归因。')
        gaps=[g for g in day.get('gaps',[]) if g!=SUPPLEMENT_COST_GAP and ('件缺成本' in g or 'SKU 成本' in g)]
        if gaps:add(d,'成本','缺资料','、'.join(gaps),'利润待核','按成交日补充有效的 SKU 成本。')
        if SUPPLEMENT_COST_GAP in day.get('gaps',[]):
            add(d,'成本','缺资料',SUPPLEMENT_COST_GAP,'利润待核','在成本管理中选择补差价计法。平台件数是计价单位，不按实物件数计成本。')
        if ORDER_COST_GAP in day.get('gaps',[]):
            add(d,'成本','缺资料',ORDER_COST_GAP,'利润待核','在成本管理的订单成本中填写实际整单总额。')
        if reships[d] and reships[d]==costs[d]:
            add(d,'售后成本','缺资料','补寄日期与额外成本待核。',f'{reships[d]} 笔',
                '登记补寄日和实际新增的商品、包装与运费，无新增费用填零。')
        elif costs[d]:
            add(d,'售后成本','缺资料','退货回收价值或售后额外成本未核实。',f'{costs[d]} 笔',
                '核对退货入库、补寄及运费，避免重复扣款。')
    for (d,reason,state),group in sorted(delays.items()):
        if d>=today:continue
        age=(dt.date.fromisoformat(today)-dt.date.fromisoformat(d)).days
        reviewed=(age>=15 or '已收货' in state or '确认收货' in state or
                  any(k in reason for k in ('待核','变化','差异','退款')) or
                  any(r[8]=='金额有变化' for r in group))
        if reason in (OPEN_PAID,OPEN_RETURN):
            add(d,'回款','待结算',f'{state}。{reason}。',f'{len(group)} 笔，已见回款 '+money(sum(r[3] for r in group)),
                '日终账单生成后核实，当前金额不计为已结算。')
            continue
        if reason in (OPEN_PARTIAL,'已冲减应收，等待资金结算') and age<15 and all(r[8]=='一致' for r in group):
            add(d,'回款','待结算',f'{state}。{reason}。',f'{len(group)} 笔',
                '核对日终账单和剩余回款，冲减应收不等于已经扣账。')
            continue
        value='金额待核'
        if not reason.startswith('回款凭据待核') and all(type(r[2]) is int for r in group):
            value='原单实收 '+money(sum(r[2] for r in group))
        add(d,'回款','待核' if reviewed else '待结算',f'{state}。{reason}。距成交 {age} 天。',f'{len(group)} 笔，{value}',
            '核对确认收货和资金入账，原单金额不能当作平台待结算余额。')
    rows.sort(key=lambda r:r[0],reverse=True)
    return dict(fields=FIELDS,rows=rows)
