from pathlib import Path
import datetime as dt
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import archived_orders as historical

class ArchivedOrders(unittest.TestCase):
    def setUp(self):
        self.first=dt.date(2026,9,15)
        self.sample={'订单号':'A1\t','商品id':'58','样式ID':'880','商品规格':'小号',
                     '商品数量(件)':'2\t','订单成交时间':'2026-09-12 11:21:23'}
        self.wanted={'A1':[('小号',2),('小号',1)]}

    def test_exact_order_and_all_specs_required(self):
        self.assertEqual(historical.select([self.sample],self.wanted,self.first),
                         {'A1':('2026-09-12','58','880','小号',2)})
        for k,v in [('样式ID',''),('订单号','A2'),('商品数量(件)','1'),('商品规格','中号'),('订单成交时间','2026-10-03')]:
            self.assertEqual(historical.select([{**self.sample,k:v}],self.wanted,self.first),{})
        self.assertEqual(historical.select([self.sample,self.sample],self.wanted,self.first),{})

    def test_verify_every_archived_row_before_linking_or_recording_digest(self):
        import csv
        from contextlib import closing
        import tempfile
        import merchant_exports
        start,end=dt.date(2026,9,12),dt.date(2026,9,13)
        valid={**self.sample,'mallId':'5','订单状态':'已发货','商品':'合成样本','商家实收金额(元)':'12'}
        with tempfile.TemporaryDirectory() as directory,closing(historical.connect(directory)) as db:
            historical.init(db)
            merchant_exports.init(db)
            path=Path(directory)/'archive.csv'
            def save(rows):
                with path.open('w',encoding='utf-8',newline='') as stream:
                    writer=csv.DictWriter(stream,fieldnames=list(valid))
                    writer.writeheader()
                    writer.writerows(rows)
                return historical.save(db,5,path,self.wanted,self.first,start,end)
            for bad in [dict(valid,mallId='6'),dict(valid,订单成交时间='2026-09-11 23:59:59'),
                        dict(valid,订单成交时间='2026-09-13T16:00:00+00:00')]:
                for rows in ([bad],[valid,dict(bad,订单号='other')]):
                    with self.assertRaises(ValueError):
                        save(rows)
                    for table in ('archive_lines','verified_files'):
                        self.assertFalse(db.execute(f'select 1 from {table}').fetchone())
            for _ in range(2):
                self.assertEqual(save([valid]),1)
            self.assertEqual(db.execute('select count(*) from verified_files').fetchone()[0],1)
            self.assertEqual([tuple(r) for r in db.execute('select mid,day,sku from archive_lines')],
                             [(5,str(start),'880')])

    def test_earlier_report_only(self):
        full='拼单成功时间 2026-06-16 03:14 到 2026-09-14 03:14 订单状态 全部 售后状态 全部 商品ID 全部 订单编号 全部'
        self.assertTrue(historical.range_of(full,self.first))
        self.assertIsNone(historical.range_of(full.replace('商品ID 全部','商品ID 123'),self.first))
        self.assertIsNone(historical.range_of(full.replace('2026-09-14','2026-12-14'),self.first))
