"""Synthetic, read-only refund classification tests. Times below are Beijing time."""
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import order_evidence
import payment_evidence
import refund_links
import refund_stages
from business_ledger import TZ


def epoch(value):
    return int(dt.datetime.fromisoformat(value).replace(tzinfo=TZ).timestamp())


class RefundStages(unittest.TestCase):
    def setUp(self):
        db = self.db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("attach database ':memory:' as mainshop")
        db.execute("""create table mainshop.profit_source(
            shop integer,kind text,id text,data text,primary key(shop,kind,id))""")
        order_evidence.init(db)
        payment_evidence.init(db)
        db.execute("""insert into parts(mid,sn,line,day,paid,platform,received,status)
            values(1,'a',1,'2026-01-02',1000,130,1200,'已收货')""")
        db.execute("""insert into payment_orders values(
            1,'a','2026-01-02T00:01:00+08:00','2026-01-02T00:02:00+08:00','已收货',
            1000,130,70,1200,'2026-01-03T04:00:00Z','2026-01-03 18:00:00','2026-01-05 08:00:00')""")
        self.links = {}

    def claim(self, ref, close, principal, *, coupon=0, kind='退款', status='退款成功', mid=1, millis=None):
        raw = dict(id=ref, orderSn='a', afterSalesTypeName=kind, afterSalesTitle='售后，'+status,
                   createdAt=epoch('2026-01-02 12:00:00'), closeTime=epoch(close),
                   refundAmount=principal+coupon, returnCouponAmount=coupon, orderAmount=9999)
        if millis is not None:
            raw['closeTime'] = raw['closeTime']*1000 + millis
        case = order_evidence.case_row(mid, ref, raw, '2026-10-01')
        self.db.execute('insert into cases values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)', case)
        self.db.execute("insert into mainshop.profit_source values(?,'refunds',?,?)", (mid, ref, json.dumps(raw)))
        if mid == 1:
            self.links[ref] = (principal, coupon, '已核', '2026-09-02', None)

    def results(self, conflicts=()):
        db = self.db
        db.execute('pragma query_only=on')
        try:
            return refund_stages.classify(
                db, 1, db.execute('select * from cases'), {'a': list(db.execute('select * from parts'))},
                self.links, conflicts=conflicts)
        finally:
            db.execute('pragma query_only=off')

    def test_uses_completion_despite_earlier_application_and_later_receipt_and_cash(self):
        self.claim('later', '2026-01-03 18:01:00', 500, millis=123)
        self.claim('earlier', '2026-01-03 00:01:00', 100)
        self.claim('middle', '2026-01-03 12:01:00', 400)
        self.claim('open', '2026-01-03 12:02:00', 20, status='处理中')
        rows = self.results()
        self.assertEqual(set(rows), {'earlier', 'middle', 'later'})
        self.assertEqual([(rows[k]['stage'], rows[k]['cumulative'], rows[k]['extent'])
                          for k in ('earlier', 'middle', 'later')],
                         [('未发货', 100, '部分'), ('已发货未收货', 500, '部分'), ('已收货', 1000, '全额')])
        self.assertEqual(rows['later']['completedAt'], '2026-01-03 18:01:00.123')
        self.assertEqual(rows['middle']['shippedAt'], '2026-01-03 12:00:00')
        self.assertEqual(rows['earlier']['receivedAt'], '2026-01-03 18:00:00')

    def test_cross_period_uses_only_verified_principal_not_coupon_or_platform_discount(self):
        self.claim('first', '2026-01-03 01:00:00', 800, coupon=200)
        self.claim('last', '2026-09-01 09:00:00', 200)
        bills = [dict(mid=1, sn='a', day='2026-09-02', bid=str(i), amount=-value,
                      kind='退款' if i != 1 else '优惠券结算', detail='退款' if i != 1 else '退款退优惠券',
                      description='') for i, value in enumerate((800, 200, 200))]
        self.links = refund_links.reconcile(list(self.db.execute('select * from cases')), bills, {'2026-09-02'})
        rows = self.results()
        self.assertEqual((rows['first']['extent'], rows['first']['cumulative']), ('部分', 800))
        self.assertEqual((rows['last']['extent'], rows['last']['cumulative']), ('全额', 1000))
        self.assertEqual((rows['last']['buyerPaid'], rows['last']['platformDiscount']), (1000, 130))

    def test_unknown_order_within_day_keeps_later_aggregate(self):
        self.claim('first', '2026-01-03 10:00:00', 100)
        self.claim('second', '2026-01-03 14:00:00', 400)
        self.claim('last', '2026-01-04 00:00:01', 500)
        self.db.execute("delete from mainshop.profit_source where id='first'")
        rows = self.results()
        for key in ('first', 'second'):
            self.assertEqual(rows[key]['extent'], '待核')
            self.assertIsNone(rows[key]['cumulative'])
        self.assertEqual(rows['first']['stage'], '待核')
        self.assertEqual(rows['second']['stage'], '已发货未收货')
        self.assertEqual((rows['last']['extent'], rows['last']['cumulative']), ('全额', 1000))

    def test_equal_seconds_do_not_imply_order_even_with_one_millisecond_timestamp(self):
        self.claim('a', '2026-01-03 12:00:00', 100)
        self.claim('b', '2026-01-03 12:00:00', 400, millis=400)
        self.claim('c', '2026-01-03 18:00:00', 500)
        rows = self.results()
        for key in rows:
            self.assertEqual(rows[key]['stage'], '待核')
            self.assertIn('先后', rows[key]['stageReason'])
        self.assertEqual([rows[key]['extent'] for key in 'abc'], ['待核', '待核', '全额'])

    def test_old_store_date_only_compares_strictly_separate_days_and_does_not_migrate(self):
        self.claim('a', '2026-01-02 18:01:00', 100)
        self.claim('b', '2026-01-03 12:01:00', 100)
        self.claim('c', '2026-01-04 10:00:00', 800)
        self.db.execute('drop table mainshop.profit_source')
        rows = self.results()
        self.assertEqual([rows[key]['stage'] for key in 'abc'], ['未发货', '待核', '已收货'])
        self.assertTrue(all(row['completedAt'] is None for row in rows.values()))
        self.db.execute('drop table payment_orders')
        rows = self.results()
        self.assertTrue(all(row['stage'] == '待核' and row['shippedAt'] is None for row in rows.values()))
        self.assertEqual(rows['c']['extent'], '全额')

    def test_status_alone_cannot_fill_missing_fulfilment_times(self):
        self.claim('r', '2026-01-04 09:00:00', 1000)
        self.db.execute('update payment_orders set received=null')
        self.assertIn('缺少确认收货', self.results()['r']['stageReason'])
        self.db.execute('update payment_orders set shipped=null')
        self.assertIn('缺少发货', self.results()['r']['stageReason'])
        for table in ('parts', 'payment_orders'):
            self.db.execute("update "+table+" set status='未发货，退款成功'")
        self.assertEqual(self.results()['r']['stage'], '待核')
        self.db.execute("update cases set kind='未发货退款'")
        self.db.execute("delete from mainshop.profit_source")
        self.assertEqual(self.results()['r']['stage'], '未发货')

    def test_missing_receipt_requires_shipment_and_a_compatible_later_snapshot(self):
        self.claim('r', '2026-01-03 13:00:00', 1000)
        self.db.execute("update payment_orders set received=null,status='已发货，退款成功'")
        # The other order record still explicitly says that it was received.
        self.assertEqual(self.results()['r']['stage'], '待核')
        self.db.execute("update parts set status='已发货'")
        self.assertEqual(self.results()['r']['stage'], '已发货未收货')
        for checked in (None, '无效', '2026-01-03 12:59:59', '2026-01-03 13:00:00'):
            self.db.execute('update payment_orders set checked=?', (checked,))
            self.assertEqual(self.results()['r']['stage'], '待核')
        self.db.execute("update parts set status='已发货，退款成功',checked='2026-01-03 13:00:01'")
        self.assertEqual(self.results()['r']['stage'], '已发货未收货')
        self.db.execute("update payment_orders set shipped=null")
        self.assertEqual(self.results()['r']['stage'], '待核')

    def test_same_day_sequence_with_millisecond_precision(self):
        self.claim('later', '2026-01-03 12:10:00', 900, millis=20)
        self.claim('earlier', '2026-01-03 12:10:00', 100, millis=19)
        rows = self.results()
        self.assertEqual(rows['earlier']['extent'], '部分')
        self.assertEqual(rows['later']['extent'], '全额')

    def test_reads_only_requested_keys_across_multiple_batches(self):
        self.claim('r', '2026-01-03 13:00:00', 1000)
        self.db.execute("insert into payment_orders(mid,sn,buyer) values(1,'unused',50)")
        self.db.execute("insert into mainshop.profit_source values(1,'refunds','unused','{}')")
        groups = {str(i): [dict(ref=str(i))] for i in range(801)}
        groups['a'] = [dict(ref='r')]
        payments, sources = refund_stages._load(self.db, 1, groups)
        self.assertEqual(set(payments), {'a'})
        self.assertEqual(set(sources), {'r'})

    def test_unverified_prior_principal_blocks_later_extent_without_erasing_stage(self):
        self.claim('a', '2026-01-02 18:01:00', 100)
        self.claim('b', '2026-01-03 12:01:00', 100)
        self.claim('c', '2026-01-04 10:00:00', 800)
        for bad_link in ((None, None), (101, 0), (90, 10), (0, 0), (True, 0)):
            self.links['b'] = bad_link
            rows = self.results()
            self.assertEqual(rows['a']['extent'], '部分')
            self.assertEqual(rows['c']['stage'], '已收货')
            for key in 'bc':
                self.assertEqual(rows[key]['extent'], '待核')
                self.assertIsNone(rows[key]['cumulative'])

    def test_zero_missing_and_excess_are_not_partial_or_full(self):
        self.claim('r', '2026-01-04 09:00:00', 1001)
        self.assertIn('超过', self.results()['r']['extentReason'])
        for paid in (0, None):
            self.db.execute('update parts set paid=?,platform=null', (paid,))
            self.db.execute('update payment_orders set buyer=?,platform=null', (paid,))
            row = self.results()['r']
            self.assertEqual((row['buyerPaid'], row['platformDiscount'], row['extent']), (paid, None, '待核'))

    def test_missing_order_multiline_revision_and_payment_divergence(self):
        self.claim('r', '2026-01-04 09:00:00', 1000)
        self.assertEqual(self.results({'a'})['r']['extent'], '待核')
        self.db.execute("update payment_orders set buyer=900")
        self.assertEqual(self.results()['r']['extent'], '待核')
        self.db.execute("insert into parts(mid,sn,line,paid) values(1,'a',2,900)")
        self.assertIn('多商品', self.results()['r']['extentReason'])
        self.db.execute('delete from payment_orders')
        self.db.execute('delete from parts')
        missing = self.results()['r']
        self.assertIsNone(missing['buyerPaid'])
        self.assertEqual(missing['completedAt'], '2026-01-04 09:00:00')
        self.assertEqual((missing['stage'], missing['extent']), ('待核', '待核'))

    def test_order_level_voucher_does_not_inflate_verified_principal(self):
        self.claim('a', '2026-01-02 19:00:00', 400)
        self.claim('b', '2026-01-03 15:00:00', 600)
        self.links = {'a': (400, None), 'b': (600, None)}
        rows = self.results()
        self.assertEqual((rows['a']['extent'], rows['b']['extent']), ('部分', '全额'))
        self.assertEqual(rows['b']['cumulative'], 1000)
        self.links['a'] = (400, -1)
        self.assertEqual(self.results()['b']['extent'], '待核')

    def test_scope_spoofed_evidence_and_invalid_timeline_fail_closed(self):
        self.claim('r', '2026-01-03 13:00:00', 1000)
        self.claim('r', '2026-01-04 14:00:00', 200, mid=2)
        self.claim('other', '2026-01-03 11:00:00', 1000, mid=2)
        self.db.execute("insert into parts(mid,sn,line,paid) values(2,'a',1,1)")
        self.db.execute("insert into payment_orders(mid,sn,buyer) values(2,'a',1)")
        self.assertEqual(list(self.results()), ['r'])
        self.assertEqual(self.results()['r']['stage'], '已发货未收货')
        for changed in (dict(mallId=2), dict(id='other'), dict(orderSn='wrong'), dict(refundAmount=900),
                        dict(refundAmount=1000.0), dict(returnCouponAmount=False),
                        dict(closeTime=epoch('2026-01-04 00:00:00')), dict(closeTime=10**30),
                        dict(afterSalesTitle='处理中'), dict(createdAt=epoch('2026-01-03 14:00:00')), []):
            self.db.execute('update mainshop.profit_source set data=? where shop=1', (json.dumps(changed),))
            row = self.results()['r']
            self.assertEqual((row['stage'], row['extent'], row['completedAt']), ('待核', '待核', None))
        self.db.execute('delete from mainshop.profit_source')
        self.db.execute("update payment_orders set received='2026-01-02 18:00:00'")
        row = self.results()['r']
        self.assertIsNone(row['receivedAt'])
        self.assertIsNone(row['shippedAt'])
        self.assertEqual(row['stage'], '待核')
