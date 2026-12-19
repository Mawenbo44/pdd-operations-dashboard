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
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import cost_book as cb
import cost_sheet
import detail_store
import profit_store


def filled(blob, edits):
    """Edit only the named cells, keeping the downloaded sheet and its styles."""
    dest=io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src,zipfile.ZipFile(dest,'w') as out:
        for name in src.namelist():
            raw=src.read(name)
            if name.endswith('sheet1.xml'):
                sheet=ET.fromstring(raw)
                for ref,value in edits.items():
                    cell=sheet.find(f".//{{*}}c[@r='{ref}']")
                    cell[:]=[]
                    cell.set('t','n' if not isinstance(value,str) else 'str')
                    ET.SubElement(cell,'{'+cost_sheet.NS+'}v').text=str(value)
                raw=ET.tostring(sheet,encoding='utf-8')
            out.writestr(name,raw)
    return base64.b64encode(dest.getvalue()).decode()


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

    @staticmethod
    def confirmed_statements(folder):
        import incremental_profit
        days=['2024-03-18','2024-03-19','2024-03-20']
        incremental_profit.save_cache(folder,dict(mid=1,since=days[0],through=days[-1],
            stamp='2024-03-21T08:00:00+08:00',ads={},sales={},refunds={},bills={},
            order_days=days,refund_days=days,bill_days=days))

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

    def supplements(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            for i,(sn,n) in enumerate([('a',1700),('b',500),('c',300)]):
                db.execute("""update p_sale set goods='【购买前须联系客服确认】补收差价专用商品',
                    qty=?,income=?,spec='',status='已收货',sku=? where mid=1 and sn=?""",
                    (n,n,'s' if sn!='b' else 't',sn))
            db.executemany("insert into p_cost(mid,sku,since,cents) values(1,?,?,1500)",
                           [('s','2024-03-18'),('t','2024-03-19')])
        return [dict(sku='s',day='2024-03-18',price='15',charge='once'),
                dict(sku='t',day='2024-03-19',price='15',charge='once')]

    def test_supplement_amount_units_never_multiply_a_one_time_charge(self):
        rows=self.supplements()
        self.assertEqual(self.costs(),[None,None,None])
        book=self.read()
        self.assertTrue(all(r['supplement'] for r in book['catalog']))
        self.assertEqual(sum(r['supplement']['income'] for r in book['catalog']),2500)
        sheet=cost_sheet.template(book,1)
        exported=list(cost_sheet.xlsx(sheet))[1:]
        self.assertEqual({line[0] for line in exported},{'s','t'})
        self.assertTrue(all('D、E 列留空' in line[2] and not line[3] and not line[4] for line in exported))
        with self.assertRaisesRegex(ValueError,'第 2 行.*补差价'):
            self.preview('import',rows=cost_sheet.decode(filled(sheet,{'D2':45369,'E2':'15.00'}),1,with_source=True))
        for op,options in [('set',{}),('import',{}),('adjust',dict(percent='1',target='all'))]:
            with self.assertRaisesRegex(ValueError,'补差价'):
                self.preview(op,rows=[dict(sku='s',day='2024-03-18',price='15')],**options)
        with self.assertRaises(ValueError):self.preview('set',rows=[dict(rows[0],day='2024-03-20')])
        proposal,impact=self.preview('set',rows=rows)
        self.assertEqual(impact['filledCost'],3000)
        self.assertEqual(self.costs(),[None,None,None])
        cb.handle(self.folder,1,proposal)
        self.assertEqual(self.costs(),[1500,1500,0])
        with self.assertRaises(ValueError):cb.handle(self.folder,1,proposal)
        with self.assertRaises(ValueError):self.preview('set',rows=rows)
        with self.assertRaises(ValueError):self.preview('order',sn='a',mode='default')
        self.assertEqual(self.read()['versions']['s']['2024-03-18']['anchor'],'a')
        self.submit('set',rows=[dict(rows[0],price='10')])
        self.assertEqual(self.costs(),[1000,1500,0])
        self.submit('undo',event=self.read()['log'][0]['id'])
        self.assertEqual(self.costs(),[1500,1500,0])
        self.submit('undo',event=self.read()['log'][-1]['id'])
        self.assertEqual(self.costs(),[None,None,None])
        self.assertEqual(self.read()['versions']['s']['2024-03-18'],dict(unit=1500,fixed=0))

    def test_supplement_in_profit_and_ledger_preserves_the_original_money_units(self):
        import merchant_console
        import profit_calc
        rates=self.supplements()
        before=profit_store.data(self.folder,1)['reconciliation']
        self.assertTrue(all(r['cost'] is None and profit_calc.SUPPLEMENT_COST_GAP in r['gaps'] for r in before))
        self.assertNotIn('1700 件',str(before))
        self.submit('set',rows=rates)
        data=profit_store.data(self.folder,1)
        self.assertEqual(sum(r['cost'] for r in data['reconciliation']),3000)
        tables={'orders':{'rows':[[r['day'],r['sn'],r['goods_id'],r['sku'],r['qty'],None,None,None,
                                  r['income'],'已收货','已核对'] for r in data['sales']]}}
        result=merchant_console.item_tables(self.folder,1,tables,data)['items']
        self.assertEqual(result['supplements'],['a','b','c'])
        self.assertEqual(sum(r[6] for r in result['rows']),2500)
        self.assertEqual(sum(r[11] for r in result['rows']),3000)
        self.assertEqual(sum('一次性成本' in r[17] for r in result['rows']),2)

    def test_waived_supplement_anchor_never_erases_expense_or_freezes_other_skus(self):
        import merchant_console
        import profit_calc
        edits=self.supplements()
        self.submit('set',rows=edits)
        data=profit_store.data(self.folder,1)
        def review():
            rates=cb.Rates(data['costs'],data['costSettings'])
            book=cb.build_book(data,rates,[])
            return rates,book,{x['sn']:x['cost'] for x in book['orders']}
        self.assertEqual(review()[2],{'a':1500,'b':1500,'c':0})
        data['incremental']['care']={'exempt':{'a':['2024-03-18',1700,1700]}}
        rates,book,totals=review()
        self.assertEqual(totals,{'a':None,'b':1500,'c':None})
        affected=[r for r in profit_calc.reconcile(data)['reconciliation'] if r['day']!='2024-03-19']
        self.assertEqual(len(affected),2)
        for d in affected:
            self.assertIsNone(d['cost'])
            self.assertIsNone(d['profit'])
            self.assertIn(profit_calc.SUPPLEMENT_COST_GAP,d['gaps'])
        tables={'orders':{'rows':[[r['day'],r['sn'],r['goods_id'],r['sku'],r['qty'],None,None,None,
                                  r['income'],r['status'],'已核对'] for r in data['sales']]}}
        result=merchant_console.item_tables(self.folder,1,tables,data)['items']
        self.assertEqual({r[1]:r[11] for r in result['rows']},totals)
        # Reaffirm the SKU fee after seeing the actual replacement order in the preview.
        changes=cb.changes_for(dict(op='set',rows=edits[:1]),book,rates)
        self.assertEqual(cb.preview(book,rates,changes)['filledCost'],1500)
        self.assertEqual({o['sn']:o['cost'] for _,o in cb.cost_orders(data,rates)},{'a':0,'b':1500,'c':1500})
        self.assertNotIn('a',rates.orders)
        self.assertEqual(rates.orders['c']['charge'],'once')

    def test_supplement_charge_variants_and_receipt_identity(self):
        rows=self.supplements()
        self.submit('set',rows=[dict(rows[0],charge='order'),dict(rows[1],charge='none',price='0')])
        self.assertEqual(self.costs(),[1500,0,1500])
        self.submit('set',rows=rows)
        self.assertEqual(self.costs(),[1500,1500,0])
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("delete from p_cost_order where sn='a'")
            db.execute("update p_sale set goods='实物商品' where sn='b'")
        self.assertIsNone(self.costs()[0])
        self.assertIsNone(self.costs()[1])
        self.assertIsNone(self.costs()[2])

    def test_supplement_reimport_preserves_once_only_if_anchor_still_matches(self):
        self.submit('set',rows=self.supplements())
        with closing(sqlite3.connect(self.path)) as db,db:
            rates=cb.Rates.from_db(db,1)
            self.assertIsNone(rates._mixed_cost([dict(sku='s',qty=1)],'2024-03-20'))
            db.execute("update p_sale set qty=qty+1,income=income+1 where sn='a'")
        self.assertEqual(self.costs(),[None,1500,None])

    def test_an_ordinary_low_price_or_product_mention_is_not_a_supplement(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("update p_sale set income=qty,goods='手工花材，差价专用链接另拍' where sn='a'")
            db.execute("update p_sale set goods='补差价专用' where sn='b'")
        row=dict(sku='s',day='2024-03-18',price='1')
        self.assertFalse(self.read()['catalog'][0].get('supplement'))
        with self.assertRaises(ValueError):self.preview('set',rows=[dict(row,charge='once')])
        self.submit('set',rows=[row])
        self.assertEqual(self.costs(),[300,300,300])

    def test_one_yuan_denomination_is_explicit_reversible_and_obeys_price_evidence(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("update p_sale set income=300,goods='定制补运费差价',status='已收货'")
        self.assertFalse(self.read()['catalog'][0].get('supplement'))
        link=dict(goods_id='1',denomination=100)
        for bad in (dict(denomination=1),dict(denomination=True),dict(denomination=10),dict(goods_id='2')):
            with self.assertRaises(ValueError):self.preview('supplementLink',**dict(link,**bad))
        self.submit('supplementLink',**link)
        book=self.read()
        first=book['log'][0]['id']
        info=book['catalog'][0]['supplement']
        self.assertEqual((info['denomination'],info['income']),(100,900))
        self.assertIn('1 元',list(cost_sheet.xlsx(cost_sheet.template(book,1)))[1][2])
        with self.assertRaises(ValueError):self.preview('set',rows=[dict(sku='s',day='2024-03-18',price='15')])
        self.submit('set',rows=[dict(sku='s',day='2024-03-18',price='15',charge='once')])
        self.assertEqual(self.costs(),[1500,0,0])
        with self.assertRaises(ValueError):self.preview('undo',event=first)
        self.submit('undo',event=self.read()['log'][0]['id'])
        self.submit('undo',event=first)
        self.assertFalse(self.read()['catalog'][0].get('supplement'))
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("update p_sale set income=301 where sn='a'")
        with self.assertRaises(ValueError):self.preview('supplementLink',**link)

    def test_effective_boundaries_and_unit_and_order_fees(self):
        self.confirmed_statements(self.folder)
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
        encoded=filled(blob,{'D2':45369,'E2':'1.20'})
        self.assertEqual(cost_sheet.decode(encoded,1),[dict(sku=sku,day='2024-03-18',price='1.20')])
        with self.assertRaises(ValueError):
            cost_sheet.decode(encoded,2)

    def products(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.executemany('insert into detail_goods(mall_id,goods_id,goods_name) values(1,?,?)',
                           [('1','同名商品'),('2','同名商品')])
            db.executemany('insert into detail_skus(mall_id,goods_id,sku_id,spec) values(1,?,?,?)',
                           [('1','s','2 件'),('2','b','小包'),('1','000123456789012345','10 件'),
                            ('2','a','大包'),('1','t','1 件')])
            db.execute("update p_sale set sku='t' where sn='a'")
            db.execute("update p_sale set sku='b',goods_id='2' where sn='b'")

    def test_grouping_is_by_product_before_missing_count_or_spec(self):
        self.products()
        book=self.read()
        catalog=book['catalog']
        self.assertEqual([r['goods_id'] for r in catalog],['1','1','1','2','2'])
        self.assertEqual([r['sku'] for r in catalog[:3]],['t','s','000123456789012345'])
        self.assertEqual([(r['first'],r['qty']) for r in catalog if r['missing']],
                         [('2024-03-18',3),('2024-03-20',3),('2024-03-19',3)])
        with patch.object(profit_store,'DB',self.path):
            self.assertEqual([r['sku'] for r in profit_store.data()['catalog']],[r['sku'] for r in catalog])
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("delete from detail_skus where sku_id='s'")
        self.assertEqual([r['goods_id'] for r in self.read()['catalog']],['1','1','1','2','2'])

    def test_title_fallback_does_not_merge_unknown_conflicting_or_historical_goods(self):
        data=dict(sales=[dict(sku='x',goods='同名',goods_id='1'),dict(sku='x',goods='同名',goods_id='2')],
                  catalog=[dict(sku='a',name='同名'),dict(sku='b',name='同名'),dict(sku='c',goods_id='1',name='同名'),
                           dict(sku='d'),dict(sku='e')])
        groups={r['sku']:r['group'] for r in cb.product_catalog(data,[],['history1','history2'])}
        self.assertEqual(groups['a'],groups['b'])
        self.assertEqual(len(set(groups.values())),7)

    def test_worksheet_groups_unsorted_variants_and_keeps_plain_text_identifiers(self):
        rows=[dict(sku='000123456789012345',name='=未命名 & <花>',spec='款一',goods_id='1'),
              dict(sku='b',name='同名',spec='同款',goods_id='2'),
              dict(sku='c',name='同名',spec='同款',goods_id='1')]
        blob=cost_sheet.template(dict(catalog=rows),1)
        header,first,second,third=cost_sheet.xlsx(blob)
        self.assertEqual(header,cost_sheet.EXCEL_HEAD)
        self.assertEqual(first[:3],['000123456789012345','=未命名 & <花>','款一'])
        self.assertEqual((second[0],third[0]),('c','b'))
        with zipfile.ZipFile(io.BytesIO(blob)) as src:
            sheet=ET.fromstring(src.read('xl/worksheets/sheet1.xml'))
            cells={cell.get('r'):cell for cell in sheet.iter('{'+cost_sheet.NS+'}c')}
            for col in 'AFG':self.assertEqual(cells[col+'2'].get('t'),'inlineStr')
            self.assertEqual(cells['B2'].get('s'),cells['B3'].get('s'))
            self.assertNotEqual(cells['B3'].get('s'),cells['B4'].get('s'))
            self.assertIsNone(sheet.find('.//{*}f'))
            self.assertEqual(sheet.find('.//{*}pane').get('state'),'frozen')
            self.assertEqual(sheet.find('{*}autoFilter').get('ref'),'A1:H4')

    def test_export_selected_skus_and_import_one_product(self):
        self.confirmed_statements(self.folder)
        self.products()
        book=self.read()
        def export(**overrides):
            body=dict(revision=book['revision'],skus=['b','s','t'])
            return cost_sheet.template(book,1,{**body,**overrides})
        content=export()
        rows=list(cost_sheet.xlsx(content))
        self.assertEqual([r[0] for r in rows[1:]],['t','s','b'])
        self.assertEqual([r[6] for r in rows[1:]],['1','1','2'])
        self.assertEqual([r[3:6] for r in rows[1:]],[['','','1']]*3)
        for invalid in (dict(skus=['s','s']),dict(skus=['other']),dict(skus=[]),
                        dict(revision='stale'),dict(action='commit')):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                export(**invalid)
        edits={'D2':'2024-03-18','E2':1.25,'D3':'2024-03-20','E3':0}
        values=cost_sheet.decode(filled(content,edits),1)
        body,impact=self.preview('import',rows=values)
        self.assertEqual((impact['filled'],impact['filledCost']),(2,375))
        self.assertEqual(self.costs(),[None,None,None])
        cb.handle(self.folder,1,body)
        self.assertEqual(self.costs(),[375,None,0])
        self.assertEqual([r['profit'] for r in profit_store.data(self.folder,1)['reconciliation']],
                         [805,None,1180])
        self.submit('undo',event=1)
        self.assertEqual(self.costs(),[None,None,None])
        with self.assertRaisesRegex(ValueError,'商品'):
            self.preview('import',rows=cost_sheet.decode(filled(content,dict(edits,G2='2')),1))
        with self.assertRaisesRegex(ValueError,'当前店铺'):
            cost_sheet.decode(filled(content,edits),2)
        self.assertEqual(self.costs(),[None,None,None])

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

    def test_date_cell_at_midnight_only_and_legacy_workbook(self):
        def at(time):
            cell=b'<c r="D2" t="d"><v>2025-03-18T'+time+b'</v></c>'
            return self.workbook(lambda raw:re.sub(rb'<c r="D2".*?</c>',cell,raw))
        self.assertEqual(cost_sheet.decode(at(b'00:00:00.000Z'),1)[0]['day'],'2025-03-18')
        with self.assertRaisesRegex(ValueError,'第 2 行'):
            cost_sheet.decode(at(b'12:00:00Z'),1)
        legacy=self.workbook(lambda raw:re.sub(rb'<c r="[GH][12]".*?</c>',b'',raw))
        self.assertEqual(cost_sheet.decode(legacy,1),[dict(sku='SKU-1',day='2025-03-18',price='1.20')])

    def test_sparse_workbook_reports_the_actual_row_number(self):
        def skipped(raw):
            raw=re.sub(rb'r="([A-H]?)2"',rb'r="\g<1>47"',raw)
            return raw.replace(b'<t>1.20</t>',b'<t>1.234</t>')
        with self.assertRaisesRegex(ValueError,'第 47 行'):
            cost_sheet.decode(self.workbook(skipped),1)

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
