from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import order_evidence
import discount_evidence as discounts


class DiscountEvidence(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db=ledger.connect(root.name)
        self.addCleanup(self.db.close)
        order_evidence.init(self.db)
        self.day='2026-11-01'
        with self.db:
            self.db.execute("insert into parts(mid,sn,day,line,total,paid,platform,received) values(1,'test',?,1,145,100,20,120)",(self.day,))

    def test_discount_sources_replayed_changed_and_cross_shop(self):
        args=(self.db,1,self.day,1,120)
        self.assertIsNone(discounts.proof(*args))
        discounts.init(self.db)
        data=discounts.parse([('0.07','满2件打9.5折'),('0.18','商家营销优惠')])
        save=(self.db,1,'test',self.day,145,120)
        for _ in range(2):discounts.save(*save,data)
        self.assertEqual(discounts.proof(*args)['marketingDiscount'],18)
        self.assertFalse(discounts.targets(self.db,1,{self.day}))
        with self.assertRaises(ValueError):discounts.save(*save,dict(data,multi=8))
        with self.assertRaises(ValueError):discounts.save(*save,dict(data,marketing=17,multi=8))
        with self.assertRaises(ValueError):discounts.save(self.db,2,*save[2:],data)
        with self.assertRaises(ValueError):discounts.parse([('0.25','其他')])
        with self.db:self.db.execute('update parts set total=146')
        self.assertIsNone(discounts.proof(*args))
