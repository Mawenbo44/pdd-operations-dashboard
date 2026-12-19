"""Synthetic SQLite and Chromium checks. Browser requests never leave the test."""
from contextlib import closing
import csv
import datetime as dt
from importlib.util import find_spec
import io
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import zipfile

WORK=Path(__file__).resolve().parents[1]/'work'
sys.path.insert(0,str(WORK))
import business_ledger as ledger
import collect_phase
import decision_book
import detail_store
import incremental_profit
import merchant_console as desk
import merchant_exports
import native_web
import profit_store
import test_reconciliation_guards as guards


def released_summary(rows,*,blocked=None):
    """Synthetic response from a completed server certification for browser tests."""
    blocked=blocked or {}
    today=str(dt.datetime.now(ledger.TZ).date())
    ready=[]
    data=[]
    for r in rows:
        day=r['day']
        if day in blocked or day>=today:
            data.append(r)
            continue
        ready.append(day)
        row=dict(cash=0,cashback=0,uv=4,pv=9,buyers=1,success=0,fee=0,other=0,cost=0,refund=0,
                 detailOrders=1,reportedOrders=1,spend=0,profitConfirmed=True,audit='核心核验通过',gaps=[])
        row.update(r)
        row['accounting']=dict({'paymentBasis':'direct','state':'verified','replay':'verified','stops':[]},
                               **r.get('accounting',{}))
        data.append(row)
    return dict(today=today,days=data,sync={},signals=[],unposted={},coverage={},snapshot='test',
                home=dict(version=1,ready=ready,blocked=blocked))


class DeskLedger(unittest.TestCase):
    def quick(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder=self.folder=Path(tmp.name)
        d=self.day=str(dt.datetime.now(ledger.TZ).date())
        with patch.object(profit_store,'DB',folder/'pdd.db'):
            profit_store.connect().close()
            with closing(detail_store.connect(profit_store.DB)) as db,db:
                detail_store.save_daily(db,1,[dict(stateDate=d,payOrdrCnt=2,payOrdrAmt=30,
                    sucRfOrdrAmt1d=7,sucRfOrdrCnt1d=1)])
                for item in ('11','22'):
                    db.execute('insert into detail_goods(mall_id,goods_id,goods_name) values(1,?,?)',
                               (item,'商品'+item))
                    db.execute('insert into detail_skus(mall_id,goods_id,sku_id,spec) values(1,?,?,?)',
                               (item,'sku'+item,'蓝'))
                    db.execute('insert into p_cost(mid,sku,since,cents) values(1,?,?,300)',('sku'+item,d))
        collect_phase.initialize(folder)
        self.bills={'shipping':[d,'B',-80,'退款','退款','售后费用-运费补偿'],
                    'refund':[d,'A',-700,'退款','退款','']}
        incremental_profit.save_cache(folder,dict(mid=1,since=d,through=d,stamp=ledger.stamp(),
            ads={d:0},ad_days=[d],order_days=[d],refund_days=[d],bill_days=[d],
            sales={'A':[d,1000,'11','蓝',1],'B':[d,2000,'22','蓝',1]},
            refunds={'return':[d,d,'A',700,'退款成功']},bills=self.bills))

    def save_bills(self,rows):
        date=dt.date.fromisoformat(self.day)
        with closing(ledger.connect(self.folder)) as db:
            ledger.save_bills(db,1,date,date,rows,{bid:{} for bid in rows})

    def test_quick_then_official_then_repeat(self):
        self.quick()
        for stage in ('quick','official','repeat'):
            if stage=='official':
                with closing(ledger.connect(self.folder)) as db,db:
                    db.executemany("""insert into parts(mid,sn,line,day,gid,sku,spec,qty,paid,received,status,checked)
                        values(1,?,1,?,?,?,'蓝',1,?,?,'已收货',?)""",
                        [(sn,self.day,gid,'sku'+gid,n,n,ledger.stamp())
                         for sn,gid,n in [('A','11',1000),('B','22',2000)]])
            if stage!='quick':self.save_bills(self.bills)
            summary,tables,data=desk.build(self.folder,1,'样例')
            items=desk.item_tables(self.folder,1,tables,data)['items']['rows']
            self.assertEqual(sorted((r[1],r[2],r[10]) for r in items),[('A','11',1000),('B','22',2000)])
            self.assertTrue(all(r[12]==('成交估算' if stage=='quick' else '已收货') for r in items))
            self.assertEqual(len(tables['cash']['rows']),2)
            day=next(r for r in summary['days'] if r['day']==self.day)
            self.assertEqual((day['other'],day['cashRefund'],day['shippingCompensation']),(80,700,80))
            expense=next(r for r in tables['expenses']['rows'] if r[0]==self.day)
            self.assertEqual((expense[5],expense[13],expense[16]),(-80,'当日增量，待结账',-80))
            self.assertEqual(next(r for r in items if r[1]=='B')[18:20],[80,1620])
            self.assertIsNone(next(r for r in items if r[1]=='A')[19])

    def test_reduced_receivable_is_used_once_in_margin_and_never_as_a_cash_posting(self):
        self.quick()
        d=self.day
        claim=[d,'ref','A','sku11',1,200,None,None,None,'退款','退款成功','',1,None,
               desk.ACCRUAL_NOTE,d,d,0]
        days=[dict(day=d,receivableRefund=200,available=dict(refunds=True,bills=True,debits=True))]
        flows={d:dict(receivableRefunds={'ref':('A',200)})}
        def offsets(claims,blocked=()):
            return desk.confirmed_offsets(days,flows,claims,blocked)
        self.assertEqual(offsets([claim]),{'ref':('A',200)})
        self.assertFalse(offsets([claim,claim]))
        self.assertFalse(offsets([claim],{'A'}))
        days[0]['receivableRefund']=201
        self.assertFalse(offsets([claim]))
        days[0]['receivableRefund']=200
        _,_,data=desk.build(self.folder,1,'样例')
        data['sales']=[dict(day=d,sn='A',sku='sku11',status='已发货，退款成功')]
        data['incremental']=dict(days=flows,care={'rows':[[d,'ref','A','仅退款','退款成功',
                                      None,None,None,None,'保留发货成本']]},pendingRefundOrders=['A'])
        data['verifiedOffsets']=offsets([claim])
        sale=[d,'A','11','sku11',1,1000,1000,0,1000,'已发货，退款成功','已冲减应收，等待资金结算']
        tables={'orders':dict(rows=[sale]),'returns':dict(rows=[claim])}
        def item():
            table=desk.item_tables(self.folder,1,tables,data)['items']
            self.assertEqual(len(table['fields']),len(table['rows'][0]))
            return table['rows'][0]
        r=item()
        self.assertEqual((r[11],r[14],r[15],r[19],r[20]),(300,None,None,500,200))
        self.assertIn('已冲减应收',r[17])
        extra=claim.copy()
        extra[1],extra[5]='two',70
        days[0]['receivableRefund']=270
        flows[d]['receivableRefunds']['two']=('A',70)
        self.assertFalse(offsets([claim]))
        data['verifiedOffsets']=offsets([claim,extra])
        self.assertEqual(data['verifiedOffsets'],{'ref':('A',200),'two':('A',70)})
        tables['returns']['rows'].append(extra)
        care=data['incremental']['care']['rows']
        care.append([d,'two','A','仅退款','退款成功',None,None,None,None,'保留发货成本'])
        self.assertEqual(item()[19:],[430,270])
        sale[6]=270
        self.assertIsNone(item()[20])
        sale[6]=1000
        care.pop()
        tables['returns']['rows'].pop()
        days[0]['receivableRefund']=200
        flows[d]['receivableRefunds'].pop('two')
        data['verifiedOffsets']=offsets([claim])
        tables['cash']=dict(rows=[[d,None,'A','订单退款',-200]])
        self.assertEqual(item()[19:],[None,None])
        data['incremental']['pendingRefundOrders']=[]
        claim[6:8]=[200,0]
        self.assertFalse(offsets([claim]))
        data['verifiedOffsets']={}
        data['incremental']['care']['rows'][0][5:7]=[200,0]
        self.assertEqual(item()[19:],[500,None])

    def test_conflicting_shipping_charge_is_pending(self):
        self.quick()
        self.bills['shipping'][2]=-90
        self.save_bills(self.bills)
        summary,tables,data=desk.build(self.folder,1,'样例')
        day=next(r for r in summary['days'] if r['day']==self.day)
        self.assertIn('今日增量与资金流水不一致',day['gaps'])
        self.assertIsNone(day['shippingCompensation'])
        items=desk.item_tables(self.folder,1,tables,data)['items']['rows']
        self.assertIsNone(next(r for r in items if r[1]=='B')[19])

    def test_different_ids_cannot_duplicate_statement_and_increment(self):
        self.quick()
        self.save_bills({'another-id':self.bills['shipping'],'refund':self.bills['refund']})
        _,tables,_=desk.build(self.folder,1,'样例')
        self.assertEqual(len(tables['cash']['rows']),2)
        expense=next(r for r in tables['expenses']['rows'] if r[0]==self.day)
        self.assertIsNone(expense[5])
        self.assertIn('待核',expense[13])

    def test_legacy_totals_are_labelled_as_references(self):
        self.quick()
        with patch.object(profit_store,'DB',self.folder/'pdd.db'):
            single=profit_store.data()
        result=native_web.overview(self.day,rows=[])
        for payload in (single,result):
            self.assertTrue(payload['profitReferenceOnly'])
            self.assertIn('推广账户',payload['profitNote'])

    def test_week_requires_verified_promotion_for_profit(self):
        fixture=guards.ReconciliationGuards()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        f=fixture.f
        merchant_exports.init(f.ledger)
        today=dt.datetime.now(ledger.TZ).date()
        f.days=[str(today-dt.timedelta(days=n)) for n in range(9,2,-1)]
        f.a,f.c=f.days[0],f.days[-1]
        with f.db:f.db.execute('update p_loaded set lo=?,hi=?',(f.a,f.c))
        for d in f.days:
            f.report(d,0,0)
            detail_store.save_promotion_day(f.db,1,dt.date.fromisoformat(d),[],'test')
        fixture.sale_rows([('A',1000,1000)])

        def check(ready):
            summary=desk.fetch(f.root,1,'样例','summary')
            row=next(d for d in summary['days'] if d['day']==f.a)
            self.assertIs(row['profitConfirmed'],ready)
            self.assertIs(row['profitPendingReason'] is None,ready)
            decision=desk.fetch(f.root,1,'样例','decisions',(f.a,f.c))['totals']['current']['profit']
            baseline=decision_book.measure(summary,'profit',dt.date.fromisoformat(f.a))
            self.assertEqual(decision,500 if ready else None)
            self.assertEqual(baseline,decision)
            with zipfile.ZipFile(io.BytesIO(desk.fetch(f.root,1,'样例','export'))) as archive:
                rows=csv.DictReader(io.StringIO(archive.read('01 经营日报.csv').decode('utf-8-sig')))
                daily=next(x for x in rows if x['日期']==f.a)
                self.assertEqual(daily['经营利润（元）'],'5.00' if ready else '')
                self.assertEqual(daily['核算状态'],'已核算' if ready else row['profitPendingReason'])
                self.assertEqual(daily['核算参考'],row['accounting'].get('reference',''))
            return row

        check(False)  # Complete zero-spend listing, no account or daily report.
        with f.ledger:
            ledger.record(f.ledger,1,'ad_account',dict.fromkeys(f.days,0))
        check(False)
        with f.ledger:
            f.ledger.executemany('insert into promotion_report values(1,?,0,?,?)',
                                 [(d,ledger.stamp(),'proof') for d in f.days])
        check(True)
        with f.ledger:f.ledger.execute('update promotion_report set amount=1 where day=?',(f.a,))
        row=check(False)
        self.assertIn('推广账户 ¥0.00，分天报表 ¥0.01，账户少 ¥0.01',row['accounting']['reference'])
        self.assertIsNone(row['profit'])
        with f.ledger:f.ledger.execute('update promotion_report set amount=0 where day=?',(f.a,))
        self.assertNotIn('reference',check(True)['accounting'])


CHROME=shutil.which('chromium') or shutil.which('google-chrome') or shutil.which('chromium-browser')


def analysis_tables(sold,success,posted,second):
    """Real report builders over synthetic facts. Order AA-1 exists in both shops."""
    import cash_review
    import marketing_subsidies
    import order_checks
    import refund_analysis

    orders,returns,cash,facts=[],[],[],{}

    def sale(day,sn,paid,promo=0):
        orders.append([day,sn,'G','SKU',1,paid+promo,paid,promo,paid+promo,'成交','一致'])

    def refund(day,sn,ref,stage,extent,amount,principal,coupon=0,cumulative=None):
        order=next(r for r in orders if r[1]==sn)
        paid,promo=order[6:8]
        clock=day+(' 12:00:00' if cumulative is not None else ' 11:00:00')
        facts[ref]=dict(stage=stage,extent=extent,completedAt=clock,buyerPaid=paid,
                        cumulative=principal if cumulative is None else cumulative,
                        platformDiscount=promo,stageReason='合成履约记录',extentReason='累计本金核对',
                        shippedAt=sold+' 08:00:00' if stage.startswith('已') else None,
                        receivedAt=(sold if stage=='已收货' else posted)+' 09:00:00' if stage.startswith('已') else None)
        returns.append([day,ref,sn,'SKU',1,amount,principal,coupon,0,'仅退款','退款成功','样例',
                        2 if sn=='AA-5' else 1,extent=='部分','待核' if principal is None else '一致',
                        order[0],day,coupon,'订单明细',posted,'扣账-'+ref,None,None])

    def flow(day,sn,bid,amount,kind,item,text):
        cash.append([day,'16:00:00',sn,ledger.category(kind,item,text),amount,kind,item,text,bid,'已核',None])

    if second:
        sale(sold,'AA-1',777)
        sale(sold,'BB-2',900)
        sale(posted,'BB-3',1000,678)
        refund(success,'AA-1','B-1','未发货','全额',777,777)
        refund(posted,'BB-2','B-2','待核','待核',800,None,None)
        flow(sold,'AA-1','券方向异常',-111,'优惠券结算','优惠券补贴','交易收入-优惠券结算')
        flow(sold,'AA-1','独立补贴',409,'其他','其他收入','平台补贴-补贴汇入')
        flow(sold,None,'无单补贴',222,'其他','其他收入','平台补贴-补贴汇入')
    else:
        sale(sold,'AA-1',1000,201)
        sale(sold,'AA-2',202)
        sale(sold,'AA-3',600)
        sale(sold,'AA-4',404)
        sale(sold,'AA-5',700)
        sale(success,'AA-10',809,123)
        sale(posted,'AA-20',2000,321)
        refund(success,'AA-1','A-1','未发货','全额',1201,1000,201)
        refund(success,'AA-2','A-2','已发货未收货','全额',202,202)
        refund(success,'AA-3','A-3','已发货未收货','部分',303,303)
        refund(success,'AA-4','A-4','已收货','全额',404,404)
        refund(success,'AA-5','A-5','已收货','部分',505,505)
        refund(success,'AA-5','A-6','已收货','部分',95,95,cumulative=600)
        refund(posted,'AA-10','A-7','未发货','全额',809,809)
        flow(sold,'AA-1','回款差异',950,'交易收入','交易收入','交易收入')
        flow(sold,'AA-2','正常回款',202,'交易收入','交易收入','交易收入')
        for case in returns:flow(posted,case[2],case[20],-case[6],'退款','退款','交易退款')
        flow(sold,'AA-1','券入账',201,'优惠券结算','优惠券补贴','交易收入-优惠券结算')
        flow(success,'AA-10','补贴方向异常',99,'其他','其他支出','平台补贴-补贴退回')
        flow(posted,'AA-10','其他订单',123,'优惠券结算','优惠券补贴','交易收入-优惠券结算')
        flow(posted,'AA-1','退券流水',-201,'优惠券结算','退款退优惠券','交易退款-优惠券结算')
        flow(posted,'AA-1','汇入流水',600,'其他','其他收入','平台补贴-补贴汇入')
        flow(posted,'AA-1','退回流水',-125,'其他','其他支出','平台补贴-补贴退回')
        flow(posted,'AA-1','非补贴',-50,'其他','其他支出','技术服务费-技术服务费')
    days=[]
    for day in (sold,success,posted):
        sales=[r for r in orders if r[0]==day]
        cases=[r for r in returns if r[0]==day]
        pending=second and day==posted
        days.append(dict(day=day,gaps=[],audit='核心核验通过',
            available=dict(orders=True,dealEvidence=True,refunds=True,bills=not pending,debits=not pending),
            income=sum(r[8] for r in sales),detailOrders=len(sales),refundCases=len(cases),
            reportedRefundOrders=len({r[2] for r in cases}),detailRefund=sum(r[5] for r in cases),
            debited=None if pending else sum(r[6] for r in cases),
            refundCoupon=None if pending else sum(r[7] for r in cases)))
    cash_fields='入账日期 时间 订单号 分类 金额¥ 原始类型 业务项目 业务描述 对账编号 核验 原扣款候选编号'.split()
    tables=dict(orders=dict(rows=orders),returns=dict(rows=returns),cash=dict(fields=cash_fields,rows=cash),
                subsidies=cash_review.subsidies(orders,[]))
    tables.update(marketing_subsidies.build(days,tables))
    tables.update(refund_analysis.build(days,tables,facts))
    tables['orderchecks']=order_checks.build(days,tables,today=str(dt.date.fromisoformat(posted)+dt.timedelta(days=1)))
    tables['summary']=dict(days=days,sync={},signals=[],unposted={})
    return tables


@unittest.skipUnless(CHROME and find_spec('playwright'),'需要本机 Chromium 和 Python Playwright')
class DeskBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        pw=sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser=pw.chromium.launch(executable_path=CHROME)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page=self.browser.new_page(viewport={'width':1366,'height':900})
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(5000)
        self.page.add_init_script("""const realTimeout=window.setTimeout;
          window.setTimeout=(fn,ms,...args)=>realTimeout(fn,ms===5000?15:ms,...args);""")
        self.rows=[dict(id=x*32,label='店铺'+x,status='ready') for x in ('a','b')]
        self.a,self.b=[r['id'] for r in self.rows]
        self.role='owner'
        self.posts=[]
        self.failures={}
        self.stale=set()
        self.polls={}
        self.items={}
        self.cash={}
        self.days=[]
        self.page.route('**/*',self.simulate)

    def simulate(self,route):
        path=urlsplit(route.request.url).path
        if path=='/desk':
            return route.fulfill(body=native_web.desk_page()[1],content_type='text/html; charset=utf-8')
        if path=='/me':return route.fulfill(json=dict(role=self.role,primary=True,
            today=str(dt.datetime.now(ledger.TZ).date())))
        if path=='/accounts/data':
            return route.fulfill(json=self.rows,headers={'X-Desk-Version':native_web.desk_page()[0]})
        if path.endswith('/desk/items'):return route.fulfill(json=self.items)
        if path.endswith('/desk/cash'):return route.fulfill(json=self.cash)
        if path.endswith('/desk/summary'):
            return route.fulfill(json=dict(days=self.days,sync={},signals=[],unposted={},snapshot="test",accountingRules=getattr(self,"rules",None)))
        if path.endswith('/status'):
            shop=path.split('/')[2]
            revision=sum(1 for k,_ in self.posts if k==shop)
            if revision:
                n=self.polls[shop]=self.polls.get(shop,0)+1
                if n<=self.failures.get(shop,0):
                    return route.fulfill(status=503,json={})
                if shop in self.stale:revision=0
            return route.fulfill(json=dict(busy=False,revision=revision))
        if route.request.method=='POST':
            self.posts.append(tuple(path.split('/',3)[2:]))
            return route.fulfill(status=202,json={})
        if path.startswith('/desk/') and path.endswith(('.css','.js')):
            return route.fulfill(path=WORK/Path(path).name.replace('app.','desk.'))
        return route.fulfill(status=404,json={})

    def open(self,query=''):
        self.page.goto('http://offline.invalid/desk?'+query)
        self.page.locator('#view .panel').first.wait_for()

    def analysis(self):
        today=dt.datetime.now(ledger.TZ).date()
        dates=tuple(str(today-dt.timedelta(days=n)) for n in (5,4,3))
        tables={shop:analysis_tables(*dates,shop==self.b) for shop in (self.a,self.b)}
        script_errors=[]
        self.page.on('pageerror',lambda error:script_errors.append(str(error)))
        self.addCleanup(self.assertEqual,script_errors,[])
        def serve(route):
            _,_,shop,_,key=urlsplit(route.request.url).path.split('/')
            if key not in tables[shop]:return route.fallback()
            return route.fulfill(json=tables[shop][key])
        self.page.route('**/shop/*/desk/*',serve)
        return dates

    def report_row(self,*cells):
        row=self.page.locator('#body tr[data-row]')
        for text in cells:row=row.filter(has=self.page.get_by_text(text,exact=True))
        row.wait_for()
        return row

    def export_rows(self):
        with self.page.expect_download() as download:self.page.locator('#download').click()
        text=download.value.path().read_text(encoding='utf-8-sig')
        return list(csv.DictReader(io.StringIO(text)))

    def sync(self,job):
        self.page.locator('#sync').click()
        self.page.locator(f'[data-job="/{job}"]').click()
        self.page.locator('#jobcontrols').wait_for()
        return self.page.locator('#toast').text_content()

    def test_refund_success_day_categories_shops_and_order_counts(self):
        p=self.page
        _,success,_=self.analysis()
        self.open(f'page=returns&tab=refundstages&from={success}&to={success}')
        cards=p.locator('#analysisSummary')
        total=cards.locator('[data-stage="合计"] strong')
        self.assertEqual(total.inner_text(),'7 笔 · ¥34.87')
        self.assertEqual(set(cards.locator('[data-stage]').evaluate_all('bs=>bs.map(b=>b.dataset.stage)')),
            {'合计','未发货退款','已发货全额退款','已发货部分退款','已收货全额退款','已收货部分退款'})
        cards.locator('[data-stage="未发货退款"]').click()
        self.report_row('B-1')
        self.assertIn('2 笔 · 关联 2 单',p.locator('#analysisCount').inner_text())
        self.assertCountEqual([r['售后编号'] for r in self.export_rows()],['A-1','B-1'])

        p.locator('.tabs [data-tab=refundstages]').click()
        self.report_row('店铺b','合计')
        p.locator('#shop').click()
        p.locator(f'#shopmenu input[value="{self.b}"]').uncheck()
        p.locator('#shopsDone').click()
        p.locator('#body').get_by_text('店铺b',exact=True).first.wait_for(state='hidden')
        self.assertEqual(total.inner_text(),'6 笔 · ¥27.10')
        rows=self.export_rows()
        self.assertEqual({(r['店铺'],r['退款成功日']) for r in rows},{('店铺a',success)})
        self.assertEqual({r['退款分类']:(r['退款笔数'],r['退款订单数'],r['售后金额（元）']) for r in rows},
            {'合计':('6','5','27.10'),'未发货退款':('1','1','12.01'),'已发货全额退款':('1','1','2.02'),
             '已发货部分退款':('1','1','3.03'),'已收货全额退款':('1','1','4.04'),'已收货部分退款':('2','1','6.00')})
        cards.locator('[data-stage="已收货部分退款"]').click()
        self.report_row('A-6')
        self.assertIn('2 笔 · 关联 1 单',p.locator('#analysisCount').inner_text())
        self.assertEqual({r['售后编号']:r['累计退款本金（元）'] for r in self.export_rows()},
                         {'A-5':'5.05','A-6':'6.00'})

    def test_refund_row_and_same_order_subsidies_cross_dates(self):
        p=self.page
        sold,success,posted=self.analysis()
        p.set_viewport_size(dict(width=375,height=812))
        self.open(f'page=returns&tab=refundstages&from={success}&to={posted}')
        self.report_row('店铺a',success,'未发货退款').click()
        p.locator('#stageLinks').click()
        claim=self.report_row('A-1')
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        self.assertEqual(claim.locator('td[data-label="已核本金"]').inner_text(),'¥10.00')
        # B-1 has the same order number, A-7 the same stage on a different day.
        row,=self.export_rows()
        self.assertEqual((row['店铺'],row['退款成功日'],row['售后编号']),('店铺a',success,'A-1'))
        self.assertEqual((row['同单券入账（元）'],row['同单退券（元）'],row['同单平台补贴净额（元）']),
                         ('2.01','2.01','4.75'))
        claim.click()
        p.locator('#relatedMarketing').click()
        reverse=self.report_row('退券流水')
        flows=self.export_rows()
        self.assertEqual({(r['订单号'],r['成交日'],r['同单成功售后编号']) for r in flows},{('AA-1',sold,'A-1')})
        self.assertCountEqual([(r['入账日'],r['对账编号'],r['金额（元）']) for r in flows],
            [(sold,'券入账','2.01'),(posted,'退券流水','-2.01'),(posted,'汇入流水','6.00'),(posted,'退回流水','-1.25')])
        reverse.click()
        p.locator('#relatedStages').click()
        claim.wait_for()
        self.assertEqual(self.export_rows(),[row])

    def test_marketing_different_bases_and_drilldown_small_screen(self):
        p=self.page
        _,_,posted=self.analysis()
        p.set_viewport_size(dict(width=390,height=844))
        query=f'page=funds&tab=marketing&shop={self.a}&from={posted}&to={posted}'
        self.open(query)
        day=self.report_row('店铺a',posted)
        cards=p.locator('#analysisSummary')
        self.assertEqual([cards.locator(f'[data-funding={k}] strong').inner_text()
                          for k in ('orders','coupon','subsidy')],['¥3.21','−¥0.78','¥4.75'])
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        self.assertEqual(day.locator('td[data-label="券净额"]').inner_text(),'−¥0.78')
        row,=self.export_rows()
        columns='订单平台优惠 优惠券入账 退款退券 券净额 平台补贴汇入 平台补贴退回 平台补贴净额'
        self.assertEqual([row[c+'（元）'] for c in columns.split()],
                         ['3.21','1.23','2.01','-0.78','6.00','1.25','4.75'])
        day.click()
        p.locator('#marketingOrders').click()
        self.report_row('AA-20')
        self.assertEqual([r['订单号'] for r in self.export_rows()],['AA-20'])
        self.open(query)
        day.click()
        p.locator('#marketingFlows').click()
        self.report_row('退券流水')
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        self.assertCountEqual([r['对账编号'] for r in self.export_rows()],['其他订单','退券流水','汇入流水','退回流水'])
        self.open(query)
        cards.locator('[data-funding=coupon]').click()
        self.report_row('退款退券')
        self.assertCountEqual([r['对账编号'] for r in self.export_rows()],['其他订单','退券流水'])
        self.report_row('退券流水').click()
        p.locator('#sourceFlow').click()
        p.locator('#heads').get_by_text('入账日期').wait_for(state='attached')
        self.report_row('退券流水','退款退优惠券')
        raw,=self.export_rows()
        self.assertEqual((raw['入账日期'],raw['对账编号'],raw['金额（元）']),(posted,'退券流水','-2.01'))

    def test_marketing_coverage_is_independent_per_family(self):
        sold,success,_=self.analysis()
        cards=self.page.locator('#analysisSummary')
        for day,values,kind,bid in (
            (sold,['¥2.01','待核','¥6.31'],'coupon','券方向异常'),
            (success,['¥1.23','¥0.00','待核'],'subsidy','补贴方向异常'),
        ):
            with self.subTest(day=day):
                self.open(f'page=funds&tab=marketing&from={day}&to={day}')
                self.assertEqual([cards.locator(f'[data-funding={k}] strong').inner_text()
                                  for k in ('orders','coupon','subsidy')],values)
                cards.locator(f'[data-funding={kind}]').click()
                self.assertIn('待核',self.report_row(bid).inner_text())

    def test_order_checks_search_status_and_cross_shop_evidence(self):
        p=self.page
        sold,_,posted=self.analysis()
        self.open(f'page=funds&tab=orderchecks&from={sold}&to={posted}')
        self.report_row('AA-10')
        p.locator('#query').fill('AA-1')
        self.assertCountEqual([(r['店铺'],r['订单号']) for r in self.export_rows()],
                              [('店铺a','AA-1'),('店铺b','AA-1')])
        self.assertEqual(p.locator('[data-check-status=""] b').inner_text(),'2 单')
        p.locator('[data-check-status="待核"]').click()
        pending,=self.export_rows()
        self.assertEqual((pending['店铺'],pending['订单回款（元）'],pending['回款差额（元）']),('店铺b','',''))
        p.locator('[data-check-status="有差异"]').click()
        checked=self.report_row('店铺a','AA-1','有差异')
        row,=self.export_rows()
        self.assertEqual((row['核对日'],row['订单回款（元）'],row['回款差额（元）']),(sold,'9.50','-0.50'))
        self.assertEqual((row['对照本金（元）'],row['退券扣账（元）'],row['平台补贴净额（元）']),
                         ('10.00','2.01','4.75'))
        principal=checked.locator('td[data-label="对照本金"]')
        self.assertFalse(principal.is_visible())
        p.locator('#showCheckDetails').check()
        self.assertTrue(principal.is_visible())
        checked.click()
        p.locator('#relatedStages').click()
        claim=self.report_row('A-1')
        self.assertEqual([r['售后编号'] for r in self.export_rows()],['A-1'])
        claim.click()
        p.locator('#relatedOrderCheck').click()
        checked.wait_for()
        self.assertEqual(self.export_rows(),[row])
        checked.click()
        p.locator('#relatedCash').click()
        self.report_row('回款差异')
        flows=self.export_rows()
        self.assertEqual({(r['店铺'],r['订单号']) for r in flows},{('店铺a','AA-1')})
        self.assertEqual({r['入账日期'] for r in flows},{sold,posted})

    def test_daily_check_action_uses_shop_and_deal_day(self):
        p=self.page
        sold,_,posted=self.analysis()
        p.set_viewport_size(dict(width=375,height=812))
        self.open(f'page=funds&tab=marketing&from={sold}&to={posted}')
        self.report_row('店铺a',sold).click()
        p.locator('#dayOrderChecks').click()
        self.report_row('AA-2')
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        rows=self.export_rows()
        self.assertEqual({(r['店铺'],r['核对日']) for r in rows},{('店铺a',sold)})
        self.assertCountEqual([r['订单号'] for r in rows],['AA-1','AA-2','AA-3','AA-4','AA-5'])
        p.locator('[data-check-status="已核对"]').click()
        self.assertEqual([r['订单号'] for r in self.export_rows()],['AA-2'])
        p.locator('[data-check-status="待回款"]').click()
        self.assertCountEqual([r['订单号'] for r in self.export_rows()],['AA-3','AA-4','AA-5'])

    def test_subsidy_without_order_only_links_to_original_cash(self):
        p=self.page
        sold,_,posted=self.analysis()
        self.open(f'page=funds&tab=marketing&from={sold}&to={posted}')
        p.locator('#missingOrders').click()
        missing=self.report_row('无单补贴')
        self.assertIn('未关联 1 笔',p.locator('#analysisCount').inner_text())
        row,=self.export_rows()
        self.assertEqual((row['店铺'],row['订单号'],row['金额（元）']),('店铺b','','2.22'))
        p.locator('#missingOrders').click()
        self.report_row('退券流水')
        p.locator('#missingOrders').click()
        p.locator('#missingOrders[aria-pressed=true]').wait_for()
        self.assertEqual(self.export_rows(),[row])
        missing.click()
        self.assertEqual(p.locator('#relatedOrderCheck').count(),0)
        p.locator('#sourceFlow').click()
        p.locator('#heads').get_by_text('入账日期').wait_for(state='attached')
        raw,=self.export_rows()
        self.assertEqual((raw['店铺'],raw['入账日期'],raw['对账编号']),('店铺b',sold,'无单补贴'))

    def test_unverified_funds_and_refunds_do_not_become_zero(self):
        p=self.page
        _,success,posted=self.analysis()
        self.open(f'page=funds&tab=marketing&from={success}&to={posted}')
        cards=p.locator('#analysisSummary')
        self.assertEqual(cards.locator('[data-funding=orders] strong').inner_text(),'¥11.22')
        for key in ('coupon','subsidy'):
            self.assertEqual(cards.locator(f'[data-funding={key}] strong').inner_text(),'待核')
        rows={r['日期']:r for r in self.export_rows() if r['店铺']=='店铺b'}
        for column in ('券净额（元）','平台补贴净额（元）'):
            self.assertEqual(rows[success][column],'0.00')
            self.assertEqual(rows[posted][column],'')
        self.open(f'page=returns&tab=refundstages&from={posted}&to={posted}')
        self.report_row('店铺b','待核')
        self.assertIn('已核本金 待核',cards.locator('[data-stage="合计"]').inner_text())
        pending,=[r for r in self.export_rows() if r['退款分类']=='待核']
        self.assertEqual((pending['售后金额（元）'],pending['已核本金（元）'],pending['退券扣账（元）']),
                         ('8.00','',''))
        p.locator('#stageZero').check()
        self.report_row('店铺b','已收货部分退款')
        self.assertEqual(len(self.export_rows()),14)

    def test_bad_link_must_be_reselected_before_sync(self):
        p=self.page
        for query in ('shop='+'c'*32,'shop='+self.a+'&shop='+'c'*32,'shop='):
            self.open(query)
            self.assertTrue(p.locator('#sync').is_disabled())
            p.evaluate('syncDialog()')
            self.assertFalse(p.locator('#dialog').is_visible())
            p.locator('[data-go="profit"]').first.click()
            self.assertTrue(p.locator('#sync').is_disabled())
        p.locator('#shop').click()
        p.locator('#shopmenu input').last.check()
        p.locator('#shopsDone').click()
        self.assertIn('同步已结束',self.sync('sync/full'))
        self.assertEqual(self.posts,[(self.b,'sync/full')])
        self.open('shop='+self.a)
        p.locator('#sync').click()
        p.evaluate("history.pushState({},'', '/desk?shop=removed');params()")
        p.locator('[data-job="/sync"]').click()
        self.assertEqual(self.posts,[(self.b,'sync/full')])

    def test_old_job_status_cannot_claim_all_evidence_from_six_source_counts(self):
        self.open('shop='+self.a)
        progress=dict(through='2025-05-06',total=6,passed=5,
                      rows=[dict(label=key,days=6) for key in ('交易','成交','资金','退款','推广','流量')])
        response=dict(ok=False,busy=False,revision=3,failed=['历史补采'],
                      notices=['六项摘要','退款扣账缺 1 天。已确认利润 5 天。'],sourceProgress=progress)
        self.page.route('**/shop/*/status',lambda route:route.fulfill(json=response))
        self.page.locator('#sync').click()
        jobs=self.page.locator('#jobs')
        jobs.get_by_text('退款扣账缺 1 天',exact=False).wait_for()
        self.assertNotIn('历史已采全',jobs.inner_text())
        self.assertIn('上次任务部分完成',jobs.inner_text())
        jobs.locator('summary').click()
        self.assertIn('历史补采',jobs.inner_text())
        self.assertIn('5 / 6',jobs.inner_text())

    def test_removing_selected_shop_does_not_redirect_to_all(self):
        self.open('shop='+self.a)
        self.rows=self.rows[1:]
        with self.page.expect_navigation():
            self.page.evaluate('checkUpdates()')
        self.page.get_by_text('当前店铺不可用',exact=True).wait_for()
        self.assertTrue(self.page.locator('#sync').is_disabled())
        self.assertEqual(self.posts,[])

    def test_viewer_cannot_start_a_sync(self):
        self.role='viewer'
        self.open()
        self.assertFalse(self.page.locator('#sync').is_visible())
        self.page.evaluate('syncDialog()')
        self.assertFalse(self.page.locator('#dialog').is_visible())
        self.assertEqual(self.posts,[])

    def test_mobile_all_shops_and_poll_recovery(self):
        self.page.set_viewport_size({'width':390,'height':850})
        self.role='operator'
        self.failures={self.a:1}
        self.open()
        self.assertIn('同步已结束',self.sync('sync'))
        self.assertEqual(self.posts,[(self.a,'sync'),(self.b,'sync')])
        self.assertGreaterEqual(self.polls[self.a],2)

    def test_poll_failure_is_not_success(self):
        self.failures={self.a:10,self.b:10}
        self.open()
        self.assertIn('尚未确认',self.sync('sync/repair'))
        self.assertEqual(self.page.locator('#jobs').inner_text().count('状态读取失败'),2)
        self.assertEqual(len(self.posts),2)

    def test_stale_status_is_not_success(self):
        self.stale.add(self.b)
        self.open()
        self.assertIn('尚未确认',self.sync('sync'))
        self.assertIn('尚未读到本次同步结果',self.page.locator('#jobs').inner_text())
        self.assertEqual(self.polls[self.b],3)
        self.assertEqual(len(self.posts),2)

    def test_hung_status_times_out_without_duplicate_post(self):
        self.open('shop='+self.a)
        # Complete the fake request only on abort. Leaving a route callback
        # unresolved would leak one Playwright task per retry.
        self.page.evaluate("""() => {
          const prior=window.setTimeout,request=window.fetch;
          let sent=false;
          window.hungPolls=0;
          window.fetch=(url,options)=>{
            if(options?.method==='POST')sent=true;
            if(sent&&String(url).endsWith('/status')){
              window.hungPolls++;
              return new Promise((_,reject)=>{
                const signal=options.signal;
                signal.addEventListener('abort',()=>reject(signal.reason),{once:true});
              });
            }
            return request(url,options);
          };
          window.setTimeout=(fn,ms,...args)=>prior(fn,sent&&ms===15000?300:ms,...args);
        }""")
        self.assertIn('尚未确认',self.sync('sync'))
        self.assertIn('状态读取超时',self.page.locator('#jobs').inner_text())
        self.assertEqual(self.posts,[(self.a,'sync')])
        self.assertEqual(self.page.evaluate('window.hungPolls'),3)

    def test_desk_columns_preserve_units_zeros_and_missing_series(self):
        p = self.page
        p.emulate_media(reduced_motion='reduce')
        end = dt.datetime.now(ledger.TZ).date()
        dates = [str(end - dt.timedelta(days=i)) for i in (5, 4, 3, 2, 1)]
        self.days = [dict(day=day, income=1234, spend=0, gmv=1200, success=410, adNet=222,
                          uv=20, pv=50, reportedOrders=3, cash=0, profit=v, profitConfirmed=i!=4)
                     for i, (day, v) in enumerate(zip(dates, (200, -100, 0, None, 999)))]
        self.days[1]['income'] = None
        self.open(f'page=sales&shop={self.a}&from={dates[0]}&to={dates[-1]}')
        slots, tip = p.locator('#chart .plot-day'), p.locator('#tip')
        self.assertEqual(p.locator('#trend').input_value(), 'gmv,success')
        p.select_option('#trend', 'income,spend')
        self.assertEqual(slots.count(), 5)
        self.assertEqual(slots.nth(1).locator('.plot-bar').count(), 1)
        self.assertEqual(slots.nth(1).locator('.zero').evaluate('e=>e.style.gridColumnStart'), '2')
        slots.nth(1).hover()
        self.assertIn('—', tip.inner_text())
        self.assertIn('¥0.00', tip.inner_text())
        for key, labels in [('income,spend', ('¥12.34', '¥0.00')), ('gmv,success', ('¥12.00', '¥4.10')),
                            ('orders', ('支付单数 3',)), ('uv,pv', ('访客数 UV 20', '浏览量 PV 50')),
                            ('adNet,spend', ('¥2.22', '¥0.00')), ('cash', ('¥0.00',))]:
            p.select_option('#trend', key)
            self.assertEqual(slots.first.locator('.plot-bar').count(), len(labels))
            for label in labels:
                self.assertIn(label, slots.first.get_attribute('aria-label'))
        p.select_option('#trend', 'profit')
        self.assertEqual(p.locator('.plot-bar').count(), 3)
        self.assertEqual(slots.nth(2).locator('.zero').count(), 1)
        pos, neg, zero = p.locator('.plot-bar').evaluate_all(
            'els=>els.map(e=>{const r=e.getBoundingClientRect();return [r.top,r.bottom,r.height]})')
        self.assertAlmostEqual(pos[1], neg[0], delta=.1)
        self.assertAlmostEqual(pos[2], 2 * neg[2], delta=.1)
        self.assertAlmostEqual(zero[0] + zero[2]/2, neg[0], delta=.1)
        slots.nth(1).click()
        self.assertIn('−¥1.00', tip.inner_text())
        p.locator('#chart').press('End')
        self.assertIn('—', tip.inner_text())
        self.assertNotIn('9.99', tip.inner_text())
        self.assertEqual(self.posts, [])

    def test_desk_columns_many_stores_scroll_and_keyboard_dates(self):
        p = self.page
        p.set_viewport_size(dict(width=320, height=750))
        p.emulate_media(reduced_motion='reduce')
        today = dt.datetime.now(ledger.TZ).date()
        dates = [str(today - dt.timedelta(days=i)) for i in reversed(range(90))]
        self.rows = [dict(id=c*32, label='合成店铺'+c, status='ready') for c in 'abcdefg']
        self.days = [dict(day=d, income=101) for d in dates]
        self.open(f'page=compare&from={dates[0]}&to={dates[-1]}')
        chart = p.locator('#chart')
        self.assertEqual(chart.locator('.plot-day').count(), 90)
        self.assertEqual(chart.locator('.plot-bar').count(), 90*6)
        self.assertTrue(chart.evaluate('e=>e.scrollWidth>e.clientWidth'))
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        self.assertEqual(chart.locator('.plot-bars').first.evaluate('e=>getComputedStyle(e).animationName'), 'none')
        for key, day in [('Home', dates[0]), ('End', dates[-1]), ('ArrowLeft', dates[-2])]:
            chart.press(key)
            text = p.locator('#tip').inner_text()
            self.assertIn(day, text)
            self.assertIn('其余 2 家', text)
            self.assertIn('¥2.02', text)
            self.assertTrue(chart.evaluate("""e=>{
                const slot=e.querySelector('.selected').getBoundingClientRect()
                return slot.left >= e.querySelector('.plot-scale').getBoundingClientRect().right-1
                    && slot.right <= e.getBoundingClientRect().right+1
            }"""))
        chart.press('Escape')
        self.assertTrue(p.locator('#tip').is_hidden())
        p.select_option('#trend', 'gmv')
        self.assertEqual(chart.locator('.plot-bar').count(), 0)
        self.assertIn('暂无完整数据', p.locator('.plot-empty').inner_text())
        self.assertNotRegex(chart.inner_html(), 'NaN|Infinity')

    def test_pending_day_facts_do_not_look_like_profit_or_link_members_to_owner_costs(self):
        import reconciliation_rules
        import test_accounting_rules
        import profit_calc
        p=self.page
        p.set_viewport_size(dict(width=360,height=800))
        today=dt.datetime.now(ledger.TZ).date()
        d,e=[str(today-dt.timedelta(days=i)) for i in (2,1)]
        self.rules=reconciliation_rules.catalog()
        example=test_accounting_rules.DailyPolicy()
        self.days=[dict(example.sample(),day=d,profit=None,adReport=101,adDelta=-1,gaps=['推广支出差异']),
                   dict(example.sample(),day=e,profit=None,cost=None,missingCostOrders=1,beforeCost=720,
                        gaps=[profit_calc.ORDER_COST_GAP])]
        self.days[0]['available']['ads']=False
        for day in self.days:reconciliation_rules.certify(day,str(today))
        for self.role in ('owner','viewer'):
            self.open(f'page=profit&tab=profits&shop={self.a}&from={d}&to={e}')
            panel=p.locator('#profitReview')
            self.assertEqual(panel.locator('.profit-reference').count(),2)
            for text in ('仅缺 1 单商品成本','扣商品成本前余额 ¥7.20','账户少 ¥0.01','未计入利润'):
                self.assertIn(text,panel.inner_text())
            self.assertNotIn('¥2.20',p.locator('#view').inner_text())
            if self.role=='owner':
                url=panel.locator('.profit-gap a[href*="tab=orders"]').get_attribute('href')
                self.assertIn('shop='+self.a,url)
                self.assertIn('page=costs',url)
                self.assertIn('from='+e,url)
                self.assertNotIn('tab=missing',panel.inner_html())
            else:
                self.assertNotIn('page=costs',panel.inner_html())
                self.assertIn('tab=orderMargin',panel.inner_html())
            self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))

    def test_rules_and_blockers_link_to_the_selected_shop_and_day(self):
        import reconciliation_rules
        p=self.page
        p.set_viewport_size(dict(width=360,height=800))
        d=str(dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=1))
        self.rules=reconciliation_rules.catalog()
        self.days=[dict(day=d,profitConfirmed=False,gaps=['支付与成交凭据待核'],accounting=dict(
            state='blocked',paymentBasis='unverified',stops=[
                dict(kind='collect',domain='payment',reason='营销优惠待核，剩余 13 笔'),
                dict(kind='owner',domain='care',reason='退货回收价值和额外成本未登记')]))]
        self.open(f'page=profit&tab=profits&shop={self.a}&from={d}&to={d}')
        panel=p.locator('#profitReview')
        for text in ('同步补采','需商家补充','剩余 13 笔'):
            self.assertIn(text,panel.inner_text())
        for tab in ('payments','care'):
            url=panel.locator(f'.profit-gap a[href*="tab={tab}"]').get_attribute('href')
            self.assertIn('shop='+self.a,url)
            self.assertIn('from='+d,url)
            self.assertIn('to='+d,url)
        panel.locator('#accountRules summary').click()
        self.assertIn('未成团退款不计收入',panel.inner_text())
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        self.assertFalse(self.posts)

    def refund_types(self, snapshot='test', *, accrual=None):
        day, prior = (str(dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=n)) for n in (1, 2))
        self.days = [dict(day=day, gaps=[], available=dict(refunds=True), refundCases=3,
                          refundOrders=2, detailRefund=687)]
        fields = ('归档日 售后编号 订单号 SKU 商品件数 售后金额¥ 商家退款扣账¥ 退券扣账¥ '
                  '平台承担¥ 类型 状态 售后原因 同单售后数 部分退款 核验 申请日 完成日').split()

        def claim(ref, sn, kind, amount, debit, coupon):
            return [day, ref, sn, 'blue', 1, amount, debit, coupon, None, kind, '退款成功',
                    '包装', 1, None, None, prior, day]

        rows = [claim('r1','same','未发货退款',340,300,40), claim('r2','same','退款',300,300,0),
                claim('r3','other','退款',47,None,None), claim('closed','other','退款',6700,0,0),
                claim('old','other','退款',3500,0,0)]
        rows[-2][10] = '退款关闭'
        rows[-1][0] = rows[-1][16] = prior
        if accrual is not None:
            fields.append('应收冲减¥')
            self.days[0]['receivableRefund']=47
            for r in rows:
                r.append(accrual if r[1]=='r3' else None)
        self.page.route('**/desk/returns',lambda route:route.fulfill(json=dict(
            snapshot=snapshot, fields=fields, rows=rows)))
        return rows

    def test_refund_type_totals_click_exact_filter_and_export(self):
        self.refund_types()
        self.open('page=returns&tab=returns')
        p=self.page
        panel=p.locator('#refundTypes')
        panel.wait_for()
        self.assertEqual(p.locator('#body tr[data-row]').count(),8)
        total=panel.locator('tr').filter(has_text='成功退款合计').inner_text()
        for value in ('6 笔','4 单','¥13.74','¥12.00','¥0.80','2 笔'):
            self.assertIn(value,total)
        panel.get_by_role('button',name='退款',exact=True).click()
        self.assertEqual(len(self.export_rows()),4)
        self.assertNotIn('未发货退款',p.locator('#body').inner_text())
        self.assertNotIn('退款关闭',p.locator('#body').inner_text())
        p.locator('#query').fill('店铺a')
        self.assertEqual(p.locator('#body tr[data-row]').count(),2)
        panel.get_by_role('button',name='未发货退款',exact=True).click()
        self.assertEqual(p.locator('#body tr[data-row]').count(),1)
        panel.get_by_role('button',name='全部售后',exact=True).click()
        self.assertEqual(p.locator('#body tr[data-row]').count(),4)
        with p.expect_download() as download:
            panel.get_by_role('button',name='导出汇总').click()
        data=list(csv.DictReader(io.StringIO(download.value.path().read_text(encoding='utf-8-sig'))))
        self.assertEqual(len(data),3)
        total=next(r for r in data if r['退款类型']=='成功退款合计')
        self.assertEqual((total['退款笔数'],total['涉及订单数'],total['售后金额（元）']),('6','4','13.74'))
        self.assertEqual(total['扣账待核笔数'],'2')

    def test_refund_types_separate_receivable_offsets_from_posted_debits(self):
        self.refund_types(accrual=47)
        self.open('page=returns&tab=returns&shop='+self.a)
        panel=self.page.locator('#refundTypes')
        panel.wait_for()
        self.assertIn('不会重复扣减',panel.inner_text())
        self.assertNotIn('部分日期待核',panel.inner_text())
        with self.page.expect_download() as download:
            panel.get_by_role('button',name='导出汇总').click()
        data=list(csv.DictReader(io.StringIO(download.value.path().read_text(encoding='utf-8-sig'))))
        total=next(r for r in data if r['退款类型']=='成功退款合计')
        self.assertEqual([total[k] for k in ('售后金额（元）','已见商家扣账（元）','已见退券扣账（元）',
                                            '应收冲减（元）','扣账待核笔数')],['6.87','6.00','0.40','0.47','0'])

    def test_refund_types_wrong_offset_must_not_clear_missing_debit(self):
        self.refund_types(accrual=46)
        self.open('page=returns&tab=returns&shop='+self.a)
        panel=self.page.locator('#refundTypes')
        panel.wait_for()
        self.assertIn('部分日期待核',panel.inner_text())
        self.assertIn('待核部分未按零计入',panel.inner_text())
        self.assertNotIn('不会重复扣减',panel.inner_text())

    def test_refund_types_mobile_missing_values_incomplete_coverage_and_filtered_order(self):
        p=self.page
        rows=self.refund_types()
        rows[0][9]='<img src=x onerror=alert(1)>'
        rows[1][9]=None
        rows[1][5]=None
        self.days[0]['available']['refunds']=False
        p.set_viewport_size({'width':390,'height':850})
        self.open('page=returns&tab=returns&shop='+self.a+'&sn=same')
        panel=p.locator('#refundTypes')
        panel.wait_for()
        self.assertIn('仅统计已采',panel.inner_text())
        self.assertIn('类型未提供',panel.inner_text())
        self.assertIn('—',panel.inner_text())
        self.assertIn('2 笔',panel.locator('tr').filter(has_text='成功退款合计').inner_text())
        self.assertNotIn('店铺b',p.locator('#body').inner_text())
        self.assertFalse(panel.locator('img').count())
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))

    def test_refund_types_reject_snapshot_change(self):
        self.refund_types('stale')
        self.open('page=returns&tab=returns&shop='+self.a)
        self.page.locator('#results .empty').filter(has_text='售后明细与汇总版本不同').wait_for()
        self.assertFalse(self.page.locator('#refundTypes').count())
        self.assertTrue(self.page.locator('#fresh').is_visible())

    def test_owner_review_keeps_scope_and_shows_reason_specific_evidence(self):
        p=self.page
        p.set_viewport_size({'width':390,'height':850})
        day=str(dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=1))
        self.days=[dict(day=day,profit=None,profitConfirmed=False,gaps=['2 件缺成本'],
                        available=dict(refunds=True,debits=True,bills=True),refundCases=2,
                        refundOrders=1,debited=600,refundCoupon=40,detailRefund=640)]
        r=[day,'r1','order-1','blue',1,340,300,40,None,'退款','退款成功','包装破损',2,None,None,day,day]
        self.items=dict(snapshot='test',items=dict(rows=[]),catalog=dict(rows=[]),
                        returns=dict(rows=[r,[day,'r2',*r[2:5],300,300,0,*r[8:]]]))
        self.open('page=profit&shop='+self.a)
        p.locator('#profitReview').get_by_text('查看成本').click()
        p.wait_for_url('**tab=costGaps**')
        self.assertIn('shop='+self.a,p.url)
        p.goto('http://offline.invalid/desk?page=returns&tab=causes&shop='+self.a)
        p.locator('#body tr[data-row]').first.wait_for()
        summary=p.locator('#reasonReview').inner_text()
        for value in ('包装破损','2 笔','1 单','blue','¥6.00','¥0.40'):
            self.assertIn(value,summary)
        self.assertNotIn('店铺b',summary)
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        p.locator('#body tr[data-row]').first.click()
        self.assertIn('order-1',p.locator('#details').inner_text())
        p.locator('#details [data-claim-order]').first.click()
        self.assertIn('sn=order-1',p.url)
        self.assertIn('shop='+self.a,p.url)

    def test_reason_totals_need_complete_and_matching_evidence(self):
        p=self.page
        today=dt.datetime.now(ledger.TZ).date()
        day,prior=[str(today-dt.timedelta(days=n)) for n in (1,2)]
        self.days=[dict(day=day,gaps=[],available=dict(refunds=True,debits=True,bills=True),
                        refundCases=1,refundOrders=1,debited=301,refundCoupon=0),
                   dict(day=prior,gaps=[],available=dict(refunds=True),refundCases=0,refundOrders=0)]
        r=[day,'r','one','blue',1,300,300,0,None,'退款','退款成功','包装破损',1,None,None,day,day]
        self.items=dict(snapshot='test',items=dict(rows=[]),catalog=dict(rows=[]),returns=dict(rows=[r]))
        url='http://offline.invalid/desk?page=returns&tab=causes&shop='+self.a
        p.goto(url)
        summary=p.locator('#reasonReview')
        self.assertIn('上个等长周期',summary.inner_text())
        self.assertIn('0 笔',summary.inner_text())
        self.assertNotIn('¥3.00',summary.inner_text())
        self.assertIn('扣账或分摊待核',p.locator('#body').inner_text())
        self.days[0]['refundCases']=2
        p.reload()
        self.assertIn('已采样本',summary.inner_text())
        self.assertNotIn('100.00%',summary.inner_text())
        self.items['snapshot']='later'
        p.reload()
        p.locator('#results .empty').filter(has_text='售后明细与汇总版本不同').wait_for()
        self.assertEqual(summary.count(),0)

    def test_independent_receipts_show_zero_without_altering_daily_reference(self):
        p=self.page
        p.set_viewport_size({'width':390,'height':850})
        now=dt.datetime.now(ledger.TZ).date()
        a,b=[str(now-dt.timedelta(days=n)) for n in (3,2)]
        proof=dict(day=a,orders=2,buyer=200,coupon=40,total=240,reported=227)
        paid=dict(verified=False,verification='settled',settlementVerified=True,settledReceipts=proof,
                  paidOrders=2,reportedOrders=2,amountDelta=13,orderDelta=0,paidAmount=240,
                  reportedAmount=227,receiptDelta=0,reason='买家回款与平台券入账均相符')
        self.days=[dict(day=a,payment=paid,available=dict(paymentProof=True),
                        accounting=dict(paymentBasis='settlement'),income=240,profitConfirmed=True,profit=200,gaps=[]),
                   dict(day=b,payment=dict(paid,settlementVerified=False,amountDelta=15),gaps=[])]
        self.open(f'page=sales&shop={self.a}&from={a}&to={a}')
        info=p.locator('#info')
        self.assertIn('2 笔订单',info.inner_text())
        self.assertIn('回款差额 ¥0.00',info.inner_text())
        self.assertNotIn('待核部分',info.inner_text())
        p.locator('#showPayments').click()
        details=p.locator('#paymentDetails').inner_text()
        for text in ('日报 ¥2.27','明细 ¥2.40','买家回款','已确认利润 ¥2.00','回款差额 ¥0.00'):
            self.assertIn(text,details)
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        self.open(f'page=sales&shop={self.a}&from={a}&to={b}')
        self.assertIn('1 天的日报和订单金额不同',info.inner_text())
        self.assertIn('明细高出 ¥0.15',info.inner_text())
        self.assertNotIn('¥0.28',info.inner_text())
        # The day's booked amount can differ from its payment total. A
        # verified reversal is never rendered as a positive receipt.
        paid.update(sameDay=1,laterDeals=1,priorPaid=0,sameDayAmount=120,laterDealsAmount=120,
                    priorPaidAmount=0,reason='未发货全退冲销 ¥1.20，不计回款')
        proof.update(orders=1,buyer=0,coupon=0,total=120,reversed=120,bridge={'sameDay':{'voidOrders':1}})
        self.days[0].update(income=120,detailOrders=1)
        self.open(f'page=sales&shop={self.a}&from={a}&to={a}')
        self.assertIn('回款及全退冲销差额 ¥0.00',info.inner_text())
        p.locator('#showPayments').click()
        self.assertIn('未发货全退冲销 ¥1.20',p.locator('#paymentDetails').inner_text())
        proof['reversed']=119
        self.open(f'page=sales&shop={self.a}&from={a}&to={b}')
        self.assertIn('2 天的日报和订单金额不同',info.inner_text())

    def test_receipt_verified_days_in_long_mobile_overview_and_mixed_alert(self):
        p=self.page
        now=dt.datetime.now(ledger.TZ).date()
        scope=[str(now-dt.timedelta(days=n)) for n in range(89,0,-1)]
        self.days=[dict(day=d,gmv=240,reportedOrders=2,income=240,profitConfirmed=True,
                        profit=200,audit='核心核验通过',gaps=[]) for d in scope]
        for i in (1,24,49,78):
            row=self.days[i]
            receipts=dict(day=row['day'],orders=2,buyer=200,coupon=40,total=240,reported=227)
            row.update(gmv=227,accounting=dict(paymentBasis='settlement'),available=dict(paymentProof=True),
                payment=dict(verified=False,verification='settled',settlementVerified=True,settledReceipts=receipts,
                    paidOrders=2,reportedOrders=2,amountDelta=13,orderDelta=0,paidAmount=240,reportedAmount=227,
                    receiptDelta=0,reason='买家回款与平台券入账均相符'))
        query=f'shop={self.a}&from={scope[0]}&to={scope[-1]}'
        p.route('**/desk/summary',lambda route:route.fulfill(json=released_summary(self.days)))
        for width in (390,1366):
            p.set_viewport_size({'width':width,'height':850})
            self.open(query)
            self.assertEqual(p.locator('#info').inner_text(),'')
            self.assertIn('178.00',p.locator('[data-metric=profit]').first.inner_text())
            self.open(query+'&page=sales')
            self.assertIn('8 笔订单',p.locator('#info').inner_text())
            self.assertIn('回款差额 ¥0.00',p.locator('#info').inner_text())
        # Corrupt one piece of evidence without changing the other three days.
        self.days[24]['payment']['settledReceipts']['coupon']-=1
        self.open(query)
        self.assertFalse(p.locator('#view [data-metric]').count())
        self.open(query+'&page=sales')
        info=p.locator('#info').inner_text()
        self.assertIn('1 天的日报和订单金额不同',info)
        self.assertIn('明细高出 ¥0.13',info)
        self.assertNotIn('¥0.52',info)

    def test_missing_order_message_distinguishes_dates_and_stores(self):
        now=dt.datetime.now(ledger.TZ).date()
        dates=[str(now-dt.timedelta(days=n)) for n in (5,4,3)]
        self.days=[dict(day=d,orderSource='交易日报',gaps=['缺订单报表']) for d in dates]
        query=f'page=sales&from={dates[0]}&to={dates[-1]}'
        info=self.page.locator('#info')
        self.open(query+'&shop='+self.a)
        self.assertIn(f'{dates[0]} 至 {dates[-1]} 共 3 天',info.inner_text())
        self.assertNotIn('个店铺日',info.inner_text())
        self.days[1]['orderSource']='订单明细'
        self.open(query+'&shop='+self.a)
        self.assertIn('2 天',info.inner_text())
        self.assertNotIn(' 至 ',info.inner_text())
        self.open(query)
        self.assertIn('4 条店铺日报',info.inner_text())

    def test_payment_difference_resolved_single_and_mixed_stores(self):
        p=self.page
        p.set_viewport_size({'width':390,'height':850})
        date=dt.datetime.now(ledger.TZ).date()
        a,b=[str(date-dt.timedelta(days=n)) for n in (2,1)]
        verified=dict(verified=True,orderDelta=0,reportedOrders=2,paidOrders=2,reportedAmount=277,paidAmount=240,
                      amountDelta=-37,goodsTotal=290,multiDiscount=5,thresholdDiscount=8,marketingDiscount=37,remainingDelta=0)
        self.days=[dict(day=a,payment=verified,profitConfirmed=True,profit=187,gaps=[]),
                   dict(day=b,payment=dict(verified,verified=False,amountDelta=12,paidAmount=289),profitConfirmed=False,
                        profitPendingReason='退款金额待核',gaps=[])]
        self.open(f'page=sales&shop={self.a}&from={a}&to={a}')
        self.assertIn('1 天的订单已对平',p.locator('#info').inner_text())
        self.assertNotIn('店铺日',p.locator('#info').inner_text())
        p.locator('#showPayments').click()
        panel=p.locator('#paymentDetails')
        for t in ('¥0.37','已对平 ¥0.00','已确认利润 ¥1.87','满件折扣 ¥0.05','满减 ¥0.08'):
            self.assertIn(t,panel.inner_text())
        self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
        url=panel.locator('a').first.get_attribute('href')
        self.assertIn('shop='+self.a,url)
        self.assertIn('from='+a,url)
        p.locator('#showPayments').click()
        self.assertTrue(panel.is_hidden())
        self.open(f'page=sales&from={a}&to={b}')
        self.assertIn('2 家店共涉及 1 天',p.locator('#info').inner_text())
        self.assertIn('明细高出 ¥0.24',p.locator('#info').inner_text())
        p.locator('#showPayments').click()
        self.assertIn('退款金额待核',panel.inner_text())
        self.assertEqual(panel.locator('a').count(),4)

    def test_missing_costs_and_only_unshipped_sales_do_not_imply_a_period_loss(self):
        today=dt.datetime.now(ledger.TZ).date()
        days=[str(today-dt.timedelta(days=n)) for n in (3,2,1)]
        self.days=[
            dict(day=days[0],detailOrders=0,income=0,cost=0,spend=45,refund=300,fee=5,other=0,
                 profit=-350,profitConfirmed=True,gaps=[]),
            dict(day=days[1],detailOrders=2,income=600,cost=0,spend=50,refund=500,fee=0,other=100,
                 profit=-50,profitConfirmed=True,gaps=[],exemptOrders=2),
            dict(day=days[2],detailOrders=4,income=1400,cost=None,spend=100,refund=0,fee=0,other=0,
                 profit=None,profitConfirmed=False,gaps=['SKU 成本或件数待核'],missingCostOrders=4)]
        p=self.page
        url=f'page=profit&shop={self.a}&from={days[0]}&to={days[-1]}'
        for width in (1366,390):
            p.set_viewport_size({'width':width,'height':850})
            self.open(url)
            card=p.locator('[data-metric=profit]').first
            self.assertIn('区间经营利润',card.inner_text())
            self.assertEqual(card.locator('strong').inner_text(),'待补成本')
            self.assertIn('4 单缺成本',card.inner_text())
            self.assertNotIn('4.00',card.inner_text())
            self.assertFalse(p.locator('#openDifferences').count())
            review=p.locator('#profitReview')
            self.assertIn('已核 2 天净收支 −¥4.00',review.inner_text())
            self.assertIn('1 天无成交',review.inner_text())
            self.assertIn('2 单，均在发货前全额退款',review.inner_text())
            self.assertEqual(review.locator('[data-go=costs]').get_attribute('data-tab'),'missing')
            self.assertLessEqual(p.evaluate('document.documentElement.scrollWidth'),width)
        card.click()
        p.wait_for_url('**page=profit**')
        self.assertIn('已核日期收支拆解',p.locator('#view').inner_text())
        self.assertIn('待补成本',card.inner_text())
        self.days[2].update(cost=500,profit=800,profitConfirmed=True,gaps=[],missingCostOrders=0)
        self.open(url)
        self.assertEqual(card.locator('strong').inner_text(),'¥4.00')
        self.assertNotIn('净收支',review.inner_text())
        self.assertNotIn('待补成本',card.inner_text())
        self.open(f'page=profit&shop={self.a}&from={days[0]}&to={days[1]}')
        self.assertIn('−¥4.00',card.inner_text())
        self.assertNotIn('待补成本',card.inner_text())

    def test_server_business_date_wins_over_a_slow_client_and_missing_profit_flag(self):
        now=dt.datetime.now(ledger.TZ).date()
        day=str(now-dt.timedelta(days=1))
        self.page.add_init_script('const clock=Date.now;Date.now=()=>clock()-86400000')
        self.days=[dict(day=day,profit=98765,profitConfirmed=False,estimated=True,gaps=[])]
        self.open(f'page=profit&shop={self.a}')
        self.assertEqual(self.page.evaluate('today()'),str(now))
        self.assertNotIn('987.65',self.page.locator('#view').inner_text())
        for date in (day,str(now)):
            self.assertIsNone(self.page.evaluate('day=>profitView({day,profit:123}).profit',date))
        self.assertEqual(self.page.evaluate('day=>profitView({day,profit:0,profitConfirmed:true}).profit',day),0)

    def test_home_withholds_partial_totals_and_profit_keeps_overlapping_reasons(self):
        p=self.page
        today=dt.datetime.now(ledger.TZ).date()
        days=[str(today-dt.timedelta(days=n)) for n in range(89,-1,-1)]
        self.days=[]
        for i,day in enumerate(days):
            gaps=[]
            stops=[]
            if i<11:
                gaps.append('账单与售后待核')
                stops.append(dict(domain='refund',reason=gaps[-1]))
            if 7<=i<16:
                gaps.append('回收价值与额外成本待核')
                stops.append(dict(domain='care',reason=gaps[-1]))
            self.days.append(dict(day=day,gmv=300,income=300,detailOrders=1,cost=100,
                profit=None if gaps else 200,profitConfirmed=not gaps and i<89,estimated=i==89,
                audit='退款扣账待核' if i<11 else '核心核验通过',gaps=gaps,accounting=dict(stops=stops)))
        query=f'shop={self.a}&from={days[0]}&to={days[-2]}'
        blocked={day:['collect.refund'] if i<11 else ['owner.care'] for i,day in enumerate(days[:16])}
        p.route('**/desk/summary',lambda route:route.fulfill(json=released_summary(self.days,blocked=blocked)))
        for width in (360,1366):
            p.set_viewport_size(dict(width=width,height=850))
            self.open(query)
            self.assertIn('经营报表准备中',p.locator('#view').inner_text())
            self.assertNotRegex(p.locator('body').inner_text(),'待核|待补齐|已确认利润小计|¥|查看差额')
            self.assertEqual(p.locator('#view [data-metric],#profitReview,#download,.dc-box,.orbit-hero').count(),0)
            self.assertEqual(p.evaluate('[state.lo,state.hi]'),[days[0],days[-2]])
            self.assertLessEqual(p.evaluate('document.documentElement.scrollWidth'),width)
            self.open(query+'&page=compare')
            self.assertIn('16 天利润待核算，其中 11 天退款待核验，另 5 天退货收支待确认',p.locator('#info').inner_text())
            self.assertIn('已计入 73/89 天',p.locator('[data-metric=profit]').first.inner_text())
            p.locator('#seeProfitGaps').click()
            self.assertEqual(p.locator('#profitReview .profit-gap').count(),16)
            self.assertLessEqual(p.evaluate('document.documentElement.scrollWidth'),width)
        self.open(f'page=compare&from={days[0]}&to={days[-1]}')
        self.assertIn('32 条店铺日报的利润待核算',p.locator('#info').inner_text())
        p.locator('#seeProfitGaps').click()
        self.assertIn('今天尚未结账',p.locator('#profitReview').inner_text())
        self.open(f'page=compare&from={days[0]}&to={days[-2]}')
        self.assertIn('32 条店铺日报的利润待核算',p.locator('#info').inner_text())
        p.locator('#seeProfitGaps').click()
        p.locator('#profitReview').wait_for()
        self.assertIn('未计入利润 · 32 条店铺日报',p.locator('#profitReview').inner_text())
        self.days[0].update(audit='核心核验通过',gaps=['发货状态或全额扣回待核'],
            accounting=dict(stops=[dict(domain='deal',reason='发货状态或全额扣回待核')]))
        self.open(f'page=compare&shop={self.a}&from={days[0]}&to={days[0]}')
        self.assertIn('1 天利润待核算，涉及未发货退款',p.locator('#info').inner_text())
        self.days[0].update(audit='退款 SKU 待核',gaps=[],profit=200,profitConfirmed=True,
                            accounting=dict(stops=[]))
        self.open(f'page=compare&shop={self.a}&from={days[0]}&to={days[0]}')
        self.assertIn('不影响已确认利润',p.locator('#info').inner_text())
        self.assertNotIn('利润待核算',p.locator('#info').inner_text())

    def test_confirmed_profit_subtotal_excludes_estimates_and_unverified_days(self):
        p=self.page
        p.set_viewport_size({'width':390,'height':850})
        today=dt.datetime.now(ledger.TZ).date()
        start,blocked,now=[str(today-dt.timedelta(days=n)) for n in (2,1,0)]
        self.days=[dict(day=start,profit=0,cost=100,income=100,otherGross=33,profitConfirmed=True,gaps=[]),
                   dict(day=blocked,profit=99999,cost=None,income=500,otherGross=200,profitConfirmed=False,
                        gaps=['SKU 成本或件数待核','退款扣账待核','增量与资金流水不一致']),
                   dict(day=now,profit=777,profitConfirmed=False,estimated=True,gaps=[])]
        self.open(f'page=profit&tab=profits&shop={self.a}&from={start}&to={now}')
        card=p.locator('[data-metric=profit]').first
        review=p.locator('#profitReview')
        self.assertIn('已确认利润小计',card.inner_text())
        self.assertEqual(card.locator('strong').inner_text(),'¥0.00')
        self.assertIn('已计入 1/2 天',card.inner_text())
        self.assertNotIn('较上期',card.inner_text())
        self.assertIn('今天尚未结账',review.inner_text())
        self.assertIn('未计入利润 · 1 天',review.inner_text())
        self.assertIn(blocked[5:],p.locator('#info').inner_text())
        self.assertIn('SKU 成本或件数待核',p.locator('#info').inner_text())
        p.locator('#seeProfitGaps').click()
        self.assertIn('待核算',p.locator('[data-metric=cost]').first.inner_text())
        for name,tab in [('查看成本','costGaps'),('查看退款','exceptions'),('查看流水','cash')]:
            link=review.locator('a').filter(has_text=name).get_attribute('href')
            for part in ('tab='+tab,'shop='+self.a,'from='+blocked,'to='+blocked):
                self.assertIn(part,link)
        panel=p.locator('.panel').filter(has_text='利润拆解 · 仅已核部分').first
        panel.locator('summary').click()
        self.assertIn('¥0.33',panel.inner_text())
        self.assertNotIn('¥999.99',p.locator('#view').inner_text())
        review.locator('summary').first.click()
        self.assertIn(start,review.inner_text())
        self.assertLessEqual(p.evaluate('document.documentElement.scrollWidth'),390)
        self.open(f'page=profit&tab=profits&shop={self.a}&from={blocked}&to={blocked}')
        self.assertIn('待核算',card.inner_text())
        self.assertNotIn('¥0.00',card.inner_text())

    def test_payment_and_profit_progress_count_overlapping_reasons_only_once(self):
        import reconciliation_rules
        import test_accounting_rules
        p=self.page
        today=dt.datetime.now(ledger.TZ).date()
        self.rules=reconciliation_rules.catalog()
        self.days=[]
        for i,gaps in enumerate([[],['1 件缺成本'],['补寄日期与额外成本待核'],
                                 ['1 件缺成本','回收价值与额外成本待核']]):
            row=dict(test_accounting_rules.DailyPolicy().sample(),day=str(today-dt.timedelta(days=4-i)))
            if gaps:
                row.update(profit=None,gaps=gaps)
                if '1 件缺成本' in gaps:row.update(cost=None,missingCostOrders=1)
            reconciliation_rules.certify(row,str(today))
            self.days.append(row)
        url=f'page=profit&tab=profits&shop={self.a}&from={self.days[0]["day"]}&to={self.days[-1]["day"]}'
        for w in (1440,360):
            p.set_viewport_size(dict(width=w,height=820))
            self.open(url)
            panel=p.locator('#profitReview')
            self.assertIn('已计入 1/4 天',p.locator('[data-metric=profit]').first.inner_text())
            self.assertIn('支付与成交已核实 4/4 天',panel.locator('.profit-progress').inner_text())
            self.assertIn('计入利润 1/4 天',panel.locator('.profit-progress').inner_text())
            self.assertEqual(panel.locator('.profit-reasons li').count(),3)
            for text in ['商品成本 1 天','补寄日期或成本 1 天','商品成本和退货收支 1 天']:
                self.assertIn(text,panel.locator('.profit-reasons').inner_text())
            self.assertEqual(panel.locator('.profit-gap').count(),3)
            self.assertNotIn('个店铺日',panel.inner_text())
            self.assertLessEqual(p.evaluate('document.documentElement.scrollWidth'),w)

    def test_profit_breakdown_reversals_and_estimates(self):
        p=self.page
        today=str(dt.datetime.now(ledger.TZ).date())
        self.days=[dict(day=today,profit=805,profitConfirmed=False,estimated=True,
                        income=1500,refund=500,cost=200,fee=-5,spend=10,other=-10,gaps=[])]
        self.open('page=profit&tab=profits&shop='+self.a+'&from='+today+'&to='+today)
        panel=p.locator('.panel').filter(has_text='利润拆解').first
        self.assertIn('加 平台净费用冲回',panel.inner_text())
        self.assertIn('预估经营利润',panel.inner_text())
        self.assertIn('¥8.05',panel.inner_text())
        panel.locator('summary').click()
        self.assertIn('不再从利润重复扣减',panel.inner_text())

    def test_today_estimate_and_unconfirmed_history(self):
        p=self.page
        p.set_viewport_size({'width':390,'height':850})
        today=p.evaluate("new Date(Date.now()+28800000).toISOString().slice(0,10)")
        yesterday=str(dt.date.fromisoformat(today)-dt.timedelta(days=1))
        self.days=[dict(day=today,profit=123,profitConfirmed=False,gaps=[],estimated=True),
                   dict(day=yesterday,profit=500,profitConfirmed=False,profitPendingReason='推广待核',gaps=[])]
        self.open('shop='+self.a)
        self.assertFalse(p.locator('#body,[data-metric]').count())
        p.locator('#shortcuts [data-span="今天"]').click()
        p.get_by_text('今天的交易还在进行中',exact=True).wait_for()
        self.assertNotRegex(p.locator('#view').inner_text(),'待核|预估|¥')
        self.open('page=profit&shop='+self.a)
        p.get_by_text('推广待核',exact=True).first.wait_for()
        self.assertNotIn('¥5.00',p.locator('#body').inner_text())
        p.locator('#shortcuts [data-span="今天"]').click()
        p.get_by_text('含预估',exact=True).first.wait_for()
        self.assertIn('¥1.23',p.locator('[data-metric="profit"]').inner_text())

    def test_unpublished_off_sale_product_separate_from_retry_and_units(self):
        p=self.page
        today=dt.datetime.now(ledger.TZ).date()
        last=str(today-dt.timedelta(days=1))
        scope=dict(first=last,through=last,goods=3,adjustments=1,lines=3,published=1,
                   unpublished=1,waiting=True)
        days=[dict(day=last,gaps=[],profit=None,profitConfirmed=False)]
        self.items=dict(snapshot='test',items=dict(rows=[]),returns=dict(rows=[]),catalog=dict(rows=[]),
            traffic=dict(fields='日期 商品ID 商品UV 商品PV 平台支付件数 订单成交件数 差异 订单支付件数 支付日差异 核验'.split(),
                rows=[[last,'123',None,None,None,0,None,0,None,'当前已下架，平台未披露，空值保留']]))
        p.route('**/desk/summary',lambda r:r.fulfill(json=dict(days=days,sync={},signals=[],unposted={},
                snapshot='test',productTraffic=scope)))
        for width in (1440,360):
            p.set_viewport_size(dict(width=width,height=840))
            self.open(f'shop={self.a}&from={last}&to={last}&page=traffic&tab=traffic')
            mark=p.get_by_text('1 个补差价链接不计实物销量',exact=False).first
            mark.wait_for()
            self.assertIn('1 个当前已下架，昨日未披露流量，保留空值',mark.inner_text())
            self.assertIn('昨日部分商品数据待补',mark.inner_text())
            self.assertTrue(p.evaluate('document.documentElement.scrollWidth<=innerWidth'))
            self.assertFalse(self.posts)

    def test_product_click_export_and_free_search(self):
        p=self.page
        today=p.evaluate("new Date(Date.now()+28800000).toISOString().slice(0,10)")
        rows=[[today,'A','7100131','sku11','商品甲','蓝',1,None,None,None,1000],
              [today,'B','22','7100131','商品乙','蓝',1,None,None,None,2000],
              [today,'C','','sku3','未知款','蓝',1,None,None,None,3000]]
        self.items=dict(items=dict(fields='成交日 订单号 商品ID SKU 商品名称 规格 件数 商品总价¥ 买家实付¥ 平台优惠¥ 订单实收¥'.split(),rows=rows),
                        returns=dict(rows=[]),catalog=dict(rows=[]))
        self.open(f'page=products&tab=top&shop={self.a}&from={today}&to={today}')
        p.get_by_text('商品待核',exact=True).first.wait_for()
        self.assertEqual(p.locator('#body tr[data-row]').count(),3)
        p.locator('#body tr').filter(has_text='商品甲').click()
        p.locator('#product-items').click()
        p.locator('#clearMatch').wait_for()
        self.assertEqual(p.locator('#body tr[data-row]').count(),1)
        self.assertIn('商品甲',p.locator('#body').inner_text())
        with p.expect_download() as download:p.locator('#download').click()
        exported=download.value.path().read_text(encoding='utf-8-sig')
        self.assertIn('商品甲',exported)
        self.assertNotIn('商品乙',exported)
        p.locator('#clearMatch').click()
        p.locator('#query').fill('7100131')
        self.assertEqual(p.locator('#body tr[data-row]').count(),2)

    def test_related_order_matches_order_column_and_full_value_only(self):
        p=self.page
        today=p.evaluate("new Date(Date.now()+28800000).toISOString().slice(0,10)")
        self.cash=dict(fields='入账日期 订单号 业务描述'.split(),
            rows=[[today,'AA-100','订单甲'],[today,'AA-1008','同号前缀'],[today,'BB-1','关联 AA-100']])
        self.open(f'page=funds&tab=cash&shop={self.a}&from={today}&to={today}')
        p.locator('#body tr').filter(has_text='订单甲').click()
        p.locator('#relatedCash').click()
        p.locator('#clearMatch').wait_for()
        self.assertEqual(p.locator('#body tr[data-row]').count(),1)
        self.assertIn('订单甲',p.locator('#body').inner_text())

    def test_aftercare_submits_the_visible_source_and_manual_version(self):
        import aftercare
        page=self.page
        today=page.evaluate("new Date(Date.now()+28800000).toISOString().slice(0,10)")
        case=[today,'ref','A','退货待核','退款成功',700,0,None,None,'回收价值与额外成本待核','',4]
        posted=[]
        def care(route):
            if route.request.method=='POST':
                posted.append(route.request.post_data_json)
                return route.fulfill(status=400,json={'error':'原始售后已变化'})
            route.fulfill(json=dict(fields=aftercare.FIELDS,rows=[case],signatures={'ref':'source-v1'}))
        page.route('**/desk/care',care)
        self.open(f'page=returns&tab=care&shop={self.a}&from={today}&to={today}')
        page.locator('#body tr[data-row]').first.click()
        form=page.locator('form.review')
        form.locator('[name=recovery]').fill('1.01')
        form.locator('[name=extra]').fill('0')
        form.locator('[type=submit]').click()
        form.get_by_text('原始售后已变化').wait_for()
        self.assertEqual(len(posted),1)
        self.assertEqual((posted[0]['revision'],posted[0]['signature'],posted[0]['recovery']),(4,'source-v1',101))

    def test_owner_can_override_but_not_undo_implicit_return_defaults(self):
        import aftercare
        page=self.page
        today=str(dt.datetime.now(ledger.TZ).date())
        case=[today,'ref','A','退货或取回','退款成功',700,0,0,0,'按店主规则，回收价值和账单外支出均为 0 元','',2]
        posted=[]
        def care(route):
            if route.request.method=='POST':
                posted.append(route.request.post_data_json)
                return route.fulfill(status=400,json={'error':'合成明细已变'})
            route.fulfill(json=dict(fields=aftercare.FIELDS,rows=[case],signatures={'ref':'source-v2'},
                                    defaulted=['ref'],zeroReturns=True))
        page.route('**/desk/care',care)
        self.open(f'page=returns&tab=care&shop={self.a}&from={today}&to={today}')
        page.locator('#body tr[data-row]').first.click()
        form=page.locator('form.review')
        self.assertIn('默认',form.inner_text())
        self.assertFalse(form.get_by_text('撤销登记').count())
        self.assertEqual(form.locator('[name=recovery]').input_value(),'0.00')
        form.locator('[name=extra]').fill('1.01')
        form.locator('[type=submit]').click()
        form.get_by_text('合成明细已变').wait_for()
        self.assertEqual((posted[0]['revision'],posted[0]['signature'],posted[0]['recovery'],posted[0]['extra']),
                         (2,'source-v2',0,101))

    def test_owner_reship_exception_requires_actual_date_and_never_inherits_original_sale(self):
        import aftercare
        page=self.page
        today=str(dt.datetime.now(ledger.TZ).date())
        case=[today,'r','A','补寄','确认完成补寄',None,None,0,0,'按店主规则，补寄新增成本为 0 元，按申请日展示','',0]
        posted=[]
        def care(route):
            if route.request.method=='POST':
                posted.append(route.request.post_data_json)
                return route.fulfill(status=400,json={'error':'原始凭据有更新'})
            route.fulfill(json=dict(fields=aftercare.FIELDS,rows=[case],signatures={'r':'case-v1'},
                                    defaulted=['r'],zeroReturns=True,zeroReships=True))
        page.route('**/desk/care',care)
        self.open(f'page=returns&tab=care&shop={self.a}&from={today}&to={today}')
        page.locator('#body tr[data-row]').first.click()
        form=page.locator('form.review')
        self.assertIn('默认补寄新增成本为 0 元',form.inner_text())
        self.assertFalse(form.get_by_text('撤销登记').count())
        self.assertFalse(form.locator('[name=recovery]').count())
        self.assertEqual(form.locator('[name=extra]').input_value(),'0.00')
        self.assertEqual(form.locator('[name=day]').input_value(),'')
        form.locator('[name=extra]').fill('7.09')
        form.locator('[type=submit]').click()
        self.assertFalse(posted)
        form.locator('[name=day]').fill(today)
        form.locator('[type=submit]').click()
        form.get_by_text('原始凭据有更新').wait_for()
        self.assertEqual(len(posted),1)
        self.assertEqual((posted[0]['day'],posted[0]['recovery'],posted[0]['extra']),(today,0,709))

    def test_supplement_is_a_single_sku_expense_in_preview_save_and_reopen(self):
        import test_cost_book
        import cost_book
        fixture=test_cost_book.CostCase()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.supplements()
        page=self.page
        def book(route):
            body=route.request.post_data_json if route.request.method=='POST' else None
            route.fulfill(json=cost_book.handle(fixture.folder,1,body))
        page.route('**/desk/costs',book)
        self.open('page=costs&tab=catalog&shop='+self.a)
        row=page.locator('#cbRows tr:has(input[data-sku="s"])')
        self.assertIn('按分计价',row.inner_text())
        self.assertIn('待选计费方式',row.inner_text())
        page.set_viewport_size(dict(width=390,height=844))
        row.locator('[data-cb=set]').click()
        charge=page.locator('#cbEdit select[name=charge]')
        charge.select_option('once')
        price=page.locator('#cbEdit input[name=price]')
        price.fill('15')
        self.assertIn('一次性总成本',page.locator('#cbEdit').inner_text())
        page.locator('#cbEdit [type=submit]').click()
        page.locator('#cbSave').wait_for()
        preview=page.locator('#cbPreview').inner_text()
        self.assertIn('已含在 SKU 一次性成本内',preview)
        self.assertIn('补齐成本 · 2 单',preview)
        self.assertNotIn('30,000',preview)
        self.assertEqual(fixture.costs(),[None,None,None])
        self.assertTrue(page.locator('#dialog').evaluate('e=>e.scrollWidth<=e.clientWidth+1'))
        page.locator('#cbSave').click()
        row.get_by_text('SKU 仅一次',exact=False).wait_for()
        self.assertEqual(fixture.costs(),[1500,None,0])
        row.locator('[data-cb=set]').click()
        self.assertEqual(charge.input_value(),'once')
        self.assertEqual(float(price.input_value()),15)
        charge.select_option('none')
        self.assertFalse(price.is_visible())
        page.keyboard.press('Escape')
        self.assertEqual(fixture.costs(),[1500,None,0])
        page.locator('#cbAll').check()
        page.locator('[data-cb=multi]').click()
        self.assertIn('补差价商品须单独设置成本',page.locator('#toast').inner_text())
        self.assertFalse(page.locator('#cbEdit').is_visible())

    def test_owner_selects_link_denomination_and_can_preview_fee_policy_on_mobile(self):
        import cost_book
        import test_cost_book
        fixture=test_cost_book.CostCase()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(fixture.path)) as db,db:
            db.execute("update p_sale set income=300,goods='定制补运费差价',status='已收货'")
        page=self.page
        page.set_viewport_size(dict(width=390,height=844))
        def book(route):
            body=route.request.post_data_json if route.request.method=='POST' else None
            route.fulfill(json=cost_book.handle(fixture.folder,1,body))
        page.route('**/desk/costs',book)
        self.open('page=costs&tab=catalog&shop='+self.a)
        page.locator('[data-cb=supplementLink]').click(timeout=3000)
        page.locator('#cbEdit input[name=confirmLink]').check()
        page.locator('#cbEdit [type=submit]').click()
        page.locator('#cbSave').wait_for()
        self.assertIn('1 元',page.locator('#cbPreview').inner_text())
        self.assertFalse(fixture.read()['supplementLinks'])
        page.locator('#cbSave').click()
        page.locator('#cbRows').get_by_text('按元计价',exact=False).wait_for()
        self.assertEqual(fixture.read()['supplementLinks'],{'1':{'denomination':100}})
        self.open('page=costs&tab=orders&shop='+self.a)
        self.assertIn('3 元',page.locator('#cbRows').inner_text())
        page.locator('[data-cb=bundleFees]').click()
        page.locator('#cbEdit select[name=mode]').select_option('max')
        page.locator('#cbEdit [type=submit]').click()
        page.locator('#cbSave').wait_for()
        self.assertIn('分别取最高值',page.locator('#cbPreview').inner_text())
        self.assertFalse(fixture.read()['bundleFees'])
        self.assertTrue(page.locator('#dialog').evaluate('e=>e.scrollWidth<=e.clientWidth+1'))

    def test_cost_product_paging_filter_selection_and_shop_switch(self):
        page=self.page
        def product(gid,count):
            return [dict(sku=f'S{gid}-{i}',goods_id=gid,group='id:'+gid,name='商品'+gid,
                         spec=f'{i} 件',missing=0,qty=0,first=None) for i in range(count)]
        catalog=product('A',29)+product('B',3)+product('C',31)
        def book(route):
            key=urlsplit(route.request.url).path.split('/')[2]
            return route.fulfill(json=dict(revision=key,today='2025-01-01',orders=[],versions={},log=[],
                                           catalog=catalog if key==self.a else []))
        page.route('**/desk/costs',book)
        self.open('page=costs&shop='+self.a)
        page.locator('#cbRows').wait_for()
        boxes=page.locator('#cbRows input[data-sku]')
        self.assertEqual(boxes.count(),29)
        boxes.first.check()
        self.assertTrue(page.locator('[data-product-check]').evaluate('e=>e.indeterminate'))
        page.locator('[data-cb=next]').click()
        self.assertEqual(boxes.count(),3)
        page.locator('[data-product-check]').check()
        self.assertIn('4',page.locator('[data-scope=list]').inner_text())
        page.locator('[data-cb=daily]').click()
        self.assertEqual(page.locator('#cbEdit .cb-price').count(),4)
        self.assertEqual(page.locator('#cbEdit .cb-title strong').all_text_contents(),['商品A','商品B'])
        page.keyboard.press('Escape')
        page.locator('[data-cb=set]').first.click()
        self.assertIn('SKU SB-0',page.locator('#cbEdit').inner_text())
        page.keyboard.press('Escape')
        page.locator('[data-cb=next]').click()
        self.assertEqual(boxes.count(),31)
        page.locator('[data-cb=clear]').click()
        page.locator('#cbSearch').fill('商品B')
        self.assertEqual(boxes.count(),3)
        self.assertIn('筛选结果',page.locator('[data-scope=list]').inner_text())
        page.locator('#cbAll').check()
        self.assertEqual(page.locator('#cbRows input[data-sku]:checked').count(),3)
        page.locator('#costShop').select_option(self.b)
        page.locator('#cbTable').get_by_text('暂无记录').wait_for()
        self.assertTrue(page.locator('[data-scope=list]').is_disabled())
        self.assertEqual(page.locator('#cbSelected').inner_text(),'已选 0 项')

    def test_large_export_keeps_whole_products_in_each_file_when_possible(self):
        page=self.page
        catalog=[dict(sku=f'{g}-{i}',goods_id=g,group='id:'+g,name='分组',spec=str(i))
                 for g,size in [('a',1999),('b',3)] for i in range(size)]
        page.route('**/desk/costs',lambda route:route.fulfill(json=dict(
            today='2025-01-01',revision='one',orders=[],versions={},log=[],catalog=catalog)))
        self.open('page=costs&tab=upload&shop='+self.a)
        page.locator('[data-scope=all]').click()
        self.assertEqual(page.locator('[data-part] span').all_text_contents(),
                         ['第 1 批 · 1999 个 SKU','第 2 批 · 3 个 SKU'])
        self.assertTrue(page.locator('[data-scope=missing]').is_disabled())

    def test_legacy_manual_fee_form_roundtrip(self):
        import test_fee_history
        fixture=test_fee_history.FeeHistory()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        prefix='/shop/'+self.a
        page=self.page
        html=native_web.web_html((WORK/'profit.html').read_text(encoding='utf8'),prefix,18000)
        def profit(route):
            path=urlsplit(route.request.url).path
            if path==prefix+'/profit':return route.fulfill(content_type='text/html; charset=utf-8',body=html)
            if path==prefix+'/profit/data':return route.fulfill(json=profit_store.data())
            self.assertEqual(path,prefix+'/profit/save')
            profit_store.save(route.request.post_data_json,expected_mid=1)
            route.fulfill(json={})
        page.route('**/profit**',profit)
        page.goto('http://offline.invalid'+prefix+'/profit')
        page.wait_for_function("document.getElementById('feeDay').value.length===10")
        self.assertTrue(page.locator('#feeUndo').is_disabled())
        page.locator('#fee').fill('-0.25')
        page.locator('#feeMemo').fill('费用冲回')
        page.locator('#feeSave').click()
        page.wait_for_function("!document.getElementById('feeUndo').disabled")
        self.assertEqual(fixture.db.execute('SELECT cents FROM p_fee').fetchone()[0],-25)
        page.once('dialog',lambda dialog:dialog.accept())
        page.locator('#feeMemo').fill('撤销冲回')
        page.locator('#feeUndo').click()
        page.wait_for_function("document.getElementById('feeUndo').disabled")
        self.assertFalse(fixture.db.execute('SELECT * FROM p_fee').fetchall())
        self.assertEqual(fixture.db.execute('SELECT count(*) FROM p_fee_log').fetchone()[0],2)
