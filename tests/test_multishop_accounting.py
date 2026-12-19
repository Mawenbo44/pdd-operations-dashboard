"""Different source combinations on the same dates and with reused order numbers."""
from collections import Counter
from contextlib import closing
import csv
import datetime as dt
import io
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import ad_ledger, business_ledger as ledger, collect_phase, detail_store
import discount_evidence, incremental_profit, ledger_import, merchant_console, profit_store
import merchant_exports
from test_sync_recovery import workbook


def yuan(v):
    return f'{v//100}.{v%100:02d}'


class NewStores(unittest.TestCase):
    def populate(self,mid,n=25):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        rng=random.Random(mid)
        today=dt.datetime.now(ledger.TZ).date()
        first=today-dt.timedelta(days=35)
        last=first+dt.timedelta(days=29)
        dates=ledger.dates(first,last)
        target={d:Counter() for d in dates}
        products={'a':80,'b':161,'c':453}
        rows,discounts,sales=[],{},{}
        for i,day in enumerate(dates):
            for j in range(n):
                sn=f'test-{i}-{j}'
                done=None if j%7==1 else dates[min(29,i+(j%4==2))]
                buyer=rng.randrange(1,1600)
                platform=rng.randrange(0,225) if j%3 else 0
                net=buyer+platform
                postage=min(net,rng.randrange(0,50)) if j%4==0 else 0
                marketing=rng.randrange(1,20) if mid%2 and j%6==0 else 0
                multi=rng.randrange(0,40) if j%5==0 else 0
                threshold=rng.randrange(0,25) if j%2 else 0
                reduction=marketing+multi+threshold
                gross=net+reduction-postage
                sku=rng.choice(list(products))
                units=rng.randint(1,4)
                rows.append({'订单号':sn,'订单状态':('已发货' if done else '未成交，退款成功'),
                    '支付时间':day+' 18:00:00','订单成交时间':done+' 19:00:00' if done else '',
                    '用户实付金额(元)':yuan(buyer),'平台优惠折扣(元)':yuan(platform),
                    '商品id':'7','样式ID':sku,'商品规格':sku,'商品':'合成','商品数量(件)':str(units),
                    '商品总价(元)':yuan(gross),'邮费(元)':yuan(postage),'店铺优惠折扣(元)':yuan(reduction),
                    '商家实收金额(元)':yuan(net) if done else '','多多支付立减金额(元)':yuan(int(j%9==0))})
                target[day].update(gmv=net+marketing,marketing=marketing)
                if reduction and mid%2:
                    discounts[sn]=(done or day,gross,net,dict(marketing=marketing,multi=multi,threshold=threshold))
                if done:
                    sales[sn]=[done,net,'7',sku,units]
                    target[done].update(income=net,orders=1,cost=units*products[sku])
        rng.shuffle(rows)
        collect_phase.initialize(root)
        with patch.object(profit_store,'DB',root/'pdd.db'):
            with closing(profit_store.connect()) as db,db:
                db.execute("insert into p_loaded values(?,'refunds',?,?,0)",(mid,dates[0],dates[-1]))
                db.executemany("insert into p_cost(mid,sku,since,cents) values(?,?,?,?)",
                               [(mid,sku,dates[0],value) for sku,value in products.items()])
            with closing(detail_store.connect(root/'pdd.db')) as db:
                detail_store.save_daily(db,mid,[dict(stateDate=d,payOrdrCnt=n,payOrdrAmt=yuan(t['gmv']),
                    payOrdrUsrCnt=n-1,payUvRto=1,sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0) for d,t in target.items()])
                for d in dates:detail_store.save_promotion_day(db,mid,dt.date.fromisoformat(d),[],'test')
            for _ in range(2):ledger_import.order_snapshot(root,mid,rows,dates[0],dates[-1],payments=True)
        with closing(ledger.connect(root)) as db:
            discount_evidence.init(db)
            with db:
                ledger.record(db,mid,'refunds',dict.fromkeys(dates,0))
                ledger.record(db,mid,'bills',dict.fromkeys(dates,1))
                for d in dates:
                    fee=rng.randrange(1,31)
                    spend=rng.randrange(1,500)
                    target[d].update(fee=fee,spend=spend)
                    db.execute("""insert into bills values(?,?,?,'',?,'技术服务费','技术服务费',
                                  '技术服务费-技术服务费','{}')""",(mid,'cost-'+d,d,-fee))
            # New reports include settlement coupons. Legacy reports expose spend only.
            header=['日期','总营销花费(元)','推广花费(元)','结算券花费(元)'] if mid%2 else ['日期','花费(元)']
            def line(day,spend,coupon):
                return [day,yuan(spend+coupon),yuan(spend),yuan(coupon)] if mid%2 else [day,yuan(spend)]
            report=root/'sample.xls'
            report.write_bytes(workbook([header]+[line(d,t['spend'],99) for d,t in target.items()]+[
                 line('总计',sum(t['spend'] for t in target.values()),99*len(dates))]))
            for _ in range(2):merchant_exports.save_promotion(db,mid,report,first,last)
            ad_ledger.save(db,mid,first,last,[
                [d.replace('-','/')+' 10:30:00',d,'现金','支出','-'+yuan(t['spend']),'0','推广支出']
                for d,t in target.items()],len(dates))
            for sn,args in discounts.items():discount_evidence.save(db,mid,sn,*args)
        incremental_profit.save_cache(root,dict(mid=mid,since=dates[0],through=dates[-1],stamp=ledger.stamp(),
                 order_days=dates,bill_days=dates,refund_days=dates,sales=sales,bills={},refunds={}))
        return root,target

    def test_first_import_cost_commit_releases_complete_days_without_recollecting(self):
        import traffic,cost_book,sqlite3
        root,expected=self.populate(1,n=12)
        first,last=min(expected),max(expected)
        def report():
            return merchant_console.fetch(root,1,'合成店铺','summary')
        # Profit can be certified while the traffic used on the overview is still absent.
        original=report()
        self.assertEqual(original['inspection']['verified'],30)
        self.assertFalse(original['home']['ready'])
        self.assertEqual(original['home']['blocked'][first],['collect.traffic'])
        with closing(sqlite3.connect(root/'pdd.db')) as db,db:
            db.execute("delete from p_cost where mid=1 and sku='a'")
        with closing(ledger.connect(root)) as db:
            traffic.init(db)
            with db:
                db.executemany("insert into traffic values(1,?,'',100,130,null,?)",
                               [(day,ledger.stamp()) for day in expected])
                ledger.record(db,1,'traffic',dict.fromkeys(expected,1))
        missing=report()
        self.assertIn('owner.cost',missing['home']['blocked'][first])
        self.assertTrue(0<len(missing['home']['ready'])<len(expected))
        book=cost_book.handle(root,1)
        change=dict(op='set',action='preview',revision=book['revision'],
                    rows=[dict(sku='a',day=first,price='0.80')])
        preview=cost_book.handle(root,1,change)
        self.assertEqual(report()['home'],missing['home'])
        cost_book.handle(root,1,dict(change,action='commit',ticket=preview['ticket']))
        restored=report()
        self.assertEqual(restored['home']['ready'],sorted(expected))
        self.assertNotEqual(restored['snapshot'],missing['snapshot'])
        self.assertEqual(restored['sync'],missing['sync'])
        for row in restored['days']:
            if row['day'] not in expected:continue
            e=expected[row['day']]
            self.assertEqual(row['profit'],e['income']-e['cost']-e['spend']-e['fee'])
        decisions=merchant_console.fetch(root,1,'合成店铺','decisions',window=(first,last))
        self.assertEqual(decisions['snapshot'],restored['snapshot'])
        self.assertEqual(decisions['home'],dict(version=1,current=True,prior=False))
        self.assertEqual(decisions['totals']['current']['profit'],
                         sum(row['profit'] for row in restored['days'] if row['day'] in expected))

    def test_six_first_syncs_same_names_independent_expected_profit(self):
        for mid in range(1,7):
            with self.subTest(mid=mid):
                root,expected=self.populate(mid)
                info=merchant_console.fetch(root,mid,'合成店铺','summary')
                actual={r['day']:r for r in info['days'] if r['day'] in expected}
                self.assertEqual(len(actual),30)
                for day,r in actual.items():
                    wanted=expected[day]
                    self.assertTrue(r['profitConfirmed'],(day,r['accounting'],r['gaps']))
                    self.assertTrue(r['payment']['verified'])
                    self.assertEqual(r['payment'].get('marketingDiscount',0),wanted['marketing'])
                    self.assertEqual(r['detailOrders'],wanted['orders'])
                    self.assertEqual(r['reportedOrders'],25)
                    self.assertEqual(r.get('settlementCoupons'),99 if mid%2 else None)
                    self.assertEqual(r.get('marketingSpend'),wanted['spend']+99 if mid%2 else None)
                    for k in ('income','cost','spend','fee','gmv'):
                        self.assertEqual(r[k],wanted[k],(day,k))
                    self.assertEqual(r['profit'],wanted['income']-wanted['cost']-wanted['spend']-wanted['fee'])
                if mid==1:
                    with zipfile.ZipFile(io.BytesIO(merchant_console.fetch(root,mid,'合成店铺','export'))) as archive:
                        lines=csv.DictReader(io.StringIO(archive.read('01 经营日报.csv').decode('utf-8-sig')))
                        exported=[r for r in lines if r['日期'] in actual]
                    self.assertEqual(len(exported),30)
                    for r in exported:
                        self.assertEqual(r['对账规则'],info['accountingRules']['version'])
                        self.assertFalse(r['处理类别'])
                        self.assertEqual(r['其中结算券花费（元）'],'0.99')
                        row=actual[r['日期']]
                        for k,column in [('freight','支付邮费（元）'),('marketingDiscount','商家营销优惠（元）')]:
                            self.assertEqual(r[column],yuan(row['payment'][k]))
