"""Shop-scoped payment evidence and product-level diagnostic guards."""
import datetime as dt
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import merchant_console
import order_evidence
import product_payment_check as check
import traffic


class ProductPayment(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        self.db=ledger.connect(self.folder)
        self.addCleanup(self.db.close)
        traffic.init(self.db)
        order_evidence.init(self.db)
        self.db.executescript("""
            create table payment_orders(mid,sn,paid_at,deal_at,buyer,platform,income,primary key(mid,sn));
            create table payment_days(mid,day,paid_n,checked,primary key(mid,day));""")
        self.day=dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=5)
        self.date=str(self.day)
        checked=ledger.stamp()
        self.db.execute("insert into payment_days values(1,?,4,?)",(self.date,checked))
        for index,(gid,amount,qty) in enumerate([('11',200,2),('11',100,1),('12',500,3),('13',99,1)]):
            sn='private-order-'+str(index)
            deal=str(self.day+dt.timedelta(days=int(index==1)))
            self.db.execute("insert into payment_orders values(1,?,?,?,?,10,?)",
                            (sn,self.date+'T09:00:00+08:00',deal+'T10:00:00+08:00',amount-10,amount))
            self.db.execute("""insert into parts(mid,sn,line,day,gid,qty,paid,platform,received)
                values(1,?,1,?,?,?,?,10,?)""",(sn,deal,gid,qty,amount-10,amount))
        self.db.commit()
        self.payment=merchant_console.payment_view(
            dict(paidAmount=899,paidOrders=4,checked=checked),[self.date,894,4],None,{})
        for gid,amt,n,qty in [('11',275,2,3),('12',520,1,3),('13',99,1,1),('14',0,0,0)]:
            self.save(gid,amt,n,qty)

    def data(self,amt=275,n=2,qty=3):
        return dict(statDate=self.date,payOrdrAmtCent=amt,payOrdrAmt=f'{amt//100}.{amt%100:02d}',
                    payOrdrCnt=n,payOrdrGoodsQty=qty,goodsUv=10,goodsPv=15)

    def save(self,gid='11',amt=275,n=2,qty=3,mid=1):
        traffic.save(self.db,mid,gid,[self.data(amt,n,qty)],self.day,self.day)

    def explain(self,mid=1,**changes):
        days=[dict(day=self.date,payment=dict(self.payment,**changes))]
        return check.explain(self.folder,mid,days)

    def test_payment_date_groups_only_differing_products_with_signed_fen(self):
        self.save(mid=2,amt=1500)
        self.save()
        self.assertFalse(self.explain(mid=2))
        note=self.explain()[self.date]
        self.assertIn('2 个商品',note)
        self.assertIn('商品 11（2 单）+0.25 元',note)
        self.assertIn('商品 12（1 单）−0.20 元',note)
        for term in ('商品 13','商品 14','private-order','优惠券'):
            self.assertNotIn(term,note)
        self.assertEqual(self.db.execute('select count(*) from product_payment where mid=1').fetchone()[0],4)
        self.assertEqual(self.db.execute("select orders,qty from product_payment where gid='14'").fetchone()[0],0)
        self.assertFalse(self.payment['verified'])

    def test_future_payment_file_or_product_report_cannot_explain_a_delta(self):
        future='2099-01-01T05:00:00+08:00'
        self.assertIn(self.date,self.explain())
        with self.db:self.db.execute("update product_payment set stamp=? where gid='11'",(future,))
        self.assertFalse(self.explain())
        self.save()
        self.assertIn(self.date,self.explain())
        with self.db:self.db.execute('update payment_days set checked=?',(future,))
        self.assertFalse(self.explain(checked=future))

    def test_incomplete_or_conflicting_refresh_preserves_only_the_last_valid_snapshot(self):
        sql="""select amount_cent,amount_yuan,orders,qty,stamp,status from product_payment
               where mid=1 and gid='11'"""
        for changes in (dict(payOrdrAmtCent=None),dict(payOrdrAmt='2.76'),dict(payOrdrAmt='2.751'),
                        dict(payOrdrCnt=True),dict(payOrdrGoodsQty=None),dict(payOrdrGoodsQty=1),None):
            with self.subTest(changes=changes):
                previous=tuple(self.db.execute(sql).fetchone())
                items=[] if changes is None else [dict(self.data(),**changes)]
                traffic.save(self.db,1,'11',items,self.day,self.day)
                row=tuple(self.db.execute(sql).fetchone())
                self.assertEqual(row[:5],previous[:5])
                self.assertEqual(row[-1],'stale')
                self.assertFalse(self.explain())
                self.save()
                self.assertIn(self.date,self.explain())

    def test_wrong_shop_goods_or_duplicate_day_cannot_replace_evidence(self):
        for items in ([dict(self.data(),mallId=2)],[dict(self.data(),goodsId=12)],[self.data()]*2):
            with self.assertRaises(ValueError):
                traffic.save(self.db,1,'11',items,self.day,self.day)
        self.assertIn(self.date,self.explain())
        with self.db:check.mark_stale(self.db,1,'12',self.day,self.day)
        self.assertFalse(self.explain())

    def test_only_complete_days_and_exact_amount_and_count_checks_qualify(self):
        for changes in (dict(orderDelta=1),dict(amountDelta=0),dict(amountDelta=-5),dict(paidAmount=900),
                        dict(paidOrders=5),dict(reportedOrders=3),dict(checked='2025-01-01')):
            self.assertFalse(self.explain(**changes))
        baseline=sqlite3.connect(':memory:')
        self.addCleanup(baseline.close)
        self.db.backup(baseline)
        for sql in ("update product_payment set orders=1 where gid='11'",
                    "update product_payment set qty=4 where gid='11'",
                    "update product_payment set stamp=day",
                    "update product_payment set amount_cent=270,amount_yuan='2.70' where gid='11'",
                    "update payment_days set paid_n=3",
                    "update parts set mid=2 where gid='12'",
                    "update parts set qty=4 where gid='12'",
                    "update parts set received=received+1",
                    "update payment_orders set income=income+1",
                    "update payment_orders set paid_at='2000-01-01' where income=99",
                    "insert into parts(mid,sn,line,gid) values(1,'private-order-1',2,'11')",
                    "delete from product_payment where gid='13'"):
            with self.subTest(sql=sql):
                baseline.backup(self.db)
                with self.db:self.db.execute(sql)
                self.assertFalse(self.explain())

    def test_no_source_creation_and_no_attribution_for_unexplained_extra_goods(self):
        self.save('15',100,1,1)
        self.assertFalse(self.explain())
        self.db.execute('drop table product_payment')
        self.assertFalse(self.explain())
        self.assertIsNone(self.db.execute("select 1 from sqlite_master where name='product_payment'").fetchone())
        with tempfile.TemporaryDirectory() as empty:
            self.assertFalse(check.explain(empty,1,[dict(day=self.date,payment=self.payment)]))
            self.assertFalse(list(Path(empty).iterdir()))
