"""Read models for synthetic claim-day, bill-day and sale-day records."""
import csv
import io
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile

WORK=Path(__file__).resolve().parents[1]/'work'
sys.path.insert(0,str(WORK))
import merchant_archive
import merchant_console as console

SALE,CLOSED,POSTED='2026-01-01','2026-01-02','2026-01-03'


def claim(ref,gross,debit,coupon):
    return [CLOSED,ref,'order','sku',1,gross,debit,coupon,None,'退款','退款成功','破损',
            2,None,'核对',SALE,CLOSED,coupon,'同单',POSTED,'bill'+ref,None,None]


def model(trade,refund=500,verified=True):
    d=trade[0]
    row=dict(income=1500,orders=1,profit=800,cost=200,spend=0,fee=0,other=0,refund=refund,gaps=[])
    audit=[d,'核心核验通过' if verified else '待补']+[None]*10
    day=console.day_model({d:row},{d:dict(bill_ready=verified)},trade,audit,[d,0,0,0,0,0])
    day['available']={'debits':verified}
    return day


class AftersaleViews(unittest.TestCase):
    def setUp(self):
        self.trade=[CLOSED,1500,1,1,None,500,1,1,1,540,1,500,0,None]
        self.returns=[claim('a',340,300,40),claim('b',200,200,0)]
        self.tables={'returns':dict(fields=['字段']*23,rows=self.returns),
                     'trade':dict(fields=['字段']*14,rows=[self.trade])}

    def test_profit_must_match_all_six_posted_components_to_the_cent(self):
        row = dict(income=1500, orders=1, profit=805, cost=200, spend=10, fee=-5,
                   other=-10, refund=500, gaps=[])
        def read(**changes):
            return console.day_model({CLOSED: dict(row, **changes)}, {CLOSED: dict(bill_ready=True)},
                                     self.trade, [CLOSED,'核心核验通过']+[None]*10, [CLOSED,10,10,0,10,0])
        self.assertEqual(read()['profit'],805)
        for changed in (dict(profit=806), dict(other=None), dict(cost=None), dict(fee=True)):
            day=read(**changed)
            self.assertIsNone(day['profit'])
            self.assertTrue(day['gaps'])

    def test_report_detail_principal_and_missing_are_not_interchangeable(self):
        self.trade[5:7]=[None,None]
        self.trade[11]=None
        day=model(self.trade)
        self.assertEqual((day['success'],day['refundOrders'],day['refundBasis']),(540,1,'已采售后明细'))
        self.assertIsNone(day['refund'])
        self.trade[9:11]=[None,None]
        self.assertIsNone(model(self.trade)['success'])
        self.trade[5:7]=[0,0]
        self.trade[9:11]=[0,0]
        self.trade[12]=None
        self.assertIsNone(model(self.trade,0,False)['debited'])
        self.assertEqual(model(self.trade,0)['debited'],0)

    def test_orphan_posting_blocks_profit_even_with_two_zero_refund_totals(self):
        trade=self.trade
        trade[5:7]=[0,0]
        trade[9:13]=[0,0,None,None]
        row=dict(income=1500,orders=1,profit=1300,cost=200,spend=0,fee=0,other=0,refund=0,gaps=[])
        flows={CLOSED:dict(bill_ready=True)}
        audit=[CLOSED,'退款扣账待核']+[None]*10
        day=console.day_model({CLOSED:row},flows,trade,audit,[CLOSED,0,0,0,0,0])
        self.assertEqual(day['success'],0)
        for key in ('refund','profit','beforeCost','debited'):self.assertIsNone(day[key])
        audit[1]='退款 SKU 待核'
        day=console.day_model({CLOSED:row},flows,trade,audit,[CLOSED,0,0,0,0,0])
        self.assertEqual(day['profit'],1300)
        day=console.day_model({CLOSED:row},flows,trade,audit,[CLOSED,0,0,0,0,0],unmatched_posting=True)
        self.assertIsNone(day['profit'])

    def test_partial_match_and_daily_order_count_conflict(self):
        self.trade[6]=2
        self.trade[11:13]=[300,1]
        self.returns[1][6:8]=[None,None]
        d=model(self.trade)
        console.refund_views([d],self.tables)
        self.assertEqual((d['refundOrders'],d['detailRefundOrders'],d['refundPending']),(2,1,1))
        self.assertEqual(self.trade[11:13],[None,1])
        for k in ('debited','refund','profit','beforeCost','refundCoupon'):self.assertIsNone(d[k])
        self.assertEqual(self.returns[1][-2:],[None,'售后金额或商家扣账待核'])

    def test_two_claims_one_order_and_bookings_next_day_export(self):
        d=model(self.trade)
        self.returns[1][20]=None
        console.refund_views([d],self.tables)
        self.assertEqual((d['success'],d['detailRefund'],d['refundCoupon'],d['refundCases'],
                          d['refundOrders'],d['refundUnallocated']),(500,540,40,2,1,1))
        self.assertEqual(self.returns[0][-2:],[40,'售后金额含退券'])
        later=dict(day=POSTED,fee=0,other=50)
        cash=[[POSTED,None,'order',cat,amount,None,None,desc] for cat,amount,desc in [
            ('退款退券',-40,''),('订单退款',-500,''),('售后补偿',-80,'售后费用-运费补偿'),
            ('售后补偿',-20,'售后费用-小额打款'),('申诉补回',90,'其他收入-申诉补回')]]
        console.expense_table(cash,[d,later],{key:dict(bill_ready=True) for key in (CLOSED,POSTED)})
        self.assertEqual((d['cashRefund'],d['cashRefundCoupon'],d['shippingCompensation']),(0,0,0))
        self.assertEqual((later['cashRefund'],later['cashRefundCoupon'],later['serviceDebit'],
                          later['shippingCompensation']),(500,40,100,80))
        tables={k:dict(fields=['空'],rows=[]) for k,_ in merchant_archive.SHEETS}
        tables.update(self.tables)
        summary=dict(first=SALE,today=POSTED,label='测试店',days=[d])
        with zipfile.ZipFile(io.BytesIO(merchant_archive.package(summary,tables))) as archive:
            row=next(csv.DictReader(io.StringIO(archive.read('01 经营日报.csv').decode('utf-8-sig'))))
            self.assertEqual([row[k] for k in ('成功退款（元）','售后成功金额（元）','已核扣账（元）',
                            '关联退券（元）','待核扣账笔数','资金日退款本金（元）')],
                            ['5.00','5.40','5.00','0.40','0','0.00'])

    def order(self,ready=True):
        self.tables['orders']=dict(rows=[[SALE,'order','goods','sku',1,1500,1500,0,1500,'已收货','已核']])
        self.tables['cash']=dict(rows=[
            [POSTED,None,'order','售后补偿',-80,None,None,'售后费用-运费补偿'],
            [POSTED,None,'order','申诉补回',80,None,None,'其他收入-申诉补回']])
        care=[[CLOSED,r[1],r[2],'仅退款',r[10],r[6],r[7],None,None,'保留发货成本']
              for r in self.returns if r[16]]
        data=dict(sales=[],costs=[dict(sku='sku',since=SALE,cents=200)],
                  incremental=dict(care=dict(rows=care),days={POSTED:dict(bill_ready=ready)}))
        with tempfile.TemporaryDirectory() as tmp:
            sqlite3.connect(Path(tmp)/'pdd.db').close()
            result=console.item_tables(Path(tmp),1,self.tables,data)['items']
            self.assertEqual(len(result['fields']),len(result['rows'][0]))
            return result['rows'][0]

    def test_order_margin_one_compensation_and_no_inferred_appeal_offset(self):
        row=self.order()
        self.assertEqual(row[14:17],[500,40,80])
        self.assertEqual(row[18:],[80,680,None])
        self.assertIsNone(self.order(ready=False)[19])
        self.returns[1][7]=None
        row=self.order()
        self.assertEqual(row[14:16],[500,None])
        self.assertEqual(row[17],'退券扣账待核')
        self.assertIsNone(row[19])
        self.returns[1][16]=None
        self.assertIsNone(self.order()[14])

    def test_valid_order_coupon_does_not_get_assigned_to_individual_claims(self):
        self.tables['ordercoupons']=dict(rows=[[POSTED,'order',35,'unique','同单退券待分配']])
        self.trade[9]=500
        for r in self.returns:
            r[5],r[7],r[14],r[17]=r[6],None,'同单退券待分配',0
        day=model(self.trade)
        second=[POSTED,0,0,0,0,0,0,0,0,0,0,0,0,None]
        self.tables['trade']['rows'].append(second)
        posted=model(second,0)
        for d in (day,posted):d['available']['bills']=True
        self.assertEqual(console.refund_views([day,posted],self.tables),0)
        self.assertEqual((day['debited'],day['refundCoupon'],day['profit'],day['unallocatedCouponCases']),
                         (500,None,800,2))
        self.assertEqual((day['orderCouponCash'],posted['orderCouponCash']),(0,35))
        self.assertEqual([r[7] for r in self.returns],[None,None])
        order=self.order()
        self.assertEqual((order[14],order[15],order[19]),(500,35,685))
        self.tables['ordercoupons']['rows']*=2
        self.assertIsNone(self.order()[19])

    def test_prior_voucher_proof_cannot_cross_orders_refunds_dates_or_amounts(self):
        from copy import deepcopy
        self.trade[9]=500
        for r in self.returns:
            r[5],r[7],r[14],r[17]=r[6],None,'同单退券待分配',0
        for key,sn,day,value in [('other','order',CLOSED,300),('a','other',CLOSED,300),
                                 ('a','order',SALE,300),('a','order',CLOSED,301)]:
            row=model(self.trade)
            proof={key:(sn,day,value),'b':('order',CLOSED,200)}
            self.assertEqual(console.refund_views([row],deepcopy(self.tables),prior_coupons=proof),1)
            self.assertIsNone(row['profit'])
            self.assertFalse(row['available']['debits'])
            self.assertIn('退券扣账待核',row['gaps'])

    def test_subsidy_and_experience_fee_have_independent_cash_directions(self):
        flows={CLOSED:dict(bill_ready=True,subsidy=230,experience_fee=90,other_gross=90)}
        row=dict(income=1500,orders=1,profit=940,cost=200,spend=0,fee=0,other=-140,refund=500,gaps=[])
        def calculate():
            return console.day_model({CLOSED:row},flows,self.trade,[CLOSED,'核心核验通过']+[None]*10,[CLOSED,0,0,0,0,0])
        d=calculate()
        self.assertEqual((d['income'],d['otherGross'],d['experienceFee'],d['subsidy'],d['profit']),
                         (1500,90,90,230,940))
        cash=[[CLOSED,None,None,'平台补贴汇入',230],[CLOSED,None,None,'消费者体验提升计划',-90]]
        costs=console.expense_table(cash,[d],flows)['rows'][0]
        self.assertEqual(costs[14:16],[-90,230])
        flows[CLOSED]['bill_ready']=False
        d=calculate()
        self.assertIsNone(d['subsidy'])
        self.assertIsNone(d['experienceFee'])
        self.assertEqual(console.expense_table(cash,[d],flows)['rows'][0][14:16],[None,None])

    @unittest.skipUnless(shutil.which('node'),'需要 Node.js 验证表格计算')
    def test_browser_aggregates_do_not_turn_missing_coupon_into_zero(self):
        js=(WORK/'desk.js').read_text(encoding='utf8')
        code=js[js.index('const fmt='):js.index('const DAY=')]
        code+=js[js.index('const moneyName='):js.index('function shopRows')]
        code+=js[js.index('function refundOffset('):js.index('function reasonEvidence(')]
        code+=js[js.index('const dailyViews='):js.index('const messages=')]
        code+="""
const assert=require('node:assert/strict');
const state={lo:'2026-01-01',hi:'2026-01-02'},period=()=>[1,2];
const s={id:'shop',label:'测试'},daily=[1,2].map(()=>({day:state.lo,income:1500,orders:1,adAssigned:0,gaps:[]}));
const byShop=new Map([[s.id,{days:daily}]]);
const x=[state.lo,'order','goods','sku','商品','规格',1,1500,1500,0,1500,200,'已收货','已核',500,null,80,'待核'];
const r=[state.hi,'a','order','sku',1,340,300,null,null,'退款','退款成功','破损',2,null,null,state.lo,state.hi];
const d={items:{rows:[x]},returns:{rows:[r,[...r.slice(0,1),'b',...r.slice(2)]]},catalog:{rows:[]},adproducts:{rows:[]}};
for(const k of ['top','variants'])assert.equal(fullRows(d,k,daily).rows[0].at(-1),null);
assert.equal(fullRows(d,'orderMargin',daily).rows[0][8],null);
assert.equal(fullRows(d,'economics',daily).rows[0][10],null);
assert.deepEqual(fullRows(d,'causes',daily).rows[0].slice(1),[2,1,680,600,2,null,0,0]);
const offset=[...x.slice(0,14),null,null,0,'应收冲减',0,960,340];
const paid={...d,items:{rows:[offset]},returns:{fields:[...Array(17),'应收冲减¥'],rows:[[...r.slice(0,6),null,...r.slice(7),340]]}};
assert.deepEqual(fullRows(paid,'causes',daily).rows[0].slice(1),[1,1,340,null,0,null,0,340]);
for(const key of ['top','variants'])assert.deepEqual(fullRows(paid,key,daily).rows[0].slice(-2),[340,960]);
assert.equal(fullRows(paid,'orderMargin',daily).rows[0][8],960);
assert.equal(fullRows(paid,'orderMargin',daily).rows[0].at(-1),340);
const care=[state.hi,'a','order','仅退款','退款成功',300,null,null,null,'保留发货成本'];
const detail=async()=>({rows:[care]});
(async()=>{
 let result=await tableFor(s,'impact');
 assert.deepEqual(result.rows[0].cells.slice(-2),[null,1]);
 care[6]=0;
 result=await tableFor(s,'impact');
 assert.deepEqual(result.rows[0].cells.slice(-2),[300,0]);
 result=await tableFor(s,'refundTrend');
 assert.equal(result.f.length+1,result.rows[0].cells.length);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        p=subprocess.run(['node','-'],input=code,encoding='utf8',capture_output=True,timeout=10)
        self.assertEqual(p.returncode,0,p.stderr)
