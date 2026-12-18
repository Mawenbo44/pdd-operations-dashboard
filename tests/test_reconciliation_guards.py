"""Shop-scoped end-to-end regression checks. All amounts are integer fen."""
import datetime as dt
import csv
import io
from pathlib import Path
import sys
import unittest
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import detail_store
import incremental_profit
import merchant_console
import profit_store
import test_refund_profit
import traffic


class ReconciliationGuards(unittest.TestCase):
    def setUp(self):
        f=self.f=test_refund_profit.RefundProfit()
        self.addCleanup(f.doCleanups)
        f.setUp()
        traffic.init(f.ledger)
        self.sale,self.later,self.last=f.days

    def sale_rows(self,amounts):
        f=self.f
        with f.db,f.ledger:
            for sn,source,posted in amounts:
                f.ledger.execute("""insert into parts(mid,sn,line,day,gid,sku,spec,qty,paid,received,status,checked)
                    values(1,?,1,?,'1','2','蓝',1,940,?,'已收货',?)""",
                    (sn,f.a,source,ledger.stamp()))
                f.db.execute("""insert into p_sale(mid,line,sn,sku,day,qty,income,goods_id,spec)
                    values(1,?,?,'2',?,1,?,'1','蓝')""",(sn,sn,f.a,posted))
            f.db.execute("update p_loaded set rows=? where kind='orders'",(len(amounts),))
            f.db.execute("insert into p_cost(mid,sku,since,cents) values(1,'2',?,500)",(f.a,))
        detail_store.save_daily(f.db,1,[dict(
            stateDate=f.a,payOrdrCnt=len(amounts),payOrdrAmt=len(amounts)*9.40,payOrdrUsrCnt=len(amounts),
            payUvRto=0.1,sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)])
        f.results()

    def view(self):
        info,tables,self.data=merchant_console.build(self.f.root,1,'合成店铺')
        self.days={d['day']: d for d in info['days']}
        self.tables=tables
        rows=merchant_console.item_tables(self.f.root,1,tables,self.data)['items']['rows']
        self.items={r[1]: r for r in rows}
        return self.days[self.sale]

    def test_rejected_refund_reaches_daily_profit_and_debit(self):
        from unittest.mock import patch
        from profit_collect import save_window
        import profit_collect
        f=self.f
        self.sale_rows([('a',1000,1000)])
        f.case('r',f.b,400)
        f.report(f.b,400,1)
        f.bill('principal',f.b,-400)
        f.results()
        self.view()
        self.assertTrue(self.days[f.b]['available']['debits'])
        self.assertEqual(self.days[f.b]['profit'],-400)
        day=dt.date.fromisoformat(f.b)
        row=dict(orderSn='a',createdAt=incremental_profit.midnight(day),
                 closeTime=incremental_profit.midnight(day),refundAmount=300,
                 afterSalesTitle='退款成功',returnCouponAmount=0)
        with patch.object(profit_store,'DB',f.root/'pdd.db'),patch.object(profit_collect,'DATA',f.root):
            with self.assertRaises(ValueError):
                save_window(1,{'r':row},day,day)
            self.view()
            self.assertFalse(self.days[f.b]['available']['debits'])
            self.assertIsNone(self.days[f.b]['profit'])
            self.assertIsNone(self.data['incremental']['days'][f.b]['profit'])
            self.assertEqual(self.days[f.a]['profit'],500)
            save_window(1,{'r':dict(row,refundAmount=400)},day,day)
            self.view()
            self.assertEqual(self.days[f.b]['profit'],-400)

    def test_rejected_sale_freezes_only_disputed_item(self):
        from unittest.mock import patch
        from test_payment_evidence import order
        from profit_import import save_orders
        f=self.f
        self.sale_rows([('a',1000,1000),('b',1500,1500)])
        rows=[order(sn,paid=f.a,deal=f.a,income=value) for sn,value in [('a','10.50'),('b','15')]]
        with patch.object(profit_store,'DB',f.root/'pdd.db'),self.assertRaisesRegex(ValueError,'0.50'):
            save_orders(rows,f.a,f.a,1,folder=f.root)
        d=self.view()
        self.assertIsNone(d['profit'])
        self.assertTrue(d['available']['dealConflict'])
        self.assertIsNone(self.items['a'][19])
        self.assertEqual(self.items['b'][19],1000)

    def test_order_disagreement_propagates_to_both_profit_paths_items_and_decisions(self):
        f=self.f
        self.sale_rows([('a',1000,1500)])
        d=self.view()
        self.assertTrue(d['available']['dealConflict'])
        self.assertFalse(d['available']['orders'])
        self.assertFalse(d['available']['dealEvidence'])
        self.assertIn(ledger.SALE_CONFLICT,d['audit'])
        self.assertEqual((d['reportedOrders'],d['gmv']),(1,940))
        self.assertTrue(all(d[k] is None for k in ('income','profit','beforeCost','cost')))
        result=self.data
        official=next(r for r in result['reconciliation'] if r['day']==f.a)
        for r in [official,result['selected'][f.a],result['incremental']['days'][f.a]]:
            self.assertIn(ledger.SALE_CONFLICT,r['gaps'])
            self.assertIsNone(r['income'])
            self.assertIsNone(r['profit'])
        self.assertIsNone(self.items['a'][10])
        self.assertIsNone(self.items['a'][19])
        self.assertIn(ledger.SALE_CONFLICT,self.items['a'][17])
        totals=merchant_console.fetch(f.root,1,'合成店铺','decisions',window=(f.a,f.a))['totals']['current']
        self.assertEqual(totals['gmv'],940)
        self.assertIsNone(totals['income'])
        self.assertIsNone(totals['profit'])
        with f.db:f.db.execute('update p_sale set income=1000 where mid=1')
        d=self.view()
        self.assertFalse(d['available']['dealConflict'])
        self.assertTrue(d['available']['dealEvidence'])
        self.assertEqual((d['income'],d['profit'],self.items['a'][19]),(1000,500,500))

    def test_equal_totals_dont_mask_swapped_orders_or_affect_known_lines(self):
        self.sale_rows([('a',1000,1500),('b',1500,1000),('c',2000,2000)])
        d=self.view()
        self.assertIsNone(d['profit'])
        self.assertEqual(self.data['incremental']['saleConflicts'],{self.sale:['a','b']})
        self.assertEqual([self.items[sn][19] for sn in ('a','b','c')],[None,None,1500])

    def test_missing_export_is_distinct_from_conflict_and_shift_blocks_both_days(self):
        f=self.f
        self.sale_rows([('a',1000,1000)])
        with f.db:f.db.execute('update p_sale set day=? where mid=1',(f.b,))
        self.view()
        for day in (f.a,f.b):
            self.assertTrue(self.days[day]['available']['dealConflict'])
            self.assertIsNone(self.days[day]['profit'])
        with f.db:f.db.execute("delete from p_loaded where mid=1 and kind='orders'")
        self.assertFalse(self.view()['available']['dealConflict'])

    def test_orphan_postings_gate_original_margin_and_resolve_on_late_evidence(self):
        f=self.f
        self.sale_rows([('a',1000,1000),('b',1000,1000)])
        f.bill('principal',f.b,-400)
        f.coupon('voucher',f.c,-40)
        f.results()
        sale=self.view()
        self.assertEqual(sale['profit'],1000)
        self.assertIsNone(self.days[f.b]['profit'])
        self.assertIsNone(self.days[f.c]['profit'])
        self.assertEqual(self.items['a'][14:16],[None,None])
        self.assertIn('待核',self.items['a'][17])
        self.assertIsNone(self.items['a'][19])
        self.assertEqual(self.items['b'][19],500)
        f.case('claim',f.b,400)
        f.report(f.b,400,1)
        f.results()
        self.view()
        self.assertEqual(self.items['a'][14:16],[400,40])
        self.assertEqual(self.items['a'][19],60)
        self.assertEqual([self.days[d]['profit'] for d in f.days],[1000,-400,-40])

    def test_orphan_voucher_marks_only_its_own_shop_and_order(self):
        f=self.f
        self.sale_rows([('a',1000,1000),('b',1000,1000)])
        f.coupon('v',f.b,-40)
        with f.ledger:
            f.ledger.execute("insert into bills values(2,'p',?,'b',-80,'退款','退款','','{}')",(f.b,))
        f.results()
        self.view()
        self.assertIsNone(self.items['a'][19])
        self.assertEqual(self.items['b'][19],500)
        self.assertIsNone(self.days[f.b]['profit'])

    def test_undated_non_deals_keep_payment_evidence_without_margin_or_fake_cost_gap(self):
        f=self.f
        self.sale_rows([('sold',1000,1000)])
        with f.ledger:
            for sn,status in [('cancel','已取消'),('paid','未成交，退款成功'),('open','待成交'),
                              ('unpaid','待付款'),('debit','未成交，退款成功')]:
                f.ledger.execute("""insert into parts(mid,sn,line,day,gid,sku,spec,qty,paid,received,status,checked)
                    values(1,?,1,NULL,'1','2','蓝',1,940,1000,?,?)""",(sn,status,ledger.stamp()))
        f.bill('pending',f.b,-200,sn='debit')
        f.results()
        d=self.view()
        self.assertEqual((d['income'],d['profit'],self.items['sold'][19]),(1000,500,500))
        for sn in ('cancel','paid','open','unpaid','debit'):
            r=self.items[sn]
            self.assertEqual(len(r),20)
            self.assertEqual(r[8],940)
            self.assertTrue(all(r[k] is None for k in (10,11,14,15,16,18,19)))
            self.assertEqual(r[17],'未成交，售后扣账待核' if sn=='debit' else '未成交，不计实收及售后损失')
        with zipfile.ZipFile(io.BytesIO(merchant_console.fetch(f.root,1,'合成店铺','export'))) as archive:
            sales=list(csv.DictReader(io.StringIO(archive.read('02 成交订单.csv').decode('utf-8-sig'))))
            self.assertEqual([r['订单号'] for r in sales],['sold'])
            self.assertEqual(sales[0]['商品毛利（元）'],'5.00')

    def test_unclassified_voucher_is_not_an_inflow(self):
        f=self.f
        f.bill('v',f.a,200,'优惠券结算','金额调整','合成未知子类')
        f.results()
        day=self.view()
        self.assertEqual(self.tables['cash']['rows'][0][3],'未分类')
        self.assertIsNone(day['cash'])
        self.assertIsNone(day['profit'])
        self.assertFalse(self.tables['receipts']['rows'])
        with f.ledger:f.ledger.execute("update bills set detail='优惠券补贴' where mid=1 and bid='v'")
        day=self.view()
        self.assertEqual((day['cash'],day['coupon'],day['profit']),(200,200,0))

    def test_noon_snapshot_never_becomes_closed_statement(self):
        f=self.f
        self.sale_rows([])
        with f.ledger:f.ledger.execute("delete from source_days where source='bills' and day=?",(f.a,))
        cache=dict(mid=1,since=f.a,through=f.a,stamp=f.a+'T12:00:00+08:00',
                   sales={},refunds={},bills={},order_days=[f.a],refund_days=[f.a],bill_days=[f.a])
        incremental_profit.save_cache(f.root,cache)
        d=self.view()
        self.assertFalse(d['available']['bills'])
        self.assertTrue(all(d[k] is None for k in ('cash','fee','profit','beforeCost')))
        self.assertIn('资金流水待补采',d['gaps'])
        # A fresh quick-sync timestamp alone cannot replace a verified statement.
        incremental_profit.save_cache(f.root,dict(cache,through=f.c,stamp=ledger.stamp()))
        self.assertIsNone(self.view()['profit'])
        f.bill('fee',f.a,-122,'扣款','技术服务费','')
        f.results()
        d=self.view()
        self.assertTrue(d['available']['bills'])
        self.assertEqual((d['fee'],d['profit']),(122,-122))

    def test_long_running_cursor_is_not_mutated_or_used_as_a_report_range(self):
        f=self.f
        today=dt.datetime.now(ledger.TZ).date()
        old=str(today-dt.timedelta(days=95))
        f.case('past',old,420)
        f.bill('refund',f.b,-420)
        f.results()
        for n in (365,366,367,730):
            with self.subTest(days=n):
                cache=dict(mid=1,since=str(today-dt.timedelta(days=n-1)),through=str(today),
                           stamp=ledger.stamp(),sales={},refunds={},bills={'old':[old,'a',20,'交易收入','','']})
                incremental_profit.save_cache(f.root,cache)
                result=profit_store.data(f.root,1)
                days=result['incremental']['days']
                self.assertEqual(len(days),90)
                self.assertEqual(result['selected'][f.b]['profit'],0)
                self.assertEqual(incremental_profit.read_cache(f.root,1),cache)
