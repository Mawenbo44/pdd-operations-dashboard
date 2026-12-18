"""Exercise SKU workbook exchange through the actual gateway on synthetic shop data."""
import base64
from contextlib import closing
from http.client import HTTPConnection
from importlib.util import find_spec
import json
import shutil
import sqlite3
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import test_cost_book as fixture
import test_desk_regression as desk
import test_workspaces as registry
import cost_book
import cost_sheet
import native_web as web
import profit_store

EXCEL='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


class CostExchange(unittest.TestCase):
    def setUp(self):
        reg=registry.Registry()
        self.addCleanup(reg.doCleanups)
        reg.setUp()
        data=fixture.CostCase()
        self.addCleanup(data.doCleanups)
        data.setUp()
        data.products()
        self.folder=reg.base/reg.original
        self.folder.mkdir(exist_ok=True)
        shutil.copyfile(data.path,self.folder/'pdd.db')
        data.confirmed_statements(self.folder)
        self.root='/shop/'+reg.original+'/desk/'
        self.other=reg.other
        token=patch.object(web.gateway_identity,'credential',return_value='a'*64)
        token.start()
        self.addCleanup(token.stop)

        class Quiet(web.Gateway):
            def log_message(self,*args):pass
        server=web.BoundedHTTPServer(('127.0.0.1',0),Quiet)
        self.address=server.server_address
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever,args=(.02,),daemon=True).start()
        self.addCleanup(server.shutdown)

    def request(self,path,body=None,role='owner',workspace='primary',origin=web.ORIGIN):
        headers={'X-Pdd-Gateway':'public','X-Pdd-Proxy-Token':'a'*64,'X-Pdd-Workspace':workspace,
                 'X-Pdd-Role':role,'Origin':origin,'X-Dashboard':'sync','Content-Type':'application/json'}
        with closing(HTTPConnection(*self.address,timeout=5)) as conn:
            conn.request('GET' if body is None else 'POST',path,
                         None if body is None else json.dumps(body),headers)
            response=conn.getresponse()
            return response.status,response.headers,response.read()

    def test_export_is_scoped_read_only_and_not_cached(self):
        url=self.root+'costtemplate'
        book=json.loads(self.request(self.root+'costs')[2])
        selection=dict(revision=book['revision'],skus=['b','t','s'])
        for body,skus in [(None,['t','s','000123456789012345','a','b']),(selection,['t','s','b'])]:
            for role in ('viewer','operator'):
                self.assertEqual(self.request(url,body,role)[0],403)
            self.assertEqual(self.request(url,body,workspace=self.other)[0],404)
            status,headers,blob=self.request(url,body)
            self.assertEqual(status,200)
            self.assertEqual(headers['Content-Type'],EXCEL)
            self.assertEqual(headers['Cache-Control'],'no-store')
            self.assertIn('sku-costs.xlsx',headers['Content-Disposition'])
            self.assertEqual([r[0] for r in list(cost_sheet.xlsx(blob))[1:]],skus)
        self.assertEqual(self.request(url,selection,origin='https://other.invalid')[0],403)
        for invalid in (dict(revision='old'),dict(skus=['x']),dict(skus=['t','t']),dict(skus=['t']*2001)):
            self.assertEqual(self.request(url,{**selection,**invalid})[0],400)
        preview=dict(revision=book['revision'],op='set',action='preview',
                     rows=[dict(sku='s',price='1',day='2024-03-18')])
        ticket=json.loads(self.request(self.root+'costs',preview)[2])['ticket']
        self.assertEqual(self.request(url,dict(preview,action='commit',ticket=ticket))[0],400)
        self.assertEqual(cost_book.handle(self.folder,1),book)

    def test_invalid_late_row_blocks_the_entire_import_and_identifies_the_row(self):
        book=cost_book.handle(self.folder,1)
        blob=self.request(self.root+'costtemplate')[2]
        payload=dict(action='preview',op='import',revision=book['revision'])
        edits={'D2':'2024-03-18','E2':1,'D6':'2024-03-19','E6':2}
        for bad,reason in (({'A6':'foreign'},'本店未找到'),({'G6':'1'},'商品 ID'),
                           ({'G6':''},'商品 ID'),({'F6':'2'},'不属于当前店铺'),
                           ({'D6':''},'同时填写'),({'E6':'1.234'},'两位小数'),
                           ({'A6':'t','G6':'1','D6':'2024-03-18'},'重复')):
            with self.subTest(bad=bad):
                file=fixture.filled(blob,{**edits,**bad})
                status,_,raw=self.request(self.root+'costs',dict(payload,file=file))
                self.assertEqual(status,400)
                self.assertRegex(json.loads(raw)['error'],'第 6 行.*'+reason)
        self.assertEqual(cost_book.handle(self.folder,1),book)

    def test_hosted_legacy_editor_routes_to_the_selected_shop(self):
        key=self.root.split('/')[2]
        local=(desk.WORK/'profit.html').read_text(encoding='utf8')
        for role in ('viewer','operator','owner'):
            html=web.hosted_costs(web.web_html(local,'/shop/'+key,18600,role),key,role)
            self.assertIn('<div id="localCostEditor" hidden>',html)
            self.assertEqual(('/desk?page=costs&amp;shop='+key) in html,role=='owner')
            self.assertEqual(('/desk?page=costs&amp;tab=upload&amp;shop='+key) in html,role=='owner')
        self.assertIn('<div id="localCostEditor">',local)

    def browser(self,tab='catalog'):
        from playwright.sync_api import sync_playwright
        pw=sync_playwright().start()
        self.addCleanup(pw.stop)
        ui=desk.DeskBrowser()
        ui.browser=pw.chromium.launch(executable_path=desk.CHROME)
        self.addCleanup(ui.browser.close)
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        page=ui.page
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        def forward(route):
            req=route.request
            path=urlsplit(req.url).path
            data=req.post_data_json if req.method=='POST' else None
            status,headers,raw=self.request(path,data)
            route.fulfill(status=status,content_type=headers['Content-Type'],body=raw)
        page.route('**/shop/*/desk/cost*',forward)
        ui.open('page=costs&tab='+tab+'&shop='+ui.a)
        page.locator('#cbRows').wait_for()
        return page,errors

    @unittest.skipUnless(desk.CHROME and find_spec('playwright'),'需要本机 Chromium 和 Python Playwright')
    def test_split_cart_is_one_searchable_editable_order_with_audited_total(self):
        from test_order_bundles import MixedCart
        cart=MixedCart()
        self.addCleanup(cart.doCleanups)
        cart.setUp()
        cart.save()
        cart.fx.results()
        for db,path in [(cart.db,'pdd.db'),(cart.aux,'collection.db')]:
            with closing(sqlite3.connect(self.folder/path)) as copy:db.backup(copy)
        page,errors=self.browser('orders')
        page.set_viewport_size(dict(width=375,height=750))
        page.locator('#cbSearch').fill('样本乙')
        page.locator('#cbRows [data-cb=order]').wait_for()
        self.assertEqual(page.locator('#cbRows tr').count(),1)
        self.assertIn('样本甲',page.locator('#cbRows').inner_text())
        page.get_by_role('button',name='设置整单成本').click()
        self.assertIn('整单只扣一次',page.locator('#cbEdit').inner_text())
        self.assertIn('SKU b',page.locator('#cbEdit').inner_text())
        self.assertEqual(page.evaluate('document.documentElement.scrollWidth'),375)
        page.locator('#cbActual input').fill('5.01')
        page.locator('#cbEdit [type=submit]').click()
        page.locator('#cbSave').wait_for()
        self.assertIn('补齐成本 · 1 单',page.locator('#cbPreview').inner_text())
        page.locator('#cbSave').click()
        page.locator('#cbRows').get_by_text('整单实际成本').wait_for()
        book=cost_book.handle(self.folder,1)
        self.assertEqual(book['orders'][0]['cost'],501)
        self.assertEqual(book['versions'],{})
        self.assertEqual(len(book['log']),1)
        self.assertEqual(errors,[])

    @unittest.skipUnless(desk.CHROME and find_spec('playwright'),'需要本机 Chromium 和 Python Playwright')
    def test_download_fill_upload_confirm_and_manual_prices(self):
        page,errors=self.browser()
        self.assertEqual(page.locator('#cbRows .cb-group').count(),2)
        page.locator('[data-product-check="0"]').check()
        self.assertEqual(page.locator('input[data-sku]:checked').count(),3)
        with page.expect_download() as saved:
            page.locator('[data-scope=list]').click()
        self.assertTrue(saved.value.suggested_filename.endswith('.xlsx'))
        content=saved.value.path().read_bytes()
        self.assertEqual([r[0] for r in list(cost_sheet.xlsx(content))[1:]],['t','s','000123456789012345'])
        file=fixture.filled(content,{'D2':'2024-03-18','E2':1.25,'D3':'2024-03-20','E3':0})
        with page.expect_file_chooser() as picker:
            page.locator('[data-cb=upload]').click()
        picker.value.set_files(dict(name='成本.xlsx',mimeType=EXCEL,buffer=base64.b64decode(file)))
        page.locator('#cbSave').wait_for()
        self.assertIn('补齐成本 · 2 单',page.locator('#cbPreview').inner_text())
        self.assertEqual(cost_book.handle(self.folder,1)['versions'],{})
        page.locator('#cbSave').click()
        page.locator('#view .tabs [data-tab=missing]').filter(has_text='(1)').wait_for()
        def profits():
            return [row['profit'] for row in profit_store.data(self.folder,1)['reconciliation']]
        self.assertEqual(profits(),[805,None,1180])
        page.set_viewport_size(dict(width=320,height=800))
        self.assertEqual(page.evaluate('document.documentElement.scrollWidth'),320)
        page.locator('[data-cb=group][data-product="0"]').click()
        self.assertEqual(page.locator('.cb-price').count(),2)
        field=page.locator('.cb-price').filter(has_text='SKU b')
        self.assertEqual(field.locator('[type=date]').input_value(),'2024-03-19')
        field.locator('[type=number]').fill('2.05')
        page.locator('#cbEdit [type=submit]').click()
        page.locator('#cbSave').click()
        page.locator('#view .tabs [data-tab=missing]').filter(has_text='(0)').wait_for()
        self.assertEqual(profits(),[805,565,1180])
        self.assertEqual(set(cost_book.handle(self.folder,1)['versions']),{'s','t','b'})
        self.assertEqual(errors,[])
