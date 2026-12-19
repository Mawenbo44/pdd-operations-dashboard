"""Independent expected fen for different fulfilment models. All shops are synthetic."""
from contextlib import closing
import csv
import io
from pathlib import Path
import sqlite3
import sys
import unittest
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import cost_book
import merchant_console as desk
import test_multishop_accounting as stores
import test_order_bundles as carts


class TradingProfiles(unittest.TestCase):
    def cart(self):
        shop=carts.MixedCart()
        self.addCleanup(shop.doCleanups)
        shop.setUp()
        return shop

    def verified(self,folder,mid,expected):
        key=folder,mid,'同名测试店'
        # The two stores may have identical order numbers, dates, and names.
        for _ in range(2):
            sig=desk.fingerprint(folder)
            self.assertIsNotNone(desk.prepare_summary(*key,sig))
            summary=desk.cached_summary(*key)
            days={row['day']:row for row in summary['days']}
            for day,(cost,profit) in expected.items():
                row=days[day]
                self.assertEqual(row['accounting']['replay'],'verified',(day,row['gaps']))
                self.assertTrue(row['profitConfirmed'])
                self.assertEqual((row['cost'],row['profit']),(cost,profit))
            self.assertEqual(summary['inspection']['verified'],len(expected))
            with zipfile.ZipFile(io.BytesIO(desk.fetch(*key,'export'))) as archive:
                rows=csv.DictReader(io.StringIO(archive.read('01 经营日报.csv').decode('utf-8-sig')))
                included={r['日期']:r for r in rows if r['日期'] in expected}
            self.assertEqual(set(included),set(expected))
            for day,(cost,profit) in expected.items():
                self.assertEqual(included[day]['明细复算'],'逐项相符')
                self.assertEqual(included[day]['商品成本（元）'],stores.yuan(cost))
                self.assertEqual(included[day]['经营利润（元）'],('-' if profit<0 else '')+stores.yuan(abs(profit)))
            self.assertEqual(desk.fingerprint(folder),sig)

    def test_apparel_two_sizes_and_separate_partial_refunds(self):
        shop=self.cart()
        small=dict(shop.one,商品='上衣',商品规格='小码')
        large=dict(shop.two,商品id='101',商品='上衣',商品规格='大码')
        shop.save(small,large)
        shop.price()
        shop.refund(spec='大码')
        shop.fx.report(shop.c,110,1)
        shop.fx.case('second',shop.c,110,sn='cart')
        shop.fx.bill('second',shop.c,-110,sn='cart')
        with shop.aux:shop.aux.execute("update cases set spec='小码',order_amount=1000 where ref='second'")
        shop.fx.results()
        self.verified(shop.folder,1,{shop.a:(587,613),shop.b:(0,-330),shop.c:(0,-110)})
        item,=desk.fetch(shop.folder,1,'同名测试店','items')['items']['rows']
        self.assertEqual((item[10],item[11],item[14],item[19]),(1200,587,440,173))

    def test_fresh_food_paid_goods_plus_free_gift_fixed_shipping_and_packaging(self):
        shop=self.cart()
        food=dict(shop.one,商品='样本鲜果')
        gift=dict(shop.two,商品='样本赠品',**{'商品总价(元)':'3','平台优惠折扣(元)':'0','邮费(元)':'0',
                 '店铺优惠折扣(元)':'3','用户实付金额(元)':'0','商家实收金额(元)':'0'})
        shop.save(food,gift)
        shop.closed_ads()
        def version(sku,unit,post):
            return dict(sku=sku,day=shop.a,parts=dict(purchase=unit,freight=post,pack='0.25',
                        labor='0.03',other='0'),once=['freight','pack'])
        shop.edit('set',rows=[version('a','1.10','3.99'),version('b','0.01','1')])
        # No implied rule for unequal freight. The owner's dated opt-in is required.
        before=desk.fetch(shop.folder,1,'同名测试店','summary')
        self.assertEqual(before['inspection']['beforeCost'],1)
        self.assertIsNone(next(d['profit'] for d in before['days'] if d['day']==shop.a))
        shop.edit('bundleFees',day=shop.a,mode='max')
        # 2*(110+3) + (1+3) + 399 + 25 = 654, once per order.
        self.verified(shop.folder,1,{shop.a:(654,546),shop.b:(0,0),shop.c:(0,0)})

    def test_wholesale_fee_per_parcel_and_effective_cost_versions(self):
        s=stores.NewStores()
        self.addCleanup(s.doCleanups)
        mid=12
        folder,target=s.populate(mid,n=9)
        dates=sorted(target)
        split=dates[15]
        rates={'a':80,'b':161,'c':453}
        with closing(sqlite3.connect(folder/'pdd.db')) as db,db:
            changes=[]
            for sku,price in rates.items():
                for since,increase in ((dates[0],0),(split,19)):
                    rate=cost_book.make_rate(dict(parts=dict(purchase=stores.yuan(price+increase),
                        freight='1.03',pack='0.12',labor='0.02',other='0.07'),once=['freight']))
                    old=None if increase else dict(unit=price,fixed=0)
                    changes.append([[sku,since],old,rate])
            cost_book.persist(db,mid,changes,'set','合成样本',{})
            # The reference quantities are read without the production cost resolver.
            units=dict(db.execute('select day,sum(qty) from p_sale where mid=? and day is not null group by day',(mid,)))
        expected={}
        for day,original in target.items():
            cost=original['cost']+original['orders']*103+units[day]*(21+(19 if day>=split else 0))
            expected[day]=cost,original['income']-cost-original['spend']-original['fee']
        self.verified(folder,mid,expected)
