"""No model, merchant browser, external URLs, or production fixtures in these tests."""
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import ops_center
import ops_sourcing as supply
import sku_intelligence as intel

DAY=dt.date(2026,3,15)


def row(day=15,price=1000,sales=120,**change):
    base=dict(channel='retail',key='link1',title='白砂糖',level='sku',sku='二斤装',
              price=price,sales=sales,period='累计',salesUnit='件',unitScope='sku',salesLower=False,
              periodVerified=True,cumulative=True,source='测试零售规格',checked=f'2026-03-{day:02d}T05:00:00+08:00')
    return dict(base,**change)


def calc(*rows):
    return intel.series(rows,DAY,{},dict(retail=row()['checked'],wholesale=row()['checked']))


class Tracking(unittest.TestCase):
    def test_verified_adjacent_changes_and_grade(self):
        series,warnings=calc(row(14,1200,115),row())
        self.assertEqual(len(series),1)
        item=series[0]
        self.assertEqual((item['delta'],item['change'],item['grade']),(5,-200,'A'))
        self.assertEqual(warnings[0]['kind'],'零售降价')
        self.assertFalse(item['comparable'])
        self.assertEqual(intel._grade(row(unitScope='goods',singleSkuEntirePeriod=True))[0],'B')
        self.assertEqual(intel._grade(row(unitScope='goods'))[0],'D')

    def test_ranges_resets_gaps_lower_and_units_cannot_fabricate_sales(self):
        for prior in [row(13),row(14,sales=121),row(14,salesLower=True),row(14,salesUnit='单'),
                      row(14,period='近30天'),row(14,cumulative=False),row(14,unitScope='goods')]:
            self.assertIsNone(calc(prior,row())[0][0]['delta'])
        self.assertEqual(calc(row(14),row())[0][0]['delta'],0)
        for prior in [row(13,price=800),row(14,price=800,priceMax=1000)]:
            self.assertFalse(calc(prior,row())[1])
        self.assertFalse(calc(row(14),row(14,price=999),row())[1])
        self.assertEqual(len(calc(row(14),row(key='link2'))[0]),2)
        self.assertEqual(len(calc(row(14),row(sku='另一款'))[0]),2)
        self.assertEqual(calc(row(salesLower=True))[0][0]['grade'],'D')

    def test_wholesale_does_not_turn_listing_sales_into_variant_demand(self):
        kwargs=dict(channel='wholesale',url=supply.BASE+'123',goodsSales=800)
        batch,alerts=calc(row(14,price=900,**kwargs),row(**kwargs))
        self.assertEqual((batch[0]['sales'],batch[0]['change'],batch[0]['delta']),(800,100,None))
        self.assertEqual(batch[0]['grade'],'D')
        self.assertEqual(alerts[0]['kind'],'批发涨价')
        self.assertFalse(batch[0]['comparable'])

    def test_titles_do_not_identify_competitors(self):
        def lead(day):
            return intel._lead_rows(dict(checked=row(day)['checked'],day=str(day),keyword='白砂糖',
                rows=[dict(title='白砂糖',cents=120,related=True,heat='0')]))[0]
        rows,alerts=calc(lead(14),lead(15))
        self.assertEqual(len(rows),2)
        self.assertFalse(alerts)
        self.assertTrue(all(t['sales'] is None and t['heat']=='0' for t in rows))

    def test_shop_scope_disabled_feed_stable_api_and_no_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict('os.environ',{'CREDENTIALS_DIRECTORY':''}):
            base=Path(tmp)
            key='a'*32
            folder=base/key
            folder.mkdir()
            with closing(sqlite3.connect(base/'registry.db')) as db,db:
                db.execute('create table accounts(id,mall,workspace,label,status)')
                db.execute("insert into accounts values(?,'12','primary','测试店','ready')",(key,))
            with self.assertRaises(LookupError):
                ops_center.dashboard(base,'different',key,view='intel')
            result=ops_center.dashboard(base,'primary',key,view='intel')['intelligence']
            self.assertEqual(result['summary']['tracks'],0)
            self.assertEqual(list(folder.iterdir()),[])
            checked=ledger.stamp()
            sample=supply.parse(dict(text='白砂糖\n￥10.10\n已售1万+件',link=supply.BASE+'1234'),'白砂糖',checked)
            with closing(ledger.connect(folder)) as db:
                supply.save(db,12,'白砂糖',checked,[sample])
                supply.save(db,13,'白砂糖',checked,[dict(sample,title='白砂糖外部记录')])
            result=ops_center.dashboard(base,'primary',key,view='intel')['intelligence']
            self.assertEqual(result['summary']['tracks'],1)
            self.assertEqual(result['summary']['dated'],0)
            self.assertNotIn('外部记录',json.dumps(result,ensure_ascii=False,allow_nan=False))
            self.assertNotIn('白砂糖',intel.assistant_note(folder,12))
            self.assertFalse((folder/ops_center.FILE).exists())
