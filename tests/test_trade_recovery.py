"""No network calls. Check evidence boundaries and preservation of source amounts."""
import datetime as dt
import json
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
from trade_display import parse,FIELDS
from trade_proof import resolve,overlay
from incremental_profit import confirmed_principal
from refund_links import reconcile


class DailyProof(unittest.TestCase):
    def test_foreign_partial_day_cannot_certify_zero_or_trigger_collection(self):
        from contextlib import closing
        from unittest.mock import patch
        import profit_store
        import test_payment_evidence as fixture
        import trade_display
        import trade_proof

        store=fixture.PaymentEvidence()
        self.addCleanup(store.doCleanups)
        store.setUp()
        store.partial_day(mallId=5,店铺ID=6)
        with closing(profit_store.connect()) as db:
            self.assertNotIn(fixture.A,trade_proof.lookup(db,store.folder,5))
        date=dt.date.fromisoformat(fixture.A)
        with patch.object(trade_display,'portal') as portal:
            with self.assertRaisesRegex(ValueError,'店铺'):
                trade_display.collect(store.folder,None,5,None,date,date)
            portal.assert_not_called()

    def test_missing_is_not_automatically_zero(self):
        raw=dict.fromkeys(FIELDS)
        self.assertIsNone(resolve(raw,'------',0,False,False))
        self.assertIsNone(resolve(raw,'---V--',0,True,True))
        self.assertIsNone(resolve(raw,'------',7,True,False))
        self.assertIsNone(resolve(raw,None,0,True,True))
        info=resolve(raw,'------',None,True,True)
        self.assertFalse(info['complete'])
        self.assertIsNone(info['payload']['payOrdrAmt'])
        self.assertEqual(info['payload']['sucRfOrdrAmt1d'],0)
        info=resolve(dict(raw,payUvRto=0),'---V--',9,True,True)
        self.assertTrue(info['complete'])
        self.assertFalse(info['na'])
        self.assertEqual(info['payload']['payOrdrAmt'],0)

    def test_no_visitor_ratio_and_source_retention(self):
        day='2026-02-01'
        raw=dict.fromkeys(FIELDS)
        info=resolve(raw,'------',0,True,True)
        self.assertTrue(info['na'] and info['complete'])
        self.assertIsNone(info['payload']['payUvRto'])
        report=dict(daily=[dict(day=day,payload=json.dumps(raw))],
                    coverage=[dict(kind='daily',day=day,status='partial')])
        overlay(report,{day:info})
        self.assertEqual(json.loads(report['daily'][0]['original_payload']),raw)
        self.assertIsNone(raw['payOrdrAmt'])
        self.assertEqual(report['coverage'][0]['source_status'],'partial')
        self.assertEqual(report['coverage'][0]['status'],'complete')

    def test_table_requires_exact_date_window(self):
        lo=dt.date(2025,12,31)
        hi=dt.date(2026,1,1)
        rows=[('01-01','VVVV--'),('12-31','------')]
        self.assertEqual(parse(rows,lo,hi)[str(lo)],'------')
        for invalid in [rows[:1],rows[:1]*2,[rows[0],('12-31','VVV???')]]:
            with self.assertRaises(ValueError):
                parse(invalid,lo,hi)

    def test_cross_day_proof_invalidated_on_conflict(self):
        cache=dict(principal_orders={'a':Counter({('2026-02-01',100):1})})
        row=dict(sn='a',status='退款成功',cents=100,day='2026-02-01')
        self.assertEqual(confirmed_principal(cache,[row]),{'a'})
        for changed in [[row,row],[dict(row,conflict=True)],[dict(row,cents=99)]]:
            self.assertFalse(confirmed_principal(cache,changed))

    def test_ambiguous_charge_dates_are_not_confirmed(self):
        a,b='2026-03-01','2026-03-02'
        claims=[dict(sn='a',day=a,ref=i,status='退款成功',amount=100,coupon=0) for i in range(2)]
        rows=[dict(sn='a',day=d,kind='退款',detail='退款',bid=d,amount=-100) for d in (a,b)]
        self.assertTrue(all(x[0] is None for x in reconcile(claims,rows,{a,b}).values()))
