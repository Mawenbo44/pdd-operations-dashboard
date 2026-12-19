"""Offline regression checks for refresh, report scope and single-shop handoffs."""
import datetime as dt
from importlib.util import find_spec
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import test_desk_regression as regression

web = regression.native_web
work = regression.WORK


class ReportSnapshots(unittest.TestCase):
    def test_items_and_summary_share_version_until_cost_change(self):
        fixture = regression.guards.ReconciliationGuards()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.sale_rows([('合成订单', 1000, 1000)])
        f = fixture.f

        def fetch(section):
            return regression.desk.fetch(f.root, 1, '样例', section)

        payments=regression.desk.payment_reconciliation
        with patch.object(payments,'_read_checked',wraps=payments._read_checked) as reader:
            first = fetch('summary')['snapshot']
            self.assertEqual(reader.call_count,1)
            self.assertIsNone(payments._snapshot.get())
        self.assertRegex(first, r'^[a-f0-9]{64}$')
        self.assertEqual(fetch('items')['snapshot'], first)
        with f.db:
            f.db.execute('UPDATE p_cost SET cents=701 WHERE mid=1')
        second = fetch('items')
        self.assertNotEqual(second['snapshot'], first)
        self.assertEqual(second['snapshot'], fetch('summary')['snapshot'])
        self.assertEqual(second['items']['rows'][0][11], 701)


@unittest.skipUnless(regression.CHROME and find_spec('playwright'), '需要本机 Chromium 和 Python Playwright')
class DeskConsistency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=regression.CHROME)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        site = self.site = regression.DeskBrowser()
        site.browser = self.browser
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.p, self.a, self.b = site.page, site.a, site.b
        self.p.emulate_media(reduced_motion='reduce')
        self.today = dt.datetime.now(regression.ledger.TZ).date()
        self.day = str(self.today - dt.timedelta(days=1))
        self.row = dict(day=self.day, income=1000, orders=1, reportedOrders=1, detailOrders=1,
                        gmv=1000, spend=200, profit=500, profitConfirmed=True, adByProduct={'g': 200},
                        gaps=[], audit='核心核验通过')
        site.days = [self.row]
        self.addCleanup(self.assertEqual, site.posts, [])
        self.errors = []
        self.p.on('pageerror', lambda error: self.errors.append(str(error)))
        self.addCleanup(self.assertEqual, self.errors, [])

    def versioned_page(self, *, stale=False):
        version,html=web.desk_page()
        older='0'*20
        self.assertNotEqual(older,version)
        requests=[]
        # One long-lived tab keeps an older entry while the original shop sync
        # timestamp and workspace stay exactly the same across deployment.
        def entry(route):
            requests.append(route.request.url)
            old=stale or len(requests)==1
            body=html.replace(version.encode(),older.encode()) if old else html
            route.fulfill(body=body,content_type='text/html; charset=utf-8')
        def accounts(route):
            current=version if self.upgraded else older
            route.fulfill(json=self.site.rows,headers={'X-Desk-Version':current})
        self.upgraded=False
        self.p.route('**/desk?*',entry)
        self.p.route('**/accounts/data',accounts)
        self.p.set_viewport_size({'width':390,'height':844})
        self.site.open(f'page=home&shop={self.a}&from={self.day}&to={self.day}')
        self.assertEqual(self.p.evaluate('deskVersion'),older)
        self.upgraded=True
        return requests

    def test_visible_old_desk_reloads_before_mixing_new_data_even_with_same_run(self):
        p=self.p
        requests=self.versioned_page()
        with p.expect_navigation():
            p.evaluate('void checkUpdates()')
        p.locator('#view .panel').first.wait_for()
        self.assertEqual(requests,[requests[0]]*2)
        self.assertEqual(p.evaluate('deskVersion'),web.desk_page()[0])
        self.assertEqual(p.evaluate('[state.ids,state.lo,state.hi]'),[[self.a],self.day,self.day])
        p.evaluate('checkUpdates()')
        self.assertEqual(len(requests),2)

    def test_manual_data_refresh_also_updates_page_and_bounds_stale_entry_retry(self):
        p=self.p
        requests=self.versioned_page(stale=True)
        with p.expect_navigation():
            p.locator('#reload').click()
        p.get_by_text('加载新版',exact=True).wait_for()
        self.assertEqual(len(requests),2)
        self.assertEqual(p.locator('#view [data-metric]').count(),0)
        self.assertIn('等待加载新版',p.locator('#view').inner_text())

    def test_desk_update_keeps_work_in_progress_until_explicit_reload(self):
        p=self.p
        requests=self.versioned_page()
        p.evaluate("document.querySelector('#askQuestion').value='未发送的问题'")
        p.evaluate('checkUpdates()')
        self.assertEqual(p.locator('#askQuestion').input_value(),'未发送的问题')
        self.assertEqual(p.locator('#applyUpdate').inner_text(),'加载新版')
        self.assertEqual(len(requests),1)
        with p.expect_navigation():
            p.locator('#applyUpdate').click()
        p.locator('#view .panel').first.wait_for()
        self.assertEqual(p.evaluate('deskVersion'),web.desk_page()[0])
        self.assertEqual(len(requests),2)

    def test_owner_can_set_and_revoke_online_access_without_sending_a_question(self):
        p=self.p
        p.set_viewport_size({'width':375,'height':780})
        changes=[]
        def policy(route):
            if route.request.method=='POST':changes.append(route.request.post_data_json)
            current=changes[-1] if changes else dict(enabled=False,monthlyLimit=0)
            return route.fulfill(json=dict(standard=current['enabled'],deep=current['enabled'],deepProvider='deepseek',
                access={**current,'used':0,'revision':len(changes)}))
        p.route('**/desk/v1/assistant',policy)
        self.site.open()
        p.locator('#askOpen').click()
        pane=p.locator('#askAccess')
        pane.locator('summary').click()
        p.locator('#askApply').click()
        self.assertIn('请填写',p.locator('#askAccessNote').inner_text())
        self.assertEqual(changes,[])
        self.assertEqual(pane.locator('input[type=checkbox]').count(),0)
        p.locator('#askCap').fill('17')
        p.locator('#askApply').click()
        pane.get_by_text('设置已保存。').wait_for()
        self.assertIn('0/17',pane.locator('summary').inner_text())
        self.assertIn('已开启',p.locator('#askStatus').inner_text())
        self.assertNotRegex(p.locator('#askPanel').inner_text(),r'(?i)deepseek|gpt|openai|本地分析')
        self.assertTrue(pane.evaluate('el=>el.scrollWidth<=el.clientWidth+1'))
        p.locator('#askDisable').click()
        pane.get_by_text('已停用在线问答。',exact=True).wait_for()
        self.assertIn('未开启',p.locator('#askStatus').inner_text())
        self.assertEqual(changes,[dict(action='access',enabled=True,revision=0,monthlyLimit=17),
                                  dict(action='access',enabled=False,revision=1,monthlyLimit=0)])

    def test_assistant_renders_modes_and_notices_without_raw_route_metadata(self):
        p=self.p
        sent=[]
        def assistant(route):
            if route.request.method=='GET':
                return route.fulfill(json=dict(standard=True,deep=True,deepProvider='deepseek',deepModel='deepseek-flash'))
            sent.append(route.request.post_data_json)
            notice=len(sent)==2
            return route.fulfill(json=dict(kind='notice' if notice else 'answer',mode='deep',
                provider='local' if notice else 'deepseek',model='deepseek-flash',
                first=self.day,last=self.day,reason='GPT 连接失败',sources=[],
                warning='暂停增长实验',legend='店铺1 = <测试店>',
                answer='请稍后重试。' if notice else '合成经营回答'))
        p.route('**/desk/v1/assistant',assistant)
        self.site.open()
        p.locator('#askOpen').click()
        p.locator('#askOptions [data-mode=deep]').click()
        for q,label in [('为什么利润下降','合成经营回答'),('再看看退款','请稍后重试。'),('再看看推广','合成经营回答')]:
            p.locator('#askQuestion').fill(q)
            p.locator('#askSend').click()
            p.locator('.ask-reply').last.get_by_text(label,exact=True).wait_for()
            self.assertNotRegex(p.locator('#askPanel').inner_text(),r'(?i)deepseek|gpt|openai|本地分析')
        self.assertEqual(p.locator('.ask-meta b').all_text_contents(),['深度思考','提示','深度思考'])
        self.assertEqual(p.locator('.ask-reply strong').all_text_contents(),['暂停增长实验']*2)
        self.assertEqual(p.get_by_text('店铺1 = <测试店>',exact=True).count(),2)
        self.assertEqual([r['mode'] for r in sent],['deep']*3)
        self.assertEqual(sent[-1]['previous'],sent[0]['question'])

    def test_assistant_pins_visible_scope_during_refresh(self):
        p, site = self.p, self.site
        second = site.rows.pop()
        sent = []

        def assistant(route):
            if route.request.method == 'GET':
                return route.fulfill(json=dict(standard=False, deep=False))
            sent.append(route.request.post_data_json)
            return route.fulfill(json=dict(provider='local', kind='notice', mode='standard', first=self.day, last=self.day,
                                           sources=[dict(title='补充依据', supplemental=True,
                                                         shop=self.a, target='sales.dailySales')], answer='合成回答'))

        p.route('**/desk/v1/assistant', assistant)
        site.open()
        p.locator('#askOpen').click()
        p.locator('#askQuestion').fill('昨日收入')
        site.rows.append(second)
        p.evaluate('checkUpdates()')
        self.assertTrue(p.locator('#fresh').is_visible())
        self.assertIn('店铺a', p.locator('#askScope').inner_text())
        p.locator('#askSend').click()
        p.locator('#askTurns .ask-meta').wait_for()
        self.assertIn('可能与原补充查询不同', p.locator('.ask-refs').inner_text())
        self.assertEqual([(v['shops'], v['from'], v['to']) for v in sent], [([self.a], self.day, self.day)])
        # A running sync can also force a load without going through the polling guard.
        p.evaluate('load()')
        self.assertFalse(p.locator('#askPanel').is_visible())
        p.locator('#askOpen').click()
        self.assertIn('2 家店铺', p.locator('#askScope').inner_text())
        self.assertNotIn('合成回答', p.locator('#askTurns').inner_text())

    def test_assistant_waits_for_operator_shop_and_rechecks_before_submit(self):
        p = self.p
        queue, sent = [], []

        def assistant(route):
            if route.request.method == 'POST':
                sent.append(route.request.post_data_json)
            return route.fulfill(json=dict(standard=False, deep=False))

        p.route('**/desk/v1/assistant', assistant)
        p.route('**/desk/v1/operations?*', lambda route: queue.append(route))
        self.site.open()
        with p.expect_request('**/desk/v1/operations?*'):
            p.evaluate("go('operator', 'market')")
        self.assertTrue(p.locator('#askOpen').is_disabled())
        self.assertEqual(p.locator('#opPicker').count(), 0)
        queue.pop().fulfill(status=500, json={})
        p.get_by_text('当前店铺暂不可用').wait_for()
        self.assertTrue(p.locator('#askOpen').is_disabled())
        p.evaluate("go('home')")
        p.locator('#askOpen').click()
        p.locator('#askQuestion').fill('分析昨天')
        p.evaluate('state.lo=shift(state.lo,-1)')
        p.locator('#askSend').click()
        self.assertFalse(p.locator('#askPanel').is_visible())
        self.assertEqual(sent, [])

    def test_product_margin_refuses_mixed_or_absent_versions(self):
        p, site = self.p, self.site
        version = 'a' * 64
        p.route('**/shop/*/desk/summary', lambda route: route.fulfill(
            json=dict(days=site.days, sync={}, signals=[], unposted={}, snapshot=version)))
        site.open('shop=' + self.a)
        row = [self.day, '订单甲', 'g', 'sku', '商品', '规格', 1, 2000, 2000, 0,
               2000, 300, '已成交', '已核对', 0, 0, 0, '无已知退款', 0, 1700]
        ad = [self.day, 'g', '商品', '计划', 1000, 2000, 2000, 1, 1, 10, 5]
        site.items = dict(items=dict(rows=[row]), catalog=dict(rows=[]), returns=dict(rows=[]),
                          adproducts=dict(rows=[ad]), snapshot='b' * 64)
        p.evaluate("go('ads','economics')")
        p.get_by_text('无法确认商品明细', exact=False).wait_for()
        self.assertEqual(p.locator('#download').count(), 0)
        del site.items['snapshot']
        p.evaluate('load()')
        self.assertIn('同一版本', p.locator('#results').inner_text())
        self.assertEqual(p.locator('#download').count(), 0)
        version = site.items['snapshot'] = 'b' * 64
        self.row.update(income=2000, spend=1000, adByProduct={'g': 1000})
        p.locator('#applyUpdate').click()
        result, = site.export_rows()
        self.assertEqual((result['推广后毛利（元）'], result['推广净投产倍']), ('7.00', '2'))

    def test_cross_product_order_cannot_turn_ads_into_a_fictitious_loss(self):
        day=self.day
        sale=[day,'整单','','','整单 · 甲、乙','2 个 SKU',2,1200,1000,200,
              1200,500,'已成交','已核对',0,0,0,'无已知退款',0,700,None]
        single=[day,'单品','g','s','甲','白',1,700,700,0,700,300,'已成交',
                '已核对',0,0,0,'无已知退款',0,400,None]
        separate=[day,'另单','k','z','丙','黑',1,900,900,0,900,400,'已成交',
                  '已核对',0,0,0,'无已知退款',0,500,None]
        self.row.update(income=2800,gmv=2800,orders=3,detailOrders=3,reportedOrders=3,
                        spend=330,adByProduct={'g':200,'h':100,'k':30})
        self.site.items=dict(snapshot='test',items=dict(rows=[sale,single,separate]),returns=dict(rows=[]),
            catalog=dict(rows=[['g','甲'],['h','乙'],['k','丙']]),
            adproducts=dict(rows=[[day,'h','乙','计划',100,0,0,0,0,0,0]]),
            components=dict(rows=[[day,'整单','g','a','甲','黄',1],[day,'整单','h','b','乙','红',1]]))
        self.site.open(f'page=ads&tab=economics&shop={self.a}&from={day}&to={day}')
        rows={r['商品ID']:r for r in self.site.export_rows()}
        self.assertEqual(set(rows),{'g','h','k'})
        for gid,ad in [('g','2.00'),('h','1.00')]:
            self.assertEqual(rows[gid]['推广花费（元）'],ad)
            self.assertIn('跨商品整单',rows[gid]['核算状态'])
            for field in ('订单实收','商品成本','退款及售后净扣','可承受推广费上限','推广后毛利'):
                self.assertEqual(rows[gid][field+'（元）'],'')
        self.assertEqual(rows['k']['推广后毛利（元）'],'4.70')
        self.p.evaluate("go('products','top')")
        exported=self.site.export_rows()
        self.assertEqual(len(exported),3)
        self.assertEqual(sorted(r['订单实收（元）'] for r in exported),['12.00','7.00','9.00'])

    def test_selected_shop_avoids_unrelated_fetch_and_loads_each_shop_once(self):
        p=self.p
        calls=[]
        def overview(route):
            shop=urlsplit(route.request.url).path.split('/')[2]
            calls.append(shop)
            route.fulfill(json=regression.released_summary([dict(self.row,gmv=301 if shop==self.a else 702)]))
        p.route('**/desk/summary',overview)
        self.site.open('shop='+self.a)
        p.evaluate('checkUpdates()')
        self.assertEqual(calls,[self.a])
        p.evaluate("go('home','',{ids:[]})")
        p.get_by_text('¥10.03',exact=True).first.wait_for()
        p.go_back()
        p.locator('[data-metric=gmv]').get_by_text('¥3.01',exact=True).first.wait_for()
        self.assertEqual(calls,[self.a,self.b])
        self.site.open('shop='+self.a+'&shop=unavailable')
        self.assertTrue(p.evaluate('state.noAccess'))
        self.assertEqual(calls,[self.a,self.b])

    def test_early_shop_navigation_retains_scope_while_another_shop_is_waiting(self):
        p=self.p
        queue=[]
        p.route('**/shop/'+self.a+'/desk/summary',lambda r:r.fulfill(json=regression.released_summary([self.row])))
        p.route('**/shop/'+self.b+'/desk/summary',lambda r:queue.append(r))
        with p.expect_request('**/shop/'+self.b+'/desk/summary'):
            p.goto('http://offline.invalid/desk',wait_until='domcontentloaded')
        quick=p.locator('.ready-shops button')
        quick.wait_for()
        self.assertIn('店铺a',quick.inner_text())
        self.assertNotIn('正在读取店铺数据',p.locator('#asof').inner_text())
        self.assertEqual(p.locator('[data-metric=profit],.orbit-shop').count(),0)
        quick.click()
        card=p.locator('[data-metric=profit]')
        self.assertIn('¥5.00',card.inner_text())
        self.assertEqual(p.evaluate('state.ids'),[self.a])
        queue.pop().fulfill(json=regression.released_summary([dict(self.row,profit=9000)]))
        p.wait_for_function('byShop.size===2')
        self.assertIn('¥5.00',card.inner_text())
        p.go_back()
        self.assertIn('¥95.00',card.inner_text())

    def test_latest_common_day_is_dated_and_explicit_ranges_never_fall_back(self):
        p,site=self.p,self.site
        dates=[str(self.today-dt.timedelta(days=n)) for n in range(7,0,-1)]
        rows=[dict(self.row,day=d,gmv=100+i,profit=i) for i,d in enumerate(dates)]
        def report(route):
            failed=dates[-1] if self.a in route.request.url else dates[-2]
            route.fulfill(json=regression.released_summary(rows,blocked={failed:['collect.refund']}))
        p.route('**/desk/summary',report)
        for width in (320,390,430,1366):
            p.set_viewport_size(dict(width=width,height=852))
            site.open()
            self.assertEqual(p.evaluate('[state.lo,state.hi]'),[dates[-3]]*2)
            self.assertEqual(p.locator('#dateBtn').inner_text().strip(),dates[-3])
            self.assertIn(dates[-3]+' 完整报表',p.locator('#info').inner_text())
            self.assertIn('¥0.08',p.locator('[data-metric=profit]').inner_text())
            self.assertFalse(p.locator('.store-columns').count())
            self.assertNotRegex(p.locator('body').inner_text(),'待核|待补|小计')
            self.assertLessEqual(p.evaluate('document.documentElement.scrollWidth'),width)
            site.open(f'from={dates[-3]}&to={dates[-1]}')
            if width<=430:
                self.assertTrue(p.locator('#shortcuts button').evaluate_all(
                    'buttons=>buttons.every(b=>b.clientWidth>=50 && b.scrollWidth<=b.clientWidth)'))
            self.assertEqual(p.evaluate('[state.lo,state.hi]'),[dates[-3],dates[-1]])
            self.assertFalse(p.locator('#download,.orbit-hero,.dc-box').count())
            self.assertNotIn('¥',p.locator('#view').inner_text())
            p.locator('#lastComplete').click()
            p.locator('.orbit-hero').wait_for()
            self.assertEqual(p.evaluate('[state.lo,state.hi]'),[dates[-5],dates[-3]])
            self.assertIn('¥0.18',p.locator('[data-metric=profit]').inner_text())
            self.assertLessEqual(p.evaluate('document.documentElement.scrollWidth'),width)

    def test_home_cost_change_reviews_without_sync_and_viewers_cannot_edit(self):
        p,site=self.p,self.site
        site.rows[0].update(reportVersion='before')
        calls=[]
        def route(r):
            changed=site.rows[0]['reportVersion']=='after'
            calls.append(changed)
            r.fulfill(json=regression.released_summary([self.row],
                blocked={} if changed else {self.day:['owner.cost']}))
        p.route('**/desk/summary',route)
        site.role='viewer'
        site.open('shop='+self.a)
        self.assertFalse(p.locator('#enterCosts, #download, [data-metric]').count())
        site.role='owner'
        site.open('shop='+self.a)
        self.assertTrue(p.locator('#enterCosts').is_visible())
        self.assertNotRegex(p.locator('#view').inner_text(),'¥|待核|核对')
        site.rows[0]['reportVersion']='after'
        p.evaluate('checkUpdates()')
        self.assertIn('¥5.00',p.locator('[data-metric=profit]').inner_text())
        self.assertEqual(calls,[False,False,True])
        self.assertEqual(p.locator('#chart .plot-day').count(),1)
        self.assertFalse(p.locator('.store-columns,.dc-box').count())
        self.assertNotRegex(p.locator('#view').inner_text(),'待补|待核')

    def test_sync_holds_only_a_visible_complete_report_and_retires_it_on_conflict(self):
        p,site=self.p,self.site
        site.rows[0].update(syncBusy=False,mall='111')
        current=regression.released_summary([self.row])
        p.route('**/desk/summary',lambda r:r.fulfill(json=current))
        site.open('shop='+self.a)
        site.rows[0].update(syncBusy=True)
        p.evaluate('checkUpdates()')
        self.assertIn('上次生成的完整报表',p.locator('#syncNotice').inner_text())
        self.assertIn('¥5.00',p.locator('[data-metric=profit]').inner_text())
        current['home'].update(ready=[],blocked={self.day:['conflict.profit']})
        site.rows[0].update(syncBusy=False)
        p.evaluate('checkUpdates()')
        self.assertEqual(p.locator('[data-metric], #syncNotice, .orbit-shop, #download').count(),0)
        self.assertNotIn('¥5.00',p.locator('#view').inner_text())
        current['home'].update(ready=[self.day],blocked={})
        current['days'][0]['profit']=-123
        p.locator('#refreshReport').click()
        self.assertIn('−¥1.23',p.locator('[data-metric=profit]').inner_text())
        self.assertNotIn('¥5.00',p.locator('#view').inner_text())
        site.rows[0].update(syncBusy=True)
        site.open('shop='+self.a)
        self.assertFalse(p.locator('[data-metric], #syncNotice, #download').count())

    def test_home_fails_closed_on_missing_seal_duplicate_day_estimates_and_unsafe_totals(self):
        p,site=self.p,self.site
        current=regression.released_summary([self.row])
        p.route('**/desk/summary',lambda r:r.fulfill(json=current))
        for payload in [dict(home=None),dict(snapshot=''),dict(sync=dict(busy=True)),
                        dict(days=[self.row]*2),dict(today='2020-01-10'),
                        dict(home=dict(version=1,ready=[self.day],blocked={self.day:['owner.cost']})),
                        dict(days=[dict(current['days'][0],profit=2**52)]),
                        dict(days=[dict(current['days'][0],estimated=True)]),
                        dict(days=[dict(current['days'][0],accounting=dict(state='verified',replay='conflict'))])]:
            current=regression.released_summary([self.row])
            current.update(payload)
            site.open()
            self.assertFalse(p.locator('[data-metric],.dc-box,.store-columns,#download').count())
            self.assertNotRegex(p.locator('#view').inner_text(),'待核|待补|¥')

    def test_home_advice_needs_the_same_complete_shops_dates_and_ledger_as_the_hero(self):
        p,site=self.p,self.site
        dates=[str(self.today-dt.timedelta(days=n)) for n in range(14,0,-1)]
        info=regression.released_summary([dict(self.row,day=d) for d in dates])
        p.route('**/desk/summary',lambda r:r.fulfill(json=info))
        seal=dict(version=1,current=True,prior=True)
        card=dict(id=2,status='增长',name='支付变化',sample='近七天',fact='完整经营建议',action='查看交易')
        first=dict(id=self.a,label='店铺a',snapshot='test',first=dates[7],last=dates[-1],
                   priorFirst=dates[0],priorLast=dates[6],home=seal,cards=[card,
                   dict(card,id=12,status='待核',fact='成本待补齐'),
                   dict(card,id=17,status='关注',fact='内部检查结果')])
        second=dict(first,id=self.b,label='店铺b',cards=[])
        response=dict(version=1,shops=[first,second],missing=[],comparison=dict(id=1,status='稳定'))
        p.route('**/desk/v1/decisions?*',lambda r:r.fulfill(json=response))
        site.open()
        self.assertIn('完整经营建议',p.locator('.dc-pick').inner_text())
        self.assertNotRegex(p.locator('body').inner_text(),'待核|待补|内部检查')
        def redraw():
            p.evaluate("""async()=>{
                cache.clear();
                document.querySelectorAll('.dc-box').forEach(el=>el.remove());
                await DecisionDesk.mount(seq);
            }""")
        for changed in (None,dict(snapshot='older'),dict(home=None),dict(home=dict(seal,current=False)),
                        dict(home=dict(seal,prior=False)),dict(first=dates[8]),dict(priorLast=dates[5])):
            with self.subTest(changed=changed):
                response['shops']=[first] if changed is None else [first,dict(second,**changed)]
                redraw()
                self.assertEqual(p.locator('.dc-box').count(),0)
                self.assertIn('¥10.00',p.locator('[data-metric=profit]').inner_text())
        response['shops']=[first,second]
        redraw()
        self.assertIn('完整经营建议',p.locator('.dc-pick').inner_text())

    def test_every_subset_and_date_range_checks_all_selected_shops_and_only_those_shops(self):
        p,site=self.p,self.site
        dates=[str(self.today-dt.timedelta(days=n)) for n in range(30,0,-1)]
        gaps=[[],[3,16,28],[2,15,29],[0,1,3,14,28,29]]
        site.rows.extend(dict(id=k*32,label='示例'+k,status='ready') for k in 'cd')
        books={}
        for i,shop in enumerate(site.rows):
            rows=[dict(self.row,day=d,profit=i-1) for d in dates]
            books[shop['id']]=regression.released_summary(rows,blocked={dates[j]:['collect.refund'] for j in gaps[i]})
        p.route('**/desk/summary',lambda r:r.fulfill(json=books[urlsplit(r.request.url).path.split('/')[2]]))
        site.open()
        checks=p.evaluate("""([dates,gaps])=>{
          let tested=0;
          for(let mask=1;mask<16;mask++){
            const selected=gaps.map((_,i)=>i).filter(i=>mask&(1<<i));
            const shops=selected.map(i=>state.shops[i]);
            const bad=new Set(selected.flatMap(i=>gaps[i]));
            for(let a=0;a<dates.length;a++)for(let b=a;b<dates.length;b++){
              const ready=![...bad].some(n=>a<=n&&n<=b);
              if(homeReady(dates[a],dates[b],shops)!==ready)return {mask,a,b};
              const profit=(b-a+1)*selected.reduce((v,i)=>v+i-1,0);
              if(ready&&summary(shops,dates[a],dates[b]).profit!==profit)return {mask,a,b,profit};
              tested++;
            }
          }
          return tested;
        }""",[dates,gaps])
        self.assertEqual(checks,15*465)

    def test_expired_date_bookmark_cannot_be_relabelled_as_yesterday(self):
        p,site=self.p,self.site
        current=regression.released_summary([self.row])
        p.route('**/desk/summary',lambda r:r.fulfill(json=current))
        expired=str(self.today-dt.timedelta(days=90))
        for start in (expired,str(self.today),'2026-02-30','',self.day+'&from='+self.day):
            site.open(f'shop={self.a}&from={start}&to={self.day}')
            self.assertFalse(p.locator('[data-metric],.dc-box,#download').count())
            self.assertIn('重新选择日期',p.locator('#view').inner_text())
            self.assertEqual(p.locator('#shortcuts .active').count(),0)
            self.assertTrue(p.locator('#askOpen').is_disabled())
        p.locator('[data-span="昨天"]').click()
        self.assertIn('¥5.00',p.locator('[data-metric=profit]').inner_text())
        self.assertNotIn('缺失数据',p.locator('#range').inner_text())

    def test_highlighted_profit_is_readable_and_drills_into_the_same_shop(self):
        p=self.p
        self.site.days=[dict(self.row,gmv=892312390,profit=-123456789)]
        p.route('**/desk/summary',lambda r:r.fulfill(json=regression.released_summary(self.site.days)))
        self.site.open('shop='+self.a)
        card=p.locator('.orbit-copy [data-metric=profit]')
        self.assertIn('−¥1,234,567.89',card.inner_text())
        for hover in (False,True):
            if hover:card.hover()
            self.assertTrue(card.evaluate("""b=>{
              const s=getComputedStyle(b);
              return s.backgroundColor==='rgba(0, 0, 0, 0)' && s.backgroundImage==='none' &&
                     s.borderWidth==='0px' && s.boxShadow==='none'
            }"""))
        for width in (1440,768,390,320):
            p.set_viewport_size(dict(width=width,height=820))
            layout=p.locator('.orbit-copy .kpi').evaluate_all("""cards=>cards.map(card=>{
              const n=card.querySelector('strong'),s=getComputedStyle(n);
              return [card.dataset.metric,card.offsetTop,parseFloat(s.fontSize),s.color,
                      n.scrollWidth<=n.clientWidth+1 && n.clientHeight<parseFloat(s.lineHeight)*1.5]
            })""")
            self.assertEqual([k[0] for k in layout],['gmv','profit','orders','spend','success'])
            self.assertTrue(all(k[4] for k in layout),layout)
            self.assertEqual(layout[1][3],'rgb(255, 223, 101)')
            self.assertGreater(layout[1][2],layout[2][2])
            self.assertEqual(len({k[1] for k in layout[2:]}),1)
            self.assertLess(card.bounding_box()['y']+card.bounding_box()['height'],820)
        card.click()
        p.wait_for_function("state.page==='profit'")
        self.assertEqual(p.evaluate('state.ids'),[self.a])

    def test_navigation_during_refresh_keeps_latest_valid_rows(self):
        p, site = self.p, self.site
        site.rows = site.rows[:1]
        site.open('page=sales&shop=' + self.a)
        queue = []
        p.route('**/desk/summary', lambda route: queue.append(route))
        with p.expect_request('**/desk/summary'):
            p.locator('#reload').click()
        p.locator('.tabs [data-tab=payments]').click()
        p.locator('.tabs [data-tab=dailySales]').click()
        self.assertEqual(site.export_rows()[0]['订单实收（元）'], '10.00')
        queue.pop().fulfill(json=dict(days=[dict(self.row, income=1234)], sync={}, signals=[], unposted={}))
        p.locator('#reload:enabled').wait_for()
        self.assertEqual(site.export_rows()[0]['订单实收（元）'], '12.34')
        p.route('**/accounts/data', lambda route: queue.append(route))
        with p.expect_request('**/accounts/data'):
            p.locator('#reload').click()
        p.locator('.tabs [data-tab=payments]').click()
        p.locator('.tabs [data-tab=dailySales]').click()
        p.locator('#body').wait_for()
        queue.pop().fulfill(status=500, json={})
        p.locator('#reload:enabled').wait_for()
        self.assertEqual(site.export_rows()[0]['订单实收（元）'], '12.34')

    def test_refresh_after_access_removal_clears_previous_results(self):
        p, site = self.p, self.site
        site.open('page=sales&shop=' + self.a)
        self.assertEqual(site.export_rows()[0]['订单实收（元）'], '10.00')
        site.rows.pop(0)
        with p.expect_navigation():
            p.locator('#reload').click()
        p.wait_for_function('state.noAccess')
        self.assertEqual(p.locator('#download').count(), 0)
        self.assertNotIn('店铺a', p.locator('#view').inner_text())

    def test_date_shortcuts_keep_exact_order_product_and_bill(self):
        p, site = self.p, self.site
        site.cash = dict(fields=['入账日期', '订单号', '对账编号', '金额¥'],
                         rows=[[self.day, 'A1', 'B1', 1100], [self.day, 'A10', 'B10', 2200]])
        site.items = dict(items=dict(fields=['成交日', '订单号', '商品ID'],
                                     rows=[[self.day, 'A1', 'G1'], [self.day, 'A10', 'G10']]),
                          catalog=dict(rows=[]), returns=dict(rows=[]))
        for query in ('page=funds&tab=cash&sn=A1', 'page=funds&tab=cash&bid=B1',
                      'page=sales&tab=items&gid=G1'):
            with self.subTest(query=query):
                site.open(f'{query}&shop={self.a}&from={self.today-dt.timedelta(days=89)}&to={self.today}')
                p.locator('#shortcuts [data-span="近7天"]').click()
                self.assertIn(query.split('&')[-1], p.url)
                row, = site.export_rows()
                self.assertEqual((row['订单号'], row['店铺']), ('A1', '店铺a'))
                p.locator('#clearMatch').click()
                self.assertEqual(len(site.export_rows()), 2)

    def test_comparison_export_preserves_estimates_gaps_and_zero(self):
        p, site = self.p, self.site
        stamp = self.day + 'T07:45:12+08:00'

        def serve(route):
            first = self.a in route.request.url
            today = dict(self.row, day=str(self.today), profitConfirmed=False, estimated=True,
                         incomeEstimated=True)
            rows = [self.row, today] if first else [dict(self.row, income=0, profit=0)]
            route.fulfill(json=dict(days=rows, sync=dict(finished=stamp), signals=[], unposted={}))

        p.route('**/shop/*/desk/summary', serve)
        site.open(f'page=compare&from={self.day}&to={self.today}')
        a, b = site.export_rows()
        self.assertEqual((a['实收状态'], a['利润状态'], a['经营利润（元）']), ('含预估', '含预估', '10.00'))
        self.assertEqual((b['实收状态'], b['利润状态'], b['经营利润（元）']), ('待核', '待核算', ''))
        self.assertEqual((b['已有利润天数'], b['选期天数'], b['最近同步时间']), ('1', '2', stamp))
        p.locator('#shortcuts [data-span="昨天"]').click()
        _, b = site.export_rows()
        self.assertEqual((b['利润状态'], b['经营利润（元）']), ('已核算', '0.00'))

    def legacy(self, role='owner'):
        import dashboard_details
        context = self.browser.new_context(reduced_motion='reduce')
        self.addCleanup(context.close)
        context.set_default_timeout(5000)
        page = context.new_page()
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        prefix = '/shop/' + self.a
        data = {k: [] for k in ('daily', 'orders', 'promotion', 'quick', 'runs', 'goods', 'skus', 'today_orders')}
        data.update(shops=[dict(label='合成店铺', mall_id=1)], snapshot_times={}, generated_at=self.day+'T00:00:00Z')
        html = web.web_html(dashboard_details.render(data), prefix, 18764, role)
        self.finance = dict(today=str(self.today), sales=[dict(day=self.day, sku='SKU', goods='样例商品')],
                            catalog=[], costs=[], incremental={'days': {}},
                            daily=[dict(day=self.day, payload=json.dumps(dict(payOrdrAmt=60, payOrdrCnt=1)))],
                            selected={self.day: dict(orders=1, income=2000, profit=None, gaps=['缺成本'])})
        headers = {'X-Pdd-Gateway': 'public', 'X-Pdd-Proxy-Token': 'a'*64, 'X-Pdd-Workspace': 'primary', 'X-Pdd-Role': role}
        shop = dict(mall='1', workspace='primary', status='ready', label='合成店铺')
        gateway = Mock(command='GET', path=prefix+'/checks', headers=headers)
        with patch.object(web.accounts, 'belongs', return_value=True), patch.object(web.accounts, 'get', return_value=shop):
            with patch('gateway_identity.credential',return_value='a'*64):web.Gateway.dispatch(gateway)
        self.assertEqual(gateway.send.call_args.args[0], 200)
        checks = gateway.send.call_args.args[1]

        def serve(route):
            path = urlsplit(route.request.url).path
            if path == prefix + '/profit/data':
                return route.fulfill(json=self.finance)
            if path == prefix + '/checks/data':
                table = dict(title='日报', fields=['日期', '状态'], rows=[[self.day, '合成状态']])
                coverage = dict(trade=1, orders=1, refunds=1, bills=1, ad_account=1, traffic=1)
                return route.fulfill(json=dict(shop='合成店铺', first=self.day, last=self.day, warnings=[],
                                               coverage=coverage, tables={'daily': table}))
            if path in (prefix+'/', prefix+'/checks'):
                return route.fulfill(content_type='text/html; charset=utf-8', body=checks if path.endswith('checks') else html)
            if path == '/login':
                return route.fulfill(path=work.parent/'deploy/pages/login.html')
            return self.site.simulate(route)

        context.route('**/*', serve)
        page.goto(f'http://offline.invalid{prefix}/?from={self.day}&to={self.day}')
        page.locator('#ledger-turnover').wait_for()
        return page

    def test_legacy_payment_and_deal_use_distinct_business_days(self):
        page = self.legacy()
        self.assertEqual(page.locator('#ledger-turnover').inner_text(), '支付金额（按支付日） ¥60.00 · 支付 1 单')
        self.assertIn('成交实收（按成交日）', page.locator('#ledger-break').inner_text())
        self.assertEqual(page.locator('#ledger-break dd').first.inner_text(), '¥20.00')
        self.finance['selected'] = {}
        page.reload()
        page.locator('#ledger-turnover').wait_for()
        self.assertIn('按支付日统计', page.locator('#ledger-chart-note').inner_text())
        self.assertEqual(page.locator('#ledger-break dd').first.inner_text(), '待核')

    def test_legacy_cost_handoff_respects_role_and_direct_write_stays_blocked(self):
        page = self.legacy()
        self.assertEqual(page.locator('#ledger-dialog, #ledger-save, #ledger-rows button').count(), 0)
        for selector, tab in (('#ledger-action', 'missing'), ('#ledger-rows a', 'catalog')):
            url = urlsplit(page.locator(selector).get_attribute('href'))
            self.assertEqual(url.path, '/desk')
            expected = dict(page=['costs'], shop=[self.a], tab=[tab])
            if tab == 'catalog':
                expected['q'] = ['SKU']
            self.assertEqual(parse_qs(url.query), expected)
        requests = []
        book = dict(catalog=[dict(sku='SKU', name='样例商品'), dict(sku='ZZZ', name='其他')],
                    orders=[], versions={}, today=str(self.today), log=[], revision='offline')

        def cost_editor(route):
            if route.request.method == 'GET':
                return route.fulfill(json=book)
            body = route.request.post_data_json
            requests.append((urlsplit(route.request.url).path, body))
            if body['action'] == 'preview':
                changes = [[['SKU', str(self.today)], None, dict(unit=300)]]
                return route.fulfill(json=dict(ticket='offline-ticket', changes=changes, impact=dict(orders=0)))
            book['versions'] = {'SKU': {str(self.today): dict(unit=300)}}
            return route.fulfill(json=dict(saved=1, impact=dict(orders=0)))

        page.route('**/desk/costs', cost_editor)
        page.locator('#ledger-rows a').click()
        page.locator('#cbSearch').wait_for()
        self.assertEqual(page.locator('#cbSearch').input_value(), 'SKU')
        self.assertEqual(page.locator('#costShop').input_value(), self.a)
        self.assertIn('样例商品', page.locator('#cbRows').inner_text())
        self.assertNotIn('其他', page.locator('#cbRows').inner_text())
        page.locator('#cbRows [data-cb=set]').click()
        page.locator('#cbEdit input[name=price]').fill('3.00')
        page.locator('#cbEdit button[type=submit]').click()
        page.locator('#cbSave').wait_for()
        target = '/shop/'+self.a+'/desk/costs'
        payload = dict(op='set', rows=[dict(sku='SKU', day=str(self.today), price='3.00')], memo='', revision='offline')
        self.assertEqual(requests, [(target, dict(payload, action='preview'))])
        page.locator('#cbSave').click()
        page.locator('#cbRows').get_by_text('¥3.00/件').wait_for()
        self.assertEqual(requests[1:], [(target, dict(payload, action='commit', ticket='offline-ticket'))])
        for role in ('viewer', 'operator'):
            page = self.legacy(role)
            self.assertEqual(page.locator('a[href*="page=costs"], #ledger-rows button').count(), 0)
            self.assertIn('请联系管理员', page.locator('#ledger-rows').inner_text())
        payload = b'{"kind":"cost","sku":"SKU","cents":100}'
        headers = {'X-Pdd-Gateway': 'public', 'X-Pdd-Proxy-Token': 'a'*64, 'X-Pdd-Workspace': 'primary', 'X-Pdd-Role': 'owner',
                   'Origin': web.ORIGIN, 'Content-Length': str(len(payload)), 'X-Dashboard': 'sync'}
        gateway = Mock(command='POST', path='/shop/'+self.a+'/profit/save', rfile=BytesIO(payload), headers=headers)
        with patch.object(web.accounts, 'belongs', return_value=True), patch.object(web.accounts, 'open_account', side_effect=AssertionError):
            with patch('gateway_identity.credential',return_value='a'*64):web.Gateway.dispatch(gateway)
        self.assertEqual(gateway.send.call_args.args[0], 400)
        self.assertIn('预览并保存', json.loads(gateway.send.call_args.args[1])['error'])

    def test_legacy_account_change_and_back_cache_retire_sensitive_pages(self):
        page = self.legacy()
        checks = page.context.new_page()
        checks_url = 'http://offline.invalid/shop/'+self.a+'/checks'
        checks.goto(checks_url)
        checks.locator('#csv').wait_for()
        checks.evaluate("dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
        checks.wait_for_url('**/desk')
        self.assertEqual(checks.locator('#csv').count(), 0)
        checks.goto(checks_url)
        checks.locator('#csv').wait_for()
        second = page.context.new_page()
        second.goto('http://offline.invalid/login')
        for old in (page, checks):
            old.wait_for_url('**/desk')
            self.assertEqual(old.locator('#ledger-turnover, #csv').count(), 0)
            self.assertNotIn('¥60.00', old.locator('body').inner_text())

    def test_login_change_retires_other_tabs_when_storage_writes_fail(self):
        old = self.legacy()
        sign_in = old.context.new_page()
        sign_in.add_init_script("""Storage.prototype.setItem=()=>{throw new DOMException('Storage unavailable')}""")
        sign_in.goto('http://offline.invalid/login')
        old.wait_for_url('**/desk')
        self.assertEqual(old.locator('#ledger-turnover').count(), 0)
        self.assertNotIn('¥60.00', old.locator('body').inner_text())
