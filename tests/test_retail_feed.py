"""Per-shop retail feed contract. Only synthetic fixtures and stubbed HTTPS."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import retail_feed as retail


SHOP = 37001
PRODUCT = dict(goods_name='测试白砂糖 2 斤', goods_sign='Synthetic_Signed_Product-1',
               mall_id='37002', min_group_price='1390', min_normal_price=2000, sales_tip='1.2万+',
               coupon_discount=100, promotion_rate=500, search_id='discard', mall_name='未存店名')


class RetailFeed(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / f'pdd-retail-{SHOP}.json'
        self.db = self.root / 'collection.db'
        self.time = dt.datetime(2026, 9, 2, 5, 1, tzinfo=retail.ledger.TZ)
        self.cfg = dict(enabled=True, mallId=SHOP, clientId='synthetic-id',
                        clientSecret='not-a-secret', retailAnalysisApproved=True,
                        retentionDays=90, expiresAt=4102444800, pid='1800_1')
        self.api = Mock(return_value=SHOP)
        self.items = [PRODUCT]
        self.environment = self.start(patch.dict(os.environ, CREDENTIALS_DIRECTORY=temp.name))
        self.start(patch.dict(sys.modules, collect_details=SimpleNamespace(resolve_mall_id=self.api)))
        self.start(patch.object(retail.ledger, 'stamp', side_effect=lambda: self.time.isoformat()))
        self.http = self.start(patch.object(retail.http.client, 'HTTPSConnection'))
        self.response = self.http.return_value.getresponse.return_value
        self.response.status = 200
        self.response.read.side_effect = self.reply
        with closing(sqlite3.connect(self.root / 'pdd.db')) as db, db:
            db.execute('create table detail_goods(mall_id integer, goods_id integer, goods_name text, is_onsale integer)')
            db.executemany('insert into detail_goods values(?,?,?,?)', [
                (SHOP, 100, '本店独家白砂糖原始标题', 1), (37002, 101, '鲜花', 1), (37002, 102, '花束', 1)])

    def start(self, patcher):
        obj = patcher.start()
        self.addCleanup(patcher.stop)
        return obj

    def save(self):
        self.file.write_text(json.dumps(self.cfg), encoding='utf-8')

    def reply(self, limit):
        self.assertGreater(limit, 0)
        payload = dict(goods_search_response=dict(goods_list=self.items, total_count=len(self.items)))
        return json.dumps(payload).encode()

    def run_daily(self):
        return retail.collect(self.root, object(), SHOP, 0)

    def read(self):
        return retail.read(self.root, SHOP)

    def next_day(self, days=1):
        self.time += dt.timedelta(days=days)

    def test_missing_config_no_browser_requests_or_writes(self):
        self.assertEqual(self.read()['state'], 'disabled')
        self.assertEqual(retail.history(self.root, SHOP), [])
        self.assertIsNone(self.run_daily())
        self.save()
        for mid in (37002, '../37001', 'invalid', True, None):
            self.assertFalse(retail.read(self.root, mid)['rows'])
            self.assertIsNone(retail.collect(self.root, object(), mid, 0))
        self.assertFalse(self.db.exists())
        self.http.assert_not_called()
        self.api.assert_not_called()

    def test_regular_key_without_scope_expiry_or_retention_is_insufficient(self):
        for changes in [dict(enabled=False), dict(mallId=37002), dict(retailAnalysisApproved=1),
                        dict(retailAnalysisApproved=False), dict(expiresAt=2), dict(clientSecret=''),
                        dict(retentionDays=True), dict(retentionDays=0), dict(retentionDays=91),
                        dict(pid='x'), dict(allowedTerms=['invalid'])]:
            with patch.dict(self.cfg, changes):
                self.save()
                self.assertIsNone(self.run_daily())
                self.assertIn(self.read()['state'], ('limited', 'disabled'))
        self.file.write_text('{"enabled":true,"enabled":false}', encoding='utf-8')
        self.assertEqual(self.read()['state'], 'limited')
        self.http.assert_not_called()
        self.api.assert_not_called()
        self.assertFalse(self.db.exists())

    def test_whitelist_and_wrong_active_shop_guard(self):
        self.cfg.update(allowedTerms=['鲜花'])
        self.save()
        self.assertIsNone(self.run_daily())
        self.api.assert_not_called()
        self.cfg.update(allowedTerms=['白砂糖'])
        self.save()
        self.api.side_effect = ValueError('wrong active shop')
        with self.assertRaises(ValueError):
            self.run_daily()
        self.http.assert_not_called()
        self.assertFalse(self.db.exists())

    def test_signed_official_search_only_approved_term_leaves_device(self):
        self.save()
        self.assertEqual(self.run_daily(), 1)
        self.assertIsNone(self.run_daily())
        self.http.assert_called_once_with('gw-api.pinduoduo.com', timeout=10)
        verb, url, body, headers = self.http.return_value.request.call_args.args
        self.assertEqual((verb, url), ('POST', '/api/router'))
        params = dict(parse_qsl(body.decode(), strict_parsing=True))
        sign = params.pop('sign')
        secret = self.cfg['clientSecret']
        text = secret + ''.join(k + v for k, v in sorted(params.items())) + secret
        self.assertEqual(sign, hashlib.md5(text.encode(), usedforsecurity=False).hexdigest().upper())
        self.assertEqual(params, dict(type='pdd.ddk.goods.search', data_type='JSON', keyword='白砂糖',
                         client_id='synthetic-id', pid='1800_1', page='1', page_size='40',
                         timestamp=str(int(self.time.timestamp()))))
        self.assertTrue(headers['Content-Type'].startswith('application/x-www-form-urlencoded'))
        out = self.read()
        self.assertEqual(out['state'], 'ok')
        self.assertEqual(out['checked'], self.time.isoformat())
        row, = out['rows']
        self.assertEqual((row['level'], row['sku'], row['channel']), ('goods', '', 'retail'))
        self.assertEqual((row['price'], row['priceMax']), (1390, None))
        self.assertEqual((row['sales'], row['salesLower'], row['salesUnit']), (12000, True, '件'))
        self.assertIn('未标周期', row['period'])
        for value in (secret, self.cfg['clientId'], self.cfg['pid'], PRODUCT['goods_sign'],
                      PRODUCT['mall_name'], 'promotion_rate', 'min_normal_price', 'search_id'):
            self.assertNotIn(value, json.dumps(out, ensure_ascii=False))
            self.assertNotIn(value.encode(), self.db.read_bytes())

    def test_alternate_keys_do_not_cross_shop_or_credentials(self):
        self.save()
        self.run_daily()
        self.assertTrue(self.read()['rows'])
        for changes in [dict(clientId='new-app'), dict(retentionDays=0), dict(enabled=False),
                        dict(allowedTerms=['鲜花']), dict(expiresAt=3), dict(pid='1800_2')]:
            with patch.dict(self.cfg, changes):
                self.save()
                self.assertFalse(self.read()['rows'])
                self.assertFalse(retail.history(self.root, SHOP))
        other = self.root / 'pdd-retail-37002.json'
        other.write_text(json.dumps(dict(self.cfg, mallId=37002)), encoding='utf-8')
        self.assertFalse(retail.read(self.root, 37002)['rows'])
        self.assertFalse(retail.history(self.root, 37002))

    def test_ignore_self_conflicts_ineligible_products_and_unsafe_text(self):
        self.save()
        self.items = [PRODUCT, PRODUCT, dict(PRODUCT, min_group_price=1199)]
        self.items.extend(dict(PRODUCT, goods_sign='p' + str(i), **change) for i, change in enumerate([
            dict(mall_id=SHOP), dict(mall_id=None), dict(goods_name='白砂糖手机00000000000'),
            dict(goods_name='白砂糖罐'), dict(goods_name='鲜花'), dict(only_scene_auth=True),
            dict(plan_type=3), dict(goods_labels=[1]), dict(min_group_price=0, sales_tip='未知')]))
        self.items.append(dict(PRODUCT, goods_sign='different', sales_tip='0'))
        self.assertEqual(self.run_daily(), 1)
        row, = self.read()['rows']
        self.assertEqual(row['sales'], 0)
        self.assertFalse(row['salesLower'])

    def test_display_units_unknowns_and_lower_bounds(self):
        for text, expected in [('230件', (230, False)), ('已售 12+', (12, True)), ('10万+', (100000, True)),
                               ('1.23万+件', (12300, True)), ('1.25万', (None, False)), ('100单', (None, False)),
                               ('1.5', (None, False)), ('月销123', (None, False)), (True, (None, False)),
                               (None, (None, False))]:
            self.assertEqual(retail._sales(text), expected)
        self.save()
        self.items = [dict(PRODUCT, min_group_price=None), dict(PRODUCT, goods_sign='p2', sales_tip='热销')]
        self.assertEqual(self.run_daily(), 2)
        first, second = self.read()['rows']
        self.assertIsNone(first['price'])
        self.assertIsNone(second['sales'])

    def test_changed_login_during_call_cannot_save_rows(self):
        self.save()
        self.api.side_effect = [SHOP, ValueError('changed shop')]
        self.assertEqual(self.run_daily(), 0)
        self.assertEqual(self.read()['state'], 'unavailable')
        self.assertFalse(retail.history(self.root, SHOP))
        self.assertIsNone(self.read()['checked'])

    def test_concurrent_jobs_reserve_the_same_beijing_day_once(self):
        self.save()
        with ThreadPoolExecutor(max_workers=3) as pool:
            outcomes = [f.result() for f in [pool.submit(self.run_daily) for _ in range(3)]]
        self.assertCountEqual(outcomes, [1, None, None])
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(len(retail.history(self.root, SHOP)), 1)

    def test_revocation_during_call_cannot_save_rows(self):
        self.save()
        def withdraw(limit):
            self.cfg.update(retailAnalysisApproved=False)
            self.save()
            return self.reply(limit)
        self.response.read.side_effect = withdraw
        self.assertEqual(self.run_daily(), 0)
        self.cfg.update(retailAnalysisApproved=True)
        self.save()
        self.assertFalse(retail.history(self.root, SHOP))
        self.assertEqual(self.read()['state'], 'limited')
        self.assertIsNone(self.run_daily())
        self.assertEqual(self.http.call_count, 1)

    def test_historical_capture_expiry_survives_new_longer_grant(self):
        self.cfg['expiresAt'] = int(self.time.timestamp()) + 30
        self.save()
        self.run_daily()
        self.time += dt.timedelta(minutes=1)
        self.cfg['expiresAt'] = 4102444800
        self.save()
        self.assertFalse(retail.history(self.root, SHOP))
        self.assertIsNone(self.run_daily())
        self.assertEqual(self.http.call_count, 1)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('select items from retail_days').fetchone()[0], '[]')

    def test_removed_grant_cannot_access_expired_records_or_trigger_new_search(self):
        self.cfg['retentionDays'] = 1
        self.save()
        self.run_daily()
        self.cfg.update(enabled=False)
        self.save()
        self.next_day()
        self.assertIsNone(self.run_daily())
        self.assertEqual(self.http.call_count, 1)
        self.assertFalse(retail.history(self.root, SHOP))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('select count(*) from retail_days').fetchone()[0], 0)

    def test_external_failure_badge_keeps_the_original_capture_time(self):
        self.save()
        self.run_daily()
        first = self.read()
        self.next_day()
        retail.ledger.mark(self.root, SHOP, 'retail_feed', 'error', 'transient')
        latest = self.read()
        self.assertEqual(latest['state'], 'unavailable')
        self.assertEqual(latest['rows'], first['rows'])
        self.assertEqual(latest['checked'], first['checked'])
        self.assertEqual(latest['attempt'], self.time.isoformat())

    def test_failed_or_empty_request_once_daily_preserves_last_good(self):
        self.save()
        self.run_daily()
        prior = self.read()
        for n, status in enumerate([403, 429, 500, 200]):
            self.next_day()
            self.response.status = status
            self.items = []
            self.assertEqual(self.run_daily(), 0)
            self.assertIsNone(self.run_daily())
            result = self.read()
            self.assertEqual(result['rows'], prior['rows'])
            self.assertEqual(result['checked'], prior['checked'])
            self.assertEqual(result['attempt'], self.time.isoformat())
            expected = 'limited' if status == 403 else 'missing' if status == 200 else 'unavailable'
            self.assertEqual(result['state'], expected)
            self.assertEqual(self.http.call_count, n + 2)
        self.assertEqual(retail.history(self.root, SHOP), prior['rows'])

    def test_timeout_ambiguous_or_malformed_data_is_not_zero(self):
        self.save()
        for reply in [TimeoutError(), b'{}', b'{"goods_search_response":{"goods_list":[],"total_count":10}}',
                      b'{"error_response":{"error_msg":"must-never-be-saved"}}', b'x'*2097153,
                      b'{"goods_search_response":{"goods_list":[],"goods_list":[{}]}}']:
            self.response.read.side_effect = [reply]
            self.assertEqual(self.run_daily(), 0)
            self.assertIsNone(self.run_daily())
            self.assertEqual(self.read()['state'], 'unavailable')
            self.assertFalse(self.read()['rows'])
            self.next_day()
        self.assertNotIn(b'must-never-be-saved', self.db.read_bytes())

    def test_history_key_stable_for_price_changes_retention_and_staleness(self):
        self.save()
        self.run_daily()
        first, = self.read()['rows']
        self.next_day(8)
        self.assertEqual(self.read()['state'], 'stale')
        self.items = [dict(PRODUCT, min_group_price=1380, sales_tip='1.5万+')]
        self.run_daily()
        last, = self.read()['rows']
        self.assertEqual(first['key'], last['key'])
        self.assertEqual(retail.history(self.root, SHOP), [last, first])
        self.next_day(82)
        self.assertEqual(retail.history(self.root, SHOP), [last])
        self.cfg.update(retentionDays=1)
        self.save()
        self.assertFalse(retail.history(self.root, SHOP))
        self.run_daily()
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('select count(*) from retail_days').fetchone()[0], 1)

    def test_tampered_or_unscoped_snapshot_cannot_become_sku(self):
        self.save()
        self.run_daily()
        prior = self.read()['rows']
        self.next_day()
        self.run_daily()
        row, = self.read()['rows']
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('update retail_days set items=? where day=?',
                       (json.dumps([dict(row, level='sku', sku='2斤')]), str(self.time.date())))
        self.assertEqual(self.read()['state'], 'unavailable')
        self.assertEqual(self.read()['rows'], prior)
        self.assertEqual(retail.history(self.root, SHOP), prior)


if __name__ == '__main__':
    unittest.main()
