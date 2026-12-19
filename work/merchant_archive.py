"""Single-shop, in-memory export of business reports. No database or browser files."""
import csv
import io
import re
import zipfile


BASE_SHEETS=(
    ('items','成交订单'),('products','商品日报'),('goods','SKU日报'),('trade','交易与流量'),
    ('traffic','商品流量'),('returns','售后明细'),('care','售后核算'),('exceptions','退款复核'),
    ('ads','推广消耗'),('adproducts','商品推广'),('adjustments','推广返款'),
    ('cash','资金流水'),('receipts','订单回款'),('subsidies','优惠对账'),('aging','回款账龄'),
    ('expenses','费用日报'),('balance','余额快照'),('limits','资金限制'),('fundchanges','限制变化'),
    ('moves','提现与划转'),('deposits','保证金'),('daily','逐日核验'),('sources','数据来源'),
    ('ordercoupons','整单退券'),('payments','支付与成交核对'))
ANALYSIS_SHEETS=(
    ('refundstages','退款分类'),('refundlinks','退款订单关联'),
    ('marketing','营销补贴'),('marketingflows','补贴流水'),('orderchecks','逐单对账'))
SHEETS=BASE_SHEETS+ANALYSIS_SHEETS
DAILY='日期 支付金额¥ 订单实收¥ 支付单数 成功退款¥ 核算退款¥ 推广消耗¥ 推广净交易额¥ 平台费用¥ 其他经营净扣¥ 商品成本¥ 经营利润¥ 货款到账¥ 成交单数 核算状态'.split()
KEYS='day gmv income reportedOrders success refund spend adNet fee other cost profit cash detailOrders'.split()
# Retain the first 15 columns, including the original position of 核算状态.
DAILY+='成功退款依据 日报成功退款¥ 日报退款单数 售后成功金额¥ 明细退款订单数 成功售后笔数 已核扣账¥ 关联退券¥ 待核扣账笔数 流水号未分配笔数 资金日退款本金¥ 资金日退券¥ 售后补偿支出¥ 其中运费补偿¥ 申诉补回¥'.split()
REFUND_KEYS='refundBasis reportedRefund reportedRefundOrders detailRefund detailRefundOrders refundCases debited refundCoupon refundPending refundUnallocated cashRefund cashRefundCoupon serviceDebit shippingCompensation cashback'.split()
DAILY+='待分配退券涉及笔数 资金日退券中整单退券¥ 消费者体验提升计划支出¥ 平台补贴汇入¥ 退款中冲减应收¥'.split()
REFUND_KEYS+='unallocatedCouponCases orderCouponCash experienceFee subsidy receivableRefund'.split()
DAILY+='支付核验状态 明细支付单数 支付单数差额 日报支付额¥ 按支付时间订单合计¥ 支付金额差额¥ 商家营销优惠¥ 核对后差额¥'.split()
PAYMENT_KEYS='status paidOrders orderDelta reportedAmount paidAmount amountDelta marketingDiscount remainingDelta'.split()
DAILY+='支付商品总价¥ 支付邮费¥ 满件折扣¥ 满减¥ 同日成团支付额¥ 后续成团支付额¥ 未成团退款支付额¥ 当日付款成交实收¥ 以前付款成交实收¥'.split()
PAYMENT_KEYS+='goodsTotal freight multiDiscount thresholdDiscount sameDayAmount laterDealsAmount noDealRefundAmount sameDayIncome priorPaidAmount'.split()
DAILY+='总营销花费¥ 其中结算券花费¥ 平台补贴退回¥ 应收冲减核对时点 对账规则 处理类别 核对事项'.split()
RECEIPT_FIELDS=['逐单买家回款¥','逐单券入账¥','订单与回款差额¥','未发货全退冲销¥']
DAILY+=RECEIPT_FIELDS
DAILY+=['核算参考','明细复算']
REPLAY={'verified':'逐项相符','beforeCost':'扣成本前相符','open':'当日未结',
        'conflict':'复算不一致','incomplete':'依据未齐'}


def receipt_columns(day):
    payment=day.get('payment') or {}
    proof=payment.get('settledReceipts') or {}
    if ((day.get('accounting') or {}).get('paymentBasis')=='settlement'
            and payment.get('settlementVerified') is True and proof.get('day')==day.get('day')
            and payment.get('receiptDelta')==0):
        return [proof['buyer'],proof['coupon'],payment['receiptDelta'],proof.get('reversed',0)]
    return [None]*len(RECEIPT_FIELDS)


def checks(day,catalog):
    stops=(day.get('accounting') or {}).get('stops',[])
    kinds=[catalog.get('kinds',{}).get(s['kind'],'') for s in stops]
    return [day.get('marketingSpend'),day.get('settlementCoupons'),
            day.get('subsidyReturn'),day.get('receivableAsOf'),catalog.get('version'),
            '、'.join(dict.fromkeys(kinds)), '。'.join(s['reason'] for s in stops)]


def cell(key,v):
    if v is None:return ''
    if key.endswith('¥'):
        if type(v) is not int:raise ValueError('金额格式有误')
        return ('-' if v<0 else '')+str(abs(v)//100)+'.'+str(abs(v)%100).zfill(2)
    if key.endswith('%') and isinstance(v,(int,float)):return f'{100*v:.2f}%'
    text=str(v)
    if (isinstance(v,str) and text.lstrip().startswith(('=','+','-','@'))) or re.fullmatch(r'\d{12,}',text):
        return "'"+text
    return text


def write_csv(archive,name,fields,rows):
    with archive.open(name+'.csv','w') as file,io.TextIOWrapper(file,encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f)
        writer.writerow([k.replace('¥','（元）') for k in fields])
        for row in rows:
            if len(fields)!=len(row):raise ValueError('导出列数有误')
            writer.writerow([cell(k,v) for k,v in zip(fields,row)])


def package(summary,tables):
    start,end=summary['first'],summary['today']
    output=io.BytesIO()
    with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=4) as archive:
        note=(summary['label']+' 经营报表\n'+start+' 至 '+end+'（北京时间，含当日）\n'
              '金额单位为元。空值表示未取得或暂不适用。跨店汇总请先检查逐日核验与数据来源。\n'
              '支付按平台日报，成交与订单实收按成交日，货款到账按入账日，成功退款按退款日。未回款部分退款的应收冲减已含在核算退款内，不代表现金扣款。售后核算按登记日期。\n'
              '支付与成交核对仅在双向核实日分解。支付单数等于同日成团、后续成团与未成交退款之和。成交单数等于同日成团与以前支付当日成团之和。未成交退款不计售后损失。待成交、状态未知、缺支付时间仅用于排查。\n'
              '按支付时间订单合计为用户实付加平台优惠。支付单数差额和支付金额差额均为明细减日报。商家营销优惠逐笔核实后，明细加该优惠与日报核对。利润按实收计算，不补差或重复扣券。\n'
              '逐单回款已核时，付款日订单实收与买家回款、券入账相符。日报原值与订单支付额分别保留，订单与回款差额另列。回款按原单展示，不重复计入收入。\n'
              '成功退款优先取日报，缺少日报金额时展示已采售后明细。退款订单在每天内去重，同单多次售后分别计笔。\n'
              '已核扣账为退款本金，关联退券单列，均按售后完成日归集。核算退款用于店铺利润，退券和售后补偿按资金日计入其他净扣，申诉补回按入账日抵扣。\n'
              '整单退券已包含在资金日退券中，未分配到具体售后时，单笔退券留空，订单毛利仅扣一次。消费者体验提升计划作为支出，平台补贴汇入按到账日冲抵其他净扣，不重复计入订单实收。\n'
              '商品毛利按成交日归集，等于订单实收减商品成本、关联扣账、已核应收冲减、退券和售后净成本。实际扣账后不再扣同一笔冲减。售后净成本含同单补偿与额外成本，减去回收价值。商品毛利未分摊申诉补回、店铺公共费用或推广费。\n'
              '回款账龄仅供核对，不等同于平台待结算金额。未核算的经营利润留空。\n')
        policy=summary.get('accountingRules') or {}
        if policy:
            note+='对账规则 '+policy['version']+'（北京时间）\n'
            note+=''.join('· '+v['label']+'　'+v['basis']+'\n' for v in policy['domains'].values())
            note+=('同日成团、后续成团和未成团退款按支付日核对。当日付款和以前付款的成交实收按成团日核对。'
                   '总营销花费等于推广消耗加结算券花费。结算券按结算日展示，利润只扣推广消耗。'
                   '平台补贴退回列为正数，已计入其他经营净扣。'
                   '应收冲减核对时点标记上次有效账单的观察时间，不代表该日已结清。\n')
        if 'refundstages' in tables or 'refundlinks' in tables:
            note+=('退款分类与订单关联按退款成功日归集，履约阶段以退款成功时的发货和确认收货记录为准。'
                   '同一订单截至该笔退款成功时，累计已核退款本金等于买家实付算全额，低于实付算部分。'
                   '应收冲减按成功退款本金判定部分退款，已核扣账列只计实际扣账。本金超出实付、实付非正数、凭据不足或同日多笔退款顺序不明时，标为待核。\n'
                   '退款订单号按当日店内去重。同一订单可涉及多个分类，合计与各分类不可相加。'
                   '同单优惠及补贴仅供了解订单背景，不可逐笔相加。\n')
        if 'marketing' in tables or 'marketingflows' in tables:
            note+=('订单优惠按成交日统计，优惠券结算与平台补贴汇入分别按入账日统计。订单优惠与到账金额不可相加。'
                   '营销补贴日报中的退回金额列为正数，补贴流水保留收支正负号。以上数据不另计利润。\n')
        components=[r for r in tables.get('components',{}).get('rows',[]) if r[0] and start<=r[0]<=end]
        if components:
            note+=('多规格订单组成只列实际商品、SKU 和件数，可按订单号关联成交订单。'
                   '同一笔实收、成本和毛利只在成交订单中计一次，不分摊到各商品行。\n')
        if 'orderchecks' in tables:
            note+=('逐单对账的核对日取报表期内的成交日。原单不在本期时，取本期首次相关业务日。'
                   '核验状态分为已核对、有差异、待核、待回款、待发布和待日终。已核对仅表示所列截止日的订单与资金凭据相符。'
                   '待日终的订单回款和券入账仅列已见流水，结算差额留空。系统在平台发布或结算后随同步复查。\n'
                   '各差额均为已见流水的绝对值减去对照项。订单回款对照买家实付，券入账对照平台优惠，'
                   '退款扣账与对照本金比较，退券扣账对照应退券。对照本金优先取已核本金，'
                   '未匹配到扣账且售后金额明确不含退券时，取售后金额作为对照。\n'
                   '无订单号的补贴仅列在补贴流水中。即使订单已核对，现有凭据仍无法确认补贴所属的具体活动。\n')
        note+='此文件含经营数据与业务编号，请妥善保存。长编号前的单引号仅用于防止表格软件改变数值。\n'
        archive.writestr('00 说明.txt',note.encode('utf-8-sig'))
        daily=[]
        for day in summary['days']:
            if day.get('profitConfirmed') is False and day['day']<end:
                day=dict(day,profit=None,gaps=[day['profitPendingReason']])
            state='、'.join(day['gaps']) or ('待核算' if day['profit'] is None else '含预估' if day['estimated'] else '已核算')
            daily.append([day.get(k) for k in KEYS]+[state]+[day.get(k) for k in REFUND_KEYS]
                         +[(day.get('payment') or {}).get(k) for k in PAYMENT_KEYS]+checks(day,policy)+receipt_columns(day)
                         +[(day.get('accounting') or {}).get('reference'),
                           REPLAY.get((day.get('accounting') or {}).get('replay'))])
        write_csv(archive,'01 经营日报',DAILY,daily)
        for i,(key,label) in enumerate(BASE_SHEETS,2):
            if key in ('ordercoupons','payments') and key not in tables:continue
            report=tables[key]
            fields=report['fields']
            rows=report['rows']
            if key=='items':rows=[r for r in rows if r[0] and start<=r[0]<=end]
            if key=='care':
                fields=fields[:-1]
                rows=[r[:-1] for r in rows]
            if key=='cash':
                fields=[*fields,'服务消费核对依据']
                reviews=report.get('serviceReviews',{})
                rows=[[*r,reviews.get(r[8],{}).get('memo')] for r in rows]
            write_csv(archive,f'{i:02} '+label,fields,rows)
        if summary.get('reconciliation'):
            review=summary['reconciliation']
            write_csv(archive,'差异明细',review['fields'],[r for r in review['rows'] if start<=r[0]<=end])
        # Fixed numbers survive older snapshots missing individual analyses.
        for i,(key,label) in enumerate(ANALYSIS_SHEETS,len(BASE_SHEETS)+2):
            if key not in tables:continue
            report=tables[key]
            rows=(r for r in report['rows'] if r[0] and start<=r[0]<=end)
            write_csv(archive,f'{i:02} '+label,report['fields'],rows)
        if components:
            write_csv(archive,'32 多规格订单组成',tables['components']['fields'],components)
    return output.getvalue()
