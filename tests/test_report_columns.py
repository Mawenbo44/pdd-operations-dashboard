"""Offline coverage for the generated dashboard and the shop-scoped ledger."""
import datetime as dt
from importlib.util import find_spec
import json
from pathlib import Path
import shutil
import sys
import unittest
from urllib.parse import urlsplit

WORK = Path(__file__).resolve().parents[1] / 'work'
sys.path.insert(0, str(WORK))
import native_web

CHROME = shutil.which('chromium') or shutil.which('google-chrome') or shutil.which('chromium-browser')
DAYS = [str(dt.date(2025, 1, 30) + dt.timedelta(days=i)) for i in range(31)]
SHOP = '/shop/' + 'f' * 32


@unittest.skipUnless(CHROME and find_spec('playwright'), '需要本机 Chromium 和 Python Playwright')
class ReportColumns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=CHROME)
        cls.addClassCleanup(cls.browser.close)
        cls.template = (WORK / 'dashboard_details.html').read_text(encoding='utf-8')

    def setUp(self):
        self.page = self.browser.new_page(reduced_motion='reduce', viewport=dict(width=1200, height=900))
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(5000)
        self.errors = []
        self.addCleanup(self.assertEqual, self.errors, [])
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.page.route('**/*', self.serve)
        self.data = dict(shops=[dict(mall_id=1, label='样例甲')], generated_at=DAYS[0], daily=[],
                         orders=[], runs=[], goods=[], skus=[], quick=[], promotion=[], checks=[])
        self.finance = dict(catalog=[], costs=[], sales=[], daily=[], selected={}, today=DAYS[-1])

    def serve(self, route):
        url = urlsplit(route.request.url)
        if url.hostname == 'offline.invalid' and route.request.method == 'GET':
            if url.path in ('/snapshot', SHOP + '/'):
                html = self.template.replace('__DASHBOARD_DATA__', json.dumps(self.data))
                if url.path.startswith(SHOP):
                    html = native_web.web_html(html, SHOP, 18764)
                return route.fulfill(content_type='text/html; charset=utf-8', body=html)
            replies = {'/today/data': {}, SHOP + '/profit/data': self.finance, SHOP + '/today/data': {},
                       SHOP + '/status': dict(busy=False, revision=1, message='就绪'), '/accounts/data': []}
            if url.path in replies:
                return route.fulfill(json=replies[url.path])
        self.errors.append((route.request.method, url.path))
        return route.abort()

    def open_ledger(self, end=4):
        self.page.goto(f'http://offline.invalid{SHOP}/?from={DAYS[0]}&to={DAYS[end]}')
        self.page.locator('#ledger-chart .chart, #ledger-chart .empty').wait_for()
        return self.page.locator('#ledger-chart')

    def test_daily_requires_every_shop_and_drills_down_with_keys_or_pointer(self):
        # Complete absence, failed verification, and a missing amount despite a positive flag.
        self.data['shops'].append(dict(mall_id=2, label='样例乙'))
        for mid, values in [(1, [1.23, 0, None, 30, 6, 12]), (2, [2, 0, None, 80, 4, None])]:
            for i, amount in enumerate(values):
                if i != 2:
                    self.data['daily'].append(dict(mall_id=mid, state_date=DAYS[i], pay_amt=amount))
                    self.data['checks'].append(dict(mall_id=mid, day=DAYS[i],
                                                    daily=dict(ok=(mid, i) != (2, 3))))
        p = self.page
        p.goto('http://offline.invalid/snapshot')
        p.locator('#all-dates').click()
        plot = p.locator('#chart')
        slots = plot.locator('.column-slot')
        self.assertEqual(slots.count(), 6)
        self.assertEqual(plot.locator('.column-bar').count(), 2)
        self.assertEqual(plot.locator('.column-missing').count(), 3)
        self.assertIsNone(slots.last.get_attribute('data-day'))
        self.assertEqual(slots.nth(1).locator('.column-zero').text_content(), '0')
        slots.first.hover()
        self.assertIn('¥3.23', p.locator('#chart-note').inner_text())
        slots.nth(3).hover()
        self.assertIn('覆盖 1 / 2 店', p.locator('#chart-note').inner_text())
        slots.nth(3).click()
        self.assertEqual(p.locator('#start').input_value(), '')
        slots.first.focus()
        p.keyboard.press('ArrowRight')
        self.assertIn('¥0.00', p.locator('#chart-note').inner_text())
        p.keyboard.press('Enter')
        for key in ('start', 'end'):
            self.assertEqual(p.locator('#' + key).input_value(), DAYS[1])
        self.assertEqual(slots.count(), 1)
        p.locator('#all-dates').click()
        p.select_option('#shop', '1')
        self.assertIn('¥30.00', slots.nth(3).get_attribute('aria-label'))
        slots.nth(3).click()
        self.assertEqual(p.locator('#start').input_value(), DAYS[3])
        self.assertEqual(p.locator('#end').input_value(), DAYS[3])

    def test_ledger_cents_signed_baseline_missing_hover_and_day_selection(self):
        self.finance['selected'] = {DAYS[i]: dict(income=v) for i, v in [(0, 500), (1, -250), (2, 0)]}
        # Never mix a daily report into an otherwise covered receipts series.
        self.finance['daily'] = [dict(day=DAYS[3], payload='{"payOrdrAmt":910}')]
        plot = self.open_ledger()
        self.assertIn('商家实收', plot.locator('.chart').get_attribute('aria-label'))
        self.assertEqual(plot.locator('.column-missing').count(), 2)
        self.assertEqual(plot.locator('.column-zero').count(), 1)
        baseline = float(plot.locator('.column-baseline').get_attribute('y1'))
        pos, neg = plot.locator('.column-bar').evaluate_all(
            "bars => bars.map(b=>[+b.getAttribute('y'),+b.getAttribute('height')])")
        self.assertAlmostEqual(sum(pos), baseline)
        self.assertAlmostEqual(neg[0], baseline)
        self.assertAlmostEqual(pos[1], 2 * neg[1])
        plot.locator('.column-bar.negative').hover()
        self.assertIn('-¥2.50', self.page.locator('#ledger-chart-note').inner_text())
        plot.locator('.column-bar.negative').click()
        self.assertEqual(self.page.locator('#ledger-from').input_value(), DAYS[1])
        self.assertEqual(self.page.locator('#ledger-to').input_value(), DAYS[1])
        self.assertIn(f'from={DAYS[1]}&to={DAYS[1]}', self.page.url)
        self.assertEqual(plot.locator('.column-bar.negative').count(), 1)
        self.assertNotRegex(plot.inner_html(), r'NaN|Infinity')

    def test_daily_fallback_sub_yuan_zero_and_no_coverage(self):
        self.finance['daily'] = [dict(day=DAYS[i], payload=json.dumps(dict(payOrdrAmt=v)))
                                 for i, v in enumerate([0.03, 0, None])]
        plot = self.open_ledger(2)
        self.assertIn('日报支付金额', plot.locator('.chart').get_attribute('aria-label'))
        self.assertIn('¥0.03', plot.locator('.column-slot').first.get_attribute('aria-label'))
        self.assertEqual(plot.locator('.column-zero').count(), 1)
        self.assertEqual(plot.locator('.column-missing').count(), 1)
        self.finance['daily'] = []
        self.assertIn('暂无', self.open_ledger().inner_text())

    def test_narrow_scroll_resize_and_motion_preferences(self):
        self.finance['selected'] = {day: dict(income=i * 123456) for i, day in enumerate(DAYS)}
        p = self.page
        p.set_viewport_size(dict(width=320, height=680))
        plot = self.open_ledger(30)
        scroll = plot.locator('.column-scroll')
        self.assertTrue(scroll.evaluate('e => e.scrollWidth > e.clientWidth'))
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth <= innerWidth'))
        self.assertEqual(plot.locator('.column-slot').count(), 31)
        bar = plot.locator('.column-bar').last
        animation = 'e => getComputedStyle(e).animationName'
        self.assertEqual(bar.evaluate(animation), 'none')
        bar.hover()
        self.assertIn(DAYS[-1], p.locator('#ledger-chart-note').inner_text())
        p.set_viewport_size(dict(width=1440, height=830))
        p.wait_for_function("""() => {
            const s=document.querySelector('#ledger-chart .column-scroll');
            return s && s.clientWidth > 900 && s.scrollWidth === s.clientWidth
        }""")
        p.emulate_media(reduced_motion='no-preference')
        self.assertNotEqual(bar.evaluate(animation), 'none')
        p.evaluate("localStorage.setItem('desk.motion','off')")
        self.open_ledger(30)
        self.assertEqual(bar.evaluate(animation), 'none')

    def test_extreme_date_range_compacts_absences_without_inventing_zeros(self):
        self.data['daily'] = [dict(mall_id=1, state_date=DAYS[0], pay_amt=0)]
        self.data['checks'] = [dict(mall_id=1, day=DAYS[0], daily=dict(ok=True))]
        p = self.page
        p.goto('http://offline.invalid/snapshot')
        p.fill('#start', '0001-01-01')
        p.fill('#end', '9999-12-31')
        plot = p.locator('#chart')
        self.assertEqual(plot.locator('.column-zero').count(), 1)
        self.assertEqual(plot.locator('.column-bar').count(), 0)
        self.assertEqual(plot.locator('.column-missing').count(), 2)
        self.assertIn('0001-01-01', plot.locator('.column-slot').first.get_attribute('aria-label'))
        self.assertIn('9999-12-31', plot.locator('.column-slot').last.get_attribute('aria-label'))
        self.assertNotRegex(plot.inner_html(), r'NaN|Infinity')

    def test_ledger_can_open_hidden_and_change_dates_before_first_layout(self):
        self.finance['selected'] = {DAYS[0]: dict(income=200), DAYS[1]: dict(income=0)}
        p = self.page
        p.goto(f'http://offline.invalid{SHOP}/?from={DAYS[0]}&to={DAYS[1]}#daily')
        p.locator('#blue-title').wait_for()
        p.fill('#ledger-from', DAYS[1])
        p.locator('#ledger-overview-link').click()
        p.locator('#ledger-chart .column-zero').wait_for()
        self.assertEqual(p.locator('#ledger-chart .column-slot').count(), 1)
        self.assertIn('¥0.00', p.locator('#ledger-chart .column-slot').get_attribute('aria-label'))
