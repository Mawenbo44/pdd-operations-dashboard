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

    def test_explicit_numeric_zero_is_different_from_not_reported(self):
        for value in (0,'0',0.0):
            self.assertEqual(order_evidence.money({'x':value},'x'),0)
        for value in (None,'','--','-'):
            self.assertIsNone(order_evidence.money({'x':value},'x'))
