"""Shop display names only come from the verified merchant."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work/skills/pdd-sync-shop/scripts'))
from cdp_collect import verified_mall_name


class StoreName(unittest.TestCase):
    def test_match_id_and_ignore_other_names(self):
        page=Mock()
        page.eval.return_value=[['12','别的店'],['34',' 花艺店 '],['34','花艺店']]
        self.assertEqual(verified_mall_name(page,34),'花艺店')
        self.assertIsNone(verified_mall_name(page,56))
        page.eval.return_value=[['34','一店'],['34','二店']]
        self.assertIsNone(verified_mall_name(page,34))

    def test_goods_fallback_is_strict_and_optional(self):
        page=Mock()
        page.eval.side_effect=RuntimeError('unavailable')
        goods=[dict(mall_id=55,mall_name='外店'),dict(mall_id=34,goods_name='商品'),
               dict(mall_id=34,mall_name='一\n二'),dict(mall_id=34,mall_name='暂无')]
        self.assertIsNone(verified_mall_name(page,34,goods))
        goods.append(dict(mallId='34',mallName='本店'))
        self.assertEqual(verified_mall_name(page,34,goods),'本店')
