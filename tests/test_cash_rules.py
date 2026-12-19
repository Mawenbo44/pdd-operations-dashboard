"""Cross-source accounting invariants, using independent synthetic shop directories."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger
import test_reconciliation_guards as guards


class CashRules(unittest.TestCase):
    def test_signed_penalty_reversals_and_order_linked_subsidy_debits(self):
        import cash_rules as cr
        for text in ('延迟发货','平台扣款-延迟发货','售后费用-延迟发货'):
            for detail in ('其他扣款','平台扣款','扣款'):
                self.assertEqual(cr.classify('a',50,'扣款',detail,text).code,'penalty_return')
                self.assertEqual(cr.classify('a',-50,'扣款',detail,text).code,'penalty')
        for text in ('平台补贴-延迟发货','延迟发货-未知','售后费用-运费','未确认是否延迟发货'):
            self.assertEqual(cr.classify('a',50,'扣款','其他扣款',text).leg,'unknown')
        self.assertEqual(cr.classify('a',40,'其他','其他收入','平台补贴-补贴汇入'),cr.AMBIGUOUS)
        self.assertEqual(cr.classify('a',-40,'其他','其他支出','平台补贴-补贴退回'),cr.SUBSIDY_RETURN)
        self.assertEqual(cr.classify('a',40,'其他','其他支出','平台补贴-补贴退回'),cr.UNKNOWN)
        g=self.fixture()
        f=g.f
        f.bill('penalty',f.a,-80,'扣款','其他扣款','平台扣款-延迟发货')
        f.bill('restore',f.a,50,'扣款','其他扣款','平台扣款-延迟发货')
        f.bill('sub',f.a,-40,'其他','其他支出','平台补贴-补贴退回')
        f.results()
        day=g.view()
        self.assertEqual((day['other'],day['profit'],day['subsidyReturn']),(70,430,40))

    def fixture(self):
        g=guards.ReconciliationGuards()
        self.addCleanup(g.doCleanups)
        g.setUp()
        g.sale_rows([('a',1000,1000)])
        return g

    def test_invalid_voucher_never_appears_as_a_valid_receipt(self):
        g=self.fixture()
        f=g.f
        f.bill('v',f.a,100,'优惠券结算','优惠券补贴','交易退款-优惠券结算')
        f.results()
        self.assertIsNone(g.view()['profit'])
        self.assertEqual(g.tables['cash']['rows'][0][3],'未分类')
        self.assertEqual(g.tables['receipts']['rows'],[])

    def test_bill_purpose_is_not_inferred_from_an_unrelated_keyword(self):
        for text in ('转账-未知用途','未知项目-活动服务费说明','未确认是否延迟发货','其他-待确认运费'):
            with self.subTest(text=text):
                g=self.fixture()
                f=g.f
                f.bill('x',f.a,-50,'扣款','其他扣款',text)
                f.results()
                row=g.view()
                self.assertIsNone(row['profit'])
                self.assertEqual(g.tables['cash']['rows'][0][3],'未分类')
                self.assertFalse(g.tables['moves']['rows'])

    def test_contradictory_detail_or_unconfirmed_return_is_not_an_adjustment(self):
        import cash_rules, merchant_exports
        for amount,kind,detail,text in [
                (-120,'扣款','技术服务费','缺货'),(300,'其他','技术服务费','其他收入-申诉补回'),
                (-120,'扣款','技术服务费','转账-店铺保证金'),(-120,'提现','其他收入','提现-提现申请')]:
            self.assertEqual(cash_rules.classify('a',amount,kind,detail,text).leg,'unknown')
        for note in ('返还','返还技术服务费','技术服务费返还','交易退款-基础技术服务费返还','未返还','返还待审核','其他费用返还'):
            desc='技术服务费-基础技术服务费'
            detail=merchant_exports.classify('技术服务费',note,desc,100)
            rule=cash_rules.classify('a',100,'技术服务费',detail,desc)
            self.assertEqual(rule.leg,'unknown' if note in ('未返还','返还待审核','其他费用返还') else 'fee')

    def test_reversal_is_not_charged_again_and_a_credit_cannot_be_a_debit(self):
        g=self.fixture()
        f=g.f
        f.bill('fee',f.a,-10,'技术服务费','技术服务费','技术服务费-基础技术服务费')
        f.bill('refund',f.a,3,'技术服务费','技术服务费返还','技术服务费-基础技术服务费')
        f.bill('ship',f.a,-25,'退款','退款','售后费用-运费补偿')
        f.bill('deduct',f.a,-50,'扣款','扣款','售后费用-延迟发货')
        f.bill('appeal',f.a,50,'其他','其他收入','其他收入-申诉补回')
        f.bill('topup',f.a,-900,'转账','转账支出','转账-广告账户',sn='')
        f.bill('security',f.a,300,'其他','其他','转账-店铺保证金',sn='')
        f.results()
        day=g.view()
        self.assertEqual((day['fee'],day['other'],day['profit']),(7,25,468))
        self.assertEqual(len(g.tables['moves']['rows']),2)
        with f.ledger:
            f.ledger.execute("update bills set amount=-3 where bid='refund'")
        self.assertIsNone(g.view()['profit'])
        self.assertEqual([r[3] for r in g.tables['cash']['rows'] if r[8]=='refund'],['未分类'])

    def test_same_order_number_and_bill_id_in_other_shop_is_irrelevant(self):
        a,b=self.fixture(),self.fixture()
        for g,description in [(a,'售后费用-小额打款'),(b,'未识别')]:
            f=g.f
            f.bill('abc',f.a,-35,'其他','其他支出',description)
            f.results()
        self.assertEqual(a.view()['profit'],465)
        self.assertIsNone(b.view()['profit'])
        self.assertEqual(a.view()['profit'],465)

    def test_all_deductions_need_an_explicit_reversal_for_positive_entries(self):
        import cash_rules
        for text in ('售后费用-延迟发货','平台补贴-运费补贴与服务费','营销服务费','售后补偿'):
            with self.subTest(text=text):
                self.assertEqual(cash_rules.classify('',50,'扣款','扣款',text).leg,'unknown')
                self.assertEqual(cash_rules.classify('',-50,'扣款','扣款',text).leg,'other')
        self.assertEqual(cash_rules.classify('',-50,'扣款','技术服务费','技术服务费返还').leg,'unknown')
        self.assertEqual(cash_rules.classify('',-50,'扣款','其他扣款','平台补贴-缺货').leg,'unknown')

    def test_unknown_receipts_and_debits_do_not_cancel_one_another_in_review(self):
        g=self.fixture()
        f=g.f
        f.bill('plus',f.a,300,'其他','其他','新项目')
        f.bill('minus',f.a,-300,'其他','其他','新项目')
        f.results()
        self.assertIsNone(g.view()['profit'])
        import merchant_console
        rows=merchant_console.fetch(f.root,1,'模拟','summary')['reconciliation']['rows']
        review=[r for r in rows if r[1]=='费用' and r[0]==f.a]
        self.assertEqual(len(review),2)
        self.assertTrue(all('3.00' in r[4] for r in review))
        expenses=next(r for r in g.tables['expenses']['rows'] if r[0]==f.a)
        self.assertIsNone(expenses[10])
        self.assertEqual(expenses[18:],[300,-300,None])

    def test_split_is_a_cost_only_after_verifying_gross_receipts(self):
        g=self.fixture()
        f=g.f
        with f.ledger:
            f.ledger.execute("update parts set platform=60 where sn='a'")
        f.bill('pay',f.a,940,'交易收入','交易收入','交易收入-订单收入')
        f.bill('coupon',f.a,60,'优惠券结算','优惠券补贴','交易收入-优惠券结算')
        f.bill('share',f.a,-75,'分账','分账','其他支出-分账支出')
        f.results()
        day=g.view()
        self.assertEqual((day['income'],day['cost'],day['other'],day['profit']),(1000,500,75,425))
        self.assertEqual([r[3] for r in g.tables['cash']['rows'] if r[8]=='share'],['订单分账支出'])
        expenses=g.tables['expenses']
        detail=next(r for r in expenses['rows'] if r[0]==f.a)
        self.assertEqual(detail[expenses['fields'].index('订单分账支出¥')],-75)
        for where,field,value in (('pay','amount',939),('share','amount',75),('share','sn','other'),
                                  ('share','description','其他支出'),('share','amount',-1001)):
            with self.subTest(where=where,field=field,value=value):
                original=f.ledger.execute(f'select {field} from bills where bid=?',(where,)).fetchone()[0]
                with f.ledger:f.ledger.execute(f'update bills set {field}=? where bid=?',(value,where))
                self.assertIsNone(g.view()['profit'])
                with f.ledger:f.ledger.execute(f'update bills set {field}=? where bid=?',(original,where))
        f.bill('share2',f.a,-75,'分账','分账','其他支出-分账支出')
        f.results()
        self.assertEqual(g.view()['profit'],350)
        f.bill('over',f.a,-851,'分账','分账','其他支出-分账支出')
        f.results()
        self.assertIsNone(g.view()['profit'])

    def test_owner_service_and_unknown_category_have_distinct_next_steps(self):
        g=self.fixture()
        f=g.f
        f.bill('service',f.a,-300,'服务消费','服务消费','平台服务订单')
        f.bill('odd',f.a,50,'其他','其他支出','售后费用-小额打款')
        f.results()
        row=g.view()
        self.assertEqual(row['cashIssues'],{'direction':1,'service_review':1})
        stops={s['kind']:s['reason'] for s in row['accounting']['stops'] if s['domain']=='cash'}
        self.assertIn('服务消费',stops['owner'])
        self.assertIn('方向',stops['conflict'])

    def test_wrong_direction_shipping_is_a_cash_issue_only(self):
        g=self.fixture()
        f=g.f
        f.bill('return',f.a,20,'退款','退款','售后费用-运费补偿')
        f.results()
        row=g.view()
        self.assertIsNone(row['profit'])
        self.assertEqual(row['cashIssues'],{'direction':1})
        self.assertNotIn('退款与退券金额待核',row['gaps'])

    def test_legacy_principal_does_not_prove_a_coupon_split_without_its_detail(self):
        from incremental_profit import _coupon_matches
        day='2025-01-01'
        cache=dict(mid=1,bills={'one':[day,'a',-250,'退款','','']})
        cases=[dict(status='退款成功',sn='a',day=day,cents=275)]
        self.assertEqual(_coupon_matches(cache,None,cases),({},set()))
        cache['bills']['two']=[day,'a',-25,'优惠券结算','退款退优惠券','']
        self.assertEqual(_coupon_matches(cache,None,cases),({},{day}))

    def test_separate_subsidy_and_reversal_are_not_netted_in_gross_receipts(self):
        g=self.fixture()
        f=g.f
        f.bill('grant',f.a,220,'其他','其他收入','平台补贴-补贴汇入',sn='')
        f.bill('repay',f.a,-40,'其他','其他支出','平台补贴-补贴退回',sn='')
        f.results()
        day=g.view()
        self.assertEqual((day['profit'],day['other'],day['subsidy'],day['subsidyReturn']),(680,-180,220,40))
        self.assertEqual(day['otherGross'],40)
