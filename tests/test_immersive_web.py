"""Offline browser contracts for navigation, rendering and the underlying business dates."""
import datetime as dt
from importlib.util import find_spec
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import test_desk_regression as regression
import test_ops_center as operations

import cost_book
import decisions
import market_reference


# These are public page/tab IDs used by links and browser history, not display names.
PAGES = {
    'home': '', 'decisions': '',
    'operator': 'market launch intel supply studio drafts tasks trials',
    'compare': 'comparison vsPrior quietAds negative',
    'sales': 'dailySales payments items changes',
    'products': 'top variants products goods items stock',
    'traffic': 'trend traffic',
    'ads': 'attribution adproducts economics ads adjustments campaigns',
    'returns': 'refundTrend refundstages refundlinks exceptions returns refundCash ordercoupons care impact skuReturns causes',
    'funds': 'receipts orderchecks marketing marketingflows subsidies pending aging cash expenses charges moves balance limits fundchanges deposits',
    'profit': 'profits orderMargin costGaps',
    'costs': 'catalog missing orders history upload',
    'health': 'daily reconciliation sources evidence exceptions ads changes',
    'tasks': 'tasks history',
}


@unittest.skipUnless(regression.CHROME and find_spec('playwright'), '需要本机 Chromium 和 Python Playwright')
class ImmersiveWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        # Use the existing synthetic SQLite fixtures, including the fake publishing service.
        cls.reports = regression.guards.ReconciliationGuards()
        cls.ops = operations.CenterTests()
        for fixture in (cls.reports, cls.ops):
            cls.addClassCleanup(fixture.doCleanups)
            fixture.setUp()
        cls.reports.sale_rows([('演示订单', 1000, 1000)])
        cls.sold, cls.success, cls.posted = cls.reports.f.days
        cls.enterClassContext(patch.object(market_reference, 'latest', return_value=None))
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=regression.CHROME)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        # Compose the shared browser fixture without inheriting and rerunning its tests.
        self.site = regression.DeskBrowser()
        self.site.browser = self.browser
        self.addCleanup(self.site.doCleanups)
        self.site.setUp()
        self.p = self.site.page
        self.a, self.b = self.site.a, self.site.b
        self.errors = []
        self.p.on('pageerror', lambda error: self.errors.append(str(error)))
        self.p.route('**/*', self.serve)
        self.addCleanup(self.assertEqual, self.errors, [])
        self.addCleanup(self.assertEqual, self.site.posts, [])

    def serve(self, route):
        req = route.request
        url = urlsplit(req.url)
        path, query = url.path, parse_qs(url.query)
        if url.hostname != 'offline.invalid' or req.method != 'GET':
            self.errors.append((req.method, path))
            return route.abort()
        if path == '/desk/v1/assistant':
            return route.fulfill(json=dict(standard=False, deep=False))
        if path == '/desk/v1/operations':
            x = operations.center.dashboard(self.ops.base, self.ops.space, query['shop'][0],
                                            view=query['view'][0])
            return route.fulfill(json=x)
        folder = self.reports.f.root
        if path == '/desk/v1/decisions':
            data = decisions.dashboard(self.ops.base, self.ops.space, query['shop'],
                (query['from'][0], query['to'][0]),
                lambda _folder, _mid, label, key, window:
                    regression.desk.fetch(folder, 1, label, key, window))
            return route.fulfill(json=data)
        if path.startswith('/shop/') and '/desk/' in path:
            _, _, shop, _, key = path.split('/')
            label = next(row['label'] for row in self.site.rows if row['id'] == shop)
            data = (cost_book.handle(folder, 1) if key == 'costs'
                    else regression.desk.fetch(folder, 1, label, key))
            return route.fulfill(json=data)
        return route.fallback()

    def open(self, page='home', *, both=False):
        query = f'page={page}&from={self.sold}&to={self.posted}'
        self.site.open(query if both else query + '&shop=' + self.a)

    def completed_reports(self):
        # The navigation fixture lacks ad/traffic sources. For the released
        # view, provide three complete synthetic days including a zero day.
        rows=[dict(day=d,gmv=value,income=value,profit=value-100 if value else 0,
                   cost=100 if value else 0,reportedOrders=int(bool(value)),detailOrders=int(bool(value)))
              for d,value in zip((self.sold,self.success,self.posted),(940,0,0))]
        self.p.route('**/desk/summary',lambda r:r.fulfill(json=regression.released_summary(rows)))

    def fits(self):
        # Inner report scrolling is allowed, horizontal document scrolling is not.
        size = self.p.evaluate('() => [document.documentElement.scrollWidth, innerWidth]')
        self.assertLessEqual(*size, self.p.url)

    def navigate(self, page):
        if self.p.locator('#open').is_visible():
            self.p.locator('#open').click()
        self.p.locator(f'#nav [data-go="{page}"]').click()

    def ready(self, page, tab=''):
        p = self.p
        p.locator(f'#nav [data-go="{page}"][aria-current=page]').wait_for(state='attached')
        if tab:
            p.locator(f'#view .tabs .active[data-tab="{tab}"]').wait_for()
        target = {'decisions': '.dc-card', 'operator': '#opPicker', 'costs': '#cbPager, #cbUpload',
                  'home':'#body, .release-panel'}
        p.locator(target.get(page, '#body')).first.wait_for(state='attached')
        self.assertNotRegex(p.locator('#view').inner_text(),
                            '明细未加载完整|暂时无法打开工作台|经营分析暂不可用|NaN|undefined|Infinity')
        art = p.locator('#sectionArt')
        if page == 'home':
            self.assertFalse(art.is_visible())
        else:
            self.assertEqual(art.get_attribute('data-scene'), 'orderchecks' if tab == 'orderchecks' else page)
            self.assertTrue(art.locator('canvas').is_visible())
        self.fits()

    def test_report_header_respects_motion_and_keeps_a_static_picture(self):
        p = self.p
        p.set_viewport_size(dict(width=375, height=812))
        p.emulate_media(reduced_motion='reduce')
        self.open('sales', both=True)
        self.ready('sales', 'dailySales')
        # Compare the painted pixels in the browser. The illustration is independent
        # of chart data, and reduced motion should stop it without leaving a blank panel.
        p.evaluate("""() => {
            const canvas=document.querySelector('#sectionArt canvas');
            window.picture=()=>canvas.toDataURL();
            window.pausedFrame=picture();
        }""")
        self.assertTrue(p.evaluate("""() => {
            const c=document.querySelector('#sectionArt canvas');
            return c.getContext('2d').getImageData(0,0,c.width,c.height).data.some(v=>v>0)
        }"""))
        p.wait_for_timeout(180)
        self.assertTrue(p.evaluate('picture() === pausedFrame'))
        p.emulate_media(reduced_motion='no-preference')
        p.wait_for_function('() => picture() !== pausedFrame', timeout=5000)
        p.locator('#motionToggle').click()
        p.locator('html.still').wait_for(state='attached')
        self.navigate('products')
        self.ready('products', 'top')
        self.assertTrue(p.evaluate('picture() !== pausedFrame'))
        p.evaluate('() => { window.pausedFrame=picture() }')
        p.wait_for_timeout(180)
        self.assertTrue(p.evaluate('picture() === pausedFrame'))
        self.assertEqual(p.locator('#toolbar').evaluate(
            "el => el.getAnimations({subtree:true}).filter(a=>a.playState==='running').length"), 0)

    def test_every_workspace_page_and_report_tab(self):
        p = self.p
        self.open()
        self.assertCountEqual(p.locator('#nav [data-go]').evaluate_all('a => a.map(x=>x.dataset.go)'), PAGES)
        for page, keys in PAGES.items():
            tabs = keys.split()
            with self.subTest(page=page):
                if page != 'home':
                    self.navigate(page)
                self.ready(page, tabs[0] if tabs else '')
                if tabs:
                    buttons = p.locator(f'#view .tabs [data-go="{page}"][data-tab]')
                    self.assertCountEqual(buttons.evaluate_all('a => a.map(x=>x.dataset.tab)'), tabs)
                for tab in tabs[1:]:
                    with self.subTest(tab=tab):
                        p.locator(f'#view .tabs [data-go="{page}"][data-tab="{tab}"]').click()
                        self.ready(page, tab)
                        q = parse_qs(urlsplit(p.url).query)
                        self.assertEqual((q['shop'], q['from'], q['to']), ([self.a], [self.sold], [self.posted]))

    def test_mobile_large_values_long_labels_and_unconfirmed_profit(self):
        p = self.p
        p.set_viewport_size(dict(width=360, height=780))
        self.site.rows[0]['label'] = label = '合成长名称测试店铺' * 4 + '〈春季限定〉'
        self.site.rows[1]['label'] = other = 'ExampleStoreLongName' * 3

        def summary(route):
            second = self.b in route.request.url
            row = dict(day=self.sold, audit='核心核验通过', gaps=[], income=0 if second else 12345678901,
                       reportedOrders=0 if second else 2, gmv=0 if second else 12345678899, success=0,
                       profit=12345 if second else -2222, profitConfirmed=not second,
                       profitPendingReason='待补商品成本', spend=0)
            route.fulfill(json=regression.released_summary([row],blocked={self.sold:['owner.cost']} if second else {}))

        p.route('**/shop/*/desk/summary', summary)
        self.site.open(f'from={self.sold}&to={self.sold}')
        self.assertEqual(p.locator('[data-metric], #download, .orbit-shop').count(),0)
        self.assertIn(other,p.locator('.release-panel').inner_text())
        self.assertNotRegex(p.locator('#view').inner_text(),'待核|小计|¥')
        self.fits()
        p.locator('#shop').click()
        p.locator(f'#shopmenu input[value="{self.b}"]').uncheck()
        p.locator('#shopsDone').click()
        self.assertIn('−¥22.22', p.locator('[data-metric=profit]').first.inner_text())
        row,=self.site.export_rows()
        self.assertEqual((row['店铺'],row['支付金额（元）'],row['订单实收（元）'],row['经营利润（元）']),
                         (label,'123456788.99','123456789.01','-22.22'))
        self.fits()
        self.navigate('sales')
        self.ready('sales', 'dailySales')
        p.locator('#dateBtn').click()
        p.locator('#lo').fill(self.posted)
        p.locator('#datemenu button[type=submit]').click()
        self.assertIn('开始日期不能晚于结束日期', p.locator('#datewarn').inner_text())
        p.locator('#hi').fill(self.posted)
        p.locator('#datemenu button[type=submit]').click()
        p.locator('#download:disabled').wait_for()
        self.assertEqual(p.locator('#body tr[data-row]').count(), 0)
        self.assertIn(self.posted, p.locator('#dateBtn').inner_text())
        self.fits()

    def test_equal_period_comparison_and_missing_shop_day(self):
        p = self.p
        end = dt.date.fromisoformat(self.posted)
        dates = [str(end - dt.timedelta(days=i)) for i in range(60)]
        gap = False

        def summary(route):
            days = [dict(day=day, gmv=200 if i < 30 else 100, income=150, audit='核心核验通过', gaps=[])
                    for i, day in enumerate(dates)
                    if not (gap and i == 28 and self.b in route.request.url)]
            route.fulfill(json=dict(days=days, sync={}, signals=[], unposted={}, coverage={}))

        p.route('**/shop/*/desk/summary', summary)
        query = f'page=compare&from={end}&to={end}'
        self.site.open(query)
        self.ready('compare', 'comparison')
        trend, chart = p.locator('#trend'), p.locator('#chart')
        self.assertEqual(trend.input_value(), 'periodGmv')
        self.assertEqual(chart.locator('.plot-day').count(), 30)
        self.assertEqual(chart.locator('.plot-bar').count(), 60)
        current, previous = chart.locator('.plot-day').first.locator('.plot-bar').evaluate_all(
            'bars=>bars.map(b=>b.getBoundingClientRect().toJSON())')
        self.assertLess(current['right'], previous['left'])
        self.assertAlmostEqual(current['height'], previous['height'] * 2, delta=.1)
        self.assertIn('¥120.00', p.locator('#chartTotal').inner_text())
        self.assertIn('+100.00%', p.locator('#chartTotal').inner_text())
        chart.press('ArrowRight')
        for label in (dates[29], dates[59], '¥4.00', '¥2.00'):
            self.assertIn(label, p.locator('#tip').inner_text())
        self.assertIn(dates[59], p.locator('#legend').inner_text())
        trend.select_option('income')
        self.assertFalse(p.locator('#chartTotal').is_visible())
        chart.press('ArrowRight')
        self.assertIn(dates[13], p.locator('#tip').inner_text())
        gap = True
        p.set_viewport_size(dict(width=360, height=780))
        self.site.open(query)
        self.ready('compare', 'comparison')
        self.assertEqual(trend.input_value(), 'income')
        trend.select_option('periodGmv')
        self.assertEqual(p.locator('#chartTotal').inner_text(), '待补齐')
        self.assertEqual(chart.locator('.plot-day').nth(1).locator('.plot-bar').count(), 1)
        chart.press('ArrowRight')
        chart.press('ArrowRight')
        self.assertIn('—', p.locator('#tip').inner_text())
        self.assertIn('¥2.00', p.locator('#tip').inner_text())
        self.fits()

    def test_delayed_report_cannot_replace_newer_scope_or_business_dates(self):
        p = self.p
        sold, success, posted = self.site.analysis()
        self.site.open(f'from={sold}&to={posted}&shop={self.a}')
        # Hold the product response until other pages have finished painting.
        p.evaluate("""() => {
            const original = window.fetch;
            window.fetch = async (...args) => {
                const response = await original(...args);
                if (String(args[0]).endsWith('/desk/items')) {
                    const rows = await response.json();
                    await new Promise(resume => {window.resumeItems = resume});
                    response.json = async () => rows;
                }
                return response;
            };
        }""")
        self.navigate('products')
        p.wait_for_function('!!window.resumeItems')
        p.evaluate("""() => {
            for (const name of ['home','profit','sales','funds'])
                document.querySelector('#nav [data-go='+name+']').click();
        }""")
        p.locator('.tabs [data-tab=orderchecks]').click()
        self.ready('funds', 'orderchecks')
        p.evaluate('() => { window.resumeItems(); return new Promise(requestAnimationFrame) }')
        p.locator('#query').fill('AA-1')
        checked = self.site.report_row('AA-1', '有差异')
        row, = self.site.export_rows()
        self.assertEqual((row['核对日'], row['成交日'], row['回款差额（元）'], row['平台补贴净额（元）']),
                         (sold, sold, '-0.50', '4.75'))
        checked.click()
        p.locator('#relatedStages').click()
        self.site.report_row('A-1').click()
        p.locator('#relatedMarketing').click()
        self.site.report_row('退券流水')
        flows = self.site.export_rows()
        self.assertEqual({r['入账日'] for r in flows}, {sold, posted})
        self.assertEqual({r['店铺'] for r in flows}, {'店铺a'})
        self.assertNotIn(success, [r['入账日'] for r in flows])
        p.go_back()
        self.site.report_row('A-1')
        claim, = self.site.export_rows()
        self.assertEqual((claim['退款成功日'], claim['已核本金（元）']), (success, '10.00'))

    def test_order_proof_keyboard_export_and_same_number_in_two_shops(self):
        p = self.p
        sold, _, posted = self.site.analysis()
        self.site.open(f'page=funds&tab=orderchecks&from={sold}&to={posted}')
        p.locator('#query').fill('AA-1')
        rows = self.site.export_rows()
        self.assertCountEqual([(r['店铺'], r['订单号']) for r in rows],
                              [('店铺a', 'AA-1'), ('店铺b', 'AA-1')])
        a = self.site.report_row('店铺a', 'AA-1', '有差异')
        b = self.site.report_row('店铺b', 'AA-1', '待核')
        proof = p.locator('#body tr[data-row][aria-expanded=true] + tr.proof-row')
        links = ['relatedOrder', 'relatedStages', 'relatedMarketing', 'relatedCash',
                 'relatedPay', 'relatedRefund']

        def value(name):
            return proof.get_by_text(name, exact=True).locator('+ dd').inner_text()

        a.press('Enter')
        proof.wait_for()
        self.assertEqual((value('买家实付'), value('订单回款'), value('对照本金'),
                          value('退券扣账'), value('平台补贴净额')),
                         ('¥10.00', '¥9.50', '¥10.00', '¥2.01', '¥4.75'))
        self.assertCountEqual(proof.locator('button[id^=related]').evaluate_all('a=>a.map(b=>b.id)'), links)
        proof.locator('#fullProof').press('Escape')
        self.assertEqual(a.get_attribute('aria-expanded'), 'false')
        self.assertTrue(a.evaluate('row=>row===document.activeElement'))
        p.keyboard.press('Enter')
        proof.locator('#fullProof').click()
        modal = p.locator('#dialog[open]')
        self.assertIn('回款差异', modal.inner_text())
        self.assertCountEqual(modal.locator('button[id^=related]').evaluate_all('a=>a.map(b=>b.id)'), links)
        p.locator('#dismiss').click()
        p.set_viewport_size(dict(width=375, height=812))
        a.click()
        b.click()
        self.assertEqual(a.get_attribute('aria-expanded'), 'false')
        self.assertEqual(p.locator('#body tr.proof-row').count(), 1)
        self.assertEqual((value('买家实付'), value('订单回款')), ('¥7.77', '—'))
        self.assertEqual(self.site.export_rows(), rows)
        self.fits()
        p.locator('[data-check-status="待核"]').click()
        self.assertFalse(p.locator('#body tr.proof-row').count())
        b.click()
        p.locator('#relatedStages').click()
        self.site.report_row('B-1')
        claim, = self.site.export_rows()
        self.assertEqual((claim['店铺'], claim['售后编号']), ('店铺b', 'B-1'))

    def test_orbit_incomplete_shop_cannot_be_ranked_or_reported_as_zero(self):
        p = self.p
        self.site.role = 'viewer'
        self.completed_reports()
        p.emulate_media(reduced_motion='reduce')
        p.route('**/shop/'+self.b+'/desk/summary',
                lambda route: route.fulfill(status=403, json={}), times=1)
        self.open(both=True)
        hero = p.locator('.orbit-hero')
        self.assertIn('暂时无法读取报表',p.locator('.release-panel').inner_text())
        self.assertFalse(hero.count())
        self.assertNotRegex(p.locator('#view').inner_text(),'店铺支付排名|待补齐|¥')
        self.assertFalse(p.locator('#sync').is_visible())
        p.locator('#reload').click()
        hero.locator('[data-metric=gmv]').wait_for()
        self.assertIn('¥18.80', hero.locator('[data-metric=gmv]').inner_text())
        self.assertIn('¥0.00', hero.locator('[data-metric=success]').inner_text())
        self.assertIn('店铺支付排名', hero.inner_text())

    def test_small_screen_dialogs_and_no_shop_selected(self):
        p = self.p
        p.set_viewport_size(dict(width=375, height=812))
        self.open(both=True)
        for button, expected in [('notes', '统计口径'), ('notice', '待办事项'),
                                 ('identity', '我的账号'), ('sync', '同步店铺数据')]:
            p.locator('#'+button).click()
            dialog = p.locator('#dialog[open]')
            dialog.wait_for()
            self.assertIn(expected, dialog.locator('#dialogtitle').inner_text())
            if button == 'sync':
                p.locator('#jobcontrols').wait_for()
                self.assertEqual(dialog.locator('[data-job]').count(), 3)
            self.fits()
            p.locator('#dismiss').click()
            dialog.wait_for(state='hidden')
        p.locator('#askOpen').click()
        p.locator('#askQuestion').wait_for()
        self.assertIn('2 家店铺', p.locator('#askScope').inner_text())
        p.keyboard.press('Escape')
        p.locator('#askPanel').wait_for(state='hidden')
        self.site.rows.clear()
        self.open()
        p.get_by_text('当前店铺不可用', exact=True).wait_for()
        self.assertTrue(p.locator('#sync').is_disabled())
        self.assertTrue(p.locator('#askOpen').is_disabled())
        self.assertFalse(p.locator('#view [data-metric]').count())

    def test_small_screen_modules_and_chart_keyboard_dates(self):
        p = self.p
        p.set_viewport_size(dict(width=375, height=812))
        p.emulate_media(reduced_motion='reduce')
        self.open()
        for page, keys in PAGES.items():
            with self.subTest(page=page):
                if page != 'home':
                    self.navigate(page)
                self.ready(page, keys.split()[0] if keys else '')
                if page == 'compare':
                    p.locator('#trend').select_option('income')
                    chart = p.locator('#chart')
                    chart.press('ArrowRight')
                    self.assertIn(self.sold, p.locator('#tip').inner_text())
                    self.assertIn('¥10.00', p.locator('#tip').inner_text())
                    chart.press('ArrowRight')
                    self.assertIn(self.success, p.locator('#tip').inner_text())

    def test_orbit_motion_setting_and_shortcuts_preserve_shop_and_dates(self):
        self.completed_reports()
        p = self.p
        p.emulate_media(reduced_motion='no-preference')
        sky = p.locator('.orbit-sky')
        self.open('sales', both=True)
        self.ready('sales', 'dailySales')
        self.assertEqual(p.locator('link[href="/desk/atmosphere.css"]').count(), 0)
        with p.expect_response('**/desk/atmosphere.css') as scene:
            p.locator('#quickNav [data-quick=home]').click()
        self.assertTrue(scene.value.ok)
        self.assertIn('text/css', scene.value.headers['content-type'])
        hero = p.locator('.orbit-hero')
        hero.wait_for()
        p.wait_for_function("""() => getComputedStyle(document.querySelector('.orbit-sky'))
                            .backgroundImage.includes('data:image/webp')""")
        self.assertTrue(sky.is_visible())
        self.assertEqual(hero.locator('[data-metric]').count(), 5)
        self.assertEqual(hero.locator('.orbit-actions button').all_text_contents()[0].strip(),'查看经营趋势')
        self.assertEqual(hero.locator('.orbit-actions button').count(),1)
        self.assertEqual(p.get_by_role('button',name='核对差异').count(),0)
        self.assertEqual(p.locator('.orbit-shop[data-focus]').count(), 2)
        p.locator('#replayIntro').click()
        toggle = p.locator('#motionToggle')
        toggle.click()
        p.locator('html.still').wait_for(state='attached')
        self.assertEqual(toggle.get_attribute('aria-pressed'), 'false')
        self.assertEqual(p.evaluate("localStorage.getItem('desk.motion')"), 'off')
        p.reload()
        hero.wait_for()
        self.assertTrue(p.locator('html.still').count())
        self.assertFalse(p.locator('#splash').is_visible())
        p.locator(f'.orbit-shop[data-focus="{self.a}"]').click()
        self.site.report_row('店铺a')
        self.assertEqual({r['店铺'] for r in self.site.export_rows()}, {'店铺a'})
        for selector, page, tab in (
                ('.orbit-actions [data-go=compare]', 'compare', 'comparison'),
                ('#quickNav [data-quick=funds]', 'funds', 'orderchecks'),
                ('#quickNav [data-quick=home]', 'home', ''),
                ('#quickNav [data-quick=compare]', 'compare', 'comparison')):
            p.locator(selector).click()
            self.ready(page, tab)
            q = parse_qs(urlsplit(p.url).query)
            self.assertEqual((q['shop'], q['from'], q['to']), ([self.a], [self.sold], [self.posted]))
        self.assertEqual(p.locator('link[href="/desk/atmosphere.css"]').count(), 1)
        toggle.click()
        self.assertFalse(p.locator('html.still').count())
        self.assertEqual(toggle.get_attribute('aria-pressed'), 'true')
        p.emulate_media(reduced_motion='reduce')
        p.locator('html.still #motionToggle:disabled').wait_for(state='attached')
        p.emulate_media(reduced_motion='no-preference')
        p.locator('html:not(.still) #motionToggle:enabled').wait_for(state='attached')
