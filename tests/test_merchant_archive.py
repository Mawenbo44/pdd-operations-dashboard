import csv
import io
import sys
from pathlib import Path
import unittest
import zipfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import merchant_archive as exporter


class MerchantArchive(unittest.TestCase):
    def test_no_unverified_amount_in_daily_profit_column(self):
        rows=[dict(day='2026-03-01',profit=301,gaps=[],estimated=False),
              dict(day='2026-03-02',profit=0,profitConfirmed=True,gaps=[],estimated=False),
              dict(day='2026-03-03',profit=303,profitConfirmed=False,gaps=[],estimated=False),
              dict(day='2026-03-04',profit=304,profitConfirmed=False,gaps=[],estimated=True)]
        report=dict(first=rows[0]['day'],today=rows[-1]['day'],label='测试',days=rows)
        tables={key:dict(fields=['日期'],rows=[]) for key,_ in exporter.SHEETS}
        with zipfile.ZipFile(io.BytesIO(exporter.package(report,tables))) as archive:
            data=list(csv.reader(io.StringIO(archive.read('01 经营日报.csv').decode('utf-8-sig'))))
        self.assertEqual([line[exporter.KEYS.index('profit')] for line in data[1:]],['','0.00','','3.04'])
        self.assertEqual(rows[0]['profit'],301)

    def test_refund_and_subsidy_sheets_follow_legacy_reports_and_share_date_scope(self):
        first,last='2026-11-01','2026-11-02'
        report=dict(first=first,today=last,label='示例',days=[],
                    reconciliation=dict(fields=['日期'],rows=[]))
        tables={key:dict(fields=['日期'],rows=[]) for key,_ in exporter.SHEETS}
        cases=[
            ('refundstages','27 退款分类.csv','已核退款本金',205,'2.05'),
            ('refundlinks','28 退款订单关联.csv','同单优惠',None,''),
            ('marketing','29 营销补贴.csv','退回金额',105,'1.05'),
            ('marketingflows','30 补贴流水.csv','金额',-105,'-1.05'),
            ('orderchecks','31 逐单对账.csv','回款差额',-1,'-0.01'),
        ]
        for key,_,label,value,_ in cases:
            tables[key]=dict(fields=['日期',label+'¥','业务编号'],rows=[
                ['2026-10-31',501,'窗前'],[first,value,'1234567890123456'],
                [last,0,'=1+1'],['2026-11-03',501,'窗后'],[None,501,'缺日期']])
        with zipfile.ZipFile(io.BytesIO(exporter.package(report,tables))) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.namelist()[-7:],['26 支付与成交核对.csv','差异明细.csv']+[r[1] for r in cases])
            for _,file,label,_,amount in cases:
                with self.subTest(file=file):
                    rows=list(csv.reader(io.StringIO(z.read(file).decode('utf-8-sig'))))
                    self.assertEqual(rows,[['日期',label+'（元）','业务编号'],
                                           [first,amount,"'1234567890123456"],[last,'0.00',"'=1+1"]])
            note=z.read('00 说明.txt').decode('utf-8-sig')
            for term in ('退款成功日','退款成功时','累计已核退款本金','买家实付','当日店内去重',
                         '合计与各分类不可相加','不可逐笔相加','订单优惠按成交日','按入账日',
                         '退回金额列为正数','保留收支正负号','不另计利润'):
                self.assertIn(term,note)

    def test_order_checks_use_check_day_and_preserve_status_amounts_and_ids(self):
        day,prior='2026-11-01','2026-10-31'
        report=dict(first=day,today=day,label='示例',days=[])
        tables={key:dict(fields=['日期'],rows=[]) for key,_ in exporter.BASE_SHEETS}
        fields=('核对日 订单号 核验状态 差异原因 成交日 买家实付¥ 订单回款¥ 回款差额¥ 平台优惠¥ 券入账¥ '
                '券差额¥ 订单实收¥ 成功退款笔数 对照本金¥ 退款扣账¥ 本金差额¥ 应退券¥ 退券扣账¥ 退券差额¥ '
                '补贴汇入¥ 补贴退回¥ 平台补贴净额¥ 售后编号 对账编号 核对建议').split()
        diff=[day,'1234567890123456','有差异','回款不足',prior,505,500,-5,100,101,1,605,2,
              403,405,2,90,80,-10,20,35,-15,'123456789012','@流水','核实本金']
        rows=[diff,[prior,'范围外',*diff[2:4],day,*diff[5:]]]
        for status in ('已核对','待核','待回款'):
            rows.append([day,'示例'+status,status,None,day]+[None]*(len(fields)-5))
        tables['orderchecks']=dict(fields=fields,rows=rows)
        with zipfile.ZipFile(io.BytesIO(exporter.package(report,tables))) as z:
            self.assertEqual(z.namelist()[-2:],['26 支付与成交核对.csv','31 逐单对账.csv'])
            exported=list(csv.reader(io.StringIO(z.read('31 逐单对账.csv').decode('utf-8-sig'))))
            self.assertEqual(exported[0],[s.replace('¥','（元）') for s in fields])
            self.assertEqual([r[2] for r in exported[1:]],['有差异','已核对','待核','待回款'])
            self.assertEqual(exported[1],[
                day,"'1234567890123456",'有差异','回款不足',prior,'5.05','5.00','-0.05','1.00','1.01',
                '0.01','6.05','2','4.03','4.05','0.02','0.90','0.80','-0.10','0.20','0.35','-0.15',
                "'123456789012","'@流水",'核实本金'])
            self.assertEqual(exported[-1][5:],['']*(len(fields)-5))
            note=z.read('00 说明.txt').decode('utf-8-sig')
            for term in ('本期首次相关业务日','已见流水的绝对值减去对照项','无订单号的补贴仅列在补贴流水中',
                         '所列截止日的订单与资金凭据相符','待发布和待日终','仅列已见流水，结算差额留空',
                         '对照本金优先取已核本金','售后金额明确不含退券',
                         '无法确认补贴所属的具体活动'):
                self.assertIn(term,note)

    def test_older_or_partial_snapshots_keep_original_sheet_numbers(self):
        day='2026-11-01'
        report=dict(first=day,today=day,label='示例',days=[])
        tables={key:dict(fields=['日期'],rows=[]) for key,_ in exporter.BASE_SHEETS}
        with zipfile.ZipFile(io.BytesIO(exporter.package(report,tables))) as z:
            self.assertEqual(len(z.namelist()),27)
            self.assertEqual(z.namelist()[-2:],['25 整单退券.csv','26 支付与成交核对.csv'])
            self.assertNotIn('退款分类',z.read('00 说明.txt').decode('utf-8-sig'))
            self.assertNotIn('逐单对账',z.read('00 说明.txt').decode('utf-8-sig'))
        del tables['ordercoupons'],tables['payments']
        tables['marketingflows']=dict(fields=['日期','金额¥'],rows=[])
        with zipfile.ZipFile(io.BytesIO(exporter.package(report,tables))) as z:
            self.assertEqual(z.namelist()[-2:],['24 数据来源.csv','30 补贴流水.csv'])
            self.assertEqual(z.read('30 补贴流水.csv').decode('utf-8-sig').strip(),'日期,金额（元）')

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
