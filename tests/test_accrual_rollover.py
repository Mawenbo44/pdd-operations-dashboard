"""Midnight is not a new cash event. Retain only a verifiable prior snapshot."""
import datetime as dt
from pathlib import Path
import sys
from unittest.mock import patch
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import payment_evidence
import receivable_check
import test_refund_profit as fixtures


class AccrualCutoff(unittest.TestCase):
    def setUp(self):
        f=self.f=fixtures.RefundProfit()
        self.addCleanup(f.doCleanups)
        f.setUp()
        payment_evidence.init(f.ledger)
        receivable_check.init(f.ledger)
        f.report(f.b,90,1)
        f.case('one',f.b,90)
        state='已发货，退款成功'
        origin=dt.date.fromisoformat(f.c)
        self.last=str(origin+dt.timedelta(days=2))
        self.prior=str(origin+dt.timedelta(days=1))
        self.stamp=self.last+'T22:00:00+08:00'
        with f.ledger:
            f.ledger.execute("update cases set order_amount=300")
            f.ledger.execute("""insert into parts(mid,sn,day,line,paid,platform,received,status,qty)
                              values(1,'a',?,1,300,30,330,?,1)""",(f.a,state))
            f.ledger.execute("""insert into payment_orders(mid,sn,deal_at,shipped,buyer,platform,income,status)
                              values(1,'a',?,?,300,30,330,?)""",(f.a+' 09:00:00',f.a+' 11:00:00',state))
            f.ledger.execute("insert into order_recheck values(1,'a',?,?,330)",(self.stamp,state))
            ledger.record(f.ledger,1,'bills',{self.prior:0,self.last:0},observed_at=self.stamp)
        mock=patch('payment_reconciliation.read_checked',return_value={f.a:dict(verified=True)})
        mock.start()
        self.addCleanup(mock.stop)

    def result(self):
        return self.f.results()[0][self.f.b]

    def test_keep_prior_cutoff_but_never_call_yesterday_closed_or_charge_twice(self):
        f=self.f
        before=self.result()
        self.assertEqual(before.get('receivableRefunds'),{'one':('a',90)})
        self.assertEqual(before['receivableAsOf'],self.stamp)
        self.assertEqual(before['refund'],90)
        self.assertFalse(f.results()[0][self.last]['bill_ready'])
        f.bill('new',self.last,-90)
        self.assertNotIn('receivableRefunds',self.result())
        with f.ledger:ledger.record(f.ledger,1,'bills',{self.last:1})
        after=self.result()
        self.assertNotIn('receivableRefunds',after)
        self.assertEqual(after['refund'],90)

    def test_multiple_open_refunds_are_atomic_and_never_exceed_buyer_payment(self):
        f=self.f
        f.report(f.c,110,1)
        f.case('two',f.c,110)
        with f.ledger:f.ledger.execute("update cases set order_amount=300")
        def read():
            days=f.results()[0]
            return tuple(days[d].get('receivableRefunds') for d in (f.b,f.c))
        self.assertEqual(read(),({'one':('a',90)},{'two':('a',110)}))
        with f.ledger:f.ledger.execute("update cases set coupon=1 where ref='two'")
        self.assertEqual(read(),(None,None))
        with f.ledger:f.ledger.execute("update cases set coupon=0")
        with f.db:f.db.execute("update p_ref set cents=111 where ref='two'")
        self.assertEqual(read(),(None,None))
        for amount in (210,211):
            with f.db,f.ledger:
                f.db.execute("update p_ref set cents=? where ref='two'",(amount,))
                f.ledger.execute("update cases set amount=? where ref='two'",(amount,))
            self.assertEqual(read(),(None,None))
        with f.db,f.ledger:
            f.db.execute("update p_ref set cents=110 where ref='two'")
            f.ledger.execute("update cases set amount=110 where ref='two'")
        f.bill('posted',f.c,-90)
        self.assertEqual(read(),(None,None))
        f.bill('second',f.c,-110)
        self.assertEqual(read(),(None,None))
        days=f.results()[0]
        self.assertEqual([days[d]['refund'] for d in (f.b,f.c)],[90,110])

    def test_gap_changed_order_missing_or_failed_snapshot_cannot_be_reused(self):
        f=self.f
        for sql in ["delete from source_days where day=?","update source_days set status='failed' where day=?",
                    "update source_days set n=1 where day=?","update source_days set stamp='bad' where day=?",
                    "update source_days set mid=5 where day=?","update source_days set stamp=? where day=?",
                    "update order_recheck set received=331 where ? is not null"]:
            with self.subTest(sql=sql):
                with f.ledger:
                    f.ledger.execute(sql,(self.prior,self.last) if sql.count('?')==2 else (self.last,))
                self.assertNotIn('receivableRefunds',self.result())
                with f.ledger:ledger.record(f.ledger,1,'bills',{self.last:0},observed_at=self.stamp)
        with f.ledger:
            f.ledger.execute('update order_recheck set received=330')
            f.ledger.execute('delete from source_days where day=?',(self.prior,))
        self.assertNotIn('receivableRefunds',self.result())


class StatementCutoff(unittest.TestCase):
    def setUp(self):
        import test_order_checks as orders
        self.d=orders
        f=self.f=orders.OrderChecks()
        f.setUp()
        f.sale()
        f.days[-2]['available'].update(bills=False,refunds=False)
        f.days[-2]['cashCheckAsOf']=orders.C+'T22:18:00+08:00'

    def test_previous_snapshot_does_not_make_earlier_payments_unverified(self):
        f=self.f
        f.pay(day=self.d.B)
        row=f.read()['a']
        self.assertEqual(row['核验状态'],'已核对')
        self.assertIn(self.d.B,row['核对建议'])
        f.days[1]['available']['bills']=False
        self.assertEqual(f.read()['a']['核验状态'],'待核')

    def test_yesterdays_observed_balanced_receipts_are_still_open(self):
        import receivable_check
        from test_receipt_coverage import ReceiptCoverage
        f=ReceiptCoverage()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.sale(status='已收货')
        receivable_check.init(f.db)
        stamp=f.day(1)+'T22:18:00+08:00'
        f.db.execute("insert into order_recheck values(1,'a',?,'已收货',1000)",(stamp,))
        f.bill('p',1,940)
        f.bill('c',1,60,kind='优惠券结算',detail='优惠券补贴')
        f.close()
        f.db.execute("update source_days set stamp=? where day=? and source in ('refunds','bills')",
                     (stamp,f.day(1)))
        f.load()
        self.assertEqual(f.report.get('cashCheckAsOf'),stamp)
        self.assertFalse(f.report['availability'][f.day(1)]['bills'])
        self.assertEqual(f.rows['pending'][0][-1],self.d.order_checks.OPEN_PAID)
        f.db.execute("delete from source_days where day=? and source='refunds'",(f.day(1),))
        f.load()
        self.assertFalse(f.report.get('cashCheckAsOf'))

    def test_a_single_open_statement_is_not_a_settlement_or_a_zero(self):
        f=self.f
        f.pay(day=self.d.C)
        f.pending=[[self.d.A,'a',1000,1000,None,'已收货','已收货',None,'一致',None,None,self.d.order_checks.OPEN_PAID]]
        row=f.read()['a']
        self.assertEqual(row['核验状态'],'待日终')
        self.assertIsNone(row['回款差额¥'])
        f.cash[0][4]+=1
        self.assertEqual(f.read()['a']['核验状态'],'待核')
        f.cash[0][4]-=1
        del f.days[-2]['cashCheckAsOf']
        self.assertEqual(f.read()['a']['核验状态'],'待核')
