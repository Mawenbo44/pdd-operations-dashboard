import csv
import io
import sys
from pathlib import Path
import unittest
import zipfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import merchant_archive as exporter


class MerchantArchive(unittest.TestCase):
    def test_review_scoped_to_export_period(self):
        day='2026-11-01'
        review=dict(fields=['日期','类型'],rows=[[day,'退款'],['2025-01-01','窗口外']])
        report=dict(first=day,today=day,label='示例',days=[],reconciliation=review)
        tables={key:dict(fields=['日期'],rows=[]) for key,_ in exporter.SHEETS}
        with zipfile.ZipFile(io.BytesIO(exporter.package(report,tables))) as z:
            text=z.read('差异明细.csv').decode('utf-8-sig')
            self.assertIn('退款',text)
            self.assertNotIn('窗口外',text)

    def test_precision_and_text(self):
        self.assertEqual(exporter.cell('金额¥',-5),'-0.05')
        self.assertEqual(exporter.cell('金额¥',0),'0.00')
        self.assertEqual(exporter.cell('金额¥',None),'')
        self.assertEqual(exporter.cell('订单号','1234567890123456'),"'1234567890123456")
        self.assertEqual(exporter.cell('备注','  =1+1'),"'  =1+1")
        self.assertEqual(exporter.cell('比例%',0.3875),'38.75%')
        with self.assertRaises(ValueError):exporter.cell('金额¥',15.10)

    def test_scope_and_format(self):
        day='2026-12-11'
        report=dict(first=day,today=day,label='测试商店',days=[dict(day=day,profit=None,gaps=['缺成本'])])
        tables={key:dict(fields=['日期'],rows=[]) for key,_ in exporter.SHEETS}
        tables['items']=dict(fields=['日期','金额¥'],rows=[[day,0],[None,90],['2024-08-07',100]])
        tables['private']=dict(fields=['私有记录'],rows=[['其他数据']])
        with zipfile.ZipFile(io.BytesIO(exporter.package(report,tables))) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(len(z.namelist()),len(exporter.SHEETS)+2)
            rows=list(csv.reader(io.StringIO(z.read('02 成交订单.csv').decode('utf-8-sig'))))
            self.assertEqual(rows,[['日期','金额（元）'],[day,'0.00']])
            self.assertIn('缺成本',z.read('01 经营日报.csv').decode('utf-8-sig'))
            self.assertNotIn('其他数据',b''.join(z.read(name) for name in z.namelist()).decode('utf-8-sig'))
