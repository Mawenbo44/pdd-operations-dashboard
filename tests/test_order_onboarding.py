"""Empty, new, legacy and interrupted payment exports need different treatment."""
from contextlib import closing
import csv
import datetime as dt
from pathlib import Path
import sys
from unittest.mock import patch
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import ledger_import, order_evidence
import payment_evidence, payment_export
import profit_import
import serve_dashboard as server
import test_payment_evidence as synthetic


class Onboarding(unittest.TestCase):
    def setUp(self):
        f=self.f=synthetic.PaymentEvidence()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.root=f.folder
        self.today=dt.datetime.now(ledger.TZ).date()
        self.days=ledger.dates(self.today-dt.timedelta(days=89),self.today-dt.timedelta(days=1))

    def ready(self):
        root=self.root
        account=dict(status='ready',mall=5,id=root.name)
        with patch.object(server.account_manager,'BASE',root.parent),patch.object(
                server.account_manager,'get',return_value=account):
            return not server.needs_order_refresh(root,self.today)

    def test_zero_order_file_requires_payment_columns_and_independent_zero_daily(self):
        report=self.root/'empty.csv'
        for missing in ['支付时间','用户实付金额(元)','平台优惠折扣(元)',None]:
            with report.open('w',encoding='utf-8-sig') as stream:
                csv.writer(stream).writerow([k for k in payment_export.FIELDS if k!=missing])
            orders,covered=profit_import.read_order_report(report)
            self.assertEqual(orders,[])
            self.assertIs(covered,missing is None)
        ledger_import.order_snapshot(self.root,5,orders,synthetic.A,synthetic.B,payments=covered)
        self.assertTrue(all(self.f.proof()[d]['verified'] for d in (synthetic.A,synthetic.B)))
        self.f.daily(synthetic.A,1,'0.01')
        self.assertFalse(self.f.proof()[synthetic.A]['verified'])
        self.assertTrue(self.f.proof()[synthetic.B]['verified'])

    def test_repair_detects_lost_payment_history_without_challenging_other_shops(self):
        lo,hi=self.days[0],self.days[-1]
        ledger_import.order_snapshot(self.root,5,[],lo,hi,payments=True)
        self.assertTrue(self.ready())
        with closing(ledger.connect(self.root)) as db:
            with db:db.execute("update payment_days set mid=8 where day=?",(hi,))
            self.assertFalse(self.ready())
            with db:db.execute("update payment_days set mid=5")
            self.assertTrue(self.ready())
            with db:db.execute("update payment_days set paid_n=3 where day=?",(lo,))
            self.assertFalse(self.ready())
            with db:db.execute("update payment_days set paid_n=0")
            self.assertTrue(self.ready())
            with db:db.execute("update payment_days set checked=day where day=?",(hi,))
            self.assertFalse(self.ready())
            ledger.mark(self.root,5,'order_request','pending','')
            self.assertTrue(self.ready()) # Do not issue a second request during the platform interval.

    def test_retry_old_fallback_until_custom_payment_fields_arrive(self):
        ledger_import.order_snapshot(self.root,5,[],self.days[0],self.days[-1],payments=False)
        ledger.mark(self.root,5,'payment_export','unavailable','')
        self.assertFalse(self.ready())
        ledger_import.order_snapshot(self.root,5,[],self.days[0],self.days[-1],payments=True)
        self.assertTrue(self.ready())

    def test_mixed_export_requires_reimport_even_when_all_amounts_and_counts_match(self):
        from order_windows import missing_coverage
        lo,hi=self.days[0],self.days[-1]
        row=dict(synthetic.order('a',lo,lo,income='12'),**{'商品总价(元)':'12','邮费(元)':'1',
                 '店铺优惠折扣(元)':'1','多多支付立减金额(元)':'0'})
        def save():
            ledger_import.order_snapshot(self.root,5,[row],lo,hi,payments=True)
        save()
        self.assertTrue(self.ready())
        with closing(ledger.connect(self.root)) as db:
            old=dt.datetime.fromisoformat(db.execute('select checked from parts').fetchone()[0])
            early=(old-dt.timedelta(seconds=1)).isoformat()
            for tables in [('parts',),('payment_orders',),('payment_terms',),
                           ('parts','payment_orders','payment_terms'),('orders',)]:
                with self.subTest(tables=tables):
                    with db:
                        for name in tables:
                            if name=='orders':
                                db.execute("update source_days set stamp=? where source='orders' and day=?",(early,lo))
                            else:
                                db.execute(f'update {name} set checked=? where mid=5',(early,))
                    self.assertFalse(self.ready())
                    save()
                    self.assertTrue(self.ready())
                    self.assertEqual(db.execute('select o.buyer,o.platform,o.income,p.received,t.freight,t.discount '
                        'from parts p join payment_orders o using(mid,sn) join payment_terms t using(mid,sn)'
                        ).fetchall()[0][:],(1000,200,1200,1200,100,100))
            with db:
                db.execute("update parts set checked=? where mid=5",(early,))
            ledger.mark(self.root,5,'order_request','pending','')
            self.assertTrue(self.ready())  # respect the existing export cooldown
            self.assertTrue(missing_coverage(self.root,5,self.today))  # but do not claim coverage

    def test_standalone_lines_record_the_original_observation_not_commit_time(self):
        lo,hi=self.days[0],self.days[-1]
        received=f'{self.today}T00:00:01+08:00'
        written=f'{self.today}T00:00:03+08:00'
        with patch.object(order_evidence,'stamp',return_value=received),patch.object(
                ledger,'stamp',return_value=written):
            order_evidence.persist(self.root,order_evidence.parts,5,[synthetic.order('a',lo,lo)],lo,hi)
        with closing(ledger.connect(self.root,True)) as db:
            clocks=db.execute("""select p.checked,s.stamp,s.attempt from parts p join source_days s
                        using(mid,day) where p.mid=5 and s.source='orders'""").fetchone()
            self.assertEqual(clocks[:],(received,received,written))

    def test_only_recheck_the_correct_shop_and_the_recoverable_order_window(self):
        lo,hi=self.days[0],self.days[-1]
        before=str(self.today-dt.timedelta(days=90))
        self.enterContext(patch.object(ledger,'stamp',return_value=f'{self.today}T12:00:00+08:00'))
        rows=[synthetic.order('a',lo,lo), synthetic.order('b',before,before),
              synthetic.order('c',str(self.today),str(self.today))]
        ledger_import.order_snapshot(self.root,5,rows,lo,hi,payments=True)
        with closing(ledger.connect(self.root)) as db:
            with db:
                db.execute("insert into payment_terms values(6,'a',1,1,'other-shop')")
                db.execute("update parts set checked='open' where sn='c'")
                db.execute("update parts set checked='expired' where sn='b'")
            self.assertTrue(self.ready())  # no terms in this older format, and no full day at either edge
            with db:
                db.execute("update payment_orders set deal_at=? where sn='b'",(before+'T23:59:59+08:00',))
            self.assertFalse(self.ready())  # the same report can still recover this pre-window receipt
            ledger_import.order_snapshot(self.root,5,[rows[0],dict(rows[1],订单成交时间=before+' 23:59:59'),
                                         rows[2]],lo,hi,payments=True)
            self.assertTrue(self.ready())

    def test_split_data_on_unchanged_day_reimported_after_rolling_count_shift(self):
        import order_windows
        lo,hi=self.days[0],self.days[-1]
        row=synthetic.order('a',lo,lo,income='12')
        ledger_import.order_snapshot(self.root,5,[row],lo,hi,payments=True)
        with closing(ledger.connect(self.root)) as db,db:
            db.execute("update parts set checked='old'")
        self.assertFalse(self.ready())
        # A rolling count shift may only fix a day whose complete export matches the daily.
        with patch.object(order_windows,'_daily',return_value={lo:(1,1200)}):
            self.assertTrue(order_windows.outside_count(self.root,5,[row],lo,hi,2))
        self.assertTrue(self.ready())
        with closing(ledger.connect(self.root)) as db:
            self.assertNotEqual(db.execute('select checked from parts').fetchone()[0],'old')
            with db:db.execute("delete from source_days where source='payments' and day=?",(lo,))
        self.assertFalse(self.ready())
        with patch.object(order_windows,'_daily',return_value={lo:(1,1200)}):
            self.assertTrue(order_windows.outside_count(self.root,5,[row],lo,hi,2))
        self.assertTrue(self.ready())

    def test_rolling_shift_cannot_repair_mixed_observations_against_an_unverified_day(self):
        import order_windows
        lo,hi=self.days[0],self.days[-1]
        row=synthetic.order('a',lo,lo,income='12')
        ledger_import.order_snapshot(self.root,5,[row],lo,hi,payments=True)
        with closing(ledger.connect(self.root)) as db,db:
            db.execute("update parts set checked='old'")
        with patch.object(order_windows,'_daily',return_value={}):
            self.assertTrue(order_windows.outside_count(self.root,5,[row],lo,hi,2))
        self.assertFalse(self.ready())
        with patch.object(order_windows,'_daily',return_value={lo:(1,1199)}),self.assertRaises(ValueError):
            order_windows.outside_count(self.root,5,[row],lo,hi,2)
        self.assertFalse(self.ready())
        with closing(ledger.connect(self.root,True)) as db:
            self.assertEqual(db.execute('select received,checked from parts').fetchone()[:],(1200,'old'))

    def test_incomplete_export_cannot_recertify_old_shipping_and_discount(self):
        lo,hi=self.days[0],self.days[-1]
        row=dict(synthetic.order('a',lo,lo,income='12'),**{'商品总价(元)':'12','邮费(元)':'1',
                 '店铺优惠折扣(元)':'1','多多支付立减金额(元)':'0'})
        def save(r):
            ledger_import.order_snapshot(self.root,5,[r],lo,hi,payments=True)
        save(row)
        with closing(ledger.connect(self.root)) as db:
            with db:db.execute("update payment_terms set checked='previous'")
            for key in ('邮费(元)','店铺优惠折扣(元)'):
                save(dict(row,**{key:'--'}))
                self.assertEqual(db.execute('select freight,discount,checked from payment_terms').fetchone()[:],
                                 (100,100,'previous'))
                self.assertFalse(self.ready())
            save(row)
            self.assertTrue(self.ready())

    def test_missing_first_71_days_and_deleted_manifests_are_recoverable(self):
        from order_windows import missing_coverage
        def missing():return missing_coverage(self.root,5,self.today)
        ledger_import.order_snapshot(self.root,5,[],self.days[71],self.days[-1],payments=True)
        self.assertTrue(missing())
        self.assertFalse(self.ready())
        ledger.mark(self.root,5,'order_request','pending','')
        self.assertTrue(self.ready())  # A request cannot be submitted yet.
        self.assertTrue(missing())     # Nor can the job report complete coverage.
        ledger_import.order_snapshot(self.root,5,[],self.days[0],self.days[-1],payments=True)
        self.assertFalse(missing())
        with closing(ledger.connect(self.root)) as db:
            with db:db.execute("delete from source_days where mid=5 and source='payments' and day=?",(self.days[4],))
            self.assertTrue(missing())
        ledger_import.order_snapshot(self.root,5,[],self.days[0],self.days[-1],payments=True)
        self.assertFalse(missing())
        self.assertTrue(missing_coverage(self.root,6,self.today))

    def test_quick_sync_only_retries_known_read_timeouts_after_cooldown(self):
        root=self.root
        account=dict(status='ready',mall=5,id=root.name)
        self.enterContext(patch.object(server.account_manager,'BASE',root.parent))
        self.enterContext(patch.object(server.account_manager,'get',return_value=account))
        ledger_import.order_snapshot(root,5,[],self.days[71],self.days[-1],payments=True)
        def runs(full=False,today_only=False):
            with (patch.object(server,'run_stage') as stage,patch.object(server,'update'),patch.object(server,'finish')):
                server._run_stages(full,today_only,str(root),'测试',None,None)
                return [c.args[0][0] for c in stage.call_args_list].count('profit-refresh')
        past=(dt.datetime.now(ledger.TZ)-dt.timedelta(minutes=7)).isoformat()
        def mark(status,note='',mid=5):
            with closing(ledger.connect(root)) as db,db:
                db.execute("insert or replace into source_state values(?,'order_export',?,?,?)",(mid,status,past,note))
        mark('read_timeout',mid=6)
        self.assertFalse(runs())
        for value in ('等待平台生成报表超时','下载订单文件超时','检查订单查询授权或平台限频未通过'):
            mark('error','官方订单报表：'+value+'。')
            self.assertFalse(runs())
        mark('error','官方订单报表：核对全店订单列表笔数超时。')
        self.assertEqual(runs(),1)
        ledger.mark(root,5,'order_export','read_timeout','')
        self.assertFalse(runs())
        mark('read_timeout')
        self.assertEqual(runs(),1)
        self.assertFalse(runs(today_only=True))
        self.assertFalse(runs(full='review'))
        ledger.mark(root,5,'order_request','ok','')
        self.assertFalse(runs())
        with closing(ledger.connect(root)) as db,db:
            db.execute("delete from source_state where source='order_request'")
        ledger_import.order_snapshot(root,5,[],self.days[0],self.days[-1],payments=True)
        self.assertFalse(runs())

    def test_explicit_numeric_zero_is_different_from_not_reported(self):
        for value in (0,'0',0.0):
            self.assertEqual(order_evidence.money({'x':value},'x'),0)
        for value in (None,'','--','-'):
            self.assertIsNone(order_evidence.money({'x':value},'x'))
