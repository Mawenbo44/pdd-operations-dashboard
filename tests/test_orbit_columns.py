"""Home page payment columns over offline, shop-specific summaries."""
import datetime as dt
from importlib.util import find_spec
import unittest

import test_desk_regression as regression


@unittest.skipUnless(regression.CHROME and find_spec('playwright'), '需要本机 Chromium 和 Python Playwright')
class OrbitColumns(unittest.TestCase):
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
        self.addCleanup(self.assertEqual, site.posts, [])
        self.page.emulate_media(reduced_motion='reduce')
        # A single selected date, with the seven slots straddling a month boundary.
        today = dt.datetime.now(regression.ledger.TZ).date()
        end = (today.replace(day=1) - dt.timedelta(days=1)).replace(day=3)
        self.dates = [str(end + dt.timedelta(days=i)) for i in range(-6, 1)]
        self.query = f'page=home&from={end}&to={end}'
        self.page.route('**/desk/summary',lambda route:route.fulfill(json=self.report(site.days)))

    @staticmethod
    def report(rows):
        return regression.released_summary([dict(row,income=row['gmv'],profit=row['gmv']) for row in rows])

    def test_calendar_gaps_zero_scale_and_shop_scope(self):
        site, p = self.site, self.page
        days = self.dates
        rows = [dict(day=d, gmv=v) for d, v in zip(days, [100, 0, None, 300, 100, 400, 200])]
        del rows[4]
        rows.append(dict(day=str(dt.date.fromisoformat(days[-1]) + dt.timedelta(days=1)), gmv=99999))
        p.route(f'**/shop/{site.a}/desk/summary',
                lambda route: route.fulfill(json=self.report(rows)))
        site.days = [dict(day=d, gmv=777) for d in days]
        site.open(self.query)
        # A complete selected day does not authorize a partial seven-day chart.
        self.assertEqual(p.locator('.store-columns').count(),0)
        self.assertIn('¥9.77',p.locator('[data-metric=gmv]').inner_text())
        self.assertNotIn('待补齐',p.locator('#view').inner_text())
        rows.insert(4,dict(day=days[4],gmv=100))
        site.open(self.query)
        self.assertEqual(p.locator('.store-columns').count(),0)
        rows[2]['gmv']=200
        site.open(self.query)

        chart = p.locator(f'[data-focus="{site.a}"] .store-columns')
        self.assertEqual(chart.locator('path,polyline,circle').count(), 0)
        self.assertEqual(chart.locator('.store-zero').get_attribute('data-day'), days[1])
        self.assertIn(days[1] + ' ¥0.00', chart.get_attribute('aria-label'))
        self.assertNotIn('待补齐',chart.get_attribute('aria-label'))
        marks = chart.locator('rect').evaluate_all("""els => els.map(e=>
            [e.dataset.day,e.x.baseVal.value+e.width.baseVal.value/2,
             e.y.baseVal.value,e.height.baseVal.value])""")
        self.assertEqual([r[0] for r in marks], days)
        step = marks[1][1] - marks[0][1]
        self.assertGreater(step, 0)
        self.assertEqual([r[1] - marks[0][1] for r in marks], [i * step for i in range(7)])
        for index, multiple in ((0, 1), (2, 2), (3, 3), (4, 1), (5, 4), (6, 2)):
            self.assertAlmostEqual(marks[index][3], multiple * marks[0][3])
            self.assertAlmostEqual(sum(marks[index][2:]), sum(marks[0][2:]))
        other = p.locator(f'[data-focus="{site.b}"] .store-columns')
        self.assertEqual(other.locator('.store-column').count(), 7)
        self.assertEqual(other.get_attribute('aria-label').count('¥7.77'), 7)
        chart.locator('.store-column').last.click()
        p.locator(f'[data-focus="{site.b}"]').wait_for(state='detached')
        self.assertEqual(chart.locator('rect').count(), 7)

    def test_zero_and_empty_weeks(self):
        site, p = self.site, self.page
        site.days = [dict(day=d, gmv=0) for d in self.dates]
        site.open(self.query + '&shop=' + site.a)
        self.assertEqual(p.locator('.store-zero').count(), 7)
        self.assertEqual(p.locator('.store-column').count(), 0)
        self.assertNotRegex(p.locator('.store-columns').inner_html(), r'NaN|Infinity')
        site.days = []
        site.open(self.query + '&shop=' + site.a)
        self.assertEqual(p.locator('.store-columns').count(), 0)
        self.assertFalse(p.locator('.store-total,[data-metric],#download').count())
        self.assertIn('经营报表准备中',p.locator('.release-panel').inner_text())

    def test_narrow_layout_and_reduced_motion(self):
        site, p = self.site, self.page
        site.days = [dict(day=d, gmv=i * 1234567) for i, d in enumerate(self.dates, 1)]
        site.days[-2]['gmv'] = 1
        site.days[-1]['gmv'] = 9999999999999
        site.open(self.query)
        for width in (1366, 350):
            p.set_viewport_size(dict(width=width, height=860))
            for chart in p.locator('.store-columns').all():
                self.assertTrue(chart.is_visible())
                self.assertTrue(chart.evaluate("""svg => {
                    const b=svg.getBoundingClientRect(), card=svg.closest('button').getBoundingClientRect();
                    return b.width>35 && b.left>=card.left && b.right<=card.right && b.bottom<=card.bottom;
                }"""))
        bar = p.locator('.store-column').first
        animation = 'e => getComputedStyle(e).animationName'
        self.assertEqual(bar.evaluate(animation), 'none')
        p.emulate_media(reduced_motion='no-preference')
        p.wait_for_function("!document.documentElement.classList.contains('still')")
        self.assertEqual(bar.evaluate(animation), 'storeRise')
        p.locator('#motionToggle').click()
        self.assertEqual(bar.evaluate(animation), 'none')
