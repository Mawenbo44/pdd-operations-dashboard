"""Offline browser checks for daily competitor observations and metric selection."""

import datetime as dt
from importlib.util import find_spec
import unittest

import test_desk_regression as regression


@unittest.skipUnless(regression.CHROME and find_spec('playwright'), '需要本机 Chromium 和 Python Playwright')
class IntelColumns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=regression.CHROME)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        site = regression.DeskBrowser()
        site.browser = self.browser
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.site, self.page = site, site.page
        self.page.emulate_media(reduced_motion='reduce')
        errors = []
        self.page.on('pageerror', lambda error: errors.append(str(error)))
        self.addCleanup(self.assertEqual, errors, [])
        self.addCleanup(self.assertEqual, site.posts, [])
        self.plot = self.page.locator('.oi-drawing')
        self.bars = self.plot.locator('.oi-column')
        self.readout = self.page.locator('.oi-graph output')

    def show(self, *tracks):
        data = dict(shop=self.site.a, intelligence=dict(tracks=tracks))
        self.page.route('**/desk/v1/operations?*', lambda route: route.fulfill(json=data))
        self.site.open('page=operator&tab=intel&shop=' + self.site.a)
        self.plot.wait_for()

    def test_prices_have_daily_widths_and_skip_ranges(self):
        self.show(dict(channel='retail', title='测试规格', points=[
            dict(day='2026-10-06', price=1240), dict(day='2026-10-01', price=620),
            dict(day='2026-10-02', price=700, priceMax=820), dict(day='2026-10-05', price=900),
            dict(day='2026-10-07', price=None),
        ]))
        self.assertEqual(self.bars.count(), 3)
        self.assertEqual(self.plot.locator('svg line,svg path').count(), 0)
        self.assertIn('2026-10-06', self.readout.inner_text())
        self.assertIn('¥12.40', self.readout.inner_text())
        first, second, last = [bar.bounding_box() for bar in self.bars.all()]
        self.assertAlmostEqual(first['height'] * 2, last['height'], delta=.1)
        self.assertAlmostEqual(second['x'] - first['x'], 4 * (last['x'] - second['x']), delta=.1)
        self.plot.press('Home')
        self.assertIn('¥6.20', self.readout.inner_text())
        self.plot.press('ArrowRight')
        self.assertEqual(self.plot.locator('.oi-focus').get_attribute('data-day'), '2026-10-05')
        self.assertEqual(self.plot.get_attribute('aria-valuenow'), '2')
        self.bars.first.hover()
        self.assertIn('2026-10-01', self.plot.get_attribute('aria-valuetext'))
        self.plot.press('End')
        self.assertEqual(self.plot.get_attribute('aria-valuenow'), '3')
        self.assertIn('10-07', self.plot.locator('.oi-axis').inner_text())

    def test_lower_bound_unknown_and_signed_deltas(self):
        # The current service suppresses cumulative decreases. The chart must also
        # handle a negative value if explicitly supplied, never infer one.
        self.show(dict(channel='retail', title='样本', salesUnit='件', points=[
            dict(day='2026-12-10', price=900, sales=20),
            dict(day='2026-12-11', price=910, sales=22, delta=2),
            dict(day='2026-12-12', sales=22, delta=0),
            dict(day='2026-12-13', sales=18, delta=-4),
            dict(day='2026-12-14', sales=50, salesLower=True, delta=32),
        ]))
        self.page.locator('[data-oi-metric=sales]').click()
        self.assertEqual(self.bars.count(), 4)
        self.assertIn('18 件', self.readout.inner_text())
        self.page.locator('[data-oi-metric=delta]').click()
        self.assertEqual(self.bars.count(), 3)
        self.assertIn('−4 件', self.readout.inner_text())
        pos, zero, neg = [bar.bounding_box() for bar in self.bars.all()]
        axis = self.plot.locator('.oi-baseline').bounding_box()['y']
        self.assertAlmostEqual(axis, pos['y'] + pos['height'], delta=.1)
        self.assertAlmostEqual(axis, neg['y'], delta=.1)
        self.assertAlmostEqual(neg['height'], pos['height'] * 2, delta=.1)
        self.assertLess(zero['y'], axis)
        self.assertGreater(zero['y'] + zero['height'], axis)
        self.plot.press('ArrowLeft')
        self.assertIn('0 件', self.readout.inner_text())
        self.assertEqual(self.plot.locator('.oi-zero.oi-focus').count(), 1)
        self.plot.press('Home')
        self.assertIn('+2 件', self.readout.inner_text())

    def test_mobile_zero_prices_touch_and_animation_settings(self):
        self.page.set_viewport_size(dict(width=350, height=780))
        points = [dict(day=str(dt.date(2026, 1, 1) + dt.timedelta(days=i)), price=0)
                  for i in range(90)]
        self.show(dict(channel='buyer', title='买家端样本', points=points),
                  dict(channel='retail', title='稀疏样本', points=[
                      dict(day='2026-03-29', price=10, sales=5),
                      dict(day='2026-03-30', price=10, salesLower=True, sales=8),
                  ]))
        self.assertEqual(self.bars.count(), 90)
        self.assertEqual(self.plot.locator('.oi-zero').count(), 90)
        self.assertEqual(self.page.locator('[data-oi-metric]').count(), 0)
        self.assertLessEqual(*self.page.evaluate('[document.documentElement.scrollWidth, innerWidth]'))
        rect = self.plot.bounding_box()
        self.plot.dispatch_event('pointerdown', dict(pointerType='touch', clientX=rect['x'] + 1))
        self.assertIn('2026-01-01', self.readout.inner_text())
        self.assertIn('¥0.00', self.readout.inner_text())
        self.page.locator('[data-oi-track="1"]').click()
        self.assertEqual(self.bars.count(), 2)

        def animation():
            return self.bars.first.evaluate('bar => getComputedStyle(bar).animationName')

        self.assertEqual(animation(), 'none')
        self.page.emulate_media(reduced_motion='no-preference')
        self.page.evaluate("document.documentElement.classList.remove('still')")
        self.assertNotEqual(animation(), 'none')
        self.page.evaluate("document.documentElement.classList.add('still')")
        self.assertEqual(animation(), 'none')
        self.page.locator('[data-oi-metric=sales]').click()
        self.assertEqual(self.plot.count(), 0)
        self.assertIn('只有一个有效采集日', self.page.locator('.oi-nochart').inner_text())
        self.page.locator('[data-oi-metric=delta]').click()
        self.assertIn('暂无可绘制', self.page.locator('.oi-nochart').inner_text())
