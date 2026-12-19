"""Verified, read-only interactions with the merchant order list before export."""
import datetime as dt
import re
from urllib.parse import urlsplit

from business_ledger import TZ


ORDER_LIST = 'https://mms.pinduoduo.com/orders/list'
TAB = '全部订单(近3个月)'
CLICK_MS = 12000
RESPONSE_MS = 25000
BLOCKED = (401, 403, 429)
READ_STEPS = ('加载近三个月订单列表','选择近三个月全部订单','点击全店订单查询','等待全店订单查询响应')
MESSAGE_CLOSE = 'section[class*="NewMsgBox"] i[class*="ImportantList_close__"]:visible'
NOTICE_CLOSE = '[data-testid="beast-core-modal"]:visible [data-testid*="close"]:visible'


def all_orders_response(response):
    address=urlsplit(response.url)
    if address.scheme!='https' or address.netloc!='mms.pinduoduo.com' or not address.path.endswith('/recentOrderList'):
        return False
    try:
        query=response.request.post_data_json
    except (TypeError,ValueError):
        return False
    return (isinstance(query,dict) and str(query.get('orderType'))=='0'
            and str(query.get('afterSaleType',0))=='0')


def whole_store(query):
    """Only the default all-order search can back a compact export dialog."""
    fixed={'orderType':0,'afterSaleType':0,'remarkStatus':-1,'urgeShippingStatus':-1,
           'hideRegionBlackDelayShipping':False,'pageNumber':1}
    if any(type(query.get(k)) is not type(v) or query[k]!=v for k,v in fixed.items()):return False
    metadata={'groupStartTime','groupEndTime','pageSize','anti_content','antiContent'}
    return all(k in fixed or k in metadata or v in ('',None,[]) for k,v in query.items())


def all_order_filters(text, *, dialog=False, compact=False):
    """Exactly one value per filter. A prefix or an adjacent card is not evidence."""
    def field(label, allowed):
        return text.count(label)==1 and re.search(label+r'\s*'+allowed+r'(?=\s|$)',text)
    if not all(field(k,'全部') for k in ('订单状态','售后状态')):return False
    labels=('商品ID','订单编号')
    if dialog and compact and not any(k in text for k in labels):return True
    return all(field(k,'(?:--|全部)' if dialog else '全部') for k in labels)


def _guard(page, step):
    """Never dismiss a security check, follow a login redirect or retry a blocked page."""
    # The merchant UI rewrites the canonical list to ?tab=0 after selecting
    # 全部订单. No other tab or filter is equivalent to the unfiltered list.
    if page.url not in (ORDER_LIST, ORDER_LIST+'?tab=0'):
        step[0] = '核对订单页面地址和登录状态'
        raise ValueError('请核实订单页登录状态')
    challenge = page.locator('input[type=password]:visible, iframe[src*="captcha" i]:visible, '
                             '[class*="captcha" i]:visible, [data-testid*="captcha" i]:visible')
    if challenge.count() or page.get_by_text(
            re.compile(r'^(安全验证|请完成安全验证|请重新登录|登录已失效|访问受限|操作过于频繁)$')
    ).filter(visible=True).count():
        step[0] = '检查平台验证、登录或访问限制'
        raise ValueError('请检查商家后台提示')


def _dismiss(page, step):
    """Close only a unique notice control. Do not open messages or save preferences."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    closed = False
    _guard(page, step)
    # These two notices can overlap in either order. Only try the uppermost
    # actionable close control. Never force a click through another overlay.
    remaining = [MESSAGE_CLOSE, NOTICE_CLOSE]
    while remaining:
        blocked = None
        controls = {selector: page.locator(selector) for selector in remaining}
        candidates = [(s, icon) for s, icon in controls.items() if icon.count() == 1]
        for selector, icon in candidates:
            try:
                icon.click(timeout=1000 if len(candidates)>1 else 3000)
            except PlaywrightTimeout as error:
                _guard(page, step)
                if icon.count():blocked=error
                continue
            closed = True
            _guard(page, step)
            remaining.remove(selector)
            break
        else:
            if blocked:raise blocked
            break
    return closed


def prepare_control(page, locator, step=None):
    """Require a normal click target. An overlay can arrive during page hydration."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    if step is None:
        step = ['']
    _dismiss(page, step)
    try:
        locator.click(trial=True, timeout=CLICK_MS)
    except PlaywrightTimeout:
        if not _dismiss(page, step):
            raise
        locator.click(trial=True, timeout=CLICK_MS)


def query_orders(page, scope=None, step=None):
    """Read the response to the explicit all-orders search, even on an active tab."""
    if step is None:
        step = ['']
    step[0] = READ_STEPS[1]
    tab = page.get_by_text(TAB, exact=True).filter(visible=True)
    prepare_control(page, tab, step)
    tab.click(timeout=CLICK_MS)
    page.wait_for_timeout(1200)
    _guard(page, step)
    step[0] = READ_STEPS[2]
    button = page.get_by_role('button', name='查询', exact=True)
    prepare_control(page, button, step)
    # Responses for the initial load or tab switch can arrive after the click.
    # Ignore requests already in flight when the search button became actionable.
    issued = set()
    def watch(request):
        issued.add(request)
    page.on('request', watch)
    try:
        def fresh(response):
            return response.request in issued and all_orders_response(response)
        with page.expect_response(fresh, timeout=RESPONSE_MS) as pending:
            button.click(timeout=CLICK_MS)
            step[0] = READ_STEPS[3]
        response = pending.value
    finally:
        page.remove_listener('request', watch)
    _guard(page, step)
    step[0] = '核验订单笔数和查询日期'
    if not response.ok:
        if response.status in BLOCKED:
            step[0] = '检查订单查询授权或平台限频'
        raise ValueError('全店订单列表请求未成功')
    query = response.request.post_data_json
    if scope is not None:
        scope['whole'] = whole_store(query)
    payload = response.json()
    if (not isinstance(payload, dict) or payload.get('success') is False
            or not isinstance(payload.get('result'),dict)):
        raise ValueError('全店订单列表未成功返回')
    expected = payload['result'].get('totalItemNum')
    if type(expected) is not int or expected < 0:
        raise ValueError('全店笔数不符')

    def when(value):
        if type(value) is not int or value <= 0:
            raise ValueError('缺少订单查询日期')
        return dt.datetime.fromtimestamp(value/1000 if value > 10**12 else value, TZ).replace(second=0, microsecond=0)
    return expected, (when(query.get('groupStartTime')), when(query.get('groupEndTime')))


def open_order_list(context, identity, step):
    """Retry only a timed-out read, once, before any export form can be opened."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    for attempt in range(2):
        if attempt:
            step[0] = '重查前核对店铺身份'
            identity()
        step[0] = READ_STEPS[0]
        page = context.new_page()
        blocked = []

        def observe(response):
            if (response.status in BLOCKED and urlsplit(response.url).hostname=='mms.pinduoduo.com'
                    and urlsplit(response.url).path.endswith('/recentOrderList')):
                blocked.append(response.status)

        page.on('response', observe)
        try:
            try:
                document = page.goto(ORDER_LIST, wait_until='domcontentloaded')
                if blocked or (document and document.status in BLOCKED):
                    step[0] = '检查订单查询授权或平台限频'
                    raise ValueError('订单访问受限')
                _guard(page, step)
                page.get_by_text(TAB, exact=True).filter(visible=True).wait_for(timeout=20000)
                scope = {}
                expected, requested = query_orders(page, scope, step)
                if blocked:
                    step[0] = '检查订单查询授权或平台限频'
                    raise ValueError('订单访问受限')
                return page, expected, requested, scope['whole']
            except PlaywrightTimeout:
                if blocked:
                    step[0] = '检查订单查询授权或平台限频'
                    raise ValueError('订单访问受限') from None
                if page.url != 'about:blank':
                    _guard(page, step)
                if attempt:
                    raise
                step.append(f'首次{step[0]}超时，已重查一次。')
            finally:
                page.remove_listener('response', observe)
        except Exception:
            page.close()
            raise
        page.close()
