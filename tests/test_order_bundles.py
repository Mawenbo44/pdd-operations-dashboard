"""Whole-order cash evidence and SKU-level costs for mixed carts. Synthetic stores only."""
import csv
import datetime as dt
import io
import sqlite3
import unittest
import zipfile
from unittest.mock import patch

import test_payment_evidence as payments
import test_refund_profit as refunds
import business_ledger as ledger
import cost_book
import collect_phase
import detail_store
import incremental_collect
import incremental_profit
import ledger_import
import merchant_console
import order_windows
import payment_evidence
import profit_import
import profit_store


class MixedCart(unittest.TestCase):
    def setUp(self):
        fixture=refunds.RefundProfit()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fx=fixture
        self.folder,self.db,self.aux=fixture.root,fixture.db,fixture.ledger
        self.a,self.b,self.c=fixture.days
        self.enterContext(patch.object(profit_store,'DB',self.folder/'pdd.db'))
        self.report(self.a,1,'12.00')
        base=payments.order('cart',self.a,self.a,buyer='10',coupon='2',income='12')
        self.one=dict(base,商品id='101',样式ID='a',商品='样本甲',商品规格='红',**{
            '商品数量(件)':'2','商品总价(元)':'12','多多支付立减金额(元)':'0',
            '邮费(元)':'1','店铺优惠折扣(元)':'1'})
        self.two=dict(self.one,商品id='102',样式ID='b',商品='样本乙',商品规格='蓝',**{'商品数量(件)':'1'})

    def report(self,d,count,amount):
        detail_store.save_daily(self.db,1,[dict(stateDate=d,payOrdrCnt=count,payOrdrAmt=amount,
            sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)])

    def save(self,*rows,payments=True):
        ledger_import.order_snapshot(self.folder,1,list(rows or [self.one,self.two]),self.a,self.c,
                                     payments=payments)

    def book(self):
        return cost_book.handle(self.folder,1)

    def edit(self,op,**kw):
        body=dict(op=op,revision=self.book()['revision'],action='preview',**kw)
        preview=cost_book.handle(self.folder,1,body)
        result=cost_book.handle(self.folder,1,dict(body,action='commit',ticket=preview['ticket']))
        self.assertEqual(preview['impact'],result['impact'])
        return result['impact']

    def price(self):
        return self.edit('set',rows=[dict(sku='a',day=self.a,price='1.31'),
                                     dict(sku='b',day=self.a,price='3.25')])

    def closed_ads(self):
        collect_phase.initialize(self.folder)
        self.fx.results()
        with self.aux:
            ledger.record(self.aux,1,'ad_account',dict.fromkeys(self.fx.days,0))
            self.aux.executemany('insert into promotion_report values(1,?,0,?,?)',
                                 [(d,ledger.stamp(),'proof') for d in self.fx.days])

    def test_payment_and_deal_dates_remain_separate_for_a_single_mixed_order(self):
        self.report(self.b,0,'0')
        for row in (self.one,self.two):
            row['订单成交时间']=row['订单成交时间'].replace(self.a,self.b)
        self.save()
        self.price()
        self.closed_ads()
        days={d['day']:d for d in merchant_console.build(self.folder,1,'合成')[0]['days']}
        for date,expected in [(self.a,(1,0,0,0,0)),(self.b,(0,1,1200,587,613))]:
            self.assertTrue(days[date]['profitConfirmed'])
            self.assertEqual(tuple(days[date][k] for k in ('orders','detailOrders','income','cost','profit')),expected)

    def test_unknown_freight_or_discount_cannot_explain_a_price_difference(self):
        with self.assertRaises(ValueError):
            self.save(*(dict(row,**{'邮费(元)':'','店铺优惠折扣(元)':''}) for row in (self.one,self.two)))
        for row in (self.one,self.two):
            del row['邮费(元)'],row['店铺优惠折扣(元)']
            row['商品总价(元)']='13'
        with self.assertRaises(ValueError):self.save()
        self.assertFalse(self.db.execute('select 1 from p_sale').fetchone())

    def test_real_import_route_distinguishes_units_rows_and_order_counts_on_readback(self):
        today=dt.datetime.now(ledger.TZ).date()
        lo,hi=str(today-dt.timedelta(days=89)),str(today-dt.timedelta(days=1))
        text=io.StringIO()
        writer=csv.DictWriter(text,list(self.one))
        writer.writeheader()
        writer.writerows([self.one,self.two])
        path=self.folder/'synthetic.zip'
        with zipfile.ZipFile(path,'w') as archive:
            archive.writestr('orders.csv',text.getvalue().encode('utf-8-sig'))
        rows,paid=profit_import.read_order_report(path)
        self.assertTrue(paid)
        for expected in (1,2):
            self.assertFalse(order_windows.outside_count(self.folder,1,rows,lo,hi,expected))
            ledger_import.order_snapshot(self.folder,1,rows,lo,hi,payments=paid)
            self.assertFalse(order_windows.missing_coverage(self.folder,1,today))
            self.assertEqual(self.aux.execute("select n from source_days where source='orders' and day=?",
                                             (self.a,)).fetchone()[0],2)
            self.assertEqual(tuple(self.aux.execute("select paid_n,deal_n from payment_days where day=?",
                                                   (self.a,)).fetchone()),(1,1))
            self.assertEqual(self.db.execute("select sum(qty) from p_sale").fetchone()[0],3)
        with self.aux:self.aux.execute('delete from payment_terms')
        self.assertTrue(order_windows.missing_coverage(self.folder,1,today))
        ledger_import.order_snapshot(self.folder,1,rows,lo,hi,payments=paid)
        self.assertFalse(order_windows.missing_coverage(self.folder,1,today))

    def test_repeated_order_amount_charged_once_while_each_sku_keeps_its_quantity(self):
        self.save()
        self.save(self.two,self.one)
        self.assertEqual(self.aux.execute("select count(*) from parts").fetchone()[0],2)
        self.assertEqual([tuple(r) for r in self.db.execute("select sn,income,qty from p_sale")],[('cart',1200,3)])
        proof=payment_evidence.read(self.folder,1)[self.a]
        self.assertTrue(proof['verified'],proof)
        self.assertEqual((proof['paidOrders'],proof['dealOrders'],proof['dealIncome']),(1,1,1200))
        book=self.book()
        self.assertEqual(len(book['orders']),1)
        self.assertEqual({r['sku']:r['qty'] for r in book['catalog']},{'a':2,'b':1})
        self.assertEqual(self.price()['orders'],1)
        self.assertEqual(self.book()['orders'][0]['cost'],587)
        rows,chosen=self.fx.results()
        for r in (rows[self.a],chosen[self.a]):
            self.assertEqual((r['orders'],r['income'],r['cost'],r['profit']),(1,1200,587,613),r)
        self.assertFalse(self.book()['orders'][0]['locked'])
        self.assertFalse(profit_store.data(self.folder,1)['incremental']['saleConflicts'])
        self.assertEqual(self.edit('order',sn='cart',mode='actual',total='5.01')['delta'],-86)
        self.assertEqual(self.fx.results()[1][self.a]['profit'],699)
        self.edit('undo',event=self.book()['log'][0]['id'])
        self.assertEqual(self.fx.results()[1][self.a]['profit'],613)
        self.edit('set',rows=[dict(sku='b',day=self.b,price='4')])
        self.assertEqual(self.book()['orders'][0]['cost'],587)
        self.edit('order',sn='cart',mode='ship',dispatch=self.b)
        self.assertEqual(self.book()['orders'][0]['cost'],662)
        self.edit('order',sn='cart',mode='default')
        self.assertEqual(self.book()['orders'][0]['cost'],587)

    def test_actual_cost_is_one_audited_order_even_without_sku_defaults(self):
        self.save()
        self.assertEqual(self.edit('order',sn='cart',mode='actual',total='0')['filled'],1)
        self.assertEqual(self.fx.results()[1][self.a]['profit'],1200)
        self.assertEqual(len(self.book()['log']),1)
        self.assertFalse(any(r['missing'] for r in self.book()['catalog']))
        self.edit('order',sn='cart',mode='default')
        self.assertIsNone(self.fx.results()[1][self.a]['profit'])
        self.assertEqual(self.fx.results()[0][self.a]['missingCostOrders'],1)
        self.assertEqual(set(self.fx.results()[0][self.a]['unpriced']),{'a','b'})

    def test_verified_line_level_prices_and_shared_once_per_order_freight(self):
        def line(row,paid,amount):
            return dict(row,**{'商品总价(元)':amount,'平台优惠折扣(元)':'1',
                '邮费(元)':'0','店铺优惠折扣(元)':'0','用户实付金额(元)':paid,'商家实收金额(元)':amount})
        self.save(line(self.one,'4','5'),line(self.two,'6','7'))
        self.assertTrue(payment_evidence.read(self.folder,1)[self.a]['verified'])
        def price(sku,freight):
            return dict(sku=sku,day=self.a,parts=dict(purchase='1',freight=freight,pack='0',labor='0',other='0'),
                        once=['freight'])
        self.edit('set',rows=[price('a','2'),price('b','2')])
        self.assertEqual(self.book()['orders'][0]['cost'],500)
        self.assertEqual(self.fx.results()[1][self.a]['profit'],700)
        self.edit('set',rows=[price('b','2.01')])
        self.assertIsNone(self.book()['orders'][0]['cost'])
        self.assertIsNone(self.fx.results()[1][self.a]['profit'])
        self.closed_ads()
        day=next(d for d in merchant_console.build(self.folder,1,'合成')[0]['days'] if d['day']==self.a)
        self.assertEqual((day['profit'],day['beforeCost'],day['missingCostOrders']),(None,1200,1))
        self.assertIn('扣商品成本前余额 ¥12.00',day['accounting']['reference'])
        self.assertFalse(day['estimated'])
        self.assertEqual([s['domain'] for s in day['accounting']['stops']],['orderCost'])
        self.assertNotIn('SKU',''.join(day['gaps']))
        self.edit('order',sn='cart',mode='actual',total='5.01')
        self.assertEqual(self.fx.results()[1][self.a]['profit'],699)

    def test_ambiguous_or_inconsistent_multiline_evidence_never_unlocks_by_amount(self):
        self.save()
        self.price()
        self.assertEqual(self.fx.results()[1][self.a]['profit'],613)
        for changed in (dict(样式ID='a'),dict(样式ID=''),dict(商品id=''),
                        {'支付时间':self.a+' 09:35:21'},{'订单成交时间':self.a+' 10:01:20'},
                        {'商家实收金额(元)':'12.01'},dict(订单状态='已收货')):
            with self.subTest(changed=changed),self.assertRaises(ValueError):
                self.save(self.one,dict(self.two,**changed))
            self.assertEqual(self.db.execute('select income from p_sale').fetchone()[0],1200)
            self.assertIsNone(self.fx.results()[1][self.a]['profit'])
            self.save()

    def test_initial_one_fen_mismatch_repairs_only_after_consistent_evidence(self):
        self.report(self.a,1,'12.01')
        with self.assertRaises(ValueError):self.save()
        self.assertFalse(self.db.execute("select 1 from p_sale").fetchone())
        self.report(self.a,1,'12.00')
        self.save()
        self.assertTrue(payment_evidence.read(self.folder,1)[self.a]['verified'])

    def test_lost_evidence_and_later_corrections_cannot_reuse_an_actual_cost(self):
        self.save()
        self.edit('order',sn='cart',mode='actual',total='5.01')
        with self.assertRaises(ValueError):
            self.save(self.one,dict(self.two,样式ID='changed'))
        self.assertIsNone(self.fx.results()[1][self.a]['profit'])
        self.save()
        self.assertEqual(self.fx.results()[1][self.a]['profit'],699)
        for sql in ["update parts set qty=3 where sku='b'","delete from parts where sku='b'",
                    "update parts set received=1201 where sku='a'","update parts set mid=2 where sku='b'"]:
            with self.subTest(sql=sql):
                with self.aux:self.aux.execute(sql)
                self.assertFalse(payment_evidence.read(self.folder,1)[self.a]['verified'])
                self.assertIsNone(self.fx.results()[1][self.a]['profit'])
                self.assertTrue(self.book()['orders'][0]['locked'])
                with self.aux:
                    self.aux.execute('delete from parts')
                self.save()

    def test_no_manual_overrides_or_partial_files_can_authorize_the_revenue(self):
        self.report(self.a,2,'12')
        with self.assertRaises(ValueError):self.save()
        with self.assertRaises(ValueError):
            self.edit('order',sn='cart',mode='actual',total='0')
        with self.assertRaises(ValueError):self.save(payments=False)
        self.assertFalse(self.db.execute("select 1 from p_sale").fetchone())

    def test_broken_payment_proof_or_missing_coverage_blocks_every_cost_surface(self):
        self.save()
        self.edit('order',sn='cart',mode='actual',total='5.01')
        self.closed_ads()
        for sql in ('delete from payment_orders','delete from payment_terms','delete from payment_days',
                    "delete from source_days where source='orders'","delete from source_days where source='payments'",
                    "update payment_orders set paid_at=replace(paid_at,substr(paid_at,12),'00:00:01')"):
            with self.subTest(sql=sql):
                with self.aux:self.aux.execute(sql)
                order=self.book()['orders'][0]
                self.assertTrue(order['locked'])
                self.assertIsNone(order['cost'])
                with self.assertRaises(ValueError):self.edit('order',sn='cart',mode='actual',total='0')
                info,tables,data=merchant_console.build(self.folder,1,'合成')
                day=next(r for r in info['days'] if r['day']==self.a)
                self.assertFalse(day['profitConfirmed'])
                self.assertIsNone(day['profit'])
                for r in merchant_console.item_tables(self.folder,1,tables,data)['items']['rows']:
                    self.assertEqual((r[10],r[11],r[19]),(None,None,None))
                with self.aux:self.aux.execute('delete from payment_orders')
                self.save()
                self.assertEqual(self.book()['orders'][0]['cost'],501)

    def test_incremental_primary_item_and_complete_cart_agree_without_losing_skus(self):
        self.save()
        self.price()
        self.closed_ads()
        d=dt.date.fromisoformat(self.a)
        t=incremental_collect.midnight(d)
        order=dict(order_time=t+300,confirm_time=t+3600,pay_status=2,order_status_str='已发货',
                   goods_amount=1200,shipping_amount=0,merchant_discount=0,
                   goods_id=101,spec='红',goods_number=2,extraGoodsList=[
                       dict(goods_id=102,spec='蓝',goods_number=1)])
        for qty in (1,2,None,1):
            order['extraGoodsList']=[dict(goods_id=102,spec='蓝',goods_number=qty)] if qty else []
            cache=dict(mid=1,since=self.a,through=self.a,stamp=ledger.stamp(),order_days=[self.a],
                       sales={},bills={},refunds={},bill_days=[],refund_days=[])
            with patch.object(incremental_collect,'merchant_pages',return_value={'cart':order}):
                incremental_collect.collect_orders(None,cache,d,d)
            incremental_profit.save_cache(self.folder,cache)
            info,tables,data=merchant_console.build(self.folder,1,'合成')
            day=next(r for r in info['days'] if r['day']==self.a)
            self.assertEqual(day['profitConfirmed'],qty==1,day['profitPendingReason'])
            self.assertEqual(day['payment']['verified'],qty==1)
            if qty!=1:
                self.assertIsNone(day['profit'])
                self.assertIsNone(day['cost'])
                self.assertTrue(self.book()['orders'][0]['locked'])
                continue
            self.assertEqual((day['detailOrders'],day['income'],day['cost'],day['profit']),(1,1200,587,613))
            rows=merchant_console.item_tables(self.folder,1,tables,data)['items']['rows']
            self.assertEqual(len(rows),1)
            self.assertEqual((rows[0][6],rows[0][10],rows[0][11],rows[0][19]),(3,1200,587,613))
            for name in ('样本甲','样本乙'):self.assertIn(name,rows[0][4])

    def test_cross_order_ambiguity_is_not_resolved_by_one_daily_sum(self):
        rows=[self.one,self.two,dict(self.one,订单号='other'),dict(self.two,订单号='other')]
        self.report(self.a,2,'36.00')
        with self.assertRaises(ValueError):self.save(*rows)
        self.assertFalse(self.db.execute('select 1 from p_sale').fetchone())
        self.report(self.a,2,'24.00')
        self.save(*rows)
        self.price()
        self.assertEqual(self.fx.results()[1][self.a]['profit'],1226)

    def test_atomic_failure_rolls_back_both_the_composition_and_its_money(self):
        self.save()
        self.price()
        self.report(self.a,2,'24.00')
        with self.aux:
            self.aux.execute("""create trigger broken before insert on payment_orders
                                begin select raise(abort,'failed'); end""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(self.one,self.two,dict(self.one,订单号='new'),dict(self.two,订单号='new'))
        for db,table in [(self.aux,'parts'),(self.aux,'payment_orders'),
                         (self.db,'p_sale_bundle'),(self.db,'p_sale')]:
            self.assertEqual([r[0] for r in db.execute(f'select distinct sn from {table}')],['cart'])

    def test_changed_bundle_digest_cannot_fall_back_to_an_override(self):
        self.save()
        self.edit('order',sn='cart',mode='actual',total='1.23')
        with self.db:self.db.execute("update p_sale_bundle set digest='wrong'")
        self.assertIsNone(self.book()['orders'][0]['cost'])
        self.assertFalse(payment_evidence.read(self.folder,1)[self.a]['verified'])
        self.assertIsNone(self.fx.results()[1][self.a]['profit'])
