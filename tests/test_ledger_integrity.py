"""Cross-day accounting invariants using synthetic, disposable shop books."""
import csv
import datetime as dt
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import aftercare
import business_ledger as ledger
import cost_book
import detail_store
import incremental_profit
import ledger_import
import merchant_console
import merchant_exports
import profit_store
import test_reconciliation_guards as guards


class Clock(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        instant = cls(2026, 5, 21, 12, tzinfo=ledger.TZ)
        return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)


class LedgerIntegrity(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(dt, 'datetime', Clock))
        self.shop = guards.ReconciliationGuards()
        self.addCleanup(self.shop.doCleanups)
        self.shop.setUp()
        f = self.f = self.shop.f
        self.enterContext(patch.object(profit_store, 'DB', f.root / 'pdd.db'))
        merchant_exports.init(f.ledger)
        # Cover every day from the sale through yesterday, so the only gap
        # capable of blocking the order is the one introduced by the test.
        for n in (1, 2):
            day = str(dt.date.fromisoformat(f.c) + dt.timedelta(days=n))
            f.days.append(day)
            f.report(day, 0, 0)
            detail_store.save_promotion_day(f.db, 1, dt.date.fromisoformat(day), [], 'test')
        with f.db:
            f.db.execute("update p_loaded set hi=?", (f.days[-1],))
        self.shop.sale_rows([('a', 1000, 1000)])
        with f.ledger:
            f.ledger.execute('update parts set platform=60,total=1000')
            ledger.record(f.ledger, 1, 'ad_account', dict.fromkeys(f.days, 0))
            f.ledger.executemany('insert into promotion_report values(1,?,0,?,?)',
                                 [(day, ledger.stamp(), 'proof') for day in f.days])

    def cache(self, *, bills=None, refunds=None):
        f = self.f
        incremental_profit.save_cache(f.root, dict(
            mid=1, stamp=ledger.stamp(), since=f.a, through=f.days[-1], order_days=f.days,
            bill_days=f.days, refund_days=f.days, sales={'a': [f.a, 1000, '1', '蓝', 1]},
            bills=bills or {}, refunds=refunds or {}))

    def read(self):
        self.f.results()
        self.shop.view()
        return self.shop.days

    def check(self):
        return merchant_console.fetch(self.f.root, 1, '合成店铺', 'orderchecks')['rows'][0]

    def test_daily_observation_must_be_published_and_not_in_the_future(self):
        import payment_evidence
        f=self.f
        day=dt.date.fromisoformat(f.a)
        def set_time(when):
            with f.db:
                f.db.execute("update detail_coverage set updated_at=? where day=? and kind='daily'",(when,f.a))
        def pending():
            return detail_store.pending_days(f.db,1,'daily',day,day,0,gaps_only=True)
        for when in (f.b+'T02:59:59+08:00','2026-05-21T04:00:01+00:00','bad',f.b+'T04:00:00'):
            with self.subTest(when=when):
                set_time(when)
                row=self.read()[f.a]
                self.assertIsNone(row['profit'])
                self.assertFalse(row['available']['trade'])
                self.assertFalse(payment_evidence._daily(f.db,1,f.a,f.a))
                self.assertEqual(pending(),{day})
        set_time(f.a+'T19:00:00+00:00')
        self.assertEqual(self.read()[f.a]['profit'],500)
        self.assertEqual(payment_evidence._daily(f.db,1,f.a,f.a)[f.a],(1,940))
        self.assertFalse(pending())

    def test_bad_or_disputed_export_cannot_fall_back_to_matching_ad_list(self):
        f=self.f
        def verify(expected):
            data=profit_store.data(f.root,1)
            full=next(row for row in data['reconciliation'] if row['day']==f.a)
            for row in (full,data['incremental']['days'][f.a],data['selected'][f.a],self.read()[f.a]):
                self.assertEqual(row['profit'],expected)
                if expected is None:
                    self.assertIn('推广',str(row['gaps']))
                    self.assertIsNone(row.get('before_cost'))
        verify(500)
        with f.ledger:
            f.ledger.execute("insert into source_days values(1,'ad_spend_conflict',?,'conflict',null,null,?)",
                             (f.a,ledger.stamp()))
        verify(None)
        with f.ledger:
            f.ledger.execute("delete from source_days where source='ad_spend_conflict'")
            f.ledger.execute("update promotion_report set checked='2099-05-11T10:00:00+08:00' where day=?",(f.a,))
        verify(None)
        with f.ledger:f.ledger.execute("update promotion_report set checked=? where day=?",(ledger.stamp(),f.a))
        verify(500)

    def test_a_future_statement_cannot_seal_profit_or_suppress_a_repair(self):
        f=self.f
        self.assertEqual(self.read()[f.a]['profit'],500)
        db=f.ledger
        future=ledger.stamp()[:10]+'T12:00:01+08:00'
        for source in ('bills','refunds','orders','ad_account'):
            with self.subTest(source=source):
                try:
                    db.execute('update source_days set stamp=? where day=? and source=?',(future,f.a,source))
                    self.assertNotIn(f.a,ledger.verified_days(db,1,source))
                finally:db.rollback()
        with db:db.execute("update source_days set stamp=? where source='bills' and day=?",(future,f.a))
        self.shop.view()
        row=self.shop.days[f.a]
        self.assertFalse(row['available']['bills'])
        self.assertFalse(row['profitConfirmed'])
        self.assertNotIn(f.a,ledger.closed_bill_reports(f.root,1,Clock.now().date()))
        self.assertEqual(self.read()[f.a]['profit'],500)

    def test_fulfilment_conflict_holds_original_cost_until_verified(self):
        f = self.f
        order = {'订单号': 'a', '订单成交时间': f.a+' 09:01:00', '支付时间': f.a+' 09:00:00',
                 '订单状态': '未发货，退款成功', '用户实付金额(元)': '9.40', '平台优惠折扣(元)': '0.60',
                 '商品id': '1', '样式ID': '2', '商品规格': '蓝', '商品': '合成', '商品数量(件)': '1',
                 '商品总价(元)': '10', '商家实收金额(元)': '10', '发货时间': f.a+' 14:00:00'}
        ledger_import.order_snapshot(f.root, 1, [order], f.a, f.a, payments=True)
        detail_store.save_daily(f.db, 1, [dict(stateDate=f.a, payOrdrCnt=1, payOrdrAmt=10,
            payOrdrUsrCnt=1, payUvRto=0.1, sucRfOrdrAmt1d=0, sucRfOrdrCnt1d=0)])
        f.case('r', f.b, 940, 60)
        with f.ledger, f.db:
            f.ledger.execute("update cases set kind='未发货退款',spec='蓝'")
            f.db.execute("update p_ref set kind='未发货退款'")
        f.report(f.b, 940, 1)
        f.bill('p', f.b, -940)
        f.coupon('q', f.b, -60)
        day = self.read()[f.a]
        self.assertFalse(day['profitConfirmed'])
        self.assertIsNone(day['cost'])
        self.assertIsNone(self.shop.items['a'][19])
        self.assertIn('履约时点冲突', self.shop.tables['refundlinks']['rows'][0][18])
        cost = cost_book.handle(f.root, 1)['orders'][0]
        self.assertIsNone(cost['cost'])
        self.assertIn('待核', cost['locked'])
        # An explicit unshipped snapshot before completion is not enough either.
        with f.ledger:
            f.ledger.execute("update payment_orders set shipped=null,checked=?", (f.b,))
            f.ledger.execute("update parts set checked=?", (f.b,))
        self.assertFalse(self.read()[f.a]['profitConfirmed'])
        with f.ledger:
            f.ledger.execute("update parts set checked=?", (ledger.stamp(),))
        days = self.read()
        self.assertEqual((days[f.a]['cost'], days[f.a]['profit'], days[f.b]['profit']), (0, 1000, -1000))
        self.assertTrue(days[f.a]['profitConfirmed'])
        self.assertEqual(self.shop.items['a'][19], 0)
        self.cache(refunds={'r': [f.b, f.c, 'a', 940, '退款成功']})
        self.assertIsNone(self.read()[f.a]['cost'])
        self.cache(refunds={'r': [f.b, f.b, 'a', 940, '退款成功']})
        self.assertEqual(self.read()[f.a]['cost'], 0)

        # A non-operating deposit label must not mask a proven refund.
        f.bill('导出-transfer', f.b, 500, '其他', '其他', '转账-店铺保证金', sn='')
        transfer = [f.b, '', 500, '其他', '其他收入', '转账-店铺保证金']
        self.cache(bills={'transfer': transfer})
        days = self.read()
        self.assertEqual((days[f.a]['cost'],days[f.a]['profit'],days[f.b]['profit']),(0,1000,-1000))
        self.assertTrue(days[f.b]['available']['bills'])
        transfer[2]+=1
        self.cache(bills={'transfer': transfer})
        days = self.read()
        self.assertIsNone(days[f.a]['cost'])
        self.assertFalse(days[f.b]['profitConfirmed'])
        self.assertIn('增量与资金流水不一致', days[f.b]['gaps'])

    def test_cache_conflict_blocks_both_completion_days(self):
        f = self.f
        f.case('r', f.b, 300)
        f.report(f.b, 300, 1)
        f.bill('p', f.b, -300)
        for alternate in (f.c, f.a):
            self.cache(refunds={'r': [min(f.b, alternate), alternate, 'a', 300, '退款成功']})
            days = self.read()
            for d in (f.b, alternate):
                self.assertFalse(days[d]['profitConfirmed'])
                self.assertIsNone(days[d]['refund'])
                self.assertFalse(days[d]['available']['refunds'])
            self.assertCountEqual([r[0] for r in self.shop.tables['exceptions']['rows']], [f.b, alternate])
        self.cache(refunds={'r': [f.b, f.b, 'a', 300, '退款成功']})
        days = self.read()
        self.assertEqual([days[d]['profit'] for d in (f.a, f.b, f.c)], [500, -300, 0])
        self.assertFalse(self.shop.tables['exceptions']['rows'])

    def test_prior_debit_survives_window_without_cached_copy(self):
        f = self.f
        old = str(Clock.now(ledger.TZ).date() - dt.timedelta(days=95))
        f.case('prior', old, 100, sn='z')
        f.bill('old', old, -100, sn='z')
        f.case('recent', f.b, 200, sn='z')
        f.report(f.b, 200, 1)
        f.bill('new', f.b, -200, sn='z')
        for age in (89, 90, 95):
            old = str(Clock.now(ledger.TZ).date() - dt.timedelta(days=age))
            with f.db, f.ledger:
                f.db.execute("update p_ref set day=? where ref='prior'", (old,))
                f.ledger.execute("update cases set day=?,opened=? where ref='prior'", (old, old))
                f.ledger.execute("update bills set day=? where bid='old'", (old,))
            for cached in (False, True):
                copy = {'old': [old, 'z', -100, '退款', '退款', '交易退款-订单退款']}
                self.cache(bills=copy if cached else {})
                days = self.read()
                self.assertEqual(old in days, age == 89)
                self.assertTrue(days[f.b]['profitConfirmed'])
                self.assertEqual((days[f.b]['refund'], days[f.b]['cashRefund'], days[f.b]['profit']), (200, 200, -200))
        with f.ledger:
            f.ledger.execute("update source_days set status='failed' where source='bills' and day=?", (old,))
        self.shop.view()
        self.assertFalse(self.shop.days[f.b]['profitConfirmed'])

    def test_reversed_coupon_cannot_net_to_a_verified_receipt(self):
        f = self.f
        f.bill('pay', f.b, 940, '交易收入', '交易收入', '交易收入-订单回款')
        for bid, amount in [('coupon1', 100), ('coupon2', -40)]:
            f.bill(bid, f.b, amount, '优惠券结算', '优惠券补贴', '交易收入-优惠券结算')
        day = self.read()[f.b]
        self.assertIsNone(day['cash'])
        self.assertIsNone(day['coupon'])
        self.assertEqual(self.check()[2], '待核')
        self.assertTrue(all(r[6] is None and r[8] is None for r in self.shop.tables['receipts']['rows']))
        self.assertEqual(self.shop.tables['subsidies']['rows'][0][5:9], [None]*4)
        with f.ledger:
            f.ledger.execute("update bills set amount=20 where bid='coupon1'")
            f.ledger.execute("update bills set amount=40,day=? where bid='coupon2'", (f.c,))
        self.assertEqual(self.read()[f.c]['coupon'], 40)
        self.assertEqual(self.check()[2], '已核对')
        self.assertEqual(self.shop.tables['subsidies']['rows'][0][5:9], [940, 60, 1000, 0])

    def test_partial_status_needs_a_successful_claim_for_margin(self):
        f = self.f
        for status, posted, expected in [('退款失败', '退款失败', 500), ('已收货', '部分退款', None),
                                         ('部分退款', '已收货', None), ('已发货，退款成功', '已发货，退款成功', None),
                                         ('部分退款', '部分退款', None)]:
            with f.db, f.ledger:
                f.ledger.execute('update parts set status=?', (status,))
                f.db.execute('update p_sale set status=?', (posted,))
            self.read()
            item = self.shop.items['a']
            self.assertEqual(item[19], expected)
            if expected is None:
                self.assertEqual(item[14:16], [None, None])
                self.assertIn('待核', item[17])
        with zipfile.ZipFile(io.BytesIO(merchant_console.fetch(f.root, 1, '合成店铺', 'export'))) as book:
            item = next(csv.DictReader(io.StringIO(book.read('02 成交订单.csv').decode('utf-8-sig'))))
            self.assertEqual(item['商品毛利（元）'], '')
        f.case('r', f.b, 300)
        f.report(f.b, 300, 1)
        f.bill('p', f.c, -300)
        self.read()
        self.assertEqual(self.shop.items['a'][19], 200)

    def book_return(self):
        f = self.f
        day = dt.date.fromisoformat(f.b)
        start = incremental_profit.midnight(day)
        raw = dict(id='r', orderSn='a', afterSalesTitle='退款成功', afterSalesTypeName='退货退款',
                   createdAt=start+1800, closeTime=start+3600, refundAmount=700,
                   returnCouponAmount=0, goodsNumber=1)
        ledger_import.refund_snapshot(f.root, 1, {'r': raw}, day, day)
        f.report(f.b, 700, 1)
        f.bill('p', f.b, -700)
        self.read()
        review = dict(action='post', revision=0, ref='r', day=f.c, recovery=400, extra=0,
                      signature=self.shop.tables['care']['signatures']['r'])
        aftercare.save(f.root, 1, review)
        self.shop.view()
        self.assertEqual(self.shop.days[f.c]['profit'], 400)
        return day, raw, review

    def test_conflicting_cache_or_posting_freezes_existing_return(self):
        f = self.f
        _, _, review = self.book_return()
        for day, sn, amount in ((f.b, 'a', 701), (f.c, 'a', 700), (f.b, 'other', 700)):
            self.cache(refunds={'r': [f.b, day, sn, amount, '退款成功']})
            self.shop.view()
            self.assertFalse(self.shop.days[f.b]['profitConfirmed'])
            self.assertIsNone(self.shop.days[f.c]['profit'])
            self.assertNotIn('r', self.shop.tables['care']['signatures'])
            for action in ('post', 'undo'):
                with self.assertRaisesRegex(ValueError, '冲突'):
                    aftercare.save(f.root, 1, dict(review, action=action, revision=1, recovery=450))
        self.cache(refunds={'r': [f.b, f.b, 'a', 700, '退款成功']})
        with f.db:
            f.db.execute("update p_ref set cents=702 where ref='r'")
        self.shop.view()
        self.assertIsNone(self.shop.days[f.c]['profit'])
        with self.assertRaisesRegex(ValueError, '冲突'):
            aftercare.save(f.root, 1, dict(review, revision=1))
        with f.db:
            f.db.execute("update p_ref set cents=700 where ref='r'")
        self.shop.view()
        self.assertEqual(self.shop.days[f.c]['profit'], 400)
        self.assertEqual(aftercare.reviews(f.root, 1)['r']['revision'], 1)

    def test_rejected_revision_freezes_adjustment_on_its_booking_day(self):
        f = self.f
        day, raw, review = self.book_return()
        for change in (dict(goodsNumber=2), dict(refundAmount=701)):
            with self.assertRaises(ValueError):
                ledger_import.refund_snapshot(f.root, 1, {'r': dict(raw, **change)}, day, day)
            self.shop.view()
            for d in (f.b, f.c):
                self.assertFalse(self.shop.days[d]['profitConfirmed'])
            self.assertIsNone(self.shop.days[f.c]['profit'])
            self.assertNotIn('r', self.shop.tables['care']['signatures'])
            with self.assertRaisesRegex(ValueError, '冲突'):
                aftercare.save(f.root, 1, dict(review, revision=1, recovery=450))
        ledger_import.refund_snapshot(f.root, 1, {'r': raw}, day, day)
        self.shop.view()
        self.assertEqual(aftercare.reviews(f.root, 1)['r']['revision'], 1)
        self.assertEqual(self.shop.days[f.c]['profit'], 400)
        self.assertTrue(self.shop.days[f.c]['profitConfirmed'])

    def historical_preview(self):
        f = self.f
        old = str(Clock.now(ledger.TZ).date() - dt.timedelta(days=94))
        with f.db, f.ledger:
            f.ledger.execute("update parts set day=?", (old,))
            f.db.execute("update p_sale set day=?", (old,))
            f.db.execute("update p_cost set since=?", (old,))
            f.db.execute("update p_loaded set lo=? where kind='orders'", (old,))
        f.results()
        revision = cost_book.handle(f.root, 1)['revision']
        request = dict(action='preview', revision=revision, op='order', sn='a', mode='actual', total='4.50')
        ticket = cost_book.handle(f.root, 1, request)['ticket']
        return request, ticket

    def test_missing_or_moved_part_invalidates_cost_ticket(self):
        f = self.f
        request, ticket = self.historical_preview()
        for sql in ("update parts set day='2026-02-14',received=1100", "delete from parts"):
            with f.ledger:
                f.ledger.execute(sql)
            book = cost_book.handle(f.root, 1)
            self.assertIn('冲突', book['orders'][0]['locked'])
            with self.assertRaises(ValueError):
                cost_book.handle(f.root, 1, dict(request, action='commit', ticket=ticket))
            self.assertFalse(cost_book.handle(f.root, 1)['log'])

    def test_cost_preview_rechecks_historical_order_conflict(self):
        f = self.f
        request, ticket = self.historical_preview()
        for received, sku in [(1100, '2'), (1000, 'other')]:
            with f.ledger:
                f.ledger.execute("update parts set received=?,sku=?", (received, sku))
            book = cost_book.handle(f.root, 1)
            self.assertIn('冲突', book['orders'][0]['locked'])
            with self.assertRaises(ValueError):
                cost_book.handle(f.root, 1, dict(request, action='commit', ticket=ticket))
            self.assertFalse(book['log'])
        with f.ledger:
            f.ledger.execute("update parts set received=1000,sku='2'")
        new_ticket = cost_book.handle(f.root, 1, request)['ticket']
        result = cost_book.handle(f.root, 1, dict(request, action='commit', ticket=new_ticket))
        self.assertEqual(result['impact']['delta'], -50)

    def test_historical_cache_gap_reaches_per_order_and_receipts(self):
        f = self.f
        official = {'pay': [f.b, 'a', 940, '交易收入', '交易收入', '交易收入-订单回款'],
                    'coupon': [f.b, 'a', 60, '优惠券结算', '优惠券补贴', '交易收入-优惠券结算']}
        for bid, (day, sn, amount, kind, detail, description) in official.items():
            f.bill(bid, day, amount, kind, detail, description, sn)
        self.cache(bills={**official, 'more': [f.b, 'a', 120, '交易收入', '交易收入', '交易收入-订单回款']})
        day = self.read()[f.b]
        self.assertFalse(day['available']['bills'])
        self.assertIsNone(day['cash'])
        self.assertTrue(all(r[8] is None for r in self.shop.tables['receipts']['rows']))
        check = self.check()
        self.assertEqual(check[2], '待核')
        self.assertIsNone(check[7])
        self.cache(bills=official)
        self.assertEqual(self.read()[f.b]['cash'], 1000)
        self.assertEqual(self.check()[2], '已核对')

    def test_cross_day_bill_id_blocks_both_dates_and_deduplicates_alias(self):
        f = self.f
        fee = ['', -300, '技术服务费', '技术服务费', '技术服务费-技术服务费']
        old = str(Clock.now(ledger.TZ).date() - dt.timedelta(days=95))
        for bid in ('service', '导出-bound'):
            with f.ledger:
                f.ledger.execute('delete from bills')
            f.bill(bid, f.c, -300, *fee[2:], sn='')
            if bid.startswith('导出-'):
                with f.ledger:
                    f.ledger.execute('update bills set meta=?', (json.dumps({'platformBillId': 'service'}),))
            for cached, posted in ((f.b, f.c), (f.c, f.b), (old, f.c), (f.b, old)):
                with f.ledger:
                    f.ledger.execute('update bills set day=?', (posted,))
                self.cache(bills={'service': [cached, *fee]})
                days = self.read()
                self.assertEqual(set(self.shop.data['incremental']['billConflictDays']), {cached, posted})
                for d in {cached, posted}.intersection(days):
                    self.assertIsNone(days[d]['fee'])
                    self.assertFalse(days[d]['profitConfirmed'])
                self.assertEqual(sum(r[4] for r in self.shop.tables['cash']['rows'] if r[0]==cached), 0)
            with f.ledger:
                f.ledger.execute('update bills set day=?', (f.b,))
            self.cache(bills={'service': [f.b, *fee]})
            day = self.read()[f.b]
            self.assertEqual((day['fee'], day['profit'], day['profitConfirmed']), (300, -300, True))
            self.cache(bills={'service': [f.b, *fee[:-1], '不同业务描述']})
            self.assertFalse(self.read()[f.b]['profitConfirmed'])
        # An unbound export accounts for exactly one additional posting even
        # when the amount and every other field match an already bound row.
        f.bill('导出-free', f.b, -300, *fee[2:], sn='')
        for ids in (('service', 'next'), ('next', 'service')):
            self.cache(bills={bid: [f.b, *fee] for bid in ids})
            self.assertEqual(self.read()[f.b]['fee'], 600)
        self.cache(bills={bid: [f.b, *fee] for bid in ['service', 'next', 'third']})
        self.assertIsNone(self.read()[f.b]['fee'])


if __name__ == '__main__':
    unittest.main()
