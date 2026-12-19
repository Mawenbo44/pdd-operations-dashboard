"""Whole-order cash evidence and SKU-level costs for mixed carts. Synthetic stores only."""
import csv
import datetime as dt
import io
import json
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
        # These tests import actual reports. Simulating a refund or reading a
        # result must not issue a new order manifest with the time of the read.
        fixture.mock_order_coverage=False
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

    def test_cart_delivery_on_boundary_preserves_composition_and_closed_batch(self):
        import order_bundles
        t1=self.c+'T05:00:00+08:00'
        t2=ledger.stamp()
        self.report(self.b,0,'0')
        rows=[dict(r,订单成交时间=self.b+' 09:00:00',发货时间=self.b+' 12:00:00') for r in (self.one,self.two)]
        with patch.object(ledger,'stamp',return_value=t1):
            ledger_import.order_snapshot(self.folder,1,rows,self.a,self.b,payments=True)
        original=order_bundles.load(self.db,1)['cart']
        delivered=[dict(r,订单状态='已收货',确认收货时间=self.c+' 11:00:00') for r in reversed(rows)]
        for _ in range(2):
            ledger_import.order_snapshot(self.folder,1,delivered,self.a,self.a,payments=True)
        cart=order_bundles.load(self.db,1)['cart']
        self.assertEqual((cart['items'],cart['basis'],cart['status']),(original['items'],original['basis'],'已收货'))
        self.assertEqual([tuple(r) for r in self.aux.execute('select sku,status,checked from parts order by line')],
                         [('a','已收货',t1),('b','已收货',t1)])
        self.assertFalse(order_bundles.payment_mismatches(self.aux,1,{'cart':cart}))
        self.assertTrue(payment_evidence.read(self.folder,1)[self.b]['verified'])
        self.assertGreaterEqual(self.aux.execute('select checked from changes').fetchone()[0],t2)
        with self.assertRaises(ValueError):
            ledger_import.order_snapshot(self.folder,1,[dict(delivered[0],样式ID='extra'),delivered[1]],
                                         self.a,self.a,payments=True)
        self.assertEqual(order_bundles.load(self.db,1)['cart'],cart)

    def test_same_cart_on_partial_boundary_cannot_reopen_closed_day_or_clear_a_conflict(self):
        self.save()
        def edge(*rows):
            ledger_import.order_snapshot(self.folder,1,list(rows),self.b,self.c,payments=True)
        def saved():
            return [tuple(r) for r in self.aux.execute('select * from parts order by line')]
        original=saved()
        edge(self.two,self.one)
        self.assertEqual(original,saved())
        self.assertTrue(payment_evidence.read(self.folder,1)[self.a]['verified'])
        with self.assertRaises(ValueError):
            edge(self.one,dict(self.two,**{'商品数量(件)':'5'}))
        self.assertEqual(original,saved())
        self.assertFalse(payment_evidence.read(self.folder,1)[self.a]['verified'])
        edge(self.one,self.two)
        self.assertFalse(payment_evidence.read(self.folder,1)[self.a]['verified'])
        self.save()
        self.assertTrue(payment_evidence.read(self.folder,1)[self.a]['verified'])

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

    def refund(self,sn='cart',spec='蓝',qty=1,amount=330):
        self.fx.report(self.b,amount,1)
        self.fx.case('r',self.b,amount,sn=sn)
        self.fx.bill('b',self.b,-amount,sn=sn)
        with self.aux:
            self.aux.execute("update cases set spec=?,qty=?,order_amount=1000 where ref='r'",(spec,qty))
        self.closed_ads()

    def test_a_refund_on_another_order_keeps_its_own_debit_when_a_bundle_exists(self):
        self.save()
        self.price()
        self.refund(sn='earlier')
        report,tables,data=merchant_console.build(self.folder,1,'合成')
        self.assertEqual(tables['returns']['rows'][0][6:8],[330,0])
        self.assertEqual(data['incremental']['care']['rows'][0][5:7],[330,0])
        days={d['day']:d for d in report['days']}
        self.assertEqual((days[self.a]['profit'],days[self.b]['profit']),(613,-330))

    def test_refund_tracks_the_original_sku_but_margin_stays_with_the_order(self):
        self.save()
        self.price()
        self.refund()
        tables=merchant_console.fetch(self.folder,1,'合成','items')
        row,=tables['returns']['rows']
        self.assertEqual((row[3],row[5:8],row[13]),('b',[330,330,0],'部分退款，扣账一致'))
        self.assertEqual([r[:6] for r in tables['goods']['rows'] if r[0]==self.b],
                         [[self.b,'102','b',0,1,330]])
        item,=tables['items']['rows']
        self.assertEqual([item[k] for k in (6,10,11,14,19)],[3,1200,587,330,283])
        self.assertEqual(dict(tables['catalog']['rows']),{'101':'样本甲','102':'样本乙'})
        for sku in ('a','b'):self.assertIn('SKU '+sku,item[4])
        parts=tables['components']['rows']
        self.assertEqual(parts,[[self.a,'cart','101','a','样本甲','红',2],
                                [self.a,'cart','102','b','样本乙','蓝',1]])
        with zipfile.ZipFile(io.BytesIO(merchant_console.fetch(self.folder,1,'合成','export'))) as z:
            def read(label):
                name,=[n for n in z.namelist() if n.endswith(label+'.csv')]
                return list(csv.reader(io.StringIO(z.read(name).decode('utf-8-sig'))))[1:]
            self.assertEqual(read('多规格订单组成'),[list(map(str,r)) for r in parts])
            self.assertEqual(read('售后明细')[0][3],'b')
            whole,=read('成交订单')
            self.assertEqual([whole[i] for i in (10,11,14,19)],['12.00','5.87','3.30','2.83'])

    def test_same_variant_name_needs_exact_product_evidence_and_quantity_is_not_a_key(self):
        self.save(dict(self.one,商品规格='蓝'),self.two)
        self.price()
        self.refund()
        def read():
            _,t,_=merchant_console.build(self.folder,1,'合成')
            refund,=t['returns']['rows']
            self.assertEqual(refund[5:8],[330,330,0])
            return refund[3]
        self.assertIsNone(read())
        for title,sn,sku in [('样本','cart',None),('样本乙','another',None),('样本乙','cart','b')]:
            with self.db:
                self.db.execute('create table if not exists profit_source(shop,kind,id,data,primary key(shop,kind,id))')
                source=dict(id='r',goodsName=title,goodsSpec='蓝',orderSn=sn)
                self.db.execute("insert or replace into profit_source values(1,'refunds','r',?)",(json.dumps(source),))
            self.assertEqual(read(),sku)
        with self.aux:self.aux.execute('update cases set qty=2')
        self.assertIsNone(read())

    def test_separate_returns_across_days_reach_each_sku_and_one_order_margin(self):
        self.save()
        self.price()
        self.refund()
        self.fx.report(self.c,110,1)
        self.fx.case('r2',self.c,110,sn='cart')
        self.fx.bill('b2',self.c,-110,sn='cart')
        with self.aux:self.aux.execute("update cases set spec='红',order_amount=1000 where ref='r2'")
        self.fx.results()
        info,tables,data=merchant_console.build(self.folder,1,'合成')
        item,=merchant_console.item_tables(self.folder,1,tables,data)['items']['rows']
        self.assertEqual({r[3]:r[5] for r in tables['returns']['rows']},{'a':110,'b':330})
        days={d['day']:d['profit'] for d in info['days']}
        self.assertEqual([days[d] for d in self.fx.days],[613,-330,-110])
        self.assertEqual((item[14],item[19]),(440,173))

    def test_different_skus_of_one_product_keep_the_product_but_never_pick_a_primary_sku(self):
        self.save(self.one,dict(self.two,商品id='101',商品='样本甲'))
        self.price()
        self.closed_ads()
        data=merchant_console.fetch(self.folder,1,'合成','items')
        item,=data['items']['rows']
        self.assertEqual(item[2:5],['101','','样本甲'])
        for sku in ('a','b'):self.assertIn('SKU '+sku,item[5])
        self.assertEqual(item[10:12],[1200,587])
        self.assertEqual({r[3] for r in data['components']['rows']},{'a','b'})

    def test_refund_line_value_cannot_replace_what_the_buyer_paid_for_the_cart(self):
        def line(row,paid,amount):
            return dict(row,**{'商品总价(元)':amount,'平台优惠折扣(元)':'1',
                '邮费(元)':'0','店铺优惠折扣(元)':'0','用户实付金额(元)':paid,'商家实收金额(元)':amount})
        self.save(line(self.one,'4','5'),line(self.two,'6','7'))
        self.price()
        self.refund(amount=600)
        _,tables,_=merchant_console.build(self.folder,1,'合成')
        refund,=tables['returns']['rows']
        self.assertEqual((refund[3],refund[13]),('b','部分退款，扣账一致'))
        self.assertEqual(tables['refundlinks']['rows'][0][7],1000)

    def test_all_items_refunded_before_dispatch_are_counted_without_guessing_sku_revenue(self):
        self.whole_return()
        info,tables,_=merchant_console.build(self.folder,1,'合成')
        refunds,=tables['returns']['rows']
        self.assertEqual((refunds[3],refunds[18],info['missingSku']),(None,'多规格整单退款',0))
        self.assertEqual(refunds[5:8],[1200,1200,0])
        self.assertEqual(sorted(r[1:6] for r in tables['goods']['rows'] if r[0]==self.b),
                         [['101','a',0,2,None],['102','b',0,1,None]])
        self.assertEqual(sorted(r[1:5] for r in tables['products']['rows'] if r[0]==self.b),
                         [['101',0,2,None],['102',0,1,None]])
        days={d['day']:d for d in info['days']}
        self.assertEqual((days[self.a]['cost'],days[self.a]['profit'],days[self.b]['profit']),(0,1200,-1200))
        self.assertEqual(self.book()['orders'][0]['locked'],'发货前全额退款')
        with self.aux:self.aux.execute("update cases set qty=1")
        info,tables,_=merchant_console.build(self.folder,1,'合成')
        self.assertEqual(tables['returns']['rows'][0][18],'待核')
        self.assertFalse(any(d['profitConfirmed'] for d in info['days'] if d['day'] in (self.a,self.b)))

    def whole_return(self,*,one_product=False,status='未发货，退款成功'):
        if one_product:self.two.update(商品id='101',商品='样本甲')
        self.save(*(dict(r,订单状态=status,**{'用户实付金额(元)':'12','平台优惠折扣(元)':'0'})
                    for r in (self.one,self.two)))
        self.price()
        self.refund(spec='',qty=3,amount=1200)
        with self.aux:self.aux.execute("update cases set order_amount=1200,kind='未发货退款'")
        with self.db:self.db.execute("update p_ref set kind='未发货退款'")

    def test_whole_return_in_one_product_retains_one_product_amount(self):
        self.whole_return(one_product=True)
        _,tables,_=merchant_console.build(self.folder,1,'合成')
        self.assertEqual([r[1:5] for r in tables['products']['rows'] if r[0]==self.b],
                         [['101',0,3,1200]])
        self.assertEqual(sorted(r[4] for r in tables['goods']['rows'] if r[0]==self.b),[1,2])
        self.assertTrue(all(r[5] is None for r in tables['goods']['rows'] if r[0]==self.b))

    def test_pre_dispatch_claim_against_a_shipped_bundle_pauses_both_days(self):
        self.whole_return(status='已发货')
        info,tables,_=merchant_console.build(self.folder,1,'合成')
        self.assertEqual(tables['returns']['rows'][0][18],'待核')
        self.assertEqual(self.book()['orders'][0]['locked'],'发货前退款履约凭据待核')
        self.assertIsNone(self.book()['orders'][0]['cost'])
        for day in info['days']:
            if day['day'] in (self.a,self.b):
                self.assertIsNone(day['profit'])
                self.assertFalse(day['profitConfirmed'])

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

    def test_excel_prices_each_item_but_the_preview_counts_one_order(self):
        from test_cost_book import filled
        import cost_sheet
        self.save()
        sheet=cost_sheet.template(self.book(),1)
        _,*lines=cost_sheet.xlsx(sheet)
        self.assertEqual({(r[0],r[6]) for r in lines},{('a','101'),('b','102')})
        entries={}
        for i,line in enumerate(lines,2):
            entries[f'D{i}']=self.a
            entries[f'E{i}']={'a':'1.31','b':'3.25'}[line[0]]
        edited=filled(sheet,entries)
        with self.assertRaises(ValueError):cost_sheet.decode(edited,2)
        rows=cost_sheet.decode(edited,1,with_source=True)
        impact=self.edit('import',rows=rows)
        self.assertEqual((impact['orders'],impact['filled'],impact['filledCost']),(1,1,587))
        self.assertEqual(self.fx.results()[1][self.a]['profit'],613)
        with self.assertRaises(ValueError):self.edit('import',rows=rows)
        self.assertEqual(len(self.book()['log']),1)
        self.edit('undo',event=self.book()['log'][0]['id'])
        self.assertIsNone(self.fx.results()[1][self.a]['profit'])

    def test_live_primary_amount_is_not_evidence_for_an_entire_mixed_order(self):
        import receivable_check
        confirm=incremental_collect.midnight(dt.date.fromisoformat(self.a))+3600
        primary=dict(confirm_time=confirm,pay_status=2,order_status_str='已发货，退款成功',
                     goods_amount=1200,shipping_amount=0,merchant_discount=0)
        for field in ('extraGoodsList','supplementItems'):
            _,amount=receivable_check.verify_record(dict(primary,**{field:[{'goods_id':12}]}),self.a)
            self.assertIsNone(amount)

    def test_zero_price_gift_still_consumes_stock_and_requires_complete_line_terms(self):
        gift=dict(self.two,**{'商品总价(元)':'3','平台优惠折扣(元)':'0','邮费(元)':'0',
                        '店铺优惠折扣(元)':'3','用户实付金额(元)':'0','商家实收金额(元)':'0'})
        self.save(self.one,gift)
        self.price()
        order=self.book()['orders'][0]
        self.assertEqual((order['qty'],order['cost']),(3,587))
        self.assertEqual(self.fx.results()[1][self.a]['profit'],613)
        with self.assertRaises(ValueError):self.save(self.one,dict(gift,**{'店铺优惠折扣(元)':'2.99'}))
        with self.assertRaises(ValueError):self.save(self.one,dict(gift,**{'邮费(元)':''}))
        with self.assertRaises(ValueError):self.save(dict(gift,样式ID='a'),gift)

    def test_unique_composition_survives_another_orders_marketing_discount(self):
        import discount_evidence
        def line(row,paid,amount):
            return dict(row,**{'商品总价(元)':amount,'平台优惠折扣(元)':'1',
                '邮费(元)':'0','店铺优惠折扣(元)':'0','用户实付金额(元)':paid,'商家实收金额(元)':amount})
        self.report(self.a,2,'24.25')
        other=dict(self.one,订单号='other',**{'商品总价(元)':'12.25','邮费(元)':'0','店铺优惠折扣(元)':'0.25'})
        self.save(line(self.one,'4','5'),line(self.two,'6','7'),other)
        self.price()
        cache=dict(mid=1,since=self.a,through=self.a,stamp=ledger.stamp(),order_days=[self.a],
                   sales={'cart':[self.a,None,'101','红',2],'other':[self.a,1200,'101','红',2]},
                   orderItems={'cart':[['101','a','红',2],['102','b','蓝',1]]},
                   bills={},refunds={},bill_days=[],refund_days=[])
        incremental_profit.save_cache(self.folder,cache)
        self.assertEqual(len(self.book()['orders']),2)
        self.assertIsNone(self.fx.results()[1][self.a]['profit'])
        discount_evidence.init(self.aux)
        discount_evidence.save(self.aux,1,'other',self.a,1225,1200,dict(marketing=25,multi=0,threshold=0))
        day=self.fx.results()[1][self.a]
        self.assertEqual((day['income'],day['cost'],day['profit']),(2400,849,1551),day['gaps'])
        with self.aux:self.aux.execute("update parts set total=total+1 where sku='b'")
        self.assertIsNone(self.fx.results()[1][self.a]['profit'])

    def test_unreadable_bundle_policy_never_uses_an_older_version(self):
        self.save()
        self.price()
        self.edit('bundleFees',day=self.a,mode='max')
        self.edit('bundleFees',day=self.b,mode='strict')
        self.closed_ads()
        def view():
            return {r['day']:r for r in merchant_console.build(self.folder,1,'合成')[0]['days']}
        self.assertEqual(view()[self.a]['profit'],613)
        with self.db:
            self.db.execute("update p_cost_policy set body='{' where since=? and kind='bundleFees'",(self.a,))
        days=view()
        self.assertIsNone(days[self.a]['profit'])
        self.assertIsNone(days[self.a]['cost'])
        self.assertTrue(days[self.b]['profitConfirmed'])
        rates=cost_book.Rates.from_db(self.db,1,isolate_conflicts=True)
        self.assertIsNone(rates.fee_rule(self.a))
        self.assertEqual(rates.fee_rule(self.b),{'mode':'strict'})
        with self.assertRaises(ValueError):self.book()
        # An undecodable start date cannot be ordered relative to any other revision.
        with self.db:
            self.db.execute("update p_cost_policy set since='bad-date' where since=? and kind='bundleFees'",(self.a,))
        days=view()
        self.assertIsNone(days[self.a]['profit'])
        self.assertTrue(days[self.b]['profitConfirmed'])
        with self.assertRaises(ValueError):self.book()

    def test_mixed_fixed_prices_are_strict_by_default_and_versioned_only_on_opt_in(self):
        self.save()
        def price(sku,freight,pack):
            return dict(sku=sku,day=self.a,parts=dict(purchase='1',freight=freight,pack=pack,labor='0',other='0'),
                        once=['freight','pack'])
        self.edit('set',rows=[price('a','2','1'),price('b','3','0.5')])
        self.assertIsNone(self.book()['orders'][0]['cost'])
        self.edit('bundleFees',day=self.b,mode='max')
        self.assertIsNone(self.book()['orders'][0]['cost'])
        result=self.edit('bundleFees',day=self.a,mode='max')
        self.assertEqual((result['filled'],result['filledCost']),(1,700))
        self.assertEqual(self.fx.results()[1][self.a]['profit'],500)
        event=self.book()['log'][0]['id']
        self.edit('undo',event=event)
        self.assertIsNone(self.book()['orders'][0]['cost'])
        self.edit('order',sn='cart',mode='actual',total='4.25')
        self.edit('bundleFees',day=self.a,mode='max')
        self.assertEqual(self.book()['orders'][0]['cost'],425)
        with self.assertRaises(ValueError):self.edit('bundleFees',day=self.a,mode='average')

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
                    "update parts set checked='old' where sku='b'","update payment_terms set checked='old'",
                    "update payment_orders set checked='old'",
                    "update source_days set stamp='old' where source='orders'",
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
