"""Synthetic variant picker observations only."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import buyer_samples as buyer
import sku_intelligence as intel


def example():
    return dict(mid=41,goodsId='800001',title='纯白砂糖4斤或2斤',store='样例店',
                listPrice=600,checked=ledger.stamp(),variants=[
        dict(sku='4斤装',selected='4斤装',price=1000,recheckedPrice=1000,quantity=1,
             conditions='两件有优惠',salesText='已拼1.2万+斤',tagOption='4斤装',recheckedTag='已拼1.2万+斤'),
        dict(sku='2斤装',selected='2斤装',price=600,recheckedPrice=600,quantity=1,conditions='两件有优惠')])


class Buyer(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder=Path(self.tmp.name)
        self.db=ledger.connect(self.folder)
        self.addCleanup(self.db.close)

    def test_preserve_scope_unit_and_lower_bound(self):
        r=example()
        r.update(extraneous='unrelated',url='https://invalid.example')
        buyer.save(self.db,41,r)
        buyer.save(self.db,41,r)
        self.assertEqual(buyer.read(self.folder,42)['rows'],[])
        raw=self.db.execute('select report from buyer_quotes').fetchone()[0]
        self.assertNotIn('unrelated',raw)
        self.assertNotIn('invalid.example',raw)
        view=intel.build(self.folder,41)
        self.assertEqual(view['summary']['buyer'],2)
        self.assertEqual(view['summary']['dated'],0)
        large,small=view['tracks']
        self.assertEqual((large['price'],large['perJin'],large['listPrice']),(1000,250,600))
        self.assertEqual((large['sales'],large['grade'],large['salesUnit']),(12000,'S','斤'))
        self.assertEqual(large['url'],buyer.URL+'800001')
        self.assertTrue(large['salesLower'])
        self.assertIsNone(large['delta'])
        self.assertFalse(large['comparable'])
        self.assertIsNone(small['sales'])
        self.assertEqual(small['grade'],'D')
        self.assertIn('已切换核实 2 个规格',view['advice'][0]['message'])
        note=intel.assistant_note(self.folder,41)
        self.assertIn('今日核验 2 个规格',note)
        for token in ('4斤装','样例店','800001','1.2万'):
            self.assertNotIn(token,note)

    def test_wrong_option_missing_repeat_or_invalid_unit_refused(self):
        for wrong in [dict(selected='2斤装'),dict(quantity=True),dict(quantity=2),dict(price=0),
                      dict(recheckedPrice=999),dict(tagOption='2斤装'),dict(recheckedTag=''),
                      dict(salesText='本店已拼2万+斤'),dict(salesText='已拼100+单'),
                      dict(conditions='收货地址'),dict(conditions='https://bad.example')]:
            r=example()
            r['variants'][0].update(wrong)
            with self.assertRaises(ValueError):
                buyer.save(self.db,41,r)
        with self.assertRaises(ValueError):
            buyer.save(self.db,42,example())
        self.assertEqual(buyer.read(self.folder,41)['state'],'missing')

    def test_snapshot_conflict_tamper_and_expiry(self):
        with patch.object(ledger,'stamp',return_value='2026-01-01T08:00:00+08:00'):
            r=example()
            buyer.save(self.db,41,r)
            with self.assertRaises(ValueError):
                buyer.save(self.db,41,dict(r,listPrice=501))
            self.assertEqual(buyer.read(self.folder,41)['rows'][0]['listPrice'],600)
        with patch.object(ledger,'stamp',return_value='2026-01-02T08:00:00+08:00'):
            self.assertEqual(buyer.read(self.folder,41)['state'],'stale')
        with patch.object(ledger,'stamp',return_value='2026-04-01T08:00:00+08:00'):
            self.assertEqual(buyer.read(self.folder,41)['rows'],[])
        with patch.object(ledger,'stamp',return_value='2026-01-02T08:00:00+08:00'):
            r['variants'][0]['selected']='2斤装'
            with self.db:
                self.db.execute('update buyer_quotes set report=?',(json.dumps(r),))
            self.assertEqual(buyer.read(self.folder,41)['state'],'unavailable')
            self.assertEqual(buyer.read(self.folder,41)['rows'],[])

    def test_missing_database_stays_missing(self):
        with tempfile.TemporaryDirectory() as path:
            self.assertEqual(buyer.read(path,41)['state'],'missing')
            self.assertEqual(list(Path(path).iterdir()),[])
