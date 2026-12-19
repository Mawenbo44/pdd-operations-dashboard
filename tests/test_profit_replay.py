"""A balanced calculation can still be wrong. Only synthetic, shop-scoped inputs."""
import csv
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import cost_book
import merchant_console
import profit_store
import test_ledger_integrity


class Replay(unittest.TestCase):
    def setUp(self):
        self.fixture=test_ledger_integrity.LedgerIntegrity()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.f=self.fixture.f

    def read(self):
        return self.fixture.read()[self.f.a]

    def test_zero_ad_debit_is_an_observed_line_not_a_missing_charge(self):
        import ad_ledger, business_ledger as ledger, datetime as dt
        f=self.f
        d=dt.date.fromisoformat(f.a)
        cells=[f.a.replace('-','/')+' 14:30:00','zero','现金','支出','0.00','','推广支出']
        for _ in range(2):
            ad_ledger.save(f.ledger,1,d,d,[cells],1)
            self.assertEqual(ledger.ad_days(f.ledger,1)[f.a]['unknown'],0)
            row=self.read()
            self.assertEqual((row['profitConfirmed'],row['profit'],row['spend'],row['accounting']['replay']),
                             (True,500,0,'verified'))
        self.assertEqual(f.ledger.execute('select count(*) from ad_flow').fetchone()[0],1)
        with self.assertRaises(ValueError):ad_ledger.save(f.ledger,1,d,d,[],0)
        with self.assertRaises(ValueError):ad_ledger.normalize(cells[:4]+['0.01']+cells[5:])
        for amount,direction in ((None,'支出'),(1,'支出'),(0,'收入'),(0,None),(-1,'支出')):
            with self.subTest(amount=amount,direction=direction):
                with f.ledger:f.ledger.execute('update ad_flow set amount=?,direction=?',(amount,direction))
                self.assertIsNone(self.read()['profit'])
                self.assertTrue(self.fixture.shop.days[f.b]['profitConfirmed'])

    def test_zero_and_paid_ad_debits_reconcile_together_without_changing_the_charge(self):
        import ad_ledger, business_ledger as ledger, datetime as dt
        f=self.f
        d=dt.date.fromisoformat(f.a)
        at=f.a.replace('-','/')+' 14:30:00'
        cells=[[at,ref,'现金','支出',amount,'','推广支出'] for ref,amount in [('zero','0.00'),('paid','-0.01')]]
        ad_ledger.save(f.ledger,1,d,d,cells,2)
        self.assertIsNone(self.read()['profit'])
        with f.ledger:
            f.ledger.execute("update promotion_report set amount=1 where mid=1 and day=?",(f.a,))
        self.assertEqual(ledger.ad_days(f.ledger,1)[f.a]['cash'],1)
        row=self.read()
        self.assertEqual((row['profit'],row['spend'],row['accounting']['replay']),(499,1,'verified'))

    def test_fee_revision_cannot_silently_disappear_or_flip_sign(self):
        f=self.f
        f.bill('charge',f.a,-30,'技术服务费','技术服务费','技术服务费-技术服务费')
        f.bill('credit',f.a,12,'技术服务费','技术服务费返还','技术服务费返还')
        self.assertEqual(self.read()['profit'],482)
        with f.db:
            profit_store.save_fee(f.db,1,f.a,dict(kind='fee',amount='-0.02',revision=0,memo='样本'),'test')
        self.assertEqual(self.read()['profit'],502)
        for change in ('update p_fee set cents=2','delete from p_fee'):
            with self.subTest(change=change):
                with f.db:f.db.execute(change)
                row=self.read()
                self.assertFalse(row['profitConfirmed'])
                self.assertIsNone(row['profit'])
                self.assertIn('平台净费用',row['profitPendingReason'])
                self.assertTrue(self.fixture.shop.days[f.b]['profitConfirmed'])
        with f.db:
            f.db.execute('insert into p_fee values(1,?,-2)',(f.a,))
            profit_store.save_fee(f.db,1,f.a,dict(kind='feeUndo',revision=1,memo='撤销'),'test')
        self.assertEqual(self.read()['profit'],482)

    def test_cost_components_cannot_lose_a_fixed_charge_despite_balanced_formula(self):
        f=self.f
        rate=cost_book.make_rate(dict(parts=dict(purchase='5',freight='1.01',pack='0',labor='0',other='0'),
                                      once=['freight']))
        with f.db:
            cost_book.persist(f.db,1,[[['2',f.a],dict(unit=500,fixed=0),rate]],'set','合成',{})
        self.assertEqual(self.read()['profit'],399)
        with f.db:
            f.db.execute('update p_cost_detail set body=?',(json.dumps(dict(rate,fixed=100)),))
        row=self.read()
        self.assertIsNone(row['profit'])
        self.assertFalse(row['profitConfirmed'])
        self.assertIn('商品成本',row['profitPendingReason'])
        self.assertIsNone(row['cost'])
        self.assertIsNone(self.fixture.shop.items['a'][11])
        self.assertIsNone(self.fixture.shop.items['a'][19])
        self.assertIn('复算',self.fixture.shop.items['a'][17])
        self.assertIn('复算',row['audit'])
        summary=merchant_console.fetch(f.root,1,'合成','summary')
        self.assertEqual(summary['inspection']['replayConflicts'],1)
        self.assertTrue(any(r[:2]==[f.a,'明细复算'] for r in summary['reconciliation']['rows']))
        self.assertTrue(any('复算' in r['title'] for r in summary['signals']))
        self.assertTrue(self.fixture.shop.days[f.b]['profitConfirmed'])
        self.assertEqual(json.loads(f.db.execute('select body from p_cost_detail').fetchone()[0])['fixed'],100)

    def test_offsetting_errors_and_a_balanced_wrong_profit_are_withheld_everywhere(self):
        f=self.f
        original=merchant_console.day_model
        def altered(*args,**kwargs):
            row=original(*args,**kwargs)
            if row['day']==f.a:
                row.update(cost=row['cost']+1,fee=row['fee']-1, beforeCost=row['beforeCost']+1)
            return row
        with patch.object(merchant_console,'day_model',altered):
            day=self.read()
            self.assertFalse(day['profitConfirmed'])
            self.assertIsNone(day['beforeCost'])
            self.assertIsNone(day['profit'])
            self.assertEqual(day['accounting']['replay'],'conflict')
            self.assertEqual({s['domain'] for s in day['accounting']['stops']},{'cost','cash'})
            self.assertTrue(all(s['kind']=='conflict' for s in day['accounting']['stops']))
            api=lambda section: merchant_console.fetch(f.root,1,'合成店铺',section,window=(f.a,f.a))
            self.assertIsNone(api('decisions')['totals']['current']['profit'])
            with zipfile.ZipFile(io.BytesIO(api('export'))) as archive:
                rows=csv.DictReader(io.StringIO(archive.read('01 经营日报.csv').decode('utf-8-sig')))
                entry=next(r for r in rows if r['日期']==f.a)
                self.assertEqual(entry['经营利润（元）'],'')
                self.assertIn('复算',entry['核对事项'])
        self.assertEqual(self.read()['profit'],500)

    def test_swapped_cents_between_two_orders_are_not_a_verified_total(self):
        f=self.f
        with f.db,f.ledger:
            f.db.execute('delete from p_sale')
            f.db.execute('delete from p_cost')
            f.ledger.execute('delete from parts')
        self.fixture.shop.sale_rows([('a',1000,1000),('b',1000,1000)])
        with f.ledger:f.ledger.execute('update parts set platform=60,total=1000')
        self.assertEqual(self.read()['profit'],1000)
        actual=cost_book.Rates.sale_cost
        def changed(book,sn,*args,**kwargs):
            amount,waived=actual(book,sn,*args,**kwargs)
            return amount+{'a':1,'b':-1}[sn],waived
        with patch.object(cost_book.Rates,'sale_cost',changed):
            row=self.read()
            self.assertIsNone(row['profit'])
            self.assertEqual(row['accounting']['replay'],'conflict')
            for item in self.fixture.shop.items.values():
                self.assertIsNone(item[11])
                self.assertIsNone(item[19])
        self.assertEqual(self.read()['profit'],1000)

    def test_malformed_price_version_is_local_even_without_a_change_log(self):
        f=self.f
        parts=dict(purchase=500,freight=0,pack=0,labor=0,other=0)
        with f.db:cost_book.schema(f.db)
        for body in ('{', '["500"]', json.dumps(dict(unit=500,fixed=0,parts=parts)),
                     json.dumps(dict(unit=500,fixed=0,once=['freight'])),
                     json.dumps(dict(unit=500,fixed=0,anchor=['a'])),
                     json.dumps(dict(unit=500,fixed=0,parts=parts,once=None))):
            with self.subTest(body=body):
                with f.db:
                    f.db.execute("insert or replace into p_cost_detail values(1,'2',?,?)",(f.a,body))
                days=self.fixture.read()
                self.assertIsNone(days[f.a]['profit'])
                self.assertEqual(days[f.a]['accounting']['replay'],'conflict')
                self.assertTrue(days[f.b]['profitConfirmed'])
                with self.assertRaises(ValueError):cost_book.Rates.from_db(f.db,1)
                self.assertEqual(f.db.execute('select body from p_cost_detail').fetchone()[0],body)

    def test_orphan_price_detail_must_shadow_the_older_base_without_a_journal(self):
        f=self.f
        with f.db:
            cost_book.schema(f.db)
            f.db.execute("update p_cost set since='2001-01-01' where mid=1 and sku='2'")
            f.db.execute("insert into p_cost_detail values(1,'2',?,?)",(f.a,'{'))
        days=self.fixture.read()
        self.assertIsNone(days[f.a]['profit'])
        self.assertIsNone(days[f.a]['cost'])
        self.assertTrue(days[f.b]['profitConfirmed'])
        with self.assertRaises(ValueError):cost_book.Rates.from_db(f.db,1)
        with f.db:f.db.execute("delete from p_cost_detail where mid=1")
        self.assertEqual(self.read()['profit'],500)

    def test_unknown_price_date_cannot_sort_behind_the_valid_version(self):
        f=self.f
        with f.db:
            f.db.execute("insert into p_cost(mid,sku,since,cents) values(1,'2','bad-date',1)")
            f.db.execute("insert into p_cost(mid,sku,since,cents) values(2,'2',null,1)")
        days=self.fixture.read()
        self.assertIsNone(days[f.a]['profit'])
        self.assertIsNone(days[f.a]['cost'])
        self.assertTrue(days[f.b]['profitConfirmed'])
        with self.assertRaises(ValueError):cost_book.Rates.from_db(f.db,1)
        with f.db:f.db.execute("delete from p_cost where mid=1 and since='bad-date'")
        self.assertEqual(self.read()['profit'],500)

    def test_broken_order_and_link_isolate_the_affected_sale_without_price_fallback(self):
        f=self.f
        with f.db:cost_book.schema(f.db)
        for table,sql,body in (
            ('p_cost_order',"insert into p_cost_order values(1,'a',?)",'{'),
            ('p_cost_order',"insert into p_cost_order values(1,'a',?)",'{"dispatch":false}'),
            ('p_cost_order',"insert into p_cost_order values(1,'a',?)",
             json.dumps(dict(qty=1,sku='2',day=f.a,total=True))),
            ('p_cost_policy',"insert into p_cost_policy values(1,'supplementLink','1','all',?)",'[]'),
            ('p_cost_policy',"insert into p_cost_policy values(1,'supplementLink','1','all',?)",'{"denomination":true}')):
            with self.subTest(table=table,body=body):
                with f.db:f.db.execute(sql,(body,))
                days=self.fixture.read()
                self.assertEqual((days[f.a]['profit'],days[f.a]['accounting']['replay']),(None,'conflict'))
                self.assertIsNone(self.fixture.shop.items['a'][11])
                self.assertTrue(days[f.b]['profitConfirmed'])
                self.assertEqual(f.db.execute(f"select body from {table} where mid=1").fetchone()[0],body)
                with self.assertRaises(ValueError):cost_book.Rates.from_db(f.db,1)
                with f.db:f.db.execute(f'delete from {table}')
        self.assertEqual(self.read()['profit'],500)

    def test_unrelated_invalid_cost_rules_and_other_stores_do_not_veto_a_single_sku(self):
        f=self.f
        with f.db:
            cost_book.schema(f.db)
            f.db.execute("insert into p_cost_order values(1,'other','not-json')")
            f.db.execute("insert into p_cost_order values(2,'a','bad')")
            f.db.execute("insert into p_cost_policy values(1,'bundleFees','shop',?,'{')",(f.a,))
            f.db.execute("insert into p_cost_policy values(1,'supplementLink','99','all','{')")
            f.db.execute("insert into p_cost_log(mid,changes) values(2,'{')")
        self.assertEqual(self.read()['profit'],500)

    def test_unreadable_cost_history_never_attests_orders_or_blocks_a_no_order_day(self):
        f=self.f
        for body in ('{','null','[[]]','[[[[]],null,{}]]'):
            with self.subTest(body=body):
                with f.db:
                    cost_book.schema(f.db)
                    f.db.execute("delete from p_cost_log")
                    f.db.execute("insert into p_cost_log(mid,changes,impact) values(1,?,'{}')",(body,))
                days=self.fixture.read()
                self.assertIsNone(days[f.a]['profit'])
                self.assertFalse(days[f.a]['profitConfirmed'])
                self.assertEqual(days[f.a]['accounting']['replay'],'conflict')
                self.assertIsNone(self.fixture.shop.items['a'][11])
                self.assertEqual((days[f.b]['profit'],days[f.b]['profitConfirmed']),(0,True))
                self.assertEqual(f.db.execute("select changes from p_cost_log").fetchone()[0],body)
                with self.assertRaises(ValueError):cost_book.handle(f.root,1)

    def test_inconsistent_release_state_blocks_only_its_own_profit(self):
        import profit_replay
        f=self.f
        original=profit_replay.ClosedDays.compare
        def drift(book,row):
            original(book,row)
            if row['day']==f.a:row['accounting']['replay']='conflict'
        with patch.object(profit_replay.ClosedDays,'compare',drift):
            info=merchant_console.build(f.root,1,'合成店')[0]
        days={r['day']:r for r in info['days']}
        row=days[f.a]
        self.assertEqual((row['income'],row['profit'],row['profitConfirmed']),(1000,None,False))
        self.assertIsNone(row['beforeCost'])
        self.assertNotIn('reference',row['accounting'])
        self.assertTrue(row['profitPendingReason'])
        self.assertTrue(days[f.b]['profitConfirmed'])
        self.assertEqual(info['inspection']['replayConflicts'],1)

    def test_one_changed_rate_cannot_damage_the_whole_shop(self):
        f=self.f
        rate=cost_book.make_rate(dict(parts=dict(purchase='5',freight='1.01',pack='0',labor='0',other='0'),
                                      once=['freight']))
        with f.db:
            cost_book.persist(f.db,1,[[['2',f.a],dict(unit=500,fixed=0),rate]],'set','合成',{})
            f.db.execute('update p_cost set cents=cents-1')
        days=self.fixture.read()
        self.assertIsNone(days[f.a]['profit'])
        self.assertTrue(days[f.b]['profitConfirmed'])
        self.assertIn('商品成本',days[f.a]['profitPendingReason'])
        self.assertFalse(any(s['kind']=='owner' for s in days[f.a]['accounting']['stops']))
        self.assertIsNone(self.fixture.shop.items['a'][19])
        self.assertEqual(f.db.execute('select cents from p_cost').fetchone()[0],499)

    def test_claim_day_posting_day_and_care_day_are_distinct(self):
        f=self.f
        f.case('r',f.a,300,20)
        import detail_store
        detail_store.save_daily(f.db,1,[dict(stateDate=f.a,payOrdrAmt=9.4,payOrdrCnt=1,
            sucRfOrdrAmt1d=2.8,sucRfOrdrCnt1d=1,payOrdrUsrCnt=1,payUvRto=.1)])
        f.bill('pay',f.b,-280)
        f.coupon('coupon',f.b,-20)
        with f.ledger:f.ledger.execute("update cases set kind='退货退款'")
        with f.db:f.db.execute("update p_ref set kind='退货退款'")
        import aftercare
        record=f.ledger.execute('select * from cases').fetchone()
        aftercare.save(f.root,1,dict(action='post',ref='r',signature=aftercare.signature(record),
                                     revision=0,day=f.c,recovery=120,extra=35))
        days=self.fixture.read()
        self.assertEqual([days[d]['profit'] for d in (f.a,f.b,f.c)],[220,-20,85])
        self.assertTrue(all(days[d]['accounting']['replay']=='verified' for d in f.days))
        self.assertEqual(days[self.fixture.shop.data['today']]['accounting']['replay'],'open')
