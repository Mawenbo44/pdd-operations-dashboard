"""Exercise the official order page with local responses only."""
from importlib.util import find_spec
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import profit_refresh as refresh
import order_page
import statement_sync

CHROME = shutil.which('chromium') or shutil.which('google-chrome') or shutil.which('chromium-browser')
LIST = 'https://mms.pinduoduo.com/orders/list'
FORM = """
<meta charset="utf-8">
<button id="all">全部订单(近3个月)</button>
<button id="query" onclick="search()">查询</button>
<button onclick="fetch('/create')">生成报表</button>
<script>
function search() {
  return fetch('/mangkhut/mms/recentOrderList', {method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({
      orderType:0,afterSaleType:0,pageNumber:1,pageSize:20,remarkStatus:-1,
      urgeShippingStatus:-1,hideRegionBlackDelayShipping:false,
      groupStartTime:1789826400,groupEndTime:1797602400})})
}
</script>
"""
NOTICE = """
<div data-testid="beast-core-modal" style="position:fixed;inset:0;background:white">
  <button data-testid="beast-core-icon-close" onclick="this.parentNode.remove()">关闭</button>
</div>
"""


@unittest.skipUnless(CHROME and find_spec('playwright'), '需要本机 Chromium 和 Python Playwright')
class OrderPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=CHROME)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.ctx = self.browser.new_context()
        self.addCleanup(self.ctx.close)
        self.ctx.route('**/*', self.serve)
        self.hits = []
        self.html = [FORM]
        self.replies = [(200, 18)]

    def serve(self, route):
        path = urlsplit(route.request.url).path
        self.hits.append(path)
        if path == '/orders/list':
            return route.fulfill(content_type='text/html', body=self.html.pop(0))
        if path.endswith('/recentOrderList'):
            status, count = self.replies.pop(0)
            return route.fulfill(status=status, json={'result': {'totalItemNum': count}})
        return route.abort()

    def test_decorated_menu_and_unfiltered_order_link_only(self):
        page = self.ctx.new_page()
        page.goto(LIST)
        page.set_content("""
            <a href="/orders/list?type=1">订单查询</a>
            <a href="https://unrelated.invalid/orders/list">订单查询</a>
            <a href="https://mms.pinduoduo.com:8443/orders/list">订单查询</a>
            <a href="/orders/list#detail">订单查询</a>
            <h2>订单查询</h2>
        """)
        with self.assertRaises(ValueError):
            statement_sync.menu_link(self.ctx, '订单查询')
        page.set_content('<a href="/orders/list"><b>订单</b>查询 <i>12</i></a>')
        self.assertEqual(statement_sync.menu_link(self.ctx, '订单查询'), LIST)

    def test_stacked_notices_close_in_visible_order_and_never_submit(self):
        message = """<section class="NewMsgBox_pop" style="position:fixed;inset:0;background:white">
            <i class="ImportantList_close__sample" onclick="this.closest('section').remove()">×</i>
            <button onclick="fetch('/read')">未读消息</button></section>"""
        for notices in (message+NOTICE,NOTICE+message):
            page=self.ctx.new_page()
            self.html=[FORM+notices]
            page.goto(LIST)
            order_page.prepare_control(page,page.locator('#query'))
            self.assertEqual(page.locator('section, [data-testid="beast-core-modal"]').count(),0)
            page.close()
        self.assertEqual(self.hits,['/orders/list','/orders/list'])

    def test_unread_message_covers_history_and_only_the_close_icon_is_clicked(self):
        self.html[0] += """
          <button>3个月前订单</button>
          <section class="NewMsgBox_pop" style="position:fixed;inset:0;background:white">
            <div class="ImportantList_panel">
              <button onclick="fetch('/read')">未读消息</button>
              <i class="ImportantList_close__sample" onclick="this.closest('section').remove()">×</i>
            </div>
          </section>"""
        page = self.ctx.new_page()
        page.goto(LIST)
        tab = page.get_by_text('3个月前订单')
        order_page.prepare_control(page, tab)
        tab.click(timeout=1000)
        self.assertEqual(self.hits, ['/orders/list'])
        self.assertFalse(page.locator('section').count())

    def test_late_notice_blocks_only_query_and_hidden_tab_is_not_selected(self):
        self.html[0] += '<div hidden>全部订单(近3个月)</div><template id="notice">' + NOTICE + """</template>
          <script>document.querySelector('#all').onclick = () =>
          document.body.append(document.querySelector('#notice').content.cloneNode(true))</script>"""
        page = self.ctx.new_page()
        page.goto(LIST)
        scope = {}
        total, window = refresh.query_orders(page, scope)
        self.assertEqual(total, 18)
        self.assertEqual((window[1]-window[0]).days, 90)
        self.assertTrue(scope['whole'])
        self.assertEqual(self.hits, ['/orders/list','/mangkhut/mms/recentOrderList'])

    def test_only_all_orders_client_route_is_valid_after_navigation(self):
        page = self.ctx.new_page()
        page.goto(LIST)
        for suffix in ('?tab=1','?tab=0&type=1','?tab=0&tab=1','#login','/extra'):
            page.evaluate("s => history.replaceState(null,'','/orders/list'+s)",suffix)
            with self.assertRaises(ValueError):
                order_page._guard(page,['check'])
        page.close()
        self.html=[FORM+"""<script>document.querySelector('#all').onclick=()=>{
          history.replaceState(null,'','/orders/list?tab=0')}</script>"""]
        page,n,_,whole=order_page.open_order_list(self.ctx,Mock(),['start'])
        self.assertEqual((page.url,n,whole),(LIST+'?tab=0',18,True))
        self.assertNotIn('/create',self.hits)

    def test_read_timeout_rechecks_identity_and_reopens_only_once(self):
        identity=Mock()
        self.html=[FORM.replace('onclick="search()"',''),FORM]
        step=['start']
        with patch.object(order_page,'RESPONSE_MS',600):
            page,n,_,whole=order_page.open_order_list(self.ctx,identity,step)
        identity.assert_called_once_with()
        self.assertIn('等待全店订单查询响应超时',step[1])
        self.assertEqual((n,whole),(18,True))
        self.assertEqual(self.ctx.pages,[page])
        self.assertEqual(self.hits,['/orders/list','/orders/list','/mangkhut/mms/recentOrderList'])

    def test_no_second_timeout_retry_and_changed_shop_aborts(self):
        from playwright.sync_api import TimeoutError as ReadTimeout
        for error in (None,ValueError('changed shop')):
            self.hits.clear()
            self.html=[FORM,FORM]
            with patch.object(order_page,'query_orders',side_effect=ReadTimeout('read')):
                with self.assertRaises(ValueError if error else ReadTimeout):
                    order_page.open_order_list(self.ctx,Mock(side_effect=error),['start'])
            self.assertEqual(self.ctx.pages,[])
            self.assertEqual(self.hits,['/orders/list']*(1 if error else 2))

    def test_challenge_is_not_dismissed_or_retried(self):
        self.html[0]+=NOTICE.replace('关闭','安全验证').replace('this.parentNode.remove()', "fetch('/dismiss')")
        step=['start']
        with self.assertRaises(ValueError):
            order_page.open_order_list(self.ctx,Mock(),step)
        self.assertIn('验证',step[0])
        self.assertEqual(self.ctx.pages,[])
        self.assertEqual(self.hits,['/orders/list'])

    def test_no_retry_for_rate_limits_or_malformed_totals(self):
        for reply in ((429,0),(403,0),(200,-1),(200,True),(200,None)):
            with self.subTest(reply=reply):
                self.hits.clear()
                self.html=[FORM]
                self.replies=[reply]
                check=Mock()
                with self.assertRaises(ValueError):
                    order_page.open_order_list(self.ctx,check,['start'])
                self.assertEqual(self.hits,['/orders/list','/mangkhut/mms/recentOrderList'])
                check.assert_not_called()
                self.assertEqual(self.ctx.pages,[])
