"""All products, credentials, HTTP exchanges and IDs below are synthetic."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import ops_product
import ops_publish as publish


MALL = '820100'
IMAGE = 'https://img.pddpic.com/synthetic/head.jpg'
DETAIL = 'https://img.pddpic.com/synthetic/detail.jpg'
PRODUCT = dict(name='合成测试杯', category='玻璃杯', brand='合成样品', origin='测试产地',
               materials='玻璃', sku='透明两件组', units=2, price=1300, promo=110, stock=13,
               cost=100, shipping=130, pack=35, ad=0, risk=0, feeBps=70, targetBps=500)
RULES = dict(goods_properties_rule=dict(properties=[
                  dict(ref_pid=77, required=True, is_sale=True, values=[dict(vid=7, value='透明', spec_id=101)])]),
             goods_service_rule=dict(goods_type_list=[1], goods_service_rule_map={
                  '1': dict(folt_rule=0, refundable_rule=2, shipment_limit_second_list=[86400, 172800])}),
             spu_rule=dict(control_type=0), two_pieces_discount_rule=dict(if_must_two_pieces_discount=False))
TEMPLATE = dict(approved=True, categoryPath=[10, 20, 30], templateId='60', specId='101',
                match={k: PRODUCT[k] for k in ('name', 'category', 'brand', 'origin', 'materials', 'sku', 'units')},
                ruleDigest=publish._digest(RULES), marketPrice=1700, weight=500, shipmentLimitSecond=86400,
                isRefundable=True, isFolt=False, detailGallery=[DETAIL], skuProperties=[],
                goodsProperties=[dict(ref_pid=77, vid=7, value='透明', spec_id=101)])
RECEIPT = dict(mallId=MALL, goodsId='9007199254740993', commitId='9007199254740995')


def draft(**fields):
    result = ops_product.build(dict(PRODUCT, **fields))
    result.update(singlePrice=1600, groupPrice=result['input']['price'], catId='30', templateId='60', specId='101')
    return result


class Publish(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root / f'pdd-publish-{MALL}.json'
        env = patch.dict(os.environ, CREDENTIALS_DIRECTORY=folder.name)
        env.start()
        self.addCleanup(env.stop)
        http = patch.object(publish.http.client, 'HTTPSConnection')
        self.http = http.start()
        self.addCleanup(http.stop)
        self.http.return_value.request.side_effect = self.capture
        response = self.http.return_value.getresponse.return_value
        response.status = 200
        response.read.side_effect = self.reply
        self.config = dict(enabled=True, allowSubmit=True, mallId=MALL, clientId='synthetic-app',
                           clientSecret='synthetic-only', accessToken='synthetic-token',
                           expiresAt=4102444800, templates=[deepcopy(TEMPLATE)])
        self.params = []
        self.rules = deepcopy(RULES)
        self.remote = MALL
        self.logistics = [dict(template_id=60)]
        self.commit = [dict(goods_commit_id=RECEIPT['commitId'], check_status=1)]
        self.add = dict(goods_add_response=dict(goods_id=int(RECEIPT['goodsId']),
                                                goods_commit_id=int(RECEIPT['commitId'])))
        self.leaf = True
        self.product = draft()

    def save(self):
        self.file.write_text(json.dumps(self.config), encoding='utf-8')

    def capture(self, verb, path, body, headers):
        self.assertEqual((verb, path), ('POST', '/api/router'))
        self.assertTrue(headers['Content-Type'].startswith('application/x-www-form-urlencoded'))
        fields = dict(parse_qsl(body.decode(), strict_parsing=True))
        sign = fields.pop('sign')
        secret = self.config['clientSecret']
        self.assertNotIn(secret.encode(), body)
        joined = ''.join(k + v for k, v in sorted(fields.items()))
        self.assertEqual(sign, hashlib.md5((secret + joined + secret).encode(),
                                           usedforsecurity=False).hexdigest().upper())
        self.assertEqual(fields['access_token'], self.config['accessToken'])
        self.assertEqual(fields['client_id'], self.config['clientId'])
        self.assertEqual(fields['data_type'], 'JSON')
        self.params.append(fields)

    def reply(self, limit):
        fields = self.params[-1]
        method = fields['type']
        self.assertGreater(limit, 0)
        if method == 'pdd.mall.info.get':
            obj = dict(mall_info_get_response=dict(mall_id=self.remote))
        elif method == 'pdd.goods.authorization.cats':
            cat = int(fields['parent_cat_id']) + 10
            row = dict(cat_id=cat, cat_name='玻璃杯', leaf=cat == 30 and self.leaf)
            obj = dict(goods_auth_cats_get_response=dict(goods_cats_list=[row]))
        elif method == 'pdd.goods.cat.rule.get':
            self.assertEqual(fields['cat_id'], '30')
            obj = dict(cat_rule_get_response=self.rules)
        elif method == 'pdd.goods.logistics.template.get':
            obj = dict(goods_logistics_template_get_response=dict(logistics_template_list=self.logistics))
        elif method == 'pdd.goods.add':
            if isinstance(self.add, Exception):
                raise self.add
            if isinstance(self.add, bytes):
                return self.add
            obj = self.add
        elif method == 'pdd.goods.commit.status.get':
            self.assertEqual(json.loads(fields['goods_commit_id_list']), [int(RECEIPT['commitId'])])
            obj = dict(goods_commit_status_get_response=dict(list=self.commit))
        else:
            self.fail(method)
        return json.dumps(obj).encode()

    def sent(self):
        return [p for p in self.params if p['type'] == 'pdd.goods.add']

    def submit(self):
        fp = publish.preview(MALL, self.product, IMAGE)['fingerprint']
        return publish.submit(MALL, self.product, IMAGE, fp)

    def test_disabled_and_other_shop_have_no_side_effects(self):
        self.assertFalse(publish.status(MALL)['enabled'])
        result = publish.preview(MALL, self.product, IMAGE)
        self.assertFalse(result['ready'])
        self.assertTrue(result['fingerprint'])
        self.assertTrue(result['blockers'])
        self.assertEqual(self.submit()['state'], 'blocked')
        self.save()
        for mid in ('820101', '../820100', '', None, True, '0', '０８２０１００'):
            self.assertFalse(publish.status(mid)['enabled'])
            self.assertFalse(publish.check(mid, self.product, IMAGE)['ready'])
        self.http.assert_not_called()

    def test_bad_expired_or_foreign_credentials(self):
        for changes in (dict(clientId=''), dict(accessToken=None), dict(expiresAt=1),
                        dict(enabled=1), dict(mallId='820101'), dict(clientSecret='foo\nbar')):
            with patch.dict(self.config, changes):
                self.save()
                self.assertFalse(publish.status(MALL)['enabled'])
                self.assertEqual(self.submit()['state'], 'blocked')
        self.file.write_text('{"enabled":true,"enabled":true}', encoding='utf-8')
        self.assertFalse(publish.status(MALL)['enabled'])
        self.assertEqual(self.submit()['state'], 'blocked')
        self.http.assert_not_called()

    def test_preview_is_offline_and_secrets_are_absent(self):
        self.save()
        self.assertTrue(publish.status(MALL)['configured'])
        result = publish.preview(MALL, self.product, IMAGE)
        self.assertTrue(result['ready'])
        self.assertFalse(result['online'])
        self.assertEqual(result['summary']['quantity'], 6)
        self.assertEqual(result['summary']['weight'], 500)
        self.http.assert_not_called()
        for value in ('clientId', 'clientSecret', 'accessToken'):
            self.assertNotIn(self.config[value], json.dumps(result))
        self.assertEqual(result['fingerprint'], publish.preview(MALL, draft(ad=10), IMAGE)['fingerprint'])
        self.assertNotEqual(result['fingerprint'], publish.preview(MALL, draft(stock=14), IMAGE)['fingerprint'])

    def test_bad_product_cannot_be_approved(self):
        self.save()
        for product in [draft(ad=None), draft(cost=990), draft(stock=1), draft(brand=''), draft(units=1),
                        dict(draft(), singlePrice=1300), dict(draft(), singlePrice=1800),
                        dict(draft(), singlePrice=True), dict(draft(), groupPrice=1190), dict(draft(), catId='40'),
                        dict(draft(), templateId='61'), dict(draft(), specId=True), dict(draft(), description='简'),
                        dict(draft(cost=990), pricing=draft()['pricing']), {}, None]:
            self.product = product
            self.assertEqual(self.submit()['state'], 'blocked', str(product))
        self.http.assert_not_called()

    def test_image_must_be_platform_hosted_without_secrets(self):
        self.save()
        for image in ['', None, 'http://img.pddpic.com/x.png', 'https://img.pddpic.com.evil.test/x.png',
                      'https://img.pddpic.com/x.png?key=token', 'https://fake@img.pddpic.com/x.jpg',
                      'https://img.pddpic.com:443/x.png', 'https://img.pddpic.com/../file']:
            self.assertFalse(publish.preview(MALL, self.product, image)['ready'])
        self.http.assert_not_called()

    def test_missing_ambiguous_or_unapproved_template(self):
        for templates in ([], [TEMPLATE, TEMPLATE], [dict(TEMPLATE, approved=1)],
                          [dict(TEMPLATE, isOnsale=False)],
                          [dict(TEMPLATE, categoryPath=[10, 10, 30])],
                          [dict(TEMPLATE, detailGallery=['https://evil.test/x.jpg'])],
                          [dict(TEMPLATE, goodsProperties=[dict(ref_pid=77, spec_id=102, vid=7)])],
                          [dict(TEMPLATE, isRefundable='false')], [dict(TEMPLATE, ruleDigest='')]):
            self.config.update(templates=templates)
            self.save()
            self.assertEqual(self.submit()['state'], 'blocked')
        self.http.assert_not_called()

    def test_readonly_credential_can_obtain_rule_digest_without_posting(self):
        self.config.update(allowSubmit=False, templates=[dict(TEMPLATE, ruleDigest='', approved=False)])
        self.save()
        self.assertFalse(publish.status(MALL)['configured'])
        result = publish.check(MALL, self.product, IMAGE)
        self.assertEqual(result['ruleDigest'], TEMPLATE['ruleDigest'])
        self.assertFalse(result['ready'])
        self.assertEqual(self.submit()['state'], 'blocked')
        self.assertFalse(self.sent())

    def test_filtered_brand_cannot_be_approved_even_if_template_matches(self):
        self.config['templates'][0]['match']['brand'] = '品牌官方授权'
        self.product = draft(brand='品牌官方授权')
        self.save()
        self.assertIn('请核实品名、类目、品牌和实物规格', self.submit()['blockers'])
        self.http.assert_not_called()

    def test_stale_approval_or_malformed_fingerprint(self):
        self.save()
        fingerprint = publish.preview(MALL, self.product, IMAGE)['fingerprint']
        self.config['templates'][0]['weight'] += 1
        self.save()
        for fp in [fingerprint, '', None, True, '中文']:
            self.assertEqual(publish.submit(MALL, self.product, IMAGE, fp)['state'], 'blocked')
        self.http.assert_not_called()

    def test_online_check_uses_official_store_and_category_not_user_supplied_identity(self):
        self.save()
        self.remote = '820101'
        self.assertEqual(self.submit()['state'], 'blocked')
        self.assertEqual(len(self.params), 1)
        self.remote = MALL
        self.leaf = False
        self.assertEqual(self.submit()['state'], 'blocked')
        self.leaf = True
        self.logistics = [dict(template_id=99)]
        self.assertEqual(self.submit()['state'], 'blocked')
        self.assertFalse(self.sent())

    def test_category_read_only_rechecked_at_submit(self):
        self.save()
        result = publish.check(MALL, self.product, IMAGE)
        self.assertTrue(result['ready'] and result['online'])
        self.assertEqual([p['parent_cat_id'] for p in self.params if 'parent_cat_id' in p], ['0', '10', '20'])
        self.assertFalse(self.sent())
        self.rules['new_key'] = True
        denied = publish.submit(MALL, self.product, IMAGE, result['fingerprint'])
        self.assertFalse(denied['ready'])
        self.assertNotEqual(result['ruleDigest'], denied['ruleDigest'])
        self.assertFalse(self.sent())

    def test_template_approval_cannot_override_mandatory_platform_rules(self):
        for change in (dict(goods_properties_rule=dict(properties=[dict(ref_pid=14, required=True)])),
                       dict(goods_service_rule=dict(goods_type_list=[])), dict(spu_rule=dict(control_type=1)),
                       dict(spu_rule=dict(control_type=False)),
                       dict(two_pieces_discount_rule=dict(if_must_two_pieces_discount=True))):
            self.rules = dict(RULES, **change)
            self.config['templates'][0].update(ruleDigest=publish._digest(self.rules))
            self.save()
            self.assertEqual(self.submit()['state'], 'blocked')
        self.assertFalse(self.sent())

    def test_one_post_correct_prices_stock_response_and_wire_privacy(self):
        self.save()
        result = self.submit()
        self.assertEqual(result['state'], 'submitted')
        for key, value in RECEIPT.items():
            self.assertEqual(result[key], value)
        self.assertEqual(len(self.sent()), 1)
        fields = self.sent()[0]
        self.assertEqual(fields['goods_name'], self.product['title'])
        self.assertEqual(fields['goods_desc'], self.product['description'])
        self.assertEqual(fields['is_folt'], 'false')
        self.assertEqual(json.loads(fields['carousel_gallery']), [IMAGE])
        self.assertEqual(json.loads(fields['detail_gallery']), [DETAIL])
        sku, = json.loads(fields['sku_list'])
        self.assertEqual((sku['quantity'], sku['price'], sku['multi_price'], sku['spec_id_list']),
                         (6, 1600, 1300, '[101]'))
        self.assertFalse({'cost', 'promo', 'ad', 'input', 'pricing', 'accessToken', 'clientSecret'} & fields.keys())
        for call in self.http.call_args_list:
            self.assertEqual(call.args[0], 'gw-api.pinduoduo.com')

    def test_explicit_rejection_does_not_echo_platform_diagnostics(self):
        self.save()
        self.add = dict(error_response=dict(error_code=50001, error_msg=self.config['accessToken']))
        result = self.submit()
        self.assertEqual(result['state'], 'blocked')
        self.assertIn('50001', result['message'])
        self.assertNotIn(self.config['accessToken'], json.dumps(result))

    def test_uncertain_add_never_retries_or_reports_success(self):
        self.save()
        for add in [b'invalid', b'{"goods_add_response":{"goods_id":1,"goods_id":2,"goods_commit_id":3}}',
                    TimeoutError('no receipt'), {}, dict(goods_add_response=dict(goods_id=123)),
                    dict(goods_add_response=dict(goods_commit_id=True, goods_id=1))]:
            self.add = add
            self.params.clear()
            self.assertEqual(self.submit()['state'], 'uncertain')
            self.assertEqual(len(self.sent()), 1)

    def test_review_never_crosses_store_or_exposes_tokens(self):
        self.save()
        self.assertEqual(publish.review(MALL, dict(RECEIPT, mallId='820101'))['state'], 'unknown')
        self.http.assert_not_called()
        self.remote = '820101'
        self.assertEqual(publish.review(MALL, RECEIPT)['state'], 'unknown')
        self.remote = MALL
        for code, expected in enumerate(('editing', 'reviewing', 'approved', 'rejected')):
            self.commit[0].update(check_status=code, reject_comment='属性不符 ' + self.config['accessToken'])
            result = publish.review(MALL, RECEIPT)
            self.assertEqual(result['state'], expected)
            self.assertNotIn(self.config['accessToken'], json.dumps(result))
            self.assertEqual(result['rejectReason'], '属性不符 ***' if code == 3 else '')
        self.assertFalse(self.sent())

    def test_review_requires_a_unique_exact_record_and_known_state(self):
        self.save()
        row = self.commit[0]
        for rows in [[], [row, row], [dict(row, goods_commit_id=8)], [dict(row, goods_id=9)],
                     [dict(row, check_status=99)], [dict(row, check_status=True)]]:
            self.commit = rows
            result = publish.review(MALL, RECEIPT)
            self.assertEqual(result['state'], 'unknown')
        self.assertFalse(self.sent())


if __name__ == '__main__':
    unittest.main()
