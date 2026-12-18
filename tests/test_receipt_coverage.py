"""Receipt evidence, dated in China time and kept entirely in memory."""
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import ad_ledger
import business_ledger as ledger
import collection_report
import order_evidence
import receivable_check
import traffic


class ReceiptCoverage(unittest.TestCase):
    def setUp(self):
        self.today=dt.datetime.now(ledger.TZ).date()
        with patch.object(sqlite3,'connect',return_value=sqlite3.connect(':memory:')):
            db=self.db=ledger.connect('.')
        self.addCleanup(db.close)
        for module in (order_evidence,ad_ledger,traffic):module.init(db)
        db.executescript("""attach database ':memory:' as mainshop;
            create table mainshop.detail_daily(mall_id,state_date,payload);
            create table mainshop.detail_promotion(mall_id,date,spend_yuan);
            create table mainshop.detail_coverage(mall_id,kind,day,status,row_count,updated_at);
            create table mainshop.p_sale(mid,sn,goods_id,sku,spec,qty,day,goods);""")

    def day(self,age):
        return str(self.today-dt.timedelta(days=age))

    def sale(self,sn='a',age=4,status='已发货'):
        self.db.execute("""insert into parts(mid,sn,line,day,gid,sku,spec,qty,paid,platform,received,status,checked)
            values(1,?,1,?,'1','2','蓝',1,940,60,1000,?,?)""",(sn,self.day(age),status,ledger.stamp()))

    def bill(self,bid,age,value,sn='a',kind='交易收入',detail='交易收入',mid=1):
        self.db.execute("insert into bills values(?,?,?,?,?,?,?,'','{}')",
                        (mid,bid,self.day(age),sn,value,kind,detail))

    def close(self):
        for key,table,date in [('bills','bills','day'),('orders','parts','day'),('refunds','cases','opened')]:
            counts={self.day(i):0 for i in range(91)}
            counts.update(self.db.execute(f'select {date},count(*) from {table} where mid=1 group by {date}'))
            ledger.record(self.db,1,key,counts)

    def load(self):
        self.report=collection_report.build(self.db,1,'test',set())
        self.rows={k:t['rows'] for k,t in self.report['tables'].items()}
        self.recheck=receivable_check.candidates(self.db,1,self.day(89))

    def test_same_day_exact_components_are_open_not_settled(self):
        self.sale(status='已收货')
        receivable_check.init(self.db)
        self.db.execute("insert into order_recheck values(1,'a',?,'已收货',1000)",(ledger.stamp(),))
        self.bill('p',0,940)
        self.bill('c',0,60,kind='优惠券结算',detail='优惠券补贴')
        self.close()
        self.load()
        self.assertEqual(self.rows['pending'][0][-1],'当日回款分项相符，等待日终结算')
        self.assertIsNone(self.rows['receipts'][0][6])
        self.db.execute("update bills set amount=case bid when 'p' then 939 else 61 end")
        self.load()
        self.assertIn('待核',self.rows['pending'][0][-1])

    def test_legacy_daily_owner_mismatch_invalidates_only_affected_day(self):
        for age,owner in ((4,2),(5,1)):
            d=self.day(age)
            raw=dict(stateDate=d,mall_id=1,店铺id=owner,payOrdrAmt=0,payOrdrCnt=0,
                     sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)
            self.db.execute('insert into detail_daily values(1,?,?)',(d,json.dumps(raw)))
            self.db.execute("insert into detail_coverage values(1,'daily',?,'complete',1,?)",
                            (d,self.day(1)))
        self.close()
        self.load()
        availability=self.report['availability']
        self.assertFalse(availability[self.day(4)]['trade'])
        self.assertFalse(availability[self.day(4)]['debits'])
        self.assertTrue(availability[self.day(5)]['trade'])

    def test_receivable_recheck_rejects_conflicting_chinese_owner(self):
        day=self.day(4)
        order=dict(pay_status=2,order_status_str='已发货',mallId=1,店铺ID=2,
                   confirm_time=receivable_check.midnight(dt.date.fromisoformat(day)))
        with self.assertRaisesRegex(ValueError,'店铺'):
            receivable_check.verify_record(order,day,mid=1)

    def test_failed_posting_retains_raw_amount_without_confirming_a_total(self):
        self.sale()
        self.bill('p',4,940)
        self.bill('c',3,60,kind='优惠券结算',detail='优惠券补贴')
        self.bill('p',4,330,mid=2)
        self.close()
        for condition in ("status='failed'","n=2","stamp=day"):
            with self.subTest(condition=condition):
                self.db.execute(f"update source_days set {condition} where source='bills' and day=?",(self.day(3),))
                self.load()
                self.assertIn('回款凭据待核',self.rows['orders'][0][-1])
                self.assertEqual(self.rows['subsidies'][0][5:9],[None]*4)
                self.assertIn('未结或不完整',self.rows['subsidies'][0][-1])
                self.assertEqual(sum(r[4] for r in self.rows['receipts']),1000)
                self.assertTrue(all(r[6] is None and r[8] is None for r in self.rows['receipts']))
                self.assertEqual(self.rows['pending'][0][3:5],[1000,None])
                self.assertEqual(self.recheck,{'a':self.day(4)})
                self.close()
        self.load()
        self.assertEqual(self.rows['orders'][0][-1],'一致')
        self.assertEqual(self.rows['subsidies'][0][-1],'核对一致')
        self.assertFalse(self.rows['pending'])
        self.assertFalse(self.recheck)

    def test_today_is_unsettled_even_if_the_two_components_add_up(self):
        self.sale()
        self.bill('p',4,940)
        self.bill('c',0,60,kind='优惠券结算',detail='优惠券补贴')
        self.close()
        self.load()
        self.assertIn('未结',self.rows['pending'][0][-1])
        self.assertIn('未结',self.rows['subsidies'][0][-1])
        self.assertIn('a',self.recheck)

    def test_window_filters_rows_but_not_the_same_orders_prior_receipts(self):
        self.sale(age=90)
        self.bill('p',90,940)
        self.bill('c',89,60,kind='优惠券结算',detail='优惠券补贴')
        self.bill('p',90,321,mid=2)
        self.close()
        self.load()
        self.assertFalse(self.rows['orders'])
        self.assertEqual(len(self.rows['receipts']),1)
        row=self.rows['receipts'][0]
        self.assertEqual(row[4:9],[60,'c',1000,1000,0])
        self.assertIn('含窗口前回款',row[-1])
        self.db.execute("delete from source_days where source='bills' and day=?",(self.day(90),))
        self.load()
        row=self.rows['receipts'][0]
        self.assertIsNone(row[8])
        self.assertIn('窗口前账单覆盖不足',row[-1])

    def test_overpayment_and_offsetting_component_mismatch_are_not_silent(self):
        for sn,v in [('over',60),('different',40)]:
            self.sale(sn)
            self.bill('p'+sn,4,960,sn)
            self.bill('c'+sn,3,v,sn,'优惠券结算','优惠券补贴')
        self.close()
        self.load()
        pending={r[1]:r for r in self.rows['pending']}
        self.assertEqual(set(pending),{'over','different'})
        self.assertEqual(set(self.recheck),set(pending))
        self.assertEqual(pending['over'][4],-20)
        self.assertIn('超额',pending['over'][-1])
        self.assertEqual(pending['different'][4],0)
        self.assertIn('分项差异',pending['different'][-1])
        self.assertTrue(all('待核' in r[-1] for r in self.rows['orders']))

    def test_status_text_never_discharges_an_order_without_successful_after_sale(self):
        for status in ('退款失败','退款关闭','退款中','部分退款','已发货，退款成功'):
            self.sale(status,status=status)
        self.close()
        self.load()
        pending={r[1]:r for r in self.rows['pending']}
        self.assertEqual(len(pending),5)
        self.assertEqual(set(self.recheck),set(pending))
        self.assertIn('未见对应成功售后',pending['部分退款'][-1])
        self.assertIn('未见对应成功售后',pending['已发货，退款成功'][-1])
        self.assertIn('未见入账',pending['退款失败'][-1])
        self.db.execute("delete from source_days where source='bills' and day=?",(self.day(2),))
        self.load()
        self.assertIn('成交后有账单缺失',next(r[-1] for r in self.rows['pending'] if r[1]=='退款失败'))

    def test_failed_application_day_blocks_the_later_refund_until_revalidated(self):
        self.sale(status='已发货，退款成功')
        self.bill('r',3,-100,kind='退款',detail='退款')
        self.db.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,status,coupon)
            values(1,'r','a',?,?,100,1,'蓝','退款成功',0)""",(self.day(4),self.day(3)))
        d=self.day(3)
        self.db.execute("insert into mainshop.detail_daily values(1,?,?)",
                        (d,json.dumps(dict(stateDate=d,sucRfOrdrCnt1d=1,sucRfOrdrAmt1d=1))))
        self.db.execute("insert into mainshop.detail_coverage values(1,'daily',?,'complete',1,?)",(d,ledger.stamp()))
        self.close()
        self.db.execute("update source_days set status='failed' where source='refunds' and day=?",(self.day(4),))
        self.load()
        trade=next(r for r in self.rows['trade'] if r[0]==d)
        self.assertIsNone(trade[11])
        self.assertIn('售后申请日未核',trade[-1])
        for k in ('debits','refunds'):self.assertFalse(self.report['availability'][d][k])
        self.close()
        self.load()
        for k in ('debits','refunds'):self.assertTrue(self.report['availability'][d][k])
        self.assertEqual(next(r[11] for r in self.rows['trade'] if r[0]==d),100)
        self.db.execute("update cases set opened=? where ref='r'",(self.day(2),))
        self.close()
        self.load()
        for k in ('debits','refunds'):self.assertFalse(self.report['availability'][d][k])

    def test_unallocated_coupon_is_not_a_measured_principal_difference(self):
        d=self.day(3)
        self.db.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,status,coupon)
            values(1,'r','a',?,?,130,1,'蓝','退款成功',30)""",(d,d))
        self.db.execute("insert into mainshop.detail_daily values(1,?,?)",
                        (d,json.dumps(dict(stateDate=d,sucRfOrdrCnt1d=1,sucRfOrdrAmt1d=1))))
        self.db.execute("insert into mainshop.detail_coverage values(1,'daily',?,'complete',1,?)",(d,ledger.stamp()))
        self.close()
        self.load()
        notes=next(r[1] for r in self.rows['daily'] if r[0]==d)
        self.assertNotIn('退款差 +0.30 元',notes)
        self.assertIn('退券拆分待核',notes)
        self.assertFalse(self.report['availability'][d]['refunds'])
        self.assertEqual(next(r[9] for r in self.rows['trade'] if r[0]==d),130)
        self.bill('debit',3,-100,kind='退款',detail='退款')
        self.bill('coupon',2,-30,kind='优惠券结算',detail='退款退优惠券')
        self.close()
        self.load()
        self.assertTrue(self.report['availability'][d]['refunds'])
        self.assertEqual(next(r[11] for r in self.rows['trade'] if r[0]==d),100)

    def test_equal_observed_components_need_coverage_between_receipt_days(self):
        self.sale()
        self.bill('p',4,940)
        self.bill('c',2,60,kind='优惠券结算',detail='优惠券补贴')
        self.close()
        self.db.execute("update source_days set status='failed' where source='bills' and day=?",(self.day(3),))
        self.load()
        self.assertIn('已见分项相符',self.rows['orders'][0][-1])
        self.assertIn('期间账单缺失',self.rows['pending'][0][-1])
        self.assertTrue(all(r[6] is None for r in self.rows['receipts']))
        self.close()
        self.load()
        self.assertEqual(self.rows['orders'][0][-1],'一致')
        self.assertFalse(self.rows['pending'])
        self.bill('extra',3,1)
        self.close()
        self.load()
        self.assertIn('超额回款',self.rows['pending'][0][-1])
