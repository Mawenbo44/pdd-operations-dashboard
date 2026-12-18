"""One domestic listing with one approved shop template per SKU. See docs/PUBLISH.md.

status and preview are local. check and review are read-only platform calls.
Only submit may send pdd.goods.add. The caller owns durable approval and replay
protection, and supplies the server-resolved platform mall ID for every operation.
"""
from copy import deepcopy
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlencode

import ops_product


_RESPONSES = {
    'pdd.mall.info.get': 'mall_info_get_response',
    'pdd.goods.authorization.cats': 'goods_auth_cats_get_response',
    'pdd.goods.cat.rule.get': 'cat_rule_get_response',
    'pdd.goods.logistics.template.get': 'goods_logistics_template_get_response',
    'pdd.goods.filespace.image.upload': 'goods_filespace_image_upload_response',
    'pdd.goods.add': 'goods_add_response',
    'pdd.goods.commit.status.get': 'goods_commit_status_get_response',
}
_IDENTITY = ('name', 'category', 'brand', 'origin', 'materials', 'sku', 'units')
_TEMPLATE_KEYS = {'approved', 'categoryPath', 'templateId', 'specId', 'match', 'ruleDigest',
                  'marketPrice', 'weight', 'shipmentLimitSecond', 'isRefundable', 'isFolt',
                  'detailGallery', 'goodsProperties', 'skuProperties', 'listingGroup',
                  'carouselGallery', 'thumbUrl'}
_COMMON = ('name', 'category', 'brand', 'origin', 'materials')
_GROUP = ('listingGroup', 'categoryPath', 'templateId', 'ruleDigest', 'marketPrice',
          'shipmentLimitSecond', 'isRefundable', 'isFolt')
MAX_VARIANTS = 50
_PROPERTY_KEYS = {'ref_pid', 'vid', 'value', 'value_unit', 'template_pid', 'parent_spec_id', 'spec_id', 'group_id'}
_SKU_KEYS = {'ref_pid', 'vid', 'value', 'punit'}
_MALFORMED = (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError)
_IO = (OSError, http.client.HTTPException) + _MALFORMED


def _id(value):
    if type(value) in (str, int) and re.fullmatch(r'[1-9][0-9]{0,18}', str(value)) and int(value) < 2**63:
        return str(value)
    return ''


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError()
    return obj


def _image(url):
    return (isinstance(url, str) and len(url) <= 500 and
            re.fullmatch(r'https://(?:[a-z0-9-]+\.)+(?:pinduoduo\.com|pddpic\.com|yangkeduo\.com)'
                         r"/[a-zA-Z0-9_./~%+@-]+", url) is not None and
            '..' not in url and url[-1] != '/')


def _read(mid):
    directory = os.environ.get('CREDENTIALS_DIRECTORY')
    if not _id(mid):
        return None, '请先核实当前店铺的平台编号'
    if not directory:
        return None, '该店尚未配置拼多多开放平台授权'
    path = Path(directory) / f'pdd-publish-{mid}.json'
    try:
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            return None, '该店尚未配置拼多多开放平台授权'
        if path.stat().st_size > 262144:
            raise ValueError()
        cfg = json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=_unique)
        if _id(cfg.get('mallId')) != str(mid):
            return None, '开放平台授权与当前店铺不符'
        if cfg.get('enabled') is not True:
            return None, '该店已关闭开放平台发品功能'
        for key in ('clientId', 'clientSecret', 'accessToken'):
            if not isinstance(cfg.get(key), str) or not re.fullmatch(r'[!-~]{1,2048}', cfg[key]):
                raise ValueError()
        if type(cfg.get('expiresAt')) != int or cfg['expiresAt'] <= time.time():
            return None, '店铺授权过期或缺少有效期限，请更新授权'
        return cfg, ''
    except _IO:
        return None, '请核查该店开放平台授权配置'


def status(mid):
    cfg, message = _read(mid)
    enabled = cfg is not None
    templates = cfg.get('templates') if cfg else None
    configured = (enabled and cfg.get('allowSubmit') is True and isinstance(templates, list)
                  and any(isinstance(t, dict) and t.get('approved') is True for t in templates))
    if enabled:
        message = '已配置，正式发布前须在线核验' if configured else '仅可查询，请核对发布授权和模板'
    return dict(enabled=enabled, ready=False, configured=configured, message=message,
                uploadEnabled=enabled and cfg.get('allowImageUpload') is True,
                state='configured' if configured else 'readonly' if enabled else 'disabled')


def _template(cfg, product, p, *, fill=False):
    templates = cfg.get('templates')
    if not isinstance(templates, list):
        return None
    matches = []
    for t in templates:
        if not isinstance(t, dict) or not isinstance(t.get('match'), dict):
            continue
        path = t.get('categoryPath')
        if not isinstance(path, list) or len(path) not in (3, 4):
            continue
        ids = [_id(node) for node in path]
        if not all(ids) or len(set(ids)) != len(ids):
            continue
        expected = dict(catId=ids[-1], templateId=_id(t.get('templateId')), specId=_id(t.get('specId')))
        if not all(expected.values()) or not (t['match'].keys() == set(_IDENTITY)
                and type(t['match']['units']) == int and all(isinstance(t['match'][k], str)
                for k in _IDENTITY if k != 'units')):
            continue
        if (all(_id(product.get(k)) == expected[k] or fill and product.get(k) in ('', None) for k in expected)
                and all(t['match'][k] == p.get(k) or fill and k in _COMMON[1:] and not p.get(k)
                        for k in _IDENTITY)):
            matches.append(t)
    return matches[0] if len(matches) == 1 else None


def _properties(rows, allowed, spec):
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict) or row.keys() - allowed or not _id(row.get('ref_pid')):
            return False
        for key, item in row.items():
            if key in ('value', 'value_unit', 'punit'):
                if not isinstance(item, str) or not item.strip() or len(item) > 500:
                    return False
            elif not _id(item) and not (key == 'vid' and type(item) == int and item == 0):
                return False
        if not _id(row.get('vid')) and not row.get('value'):
            return False
        if 'spec_id' in row and _id(row['spec_id']) != spec:
            return False
    return True


def _gallery(urls, limit):
    return (isinstance(urls, list) and 1 <= len(urls) <= limit and all(map(_image, urls))
            and len(set(urls)) == len(urls))


def _payload(t, summary, product, image):
    """Keep all private costs, assumptions and unrecognized fields off the wire."""
    sku = dict(price=summary['singlePrice'], multi_price=summary['groupPrice'],
               quantity=summary['quantity'], thumb_url=image, is_onsale=1, limit_quantity=999,
               weight=t['weight'], spec_id_list=_json([int(summary['specId'])]),
               sku_properties=t['skuProperties'])
    return dict(goods_name=product['title'], goods_desc=product['description'],
                cat_id=int(summary['catId']), cost_template_id=int(summary['templateId']),
                carousel_gallery=summary['carouselGallery'], detail_gallery=summary['detailGallery'], market_price=t['marketPrice'],
                goods_properties=t['goodsProperties'], sku_list=[sku], goods_type=1, country_id=0,
                shipment_limit_second=t['shipmentLimitSecond'], is_refundable=t['isRefundable'],
                is_folt=t['isFolt'], is_pre_sale=False, second_hand=False, ignore_edit_warn=False)


def _one(mid, product, image, cfg, message, *, variant=False, thumb=None):
    blockers = []
    summary = {}
    template = payload = None
    if not cfg:
        blockers.append(message)
    elif cfg.get('allowSubmit') is not True:
        blockers.append('尚未开启该店正式发布权限')
    try:
        # Recalculate locally. No model, content fetched via a URL, or caller-provided net profit.
        calculated = ops_product.build(product['input'])
        p, pricing = calculated['input'], calculated['pricing']
        ids = {k: _id(product.get(k)) for k in ('catId', 'templateId', 'specId')}
        price, group = product.get('singlePrice'), product.get('groupPrice')
        quantity = p['stock'] // p['units'] if p['stock'] is not None and p['units'] else None
        summary.update(ids, singlePrice=price, groupPrice=group, quantity=quantity)
        if not all(ids.values()):
            blockers.append('请补齐叶子类目、运费模板和规格编号')
        if not _image(image) or thumb is not None and not _image(thumb):
            blockers.append('请确认拼多多图片空间的首图 HTTPS 地址')
        facts = ops_product._facts(p, [])
        if not all(k in facts for k in ('name', 'category', 'brand', 'sku')):
            blockers.append('请核实品名、类目、品牌和实物规格')
        title, desc = product.get('title'), product.get('description')
        if not variant and (not isinstance(title, str) or not 1 <= len(title) <= 60 or p['name'] not in title or
                title not in product.get('titles', []) or not isinstance(desc, str) or
                not 20 <= len(desc) <= 500 or desc != calculated['description']):
            blockers.append('请核对生成的标题和详情，标题上限 60 字，详情须为 20 到 500 字')
        if (type(price) != int or type(group) != int or not 0 < group < price <= ops_product.MAX_FEN
                or group != p['price']):
            blockers.append('请按分填写单买价和拼团价，单买价须高于试算中的拼团价')
        if (any(p[k] is None for k in ops_product.NUMBER if k != 'stock') or
                not pricing['receipt'] or pricing['target'] is None or pricing != product.get('pricing')):
            blockers.append('请补全定价、优惠和全部费用并重新试算')
        elif pricing['net'] < 0:
            blockers.append('当前试算单笔亏损，请先调整定价或成本')
        elif not ops_product.covers_offer(p,pricing,price):
            blockers.append('拼单价或单买价在当前优惠范围内未达到目标利润，请重新试算')
        if not quantity:
            blockers.append('可售库存须满足至少一单')
        if cfg and all(ids.values()):
            template = _template(cfg, product, p)
            if template is None:
                blockers.append('缺少唯一匹配本商品和规格的店铺发布模板')
        if template:
            t = template
            if t.keys() - _TEMPLATE_KEYS or t['match'].keys() - set(_IDENTITY) or type(t['match']['units']) != int:
                blockers.append('模板包含当前发品接口不支持的选项，请复审')
            if t.get('approved') is not True or not re.fullmatch('[a-f0-9]{64}', str(t.get('ruleDigest'))):
                blockers.append('请先核验类目规则并完成店铺发布模板审批')
            if (type(t.get('marketPrice')) != int or type(price) != int or
                    not 0 < price <= t['marketPrice'] <= ops_product.MAX_FEN or
                    type(t.get('weight')) != int or not 0 < t['weight'] <= 2**31 - 1 or
                    type(t.get('shipmentLimitSecond')) != int or t['shipmentLimitSecond'] not in (86400, 172800)
                    or any(type(t.get(k)) != bool for k in ('isRefundable', 'isFolt'))):
                blockers.append('请核对模板参考价、重量、发货时效和售后承诺')
            gallery = product.get('detailGallery', t.get('detailGallery'))
            if not _gallery(gallery, 20):
                blockers.append('请核查模板中已上传的拼多多详情图')
            carousel = product.get('carouselGallery', [image])
            if not _gallery(carousel, 10) or carousel[0] != image:
                blockers.append('请使用 1 至 10 张不重复的拼多多轮播图，并将首图排在第一位')
            if (not _properties(t.get('goodsProperties'), _PROPERTY_KEYS, ids['specId'])
                    or not _properties(t.get('skuProperties'), _SKU_KEYS, ids['specId'])):
                blockers.append('请核查模板中已确认的商品属性和规格属性')
            if not blockers:
                summary.update({key: t[key] for key in ('marketPrice', 'weight', 'shipmentLimitSecond',
                                 'isRefundable', 'isFolt', 'goodsProperties', 'skuProperties')})
                summary.update(detailGallery=gallery, carouselGallery=carousel)
                payload = _payload(t, summary, product, thumb or image)
        # Bind the exact outbound listing. Internal notes, AI choice and credentials
        # must never create a new replay key for an identical platform request.
        fingerprint = _digest([_id(mid), 'pdd.goods.add', payload] if payload else
                              [_id(mid), 'local-draft', product, image])
    except _MALFORMED:
        blockers.append('请重新生成有效商品草稿')
        fingerprint = ''
        payload = None
    result = dict(mallId=_id(mid), enabled=cfg is not None, ready=not blockers,
                  state='blocked' if blockers else 'ready', blockers=blockers,
                  fingerprint=fingerprint, summary=summary, online=False,
                  message='。'.join(blockers) if blockers else '本地预览通过，仍须在线核验并审批')
    return result, cfg, template, payload


def _select(cfg, product, rows):
    """Use exact name, unit count and SKU, never a competitor or similar item."""
    matched = []
    for i, row in enumerate(rows):
        ids = dict(catId=product.get('catId'), templateId=product.get('templateId'),
                   specId=row.get('specId') or (product.get('specId') if i == 0 else ''))
        t = _template(cfg, ids, ops_product._clean(row['input']), fill=True)
        if not t or t.get('approved') is not True or t.keys() - _TEMPLATE_KEYS:
            return []
        if matched and not _same_listing(matched[0], t):
            return []
        matched.append(t)
    return matched


def _same_listing(first, other):
    return (isinstance(first.get('listingGroup'), str) and bool(first['listingGroup'].strip())
            and all(first.get(k) == other.get(k) for k in _GROUP)
            and all(first['match'][k] == other['match'][k] for k in _COMMON))


def _bundle_label(specs):
    # launch_plans emits integral pieces, or exact gram counts formatted
    # to at most three decimal places in jin or kilograms.
    for spec in specs:
        if re.fullmatch(r'(?:[1-9][0-9]{0,3}|10000)件',spec):
            continue
        weight=re.fullmatch(r'(0|[1-9][0-9]{0,4})(?:\.(\d{1,3}))?(公斤|斤)',spec)
        if not weight:
            return ''
        milli=int(weight[1])*1000+int((weight[2] or '').ljust(3,'0'))
        if not 0<milli<=10000000 or weight[3]=='斤' and milli%2:
            return ''
    return ' / '.join(specs) if len(specs)>1 else ''


def _bundle_copy(product):
    # The first SKU is a planning default. Do not advertise its weight as the
    # weight of *every* pack. Display each distinct choice in the description.
    facts = ops_product._facts(ops_product._clean(product['input']), [])
    facts.pop('sku', None)
    titles, bullets, description = ops_product._compose(facts, ops_product._LAYOUTS, ops_product._BULLET)
    specs = [ops_product._facts(ops_product._clean(v['input']), []).get('sku', '') for v in product['variants']]
    description += '\n可选规格　' + '、'.join(specs)
    label=_bundle_label(specs)
    if label:
        name=facts['name']
        for t in (name+' '+label+' 可选',label+' 可选 '+name):
            if len(t)<=60:titles.append(t)
        bullets=['可选规格　'+label]+bullets[:3]
        description+='\n选购说明　请选择对应规格。购买多份时，数量按所选规格计算。'
    return dict(titles=titles, title=titles[0], bullets=bullets, description=description)


def _bundle_title(product, common):
    """An AI layout may reorder verified common facts, never add a claim or a single variant."""
    title = product.get('title')
    if not isinstance(title, str) or not 1 <= len(title) <= 60 or title not in product.get('titles', []):
        return False
    if title in _bundle_copy(product)['titles']:
        return True
    facts = ops_product._facts(common, [])
    values = {facts[k] for k in ops_product._TITLE if k != 'sku' and k in facts}
    specs=[v['input']['sku'] for v in product['variants']]
    label=_bundle_label(specs)
    if label:
        values.add(label+' 可选')

    def match(rest, available):
        for value in available:
            if rest == value and (value == facts['name'] or facts['name'] not in available):
                return True
            if rest.startswith(value + ' ') and match(rest[len(value) + 1:], available - {value}):
                return True
        return False

    return match(title, values)


def autofill(mid, product, image=''):
    """Resolve approved store templates locally. Never infer stock or cost."""
    result = deepcopy(product)
    rows = result.get('variants', [result])
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_VARIANTS:
        raise ValueError('请核实待发布规格数量')
    if any(not isinstance(v, dict) or not isinstance(v.get('input'), dict) for v in rows):
        raise ValueError('请核对待发布规格资料')
    if ops_product._clean(result['input']) != ops_product._clean(rows[0]['input']):
        raise ValueError('主推规格与草稿不一致，请重新核对')
    previous = result['input']
    cfg, _ = _read(mid)
    matched = _select(cfg, result, rows) if cfg else []
    if matched:
        first = matched[0]
        result.update(catId=_id(first['categoryPath'][-1]), templateId=_id(first['templateId']))
        for row, t in zip(rows, matched):
            data = dict(row['input'])
            for k in _COMMON[1:]:
                if not data.get(k):
                    data[k] = t['match'][k]
            row.update(input=ops_product._clean(data), specId=_id(t['specId']))
            if 'variants' in result and not row.get('image') and _image(t.get('thumbUrl')):
                row['image'] = t['thumbUrl']
        if not result.get('carouselGallery') and _gallery(first.get('carouselGallery'), 10):
            if not image or first['carouselGallery'][0] == image:
                result['carouselGallery'] = first['carouselGallery']
        if not result.get('detailGallery') and _gallery(first.get('detailGallery'), 20):
            result['detailGallery'] = first['detailGallery']
        result['specId'] = rows[0]['specId']
        if previous != rows[0]['input']:
            result.update(ops_product.build(rows[0]['input']))
    if not image and _gallery(result.get('carouselGallery'), 10):
        image = result['carouselGallery'][0]
    if len(rows) > 1:
        result.update(_bundle_copy(result))
    return result, image


def _joined_properties(templates):
    """Common non-sales properties must agree. Keep each SKU's sales rows."""
    shared, choices, sales_pids = None, [], None
    for t in templates:
        common, options = [], []
        for prop in t['goodsProperties']:
            (options if 'spec_id' in prop else common).append(prop)
        if shared is None:
            shared = common
        pids = {_id(v['ref_pid']) for v in options}
        if sales_pids is None:
            sales_pids = pids
        if shared != common or len(templates) > 1 and (not options or pids != sales_pids or len(pids) != len(options)):
            raise ValueError()
        choices.extend(options)
    return shared + choices


def _prepare(mid, product, image):
    cfg, message = _read(mid)
    if not isinstance(product, dict) or 'variants' not in product:
        return _one(mid, product, image, cfg, message)
    blockers, variants, templates, parts = [], [], [], []
    summary, payload, template = dict(variants=variants), None, None
    try:
        rows = product['variants']
        if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_VARIANTS:
            raise ValueError()
        if not _image(image):
            blockers.append('请确认拼多多图片空间的首图 HTTPS 地址')
        first = ops_product.build(product['input'])
        common = first['input']
        if first['pricing'] != product.get('pricing'):
            blockers.append('主推规格价格或成本已变化，请重新试算')
        if len(rows) > 1:
            copy = _bundle_copy(product)
            if (not _bundle_title(product, common) or product.get('description') != copy['description']
                    or not 20 <= len(copy['description']) <= 500):
                blockers.append('请重新生成多规格共用标题和详情，核对所有可选规格')
        seen_specs, seen_ids = set(), set()
        # Recheck existing bundle drafts too. A legacy draft may have silently
        # fallen back to one procurement unit for a non-integral fixed weight.
        import ops_insights as evidence
        fixed, _, _, unclear = evidence._size(evidence._text(common['name']))
        for index, row in enumerate(rows):
            child = ops_product.build(row['input'])
            p = child['input']
            if index == 0 and (p != common or any(row.get(k) != product.get(k) for k in ('singlePrice', 'groupPrice'))
                               or _id(product.get('specId')) != _id(row.get('specId'))):
                blockers.append('主推规格与草稿不一致，请重新核对')
            if any(p[k] != common[k] for k in _COMMON):
                blockers.append('请将不同品名、类目、品牌、产地或材料的商品分开发布')
            if len(rows) == 1:
                child.update(title=product.get('title'), titles=product.get('titles'), description=product.get('description'))
            child.update(catId=product.get('catId'), templateId=product.get('templateId'),
                         specId=row.get('specId'), singlePrice=row.get('singlePrice'), groupPrice=row.get('groupPrice'),
                         carouselGallery=product.get('carouselGallery', [image]))
            if 'detailGallery' in product:
                child['detailGallery'] = product['detailGallery']
            thumb = row.get('image') or image
            info, _, t, part = _one(mid, child, image, cfg, message, variant=len(rows) > 1, thumb=thumb)
            spec = _id(row.get('specId'))
            issues = info['blockers']
            if fixed or (unclear and evidence.WEIGHT.search(evidence._text(common['name']))):
                grams, _, _, unknown = evidence._size(evidence._text(p['sku']))
                if unclear or unknown or grams!=fixed:
                    issues.append('商品名称与规格净重不一致或无法核对，请重新生成方案')
            if p['sku'] in seen_specs or spec and spec in seen_ids:
                issues.append('规格名称或平台规格编号重复')
            seen_specs.add(p['sku'])
            seen_ids.add(spec)
            if 'pricing' in row and row['pricing'] != child['pricing']:
                issues.append('定价已变化，请重新试算')
            if index and t and templates[0] and not _same_listing(templates[0], t):
                issues.append('规格不属于同一已核实商品组，或参考价、类目和履约设置冲突')
            if index and part and parts[0] and part['detail_gallery'] != parts[0]['detail_gallery']:
                issues.append('各规格必须使用同一套详情图')
            templates.append(t)
            parts.append(part)
            fields = ('singlePrice', 'groupPrice', 'quantity', 'specId', 'weight', 'skuProperties', 'goodsProperties')
            variants.append(dict({k: info['summary'].get(k) for k in fields}, sku=p['sku'], image=thumb if _image(thumb) else '',
                                 blockers=issues))
            if index == 0:
                summary.update(info['summary'])
            blockers.extend(issues)
        if all(templates):
            template = dict(templates[0], _variants=templates)
        if not blockers:
            props = _joined_properties(templates)
            summary['goodsProperties'] = props
            payload = dict(parts[0], goods_name=product['title'], goods_desc=product['description'],
                           goods_properties=props, sku_list=[part['sku_list'][0] for part in parts])
        fingerprint = _digest([_id(mid), 'pdd.goods.add', payload] if payload else
                              [_id(mid), 'local-draft', product, image])
    except _MALFORMED:
        blockers.append('请检查多规格资料、规格对应的销售属性和共用商品属性')
        fingerprint = ''
        payload = None
    blockers = list(dict.fromkeys(blockers))
    result = dict(mallId=_id(mid), enabled=cfg is not None, ready=not blockers and payload is not None,
                  state='blocked' if blockers else 'ready', blockers=blockers, fingerprint=fingerprint, summary=summary,
                  online=False, message='。'.join(blockers) if blockers else '本地预览通过，仍须在线核验并审批')
    return result, cfg, template, payload


def preview(mid, product, image):
    return _prepare(mid, product, image)[0]


class _Blocked(Exception):
    """Safe fixed messages only. Never pass request parameters or platform text."""


class _PlatformError(_Blocked):
    """A numeric error received after sending does not establish rollback."""


def _require(condition, message):
    if not condition:
        raise _Blocked(message)


def _canvas_jpeg(raw):
    """Check the canvas export envelope. Reject metadata-bearing camera originals."""
    if (not isinstance(raw, bytes) or not 100 <= len(raw) <= 1048576 or
            not raw.startswith(b'\xff\xd8') or not raw.endswith(b'\xff\xd9')):
        return False
    at, frame, tables = 2, False, set()
    while at + 4 < len(raw):
        if raw[at] != 255:
            return False
        mark = raw[at + 1]
        size = int.from_bytes(raw[at + 2:at + 4], 'big')
        end = at + 2 + size
        if size < 2 or end > len(raw) - 2:
            return False
        data = raw[at + 4:end]
        if mark == 0xe0:
            if len(data) != 14 or not data.startswith(b'JFIF\x00'):
                return False
        elif mark == 0xe2:
            if not data.startswith(b'ICC_PROFILE\x00'):
                return False
        elif mark in (0xc0, 0xc2):
            if frame or len(data) < 6 or data[0] != 8 or data[5] not in (1, 3) or len(data) != 6 + 3 * data[5]:
                return False
            h, w = int.from_bytes(data[1:3], 'big'), int.from_bytes(data[3:5], 'big')
            if not (480 <= w <= 1200 and 0 < h <= 1500):
                return False
            frame = True
        elif mark in (0xdb, 0xc4):
            tables.add(mark)
        elif mark == 0xda:
            return (frame and len(tables) == 2 and len(data) >= 6 and end < len(raw) - 2 and
                    not re.search(rb'\xff(?:[\xe0-\xef\xfe\xd8\xd9])', raw[end:-2]))
        elif mark != 0xdd:
            return False
        at = end
    return False


def _multipart(params, jpeg):
    # File streams go to the upload gateway. Only ordinary form fields are signed.
    boundary = 'PDD' + secrets.token_hex(24)
    pieces = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
              for name, value in params.items()]
    pieces.extend([(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="image.jpg"\r\n'
                    'Content-Type: image/jpeg\r\n\r\n').encode(), jpeg, f'\r\n--{boundary}--\r\n'.encode()])
    return b''.join(pieces), 'multipart/form-data; boundary=' + boundary


def _call(cfg, method, fields, deadline, *, jpeg=None):
    """No redirects, credentials in URLs, retries, or configurable host."""
    key = _RESPONSES[method]
    now = int(time.time())
    remaining = deadline - time.monotonic()
    _require(remaining > 0 and cfg['expiresAt'] > now, '授权或本次核验已超时，请重新核查')
    params = {k: v if isinstance(v, str) else _json(v) for k, v in fields.items()}
    params.update(type=method, timestamp=str(now), client_id=cfg['clientId'],
                  access_token=cfg['accessToken'], data_type='JSON')
    upload = method == 'pdd.goods.filespace.image.upload'
    if upload:
        _require(cfg.get('allowImageUpload') is True and not fields and _canvas_jpeg(jpeg),
                 '请核对图片上传权限和 JPEG 素材')
        params.update(sign_method='md5', version='V1')
    elif jpeg is not None:
        raise ValueError()
    secret = cfg['clientSecret']
    plain = secret + ''.join(k + params[k] for k in sorted(params)) + secret
    params['sign'] = hashlib.md5(plain.encode(), usedforsecurity=False).hexdigest().upper()
    if upload:
        host, path = 'gw-upload.pinduoduo.com', '/api/upload'
        body, mime = _multipart(params, jpeg)
    else:
        host, path = 'gw-api.pinduoduo.com', '/api/router'
        body, mime = urlencode(params).encode(), 'application/x-www-form-urlencoded;charset=utf-8'
    conn = http.client.HTTPSConnection(host, timeout=min(8, remaining))
    try:
        conn.request('POST', path, body, {'Content-Type': mime})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError()
        raw = response.read(4194305)
        if len(raw) > 4194304:
            raise ValueError()
        reply = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
    finally:
        conn.close()
    if not isinstance(reply, dict):
        raise ValueError()
    if 'error_response' in reply:
        code = reply['error_response'].get('error_code')
        if key in reply or not re.fullmatch(r'-?[1-9][0-9]{0,8}', str(code)):
            raise ValueError()
        raise _PlatformError(f'拼多多接口返回错误 {code}，请在开放平台核对授权及参数')
    if not isinstance(reply.get(key), dict):
        raise ValueError()
    return reply[key]


def _identity(cfg, mid, deadline):
    info = _call(cfg, 'pdd.mall.info.get', {}, deadline)
    _require(_id(info.get('mall_id')) == str(mid), '平台令牌与当前店铺不一致，请重新授权')


class ImageNotSent(ValueError):
    """Only validation failures before the upload call qualify for a manual retry."""


def upload_image(mid, jpeg):
    """One owner-confirmed JPEG only. Never retry an ambiguous mutation."""
    cfg, message = _read(mid)
    if not cfg:
        raise ImageNotSent(message)
    if cfg.get('allowImageUpload') is not True:
        raise ImageNotSent('该店尚未启用拼多多图片空间上传')
    if not _canvas_jpeg(jpeg):
        raise ImageNotSent('请用画布重新导出 JPEG，最大 1 MB，宽 480 至 1200 像素，高不超过 1500 像素')
    deadline = time.monotonic() + 18
    try:
        _identity(cfg, mid, deadline)
    except _Blocked as exc:
        raise ImageNotSent(str(exc)) from None
    except _IO:
        raise ImageNotSent('未能确认当前店铺的授权身份，未上传图片') from None
    try:
        result = _call(cfg, 'pdd.goods.filespace.image.upload', {}, deadline, jpeg=jpeg)
        url = result.get('url')
        if not _image(url) or not _id(result.get('file_id')):
            raise ValueError()
        return url
    except _Blocked as exc:
        raise ValueError(str(exc)) from None
    except _IO:
        raise ValueError('上传回执待核，请先到该店图片空间核实，勿重复上传') from None


def _category(cfg, t, deadline):
    parent = 0
    for i, node in enumerate(t['categoryPath']):
        reply = _call(cfg, 'pdd.goods.authorization.cats', {'parent_cat_id': parent}, deadline)
        rows = [r for r in reply['goods_cats_list'] if _id(r.get('cat_id')) == str(node)]
        last = i == len(t['categoryPath']) - 1
        _require(len(rows) == 1 and rows[0].get('leaf') is last, '该店的可发布类目与模板路径不一致')
        if last:
            _require(rows[0].get('cat_name') == t['match']['category'], '平台叶子类目名称与商品资料不一致')
        parent = int(node)
    return _call(cfg, 'pdd.goods.cat.rule.get', dict(cat_id=parent), deadline)


def _logistics(cfg, t, deadline):
    # A missing template on an incomplete page must never grant clearance.
    for page in range(1, 101):
        page_data = _call(cfg, 'pdd.goods.logistics.template.get',
                          dict(page=page, page_size=100, goods_status=0), deadline)
        rows = page_data['logistics_template_list']
        if any(_id(r.get('template_id')) == str(t['templateId']) for r in rows):
            return
        if len(rows) < 100 or page * 100 >= int(page_data['total_count']):
            break
    raise _Blocked('当前店铺未查到可用于新商品的运费模板')


def _validate_rules(rules, t):
    service = rules['goods_service_rule']
    _require(any(type(kind) == int and kind == 1 for kind in service['goods_type_list']),
             '该类目不支持国内普通商品')
    policy = service['goods_service_rule_map']['1']
    _require(t['shipmentLimitSecond'] in policy['shipment_limit_second_list'], '发货时效不符合类目规则')
    for key, flag in (('refundable_rule', 'isRefundable'), ('folt_rule', 'isFolt')):
        _require(type(policy[key]) == int and policy[key] in ((1, 2) if t[flag] else (0, 1)),
                 '售后承诺不符合类目规则')
    _require(policy.get('lack_of_weight_claim_rule') != 2, '需先核实该类目缺重包退要求')
    control = rules['spu_rule']['control_type']
    _require(type(control) == int and control in (0, 2), '该类目有额外标品要求，请在平台核实')
    _require(rules['two_pieces_discount_rule']['if_must_two_pieces_discount'] is False,
             '该类目要求多件折扣，当前模板无法确认')
    properties = rules['goods_properties_rule']['properties']
    if not isinstance(properties, list):
        raise ValueError()
    for prop in properties:
        rows = t['skuProperties'] if prop.get('is_sku') is True else t['goodsProperties']
        pid = _id(prop['ref_pid'])
        values = [r for r in rows if _id(r['ref_pid']) == pid]
        _require(pid and type(prop.get('required')) == bool and (not prop['required'] or values),
                 '模板缺少必要的商品或规格属性')
        for value in values:
            if prop.get('is_sale') is True:
                _require(_id(value.get('spec_id')) == _id(t['specId']), '销售属性与所选规格不一致')
            vid = _id(value.get('vid'))
            if vid:
                _require(any(_id(v.get('vid')) == vid and
                             ('value' not in value or value['value'] == v.get('value')) and
                             (not _id(v.get('spec_id')) or _id(v['spec_id']) == _id(t['specId']))
                             for v in prop.get('values', [])), '模板属性值与类目可选值不一致')
            else:
                _require(int(prop.get('input_max_num', 0)) > 0, '该类目属性不允许自定义值')
    known = {_id(prop['ref_pid']) for prop in properties}
    _require(all(_id(r['ref_pid']) in known for r in t['goodsProperties'] + t['skuProperties']),
             '商品模板包含类目未确认的属性')


def _blocked(result, message):
    blockers = result.get('blockers', []) + [message]
    return dict(result, state='blocked', ready=False, blockers=blockers, message='。'.join(blockers))


def _verify(result, cfg, t, deadline):
    if not cfg or not t:
        return result
    try:
        _identity(cfg, result['mallId'], deadline)
        rules = _category(cfg, t, deadline)
        # request_id is per request and carries no category semantics.
        result['ruleDigest'] = _digest({k: v for k, v in rules.items() if k != 'request_id'})
        _require(t.get('ruleDigest') == result['ruleDigest'], '类目规则尚未确认或已变化，请复审店铺模板')
        if not result['ready']:
            return result
        variants = t.get('_variants', [t])
        for variant in variants:
            _require(variant['ruleDigest'] == result['ruleDigest'], '规格模板类目规则已变化，请重新核实')
            _validate_rules(rules, variant)
            if len(variants) > 1:
                sale = {_id(p['ref_pid']) for p in rules['goods_properties_rule']['properties']
                        if p.get('is_sale') is True and p.get('is_sku') is not True}
                _require(all(_id(p['ref_pid']) in sale for p in variant['goodsProperties'] if 'spec_id' in p),
                         '规格对应的销售属性与平台规则不符')
        _logistics(cfg, t, deadline)
        return dict(result, online=True, message='平台店铺、类目规则和运费模板核验通过，仍须审批')
    except _Blocked as exc:
        return _blocked(result, str(exc))
    except _IO:
        return _blocked(result, '未完整取得官方店铺、类目规则或运费模板，请稍后核验')


def check(mid, product, image):
    result, cfg, t, _ = _prepare(mid, product, image)
    return _verify(result, cfg, t, time.monotonic() + 20)


def submit(mid, product, image, fingerprint):
    """Only after owner approval and a durable one-shot reservation by ops_center."""
    result, cfg, t, payload = _prepare(mid, product, image)
    if not result['ready']:
        return result
    if (not isinstance(fingerprint, str) or not re.fullmatch('[a-f0-9]{64}', fingerprint)
            or not hmac.compare_digest(fingerprint, result['fingerprint'])):
        return _blocked(result, '发布预览已变化，请重新核验并审批')
    deadline = time.monotonic() + 25
    result = _verify(result, cfg, t, deadline)
    if not result['ready'] or not result['online']:
        return result
    try:
        reply = _call(cfg, 'pdd.goods.add', payload, deadline)
        goods, commit = _id(reply.get('goods_id')), _id(reply.get('goods_commit_id'))
        if not goods or not commit:
            raise ValueError()
        return dict(mallId=_id(mid), state='submitted', ready=False, enabled=True, goodsId=goods,
                    commitId=commit, fingerprint=fingerprint, message='平台已受理，请回读审核状态')
    except _PlatformError as exc:
        return dict(mallId=_id(mid), state='uncertain', ready=False, enabled=True, fingerprint=fingerprint,
                    message=str(exc)+'。发品结果待核，请先到商家后台核实，切勿重复提交。')
    except _Blocked as exc:
        return _blocked(result, str(exc))
    except _IO:
        return dict(mallId=_id(mid), state='uncertain', ready=False, enabled=True, fingerprint=fingerprint,
                    message='发品回执待核，请先到商家后台核查，切勿重复提交')


def _reason(cfg, raw):
    if not isinstance(raw, str) or not raw.strip():
        return '平台未返回驳回说明，请在商家后台查看'
    for field in ('clientSecret', 'accessToken', 'clientId'):
        raw = raw.replace(cfg[field], '***')
    return ' '.join(raw.replace('<', '＜').replace('>', '＞').split())[:500]


def review(mid, submission):
    """Read the exact shop-bound commit from a previously persisted receipt."""
    cfg, message = _read(mid)
    result = dict(mallId=_id(mid), state='unknown', ready=False, enabled=bool(cfg), rejectReason='')
    if not cfg:
        return dict(result, message=message)
    try:
        commit, goods = _id(submission.get('commitId')), _id(submission.get('goodsId'))
        _require(commit and goods and _id(submission.get('mallId')) == str(mid), '请核实当前店铺的发品回执')
        deadline = time.monotonic() + 12
        _identity(cfg, mid, deadline)
        reply = _call(cfg, 'pdd.goods.commit.status.get', dict(goods_commit_id_list=[int(commit)]), deadline)
        rows = reply['list']
        _require(isinstance(rows, list) and len(rows) == 1 and _id(rows[0]['goods_commit_id']) == commit
                 and _id(rows[0].get('goods_id', goods)) == goods, '未取得匹配本次提交的唯一审核记录')
        code = rows[0]['check_status']
        states = {0: ('editing', '平台草稿编辑中'), 1: ('reviewing', '平台审核中'),
                  2: ('approved', '平台审核通过，实际在售状态请在商家后台核对'), 3: ('rejected', '平台审核驳回')}
        _require(type(code) == int and code in states, '未知审核状态，请在商家后台核查')
        state, message = states[code]
        reason = _reason(cfg, rows[0].get('reject_comment')) if code == 3 else ''
        return dict(result, state=state, goodsId=goods, commitId=commit, rejectReason=reason, message=message)
    except _Blocked as exc:
        return dict(result, message=str(exc))
    except _IO:
        return dict(result, message='未取得可核验的官方审核结果，请稍后再查')
