"""A balanced day or even a balanced order total must not hide a discrepancy."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import marketing_subsidies
import order_checks


A, B, C, TODAY = ('2026-01-0' + str(i) for i in range(1, 5))


class OrderChecks(unittest.TestCase):
    def setUp(self):
        self.orders, self.claims, self.cash, self.vouchers = [], [], [], []
        self.days = [dict(day=day, available=dict(orders=True, refunds=True, bills=True))
                     for day in (A, B, C, TODAY)]
        self.days[-1].update(billBasis='当日未结')

    def sale(self, sn='a', day=A, buyer=900, promo=100, status='已收货'):
        self.orders.append([day, sn, 'g', 'sku', 1, 1000, buyer, promo, buyer + promo, status, '一致'])

    def pay(self, sn='a', day=B, cash=900, coupon=100):
        if cash:
            self.cash.append([day, '', sn, '订单回款', cash, '交易收入', '交易收入', '', sn+'-paid'])
        if coupon:
            self.cash.append([day, '', sn, '优惠券补贴', coupon, '优惠券结算', '优惠券补贴',
                              '交易收入-优惠券结算', sn+'-voucher'])

    def claim(self, ref='r', sn='a', amount=900, voucher=0, *, debit=900, returned=0, day=B):
        self.claims.append([day, ref, sn, 'sku', 1, amount, debit, returned, None, '退款', '退款成功',
                            '', 1, None, '', day, day, voucher])

    def settle(self, ref='r', sn='a', amount=-900, day=C):
        self.cash.append([day, '', sn, '订单退款', amount, '退款', '退款', '交易退款-订单退款', ref])

    def coupon(self, amount=-100):
        self.cash.append([C, '', 'a', '退款退券', amount, '优惠券结算', '退款退优惠券',
                          '交易退款-优惠券结算', 'v'])

    def subsidy(self, sn='a', day=C):
        self.cash.append([day, '', sn, '平台补贴汇入', 100, '其他', '其他收入', '平台补贴-补贴汇入', 's'])

    def read(self, conflicts=(), prior=None):
        for day in self.days:
            sold = [r for r in self.orders if r[0] == day['day']]
            day.update(detailOrders=len(sold), income=sum(r[8] for r in sold))
        tables = dict(orders=dict(rows=self.orders), returns=dict(rows=self.claims),
                      cash=dict(rows=self.cash), ordercoupons=dict(rows=self.vouchers))
        tables['pending']=dict(rows=getattr(self,'pending',[]))
        if hasattr(self, 'audit'):
            tables['daily'] = dict(rows=self.audit)
        tables.update(marketing_subsidies.build(self.days, tables))
        before = copy.deepcopy(tables)
        table = order_checks.build(self.days, tables, today=TODAY, conflicts=conflicts,prior=prior)
        self.assertEqual(tables, before)
        rows = table['rows']
        self.assertEqual(len(rows), len({r[1] for r in rows}))
        return {r[1]: dict(zip(table['fields'], r, strict=True)) for r in rows}

    def test_empty_last_daily_does_not_invalidate_other_orders_or_clear_new_claims(self):
        self.days[2]['available']['refunds']=False
        self.days[2]['refundReportPending']=True
        self.sale()
        self.pay(day=C)
        self.sale('b')
        self.pay('b')
        self.claim(sn='b',day=C)
        self.settle(sn='b')
        rows=self.read()
        self.assertEqual(rows['a']['核验状态'],'已核对')
        self.assertIn('资金核至 '+C,rows['a']['核对建议'])
        self.assertIn('退款核至 '+B,rows['a']['核对建议'])
        self.assertEqual(rows['b']['核验状态'],'待发布')
        self.assertIn('昨日退款日报待发布',rows['b']['差异原因'])
        self.days[2]['available']['bills']=False
        self.assertEqual(self.read()['a']['核验状态'],'待核')
        self.days[2]['available']['bills']=True
        self.days[1]['available']['refunds']=False
        self.assertEqual(self.read()['a']['核验状态'],'待核')
        self.days[1]['available']['refunds']=True
        self.days[2]['refundReportPending']=False
        self.assertEqual(self.read()['a']['核验状态'],'待核')
        self.days[2]['available']['refunds']=True
        self.assertEqual(self.read()['b']['核验状态'],'已核对')

    def test_prior_order_does_not_create_a_sale_or_excuse_posting_mismatch(self):
        self.pay()
        prior={'a':['2025-12-28','a',None,None,None,None,900,100,1000,'已收货','跨期回款']}
        row=self.read(prior=prior)['a']
        self.assertEqual((row['核对日'],row['成交日'],row['核验状态']),(B,'2025-12-28','已核对'))
        self.assertIn('跨期回款',row['核对建议'])
        self.assertEqual(self.read({'a'},prior)['a']['核验状态'],'待核')
        self.cash[0][4]-=1
        self.cash[1][4]+=1
        self.assertEqual(self.read(prior=prior)['a']['核验状态'],'有差异')
        self.sale(buyer=899,promo=101)
        self.assertEqual(self.read(prior=prior)['a']['成交日'],A)

    def test_prior_expense_with_a_matching_open_pair_waits_for_close(self):
        from open_settlement import NOTE
        self.sale(status='已发货，退款成功')
        self.orders[0][10]=NOTE
        self.claim(amount=90,debit=None,returned=None)
        self.claims[0][14]=NOTE
        self.pay(day=TODAY)
        self.settle(amount=-90,day=TODAY)
        self.pending=[[A,'a',1000,1000,None,'已发货，退款成功','已收货，退款成功',None,'一致',90,910,NOTE]]
        row=self.read()['a']
        self.assertEqual(row['核验状态'],'待日终')
        self.assertIsNone(row['本金差额¥'])
        self.assertIsNone(row['回款差额¥'])
        self.assertEqual(self.read({'a'})['a']['核验状态'],'待核')
        self.cash[-1][4]=-89
        self.assertEqual(self.read()['a']['核验状态'],'待核')

    def test_accrual_keeps_unseen_debit_empty(self):
        self.sale(status='已发货，退款成功')
        self.claim(amount=300,debit=None,returned=None)
        self.claims[0][14]=order_checks.ACCRUAL_NOTE
        row=self.read()['a']
        self.assertEqual(row['核验状态'],'待回款')
        self.assertEqual(row['对照本金¥'],300)
        self.assertIsNone(row['退款扣账¥'])
        self.assertIsNone(row['本金差额¥'])
        self.assertEqual(self.read({'a'})['a']['核验状态'],'待核')
        self.claim(ref='r2',amount=105,debit=None,returned=None)
        self.claims[1][14]=order_checks.ACCRUAL_NOTE
        row=self.read()['a']
        self.assertEqual(row['核验状态'],'待回款')
        self.assertEqual(row['对照本金¥'],405)
        self.assertIsNone(row['退款扣账¥'])
        self.claims[1][5]=600
        self.assertEqual(self.read()['a']['核验状态'],'待核')

    def test_matched_open_posting_requires_independent_components(self):
        self.sale()
        self.pay(day=TODAY)
        self.pending=[[A,'a',1000,1000,None,'已收货','已收货',None,'一致',None,None,order_checks.OPEN_PAID]]
        row=self.read()['a']
        self.assertEqual(row['核验状态'],'待日终')
        self.assertEqual((row['订单回款¥'],row['券入账¥']),(900,100))
        self.assertIsNone(row['回款差额¥'])
        self.assertIsNone(row['券差额¥'])
        self.assertEqual(self.read({'a'})['a']['核验状态'],'待核')
        self.cash[0][4]-=1
        self.cash[1][4]+=1
        row=self.read()['a']
        self.assertEqual(row['核验状态'],'待核')
        self.assertIsNone(row['券入账¥'])

    def test_offsetting_errors_across_orders_and_legs_are_both_visible(self):
        for sn, cash, coupon in [('a', 905, 95), ('b', 895, 105)]:
            self.sale(sn)
            self.pay(sn, cash=cash, coupon=coupon)
        rows = self.read()
        self.assertEqual([r['核验状态'] for r in rows.values()], ['有差异']*2)
        self.assertEqual([r['回款差额¥'] for r in rows.values()], [5, -5])
        self.assertEqual([r['券差额¥'] for r in rows.values()], [-5, 5])

    def test_two_claims_and_separate_postings_count_once_each(self):
        self.sale()
        self.pay()
        self.claim('p', amount=300, debit=300)
        self.claim('q', amount=700, voucher=100, debit=600, returned=100)
        self.settle('d1', amount=-300)
        self.settle('d2', amount=-600)
        self.coupon()
        self.subsidy()
        row = self.read()['a']
        self.assertEqual(row['核验状态'], '已核对')
        self.assertEqual([row[k] for k in ('核对日','成功退款笔数','对照本金¥','退款扣账¥','退券扣账¥',
                                           '平台补贴净额¥','售后编号')], [A, 2, 900, 900, 100, 100, 'p / q'])
        self.assertEqual(set(row['对账编号'].split(' / ')), {'a-paid','a-voucher','d1','d2','v','s'})

    def test_missing_raw_refund_coupon_cannot_prove_its_own_debit(self):
        self.sale()
        self.pay()
        self.claim(voucher=None,returned=100)
        self.settle()
        self.coupon()
        row=self.read()['a']
        self.assertEqual((row['核验状态'],row['应退券¥'],row['退券扣账¥'],row['退券差额¥']),
                         ('待核',None,100,None))
        self.assertIn('退券原值',row['差异原因'])
        self.claims[0][17]=0
        self.claims[0][14]='同单金额一致，另扣退券'
        row=self.read()['a']
        self.assertEqual((row['核验状态'],row['应退券¥'],row['退券差额¥']),('已核对',100,0))
        self.claims[0][5]=1000
        self.assertIsNone(self.read()['a']['退券差额¥'])

    def test_matched_order_coupon_is_counted_once_without_allocating_to_claims(self):
        self.sale()
        self.pay()
        for ref, value in (('one', 300), ('two', 600)):
            self.claim(ref, amount=value, debit=value, returned=None)
            self.settle(ref, amount=-value)
        self.coupon()
        self.vouchers.append([C, 'a', 100, 'v', '同单退券待分配'])
        row = self.read()['a']
        self.assertEqual((row['核验状态'], row['应退券¥'], row['退券扣账¥']), ('已核对', 100, 100))

    def test_unidentified_credit_never_closes_an_order_or_creates_a_fake_order(self):
        self.sale()
        self.pay(coupon=0)
        self.subsidy(None)
        self.cash[-1][8] = 'unassigned'
        self.cash.append([C, '', '-', '平台补贴汇入', 100, '其他', '其他收入', '平台补贴-补贴汇入', 'anon'])
        rows = self.read()
        self.assertEqual(list(rows), ['a'])
        self.assertEqual(rows['a']['核验状态'], '待回款')
        self.assertIsNone(rows['a']['平台补贴净额¥'])
        self.assertIsNone(rows['a']['券差额¥'])
        self.subsidy()
        row = self.read()['a']
        self.assertEqual(row['核验状态'], '待回款')
        self.assertEqual(row['平台补贴净额¥'], 100)

    def test_ambiguous_or_reused_source_ids_cannot_support_a_match(self):
        self.sale()
        self.pay()
        self.cash[1][-1] = self.cash[0][-1]
        row = self.read()['a']
        self.assertEqual(row['核验状态'], '待核')
        self.assertIsNone(row['订单回款¥'])
        self.assertIsNone(row['券入账¥'])
        self.assertIn('编号', row['差异原因'])

    def test_signed_direct_debit_differences_and_unproved_voucher_split(self):
        self.sale()
        self.pay()
        self.claim(debit=None, returned=None)
        self.settle(amount=-870)
        row = self.read()['a']
        self.assertEqual((row['核验状态'], row['本金差额¥']), ('有差异', -30))
        self.claims[0][17] = 100
        self.coupon(-80)
        row = self.read()['a']
        self.assertIsNone(row['对照本金¥'])
        self.assertIsNone(row['本金差额¥'])
        self.assertEqual(row['退券差额¥'], -20)

    def test_older_order_missing_and_unmatched_debit_do_not_disappear(self):
        self.pay('outside', day=B)
        self.settle(sn='outside')
        self.sale()
        self.pay()
        self.settle('orphan', amount=-80)
        rows = self.read()
        self.assertEqual(rows['outside']['核对日'], B)
        self.assertIsNone(rows['outside']['成交日'])
        self.assertIsNone(rows['outside']['本金差额¥'])
        self.assertEqual(rows['outside']['核验状态'], '待核')
        self.assertIsNone(rows['a']['本金差额¥'])
        self.assertEqual(rows['a']['核验状态'], '待核')

    def test_unsettled_cash_and_coverage_gaps_do_not_impair_later_complete_sales(self):
        self.sale()
        self.pay()
        self.sale('b', day=C)
        self.pay('b', day=C)
        self.days.pop(1)
        rows = self.read()
        self.assertIsNone(rows['a']['成功退款笔数'])
        self.assertEqual(rows['a']['核验状态'], '待核')
        self.assertEqual(rows['b']['核验状态'], '已核对')
        self.subsidy('b', TODAY)
        row = self.read()['b']
        self.assertEqual(row['核验状态'], '待核')
        self.assertIsNone(row['平台补贴净额¥'])

    def test_unknown_direction_refund_conflict_and_multiline_order_are_pending(self):
        self.sale()
        self.pay()
        self.assertEqual(self.read({'a'})['a']['核验状态'], '待核')
        self.cash[0][4] *= -1
        self.assertEqual(self.read()['a']['核验状态'], '待核')
        self.sale()
        row = self.read()['a']
        self.assertEqual(row['核验状态'], '待核')
        self.assertIsNone(row['买家实付¥'])

    def test_abnormal_coupon_does_not_hide_verified_platform_credit(self):
        self.sale()
        self.pay()
        self.subsidy()
        self.coupon(-17)
        self.cash[-1][5] = '退款'
        row = self.read()['a']
        self.assertEqual(row['核验状态'], '待核')
        self.assertIsNone(row['退券扣账¥'])
        self.assertEqual(row['平台补贴净额¥'], 100)

    def test_incomplete_bills_do_not_prove_receipt_despite_matching_amount(self):
        self.sale(buyer=1000, promo=0)
        self.pay(cash=1000, coupon=0)
        self.audit = [[d, '', 0, 0, 2 if d == B else 0] for d in (A, B, C)]
        row = self.read()['a']
        self.assertEqual(row['核验状态'], '待核')
        self.assertIsNone(row['回款差额¥'])

    def test_unknown_voucher_split_cannot_prove_a_large_principal(self):
        self.sale()
        self.pay()
        self.claim(amount=1000, debit=None, returned=None)
        self.settle()
        self.coupon()
        row = self.read()['a']
        self.assertEqual(row['核验状态'], '待核')
        self.assertIsNone(row['对照本金¥'])
        self.assertIsNone(row['本金差额¥'])

    def test_missing_claim_is_never_zero_and_partial_sales_are_not_comparable(self):
        self.sale(status='已收货，退款成功')
        self.pay()
        self.settle()
        row = self.read()['a']
        self.assertEqual(row['核验状态'], '待核')
        for k in ('成功退款笔数','对照本金¥','本金差额¥'):
            self.assertIsNone(row[k])
        self.days[0]['available']['orders'] = False
        self.cash[0][4] -= 50
        row = self.read()['a']
        self.assertIsNone(row['回款差额¥'])
        self.assertEqual(row['核验状态'], '待核')

    def test_order_with_prior_unverified_receipts_fails_closed(self):
        self.sale()
        self.pay()
        self.orders[0][10] = '回款凭据待核，入账早于成交'
        row = self.read()['a']
        self.assertEqual(row['核验状态'], '待核')
        self.assertIn('入账早于成交', row['差异原因'])
        self.assertIsNone(row['回款差额¥'])
