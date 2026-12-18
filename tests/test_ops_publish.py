"""All products, credentials, HTTP exchanges and IDs below are synthetic."""
from copy import deepcopy
from contextlib import closing
from email import policy
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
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


def jpeg():
    """Generate a flat 480x480 monochrome JPEG without any camera metadata."""
    def segment(tag, data):
        return bytes([255, tag]) + (len(data) + 2).to_bytes(2, 'big') + data
    codes = b'\x01' + bytes(16)
    return (b'\xff\xd8' + segment(0xe0, b'JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00')
            + segment(0xdb, b'\x00' + b'\x01' * 64)
            + segment(0xc0, b'\x08\x01\xe0\x01\xe0\x01\x01\x11\x00')
            + segment(0xc4, b'\x00' + codes + b'\x10' + codes)
            + segment(0xda, b'\x01\x01\x00\x00\x3f\x00') + bytes(900) + b'\xff\xd9')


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

    def test_image_permission_is_separate_checks_expiry_and_store(self):
        self.save()
        self.assertFalse(publish.status(MALL)['uploadEnabled'])
        for enabled in (False, 1, 'true'):
            self.config['allowImageUpload'] = enabled
            self.save()
            with self.assertRaises(ValueError):
                publish.upload_image(MALL, jpeg())
        self.config.update(allowImageUpload=True, expiresAt=1)
        self.save()
        with self.assertRaises(ValueError):
            publish.upload_image(MALL, jpeg())
        self.http.assert_not_called()
        self.config.update(expiresAt=4102444800)
        self.save()
        self.remote = '820101'
        with self.assertRaisesRegex(ValueError, '平台令牌'):
            publish.upload_image(MALL, jpeg())
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(self.http.call_args.args[0], 'gw-api.pinduoduo.com')

    def test_invalid_or_unredacted_original_stays_local(self):
        self.config.update(allowImageUpload=True)
        self.save()
        raw = jpeg()
        for invalid in (None, {}, 'filename.jpg', b'png', raw[:-2], raw[:40] + bytes(1048576) + raw[40:],
                        raw[:2] + b'\xff\xe1\x00\x08Exif\x00\x00' + raw[2:],
                        raw.replace(b'\x01\xe0\x01\xe0', b'\x01\xe0\x01\x00'),
                        raw.replace(b'\x01\xe0\x01\xe0', b'\x08\x00\x01\xe0')):
            with self.assertRaisesRegex(ValueError, 'JPEG'):
                publish.upload_image(MALL, invalid)
        self.http.assert_not_called()

    def upload_capture(self, verb, path, body, headers):
        if path == '/api/router':
            return self.capture(verb, path, body, headers)
        self.assertEqual((verb, path), ('POST', '/api/upload'))
        mime = headers['Content-Type']
        data = BytesParser(policy=policy.default).parsebytes(('Content-Type: ' + mime + '\r\n\r\n').encode() + body)
        self.assertEqual(data.get_content_type(), 'multipart/form-data')
        files = [part for part in data.iter_parts() if part.get_filename()]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].get_param('name', header='content-disposition'), 'file')
        self.assertEqual(files[0].get_payload(decode=True), jpeg())
        fields = {part.get_param('name', header='content-disposition'): part.get_content()
                  for part in data.iter_parts() if not part.get_filename()}
        sign = fields.pop('sign')
        secret = self.config['clientSecret']
        self.assertNotIn(secret.encode(), body)
        joined = ''.join(k + v for k, v in sorted(fields.items()))
        self.assertEqual(sign, hashlib.md5((secret + joined + secret).encode(),
                                           usedforsecurity=False).hexdigest().upper())
        self.assertEqual(fields['type'], 'pdd.goods.filespace.image.upload')
        self.params.append(fields)

    def test_picture_upload_submits_only_one_file_into_authorized_store(self):
        self.config.update(allowImageUpload=True, allowSubmit=False)
        self.save()
        self.assertTrue(publish.status(MALL)['uploadEnabled'])
        self.assertFalse(publish.status(MALL)['configured'])
        self.http.return_value.request.side_effect = self.upload_capture
        self.http.return_value.getresponse.return_value.read.side_effect = [
            b'{"mall_info_get_response":{"mall_id":820100}}',
            json.dumps(dict(goods_filespace_image_upload_response=dict(url=IMAGE, file_id='1234'))).encode()]
        self.assertEqual(publish.upload_image(MALL, jpeg()), IMAGE)
        self.assertEqual([call.args[0] for call in self.http.call_args_list],
                         ['gw-api.pinduoduo.com', 'gw-upload.pinduoduo.com'])
        self.assertFalse(self.sent())

    def test_no_picture_retry_or_echo_on_ambiguous_response(self):
        self.config.update(allowImageUpload=True)
        self.save()
        self.http.return_value.request.side_effect = self.upload_capture
        for reply in (TimeoutError(), b'{}', b'bad', b'{"error_response":{"error_code":500,"error_msg":"secret"}}',
                      json.dumps(dict(goods_filespace_image_upload_response=dict(
                          url=IMAGE + '?secret', file_id=42))).encode()):
            self.http.reset_mock()
            self.http.return_value.getresponse.return_value.read.side_effect = [
                b'{"mall_info_get_response":{"mall_id":820100}}', reply]
            with self.assertRaises(ValueError) as caught:
                publish.upload_image(MALL, jpeg())
            self.assertNotIn('secret', str(caught.exception))
            self.assertEqual(self.http.call_count, 2)
            self.assertFalse(self.sent())

    def bundle(self):
        first = self.config['templates'][0]
        first.update(listingGroup='cup', carouselGallery=[IMAGE, IMAGE.replace('head', 'side')])
        self.rules['goods_properties_rule']['properties'][0]['values'].append(dict(vid=8, value='蓝', spec_id=102))
        first['ruleDigest'] = publish._digest(self.rules)
        second = dict(deepcopy(first), specId='102', weight=250, thumbUrl=IMAGE.replace('head', 'blue'),
                      match=dict(first['match'], sku='蓝色单件组', units=1),
                      goodsProperties=[dict(ref_pid=77, vid=8, value='蓝', spec_id=102)])
        self.config['templates'].append(second)
        self.save()
        self.product = draft(brand='', category='', origin='', materials='')
        for key in ('catId', 'templateId', 'specId'):
            del self.product[key]
        self.product['variants'] = [
            dict(input=deepcopy(self.product['input']), singlePrice=1600, groupPrice=1300),
            dict(input=dict(self.product['input'], sku='蓝色单件组', units=1, stock=8, price=900),
                 singlePrice=1200, groupPrice=900)]
        self.product, image = publish.autofill(MALL, self.product)
        self.assertEqual(image, IMAGE)
        return self.product['variants']

    def test_legacy_bundle_fixed_weight_conflict_blocks_publication(self):
        rows=self.bundle()
        self.product['input']['name']='白砂糖5斤'
        for r in rows:
            r['input'].update(name='白砂糖5斤',sku='1公斤')
        self.product['input']['sku']='1公斤'
        result=publish.preview(MALL,self.product,IMAGE)
        self.assertFalse(result['ready'])
        self.assertIn('规格净重不一致',str(result['blockers']))
        self.http.assert_not_called()

    def test_bundle_one_request_separate_stock_prices_images_and_properties(self):
        rows = self.bundle()
        self.assertEqual(self.product['input']['brand'], PRODUCT['brand'])
        self.assertEqual(self.product['catId'], '30')
        self.assertIn('蓝色单件组', self.product['description'])
        self.assertNotIn('透明两件组', self.product['title'])
        self.assertEqual([r['specId'] for r in rows], ['101', '102'])
        view = publish.preview(MALL, self.product, IMAGE)
        self.assertTrue(view['ready'], view['blockers'])
        self.assertEqual([r['quantity'] for r in view['summary']['variants']], [6, 8])
        self.http.assert_not_called()
        self.assertTrue(publish.check(MALL, self.product, IMAGE)['online'])
        self.assertFalse(self.sent())
        self.assertEqual(self.submit()['state'], 'submitted')
        sent, = self.sent()
        self.assertEqual(json.loads(sent['carousel_gallery']), self.product['carouselGallery'])
        self.assertEqual(json.loads(sent['detail_gallery']), [DETAIL])
        self.assertEqual([v['spec_id'] for v in json.loads(sent['goods_properties'])], [101, 102])
        skus = json.loads(sent['sku_list'])
        self.assertEqual([(r['spec_id_list'], r['price'], r['multi_price'], r['quantity'], r['weight'])
                          for r in skus], [('[101]', 1600, 1300, 6, 500), ('[102]', 1200, 900, 8, 250)])
        self.assertEqual(skus[1]['thumb_url'], rows[1]['image'])
        self.assertNotIn('cost', sent['sku_list'])

    def test_launch_workflow_end_to_end_honors_demo_owner_and_approval_scope(self):
        import ops_center as center
        self.bundle()
        key = 'a' * 32
        (self.root / key).mkdir()
        with closing(sqlite3.connect(self.root / 'registry.db')) as db, db:
            db.execute('create table accounts(id,workspace,mall,label,status)')
            db.execute("insert into accounts values(?,'shop',?,'测试店','ready')", (key, MALL))

        def call(op, role='owner', **kw):
            return center.perform(self.root, 'shop', role,
                                  dict(op=op, shop=key, mall=MALL, nonce=uuid.uuid4().hex, **kw))

        for demo in (True, False):
            plan = call('plan', demo=demo, input=dict(name=PRODUCT['name'],
                        specs=[1, 2], cost=100, goal=300, unit='件', shipping=110, pack=20,
                        feeBps=60, promo=0, risk=0))
            choice = call('selectPlan', id=plan['id'], plan='balanced', units=[1, 2])
            for t in self.config['templates']:
                t['match']['sku'] = str(t['match']['units']) + '件'
            self.save()
            draft = call('launchDraft', id=choice['id'], verified=True,
                         variants=[dict(units=s['units'], stock=3) for s in choice['variants']])
            self.assertEqual([v['quantity'] for v in draft['preview']['summary']['variants']], [3, 3])
            self.assertEqual(call('check', id=draft['id'])['report']['online'], True)
            if demo:
                with self.assertRaises(center.Invalid):
                    call('request', id=draft['id'])
                self.assertFalse(self.sent())
                continue
            pending = call('request', 'operator', id=draft['id'])
            approval = dict(id=draft['id'], approval=pending['approval'], confirmation='确认发布' + MALL,
                            fingerprint=pending['preview']['fingerprint'])
            with self.assertRaises(PermissionError):
                call('confirm', 'operator', **approval)
            with self.assertRaises(center.Invalid):
                call('confirm', **dict(approval, fingerprint='f' * 64))
            self.assertFalse(self.sent())
            self.assertEqual(call('confirm', **approval)['state'], 'submitted')
            with self.assertRaises(center.Invalid):
                call('confirm', **approval)
            self.assertEqual(len(self.sent()), 1)
            self.assertEqual(len(json.loads(self.sent()[0]['sku_list'])), 2)
            self.assertEqual(call('review', id=draft['id'])['state'], 'reviewing')

    def test_incomplete_bundle_can_rehearse_without_unknown_prices_or_stock_becoming_zero(self):
        self.bundle()
        self.file.unlink()
        self.product['variants'][1].update(singlePrice=None, groupPrice=None)
        self.product['variants'][1]['input'].update(price=None, stock=None, cost=None)
        view = publish.preview(MALL, self.product, '')
        self.assertFalse(view['ready'])
        self.assertTrue(view['fingerprint'])
        self.assertEqual(view['summary']['variants'][0]['quantity'], 6)
        self.assertIsNone(view['summary']['variants'][1]['quantity'])
        self.assertIsNone(view['summary']['variants'][1]['groupPrice'])
        self.assertEqual(self.submit()['state'], 'blocked')
        self.http.assert_not_called()

    def test_each_variant_must_be_valid_no_partial_submission(self):
        first, other = self.bundle()
        for change in (dict(groupPrice=810), dict(singlePrice=870), dict(specId='101'), dict(specId=True),
                       dict(image='https://invalid.test/unsafe.jpeg'), dict(pricing={}),
                       *[dict(input=dict(other['input'], **v)) for v in
                         (dict(stock=0), dict(cost=980), dict(ad=None), dict(sku='透明两件组'), dict(name='果汁'))]):
            with patch.dict(other, change):
                self.assertEqual(self.submit()['state'], 'blocked')
        with patch.dict(first, singlePrice=1650):
            self.assertEqual(self.submit()['state'], 'blocked')
        for change in (dict(variants=[]), dict(variants=None), dict(variants=[first] * 51),
                       dict(carouselGallery=[DETAIL]), dict(detailGallery=[IMAGE + '?token=x']),
                       dict(description='随意文案' * 6), dict(title='不匹配的标题')):
            with patch.dict(self.product, change):
                self.assertEqual(self.submit()['state'], 'blocked')
        self.http.assert_not_called()

    def test_autofill_requires_unique_useable_full_set_never_overwrites_stock(self):
        self.bundle()
        self.config['templates'].append(deepcopy(self.config['templates'][1]))
        self.save()
        item = deepcopy(self.product)
        del item['catId']
        item['variants'][1].pop('specId')
        result, _ = publish.autofill(MALL, item, IMAGE)
        self.assertNotIn('catId', result)
        self.assertEqual(self.submit()['state'], 'blocked')
        item['variants'][0]['input']['stock'] += 1
        with self.assertRaises(ValueError):
            publish.autofill(MALL, item, IMAGE)
        self.http.assert_not_called()

    def test_bundle_optional_ai_title_permits_reordering_only_confirmed_fields(self):
        self.bundle()
        for title, ready in (('玻璃 玻璃杯 合成测试杯', True), ('玻璃 透明两件组 合成测试杯', False),
                             ('合成样品 合成测试杯 新承诺', False), ('玻璃 玻璃杯', False),
                             ('合成测试杯 合成测试杯', False)):
            self.product.update(title=title, titles=[title])
            self.assertEqual(publish.preview(MALL, self.product, IMAGE)['ready'], ready)
        self.http.assert_not_called()

    def test_bundle_mismatch_or_stale_fingerprint_blocked(self):
        self.bundle()
        t = self.config['templates'][1]
        for change in (dict(listingGroup='other'), dict(isRefundable=False), dict(marketPrice=1800),
                       dict(goodsProperties=[]), dict(approved=False), dict(templateId='61')):
            with patch.dict(t, change):
                self.save()
                self.assertEqual(self.submit()['state'], 'blocked')
        self.save()
        fp = publish.preview(MALL, self.product, IMAGE)['fingerprint']
        self.product['variants'][1]['input']['stock'] += 1
        self.assertEqual(publish.submit(MALL, self.product, IMAGE, fp)['state'], 'blocked')
        self.product['variants'][1]['input']['stock'] -= 1
        self.product['detailGallery'] = [DETAIL, IMAGE]
        self.assertEqual(publish.submit(MALL, self.product, IMAGE, fp)['state'], 'blocked')
        self.http.assert_not_called()

    def test_secondary_variant_online_rule_recheck_and_uncertain_batch(self):
        self.bundle()
        self.rules['goods_properties_rule']['properties'][0]['values'].pop()
        for t in self.config['templates']:
            t['ruleDigest'] = publish._digest(self.rules)
        self.save()
        self.assertEqual(self.submit()['state'], 'blocked')
        self.assertFalse(self.sent())
        self.rules['goods_properties_rule']['properties'][0]['values'].append(dict(vid=8, value='蓝', spec_id=102))
        for t in self.config['templates']:
            t['ruleDigest'] = publish._digest(self.rules)
        self.save()
        self.add = TimeoutError()
        self.assertEqual(self.submit()['state'], 'uncertain')
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(len(json.loads(self.sent()[0]['sku_list'])), 2)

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

    def test_positive_net_does_not_waive_target_margin_for_individual_prices(self):
        self.save()
        for group,single,promo in [(500,501,0),(501,502,1),(502,504,2)]:
            p=draft(cost=236,shipping=0,pack=0,feeBps=60,price=group,promo=promo)
            p['singlePrice']=single
            self.assertEqual(p['pricing']['net'],25)
            preview=publish.preview(MALL,p,IMAGE)
            self.assertIn('目标利润',str(preview['blockers']))
            self.assertFalse(preview['ready'])
        self.http.assert_not_called()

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

    def test_add_error_does_not_release_reservation_or_echo_diagnostics(self):
        self.save()
        self.add = dict(error_response=dict(error_code=50001, error_msg=self.config['accessToken']))
        result = self.submit()
        self.assertEqual(result['state'], 'uncertain')
        self.assertIn('50001', result['message'])
        self.assertNotIn(self.config['accessToken'], json.dumps(result))

    def test_add_error_protects_same_and_copied_draft(self):
        import ops_center as center
        self.save()
        def local(op,**fields):
            body=dict(op=op,nonce=uuid.uuid4().hex,**fields)
            return center._perform(self.root,int(MALL),'owner',op,body,'synthetic')
        def request():
            d=local('draft',input=PRODUCT,catId='30',templateId='60',specId='101',image=IMAGE,singlePrice=1600)
            local('check',id=d['id'])
            q=local('request',id=d['id'])
            return dict(id=q['id'],approval=q['approval'],confirmation='确认发布'+MALL,
                        fingerprint=q['preview']['fingerprint'])
        first=request()
        self.add=dict(error_response=dict(error_code=999999999))
        out=local('confirm',**first)
        self.assertEqual((out['state'],out['sent']),('uncertain',first['fingerprint']))
        with self.assertRaises(center.Invalid):
            local('request',id=first['id'])
        duplicate=request()
        with self.assertRaisesRegex(center.Invalid,'重复发送'):
            local('confirm',**duplicate)
        self.assertEqual(len(self.sent()),1)
        # Previous releases lost sent but retained the preflight and error.
        out.pop('sent')
        out.update(state='blocked',submission=dict(out['submission'],state='blocked',online=True))
        with closing(sqlite3.connect(self.root/center.FILE)) as db,db:
            center._put(db,int(MALL),'draft',out)
        with self.assertRaisesRegex(center.Invalid,'重复发送'):
            local('confirm',**duplicate)
        self.assertEqual(len(self.sent()),1)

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
