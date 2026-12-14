"""Source selection must never modify other export preferences or add personal fields."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))

import payment_export as pe


class OrderExport(unittest.TestCase):
    def test_both_dialog_versions_and_no_persistent_template_edit(self):
        for text in ('配置字段','添加报表字段'):
            self.assertTrue(pe.CONFIG.fullmatch(text))
        for text in ('编辑模板','删除报表字段','添加报表字段并保存'):
            self.assertFalse(pe.CONFIG.search(text))

    def test_compact_dialog_needs_confirmed_whole_store_and_full_dates(self):
        import datetime as dt
        from profit_refresh import whole_store,full_form
        req=dict(orderType=0,afterSaleType=0,remarkStatus=-1,urgeShippingStatus=-1,
                 hideRegionBlackDelayShipping=False,pageNumber=1,pageSize=20,mobile='')
        dates=dt.datetime(2026,9,16,1,20),dt.datetime(2026,12,15,1,20)
        form='2026-09-16 01:20 至 2026-12-15 01:20\n订单状态 全部 售后状态 全部'
        self.assertTrue(full_form(form,dates,whole_store(req)))
        for change in (dict(goodsId='x'),dict(mobile='x'),dict(remarkStatus=1),dict(orderType=3)):
            self.assertFalse(full_form(form,dates,whole_store({**req,**change})))
        self.assertFalse(full_form(form+'\n商品ID 42',dates,True))
        self.assertFalse(full_form(form.replace('12-15','12-14'),dates,True))
        self.assertTrue(full_form(form+'\n商品ID --\n订单编号 全部',dates))

    def test_exact_payment_template(self):
        self.assertIn('支付时间',pe.FIELDS)
        self.assertIn('订单成交时间',pe.FIELDS)
        for sensitive in ('手机','消费者资料','身份证','收件人','备注','电话','详细地址'):
            self.assertFalse(any(sensitive in x for x in pe.FIELDS))
        self.assertTrue(pe.selection([],pe.FIELDS))
        self.assertTrue(pe.selection(pe.FIELDS,pe.FIELDS+('额外字段',)))

    def test_nonstandard_existing_template_is_not_replaced(self):
        self.assertFalse(pe.selection(('支付时间','商家备注'),pe.FIELDS+('商家备注',)))
        self.assertFalse(pe.selection(['订单号','订单号'],pe.FIELDS))

    def test_missing_or_ambiguous_options_are_not_guessed(self):
        self.assertFalse(pe.selection([],pe.FIELDS+('支付时间',)))
        self.assertFalse(pe.selection([],[s for s in pe.FIELDS if s!='支付时间']))
