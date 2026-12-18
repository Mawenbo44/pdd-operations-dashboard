"""Shop-scoped cost versions, order overrides, accounting and workbook exchange."""
import base64
from contextlib import closing
import datetime as dt
import io
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import cost_book as cb
import cost_sheet
import detail_store
import profit_store


class CostCase(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        self.path=self.folder/'pdd.db'
        with patch.object(profit_store,'DB',self.path):
            detail_store.connect(self.path).close()
            with closing(profit_store.connect()) as db,db:
                for sn,day in [('a','2024-03-18'),('b','2024-03-19'),('c','2024-03-20')]:
                    detail_store.save_daily(db,1,[dict(stateDate=day,payOrdrCnt=1,payOrdrAmt=12,
                        sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)])
                    detail_store.save_promotion_day(db,1,dt.date.fromisoformat(day),[
                        dict(ad_id='1',date=day,spend_yuan='0.10')],'test')
                    db.execute('INSERT INTO p_fee VALUES(1,?,10)',(day,))
                    db.execute("""INSERT INTO p_sale(mid,line,sn,sku,day,qty,income,goods_id,spec)
                                  VALUES(1,?,?,'s',?,3,1200,'1','red')""",(sn,sn,day))
                db.executemany("INSERT INTO p_loaded VALUES(1,?,'2024-03-18','2024-03-20',3)",
                               [('orders',),('refunds',)])

    def read(self):
        return cb.handle(self.folder,1)

    def preview(self,op,**changes):
        body=dict(op=op,revision=self.read()['revision'],action='preview',**changes)
        result=cb.handle(self.folder,1,body)
        return dict(body,action='commit',ticket=result['ticket']),result['impact']

    def submit(self,op,**changes):
        body,impact=self.preview(op,**changes)
        self.assertEqual(cb.handle(self.folder,1,body)['impact'],impact)
        return impact

    def costs(self):
        return [r['cost'] for r in self.read()['orders'][::-1]]

    def test_effective_boundaries_and_unit_and_order_fees(self):
        row=dict(sku='s',day='2024-03-18',parts=dict(purchase='1.21',pack='0.50',
                 freight='2.00',labor='0.1',other='0'),once=['pack','freight'])
        body,impact=self.preview('set',rows=[row])
        self.assertEqual(self.costs(),[None]*3)
        self.assertEqual((impact['filled'],impact['filledCost'],impact['compared']),(3,1929,0))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertFalse(profit_store.has_table(db,'p_cost_log'))
        cb.handle(self.folder,1,body)
        self.assertEqual(self.costs(),[643]*3)
        self.submit('set',rows=[dict(sku='s',day='2024-03-20',price='0')])
        i=self.submit('adjust',rows=[dict(sku='s',day='2024-03-19')],percent='50',target='purchase')
        self.assertEqual((i['orders'],i['delta']),(1,183))
        self.assertEqual(self.costs(),[643,826,0])
        self.submit('set',rows=[dict(sku='s',day='2099-01-01',price='50')])
        days=profit_store.data(self.folder,1)['reconciliation']
        self.assertEqual([d['cost'] for d in days],[643,826,0])
        self.assertEqual([d['profit'] for d in days],[537,354,1180])

    def test_order_price_dispatch_and_restore(self):
        self.submit('set',rows=[dict(sku='s',day='2024-03-18',price='1'),
                                dict(sku='s',day='2024-03-19',price='2')])
        self.submit('order',sn='a',mode='ship',dispatch='2024-03-19')
        self.assertEqual(self.costs(),[600,600,600])
        self.submit('order',sn='a',mode='actual',total='2.34')
        self.submit('adjust',rows=[dict(sku='s',day='2024-03-18')],percent='-50',target='all')
        self.assertEqual(self.costs(),[234,600,600])
        with self.assertRaises(ValueError):
            self.preview('order',sn='a',mode='ship',dispatch='2024-03-17')
        self.submit('order',sn='a',mode='default')
        self.assertEqual(self.costs(),[150,600,600])

    def test_same_date_undo_order_and_stale_preview(self):
        a=dict(sku='s',day='2024-03-18',price='1')
        body,_=self.preview('set',rows=[a])
        with self.assertRaises(ValueError):
            cb.handle(self.folder,1,dict(body,memo='changed'))
        cb.handle(self.folder,1,body)
        with self.assertRaises(ValueError):
            cb.handle(self.folder,1,body)
        i=self.submit('set',rows=[dict(a,price='2')])
        self.assertEqual(i['replaced'],1)
        self.assertFalse(self.read()['log'][-1]['canUndo'])
        with self.assertRaises(ValueError):
            self.preview('undo',event=1)
        self.submit('undo',event=2)
        self.assertEqual(self.costs(),[300]*3)
        self.assertEqual(self.submit('undo',event=1)['removed'],3)
        self.assertEqual(self.costs(),[None]*3)

    def test_invalid_batch_and_wrong_shop_never_write(self):
        a=dict(sku='s',day='2024-03-18',price='1')
        for b in (a,dict(a,sku='other'),dict(a,day='2024-02-30'),dict(a,price='0.123',day='2024-03-20')):
            with self.subTest(b=b),self.assertRaises(ValueError):
                self.submit('import',rows=[a,b])
        with self.assertRaises(ValueError):
            cb.handle(self.folder,2)
        self.assertFalse(self.read()['versions'])
        self.assertFalse(self.read()['log'])

    def test_order_correction_and_exemptions(self):
        self.submit('order',sn='a',mode='actual',total='2.34')
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE p_sale SET qty=2 WHERE sn='a'")
            db.execute("""INSERT INTO p_sale(mid,line,sn,sku,day,qty,income)
                          VALUES(1,'d','b','s','2024-03-19',3,1200)""")
        self.submit('set',rows=[dict(sku='s',day='2024-03-18',price='1')])
        self.assertEqual(self.costs(),[None,None,None,300])
        self.assertIsNone(profit_store.data(self.folder,1)['reconciliation'][1]['cost'])
        data=profit_store.data(self.folder,1)
        data['incremental']['care']={'exempt':{'c':['2024-03-20',1200,3]}}
        rates=cb.Rates(data['costs'],data['costSettings'])
        book=cb.build_book(data,rates,[])
        self.assertEqual(book['orders'][0]['cost'],0)
        self.assertEqual(book['orders'][0]['locked'],'发货前全额退款')
        for sn in ('b','c'):
            with self.assertRaises(ValueError):
                cb.changes_for(dict(op='order',sn=sn,mode='actual',total='1'),book,rates)

    def test_excel_template_numeric_date_long_sku(self):
        sku='123456789012345678'
        blob=cost_sheet.template(dict(catalog=[dict(sku=sku,name='A & B',spec='红色')]),1)
        dest=io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(blob)) as src,zipfile.ZipFile(dest,'w') as out:
            for name in src.namelist():
                raw=src.read(name)
                if name.endswith('sheet1.xml'):
                    for col,value in [('D',45369),('E','1.20')]:
                        raw=raw.replace(f'<c r="{col}2" t="inlineStr"><is><t></t></is></c>'.encode(),
                                        f'<c r="{col}2"><v>{value}</v></c>'.encode())
                out.writestr(name,raw)
        encoded=base64.b64encode(dest.getvalue()).decode()
        self.assertEqual(cost_sheet.decode(encoded,1),[dict(sku=sku,day='2024-03-18',price='1.20')])
        with self.assertRaises(ValueError):
            cost_sheet.decode(encoded,2)

    def test_csv_zero_blank_and_bad_dates(self):
        raw=','.join(cost_sheet.HEAD)+'\ns,x,y,,,1\ns,x,y,2024-03-18,0,1'
        for enc in ('utf-8-sig','gb18030'):
            rows=cost_sheet.decode(base64.b64encode(raw.encode(enc)),1)
            self.assertEqual(rows,[dict(sku='s',day='2024-03-18',price='0')])
        with self.assertRaises(ValueError):
            cost_sheet.decode(base64.b64encode(raw.replace('03-18','02-30').encode()),1)


class WorkbookChecks(unittest.TestCase):
    def workbook(self, transform=lambda raw:raw, compression=zipfile.ZIP_DEFLATED):
        src=cost_sheet.template(dict(catalog=[dict(sku='SKU-1',name='示例',spec='一件')]),1)
        dest=io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(src)) as book,zipfile.ZipFile(dest,'w',compression) as out:
            for name in book.namelist():
                raw=book.read(name)
                if name.endswith('/sheet1.xml'):
                    raw=raw.replace(b'<t></t>',b'<t>2025-03-18</t>',1).replace(b'<t></t>',b'<t>1.20</t>',1)
                    raw=transform(raw)
                out.writestr(name,raw)
        return base64.b64encode(dest.getvalue())

    def test_omitted_cell_references_and_sparse_rows(self):
        for transform in (lambda raw:re.sub(rb' r="[A-Z]?[12]"',b'',raw),
                          lambda raw:raw.replace(b' r="D2"',b'').replace(b' r="F2"',b''),
                          lambda raw:re.sub(rb'<c r="B2".*?</c>',b'',raw).replace(b' r="D2"',b'')):
            self.assertEqual(cost_sheet.decode(self.workbook(transform),1),
                             [dict(sku='SKU-1',day='2025-03-18',price='1.20')])

    def test_invalid_or_ambiguous_references_are_rejected(self):
        for ref in (b'E',b'1',b'',b'D2',b'E3',b'E2a',b'XFE2'):
            with self.subTest(ref=ref),self.assertRaisesRegex(ValueError,'坐标'):
                cost_sheet.decode(self.workbook(lambda b:b.replace(b'r="E2"',b'r="'+ref+b'"')),1)

    def test_read_budget_checked_even_if_stream_exceeds_directory_size(self):
        encoded=self.workbook()
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded))) as book:
            advertised=sum(item.file_size for item in book.infolist())
        # A tiny synthetic reader reports more data than the package advertises.
        with patch.object(cost_sheet,'MAX_XML_BYTES',advertised), \
                patch.object(zipfile.ZipFile,'open',return_value=io.BytesIO(b'x'*(advertised+1))):
            with self.assertRaisesRegex(ValueError,'表格过大'):
                cost_sheet.decode(encoded,1)

    def test_deep_xml_is_rejected_before_row_processing(self):
        nested=self.workbook(lambda b:b.replace(b'<sheetData>',b'<sheetData>'+b'<x>'*66+b'</x>'*66))
        with self.assertRaisesRegex(ValueError,'表格结构'):
            cost_sheet.decode(nested,1)

    def test_workbook_read_and_tree_limits(self):
        encoded=self.workbook()
        reads=[]
        original=zipfile.ZipExtFile.read
        def bounded(fp,n=-1):
            reads.append(n)
            return original(fp,n)
        with patch.object(zipfile.ZipExtFile,'read',bounded):
            self.assertEqual(len(cost_sheet.decode(encoded,1)),1)
        self.assertTrue(reads and all(0<n<=65536 for n in reads))
        with patch.object(cost_sheet,'MAX_XML_NODES',10):
            with self.assertRaisesRegex(ValueError,'表格'):
                cost_sheet.decode(encoded,1)
        with self.assertRaisesRegex(ValueError,'压缩'):
            cost_sheet.decode(self.workbook(compression=zipfile.ZIP_BZIP2),1)
