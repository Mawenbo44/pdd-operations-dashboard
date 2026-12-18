"""Source selection must never modify other export preferences or add personal fields."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))

import payment_export as pe


class OrderExport(unittest.TestCase):
    def test_offline_report_helpers_need_no_browser_package(self):
        # Use a fresh interpreter so an earlier UI test cannot hide an eager import.
        subprocess.run([sys.executable, '-E', '-B', '-S', '-c',
                        'import payment_export, profit_refresh'],
                       cwd=Path(pe.__file__).parent, check=True, timeout=20)

    def test_browser_required_only_for_actual_refresh(self):
        import profit_refresh
        with patch.dict(sys.modules,{'playwright':None,'playwright.sync_api':None}), \
             patch.object(profit_refresh.CM,'find_shop',return_value={'mall_id':7}), \
             patch.object(profit_refresh,'connect_shop') as connect, \
             patch('business_ledger.mark') as mark:
            with self.assertRaises(ModuleNotFoundError):
                profit_refresh.refresh()
            connect.assert_not_called()
            mark.assert_called_once_with(profit_refresh.DATA,7,'order_export','error','官方订单报表：加载浏览器组件未通过。')

    def test_browser_timeout_keeps_stage_and_original_exception(self):
        import profit_refresh
        from types import SimpleNamespace
        class BrowserTimeout(Exception):
            pass
        api=SimpleNamespace(TimeoutError=BrowserTimeout)
        with patch.dict(sys.modules,{'playwright.sync_api':api}), \
             patch.object(profit_refresh.CM,'find_shop',return_value={'mall_id':7}), \
             patch.object(profit_refresh,'_refresh',side_effect=BrowserTimeout), \
             patch('business_ledger.mark') as mark:
            with self.assertRaises(BrowserTimeout):
                profit_refresh.refresh()
            mark.assert_called_once_with(profit_refresh.DATA,7,'order_export','error','官方订单报表：核对店铺身份超时。')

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
        self.assertFalse(full_form(form+'退款',dates,True))
        self.assertFalse(full_form(form+' 订单状态 已取消',dates,True))
        self.assertFalse(full_form(form+' 商品ID -- 订单编号 -- 商品ID 42',dates,True))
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
