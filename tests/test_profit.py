"""Offline reconciliation and today-snapshot tests against real SQLite tables."""
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import detail_store
import incremental_profit
import profit_store
import today_profit
from profit_calc import TZ


class ProfitTests(unittest.TestCase):
    day = '2024-03-18'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'shop.db'
        override = patch.object(profit_store, 'DB', path)
        override.start()
        self.addCleanup(override.stop)
        db = self.db = detail_store.connect(path)
        self.addCleanup(db.close)
        profit_store.connect().close()
        self.daily()
        detail_store.save_promotion_day(db, 1, dt.date.fromisoformat(self.day), [
            dict(ad_id='123', date=self.day, spend_yuan='1.25')], 'test')
        with db:
            db.executemany('insert into p_loaded values(1,?,?,?,1)', [
                (kind, self.day, self.day) for kind in ('orders','refunds')])
            db.execute("insert into p_ref values(1,'return','a','退款成功',?,125,'退款')",(self.day,))
            db.execute("insert into p_cost(mid,sku,since,cents) values(1,'sku',?,200)",(self.day,))
            db.execute('insert into p_fee values(1,?,50)', (self.day,))
            self.sale('a', self.day, 1000)
        self.now = dt.datetime.now(TZ)
        self.today = self.now.date().isoformat()

    def sale(self, sn, day, income, mid=1, sku='sku'):
        self.db.execute("""insert into p_sale(mid,line,sn,sku,day,qty,income,goods_id,spec)
                           values(?,?,?,?,?,2,?,'1','black')""", (mid,sn,sn,sku,day,income))

    def daily(self, **fields):
        row = dict(stateDate=self.day, payOrdrCnt=1, payOrdrAmt=12,
                   sucRfOrdrAmt1d='1.25', sucRfOrdrCnt1d=1)
        row.update(fields)
        detail_store.save_daily(self.db, 1, [row])

    def result(self):
        return next(r for r in profit_store.data()['reconciliation'] if r['day'] == self.day)

    def zero_other(self):
        # Fee overrides cover only fees. Provide separate evidence for other charges.
        self.cache(sales={},refunds={},bills={'refund':[self.day,'a',-125,'退款','','']})

    def test_manual_fee_does_not_confirm_absent_other_deductions(self):
        data=profit_store.data()
        for row in (data['selected'][self.day],self.result()):
            self.assertIsNone(row['profit'])
            self.assertIsNone(row['other'])
            self.assertEqual(row['balanceBeforeOther'],300)
            self.assertIn('其他经营净扣款',str(row['gaps']))
        self.zero_other()
        self.assertEqual(self.result()['other'],0)
        self.assertEqual(self.result()['profit'],300)
        self.cache()
        self.assertEqual(self.result()['profit'],280)

    def test_settled_profit_cost_versions_and_negative_fee(self):
        self.zero_other()
        self.assertEqual(self.result()['profit'], 300)
        profit_store.save(dict(kind='cost', sku='sku', day='2024-03-19', cost='5.45'))
        self.assertEqual(self.result()['cost'], 400)
        profit_store.save(dict(kind='cost', sku='sku', day=self.day, cost='1.01'))
        profit_store.save(dict(kind='fee', day=self.day, amount='-0.50', revision=0, memo='对账冲回'))
        self.assertEqual(self.result()['profit'], 598)
        profit_store.save(dict(kind='feeUndo', day=self.day, revision=1, memo='撤销冲回'))
        self.assertEqual(self.result()['profit'], 498)

    def test_blank_amount_distinct_from_zero(self):
        self.zero_other()
        with self.db:
            self.db.execute('update p_sale set income=NULL')
        self.assertIsNone(self.result()['profit'])
        self.assertIsNone(self.result()['income'])
        with self.db:
            self.db.execute('update p_sale set income=0')
        self.assertEqual(self.result()['profit'], -700)
        for value in ('', 'NaN', '-1', '0.005', '0.0100000000000000000000000000000000001'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                profit_store.save(dict(kind='cost', day=self.day, sku='sku', cost=value))

    def test_mismatch_is_never_final_profit(self):
        self.zero_other()
        for field, value in [('payOrdrCnt', 2), ('sucRfOrdrCnt1d', 2),
                             ('sucRfOrdrAmt1d', 1.26), ('payOrdrAmt', None)]:
            with self.subTest(field=field):
                self.daily(**{field: value})
                self.assertIsNone(self.result()['profit'])
                self.assertTrue(self.result()['gaps'])
        self.daily()
        with self.db:
            self.db.execute("update p_ref set day=NULL")
        self.assertIsNone(self.result()['profit'])
        data = profit_store.data()
        self.assertEqual((data['pending_refunds'], data['pending_amount']), (1, 125))

    def test_empty_ad_list_requires_explicit_coverage(self):
        self.zero_other()
        with self.db:
            self.db.execute('delete from detail_promotion')
        self.assertIsNone(self.result()['spend'])
        self.assertIsNone(self.result()['profit'])
        detail_store.save_promotion_day(self.db, 1, dt.date.fromisoformat(self.day), [], 'test')
        self.assertEqual(self.result()['spend'], 0)
        self.assertEqual(self.result()['profit'], 425)
        with self.db:
            self.db.execute('drop table detail_coverage')
        self.assertIsNone(self.result()['profit'])

    def test_same_day_snapshots_are_not_settled(self):
        self.zero_other()
        with self.db:
            self.db.execute("update detail_coverage set updated_at='2024-03-18T15:59:59+00:00'")
        self.assertIsNone(self.result()['profit'])
        with self.db:
            self.db.execute("update detail_coverage set updated_at='2024-03-18T16:00:00+00:00'")
        self.assertIsNone(self.result()['profit'])
        with self.db:
            self.db.execute("update detail_coverage set updated_at='2024-03-18T18:59:59+00:00' where kind='daily'")
        self.assertIsNone(self.result()['profit'])
        with self.db:
            self.db.execute("update detail_coverage set updated_at='2024-03-18T19:00:00+00:00' where kind='daily'")
        self.assertEqual(self.result()['profit'], 300)

    def test_each_missing_input_blocks_final_profit(self):
        self.zero_other()
        for sql in ("update p_ref set cents=NULL", "delete from p_loaded where kind='orders'",
                    "delete from p_loaded where kind='refunds'", 'delete from p_fee', 'delete from p_cost',
                    'update p_sale set qty=0', "update p_sale set sku=''",
                    'update detail_promotion set spend_yuan=NULL', "update detail_daily set payload='broken'"):
            with self.subTest(sql=sql):
                self.db.execute('savepoint test_state')
                self.db.execute(sql)
                # Read from this connection in the test transaction, without committing it.
                from profit_calc import reconcile
                data = profit_store.data()
                tables = {'sales':'p_sale','refunds':'p_ref','loaded':'p_loaded',
                          'costs':'p_cost','fees':'p_fee'}
                for key, table in tables.items():
                    data[key] = profit_store.query(self.db, f'select * from {table}')
                data['daily'] = profit_store.query(self.db, 'select state_date day,payload from detail_daily')
                data['promo'] = profit_store.query(self.db, 'select date day,spend_yuan from detail_promotion')
                if sql=='delete from p_fee':
                    # This snapshot was read outside the open transaction. Remove
                    # its cached manual fee as well to simulate no fee evidence.
                    data['incremental']['days'][self.day]['fee']=None
                self.db.execute('rollback to test_state')
                self.db.execute('release test_state')
                self.assertIsNone(reconcile(data)['reconciliation'][0]['profit'])

    def test_other_shop_excluded_and_mixed_identity_rejected(self):
        self.zero_other()
        with self.db:
            self.sale('a', self.day, 999999, mid=2)
            self.db.execute("insert into p_ref values(2,'return','a','退款成功',?,200,'退款')",(self.day,))
        self.assertEqual(self.result()['profit'], 300)
        with self.db:
            self.db.execute('create table sync_snapshot(mall_id integer)')
            self.db.execute('insert into sync_snapshot values(2)')
        with self.assertRaises(ValueError):
            profit_store.data()
        with self.assertRaises(ValueError):
            profit_store.save(dict(kind='fee', day=self.day, amount=0))

    def seed_today(self, items, spend=100):
        with self.db:
            self.db.execute('''create table today_snapshot(mid,day,stamp,spend,items,
                               primary key(mid,day))''')
            self.db.execute('insert into today_snapshot values(1,?,?,?,?)',
                            (self.today, int(self.now.timestamp()), spend, json.dumps(items)))
            self.db.execute('insert into p_fee values(1,?,50)', (self.today,))

    def test_today_merges_official_and_estimated_without_double_counting(self):
        estimated = dict(goods='1', spec='black', qty=1, amount=500, extra=False)
        self.seed_today([dict(estimated, sn=sn) for sn in ('a','today','estimated')])
        with self.db:
            self.sale('today', self.today, 800)
            self.sale('official-only', self.today, 1200)
            self.sale('today', self.today, 7000, mid=2)
        result = today_profit.snapshot()
        self.assertEqual((result['orders'], result['exact']), (3, 2))
        self.assertEqual(result['income'], 2500)
        self.assertEqual(result['cost'], 1000)
        self.assertEqual(result['before'],2400)
        self.assertIsNone(result['other'])
        self.assertIsNone(result['profit'])
        self.assertIn('退券',str(result['gaps']))

    def test_future_quick_snapshot_is_not_an_estimate(self):
        self.seed_today([])
        with self.db:
            self.db.execute('update today_snapshot set stamp=stamp+3600')
        with self.assertRaisesRegex(ValueError,'快照'):
            today_profit.snapshot()

    def test_today_price_adjustment_does_not_multiply_currency_units(self):
        self.seed_today([])
        with self.db:
            self.sale('special',self.today,630,sku='special')
            self.db.execute("update p_sale set goods='补收差价专用商品',qty=income where sn='special'")
        snapshot=today_profit.snapshot()
        self.assertEqual(snapshot['income'],630)
        self.assertIsNone(snapshot['cost'])
        self.assertIn('补差价',str(snapshot['gaps']))
        self.assertNotIn('630 件',str(snapshot['gaps']))

    def test_today_and_incremental_keep_once_cost_visible_after_anchor_exemption(self):
        import cost_book as cb
        from profit_calc import SUPPLEMENT_COST_GAP
        self.seed_today([])
        with self.db:
            cb.schema(self.db)
            for sn in ('first','second'):
                self.sale(sn,self.today,630,sku='special')
            self.db.execute("update p_sale set goods='补收差价专用商品',qty=income where sku='special'")
            cb.persist(self.db,1,[
                [['special',self.today],None,dict(unit=0,fixed=0,charge='once',anchor='first',total=300)],
                [['first'],None,dict(sku='special',qty=630,day=self.today,total=300,charge='once')]],
                'set','test',{})
        cache=self.cache(self.today,sales={},refunds={},bills={})
        for waived in (False,True):
            care={'exempt':{'first':[self.today,630,630]} if waived else {}}
            with patch.object(today_profit,'financials',return_value={'days':{},'care':care}):
                fallback=today_profit.snapshot()
            current=incremental_profit.summarize(dict(cache,care=care),self.db)[self.today]
            for result in (fallback,current):
                self.assertEqual(result['cost'],None if waived else 300)
                self.assertEqual(SUPPLEMENT_COST_GAP in result['gaps'],waived)
                if waived:self.assertIsNone(result['profit'])

    def test_snapshot_honours_original_day_pending_cost_and_covered_deductions(self):
        self.seed_today([])
        with self.db:self.sale('pending',self.today,1000)
        with patch.object(today_profit,'financials',return_value={
                'days':{},'care':{'pendingCostOrders':['pending']}}):
            snapshot=today_profit.snapshot()
        self.assertIsNone(snapshot['cost'])
        self.assertIsNone(snapshot['profit'])
        self.assertIn('履约',str(snapshot['gaps']))
        self.cache(self.today,sales={},refunds={},ads={self.today:100},ad_days=[self.today],
                   bills={'penalty':[self.today,'pending',-17,'扣款','其他扣款','延迟发货']})
        confirmed=today_profit.snapshot()
        self.assertTrue(confirmed['incremental'])
        self.assertEqual((confirmed['other'],confirmed['profit']),(17,433))

    def test_today_unresolved_refunds_and_amounts(self):
        self.assertNotIn('time', today_profit.snapshot())
        self.seed_today([], spend=None)
        self.assertIsNone(today_profit.snapshot()['profit'])
        with self.db:
            self.db.execute('update today_snapshot set spend=0')
            self.db.execute('update p_ref set cents=NULL,day=?', (self.today,))
        self.assertIsNone(today_profit.snapshot()['refund'])
        with self.db:
            self.db.execute('update p_ref set cents=125,day=NULL')
        result = today_profit.snapshot()
        self.assertIsNone(result['profit'])
        self.assertEqual(result['pending_refunds'], 1)

    def test_today_ambiguous_sku_is_not_inferred(self):
        self.seed_today([dict(sn='today',goods='1',spec='black',qty=1,amount=450,extra=False)])
        with self.db:
            self.sale('different-sku', self.day, 300, sku='other')
        result = today_profit.snapshot()
        self.assertEqual(result['unmatched'], 1)
        self.assertIsNone(result['cost'])
        self.assertIsNone(result['profit'])

    def cache(self, day=None, **overrides):
        date = day or self.day
        data = dict(mid=1, since=date, through=date, stamp=self.now.isoformat(), ads={},
                    order_days=[date], refund_days=[date], bill_days=[date],
                    sales={'a':[date, 900, '1', 'black', 2]},
                    refunds={'return':[date, date, 'a', 125, '退款成功']},
                    bills={'pay':[date, 'a', 1000, '交易收入', '', ''],
                           'fee':[date, 'a', -35, '扣款', '技术服务费', ''],
                           'deduct':[date, 'a', -20, '扣款', '其他扣款', '延迟发货'],
                           'refund':[date, 'a', -125, '退款', '', '']})
        data.update(overrides)
        incremental_profit.save_cache(profit_store.DB.parent, data)
        return data

    def test_old_order_and_voucher_do_not_inflate_receipt_day_sales(self):
        paid='2024-03-19'
        self.cache(paid,sales={},refunds={},bills={
            'settlement':[paid,'a',940,'交易收入','',''],
            'coupon':[paid,'a',60,'优惠券结算','优惠券补贴',''],
            'fee':[paid,'a',-6,'扣款','技术服务费','']})
        row=profit_store.data()['incremental']['days'][paid]
        self.assertEqual((row['orders'],row['income'],row['cash'],row['fee']),(0,0,1000,6))
        self.assertEqual(row['receipt_coupon'],60)
        self.assertEqual(row['receipt_origins'],[dict(day=self.day,orders=1,amount=1000)])
        self.cache(paid,sales={},refunds={},bill_days=[])
        row=profit_store.data()['incremental']['days'][paid]
        self.assertIsNone(row['cash'])
        self.assertFalse(row['receipt_origins'])

    def test_historical_source_priority_and_bill_fee(self):
        self.cache()
        data = profit_store.data()
        day = data['selected'][self.day]
        self.assertFalse(day['estimated'])
        self.assertEqual((day['fee_source'],day['fee'],day['other'],day['profit']),
                         ('manual',50,20,280))
        self.assertEqual(len(data['refunds']), 1)
        with self.db:
            self.db.execute('delete from p_fee')
        day = profit_store.data()['selected'][self.day]
        self.assertEqual((day['fee_source'],day['fee'],day['other'],day['profit']),
                         ('bill',35,20,295))
        with self.db:
            self.db.execute("delete from p_loaded where kind='orders'")
        day = profit_store.data()['selected'][self.day]
        self.assertTrue(day['estimated'])
        self.assertEqual((day['matched'],day['exact'],day['income'],day['profit']), (1,1,1000,295))

    def test_missing_cost_or_payment_cannot_be_zero_in_incremental_mode(self):
        self.cache()
        with self.db:
            self.db.execute('delete from p_cost')
        day = profit_store.data()['selected'][self.day]
        self.assertTrue(day['omit'])
        self.assertFalse(day['estimated'])
        self.assertEqual(day['before_cost'], 680)
        self.assertIsNone(day['cost'])
        self.assertIsNone(day['profit'])
        with self.db:
            self.db.execute('update p_sale set income=NULL')
        day = profit_store.data()['selected'][self.day]
        self.assertIsNone(day['income'])
        self.assertIsNone(day['profit'])

    def test_incremental_mismatch_shows_exact_refund_gap(self):
        # A full export and an incremental response may omit the same refund.
        self.cache()
        self.daily(sucRfOrdrAmt1d=4.25)
        day = profit_store.data()['selected'][self.day]
        self.assertIn('退款日报与明细相差 ¥3.00', day['gaps'])
        self.assertIsNone(day['profit'])
        with self.db:
            self.db.execute('delete from detail_daily')
        self.daily(sucRfOrdrAmt1d=None)
        day = profit_store.data()['selected'][self.day]
        self.assertIn('退款日报待核', day['gaps'])
        self.assertIsNone(day['profit'])

    def test_service_consumption_requires_review_and_counts_once(self):
        for purpose,amount in ((None,None),('business',2000),('transfer',0)):
            self.cache(bills={'id':[self.day,'',-2000,'服务消费','服务消费','交易付款']},
                       service_decisions={'id':purpose})
            row=profit_store.data()['incremental']['days'][self.day]
            self.assertEqual(row['other'],amount)
            self.assertEqual(row['unclassified'],purpose is None)

    def test_manual_fee_does_not_hide_incomplete_or_unclassified_bills(self):
        self.cache(bill_days=[])
        day = profit_store.data()['selected'][self.day]
        self.assertIsNone(day['profit'])
        self.assertIn('资金流水待补采', day['gaps'])
        self.cache(bills={'unknown':[self.day,'', 123, '其他', '', '']})
        day = profit_store.data()['selected'][self.day]
        self.assertIsNone(day['profit'])
        self.assertIn('资金流水有待分类项目', day['gaps'])

    def test_missing_cache_row_does_not_erase_official_refund(self):
        self.cache(refunds={})
        day = profit_store.data()['incremental']['days'][self.day]
        self.assertEqual((day['refund'], day['refunds'], day['profit']), (125,1,280))
        self.cache(refunds={'return':[self.day, self.day, 'a', 100, '退款成功']})
        self.assertIsNone(profit_store.data()['selected'][self.day]['profit'])

    def test_incremental_today_zero_requires_explicit_coverage(self):
        empty = dict(sales={}, bills={}, refunds={}, ads={self.today: 0}, ad_days=[self.today])
        self.cache(self.today, **empty)
        result = today_profit.snapshot()
        self.assertTrue(result['incremental'])
        self.assertEqual(result['profit'], 0)
        self.assertEqual(result['profit'], profit_store.data()['selected'][self.today]['profit'])
        for key in ('order_days','refund_days','ad_days','bill_days'):
            with self.subTest(key=key):
                self.cache(self.today, **{**empty, key:[]})
                self.assertIsNone(today_profit.snapshot()['profit'])

    def test_legacy_cache_and_shop_identity(self):
        data = self.cache()
        for name in ('order_days','refund_days','bill_days'):
            del data[name]
        incremental_profit.save_cache(profit_store.DB.parent, data)
        self.assertEqual(profit_store.data()['incremental']['days'][self.day]['profit'], 280)
        self.cache(mid=2)
        with self.assertRaises(ValueError):
            profit_store.data()

    def test_incremental_cannot_use_stale_daily_when_refresh_is_partial(self):
        self.cache()
        self.daily(sucRfOrdrAmt1d=None)
        # The last good daily report remains stored. Its coverage is no longer complete.
        day = profit_store.data()['selected'][self.day]
        self.assertIsNone(day['profit'])
        self.assertIn('交易日报待补采', day['gaps'])

    def test_today_spend_freshness_and_failed_refresh(self):
        # Use an actual sequence of earlier/later observations within one
        # Beijing day, independent of the wall clock at the time of testing.
        self.now=self.now.replace(hour=12,minute=0,second=0,microsecond=0)
        self.enterContext(patch.object(detail_store,'now',return_value=self.now.isoformat()))
        detail_store.save_promotion_day(self.db, 1, self.now.date(), [
            dict(ad_id='123', date=self.today, spend_yuan='2.00')], 'test')
        data = dict(sales={}, bills={}, refunds={}, ads={self.today: 125}, ad_days=[self.today])
        old = (self.now - dt.timedelta(minutes=10)).isoformat()
        new = (self.now + dt.timedelta(minutes=10)).isoformat()
        self.cache(self.today, stamp=old, **data)
        observed=self.now+dt.timedelta(minutes=11)
        class Clock(dt.datetime):
            @classmethod
            def now(cls,tz=None):return observed.astimezone(tz)
        self.enterContext(patch.object(dt,'datetime',Clock))
        self.assertEqual(today_profit.snapshot()['spend'], 200)
        self.cache(self.today, stamp=new, **data)
        self.assertEqual(today_profit.snapshot()['spend'], 125)
        self.cache(self.today, stamp=new, ad_failed=[self.today], **data)
        self.assertIsNone(today_profit.snapshot()['spend'])
        self.assertIsNone(today_profit.snapshot()['profit'])

    def test_invalid_live_time_cannot_seal_a_historical_day(self):
        self.cache()
        self.assertEqual(profit_store.data()['selected'][self.day]['profit'],280)
        for stamp in ('2099-02-01T12:10:00+08:00','2024-03-19T12:00:00','invalid'):
            with self.subTest(stamp=stamp):
                self.cache(stamp=stamp)
                data=profit_store.data()
                self.assertIsNone(data['selected'][self.day]['profit'])
                self.assertFalse(data['incremental']['days'][self.day]['bill_ready'])
                self.assertFalse(data['incremental']['stamp'])
                self.assertIn('采集时间',data['incremental']['error'])

    def test_pending_order_in_export_counted_once_in_estimated_details(self):
        self.cache()
        with self.db:
            self.db.execute('update p_sale set day=NULL')
        data = profit_store.data()
        self.assertEqual(len(data['sales']), 1)
        self.assertEqual(data['sales'][0]['status'], '成交估算')
        self.assertTrue(data['selected'][self.day]['estimated'])

    def coupon_case(self):
        self.daily(sucRfOrdrAmt1d='23.23')
        with self.db:
            self.db.execute("update p_ref set cents=2623")
        return self.cache(refunds={'return':[self.day, self.day, 'a', 2623, '退款成功']},
                          bills={'principal':[self.day,'a',-2323,'退款','退款',''],
                                 'coupon':[self.day,'a',-300,'优惠券结算','退款退优惠券','']})

    def test_principal_already_net_and_transfer_not_spend(self):
        cache=self.coupon_case()
        with self.db:
            self.db.execute("update p_ref set cents=2323")
        cache['refunds']['return'][3]=2323
        cache['bills']['topup']=[self.day,'',-10000,'转账','转账支出','转账-广告账户']
        incremental_profit.save_cache(profit_store.DB.parent,cache)
        for d in [profit_store.data()['selected'][self.day],profit_store.data()['incremental']['days'][self.day]]:
            self.assertEqual((d['refund'],d['other'],d['profit']),(2323,300,1000-400-2623-125-50))

    def test_coupon_return_is_charged_once_in_both_views(self):
        cache = self.coupon_case()
        self.assertEqual(incremental_profit.refund_coupon_offsets(cache,self.db), {self.day:300})
        data = profit_store.data()
        for row in (data['selected'][self.day], data['incremental']['days'][self.day]):
            self.assertEqual((row['refund'], row['other'], row['refund_coupon']), (2323,300,300))
            self.assertEqual(row['profit'], 1000 - 400 - 2623 - 125 - 50)
        self.assertFalse(data['selected'][self.day]['estimated'])
        self.assertEqual(data['refunds'][0]['cents'], 2623)
        self.assertEqual(self.db.execute('select cents from p_ref').fetchone()[0], 2623)

    def test_foreign_legacy_daily_cannot_confirm_coupon_or_incremental_profit(self):
        cache = self.coupon_case()
        original = json.loads(self.db.execute('select payload from detail_daily').fetchone()[0])
        cache['trade_proof'] = {self.day: dict(complete=True, payload=original)}
        with self.db:
            self.db.execute('update detail_daily set payload=?',
                            (json.dumps(dict(original, mallId=1, 店铺ID=2)),))
        self.assertEqual(incremental_profit.refund_coupon_offsets(cache, self.db), {})
        day = incremental_profit.summarize(cache, self.db)[self.day]
        self.assertIn('交易日报待补采', day['gaps'])
        self.assertIsNone(day['profit'])

    def test_coupon_must_be_unique_same_order_same_day_and_match_daily(self):
        for case in ('order', 'day', 'duplicate', 'amount', 'daily', 'coverage', 'missing'):
            with self.subTest(case=case):
                cache = self.coupon_case()
                bills = cache['bills']
                if case == 'order':
                    bills['coupon'][1] = 'another'
                elif case == 'day':
                    cache['since'] = bills['coupon'][0] = '2024-03-17'
                elif case == 'duplicate':
                    bills['second'] = list(bills['coupon'])
                elif case == 'amount':
                    bills['coupon'][2] = -301
                elif case == 'daily':
                    self.daily(sucRfOrdrAmt1d='23.24')
                elif case == 'coverage':
                    cache['bill_days'] = []
                elif case == 'missing':
                    self.daily(sucRfOrdrAmt1d=None)
                incremental_profit.save_cache(profit_store.DB.parent, cache)
                self.assertEqual(incremental_profit.refund_coupon_offsets(cache,self.db), {})
                self.assertIsNone(profit_store.data()['selected'][self.day]['profit'])


if __name__ == '__main__':
    unittest.main()
