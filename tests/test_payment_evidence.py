from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import order_evidence
import payment_evidence as payments
import profit_import
import profit_store
import trade_display
import traffic


A, B = '2026-01-07', '2026-01-08'


def order(sn, paid=A, deal=A, status='已发货', buyer='10.00', coupon='2.00', income='13.00'):
    return {'订单号': sn+'\t', '支付时间': paid+' 09:35:20' if paid else '',
            '订单成交时间': deal+' 10:00:20' if deal else '', '订单状态': status,
            '发货时间': '', '确认收货时间': '', '商品id': '1', '商品规格': '规格', '样式ID': '2',
            '商品': '合成样本', '商品数量(件)': '3', '商品总价(元)': '25.00',
            '用户实付金额(元)': buyer, '平台优惠折扣(元)': coupon,
            '多多支付立减金额(元)': '1.00', '商家实收金额(元)': income}


class PaymentEvidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        local = patch.object(profit_store, 'DB', self.folder/'pdd.db')
        local.start()
        self.addCleanup(local.stop)
        with closing(profit_store.connect()) as db, db:
            db.executescript("""create table detail_daily(mall_id,state_date,payload);
                create table detail_coverage(mall_id,kind,day,status,row_count,updated_at);
                insert into detail_daily values(5,'2026-01-07','{}'),(5,'2026-01-08','{}');
                insert into detail_coverage values(5,'daily','2026-01-07','complete',1,'2026-01-09T05:00:00+08:00'),
                       (5,'daily','2026-01-08','complete',1,'2026-01-09T05:00:00+08:00');""")
        self.daily(A, 0, '0')
        self.daily(B, 0, '0')

    def daily(self, day, count, amount):
        data = dict(stateDate=day, payOrdrCnt=count, payOrdrAmt=amount)
        with closing(profit_store.connect()) as db, db:
            db.execute('update detail_daily set payload=? where state_date=?', (json.dumps(data), day))

    def store(self, rows, *, original=None):
        original = original if original is not None else rows
        order_evidence.persist(self.folder, order_evidence.parts, 5, original, A, B)
        profit_import.save_orders(original, A, B, 5)
        return payments.save(self.folder, 5, rows, A, B)

    def proof(self):
        return payments.read(self.folder, 5)

    def partial_day(self, *, rows=None, markers='------', uv=0, **values):
        class Published(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 1, 10, 5, tzinfo=ledger.TZ).astimezone(tz)
        clock = patch.object(dt, 'datetime', Published)
        clock.start()
        self.addCleanup(clock.stop)
        self.store(rows or [])
        raw = dict(dict.fromkeys(trade_display.FIELDS), stateDate=A, **values)
        with closing(profit_store.connect()) as db, db:
            db.execute("update detail_daily set payload=? where state_date=?", (json.dumps(raw), A))
            db.execute("update detail_coverage set status='partial' where day=?", (A,))
            db.execute("insert into p_loaded values(5,'refunds',?,?,0)", (A, B))
        with closing(ledger.connect(self.folder)) as db, db:
            trade_display.init(db)
            traffic.init(db)
            db.execute("insert into trade_display values(5,?,?,?)", (A, markers, ledger.stamp()))
            db.execute("insert into traffic values(5,?,'',?,?,null,?)", (A, uv, uv, ledger.stamp()))
            for source, quantity in [('traffic', 1), ('bills', 0), ('refunds', 0)]:
                ledger.record(db, 5, source, {A: quantity})
        return raw

    def test_complete_trade_proof_restores_zero_without_changing_original(self):
        raw = self.partial_day()
        day = self.proof()[A]
        self.assertTrue(day['verified'], day)
        self.assertEqual((day['paidAmount'], day['paidOrders'], day['dealOrders']), (0, 0, 0))
        with closing(profit_store.connect()) as db:
            self.assertNotIn(A, payments._daily(db, 5, A, B))
            self.assertEqual(payments._daily(db, 5, A, B, self.folder)[A], (0, 0))
            self.assertEqual(payments._daily(db, 6, A, B, self.folder), {})
            self.assertEqual(json.loads(db.execute("select payload from detail_daily where state_date=?", (A,)).fetchone()[0]), raw)
            self.assertEqual(db.execute("select status from detail_coverage where day=?", (A,)).fetchone()[0], 'partial')

    def test_explicit_zero_rate_without_traffic_needs_full_empty_export(self):
        self.partial_day(uv=0,markers='---V--',payUvRto=0)
        self.assertTrue(self.proof()[A]['verified'])
        with closing(ledger.connect(self.folder)) as db,db:
            db.execute('update payment_days set paid_n=1 where day=?',(A,))
        self.assertFalse(self.proof()[A]['verified'])

    def test_positive_product_payment_blocks_zero_when_traffic_is_incomplete(self):
        import morning_review
        self.partial_day(uv=10, markers='---V--', payUvRto=0)
        day = dt.date.fromisoformat(A)
        zero = dict(statDate=A, goodsUv=2, goodsPv=3, payOrdrAmtCent=0, payOrdrAmt='0',
                    payOrdrCnt=0, payOrdrGoodsQty=0)
        paid = dict(zero, goodsPv=None, payOrdrAmtCent=1250, payOrdrAmt='12.50',
                    payOrdrCnt=1, payOrdrGoodsQty=1)
        with closing(ledger.connect(self.folder)) as db:
            traffic.save(db, 5, '8', [zero], day, day)
            traffic.save(db, 6, '8', [paid], day, day)
            self.assertTrue(self.proof()[A]['verified'])
            traffic.save(db, 5, '8', [paid], day, day)
            self.assertEqual(db.execute("select sold from traffic where mid=5 and gid='8'").fetchone()[0], 0)
            for rows in ([paid], []):
                traffic.save(db, 5, '8', rows, day, day)
                self.assertFalse(self.proof()[A]['verified'])
                self.assertTrue(morning_review.due(self.folder,5,day)[0])
            with db:
                db.execute('drop table product_payment')
            self.assertTrue(self.proof()[A]['verified'])

    def test_zero_conversion_with_visitors_requires_all_cross_checks(self):
        self.partial_day(uv=10, markers='---V--', payUvRto=0)
        self.assertTrue(self.proof()[A]['verified'])
        for source in ('traffic', 'bills', 'orders', 'refunds'):
            with self.subTest(missing=source), closing(ledger.connect(self.folder)) as db:
                with db:
                    db.execute("update source_days set status='partial' where source=? and day=?", (source, A))
                self.assertFalse(self.proof()[A]['verified'])
                self.assertTrue(self.proof()[B]['verified'])
                with db:
                    db.execute("update source_days set status='complete' where source=? and day=?", (source, A))
        with closing(ledger.connect(self.folder)) as db, db:
            db.execute("update trade_display set mid=6")
        self.assertFalse(self.proof()[A]['verified'])

    def test_proved_no_refund_preserves_real_original_payment(self):
        self.partial_day(rows=[order('x')], markers='VVVV--', uv=10,
                         payUvRto=0.1, payOrdrCnt=1, payOrdrAmt=12, payOrdrUsrCnt=1)
        day = self.proof()[A]
        self.assertTrue(day['verified'], day)
        self.assertEqual((day['paidAmount'], day['paidOrders'], day['dealIncome']), (1200, 1, 1300))

    def test_zero_sales_proof_cannot_erase_payment_before_cancellation(self):
        self.partial_day(rows=[order('x', A, '', '未成交，退款成功')])
        day = self.proof()[A]
        self.assertEqual(day['noDealRefunds'], 1)
        self.assertFalse(day['paymentVerified'])
        self.assertFalse(day['verified'])

    def test_mixed_missing_fields_and_wrong_shop_never_become_zero(self):
        self.partial_day(markers='-V----', payOrdrCnt=0)
        self.assertFalse(self.proof()[A]['verified'])
        with closing(ledger.connect(self.folder)) as db, db:
            db.execute("update trade_display set markers='------'")
        with closing(profit_store.connect()) as db, db:
            raw = dict(dict.fromkeys(trade_display.FIELDS), stateDate=A, mallId=6)
            db.execute("update detail_daily set payload=? where state_date=?", (json.dumps(raw), A))
        self.assertFalse(self.proof()[A]['verified'])

    def test_legacy_daily_chinese_shop_fields_cannot_certify_payment(self):
        self.store([])
        for key in ('店铺ID','店铺id'):
            raw = dict(stateDate=A, mallId=5, payOrdrCnt=0, payOrdrAmt=0, **{key: 6})
            with closing(profit_store.connect()) as db, db:
                db.execute("update detail_daily set payload=? where state_date=?", (json.dumps(raw), A))
            self.assertFalse(self.proof()[A]['paymentVerified'])
            self.assertTrue(self.proof()[B]['paymentVerified'])

    def test_pending_refunds_crossovers_and_no_double_counting(self):
        rows = [order('a'), order('b', A, B, buyer='7', coupon='1', income='8'),
                order('c', A, '', '未成交，退款成功', '3', '0', ''),
                order('d', '', '', '已取消', '', '', ''),
                order('e', '', '', '未成交，退款成功', '', '', '')]
        self.daily(A, 3, '23')
        self.assertEqual(self.store(rows+[dict(rows[0])], original=rows), 5)
        proof = self.proof()
        self.assertEqual(set(proof), {A, B})
        a, b = proof[A], proof[B]
        self.assertTrue(a['verified'], a)
        self.assertTrue(b['verified'], b)
        self.assertEqual((a['paidOrders'], a['paidAmount'], a['dealOrders'], a['dealIncome']), (3, 2300, 1, 1300))
        from payment_reconciliation import matches
        import merchant_console
        self.assertEqual((a['sameDayAmount'],a['laterDealsAmount'],a['noDealRefundAmount']),(1200,800,300))
        self.assertEqual((a['sameDayIncome'],a['priorPaidAmount']),(1300,0))
        self.assertEqual((b['sameDayIncome'],b['priorPaidAmount']),(0,800))
        self.assertTrue(matches(a,3,2300,1,1300))
        for key in ('sameDayAmount','laterDealsAmount','noDealRefundAmount','sameDayIncome','priorPaidAmount'):
            self.assertFalse(matches(dict(a,**{key:a[key]+1}),3,2300,1,1300))
        view=merchant_console.payment_view(a,[A,2300,3],(1,1300),
            dict(paymentVerified=True,paymentProof=a,orders=1,income=1300))
        self.assertEqual(view['remainingDelta'],0)
        self.assertIn('同日成团 ¥12.00',view['reason'])
        self.assertIn('同日付款 ¥13.00',view['reason'])
        self.assertEqual((a['sameDay'], a['laterDeals'], a['noDealRefunds']), (1, 1, 1))
        self.assertEqual((b['paidOrders'], b['paidAmount'], b['priorPaid'], b['dealIncome']), (0, 0, 1, 800))
        self.assertEqual((b['pending'], b['other'], b['missingPayment']), (0, 0, 0))
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertEqual(db.execute("select count(*) from payment_orders where paid_at is null").fetchone()[0], 2)
            self.assertFalse(db.execute('select 1 from bills').fetchone())
            self.assertFalse(db.execute('select 1 from cases').fetchone())
        self.assertNotIn('订单号', json.dumps(proof, ensure_ascii=False))

    def test_china_day_and_boundary_records(self):
        current = order('x', A, A)
        current['支付时间'] = '2026-01-06T16:00:01+00:00'
        rows = [current, order('y', '2026-01-06', A), order('z', B, '2026-01-09')]
        self.daily(A, 1, '12')
        self.daily(B, 1, '12')
        self.store(rows)
        proof = self.proof()
        self.assertEqual(set(proof), {A, B})
        self.assertEqual((proof[A]['sameDay'], proof[A]['priorPaid'], proof[B]['laterDeals']), (1, 1, 1))
        self.assertTrue(all(r['verified'] for r in proof.values()), proof)
        with closing(profit_store.connect()) as db, db:
            db.execute("delete from p_sale where sn='z'")
        self.assertFalse(self.proof()[B]['verified'])

    def test_missing_payment_and_unresolved_orders_never_explain_the_gap(self):
        rows = [order('x', '', A), order('y', A, '', '待成交'), order('z', A, '', '已取消')]
        self.daily(A, 2, '24')
        self.store(rows)
        a = self.proof()[A]
        self.assertTrue(a['paymentVerified'] and a['dealVerified'])
        self.assertEqual((a['pending'], a['other'], a['missingPayment']), (1, 1, 1))
        self.assertFalse(a['verified'])

    def test_raw_payment_amount_count_and_cutoff_are_independently_required(self):
        self.store([order('a')])
        for n, amount in ((1, '10.00'), (1, '13.00'), (0, '12.00'), (1, None)):
            with self.subTest(n=n, amount=amount):
                self.daily(A, n, amount)
                self.assertFalse(self.proof()[A]['paymentVerified'])
        self.daily(A, 1, '12')
        self.assertTrue(self.proof()[A]['verified'])
        with closing(profit_store.connect()) as db, db:
            db.execute("update detail_coverage set updated_at='2026-01-08T02:59:59+08:00' where day=?", (A,))
        self.assertFalse(self.proof()[A]['verified'])

    def test_missing_coupon_is_unknown_even_when_sum_would_match(self):
        self.daily(A, 1, '10')
        self.store([order('x', A, '', '未成交，退款成功', '10', '', '')])
        a = self.proof()[A]
        self.assertIsNone(a['paidAmount'])
        self.assertFalse(a['verified'])

    def test_same_totals_wrong_order_or_per_order_amount_rejected(self):
        self.daily(A, 2, '24')
        self.store([order('x'), order('y')])
        with closing(profit_store.connect()) as db, db:
            db.execute("update p_sale set income=case when sn='x' then 1400 else 1200 end")
        self.assertFalse(self.proof()[A]['dealVerified'])
        with closing(profit_store.connect()) as db, db:
            db.execute("update p_sale set income=1300")
        self.assertTrue(self.proof()[A]['verified'])
        with closing(ledger.connect(self.folder)) as db, db:
            db.execute("update parts set sn='changed' where sn='x'")
        self.assertFalse(self.proof()[A]['verified'])

    def test_coverage_is_required_even_on_zero_days(self):
        self.assertEqual(self.proof(), {})
        self.assertFalse((self.folder/'collection.db').exists())
        self.store([])
        self.assertTrue(self.proof()[A]['verified'])
        with closing(ledger.connect(self.folder)) as db, db:
            db.execute("delete from source_days where day=?", (A,))
        self.assertFalse(self.proof()[A]['dealVerified'])
        with closing(profit_store.connect()) as db, db:
            db.execute("delete from p_loaded")
        self.assertFalse(self.proof()[B]['verified'])

    def test_incorrect_scope_or_conflicts_preserve_last_evidence(self):
        row = order('x')
        self.daily(A, 1, '12')
        self.store([row])
        prior = self.proof()
        self.assertEqual(payments.read(self.folder, 6), {})
        with self.assertRaises(ValueError):
            payments.save(self.folder, 6, [row], A, B)
        missing = dict(row)
        missing.pop('支付时间')
        for rows in ([missing], [row, order('x', buyer='1')], [order('x', buyer='9')],
                     [order('x', B, A)], [dict(row, 订单状态='未成交，退款成功')]):
            with self.assertRaises(ValueError):
                payments.save(self.folder, 5, rows, A, B)
        self.assertEqual(self.proof(), prior)
        payments.save(self.folder, 5, [], A, B)
        self.assertFalse(self.proof()[A]['verified'])
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertEqual(db.execute("select count(*) from payment_orders").fetchone()[0], 1)
