import datetime as dt
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import promotion_goods as g
import merchant_exports as exports


class Promotion(unittest.TestCase):
    def setUp(self):
        self.start=dt.date(2025,6,1)
        self.row={k:'0' for k in g.COLUMNS}
        self.row.update({'日期':str(self.start),'商品ID':'10001','商品名称':'测试商品',
                         '花费(元)':'9.67','交易额(元)':'20.30','曝光量':'525','点击量':'57'})
        self.total={'日期':'总计','花费(元)':'9.67'}
        self.note={'日期':'注：平台说明'}

    def parse(self,*lines):
        return g.parse([*lines,self.total,self.note],self.start,self.start,{str(self.start):967})

    def test_split_marketing_cost_does_not_double_count_coupon(self):
        for r in (self.row,self.total):
            r['推广花费(元)']=r.pop('花费(元)')
            r['总营销花费(元)']='10.17'
            r['结算券花费(元)']='0.50'
        self.assertEqual(self.parse(self.row)[str(self.start)][0][5],967)
        self.row['结算券花费(元)']='0.49'
        with self.assertRaises(ValueError):self.parse(self.row)

    def test_product_report(self):
        rows=self.parse(self.row)
        self.assertEqual(rows[str(self.start)][0][5:7],(967,2030))
        self.assertEqual(rows[str(self.start)][0][-2:],(525,57))

    def test_managed_spend_never_allocated(self):
        self.row['花费(元)']='-'
        with self.assertRaises(ValueError):self.parse(self.row)
        self.row['推广场景']='全店托管'
        rows=self.parse(self.row)
        self.assertIsNone(rows[str(self.start)][0][5])

    def test_reject_bad_amounts_and_ranges(self):
        with self.assertRaises(ValueError):self.parse(self.row,self.row)
        for k,v in [('日期','2025-06-02'),('点击量','-'),('商品ID',''),('花费(元)','10.00')]:
            with self.assertRaises(ValueError):self.parse({**self.row,k:v})
        self.total['花费(元)']='9.68'
        with self.assertRaises(ValueError):self.parse(self.row)

    def test_daily_performance_verifies_all_columns(self):
        header=['日期','花费(元)','交易额(元)','净交易额(元)','结算交易额(元)','成交笔数','净成交笔数','结算成交笔数','曝光量','点击量']
        row=[str(self.start),'9.67','112.10','80','45.52','4','3','2','1,270','114']
        rows=[header,row,['总计',*row[1:]]]
        self.assertEqual(exports.parse_performance(rows)[str(self.start)],[11210,8000,4552,4,3,2,1270,114])
        rows[-1][-1]='115'
        with self.assertRaises(ValueError):exports.parse_performance(rows)
