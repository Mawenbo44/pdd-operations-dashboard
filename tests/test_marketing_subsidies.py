"""Closed-day coverage, source separation and drilldowns for synthetic shop data."""

import sys
import unittest
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
from business_ledger import category
from cash_review import subsidies
from marketing_subsidies import build, flow_kind


A, B, C = '2026-04-01', '2026-04-02', '2026-04-03'


def day(date, orders=0, income=0):
    return dict(day=date, available=dict(orders=True, bills=True, dealEvidence=True),
                detailOrders=orders, income=income, profit=12)


def order(date=A, sn='o'):
    return [date, sn, 'product', 'sku', 1, 1000, 930, 70, 1000, '已发货', '待回款核对']


def cash(date, bid, amount, kind='优惠券结算', detail='优惠券补贴', text='', sn='o'):
    return [date, '12:34:56', sn, category(kind, detail, text), amount, kind, detail,
            text, bid, '可关联', None]


def case(date, ref, sn='o', status='退款成功'):
    return [date, ref, sn, None, 1, 100, 100, 30, None, '退款', status]


class MarketingSubsidies(unittest.TestCase):
    def setUp(self):
        self.days = [day(A), day(B), day(C)]
        self.tables = {key: dict(rows=[]) for key in ('orders', 'returns', 'cash', 'receipts')}

    def report(self):
        before = deepcopy((self.days, self.tables))
        result = build(self.days, self.tables)
        self.assertEqual((self.days, self.tables), before)
        for table in result.values():
            self.assertTrue(all(len(row) == len(table['fields']) for row in table['rows']))
        self.assertEqual(result['marketing']['fields'], (
            '日期 订单平台优惠¥ 优惠券入账¥ 退款退券¥ 券净额¥ 平台补贴汇入¥ 平台补贴退回¥ '
            '平台补贴净额¥ 订单核验 资金核验'
        ).split())
        self.assertEqual(result['marketingflows']['fields'], (
            '入账日 时间 订单号 统计项目 金额¥ 原始类型 业务项目 业务描述 对账编号 核验 成交日 同单成功售后编号'
        ).split())
        self.coverage = result['marketing']['coverage']
        self.flows = result['marketingflows']['rows']
        return result['marketing']['rows']

    def test_sales_and_postings_on_different_dates_never_share_a_total(self):
        self.days[0] = day(A, 1, 1000)
        self.tables['orders']['rows'] = [order(), [None, 'unpaid', *order()[2:9], '待付款', None]]
        self.tables['subsidies'] = subsidies(self.tables['orders']['rows'], [])
        self.tables['cash']['rows'] = [
            cash(B, 'c1', 35, text='交易收入-优惠券结算'), cash(B, 'c2', 35),
            cash(C, 'c3', -30, detail='退款退优惠券', text='交易退款-优惠券结算'),
            cash(B, 'p1', 110, '其他', '其他收入', '平台补贴-补贴汇入', None),
            cash(C, 'p2', -40, '其他', '其他支出', '平台补贴-补贴退回'),
        ]
        self.tables['returns']['rows'] = [
            case(B, 'r2'), case(A, 'r1'), case(A, 'r1'), case(A, 'r3', status='待处理'),
            case(A, 'r4', sn='another'), case('2026-03-30', 'r5'),
        ]
        a, b, c = self.report()
        self.assertEqual(a[1:8], [70, 0, 0, 0, 0, 0, 0])
        self.assertEqual(b[1:8], [0, 70, 0, 70, 110, 0, 110])
        self.assertEqual(c[1:8], [0, 0, 30, -30, 0, 40, -40])
        self.assertTrue(all(all(v.values()) for v in self.coverage.values()))
        self.assertEqual(len(self.flows), 5)
        by_id = {r[8]: r for r in self.flows}
        self.assertEqual(by_id['c1'][3:5], ['优惠券入账', 35])
        self.assertEqual(by_id['c3'][3:5], ['退款退券', -30])
        self.assertEqual(by_id['p1'][3:5], ['平台补贴汇入', 110])
        self.assertEqual(by_id['p2'][3:5], ['平台补贴退回', -40])
        self.assertEqual(by_id['p1'][10:], [None, None])
        self.assertEqual(by_id['c3'][10:], [A, 'r1 / r2'])
        self.assertEqual(by_id['p2'][10:], [A, 'r1 / r2'])

    def test_before_window_deal_is_only_a_link_and_does_not_create_an_order(self):
        self.tables['cash']['rows'] = [cash(A, 'id', 77)]
        self.tables['receipts']['rows'] = [[A, 'o', '2026-03-01', '优惠券补贴', 77, 'id']]
        self.assertEqual(self.report()[0][1:5], [0, 77, 0, 77])
        self.assertEqual(self.flows[0][10], '2026-03-01')
        self.tables['receipts']['rows'].append([A, 'o', '2026-03-02', '订单回款', 10, 'other'])
        self.report()
        self.assertIsNone(self.flows[0][10])

    def test_excludes_fees_freight_appeals_and_payment_principal(self):
        entries = [
            cash(A, '1', -90, '扣款', '营销服务费', '营销服务费-活动推广'),
            cash(A, '2', -30, '扣款', '其他', '平台补贴-运费补贴与服务费'),
            cash(A, '3', 40, '其他', '其他收入', '其他收入-申诉补回'),
            cash(A, '4', -10, '退款', '退款', '售后费用-运费补偿'),
            cash(A, '5', 88, '交易收入', '交易收入', '交易收入-货款'),
            cash(A, '6', -90, '退款', '退款', '退款-货款'),
            cash(A, '7', 15, '其他', '其他', '活动补贴-运费补贴'),
            cash(A, '8', -42, '扣款', '营销服务费', '营销补贴活动'),
            cash(A, '9', 15, '其他', '其他', '现金补贴-技术服务费返还'),
        ]
        self.assertFalse(any(flow_kind(row) for row in entries))
        self.tables['cash']['rows'] = entries
        self.assertEqual(self.report()[0][1:8], [0] * 7)
        self.assertFalse(self.flows)

    def test_marketing_cash_hints_are_reviewable_without_claiming_activity_or_order(self):
        self.tables['orders']['rows'] = [order()]
        self.days[0] = day(A, 1, 1000)
        self.tables['returns']['rows'] = [case(B, 'refund')]
        self.tables['cash']['rows'] = [
            cash(A, 'p', 70, '其他', '其他收入', '平台补贴-补贴汇入', None),
            cash(B, 'm', 70, '其他', '其他', '营销补贴-补贴汇入', ''),
            cash(B, 'a', 70, '其他', '其他收入', '其他收入-活动补贴', '-'),
            cash(B, 'b', -70, '其他', '其他支出', '现金补贴退回', None),
            cash(C, 'c', 70, '其他', '报名补贴', '奖励到账'),
            cash(C, 'd', 70, '其他', '其他', '平台补贴-补贴汇入'),
        ]
        a, b, c = self.report()
        self.assertEqual(a[5:8], [70, 0, 70])
        self.assertIn('未确认具体活动', self.flows[0][9])
        self.assertEqual(b[2:8], [0, 0, 0, None, None, None])
        self.assertEqual(c[5:8], [None] * 3)
        self.assertEqual(len(self.flows), 6)
        for row in self.flows[:4]:
            self.assertIsNone(row[2])
            self.assertEqual(row[10:], [None, None])
        for row in self.flows[1:5]:
            self.assertEqual(row[3], '平台补贴待核')
            self.assertIn('结算凭据', row[9])
        self.assertEqual(self.flows[4][10:], [A, 'refund'])
        self.assertEqual(self.flows[5][3], '平台补贴汇入')
        self.assertEqual(self.coverage[C], dict(orders=True, coupon=True, platform=False, ledger=True, bills=False))

    def test_unconfirmed_direction_or_label_never_becomes_a_reversal(self):
        entries = [
            cash(A, 'id1', -30, '其他', '其他', '平台补贴-补贴汇入'),
            cash(A, 'id2', 30, '其他', '其他', '平台补贴-补贴退回'),
            cash(A, 'id3', -30, '其他', '其他', '平台补贴-待核'),
            cash(A, 'id4', 31, '其他', '其他支出', '平台补贴-补贴汇入'),
            cash(B, 'id5', -30),
            cash(B, 'id6', 30, detail='退款退优惠券'),
            cash(B, 'id7', 30, detail='其他'),
            cash(B, 'id8', 30, text='交易退款-优惠券结算'),
            cash(B, 'id9', True), cash(B, 'id10', '10'), cash(B, 'id11', 0),
        ]
        self.assertFalse(any(flow_kind(row) for row in entries))
        self.tables['cash']['rows'] = entries + [
            cash(A, 'a', 15), cash(B, 'b', 25, '其他', '其他', '平台补贴-补贴汇入'),
        ]
        a, b, _ = self.report()
        self.assertEqual(a[2:8], [15, 0, 15, None, None, None])
        self.assertEqual(b[2:8], [None, None, None, 25, 0, 25])
        self.assertEqual(self.coverage[A], dict(orders=True, coupon=True, platform=False, ledger=True, bills=False))
        self.assertEqual(self.coverage[B], dict(orders=True, coupon=False, platform=True, ledger=True, bills=False))
        self.assertTrue(all('待核' in r[3] for r in self.flows if r[8].startswith('id')))
        self.assertTrue(all(r[4] is None or type(r[4]) is int for r in self.flows))

    def test_duplicate_or_missing_posting_id_cannot_support_a_daily_total(self):
        self.tables['cash']['rows'] = [
            cash(A, 'same', 100), cash(B, 'same', -80, detail='退款退优惠券'),
            cash(C, None, 40), cash(C, 'z', 5), cash(C, 'z', 5),
        ]
        for row in self.report():
            self.assertEqual(row[2:5], [None] * 3)
            self.assertEqual(row[9], '优惠券待核')
        self.assertTrue(all('编号' in row[9] for row in self.flows))

    def test_placeholder_references_never_link_an_order_or_sell_a_partial_row(self):
        self.tables['cash']['rows'] = [
            cash(A, 100, 105, sn='--'), cash(B, '-', 10), cash(C, 'bill', 10)[:8],
        ]
        self.tables['returns']['rows'] = [case(A, 'ref', sn='--')]
        self.tables['receipts']['rows'] = [[A, '--', A, '优惠券补贴', 105, '100']]
        a, b, c = self.report()
        self.assertEqual(a[2], 105)
        self.assertIsNone(self.flows[0][2])
        self.assertEqual(self.flows[0][8], '100')
        self.assertEqual(self.flows[0][10:], [None, None])
        self.assertIsNone(b[2])
        self.assertIsNone(c[2])

    def test_missing_order_or_cash_rows_cannot_confirm_a_zero(self):
        self.tables['subsidies'] = subsidies([order()], [])
        self.tables['cash'] = {}
        a, b, _ = self.report()
        self.assertEqual(a[1:8], [None] * 7)
        self.assertEqual(b[1], 0)
        self.tables['orders'] = {}
        self.assertIsNone(self.report()[1][1])

    def test_blank_is_distinct_from_zero_and_intraday_evidence_remains_visible(self):
        self.days[0]['available']['bills'] = False
        self.days[1]['billBasis'] = '当日未结'
        self.days[2]['available'] = dict(bills=True)
        self.tables['cash']['rows'] = [cash(A, 'x', 15), cash(B, 'y', 15)]
        a, b, c = self.report()
        self.assertEqual(a[1:8], [0] + [None] * 6)
        self.assertEqual(b[2:8], [None] * 6)
        self.assertEqual(c[1:8], [None] + [0] * 6)
        self.assertEqual(self.coverage[A], dict(orders=True, coupon=False, platform=False, ledger=False, bills=False))
        self.assertEqual(self.coverage[C], dict(orders=False, coupon=True, platform=True, ledger=True, bills=True))
        self.assertEqual([r[9] for r in self.flows], ['资金待补采', '当日未结'])
        self.days[1].pop('billBasis')
        self.tables['cash']['rows'][1][9] = '当日增量，待结账'
        self.assertEqual(self.report()[1][9], '当日未结')
        self.days[1]['gaps'] = ['今日增量与资金流水不一致']
        self.assertEqual(self.report()[1][9], '增量与流水待核')
        self.tables = {}
        self.assertEqual(self.report()[0][1:8], [None] * 7)

    def test_partial_tables_include_transfers_in_posting_count_but_not_in_cash(self):
        self.tables['cash']['rows'] = [cash(A, 'x', 15)]
        self.tables['daily'] = dict(rows=[[A, None, 0, 0, 2], [B, None, 0, 0, 0]])
        a, b, c = self.report()
        self.assertEqual(a[9], '资金笔数待核')
        self.assertEqual(a[2:8], [None] * 6)
        self.assertEqual(b[2:8], [0] * 6)
        self.assertEqual(c[2:8], [None] * 6)
        self.tables['moves'] = dict(rows=[[A, None, '转账', -100, '', 'other']])
        self.assertEqual(self.report()[0][2:5], [15, 0, 15])
        self.tables['moves']['rows'][0][5] = 'x'
        self.assertEqual(self.report()[0][2:5], [None] * 3)

    def test_independent_daily_controls_reject_an_incomplete_subtotal(self):
        self.days[0].update(coupon=15, cashRefundCoupon=40, subsidy=50)
        self.tables['cash']['rows'] = [
            cash(A, 'one', 15), cash(A, 'two', 50, '其他', '其他', '平台补贴-补贴汇入'),
        ]
        self.assertEqual(self.report()[0][2:8], [None, None, None, 50, 0, 50])
        self.tables['cash']['rows'].append(cash(A, 'three', -40, detail='退款退优惠券'))
        self.assertEqual(self.report()[0][2:8], [15, 40, -25, 50, 0, 50])
        self.days[0]['subsidy'] += 1
        self.assertEqual(self.report()[0][2:8], [15, 40, -25, None, None, None])

    def test_incomplete_order_evidence_never_replaced_by_cash(self):
        self.days[0] = day(A, 1, 1000)
        self.tables['cash']['rows'] = [cash(A, 'x', 70)]
        self.tables['subsidies'] = subsidies([order()], [])
        for orders in ([], [order(), order()], [order(), order(B)], [order()[:7] + [None, *order()[8:]]]):
            self.tables['orders']['rows'] = orders
            self.assertEqual(self.report()[0][1:5], [None, 70, 0, 70])
        self.tables['orders']['rows'] = [order()]
        for key, value in (('incomeEstimated', True), ('income', 999), ('detailOrders', 2)):
            self.days[0] = day(A, 1, 1000)
            self.days[0][key] = value
            self.assertIsNone(self.report()[0][1])
        self.days[0] = day(A, 1, 1000)
        self.days[0]['available']['dealConflict'] = True
        self.assertIsNone(self.report()[0][1])
        self.days[0]['available']['dealConflict'] = False
        self.tables['subsidies']['rows'][0][3] += 1
        self.assertIsNone(self.report()[0][1])
