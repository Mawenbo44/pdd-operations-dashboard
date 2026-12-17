"""Single-shop, in-memory export of business reports. No database or browser files."""
import csv
import io
import re
import zipfile


SHEETS=(
    ('items','成交订单'),('products','商品日报'),('goods','SKU日报'),('trade','交易与流量'),
    ('traffic','商品流量'),('returns','售后明细'),('care','售后核算'),('exceptions','退款复核'),
    ('ads','推广消耗'),('adproducts','商品推广'),('adjustments','推广返款'),
    ('cash','资金流水'),('receipts','订单回款'),('subsidies','优惠对账'),('aging','回款账龄'),
    ('expenses','费用日报'),('balance','余额快照'),('limits','资金限制'),('fundchanges','限制变化'),
    ('moves','提现与划转'),('deposits','保证金'),('daily','逐日核验'),('sources','数据来源'),
    ('ordercoupons','整单退券'),('payments','支付与成交核对'))
DAILY='日期 支付金额¥ 订单实收¥ 支付单数 成功退款¥ 核算退款¥ 推广消耗¥ 推广净交易额¥ 平台费用¥ 其他经营净扣¥ 商品成本¥ 经营利润¥ 货款到账¥ 成交单数 核算状态'.split()
KEYS='day gmv income reportedOrders success refund spend adNet fee other cost profit cash detailOrders'.split()
# Retain the first 15 columns, including the original position of 核算状态.
DAILY+='成功退款依据 日报成功退款¥ 日报退款单数 售后成功金额¥ 明细退款订单数 成功售后笔数 已核扣账¥ 关联退券¥ 待核扣账笔数 流水号未分配笔数 资金日退款本金¥ 资金日退券¥ 售后补偿支出¥ 其中运费补偿¥ 申诉补回¥'.split()
REFUND_KEYS='refundBasis reportedRefund reportedRefundOrders detailRefund detailRefundOrders refundCases debited refundCoupon refundPending refundUnallocated cashRefund cashRefundCoupon serviceDebit shippingCompensation cashback'.split()
DAILY+='待分配退券涉及笔数 资金日退券中整单退券¥ 消费者体验提升计划支出¥ 平台补贴汇入¥'.split()
REFUND_KEYS+='unallocatedCouponCases orderCouponCash experienceFee subsidy'.split()
DAILY+='支付核验状态 明细支付单数 支付单数差额 日报支付额¥ 按支付时间订单合计¥ 支付金额差额¥'.split()
PAYMENT_KEYS='status paidOrders orderDelta reportedAmount paidAmount amountDelta'.split()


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
              '支付按平台日报，成交与订单实收按成交日，货款到账按入账日，成功退款按退款日。售后核算按登记日期。\n'
              '支付与成交核对仅在双向核实日分解。支付单数等于同日成团、后续成团与未成交退款之和。成交单数等于同日成团与以前支付当日成团之和。未成交退款不计售后损失。待成交、状态未知、缺支付时间仅用于排查。\n'
              '按支付时间订单合计为用户实付加平台优惠。支付单数差额和支付金额差额均为明细减日报。单数相符时金额仍可能有差，请逐笔核对优惠券与统计口径，差额不作补差入账。\n'
              '成功退款优先取日报，缺少日报金额时展示已采售后明细。退款订单在每天内去重，同单多次售后分别计笔。\n'
              '已核扣账为退款本金，关联退券单列，均按售后完成日归集。核算退款用于店铺利润，退券和售后补偿按资金日计入其他净扣，申诉补回按入账日抵扣。\n'
              '整单退券已包含在资金日退券中，未分配到具体售后时，单笔退券留空，订单毛利仅扣一次。消费者体验提升计划作为支出，平台补贴汇入按到账日冲抵其他净扣，不重复计入订单实收。\n'
              '商品毛利按成交日归集，等于订单实收减商品成本、关联扣账、退券和售后净成本。售后净成本含同单补偿与额外成本，减去回收价值。商品毛利未分摊申诉补回、店铺公共费用或推广费。\n'
              '回款账龄仅供核对，不等同于平台待结算金额。未核算的经营利润留空。\n'
              '此文件含经营数据与业务编号，请妥善保存。长编号前的单引号仅用于防止表格软件改变数值。\n')
        archive.writestr('00 说明.txt',note.encode('utf-8-sig'))
        daily=[]
        for day in summary['days']:
            if day.get('profitConfirmed') is False and day['day']<end:
                day=dict(day,profit=None,gaps=[day['profitPendingReason']])
            state='、'.join(day['gaps']) or ('待核算' if day['profit'] is None else '含预估' if day['estimated'] else '已核算')
            daily.append([day.get(k) for k in KEYS]+[state]+[day.get(k) for k in REFUND_KEYS]
                         +[(day.get('payment') or {}).get(k) for k in PAYMENT_KEYS])
        write_csv(archive,'01 经营日报',DAILY,daily)
        for i,(key,label) in enumerate(SHEETS,2):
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
    return output.getvalue()
