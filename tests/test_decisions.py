import datetime as dt
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import decisions as dec


def sample():
    t=dt.date(2026,1,15)
    data={'today':str(t),'first':'2026-01-01','days':[],'sync':{}}
    tabs={key:{'rows':[]} for key in ('changes','traffic','adproducts','returns','aging','expenses','moves','balance')}
    tabs['expenses']['fields']='日期 技术服务费 退还 退券 扣款 售后 运费 活动 补回 服务'.split()
    items=[]
    for i in range(14):
        d=str(t-(14-i)*dec.DAY)
        now=i>=7
        inc,cost,refund,spend,fee,profit=(1060000,565000,118000,222000,55000,70000) if now else (1000000,520000,100000,180000,50000,120000)
        data['days'].append(dict(day=d,reportedOrders=1,orders=1,gmv=inc,income=inc,cost=cost,
            refund=refund,spend=spend,fee=fee,other=30000,profit=profit,buyers=1,pv=180,uv=120 if now else 100,
            debited=refund,refundOrders=1,unassigned=0,adCredit=0,adNet=inc,adRevenue=inc,views=1000,clicks=10,
            gaps=[],audit='核心核验通过',estimated=False,adStatus='金额相符',incomeEstimated=False,
            available=dict.fromkeys(['orders','trade','bills','debits','refunds','ads','traffic'],True)))
        items.append([d,str(i),'g','s','示例商品','一件装',1,inc,inc-100,100,inc,cost,'已收货','已核',refund,0,0,'已核'])
        tabs['changes']['rows'].append([d,str(i),'已发货','已收货'])
        tabs['traffic']['rows'].append([d,'g',100,120,1,1,0])
        tabs['adproducts']['rows'].append([d,'g','商品','计划',spend,inc,inc])
        tabs['returns']['rows'].append([d,'r',str(i),'s',1,refund,refund,0,None,'退款','退款成功','包装破损'])
        tabs['expenses']['rows'].append([d,-fee]+[0]*9+[fee,30000,'已核账单'])
        tabs['balance']['rows'].append([d,'11:00',600,450,150,0,'未显示限制'])
    stock=[['2026-01-15 08:00','g','s','示例商品','一件装','在售',0,1300,900,20]]
    return data,tabs,items,stock


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.data,self.tabs,self.items,self.stock=sample()

    def run_report(self,window=None):
        return dec.analyze(self.data,self.tabs,self.items,self.stock,window)

    def cards(self):
        return {c['id']:c for c in self.run_report()['cards']}

    def test_mobile_overview_uses_same_released_dates_as_the_web_summary(self):
        window=('2026-01-08','2026-01-14')
        def published():
            home=self.run_report(window)['home']
            return home['current'],home['prior']
        self.assertEqual(published(),(False,False))
        dates=[r['day'] for r in self.data['days']]
        self.data['home']=dict(version=1,ready=dates,blocked={})
        self.assertEqual(published(),(True,True))
        dates.remove('2026-01-02')
        self.assertEqual(published(),(True,False))
        self.data['home']['blocked']['2026-01-11']=['conflict.refund']
        self.assertEqual(published(),(False,False))
        self.data['home']['blocked'].clear()
        self.data['sync']['busy']=True
        self.assertEqual(published(),(False,False))
        self.data['sync'].clear()
        self.data['days'][-1]['profitConfirmed']=False
        self.assertEqual(published(),(False,False))

    def test_main_reason_uses_its_own_sku_and_checkable_action(self):
        claims=self.tabs['returns']['rows'][-7:]
        for i,row in enumerate(claims):
            row[11]='包装破损' if i<4 else '尺码不合适'
            row[3]=['纸箱','纸箱','袋装','瓶装','大码','大码','大码'][i]
        card=self.cards()[11]
        self.assertIn('纸箱',card['evidence'])
        self.assertNotIn('大码',card['evidence'])
        self.assertIn('包装',card['action'])
        self.assertIn('破损',card['action'])
        self.data['days'][-1]['refundCases']=2
        self.assertEqual(self.cards()[11]['status'],'待核')

    def test_missing_claims_are_not_confirmed_zero(self):
        self.tabs['returns']['rows'].clear()
        for day in self.data['days']:
            day.update(refundOrders=0,refundCases=0)
        self.data['days'][-1]['refundCases']=1
        self.assertIn('未对齐',str(self.cards()[11]))

    def test_complete_scenarios(self):
        cards=self.cards()
        self.assertEqual(set(cards),set(range(2,18)))
        checks={2:'¥74,200.00',3:'已收货',4:'毛利',5:'可售量为零',6:'实付均值',7:'转化率',
                8:'支付 7 件',9:'净投产',10:'未分到商品',11:'包装破损',12:'单均成本',13:'−¥3,500.00',
                14:'待核 0 单',15:'划转',16:'较上次',17:'7/7'}
        for n,expected in checks.items():
            with self.subTest(index=n):
                self.assertIn(expected,cards[n]['fact'])
                for field in ('basis','check','target','sample','action'):
                    self.assertTrue(cards[n][field])
                self.assertNotIn(cards[n]['status'],('样本不足','待核'))
        self.assertEqual(cards[13]['impact'],-350000)
        self.assertIn('推广 −¥2,940.00',cards[13]['evidence'])

    def test_insufficient_data_for_all(self):
        self.data['days']=[]
        self.stock.clear()
        self.items.clear()
        for t in self.tabs.values():t['rows'].clear()
        for num,c in self.cards().items():
            with self.subTest(index=num):
                self.assertIn(c['status'],('待核','样本不足'))
                self.assertNotIn('¥0.00',c['fact'])
        self.assertEqual(dec.compare([],[])['status'],'样本不足')

    def test_official_totals_survive_missing_detail_without_an_inferred_margin(self):
        day=self.data['days'][-1]
        day['available']['orders']=False
        day.update(orderSource='交易日报',detailOrders=None,income=None,profit=None)
        result=self.run_report()
        self.assertEqual(result['totals']['current']['gmv'],7420000)
        self.assertEqual(result['totals']['current']['orders'],7)
        for key in ('income','profit','cost'):
            self.assertIsNone(result['totals']['current'][key])
        day['available']['trade']=False
        self.assertIsNone(self.run_report()['totals']['current']['gmv'])

    def test_split_payments_do_not_hide_verified_sales_or_unlock_profit(self):
        day=self.data['days'][-1]
        day.update(orders=8,reportedOrders=8,detailOrders=1,profit=None,
                   gaps=['支付与成交分列'],orderSource='支付与成交分列')
        day['available'].update(orders=False,dealEvidence=True)
        report=self.run_report()
        self.assertEqual(report['totals']['current']['orders'],14)
        self.assertEqual(report['totals']['current']['income'],7420000)
        self.assertIsNone(report['totals']['current']['profit'])
        self.assertIn('毛利',self.cards()[4]['fact'])
        self.items[-1][10]+=1
        self.assertEqual(self.cards()[4]['status'],'待核')
        day['available']['dealEvidence']=False
        self.assertIsNone(self.run_report()['totals']['current']['income'])

    def test_cost_gap_is_local_and_waived_zero_is_not_a_gap(self):
        self.items[-1][11]=None
        self.data['days'][-1].update(profit=None,cost=None,gaps=['SKU 成本或件数待核'])
        c=self.cards()
        self.assertTrue(all(c[i]['status']=='待核' for i in (4,12,13,17)))
        self.assertNotEqual(c[7]['status'],'待核')
        self.assertEqual(c[6]['status'],'关注')
        self.items[-1][11]=0
        self.assertNotEqual(self.cards()[12]['status'],'待核')

    def test_missing_actual_debit_ad_conflict_stale_and_partial_traffic(self):
        self.tabs['returns']['rows'][-1][6]=None
        self.data['days'][-1]['available'].update(ads=False,debits=False)
        self.data['days'][-1].update(adDelta=100)
        self.stock[0][0]='2025-12-03 08:30'
        self.tabs['traffic']['rows'][-1][2]=None
        cards=self.cards()
        for i in (5,9,10,11,13):
            self.assertEqual(cards[i]['status'],'待核')
        self.assertIn('缺扣账依据 1',cards[11]['evidence'])
        self.assertEqual(cards[8]['status'],'样本不足')

    def test_partial_refund_reduces_receivable_but_is_not_a_missing_or_paid_debit(self):
        from refund_links import ACCRUAL_NOTE
        claim=self.tabs['returns']['rows'][-1]
        d,ref,sn=claim[:3]
        claim[1]='only'
        claim[6:8]=[None,None]
        claim.extend([1,None,ACCRUAL_NOTE,d,d,0])
        day=self.data['days'][-1]
        day.update(debited=0,refundCoupon=0,receivableRefund=claim[5])
        def review(offset):
            result=dec.analyze(self.data,self.tabs,self.items,self.stock,offsets={'only':(sn,offset)})
            return next(c for c in result['cards'] if c['id']==11)
        card=review(claim[5])
        self.assertNotEqual(card['status'],'待核')
        self.assertIn('冲减应收 ¥1,180.00',card['fact'])
        self.assertIn('缺扣账依据 0 笔',card['evidence'])
        self.assertIn('退券待核 0 笔',card['evidence'])
        self.assertEqual(review(claim[5]+1)['status'],'待核')
        day['receivableRefund']-=1
        self.assertEqual(review(claim[5])['status'],'待核')

    def test_coupon_completeness_and_claim_count_not_order_count(self):
        claims=self.tabs['returns']['rows']
        claims[-1][5:8]=[117500,117000,500]
        claims.append([claims[-1][0],'r2',*claims[-1][2:5],1000,1000,0,*claims[-1][8:]])
        self.items[-1][15]=500
        card=self.cards()[11]
        self.assertIn('8 笔成功售后，涉及 7 单',card['fact'])
        self.assertIn('退券 ¥5.00',card['fact'])
        claims[-1][7]=self.items[-1][15]=None
        cards=self.cards()
        self.assertEqual((cards[4]['status'],cards[11]['status']),('待核','待核'))
        self.assertIn('退券待核 1 笔',cards[11]['evidence'])
        self.assertEqual(cards[11]['target'],'returns.exceptions')

    def test_undisclosed_managed_spend_keeps_the_shop_report(self):
        rows=self.tabs['adproducts']['rows']
        rows.append([rows[-1][0],'h','商品二','全店托管',None,0,0])
        for unknown in ['mixed','all']:
            if unknown=='all':
                for r in rows:r[4]=None
            cards=self.cards()
            self.assertEqual(cards[9]['status'],'待核')
            self.assertIn('暂不排名',cards[9]['evidence'])
            self.assertEqual(cards[9]['query'],'')
            self.assertIn('¥4,900.00',cards[13]['fact'])
        for d in self.data['days']:d['spend']=0
        self.assertEqual(self.cards()[9]['status'],'样本不足')

    def test_date_guard_and_zero_baseline(self):
        today=dt.date(2026,1,15)
        self.assertEqual(dec.parse_window({},today),('2026-01-08','2026-01-14'))
        for a,b in [('2026-01-16','2026-01-16'),('2025-01-01','2026-01-01'),('2026-02-30','2026-03-01')]:
            with self.assertRaises(ValueError):dec.parse_window({'from':[a],'to':[b]},today)
        for d in self.data['days'][:7]:d.update(orders=0,reportedOrders=0,gmv=0)
        self.assertIn('不适用',self.cards()[2]['evidence'])
        self.assertIsNone(self.run_report(('2026-01-15','2026-01-15'))['totals']['current']['profit'])

    def test_scope_fallback_and_partial_failure(self):
        r=dict(self.run_report(),label='甲')
        other=dict(self.run_report(),label='乙')
        self.assertEqual(dec.compare([r,other],[])['impact'],-700000)
        other['totals']['current']['profit']=None
        self.assertIn('实收',dec.compare([r,other],[])['fact'])
        self.assertIsNone(dec.compare([r],[{'label':'未读'}])['impact'])
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            db=sqlite3.connect(folder/'registry.db')
            db.execute('create table accounts(id text,label text,mall text,workspace text,status text)')
            db.executemany('insert into accounts values(?,?,?,?,?)',[(k*32,'同名',str(i),ws,'ready') for i,(k,ws) in enumerate([('a','ws'),('b','ws'),('c','other')],1)])
            db.commit()
            db.close()
            calls=[]
            def fetch(path,mid,label,section,window):
                calls.append(mid)
                if mid==2:raise ValueError('failed')
                return self.run_report()
            for ids in (['c'*32],['a'*32,'c'*32],['a'*32,'a'*32],['../'],[]):
                with self.assertRaises(LookupError):dec.dashboard(folder,'ws',ids,None,fetch)
            self.assertEqual(calls,[])
            result=dec.dashboard(folder,'ws',['a'*32,'b'*32],None,fetch)
            self.assertEqual(result['covered'],1)
            self.assertEqual(result['comparison']['status'],'待核')
            self.assertEqual(result['missing'][0]['id'],'b'*32)

    def test_snapshot_sql_shop_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            c=sqlite3.connect(path/'pdd.db')
            c.executescript("""create table detail_goods(mall_id,goods_id,goods_name,is_onsale,sold_30d,updated_at);
                 create table detail_skus(mall_id,goods_id,sku_id,spec,quantity,price_yuan,group_price_yuan,updated_at);""")
            for mid in (1,2):
                stamp='2026-01-14T18:00:00+00:00'
                c.execute('insert into detail_goods values(?,?,?,?,?,?)',(mid,'1',str(mid),1,6,stamp))
                c.execute('insert into detail_skus values(?,?,?,?,?,?,?,?)',(mid,'1','10','S',0,9.8,8.8,stamp))
            c.commit()
            c.close()
            self.assertEqual(dec.stock_table(path,1)['rows'],[['2026-01-15 02:00','1','10','1','S','在售',0,980,880,6]])
