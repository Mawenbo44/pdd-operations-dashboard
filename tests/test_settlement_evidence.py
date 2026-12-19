"""A lower platform metric is never an inferred coupon or a balancing entry."""
import copy
import csv
import io
from pathlib import Path
import sys
import unittest
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import merchant_console
import merchant_exports
import payment_evidence
import payment_reconciliation as payments
import reconciliation_rules
import settlement_evidence
import test_payment_reconciliation as fixture


def add_statements(f):
    for i,amounts in enumerate(((100,7,13),(100,20))):
        for j,v in enumerate(amounts):
            kind,detail,note=(('优惠券结算','优惠券补贴','交易收入-优惠券结算') if j
                              else ('交易收入','交易收入','交易收入-订单收入'))
            f.aux.execute("insert into bills values(1,?,?,?,?,?,?,?,'{}')",
                          (f'b{i}-{j}',f.b,f'case-0-{i}',v,kind,detail,note))
    ledger.record(f.aux,1,'bills',{f.a:0,f.b:5})
    ledger.record(f.aux,1,'ad_account',{f.a:0,f.b:0})
    f.aux.execute('insert into promotion_report values(1,?,0,?,?)',(f.a,ledger.stamp(),'proof'))


class ImportedSettlementTests(unittest.TestCase):
    def test_only_forward_logistics_on_the_same_payment_can_inherit_a_sale_batch(self):
        day='2026-01-06T'
        at=lambda h:day+f'{h:02d}:00:00+08:00'
        old=('x',at(1),at(2),'已发货',100,20,0,120,at(3),None)
        def progress(state='已收货',received=at(5),previous='已发货',shipped=at(3)):
            return payment_evidence.fulfilment_progress(
                (*old[:3],previous,*old[4:]),(*old[:3],state,*old[4:8],shipped,received),at(6))
        self.assertTrue(progress())
        self.assertTrue(progress(previous='已发货，待收货'))
        self.assertTrue(progress('已收货，退款成功',previous='已发货，退款成功'))
        for state in ('已收货，待收货','已收货，退款成功','待发货','其他状态'):
            with self.subTest(state=state):self.assertFalse(progress(state))
        for received in (None,at(1),at(7)):
            with self.subTest(received=received):self.assertFalse(progress(received=received))
        self.assertFalse(progress(shipped=at(4)))
        self.assertFalse(progress(previous=None))

    def test_payment_day_delivery_replay_keeps_the_settled_sale_and_its_batch(self):
        from unittest.mock import patch
        from test_payment_evidence import order
        import ledger_import,profit_store
        f=fixture.PaymentReconciliation()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.seed([(0,0),(0,0)],save=False)
        merchant_exports.init(f.aux)
        self.enterContext(patch.object(profit_store,'DB',f.root/'pdd.db'))
        with f.db,f.aux:
            f.db.executemany("""update detail_daily set payload=json_set(payload,'$.payOrdrCnt',1,
                '$.payOrdrUsrCnt',1,'$.payOrdrAmt',?) where state_date=?""",[(1.20,f.a),(1.07,f.b)])
            add_statements(f)
            f.aux.execute('insert into promotion_report values(1,?,0,?,?)',(f.b,ledger.stamp(),'proof'))
        rows=[{**order(f'case-0-{i}',paid,f.b,buyer='1',coupon='0.20',income='1.20'),
               '样式ID':'sku','商品数量(件)':'1','商品总价(元)':'1.28','邮费(元)':'0.02',
               '店铺优惠折扣(元)':'0.10','多多支付立减金额(元)':'0','发货时间':f.b+' 11:00:00'}
              for i,paid in enumerate((f.b,f.a))]
        rows[1].update(支付时间=f.a+' 23:55:00',订单成交时间=f.b+' 00:05:00')
        t1,t2,t3=(d+'T06:00:00+08:00' for d in f.days[2:5])
        def capture(hi,at,items):
            with patch.object(ledger,'stamp',return_value=at):
                ledger_import.order_snapshot(f.root,1,items,f.a,hi,payments=True)
        def check(batch):
            tables={r[0] for r in f.aux.execute("select name from sqlite_master where type='table'")}
            self.assertEqual(list(payment_evidence.mixed_export_rows(f.aux,1,f.a,f.b,tables)),[])
            self.assertEqual(dict(f.aux.execute('select day,checked from payment_days')),{f.a:batch,f.b:t1})
            self.assertEqual(dict(f.aux.execute('select day,paid_n from payment_days')),{f.a:1,f.b:1})
            proof=payments.read_checked(f.root,1,f.aux)[f.b]
            self.assertTrue(payments.settled_matches(proof,1,107,2,240,f.b))
            day=next(r for r in merchant_console.build(f.root,1,'合成店铺')[0]['days'] if r['day']==f.b)
            self.assertEqual((day['income'],day['cost'],day['profit'],day['profitConfirmed']),(240,40,200,True))
        capture(f.b,t1,rows)
        check(t1)
        delivered=dict(rows[1],订单状态='已收货',确认收货时间=f.days[2]+' 12:00:00')
        for at in (t2,t3):
            capture(f.a,at,[delivered])
            check(at)
        self.assertEqual(tuple(f.aux.execute("""select status,received,checked from payment_orders
                          where sn='case-0-1'""").fetchone()),('已收货',f.days[2]+'T12:00:00+08:00',t1))
        self.assertEqual([tuple(r) for r in f.aux.execute('select checked,previous,current from changes')],
                         [(t2,'已发货','已收货')])
        for row in (rows[1],dict(delivered,**{'邮费(元)':'0.03'}),
                    dict(delivered,**{'多多支付立减金额(元)':'0.01'})):
            with self.assertRaises(ValueError):capture(f.a,t3,[row])
            capture(f.a,t3,[delivered])
            self.assertFalse(payments.read_checked(f.root,1,f.aux)[f.b].get('settlementVerified'))
        capture(f.b,t3,[rows[0],delivered])
        self.assertTrue(payments.read_checked(f.root,1,f.aux)[f.b]['settlementVerified'])

    def test_real_export_writes_two_batches_and_a_payment_day_replay(self):
        from unittest.mock import patch
        from test_payment_evidence import order
        import ledger_import,profit_store
        f=fixture.PaymentReconciliation()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.seed([(0,0),(0,0)],save=False)
        merchant_exports.init(f.aux)
        with f.db,f.aux:
            f.db.execute("""update detail_daily set payload=json_set(payload,'$.payOrdrCnt',2,
                          '$.payOrdrUsrCnt',2,'$.payOrdrAmt',2.27) where state_date=?""",(f.a,))
            add_statements(f)
            f.aux.execute('insert into promotion_report values(1,?,0,?,?)',(f.b,ledger.stamp(),'proof'))
        rows=[{**order(f'case-0-{i}',f.a,day,buyer='1',coupon='0.20',income='1.20'),
               '样式ID':'sku','商品数量(件)':'1','商品总价(元)':'1.28','邮费(元)':'0.02',
               '店铺优惠折扣(元)':'0.10','多多支付立减金额(元)':'0'} for i,day in enumerate((f.a,f.b))]
        self.enterContext(patch.object(profit_store,'DB',f.root/'pdd.db'))
        # The first full file must be captured AFTER both days have closed.
        t1,t2,t3=[d+'T05:00:00+08:00' for d in f.days[2:5]]
        def capture(lo,hi,at,items):
            with patch.object(ledger,'stamp',return_value=at):
                ledger_import.order_snapshot(f.root,1,items,lo,hi,payments=True)
        capture(f.a,f.b,t1,rows)
        capture(f.b,f.b,t2,rows[1:])
        tables={t[0] for t in f.aux.execute("select name from sqlite_master where type='table'")}
        def check(paid_batch):
            self.assertEqual(dict(f.aux.execute('select day,checked from payment_days')),{f.a:paid_batch,f.b:t2})
            self.assertFalse(list(payment_evidence.mixed_export_rows(f.aux,1,f.a,f.b,tables)))
            proof=payments.read_checked(f.root,1,f.aux)[f.a]
            self.assertTrue(payments.settled_matches(proof,2,227,1,120,f.a))
            info=merchant_console.build(f.root,1,'合成店铺')[0]
            days={d['day']:d for d in info['days']}
            for day in (f.a,f.b):
                self.assertEqual(tuple(days[day][k] for k in ('income','cost','profit')),(120,20,100))
            payment=days[f.a]['payment']
            self.assertEqual((payment['amountDelta'],payment['receiptDelta']),(13,0))
        check(t1)
        capture(f.a,f.a,t3,list(reversed(rows)))
        check(t3)
        for change,params in [
                ("update source_days set stamp=? where day=? and source='orders'",(t1,f.b)),
                ("update source_days set status='failed' where day=? and source='orders'",(f.a,)),
                ("delete from source_days where day=? and source='payments'",(f.b,)),
                ("update bills set amount=amount-1 where bid='b1-1'",())]:
            with self.subTest(change=change):
                try:
                    f.aux.execute(change,params)
                    self.assertFalse(payments.read_checked(f.root,1,f.aux)[f.a].get('settlementVerified'))
                finally:f.aux.rollback()
        check(t3)


class SettlementTests(unittest.TestCase):
    def test_payment_basis_covers_both_sale_days_and_verified_reversals(self):
        basis=reconciliation_rules.catalog()['domains']['payment']['basis']
        for term in ('支付日','跨日成团','成交日','逐单','未发货全退','冲销'):
            self.assertIn(term,basis)

    def test_share_deductions_can_span_closed_days_but_must_balance_as_one_order(self):
        from settlement_evidence import split_expenses
        a,b,c='2024-03-01','2024-03-02','2024-03-03'
        line=dict(mid=1,sn='a',day=a,paid=900,platform=100,received=1000)
        def posting(bid,day,amount,kind,detail,description):
            return dict(mid=1,sn='a',bid=bid,day=day,amount=amount,kind=kind,detail=detail,description=description)
        pay=posting('pay',b,900,'交易收入','交易收入','交易收入-订单收入')
        coupon=posting('credit',c,100,'优惠券结算','优惠券补贴','交易收入-优惠券结算')
        one=posting('agent',b,-100,'分账','分账','其他支出-分账支出')
        two=dict(one,bid='fee',day=c,amount=-50)
        def evaluate(rows,closed={a,b,c}):
            return split_expenses(rows,{'a':[line]},closed,{a})
        self.assertEqual(evaluate([pay,coupon,one]),{'agent'})
        self.assertEqual(evaluate([pay,coupon,one,two]),{'agent','fee'})
        self.assertEqual(evaluate([pay,coupon,one,dict(two,amount=-900)]),{'agent','fee'})
        for change in (dict(bid='pay'),dict(bid='agent'),dict(mid=2),dict(amount=-901),dict(amount=1),
                       dict(description='其他支出'),dict(day='2024-02-29'),dict(day='2024-03-05')):
            with self.subTest(change=change):
                self.assertFalse(evaluate([pay,coupon,one,dict(two,**change)]))
        self.assertFalse(evaluate([pay,one,two]))
        self.assertFalse(evaluate([pay,coupon,one,two],{a,b}))

    def setUp(self):
        f=self.f=fixture.PaymentReconciliation()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.seed([(2,2),(0,0)])
        self.day=f.a
        merchant_exports.init(f.aux)
        with f.db,f.aux:
            f.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrAmt',2.27) where state_date=?",(f.a,))
            f.aux.execute('update parts set total=128,checked=(select checked from payment_orders o where o.sn=parts.sn)')
            f.aux.execute('insert into payment_terms select mid,sn,2,10,checked from payment_orders')
            f.aux.execute("""update source_days set stamp=(select checked from payment_days where day=source_days.day)
                             where source='orders'""")
            add_statements(f)

    def view(self):
        info,tables,_=merchant_console.build(self.f.root,1,'合成店铺')
        self.tables=tables
        return next(r for r in info['days'] if r['day']==self.day)

    def proof(self,cache=None):
        return payments.read_checked(self.f.root,1,self.f.aux,cache)[self.day]

    def move_second_sale_to_next_day(self):
        f=self.f
        with f.db,f.aux:
            f.db.execute("update p_sale set day=? where sn='case-0-1'",(f.b,))
            f.aux.execute("update parts set day=? where sn='case-0-1'",(f.b,))
            f.aux.execute("update payment_orders set deal_at=? where sn='case-0-1'",(f.b+' 10:00:00',))
            f.aux.execute('update payment_days set deal_n=1')
            f.aux.execute("update source_days set n=1 where source='orders'")

    def test_cross_day_order_uses_the_sale_export_batch(self):
        f=self.f
        self.move_second_sale_to_next_day()
        t1,t2=(d+'T05:00:00+08:00' for d in f.days[2:4])
        tables={r[0] for r in f.aux.execute("select name from sqlite_master where type='table'")}
        details=('payment_orders','payment_terms','parts')
        with f.aux:
            for day,stamp in ((f.a,t1),(f.b,t2)):
                f.aux.execute('update payment_days set checked=? where day=?',(stamp,day))
                f.aux.execute("update source_days set stamp=? where day=? and source in ('payments','orders')",(stamp,day))
            for table in details:
                f.aux.execute("update "+table+" set checked=case sn when 'case-0-1' then ? else ? end",(t2,t1))
        source=payment_evidence.read(f.root,1)
        self.assertNotEqual(source[f.a]['checked'],source[f.b]['checked'])
        def mixed():
            return list(payment_evidence.mixed_export_rows(f.aux,1,f.a,f.b,tables))
        def settled():
            return settlement_evidence.settled_days(f.aux,1,{f.a:source[f.a]},None,ledger.stamp()[:10],
                                                    folder=f.root,source=source,conflicts=set())
        self.assertEqual(mixed(),[])
        self.assertIn(f.a,settled())
        self.assertTrue(payments.settled_matches(self.proof(),2,227,1,120,f.a))
        # Even a unanimous but stale payment-day batch must not pass.
        for stale in [(name,) for name in details]+[details]:
            with self.subTest(stale=stale):
                try:
                    for table in stale:
                        f.aux.execute("update "+table+" set checked=? where sn='case-0-1'",(t1,))
                    self.assertEqual([tuple(r) for r in mixed()],[(f.b,'case-0-1')])
                    self.assertNotIn(f.a,settled())
                finally:f.aux.rollback()
        for day in (f.a,f.b):
            with self.subTest(missing=day):
                f.aux.execute("update source_days set status='failed' where day=? and source='orders'",(day,))
                try:self.assertNotIn(f.a,settled())
                finally:f.aux.rollback()
        self.assertTrue(payments.settled_matches(self.proof(),2,227,1,120,f.a))

    def test_payment_and_sale_on_different_days_require_both_ledgers_and_all_credits(self):
        f=self.f
        self.move_second_sale_to_next_day()
        proof=self.proof()
        self.assertTrue(payments.settled_matches(proof,2,227,1,120,f.a),proof)
        self.assertFalse(payments.settled_matches(proof,2,227,2,240,f.a))
        row=self.view()
        self.assertEqual((row['income'],row['profit']),(120,100))
        self.assertEqual(row['payment']['laterDealsAmount'],120)
        self.assertEqual(row['payment']['settledReceipts']['buyer'],100)
        self.assertEqual(row['payment']['receiptDelta'],0)
        for key in ('orders','buyer','coupon','voidBuyer','voidCoupon','voidOrders'):
            altered=copy.deepcopy(row)
            altered['payment']['settledReceipts']['bridge']['laterDeals'][key]+=1
            reconciliation_rules.certify(altered,f.b)
            self.assertIsNone(altered['profit'])
        for sql in ("update bills set amount=19 where bid='b1-1'",
                    "update source_days set status='failed' where source='orders' and day=(select max(day) from parts)",
                    "update parts set status='未知' where sn='case-0-1'"):
            with self.subTest(sql=sql):
                f.aux.execute(sql)
                try:self.assertFalse(self.proof().get('settlementVerified'))
                finally:f.aux.rollback()

    def test_prior_payment_is_booked_once_on_the_actual_sale_date(self):
        f=self.f
        with f.db,f.aux:
            f.db.execute("update p_sale set day=?",(f.b,))
            f.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrCnt',1,'$.payOrdrAmt',case when state_date=? then 1.2 else 1.07 end)",(f.a,))
            f.aux.execute("update parts set day=?",(f.b,))
            f.aux.execute("update payment_orders set deal_at=?",(f.b+' 10:00:00',))
            f.aux.execute("update payment_orders set paid_at=? where sn='case-0-1'",(f.b+' 09:00:00',))
            f.aux.execute('update payment_days set paid_n=1,deal_n=case when day=? then 0 else 2 end',(f.a,))
            f.aux.execute("update source_days set n=1 where source='payments'")
            f.aux.execute("update source_days set n=case day when ? then 0 else 2 end where source='orders'",(f.a,))
        self.day=f.b
        proof=self.proof()
        self.assertTrue(payments.settled_matches(proof,1,107,2,240,f.b),proof)
        self.assertEqual(proof['priorPaidAmount'],120)
        self.assertEqual(self.view()['profit'],200)
        with f.aux:f.aux.execute("update bills set amount=99 where bid='b0-0'")
        self.assertFalse(self.proof().get('settlementVerified'))

    def test_full_pre_dispatch_reversal_is_not_a_credit_or_a_second_refund(self):
        f=self.f
        with f.db,f.aux:
            f.db.execute("update p_sale set status='未发货，退款成功' where sn='case-0-1'")
            for table in ('parts','payment_orders'):
                f.aux.execute("update "+table+" set status='未发货，退款成功' where sn='case-0-1'")
            f.aux.execute("delete from bills where sn='case-0-1'")
            ledger.record(f.aux,1,'bills',{f.a:0,f.b:3})
        self.assertFalse(self.proof().get('settlementVerified'))
        with f.db,f.aux:
            f.db.execute("insert into p_ref values(1,'r','case-0-1','退款成功',?,100,'未发货退款')",(f.b,))
            f.db.execute("update detail_daily set payload=json_set(payload,'$.sucRfOrdrAmt1d',1,'$.sucRfOrdrCnt1d',1) where state_date=?",(f.b,))
            f.aux.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,kind,status,coupon)
                          values(1,'r','case-0-1',?,?,100,1,'未发货退款','退款成功',20)""",(f.b,f.b))
            ledger.record(f.aux,1,'refunds',{f.a:0,f.b:1})
            f.aux.execute("""insert into bills values(1,'r1',?,'case-0-1',-100,'退款','退款','交易退款-订单退款','{}')""",(f.b,))
            ledger.record(f.aux,1,'bills',{f.a:0,f.b:4})
        self.assertFalse(self.proof().get('settlementVerified'))
        with f.aux:
            f.aux.execute("""insert into bills values(1,'r2',?,'case-0-1',-20,'优惠券结算','退款退优惠券','交易退款-优惠券结算','{}')""",(f.b,))
            ledger.record(f.aux,1,'bills',{f.a:0,f.b:5})
        proof=self.proof()
        self.assertTrue(payments.settled_matches(proof,2,227,2,240,f.a),proof)
        row=self.view()
        p=row['payment']
        self.assertEqual((row['income'],row['cost'],row['profit']),(240,20,220))
        self.assertEqual([p['settledReceipts'][k] for k in ('buyer','coupon','reversed')],[100,20,120])
        self.assertEqual(p['receiptDelta'],0)
        self.assertIn('未发货全退',p['reason'])
        # Older callers may only supply a ledger comparison, not a complete
        # incremental cache capable of independently proving the exemption.
        self.assertFalse(self.proof({'mid':1,'bills':{}}).get('settlementVerified'))
        table=merchant_console.payment_table([row])
        self.assertEqual(table['rows'][0][table['fields'].index('未发货全退冲销¥')],120)
        self.assertEqual(f.reports()[1][f.b]['profit'],-120)
        with f.aux:
            f.aux.execute("""insert into bills values(1,'bad',?,'case-0-1',1,'交易收入','交易收入','交易收入-订单收入','{}')""",(f.b,))
            ledger.record(f.aux,1,'bills',{f.a:0,f.b:6})
        self.assertFalse(self.proof().get('settlementVerified'))

    def test_a_coupon_debit_alone_does_not_certify_a_raw_full_reversal(self):
        # The bridge accepts a proven split. A raw coupon debit by itself
        # cannot establish the principal or a cost exemption.
        f=self.f
        with f.db,f.aux:
            f.db.execute("update p_sale set status='未发货，退款成功' where sn='case-0-1'")
            f.aux.execute("update parts set status='未发货，退款成功',paid=0,platform=120 where sn='case-0-1'")
            f.aux.execute("update payment_orders set status='未发货，退款成功',buyer=0,platform=120 where sn='case-0-1'")
            f.aux.execute("delete from bills where sn='case-0-1'")
            f.db.execute("insert into p_ref values(1,'r','case-0-1','退款成功',?,120,'未发货退款')",(f.b,))
            f.aux.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,kind,status,coupon)
                          values(1,'r','case-0-1',?,?,120,1,'未发货退款','退款成功',120)""",(f.b,f.b))
            f.aux.execute("""insert into bills values(1,'r2',?,'case-0-1',-120,'优惠券结算','退款退优惠券','交易退款-优惠券结算','{}')""",(f.b,))
            ledger.record(f.aux,1,'refunds',{f.a:0,f.b:1})
            ledger.record(f.aux,1,'bills',{f.a:0,f.b:4})
        proof=self.proof()
        self.assertEqual(proof['settlementCandidate'],227)
        self.assertFalse(proof.get('settlementVerified'))
        self.assertIsNone(self.view()['profit'])
        self.assertIsNone(self.view()['cost'])

    def test_full_coupon_reversal_requires_a_positive_total_not_buyer_cash(self):
        proof=self.proof()
        evidence=proof['settledReceipts']
        # At the bridge boundary, one sale was collected and one independently
        # verified pre-dispatch refund was funded entirely by platform coupons.
        lines=[dict(sn='paid',buyer=100,coupon=20),dict(sn='void',buyer=0,coupon=120)]
        same=settlement_evidence._partition(lines,{'void'})
        evidence.update(buyer=100,coupon=20,reversed=120,bridge=dict(
            sameDay=same,laterDeals=settlement_evidence._partition([],set()),
            priorPaid=settlement_evidence._partition([],set())))
        self.assertTrue(payments.settled_matches(proof,2,227,2,240,self.day))
        # Keep the gross and the credited totals balanced. A reversal count
        # without either a buyer or a coupon reversal must still fail.
        same.update(voidCoupon=0,coupon=140)
        evidence.update(reversed=0,coupon=140)
        self.assertFalse(payments.settled_matches(proof,2,227,2,240,self.day))

    def test_two_credits_one_coupon_and_cross_day_postings(self):
        proof=self.proof()
        self.assertFalse(payments.matches(proof,2,227,2,240))
        self.assertFalse(proof['verified'])
        self.assertFalse(proof['paymentVerified'])
        self.assertTrue(payments.settled_matches(proof,2,227,2,240,self.day))
        self.assertFalse(payments.settled_matches(proof,2,227,2,240,self.f.b))
        for inputs in ((2,226,2,240),(2,227,2,239),(1,227,2,240),(2,227,1,240)):
            self.assertFalse(payments.accounting_matches(proof,*inputs,self.day))
        row=self.view()
        p=row['payment']
        self.assertEqual((row['gmv'],row['income'],row['profit']),(227,240,200))
        self.assertTrue(row['profitConfirmed'])
        self.assertEqual(row['accounting']['paymentBasis'],'settlement')
        self.assertEqual((p['amountDelta'],p['receiptDelta'],p['settledReceipts']['coupon']),(13,0,40))
        self.assertNotIn('remainingDelta',p)
        self.assertNotIn('marketingDiscount',p)
        for r in self.f.reports()[1:]:
            self.assertEqual((r[self.day]['income'],r[self.day]['profit']),(240,200))
        # The original remains unchanged when the source reads again.
        self.assertEqual(self.view()['payment'],p)

    def test_export_and_details_keep_original_amount_and_receipt_proof_separate(self):
        def fetch(view):
            return merchant_console.fetch(self.f.root,1,'合成店铺',view)
        view=fetch('returns')
        with zipfile.ZipFile(io.BytesIO(fetch('export'))) as z:
            def read(label):
                return csv.DictReader(io.StringIO(z.read(label+'.csv').decode('utf-8-sig')))
            fields=read('07 售后明细').fieldnames
            self.assertEqual(fields,[s.replace('¥','（元）') for s in view['fields']])
            self.assertEqual(fields[-1],'应收冲减（元）')
            for name in ('01 经营日报','26 支付与成交核对'):
                rows={r['日期']:r for r in read(name)}
                keys=('日报支付额（元）','按支付时间订单合计（元）','支付金额差额（元）','核对后差额（元）',
                      '逐单买家回款（元）','逐单券入账（元）','订单与回款差额（元）')
                self.assertEqual([rows[self.day][k] for k in keys],['2.27','2.40','0.13','','2.00','0.40','0.00'])
                self.assertEqual([rows[self.f.b][k] for k in keys[-3:]],['','',''])

    def test_payment_units_follow_verified_receipts_and_still_require_exact_goods(self):
        f=self.f
        def flow(sold):
            with f.aux:
                f.aux.execute("insert or replace into traffic values(1,?,'1',5,10,?,?)",
                              (self.day,sold,ledger.stamp()))
            row=self.view()
            item=next(v for v in self.tables['traffic']['rows'] if v[:2]==[self.day,'1'])
            return row,item

        with f.aux,f.db:
            f.aux.execute("update parts set qty=3 where sn='case-0-0'")
            f.db.execute("update p_sale set qty=3 where sn='case-0-0'")
        row,item=flow(4)
        self.assertEqual(item[4:],[4,4,0,4,0,'支付日一致'])
        self.assertNotIn('商品支付件数待核',row['audit'])
        self.assertEqual((row['payment']['verified'],row['payment']['amountDelta'],
                          row['payment']['receiptDelta']),(False,13,0))
        self.assertTrue(row['profitConfirmed'])
        changed,item=flow(3)
        self.assertEqual(item[7:],[4,1,'支付日件数不符'])
        self.assertIn('商品销量有差异',changed['audit'])
        self.assertEqual(changed['profit'],row['profit'])
        missing,item=flow(None)
        self.assertEqual(item[7:],[4,None,'平台支付件数待补'])
        self.assertIn('商品支付件数待核',missing['audit'])
        with f.aux:
            f.aux.execute("update bills set amount=amount-1 where bid='b0-0'")
        broken,item=flow(4)
        self.assertEqual(item[7:9],[None,None])
        self.assertFalse(broken['available']['paymentProof'])
        self.assertIsNone(broken['profit'])

    def test_recheck_all_components_before_certification(self):
        row=self.view()
        for k in ('orders','buyer','coupon','total','reported','goods','freight','discount','day','checked'):
            with self.subTest(k=k):
                changed=copy.deepcopy(row)
                receipt=changed['payment']['settledReceipts']
                receipt[k]=receipt[k]+1 if type(receipt[k]) is int else 'changed'
                reconciliation_rules.certify(changed,self.f.b)
                self.assertFalse(changed['profitConfirmed'])
                self.assertIsNone(changed['profit'])

    def test_stale_missing_or_swapped_proof_never_balances(self):
        db=self.f.aux
        for sql in (
            "update bills set amount=amount+case when bid='b0-0' then -1 else 1 end where kind='交易收入'",
            "update bills set amount=amount+case when bid='b0-0' then 1 else -1 end where bid in ('b0-0','b0-2')",
            "update bills set sn='unrelated' where bid='b1-1'",
            "update bills set mid=2 where bid='b0-0'",
            "update bills set amount=-amount where bid='b0-2'",
            "update bills set description='其他入账' where bid='b1-0'",
            "update source_days set status='failed' where source='bills'",
            "update source_days set n=n+1 where source='bills'",
            "delete from source_days where source='payments'",
            "delete from payment_terms where sn='case-0-0'",
            "update payment_terms set freight=NULL where sn='case-0-0'",
            "update payment_terms set checked='invalid'",
            "update parts set total=total+case when sn='case-0-0' then -1 else 1 end",
            "update parts set qty=0 where sn='case-0-1'",
            "update parts set status='已取消' where sn='case-0-1'",
            "update payment_orders set deal_at=null where sn='case-0-1'",
        ):
            with self.subTest(sql=sql):
                db.execute(sql)
                try:self.assertFalse(self.proof().get('settlementVerified'))
                finally:db.rollback()
        self.assertTrue(self.proof()['settlementVerified'])

    def test_incremental_conflict_and_sku_cost_still_block_profit(self):
        cache=dict(mid=1,bills={'b0-0':[self.f.b,'case-0-0',101,'交易收入','交易收入','交易收入-订单收入']})
        self.assertFalse(self.proof(cache).get('settlementVerified'))
        with self.f.db:self.f.db.execute('delete from p_cost')
        row=self.view()
        self.assertTrue(row['payment']['settlementVerified'])
        self.assertFalse(row['profitConfirmed'])
        self.assertIsNone(row['profit'])

    def test_disputed_report_outside_bounds_and_wrong_counts_stay_blocked(self):
        for field,value in (('payOrdrAmt',1.99),('payOrdrCnt',1),('payOrdrAmt',2.41)):
            with self.f.db:
                self.f.db.execute("update detail_daily set payload=json_set(payload,'$.payOrdrAmt',2.27,'$.payOrdrCnt',2,?,?) where state_date=?",('$.'+field,value,self.day))
            row=self.view()
            self.assertFalse(row['payment'].get('settlementVerified'))
            self.assertIsNone(row['profit'])
