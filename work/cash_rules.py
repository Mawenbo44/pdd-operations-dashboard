"""Signed PDD postings. Same decision for the cash table and the profit ledger.

A label alone is not authority to add a number to profit. A posting has exactly
one treatment. A credit to the ad wallet, a payment for a sale and a debit
already recognised on refund success must never enter operating expenses.
"""
from typing import NamedTuple


class Posting(NamedTuple):
    code: str
    label: str
    leg: str
    issue: str = ''


COUPON = ('优惠券入账', '退款退券')
PLATFORM = ('平台补贴汇入', '平台补贴退回')
SERVICE_LABELS = {'business':'经营服务费 · 人工确认', 'transfer':'非经营支出 · 人工确认'}
RECEIPT = Posting('receipt', '订单回款', 'cash')
COUPON_IN = Posting('coupon_in', '优惠券补贴', 'coupon')
COUPON_OUT = Posting('coupon_out', '退款退券', 'other')
PRINCIPAL = Posting('refund', '订单退款', 'principal')
FREIGHT = Posting('shipping_compensation', '售后补偿', 'other')
SERVICE_FEE = Posting('platform_fee', '技术服务费', 'fee')
SERVICE_RETURN = Posting('platform_fee_return', '技术服务费返还', 'fee')
EXPERIENCE = Posting('experience', '消费者体验提升计划', 'experience')
APPEAL = Posting('appeal', '申诉补回', 'appeal')
SUBSIDY = Posting('subsidy', PLATFORM[0], 'subsidy')
SUBSIDY_RETURN = Posting('subsidy_return', PLATFORM[1], 'other')
SMALL = Posting('after_sale_payment', '售后补偿', 'other')
SPLIT = Posting('order_share', '订单分账支出', 'other')
TRANSFER = Posting('transfer', '非经营划转', 'transfer')
AD_TRANSFER = Posting('ad_transfer', '非经营划转', 'ad_transfer')
SERVICE = Posting('service_review', '服务消费 · 用途待核', 'unknown', '服务消费需店主确认用途')
UNKNOWN = Posting('unrecognized', '未分类', 'unknown', '账务类型、项目或描述没有对应规则')
DIRECTION = Posting('direction', '未分类', 'unknown', '金额方向与账务项目不符')
AMOUNT = Posting('amount', '未分类', 'unknown', '金额缺失或不是非零整数分')
AMBIGUOUS = Posting('subsidy_order', '未分类', 'unknown', '带单号的平台补贴需核实是否已含在订单实收中')


# Match complete provider terms within a known transaction type. In particular
# "未确认是否延迟发货" is not a charge for delayed shipment.
_PENALTY = ('延迟发货','缺货','虚假发货','违规','罚款')
_DEDUCTIONS = {
    **{name: Posting('penalty', '平台扣款·'+name, 'other') for name in _PENALTY},
    **{name: Posting('freight', '平台运费补贴与服务费', 'other') for name in
       ('运费', '运费补偿', '退货包邮', '退货包邮服务费', '运费补贴与服务费', '退货运费险')},
    **{name: Posting('event', '平台活动服务费', 'other') for name in
       ('活动服务费','营销服务费','活动技术服务费')},
    **{name: Posting('compensation', '售后补偿', 'other') for name in
       ('售后补偿','售后补偿消费者','赔付消费者','小额打款')},
}
_PREFIXES = {
    '售后费用':('penalty','freight','compensation'), '平台补贴':('freight',),
    '平台扣款':('penalty','freight','compensation','event'), '扣款':('penalty','freight','compensation','event'),
    '服务支出':('event','freight'), '活动支出':('event',), '营销服务费':('event',),
}


def _shipping(kind,detail,text):
    return kind=='退款' and detail=='退款' and text=='售后费用-运费补偿'


def shipping(bill):
    return 'description' in bill.keys() and _shipping(bill['kind'],bill['detail'],bill['description'])


def order_posting(amount,kind,detail,text):
    """Only a proven shipping debit is independent of the order settlement."""
    return ((kind in ('退款','交易收入','优惠券结算') or detail=='退款退优惠券')
            and not (type(amount) is int and amount<0 and _shipping(kind,detail,text)))


def coupon_kind(amount, kind, detail, text):
    if type(amount) is not int or kind != '优惠券结算':
        return None
    if detail == '优惠券补贴' and amount > 0 and text in (None,'','交易收入-优惠券结算','优惠券补贴'):
        return COUPON[0]
    if detail == '退款退优惠券' and amount < 0 and text in (None,'','交易退款-优惠券结算','退款退优惠券'):
        return COUPON[1]
    return None


def subsidy_kind(amount, kind, detail, text):
    if type(amount) is not int or kind != '其他':
        return None
    if detail in ('其他','其他收入') and text == '平台补贴-补贴汇入' and amount > 0:
        return PLATFORM[0]
    if detail in ('其他','其他支出') and text == '平台补贴-补贴退回' and amount < 0:
        return PLATFORM[1]
    return None


def _withdrawal_return(sn, amount, kind, detail, description):
    # Failed withdrawals retain the application description on the export.
    # Only the live statement identifies the credit as a return explicitly.
    return (sn=='' and type(amount) is int and amount>0 and kind=='提现'
            and detail in ('提现','提现失败返还') and description=='提现-提现申请')


def match_key(when,sn,amount,kind,detail,description):
    """Only proven one-way statement aliases. Never relax IDs, dates or signs."""
    if _withdrawal_return(sn,amount,kind,detail,description):
        detail='提现'
    if kind=='其他' and type(amount) is int:
        if sn=='' and amount>0 and detail=='其他收入' and description=='转账-店铺保证金':
            detail='其他'
        if (isinstance(sn,str) and sn.strip() and amount<0 and detail=='其他支出'
                and description=='售后费用-小额打款'):
            detail='其他'
    return when,sn,amount,kind,detail,description


def _purpose(kind,detail,text):
    if kind=='交易收入':
        return RECEIPT if detail in ('','交易收入') and text in (
            '','交易收入','交易收入-订单收入','交易收入-订单回款','订单回款') else UNKNOWN
    if detail=='退款退优惠券':return COUPON_OUT
    if kind=='优惠券结算':return COUPON_IN if detail=='优惠券补贴' else UNKNOWN
    if kind=='退款':
        if _shipping(kind,detail,text):return FREIGHT
        return PRINCIPAL if detail in ('','退款') and text in ('','退款','交易退款','交易退款-订单退款','订单退款') else UNKNOWN
    if kind=='其他服务' and detail=='其他服务' and text=='服务支出-消费者体验提升计划':return EXPERIENCE
    if kind=='其他' and text in ('平台补贴-补贴汇入','平台补贴-补贴退回'):
        return SUBSIDY if text=='平台补贴-补贴汇入' else SUBSIDY_RETURN
    if (kind in ('其他','扣款') and detail in ('','其他','其他收入','扣款','其他扣款','申诉补回')
            and text=='其他收入-申诉补回'):return APPEAL
    if kind in ('技术服务费','扣款') and text in ('','技术服务费','技术服务费-技术服务费',
                                                  '技术服务费-基础技术服务费','技术服务费返还'):
        if detail=='技术服务费返还':return SERVICE_RETURN
        if text=='技术服务费返还':return UNKNOWN
        if detail=='技术服务费' or (detail in ('','扣款','其他扣款') and text=='技术服务费-技术服务费'):
            return SERVICE_FEE
    if kind=='转账' and detail=='转账支出' and text=='转账-广告账户':return AD_TRANSFER
    if (text=='转账-店铺保证金' and detail in {
            '转账':('转账收入','转账支出','转账'), '其他':('其他','其他收入','其他支出'),
            '扣款':('','扣款','其他扣款')}.get(kind,())):return TRANSFER
    if kind=='提现' and detail in ('','提现') and text in ('','提现','提现-提现申请','提现-提现失败退回'):
        return TRANSFER
    if kind=='其他' and detail in ('其他','其他支出') and text=='售后费用-小额打款':return SMALL
    if kind=='扣款':
        prefix,sep,value=text.partition('-')
        rule=_DEDUCTIONS.get(value if sep else text, UNKNOWN)
        if detail not in ('','扣款','其他','其他扣款','平台扣款',value if sep else text):return UNKNOWN
        if sep and rule.code not in _PREFIXES.get(prefix,()):return UNKNOWN
        return rule
    return UNKNOWN


def category(kind,detail,text):
    """Compatibility for label-only lookups. Use classify for signed postings."""
    return _purpose(kind,detail or '',text or '').label


def classify(sn, amount, kind, detail, description, *, service=None, split_verified=False):
    if type(amount) is not int or amount==0:return AMOUNT
    if any(v is not None and not isinstance(v,str) for v in (kind,detail,description)):
        return UNKNOWN
    text=description or ''
    if _withdrawal_return(sn,amount,kind,detail,text):
        return TRANSFER
    if (kind=='分账' and detail=='分账' and text=='其他支出-分账支出'
            and amount<0 and sn and split_verified is True):
        return SPLIT
    if kind=='服务消费' and amount<0:
        if service in SERVICE_LABELS:
            return Posting('reviewed_'+service,SERVICE_LABELS[service],'other' if service=='business' else 'transfer')
        return SERVICE
    rule=_purpose(kind,detail or '',text)
    # This generic statement item is a signed adjustment. Explicit expenses
    # and named service-fee returns have separate one-way entries.
    if (amount>0 and rule.code=='penalty' and
            (detail in ('其他扣款','平台扣款') or (detail=='扣款' and isinstance(sn,str) and sn.strip()))):
        return Posting('penalty_return','平台扣款冲回·'+rule.label.split('·',1)[1],'other')
    if rule in (COUPON_IN,COUPON_OUT):
        if not coupon_kind(amount,kind,detail,text):return UNKNOWN
    elif rule in (SUBSIDY,SUBSIDY_RETURN):
        if not subsidy_kind(amount,kind,detail,text):return UNKNOWN
        if sn and rule==SUBSIDY:return AMBIGUOUS
    elif rule in (RECEIPT,SERVICE_RETURN,APPEAL):
        if amount<0 or detail=='其他支出':return DIRECTION
    elif rule.leg=='other' or rule in (PRINCIPAL,EXPERIENCE,SERVICE_FEE,AD_TRANSFER):
        if amount>0:return DIRECTION
    elif rule==TRANSFER:
        if ((detail in ('转账支出','其他支出') and amount>0)
                or (detail in ('转账收入','其他收入') and amount<0)
                or (kind=='提现' and (text=='提现-提现失败退回')!=(amount>0))):
            return DIRECTION
    return rule
