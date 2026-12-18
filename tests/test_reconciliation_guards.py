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
            self.assertEqual(len(r),21)
            self.assertEqual(r[8],940)
            self.assertTrue(all(r[k] is None for k in (10,11,14,15,16,18,19,20)))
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
        self.assertIsNone(self.view()['cash'])  # The original description still conflicts.
        with f.ledger:f.ledger.execute("update bills set description='交易收入-优惠券结算' where mid=1 and bid='v'")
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

    def test_success_in_either_profit_source_holds_margin_until_both_case_and_debit_arrive(self):
        f=self.f
        self.sale_rows([('a',1000,1000),('b',1000,1000)])
        f.report(f.b,700,1)
        cache=dict(mid=1,stamp=ledger.stamp(),since=f.a,through=f.c,
                   order_days=f.days,refund_days=f.days,bill_days=f.days,
                   sales={},bills={},refunds={'r':[f.b,f.b,'a',700,'退款成功']})
        incremental_profit.save_cache(f.root,cache)
        for source in ('cache','p_ref'):
            with self.subTest(source=source):
                if source=='p_ref':
                    incremental_profit.save_cache(f.root,dict(cache,refunds={}))
                    with f.db:
                        f.db.execute("insert into p_ref values(1,'r','a','退款成功',?,700,'退款')",(f.b,))
                self.view()
                self.assertIsNone(self.days[f.b]['profit'])
                self.assertIsNone(self.items['a'][19])
                self.assertIn('待核',self.items['a'][17])
                issue,=self.tables['exceptions']['rows']
                self.assertEqual(issue[:4],[f.b,'a','r',700])
                self.assertIn('售后库缺少',issue[-1])
                self.assertEqual(self.items['b'][19],500)
                report=merchant_console.fetch(f.root,1,'合成店铺','decisions',window=(f.a,f.a))
                self.assertNotIn('毛利最高',str(report))
        with f.db:f.db.execute("delete from p_ref")
        f.case('r',f.b,700)
        f.bill('debit',f.c,-700)
        f.results()
        self.view()
        self.assertEqual(self.items['a'][19],-200)
        self.assertEqual([self.days[d]['profit'] for d in f.days],[1000,-700,0])

    def test_missing_profit_refund_is_listed_in_reconciliation_and_clears_on_repair(self):
        f=self.f
        self.sale_rows([('a',1000,1000)])
        f.report(f.b,700,1)
        f.case('r',f.b,700)
        f.bill('debit',f.b,-700)
        with f.db:f.db.execute("delete from p_ref")
        f.results()
        def issues():
            self.view()
            summary=merchant_console.build(f.root,1,'合成店铺')[0]
            return [r for r in summary['reconciliation']['rows'] if r[:2]==[f.b,'退款']]
        row,=issues()
        self.assertIn('成功售后与退款记录不一致',row[3])
        self.assertFalse(self.days[f.b]['available']['debits'])
        self.assertFalse(self.days[f.b]['available']['refunds'])
        self.assertIsNone(self.items['a'][19])
        issue,=self.tables['exceptions']['rows']
        self.assertEqual(issue[:4],[f.b,'a','r',700])
        self.assertIn('利润账缺少',issue[-1])
        with f.db:f.db.execute("insert into p_ref values(1,'r','a','退款成功',?,700,'退款')",(f.b,))
        self.assertFalse(issues())
        self.assertFalse(self.tables['exceptions']['rows'])
        self.assertEqual(self.items['a'][19],-200)

    def test_generic_deductions_require_identified_purpose(self):
        f=self.f
        self.sale_rows([('a',1000,1000)])
        f.bill('expense',f.a,-300,'扣款','其他扣款','待识别项目')
        f.results()
        day=self.view()
        self.assertEqual(self.tables['cash']['rows'][0][3],'未分类')
        self.assertIn('资金流水有待分类项目',day['gaps'])
        self.assertIsNone(day['profit'])
        self.assertIsNone(day['other'])
        for description,amount,profit in [('延迟发货',-300,200),('延迟发货',300,800),('转账-店铺保证金',-300,500)]:
            with self.subTest(description=description,amount=amount):
                with f.ledger:
                    f.ledger.execute('update bills set description=?,amount=?',(description,amount))
                self.assertEqual(self.view()['profit'],profit)

    def test_refund_count_must_be_explicit_for_report_and_archive(self):
        f=self.f
        self.sale_rows([('a',1000,1000)])
        base=dict(stateDate=f.a,payOrdrCnt=1,payOrdrAmt=9.40,
                  payOrdrUsrCnt=1,payUvRto=0.1,sucRfOrdrAmt1d=0)
        for case in ({},{'sucRfOrdrCnt1d':''},{'sucRfOrdrCnt1d':1}):
            with self.subTest(case=case):
                detail_store.save_daily(f.db,1,[dict(base,**case)])
                day=self.view()
                self.assertFalse(day['available']['refunds'])
                self.assertFalse(day['available']['debits'])
                self.assertIsNone(day['profit'])
                self.assertTrue(day['gaps'])
                self.assertIsNone(merchant_console.fetch(f.root,1,'合成店铺','decisions',
                                   window=(f.a,f.a))['totals']['current']['profit'])
                with zipfile.ZipFile(io.BytesIO(merchant_console.fetch(f.root,1,'合成店铺','export'))) as archive:
                    rows=csv.DictReader(io.StringIO(archive.read('01 经营日报.csv').decode('utf-8-sig')))
                    row=next(r for r in rows if r['日期']==f.a)
                    self.assertNotEqual(row['核算状态'],'已核算')
                    self.assertEqual(row['经营利润（元）'],'')
        detail_store.save_daily(f.db,1,[dict(base,sucRfOrdrCnt1d=0)])
        self.assertEqual(self.view()['profit'],500)
        # A legacy "complete" day may lack the field despite passing its old coverage test.
        with f.db:
            f.db.execute("update detail_daily set payload=json_remove(payload,'$.sucRfOrdrCnt1d') where state_date=?",(f.a,))
        self.assertIn('退款日报单数待核',self.view()['gaps'])
        self.assertIsNone(self.days[f.a]['profit'])

    def test_disputed_order_rejects_prior_ticket_and_new_override(self):
        import cost_book
        f=self.f
        self.sale_rows([('a',1000,1000),('b',1000,1000)])
        book=cost_book.handle(f.root,1)
        payload=dict(action='preview',op='order',sn='a',mode='actual',total='1.00',revision=book['revision'])
        ticket=cost_book.handle(f.root,1,payload)['ticket']
        for field,value in [('received',2000),('gid','999'),('sku','3'),('qty',2)]:
            with self.subTest(field=field):
                with f.ledger:
                    f.ledger.execute("update parts set gid='1',sku='2',qty=1,received=1000 where sn='a'")
                    f.ledger.execute(f"update parts set {field}=? where sn='a'",(value,))
                day=self.view()
                self.assertTrue(day['available']['dealConflict'])
                self.assertIsNone(day['profit'])
                self.assertIsNone(self.items['a'][19])
                self.assertEqual(self.items['b'][19],500)
                current=cost_book.handle(f.root,1)
                self.assertNotEqual(current['revision'],book['revision'])
                with self.assertRaisesRegex(ValueError,'更新'):
                    cost_book.handle(f.root,1,dict(payload,action='commit',ticket=ticket))
                with self.assertRaisesRegex(ValueError,'已匹配'):
                    cost_book.handle(f.root,1,dict(payload,revision=current['revision']))
                self.assertTrue(cost_book.handle(f.root,1,dict(payload,revision=current['revision'],sn='b'))['ticket'])
        with f.ledger:f.ledger.execute("update parts set qty=1 where sn='a'")
        self.assertEqual(self.view()['profit'],1000)
        self.assertFalse(cost_book.handle(f.root,1)['log'])
