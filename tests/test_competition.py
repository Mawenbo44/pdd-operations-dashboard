"""Synthetic merchant pages only. No browser, network, shop or live credentials."""
from contextlib import closing, nullcontext
import datetime as dt
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import competition
import statement_sync


HOME = 'https://mms.pinduoduo.com'
CASH = 'https://cashier.pinduoduo.com'
ADS = 'https://yingxiao.pinduoduo.com'
PAGE = HOME + '/goods/goods_list/chance'
RESULTS = PAGE + '/chance_list'
NOW = '2026-01-16T09:00:00+08:00'
DAY = '2026-01-15'
CAPTURE = DAY + 'T05:00:00+08:00'


class Frozen(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromisoformat(NOW).astimezone(tz)


def tab(url, *links):
    page = Mock(url=url)
    page.get_by_text.return_value.evaluate_all.return_value = list(links)
    return page


def card(title='白砂糖', price='¥ 12.35', heat='热度 130+', button='发布同款'):
    return '\n'.join((title, price, heat, button))


class MenuTests(unittest.TestCase):
    def test_menu_skips_report_heading_and_unrelated_tabs(self):
        other = tab('https://example.invalid', PAGE)
        heading = tab(PAGE)
        home = tab(HOME+'/home', 'https://example.invalid/old', PAGE)
        context = SimpleNamespace(pages=[other, heading, home])
        self.assertEqual(statement_sync.menu_link(context, '机会商品'), PAGE)
        other.get_by_text.assert_not_called()
        for page in (heading, home):
            page.get_by_text.assert_called_once_with('机会商品', exact=True)

    def test_all_existing_merchant_entry_points_and_direct_hosts(self):
        for label, expected in [('推广账户', ADS), ('推广报表', ADS), ('对账中心', CASH),
                                ('资金中心', CASH), ('保证金', CASH), ('订单查询', HOME),
                                ('交易数据', HOME), ('资金限制', HOME), ('机会商品', HOME)]:
            with self.subTest(label=label):
                target = expected+'/target'
                wrong = (CASH if expected != CASH else ADS)+'/other'
                ctx = SimpleNamespace(pages=[tab(HOME, wrong, target)])
                self.assertEqual(statement_sync.menu_link(ctx, label), target)
        for label in ('资金中心', '保证金', '推广报表', '对账中心'):
            ctx = SimpleNamespace(pages=[tab(HOME, HOME+'/redirect')])
            self.assertEqual(statement_sync.menu_link(ctx, label), HOME+'/redirect')

    def test_invalid_urls_never_hide_valid_later_tab(self):
        invalid = ('javascript:void(0)', 'http://mms.pinduoduo.com', '//mms.pinduoduo.com',
                   'https://mms.pinduoduo.com.example.invalid', 'https://not-a-shop@mms.pinduoduo.com',
                   HOME+':invalid', HOME+':1234', 'https://[invalid', ADS, CASH)
        insecure = tab('http://mms.pinduoduo.com', PAGE)
        context = SimpleNamespace(pages=[insecure, tab(HOME, *invalid)])
        with self.assertRaises(ValueError):
            statement_sync.menu_link(context, '机会商品')
        insecure.get_by_text.assert_not_called()
        context.pages.append(tab(HOME, PAGE))
        self.assertEqual(statement_sync.menu_link(context, '机会商品'), PAGE)


class OpportunityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        clock = patch.object(ledger, 'stamp', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        frozen = patch.object(dt, 'datetime', Frozen)
        frozen.start()
        self.addCleanup(frozen.stop)

    def save(self, mid=3, checked=CAPTURE, price='¥12.35'):
        with closing(ledger.connect(self.folder)) as db:
            competition.save(db, mid, checked, '白砂糖', competition.parse([card(price=price)], '白砂糖'))

    def read(self, mid=3, start=DAY, end=DAY):
        return competition.read(self.folder, mid, start, end)

    def test_decimal_units_heat_and_deduplication(self):
        cards = [card(), card(heat='热度 300'), card(price='￥0.29'), card(price='¥23.8'),
                 card('红糖', '¥9'), card('其他品类', '￥0.01', '热度0')]
        rows = competition.parse(cards, '白砂糖')
        self.assertEqual([r['cents'] for r in rows], [1235, 29, 2380, 900, 1])
        self.assertEqual([r['related'] for r in rows], [True, True, True, False, False])
        self.assertEqual(rows[0]['heat'], '130+')
        self.assertTrue(all(type(r['cents']) is int for r in rows))
        self.assertEqual(len(competition.parse([card(f'白糖{x}') for x in range(80)], '白砂糖')), 60)

    def test_reject_script_characters_incomplete_cards_and_bad_units(self):
        bad = [None, 5, card('<script>样例</script>'), card('标题"引号'), card('白糖123456789'),
               card('商品\n新一行'), card(button='立即购买'), card(heat='销量 100'), card(heat='热度 1.2万')]
        bad.extend(card(price=p) for p in ('¥0.00', '12', '¥-5', '¥1.001', '¥1e2', '¥1~3', '¥1元', '¥1000000'))
        self.assertEqual(competition.parse(bad, '白砂糖'), [])

    def test_keyword_is_only_a_category_hint(self):
        self.assertEqual(competition.keyword(['特价白糖', '袋装白砂糖', '冰糖']), '白砂糖')
        self.assertEqual(competition.keyword(['单个未知品类']), '')
        self.assertEqual(competition.keyword(['耐磨 橡胶锤', '小号 橡胶锤']), '橡胶锤')
        self.assertFalse(competition.related('白砂糖', ''))
        for term, titles in [('鲜花', ('仿真玫瑰花', '鲜花 包装纸', '鲜花饼', '玫瑰花茶')),
                             ('白砂糖', ('无糖白砂糖替代', '白砂糖收纳罐', '白砂糖专用勺', '砂糖橘'))]:
            with self.subTest(term=term):
                self.assertFalse(any(competition.related(title, term) for title in titles))
        self.assertTrue(competition.related('新鲜玫瑰花束', '鲜花'))
        self.assertTrue(competition.related('袋装白沙糖', '白砂糖'))

    def test_search_only_uses_selected_shop_catalog(self):
        with closing(sqlite3.connect(self.folder/'pdd.db')) as db, db:
            db.execute('create table detail_goods(mall_id,goods_id,goods_name,is_onsale)')
            db.executemany('insert into detail_goods values(?,?,?,?)',
                           [(3,1,'玫瑰花束',1),(4,2,'一级白砂糖',1),(4,3,'白砂糖',1)])
        self.assertEqual(competition.search_term(self.folder, 3), '鲜花')
        self.assertEqual(competition.search_term(self.folder, 4), '白砂糖')
        self.assertEqual(competition.search_term(self.folder, 9), '')

    def test_shop_isolation_history_and_read_only_empty_store(self):
        self.assertEqual(self.read(), dict(day=None, checked=None, keyword='', rows=[], state='missing'))
        self.assertEqual(list(self.folder.iterdir()), [])
        with closing(ledger.connect(self.folder)) as db:
            self.assertEqual(self.read()['state'], 'missing')
            self.assertFalse(db.execute("select name from sqlite_master where name='opportunity_prices'").fetchone())
        self.save()
        self.save(4, price='¥7.50')
        self.save(3, NOW, '¥13.00')
        self.assertEqual(self.read()['rows'][0]['cents'], 1235)
        self.assertEqual(self.read(4)['rows'][0]['cents'], 750)
        self.assertEqual(self.read(9)['rows'], [])
        latest = self.read(start='2026-01-01', end='2026-01-02')
        self.assertEqual((latest['day'], latest['checked']), (NOW[:10], NOW))
        self.assertEqual(self.read(start=DAY, end=NOW[:10]), latest)
        self.assertEqual(self.read(start=None, end=None), latest)
        self.save(3, NOW, '¥15.00')
        self.assertEqual(self.read(start=DAY, end=NOW[:10])['rows'][0]['cents'], 1500)
        self.assertEqual(self.read(4)['rows'][0]['cents'], 750)
        self.assertEqual(self.read()['rows'][0]['cents'], 1235)

    def test_no_undated_quotes_and_timezone_is_beijing(self):
        self.save(checked='2026-01-14T16:05:00+00:00')
        before = self.read()
        self.assertEqual(before['checked'], DAY+'T00:05:00+08:00')
        for bad in (None, '', DAY, DAY+'T08:00:00', '2026-02-30T00:00:00+08:00', 'unknown'):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                self.save(checked=bad)
        with closing(ledger.connect(self.folder)) as db, db:
            rows = [(3, NOW[:10], ''), (3, '2026-01-14', CAPTURE), (4, '', ''), (5, DAY, None)]
            db.executemany("""insert into opportunity_prices values(?,?,?,'白砂糖','旧样本',1,'0',1)""", rows)
        self.assertEqual(self.read(start=DAY, end=NOW[:10]), before)
        self.assertEqual(self.read(4)['rows'], [])
        self.assertIsNone(self.read(5)['day'])

    def test_empty_or_failed_write_rolls_back(self):
        self.save()
        before = self.read()
        rows = competition.parse([card(price='¥30')], '白砂糖')
        with closing(ledger.connect(self.folder)) as db:
            with self.assertRaises(ValueError):
                competition.save(db, 3, CAPTURE, '白砂糖', [])
            with self.assertRaises(sqlite3.IntegrityError):
                competition.save(db, 3, CAPTURE, '白砂糖', rows*2)
        self.assertEqual(before, self.read())

    def popup(self, url):
        page = MagicMock(url=PAGE)
        popup = MagicMock(url=url)
        query = page.get_by_text.return_value.first
        box = query.locator.return_value.locator.return_value
        box.count.return_value = 1
        box.input_value.return_value = '白砂糖'
        page.expect_popup.return_value.__enter__.return_value.value = popup
        popup.get_by_text.return_value.evaluate_all.return_value = [card()]
        return page, popup, query

    def test_query_only_reads_cards_and_always_closes_result(self):
        page, popup, query = self.popup(RESULTS+'?page=1')
        rows = competition.fetch(page, '白砂糖')
        self.assertEqual(rows[0]['cents'], 1235)
        query.click.assert_called_once()
        popup.get_by_text.assert_called_once_with('发布同款', exact=True)
        popup.get_by_text.return_value.first.click.assert_not_called()
        popup.close.assert_called_once()
        page.close.assert_not_called()
        for wrong in ('https://example.invalid', PAGE, RESULTS.replace('https:', 'http:')):
            page, popup, _ = self.popup(wrong)
            with self.assertRaises(ValueError):
                competition.fetch(page, '白砂糖')
            popup.get_by_text.return_value.evaluate_all.assert_not_called()
            popup.close.assert_called_once()
        page = MagicMock(url=PAGE)
        page.get_by_text.return_value.evaluate_all.return_value = [card()]
        self.assertFalse(competition.fetch(page, '')[0]['related'])
        page.expect_popup.assert_not_called()
        page.get_by_text.return_value.first.click.assert_not_called()

    def test_failed_query_and_shop_switch_keep_older_snapshot(self):
        self.save()
        before = self.read()
        with patch.object(competition, 'search_term', return_value='白砂糖'), \
                patch.object(statement_sync, 'portal', return_value=nullcontext(None)), \
                patch('collect_details.resolve_mall_id', return_value=3) as identify, \
                patch.object(competition, 'fetch', side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                competition.collect(self.folder, None, 3, 0)
            self.assertEqual(before, self.read())
            identify.side_effect = [3, ValueError('shop changed')]
            with patch.object(competition, 'fetch', return_value=competition.parse([card(price='¥5')], '白砂糖')):
                with self.assertRaisesRegex(ValueError, 'shop changed'):
                    competition.collect(self.folder, None, 3, 0)
            # The scheduler reports an optional-source failure without deleting previous prices.
            ledger.mark(self.folder, 3, 'competition', 'error', '本次同步失败')
            self.assertEqual(self.read(start=DAY, end=NOW[:10]), dict(before, state='unavailable'))

    def test_daily_and_failure_cooldowns_avoid_repeat_queries(self):
        with patch.object(competition, 'search_term', return_value='白砂糖') as search, \
                patch.object(statement_sync, 'portal', return_value=nullcontext(None)) as portal, \
                patch('collect_details.resolve_mall_id', return_value=3) as identify, \
                patch.object(competition, 'fetch', return_value=competition.parse([card()], '白砂糖')):
            self.assertEqual(competition.collect(self.folder, None, 3, 0), 1)
            self.assertEqual(self.read()['checked'], NOW)
            competition.collect(self.folder, None, 3, 0)
            ledger.mark(self.folder, 4, 'competition', 'error', '暂不可用')
            competition.collect(self.folder, None, 4, 0)
            search.assert_called_once_with(self.folder, 3)
            self.assertEqual(identify.call_count, 2)
            portal.assert_called_once_with(None, 3, 0, '机会商品', competition.HOST)
