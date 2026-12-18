"""Choose only reconciliation columns in the merchant's official export dialog."""
import re
from merchant_exports import require

CONFIG=re.compile(r'^(?:配置字段|添加报表字段)$')
FIELDS=('商品','订单号','订单状态','商品数量(件)','支付时间','发货时间','确认收货时间',
        '商品id','商品规格','样式ID','订单成交时间','商品总价(元)','邮费(元)','店铺优惠折扣(元)',
        '平台优惠折扣(元)','多多支付立减金额(元)','用户实付金额(元)','商家实收金额(元)')


def selection(existing, options):
    """Do not replace another report template or request personal fields."""
    return (not set(existing).difference(FIELDS)
            and all(options.count(k)==1 for k in FIELDS) and len(existing)==len(set(existing)))


def checked(dialog):
    return dialog.locator('label[data-checked="true"]').evaluate_all(
        "es=>es.filter(e=>e.querySelector('input[type=checkbox]')).map(e=>e.innerText.trim())")


def select(page):
    from playwright.sync_api import Error as BrowserError
    custom=page.get_by_text('自定义报表',exact=True).last
    if not custom.count() or not custom.is_visible():return False
    modal=None
    try:
        custom.click(timeout=4000)
        config=page.get_by_text(CONFIG).last
        config.wait_for(state='visible',timeout=3500)
        remember=page.get_by_text('记住本次选择的报表类型',exact=True).last.locator('xpath=ancestor-or-self::label[1]')
        require(remember.count()==1,'订单导出偏好无法确认')
        if remember.get_attribute('data-checked')=='true':remember.click(timeout=3000)
        require(remember.get_attribute('data-checked')=='false','未取消保存偏好')
        config.click(timeout=4300)
        # After confirmation the outer export form also lists 支付时间.
        # Scope the locator to the checkbox, not that new summary label.
        modal=page.locator('label[data-testid="beast-core-checkbox"]').filter(
            has=page.get_by_text('支付时间',exact=True)).last.locator(
            'xpath=ancestor::*[contains(@class,"MDL_inner_")][1]')
        modal.wait_for(state='visible',timeout=5000)
        labels=modal.locator('label[data-testid="beast-core-checkbox"]')
        names=labels.evaluate_all("es=>es.map(e=>e.innerText.trim())")
        prior=checked(modal)
        require(selection(prior,names),'报表字段不可用或已有其他自定义配置')
        for column in FIELDS:
            if column in prior:continue
            labels.nth(names.index(column)).click(timeout=3000)
        selected=checked(modal)
        require(sorted(selected)==sorted(FIELDS),'实际选择字段不符')
        confirm=modal.get_by_role('button',name='确认',exact=True).last
        require(confirm.is_visible() and confirm.is_enabled(),'所选字段无法确认')
        confirm.press('Enter',timeout=4000)
        modal.wait_for(state='hidden',timeout=4500)
        # The compact form renders a single joined summary after the modal
        # closes. Wait for the selected field on the outer form to appear.
        page.get_by_text('支付时间').last.wait_for(state='visible',timeout=4000)
        require(remember.get_attribute('data-checked')=='false','报表偏好变化')
        return True
    except (ValueError,BrowserError):
        # Leave the user's configuration untouched and use the regular report.
        cancel=page.get_by_text('取消',exact=True).last
        if modal is not None and modal.count() and modal.is_visible():
            modal.get_by_role('button',name='取消',exact=True).last.press('Enter',timeout=3000)
        elif page.get_by_text('全选',exact=True).last.is_visible() and cancel.is_visible():
            raise ValueError('未确认导出字段配置')
        return False
