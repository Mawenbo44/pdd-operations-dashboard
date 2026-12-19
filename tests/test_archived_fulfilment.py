"""Refunds on sales outside the window. All fixtures are synthetic."""
import csv
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'work'))
import archived_orders as archive
import ad_ledger
import business_ledger as ledger
import merchant_exports
import order_evidence
import payment_evidence
import prior_receipts
import profit_replay
import profit_store
import refund_stages


class PriorRefund(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.file = self.folder / 'prior.csv'
        db = self.db = archive.connect(self.folder)
        self.addCleanup(db.close)
        for mod in (order_evidence, merchant_exports, archive, archive):
            mod.init(db)
        db.execute('attach database ? as mainshop', (str(self.folder / 'pdd.db'),))
        db.execute('create table mainshop.p_sale(mid,sn,day)')
        db.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,kind,status,coupon)
                    values(7,'R','S','2025-01-06','2025-01-07',802,1,'中','退款','退款成功',0)""")
        db.commit()
        self.raw = {'订单号':'S','mallId':'7','商品id':'71','商品':'样本','样式ID':'72',
                    '商品数量(件)':'2','商品规格':'中','订单成交时间':'2025-01-04 12:00:00',
                    '发货时间':'2025-01-04T17:00:00+00:00','确认收货时间':'2025-01-08 16:00:00',
                    '订单状态':'已收货，退款成功','用户实付金额(元)':'8.02',
                    '平台优惠折扣(元)':'0.23','商家实收金额(元)':'8.25'}
        self.first = dt.date(2025,1,6)
        self.target = {'S':[('中',1)]}

    def save(self, credits=(), **changes):
        with self.file.open('w', newline='', encoding='utf-8') as stream:
            out = csv.DictWriter(stream, fieldnames=list(self.raw))
            out.writeheader()
            out.writerow(dict(self.raw, **changes))
        return archive.save(self.db,7,self.file,self.target,self.first,dt.date(2025,1,2),
                            self.first-dt.timedelta(days=1),credits=credits)

    def facts(self, conflicts=(), before='2025-01-06', **changes):
        self.db.execute('pragma query_only=on')
        try:
            case = dict(self.db.execute('select * from cases').fetchone())
            case.update(changes)
            return refund_stages.classify(self.db,7,[case],{}, {'R': (case['amount'],0)},
                    conflicts=conflicts, archive_before=before)['R']
        finally:
            self.db.execute('pragma query_only=off')

    def test_intraday_applications_do_not_trigger_an_archive_export(self):
        with self.db as db:
            db.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,kind,status,coupon)
                     values(7,'today','NEW','2025-01-09','2025-01-09',1,1,'小','退款','退款成功',0)""")
            db.execute("""insert into cases(mid,ref,sn,opened,amount,qty,spec,kind,status,coupon)
                     values(7,'pending','LIVE','2025-01-09',1,1,'大','退款','处理中',0)""")
        with patch.object(archive,'stamp',return_value='2025-01-09T05:00:00+08:00'):
            self.assertEqual(archive.needed(self.db,self.folder,7,self.first),self.target)
        with self.db as db:
            db.execute("insert into mainshop.p_sale values(7,'NEW','2025-01-09')")
        with patch.object(archive,'stamp',return_value='2025-01-10T05:00:00+08:00'):
            self.assertEqual(archive.needed(self.db,self.folder,7,self.first),
                             {**self.target,'LIVE':[('大',1)]})

    def test_prior_refund_links_times_without_inserting_sales_or_receipts(self):
        self.assertEqual(archive.needed(self.db,self.folder,7,self.first),self.target)
        for _ in range(2):
            self.assertEqual(self.save(),1)
            self.assertFalse(archive.needed(self.db,self.folder,7,self.first))
            r = self.facts()
            self.assertEqual((r['stage'],r['extent'],r['buyerPaid'],r['platformDiscount']),
                             ('已发货未收货','全额',802,23))
            self.assertEqual(r['shippedAt'],'2025-01-05 01:00:00')
            self.assertIn('期前',r['stageReason'])
            r = self.facts(day='2025-01-10',amount=801)
            self.assertEqual((r['stage'],r['extent']),('已收货','部分'))
            for table in ('parts','mainshop.p_sale','bills','archive_receipts'):
                self.assertFalse(self.db.execute('select 1 from '+table).fetchone())
            self.assertEqual(self.db.execute('select count(*) from archive_fulfilment').fetchone()[0],1)

    def test_legacy_spec_does_not_prevent_backfill_or_override_newer_evidence(self):
        self.save({'S'})
        with self.db:
            self.db.execute('drop table archive_fulfilment')
        self.assertEqual(self.facts()['stage'],'待核')
        archive.init(self.db)
        self.assertEqual(archive.needed(self.db,self.folder,7,self.first),self.target)
        self.save()
        self.assertEqual(self.facts()['stage'],'已发货未收货')
        self.assertEqual(self.facts(before=None)['stage'],'待核')
        self.assertEqual(self.facts(before='2025-01-04')['stage'],'待核')
        self.assertEqual(self.facts(conflicts={'S'})['stage'],'待核')
        for args in (dict(qty=3),dict(spec='大'),dict(qty=None)):
            self.assertEqual(self.facts(**args)['stage'],'待核')
        self.db.execute("insert into mainshop.p_sale values(8,'S','2025-01-03')")
        self.assertEqual(self.facts()['stage'],'已发货未收货')
        self.db.execute("insert into mainshop.p_sale values(7,'S','2025-01-03')")
        self.assertEqual(self.facts()['stage'],'待核')

    def test_only_combined_verified_sources_and_valid_chronology_are_used(self):
        self.save({'S'})
        for sql in ("update archive_fulfilment set mid=8", "update archive_lines set mid=8",
                    "update archive_fulfilment set checked='bad'", "update archive_fulfilment set shipped=deal_at||'x'",
                    "update archive_fulfilment set shipped=confirmed_at,confirmed_at=deal_at",
                    "update archive_fulfilment set confirmed_at='2999-01-01T01:01:01+08:00'",
                    "update archive_fulfilment set paid=799,received=822",
                    "update archive_receipts set paid=800,platform=25",
                    "delete from verified_files where kind='archive_sku'",
                    "delete from verified_files where kind='archive_receipts'",
                    "delete from verified_files where kind='archive_fulfilment'"):
            with self.subTest(sql=sql):
                self.db.execute(sql)
                self.assertEqual(self.facts()['stage'],'待核')
                self.db.rollback()
        self.assertEqual(self.facts()['stage'],'已发货未收货')
        with self.assertRaises(ValueError):
            self.save(发货时间='2025-01-05 10:00:00')
        self.assertEqual(self.facts()['shippedAt'],'2025-01-05 01:00:00')

    def test_incomplete_history_retry_leaves_missing_skus_eligible(self):
        self.save(发货时间='--',确认收货时间='--')
        args = self.db,self.folder,7,self.first
        self.assertEqual(archive._schedule(*args),self.target)
        archive._schedule(*args,after_download=True)
        self.assertEqual(archive._schedule(*args),{})
        self.db.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,kind,status)
                    values(7,'R2','Z','2025-01-06','2025-01-07',802,1,'中','退款','退款成功')""")
        self.db.commit()
        self.assertEqual(archive._schedule(*args),{'Z':[('中',1)]})
        with self.db:
            self.db.execute("update source_state set stamp='2025-01-20T19:00:00+08:00'")
        self.assertEqual(set(archive._schedule(*args)),{'Z','S'})
        self.save()
        self.assertEqual(set(archive._schedule(*args,after_download=True)),{'Z'})
        self.assertEqual(self.db.execute("select status from source_state where mid=7").fetchone()[0],'ok')

    def test_raw_payment_prevents_historical_substitution(self):
        import payment_evidence
        payment_evidence.init(self.db)
        self.save()
        self.db.execute("""insert into payment_orders values(
            7,'S','2025-01-04T12:00:00+08:00','2025-01-04T12:00:00+08:00','已收货',
            1000,130,70,1200,null,null,'2025-01-08 08:00:00')""")
        self.assertEqual(self.facts()['stage'],'待核')
        self.db.execute("delete from archive_fulfilment")
        self.assertFalse(archive.needed(self.db,self.folder,7,self.first))

    def test_optional_fields_do_not_invent_times_or_money(self):
        for changes in ({'订单状态':'待发货'}, {'订单状态':'已发货，退款成功'}, {'发货时间':'2025-01-05'}, {'确认收货时间':'2025-01-04 02:05:00'},
                        {'平台优惠折扣(元)':'0.22'}, {'发货时间':'--','确认收货时间':'--'}):
            with self.subTest(changes=changes):
                self.assertEqual(self.save(**changes),1)
                self.assertEqual(self.facts()['stage'],'待核')
        self.assertEqual(self.save(订单状态='已发货，退款成功',确认收货时间=''),1)
        self.assertEqual(self.facts()['stage'],'已发货未收货')
        self.assertIsNone(self.facts()['receivedAt'])


class PriorUnshippedProfit(unittest.TestCase):
    """The detailed refund screen and the profit read use separate shop connections."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.db = db = ledger.connect(self.folder)
        self.addCleanup(db.close)
        for mod in (archive, merchant_exports, ad_ledger, order_evidence, payment_evidence):
            mod.init(db)
        self.main = profit_store.connect(self.folder / 'pdd.db')
        self.addCleanup(self.main.close)
        first = dt.datetime.now(ledger.TZ).date() - dt.timedelta(days=89)
        sold = first - dt.timedelta(days=1)
        self.day = str(first)
        self.sold = str(sold)
        raw = {'订单号':'S','mallId':'7','商品id':'71','商品':'样本','样式ID':'72',
               '商品数量(件)':'2','商品规格':'中','订单成交时间':str(sold)+' 12:00:00',
               '发货时间':'','确认收货时间':'','订单状态':'未发货，退款成功',
               '用户实付金额(元)':'8.02','平台优惠折扣(元)':'0.23','商家实收金额(元)':'8.25'}
        file = self.folder / 'history.csv'
        with file.open('w',newline='',encoding='utf-8') as stream:
            out = csv.DictWriter(stream,fieldnames=list(raw))
            out.writeheader()
            out.writerow(raw)
        self.assertEqual(archive.save(db,7,file,{'S':[('中',2)]},first,sold,sold,credits={'S'}),1)
        with db, self.main:
            self.main.execute("insert into p_ref values(7,'R','S','退款成功',?,802,'未发货退款')",(self.day,))
            db.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,kind,status,coupon,order_amount,checked)
                    values(7,'R','S',?,?,802,2,'中','未发货退款','退款成功',0,802,?)""",
                       (self.day,self.day,ledger.stamp()))
            db.executemany("insert into bills values(7,?,?,'S',?,?,?,'','{}')",
                           [('b',self.day,-802,'退款','退款'),('c',self.day,-23,'优惠券结算','退款退优惠券')])
            ledger.record(db,7,'refunds',{self.day:1})
            ledger.record(db,7,'bills',{self.day:2})

    def care(self):
        return ledger.enrich(None,self.folder,7,sales_db=self.main)['care']

    def test_prove_prior_reversal_without_creating_sale_income_or_cost_exemption(self):
        for included in (False,True):
            if included:
                with self.db,self.main:
                    self.db.execute("update cases set amount=825,coupon=23")
                    self.main.execute("update p_ref set cents=825")
            for _ in range(2):
                care=self.care()
                self.assertEqual((care['adjustments'],care['exempt'],care['pendingCostOrders']),({},{},[]))
                self.assertEqual(care['rows'][0][5:7],[802,23])
                self.assertIn('本期仅计退款',care['rows'][0][9])
            for table in ('parts','payment_orders','payment_days'):
                self.assertFalse(self.db.execute('select 1 from '+table).fetchone())
            self.assertFalse(self.main.execute('select 1 from p_sale').fetchone())
            self.assertFalse(ledger.verified_days(self.db,7,'orders'))

    def test_prior_reversal_requires_intact_history_and_both_amounts(self):
        for sql in ("delete from verified_files where kind='archive_fulfilment'",
                    "update archive_receipts set status='已收货'",
                    "update archive_fulfilment set shipped=deal_at",
                    "update archive_lines set mid=8", "update cases set qty=1",
                    "update cases set spec='大'", "update cases set order_amount=803",
                    "update bills set amount=-22 where bid='c'",
                    "delete from source_days where source='refunds'",
                    "insert into payment_terms values(7,'S',0,0,'invalid')",
                    "insert into source_days(mid,source,day,status) select 7,'orders',day,'failed' from archive_lines"):
            with self.subTest(sql=sql):
                # Profit reads a separate transaction, so commit the damage and restore between cases.
                saved = sqlite3.connect(':memory:')
                self.db.backup(saved)
                try:
                    with self.db:self.db.execute(sql)
                    self.assertIn(self.day,self.care()['adjustments'])
                finally:
                    saved.backup(self.db)
                    saved.close()
        with self.main:self.main.execute("insert into p_sale(mid,sn,day) values(7,'S',?)",(self.sold,))
        self.assertIn(self.day,self.care()['adjustments'])

    def test_older_application_must_have_its_own_original_without_claiming_full_day(self):
        def epoch(day,hour):
            return int(dt.datetime.fromisoformat(day).replace(tzinfo=ledger.TZ,hour=hour).timestamp())
        raw=dict(id='R',orderSn='S',afterSalesTitle='退款成功',createdAt=epoch(self.sold,13),
                 closeTime=epoch(self.day,9),goodsSpec='中',goodsNumber=2,afterSalesTypeName='未发货退款',
                 returnCouponAmount=0,refundAmount=802,orderAmount=802)
        with self.db:self.db.execute('update cases set opened=?',(self.sold,))
        self.assertIn(self.day,self.care()['adjustments'])
        with self.main:
            self.main.execute("create table if not exists profit_source(shop,kind,id,data,primary key(shop,kind,id))")
            self.main.execute("insert into profit_source values(7,'refunds','R',?)",(json.dumps(raw),))
        self.assertFalse(self.care()['adjustments'])
        self.assertFalse(self.care()['exempt'])
        self.assertNotIn(self.sold,ledger.verified_days(self.db,7,'refunds'))
        for change in (dict(goodsNumber=1),dict(orderSn='other'),dict(mallId=8),dict(returnCouponAmount=1),
                       dict(createdAt=epoch(self.sold,9))):
            with self.subTest(change=change):
                with self.main:self.main.execute("update profit_source set data=?",(json.dumps(dict(raw,**change)),))
                self.assertIn(self.day,self.care()['adjustments'])
        with self.main:self.main.execute("update profit_source set data=?",(json.dumps(raw),))
        with self.db:self.db.execute("insert into source_days(mid,source,day,status) values(7,'refunds',?,'failed')",
                                    (self.sold,))
        self.assertIn(self.day,self.care()['adjustments'])

    def test_replay_checks_buyer_and_coupon_even_if_combined_sum_matches(self):
        case=dict(self.db.execute("select * from cases").fetchone())
        links={'R':(802,23)}
        fact=refund_stages.classify(self.db,7,[case],{},links,source_db=self.main,archive_before=self.day)['R']
        self.assertEqual((fact['priorQty'],fact['priorDay']),(2,self.sold))
        for changed,expected in [({},set()),({'buyerPaid':803,'platformDiscount':22},{'refund'}),
                                 ({'priorQty':1},{'refund'}),({'priorDay':None},{'refund'}),
                                 ({'priorUnshipped':False},{'refund'}),({'stage':'已收货'},{'refund'})]:
            row=dict(debited=0,invalid=set())
            waived=profit_replay._after_sales(self.folder,7,{self.day:row},[case],links,{},
                                              {'R':dict(fact,**changed)},{})
            self.assertEqual((waived,row['invalid'],row['debited']),(set(),expected,802))

    def test_dispatch_after_refund_is_not_a_terminal_unshipped_reversal(self):
        # The event ordering is known, but the order did eventually ship.
        with self.db:
            self.db.execute("update archive_receipts set status='已发货，退款成功'")
            self.db.execute("update archive_fulfilment set status='已发货，退款成功',shipped=?",
                (str(dt.date.fromisoformat(self.day)+dt.timedelta(days=1))+'T13:00:00+08:00',))
        case=dict(self.db.execute("select * from cases").fetchone())
        fact=refund_stages.classify(self.db,7,[case],{},{'R':(802,23)},source_db=self.main,archive_before=self.day)['R']
        self.assertEqual(fact['stage'],'未发货')
        self.assertIn(self.day,self.care()['adjustments'])


class HistoryList(unittest.TestCase):
    def test_does_not_trigger_export_on_initial_empty_or_partial_list(self):
        page = MagicMock()
        page.url = 'https://mms.pinduoduo.com/orders/exportExcel'
        card = ('订单状态 全部 售后状态 全部 商品ID 全部 订单编号 全部 '
                '拼单成功时间 2025-01-02 00:00 到 2025-01-05 23:59 生成报表时间')
        t = [0]
        page.wait_for_timeout.side_effect = lambda ms: t.__setitem__(0,t[0]+ms/1000)
        page.locator.return_value.inner_text.side_effect = lambda **kw: (
            '暂无数据' if t[0]<1 else '下载报表 生成报表时间' if t[0]<2 else '下载报表 '+card)
        button = MagicMock()
        button.locator.return_value.inner_text.return_value = card
        page.get_by_text.return_value.all.side_effect = lambda: [button] if t[0]>=2 else []
        with patch.object(archive.time,'monotonic',side_effect=lambda: t[0]):
            found = archive.find_export(page,dt.date(2025,1,6))
            self.assertEqual(found,(button,(dt.date(2025,1,2),dt.date(2025,1,5))))
            t[0]=0
            page.locator.return_value.inner_text.side_effect = lambda **kw: '暂无数据'
            page.get_by_text.return_value.all.side_effect = lambda: []
            self.assertIsNone(archive.find_export(page,dt.date(2025,1,6)))
            self.assertTrue(12<=t[0]<20)
            page.locator.return_value.inner_text.side_effect = lambda **kw: '加载失败'
            with self.assertRaises(ValueError):
                archive.find_export(page,dt.date(2025,1,6))
        button.click.assert_not_called()
