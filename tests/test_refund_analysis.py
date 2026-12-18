"""End-to-end SQLite checks for the shop refund and subsidy drilldowns."""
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
import business_ledger as ledger
import collection_report
import detail_store
import merchant_console
import payment_evidence
import test_refund_profit
import traffic


def epoch(day, clock):
    return int(dt.datetime.fromisoformat(day+' '+clock).replace(tzinfo=ledger.TZ).timestamp())


class OpenReturn(unittest.TestCase):
    def test_verified_open_return_classifies_without_inventing_cash(self):
        import refund_analysis
        day='2026-01-05'
        claim=[day,'r','a','x',1,250,None,None,None,'退款','退款成功','',1,'','',day,day,0]
        facts={'r':dict(stage='已发货未收货',buyerPaid=500)}
        tables=dict(marketingflows=dict(rows=[]),marketing=dict(coverage={}),returns=dict(rows=[claim]))
        d=dict(day=day,available={'refunds':True},refundCases=1,reportedRefundOrders=1,
               detailRefund=250,debited=0,refundCoupon=0,receivableRefund=250)
        def run():
            return refund_analysis.build([d],tables,facts,reductions={day:{'r':('a',250)}})
        report=run()
        link,=report['refundlinks']['rows']
        self.assertEqual(link[1],'已发货部分退款')
        self.assertEqual(link[5:9],[None,None,500,250])
        self.assertIn('冲减应收',report['refundstages']['rows'][0][-1])
        d['receivableRefund']=249
        self.assertEqual(run()['refundlinks']['rows'][0][1],'待核')


class RefundAnalysis(unittest.TestCase):
    def setUp(self):
        f = self.f = test_refund_profit.RefundProfit()
        self.addCleanup(f.doCleanups)
        f.setUp()
        traffic.init(f.ledger)
        payment_evidence.init(f.ledger)
        with f.db, f.ledger:
            f.db.execute("""create table profit_source(
                shop integer,kind text,id text,data text,primary key(shop,kind,id))""")
            f.db.execute("""insert into p_sale(mid,line,sn,sku,day,qty,income,goods_id,spec)
                values(1,'line','a','2',?,1,1000,'1','蓝')""", (f.a,))
            f.db.execute("insert into p_cost(mid,sku,since,cents) values(1,'2',?,500)", (f.a,))
            f.db.execute("update p_loaded set rows=1 where kind='orders'")
            f.ledger.execute("""insert into parts values(
                1,'a',1,?,'1','2','蓝',1,1000,900,100,1000,'已收货，退款成功',?)""", (f.a, ledger.stamp()))
            f.ledger.execute("""insert into payment_orders values(
                1,'a',?,?,'已收货，退款成功',900,100,0,1000,?,?,?)""", (
                f.a+' 08:00:00', f.a+' 08:10:00', f.b+' 09:00:00', f.c+' 09:00:00', ledger.stamp()))
        detail_store.save_daily(f.db, 1, [dict(stateDate=f.a, payOrdrCnt=1, payOrdrAmt=10, payOrdrUsrCnt=1,
                                                payUvRto=0.1, sucRfOrdrAmt1d=0, sucRfOrdrCnt1d=0)])
        # Both applications precede their corresponding fulfilment milestone.
        for ref, opened, day, principal, coupon in [('r1', f.a, f.b, 300, 0), ('r2', f.b, f.c, 600, 100)]:
            f.case(ref, day, principal+coupon, coupon)
            f.report(day, principal, 1)
            raw = dict(id=ref, orderSn='a', afterSalesTitle='退款成功', refundAmount=principal+coupon,
                       returnCouponAmount=coupon, createdAt=epoch(opened, '16:00:00'),
                       closeTime=epoch(day, '11:00:00')*1000)
            with f.db, f.ledger:
                f.db.execute("insert into profit_source values(1,'refunds',?,?)", (ref, json.dumps(raw)))
                f.ledger.execute("update cases set opened=?,spec='蓝' where ref=?", (opened, ref))
        f.bill('receipt', f.a, 900, '交易收入', '交易收入', '交易收入')
        f.bill('coupon', f.a, 100, '优惠券结算', '优惠券补贴', '交易收入-优惠券结算')
        f.bill('subsidy', f.b, 30, '其他', '其他收入', '平台补贴-补贴汇入')
        f.bill('first', f.c, -300)
        f.bill('second', f.c, -600)
        f.coupon('reversal', f.c, -100)
        f.results()

    def view(self):
        info, tables, data = merchant_console.build(self.f.root, 1, '合成店')
        return {day['day']: day for day in info['days']}, tables, data

    def fetch(self, section):
        return merchant_console.fetch(self.f.root, 1, '合成店', section)

    def test_completed_day_order_history_and_posting_date_are_independent(self):
        f = self.f
        days, tables, data = self.view()
        for section in ('refundlinks', 'refundstages', 'marketing', 'marketingflows'):
            self.assertEqual(self.fetch(section), tables[section])
        links = {r[3]: r for r in tables['refundlinks']['rows']}
        self.assertEqual(set(links), {'r1', 'r2'})
        self.assertEqual(links['r1'][:11], [f.b, '已发货部分退款', 'a', 'r1', 300, 300, 0, 900, 300,
                                            '已发货未收货', '部分'])
        self.assertEqual(links['r2'][:11], [f.c, '已收货全额退款', 'a', 'r2', 700, 600, 100, 900, 900,
                                            '已收货', '全额'])
        for ref, d in (('r1', f.b), ('r2', f.c)):
            row = links[ref]
            self.assertEqual(row[11:14], [d+' 11:00:00', f.b+' 09:00:00', f.c+' 09:00:00'])
            self.assertEqual(row[14:18], [100, 100, 100, 30])
            self.assertEqual(set(row[20].split(' / ')), {'coupon', 'subsidy', 'reversal'})
        stages = {(r[0], r[1]): r[2:7] for r in tables['refundstages']['rows']}
        self.assertEqual(stages[f.a, '合计'], [0]*5)
        self.assertEqual(stages[f.b, '合计'], [1, 1, 300, 300, 0])
        self.assertEqual(stages[f.c, '合计'], [1, 1, 700, 600, 100])
        self.assertEqual(stages[f.b, '已发货部分退款'], stages[f.b, '合计'])
        self.assertEqual(stages[f.c, '已收货全额退款'], stages[f.c, '合计'])
        self.assertTrue(all(tables['refundstages']['coverage'][d]['refunds'] for d in f.days))
        marketing = {r[0]: r[1:8] for r in tables['marketing']['rows']}
        self.assertEqual(marketing[f.a], [100, 100, 0, 100, 0, 0, 0])
        self.assertEqual(marketing[f.b], [0, 0, 0, 0, 30, 0, 30])
        self.assertEqual(marketing[f.c], [0, 0, 100, -100, 0, 0, 0])
        flows = {r[8]: r for r in tables['marketingflows']['rows']}
        self.assertEqual(set(flows), {'coupon', 'subsidy', 'reversal'})
        self.assertEqual(flows['reversal'][4], -100)
        self.assertEqual(flows['subsidy'][2:5], ['a', '平台补贴汇入', 30])
        for flow in flows.values():
            self.assertEqual(flow[10:12], [f.a, 'r1 / r2'])
        self.assertEqual([days[d]['profit'] for d in f.days], [data['selected'][d]['profit'] for d in f.days])
        self.assertEqual(days[f.a]['profit'], 500)
        self.assertEqual(days[f.c]['profit'], -700)
        self.assertEqual(days[f.c]['cashRefund'], 900)
        self.assertEqual(days[f.c]['cashRefundCoupon'], 100)
        # The legacy ledger leaves an order-tagged platform credit for review.
        self.assertIsNone(days[f.b]['profit'])
        self.assertIn('资金流水有待分类项目', days[f.b]['gaps'])
        item, = self.fetch('items')['items']['rows']
        self.assertEqual((item[10], item[11], item[14], item[15], item[19]), (1000, 500, 900, 100, -500))

    def test_untagged_platform_credit_remains_shop_level_and_only_offsets_other_once(self):
        f = self.f
        with f.ledger:
            f.ledger.execute("update bills set sn='' where mid=1 and bid='subsidy'")
        days, tables, data = self.view()
        self.assertEqual([days[d]['profit'] for d in f.days], [500, -270, -700])
        self.assertEqual([days[d]['other'] for d in f.days], [0, -30, 100])
        self.assertEqual([days[d]['refund'] for d in f.days], [0, 300, 600])
        self.assertEqual([days[d]['profit'] for d in f.days], [data['selected'][d]['profit'] for d in f.days])
        self.assertEqual(days[f.b]['cashRefund'], 0)
        self.assertEqual(days[f.c]['cashRefund'], 900)
        movement, = days[f.b]['refundTiming']
        self.assertEqual((movement['completed'], movement['posted'], movement['principal']), (f.b, f.c, 300))
        summary = next(r for r in tables['marketing']['rows'] if r[0] == f.b)
        self.assertEqual(summary[5:8], [30, 0, 30])
        unassigned = next(r for r in tables['marketingflows']['rows'] if r[8] == 'subsidy')
        self.assertEqual((unassigned[2], unassigned[10], unassigned[11]), (None, None, None))
        for row in tables['refundlinks']['rows']:
            self.assertIsNone(row[17])
            self.assertNotIn('subsidy', row[20])
        self.assertEqual(self.fetch('items')['items']['rows'][0][19], -500)

    def test_overlapping_shop_keys_are_ignored_and_default_report_omits_private_facts(self):
        f = self.f
        with f.db, f.ledger:
            f.db.execute("insert into profit_source values(2,'refunds','r1','[]')")
            f.ledger.execute("insert into payment_orders(mid,sn,buyer) values(2,'a',12345)")
            f.ledger.execute("insert into parts(mid,sn,line,paid) values(2,'a',1,12345)")
            f.ledger.execute("""insert into cases(mid,ref,sn,opened,day,status,amount)
                values(2,'r1','a',?,?,'退款成功',12345)""", (f.a, f.b))
            f.ledger.execute("""insert into bills values(
                2,'subsidy',?,'a',12345,'其他','其他收入','平台补贴-补贴汇入','{}')""", (f.b,))
        default = collection_report.report(f.root, 1, '合成店')
        self.assertNotIn('refundFacts', default)
        facts = collection_report.report(f.root, 1, '合成店', refund_facts=True)['refundFacts']
        self.assertEqual((facts['r1']['buyerPaid'], facts['r1']['stage']), (900, '已发货未收货'))
        self.assertNotIn('refundFacts', self.fetch('summary'))
        self.assertEqual({r[3]: r[8] for r in self.fetch('refundlinks')['rows']}, {'r1': 300, 'r2': 900})
        self.assertEqual({r[8]: r[4] for r in self.fetch('marketingflows')['rows']},
                         {'coupon': 100, 'reversal': -100, 'subsidy': 30})
        with self.assertRaisesRegex(ValueError, '店铺身份'):
            merchant_console.fetch(f.root, 2, '合成店', 'refundlinks')

    def test_disagreement_in_profit_ledger_blocks_whole_order_until_repaired(self):
        f = self.f
        self.assertEqual({r[1] for r in self.fetch('refundlinks')['rows']}, {'已收货全额退款', '已发货部分退款'})
        with f.db:
            f.db.execute("delete from p_ref where mid=1 and ref='r2'")
        for row in self.fetch('refundlinks')['rows']:
            self.assertEqual(row[1], '待核')
            self.assertEqual(row[5:7], [None, None])
            self.assertIsNone(row[8])
            self.assertIn('冲突', row[18])
            self.assertIn('冲突', row[19])
        stages = self.fetch('refundstages')
        self.assertFalse(stages['coverage'][f.c]['refunds'])
        total = next(r for r in stages['rows'] if r[:2] == [f.c, '合计'])
        self.assertEqual(total[5:7], [None, None])
        with f.db:
            f.db.execute("insert into p_ref values(1,'r2','a','退款成功',?,700,'退款')", (f.c,))
        self.assertEqual({r[3]: r[8] for r in self.fetch('refundlinks')['rows']}, {'r1': 300, 'r2': 900})

    def test_unknown_principal_never_turns_into_zero_or_partial_totals(self):
        f = self.f
        with f.ledger:
            f.ledger.execute("delete from bills where mid=1 and bid='first'")
        f.results()
        _, tables, _ = self.view()
        for row in tables['refundlinks']['rows']:
            self.assertEqual((row[1], row[5], row[6], row[8]), ('待核', None, None, None))
        for day, claim in ((f.b, 300), (f.c, 700)):
            row = next(r for r in tables['refundstages']['rows'] if r[:2] == [day, '合计'])
            self.assertEqual(row[2:7], [1, 1, claim, None, None])
            self.assertIn('待核', row[7])

    def test_same_day_claims_in_two_buckets_share_one_order_and_one_posting_history(self):
        f = self.f
        with f.db, f.ledger:
            f.ledger.execute("update cases set day=? where ref='r2'", (f.b,))
            f.ledger.execute("update payment_orders set received=?", (f.b+' 18:00:00',))
            f.db.execute("update p_ref set day=? where ref='r2'", (f.b,))
            f.db.execute("update profit_source set data=json_set(data,'$.closeTime',?) where id='r2'",
                         (epoch(f.b, '19:00:00'),))
        f.report(f.b, 900, 1)
        f.report(f.c, 0, 0)
        f.results()
        stages = {(r[0], r[1]): r[2:7] for r in self.fetch('refundstages')['rows']}
        self.assertEqual(stages[f.b, '合计'], [2, 1, 1000, 900, 100])
        self.assertEqual(stages[f.b, '已发货部分退款'], [1, 1, 300, 300, 0])
        self.assertEqual(stages[f.b, '已收货全额退款'], [1, 1, 700, 600, 100])
        self.assertEqual(stages[f.c, '合计'], [0]*5)
        with f.db:
            f.db.execute("delete from profit_source where id='r1'")
        # Losing one intraday timestamp removes the ordering for both claims.
        self.assertTrue(all(r[1] == '待核' and r[8] is None for r in self.fetch('refundlinks')['rows']))
        stages = {(r[0], r[1]): r[2:7] for r in self.fetch('refundstages')['rows']}
        self.assertEqual(stages[f.b, '待核'], [2, 1, 1000, 900, 100])

    def test_order_check_counts_each_source_once_and_separates_payments_from_subsidies(self):
        f = self.f
        incomplete, = self.fetch('orderchecks')['rows']
        self.assertEqual(incomplete[2], '待核')
        self.assertIn('缺日', incomplete[3])
        # The base fixture stops three days ago. Provide explicit, finalized
        # zero reports up through yesterday without relying on the test hour.
        last = dt.date.fromisoformat(f.c)
        tail = [str(last+dt.timedelta(days=n)) for n in (1, 2)]
        stamp = str(last+dt.timedelta(days=3))+'T05:00:00+08:00'
        with patch.object(detail_store, 'now', return_value=stamp):
            for day in tail:
                f.report(day, 0, 0)
        with f.db, f.ledger:
            f.db.execute("update p_loaded set hi=? where mid=1", (tail[-1],))
            for source in ('orders', 'refunds', 'bills'):
                ledger.record(f.ledger, 1, source, dict.fromkeys(tail, 0))
        report = self.fetch('orderchecks')
        row, = report['rows']
        self.assertEqual(len(row), len(report['fields']))
        self.assertEqual(row[:5], [f.a, 'a', '已核对', None, f.a])
        self.assertEqual(row[5:12], [900, 900, 0, 100, 100, 0, 1000])
        self.assertEqual(row[12:19], [2, 900, 900, 0, 100, 100, 0])
        self.assertEqual(row[19:23], [30, 0, 30, 'r1 / r2'])
        self.assertCountEqual(row[23].split(' / '), ['receipt', 'coupon', 'first', 'second', 'reversal', 'subsidy'])
        with f.ledger:
            f.ledger.execute("update bills set sn='' where bid='subsidy'")
        unassigned, = self.fetch('orderchecks')['rows']
        self.assertEqual(unassigned[:19], row[:19])
        self.assertEqual(unassigned[19:22], [None]*3)
        self.assertNotIn('subsidy', unassigned[23])
        with f.ledger:
            f.ledger.execute("update bills set amount=910 where bid='receipt'")
        changed, = self.fetch('orderchecks')['rows']
        self.assertEqual(changed[2], '有差异')
        self.assertEqual(changed[5:11], [900, 910, 10, 100, 100, 0])

    def test_export_sheets_match_screen_amounts_and_signed_cash(self):
        f = self.f
        with zipfile.ZipFile(io.BytesIO(self.fetch('export'))) as archive:
            def sheet(name):
                return list(csv.DictReader(io.StringIO(archive.read(name).decode('utf-8-sig'))))

            stages = sheet('27 退款分类.csv')
            links = sheet('28 退款订单关联.csv')
            marketing = sheet('29 营销补贴.csv')
            flows = sheet('30 补贴流水.csv')
            order, = sheet('31 逐单对账.csv')
        total = next(r for r in stages if r['退款成功日'] == f.c and r['退款分类'] == '合计')
        self.assertEqual([total[k+'（元）'] for k in ('售后金额', '已核本金', '退券扣账')], ['7.00', '6.00', '1.00'])
        self.assertEqual({r['售后编号']: r['累计退款本金（元）'] for r in links}, {'r1': '3.00', 'r2': '9.00'})
        self.assertEqual({r['买家实付（元）'] for r in links}, {'9.00'})
        dates = {r['日期']: r for r in marketing}
        self.assertEqual(dates[f.a]['订单平台优惠（元）'], '1.00')
        self.assertEqual(dates[f.b]['平台补贴净额（元）'], '0.30')
        self.assertEqual(dates[f.c]['退款退券（元）'], '1.00')
        self.assertEqual({r['对账编号']: r['金额（元）'] for r in flows},
                         {'coupon': '1.00', 'subsidy': '0.30', 'reversal': '-1.00'})
        self.assertEqual((order['订单号'], order['成功退款笔数']), ('a', '2'))
        self.assertEqual([order[k+'（元）'] for k in ('订单回款', '券入账', '退款扣账', '退券扣账', '平台补贴净额')],
                         ['9.00', '1.00', '9.00', '1.00', '0.30'])
