import sys
from pathlib import Path
import tempfile
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
from order_windows import candidate_days,decide,outside_count
import business_ledger as ledger
import order_evidence as evidence


class Window(unittest.TestCase):
    def test_order_count_and_gross_amount_must_both_match(self):
        one={'a':('x',1804)}
        two={**one,'b':('x',2000)}
        self.assertEqual(decide(two,one,(2,3804),True),'沿用')
        self.assertEqual(decide(two,one,(2,3804),False),'待核')
        self.assertEqual(decide(two,one,(1,1804),True),'待核')
        self.assertEqual(decide(one,two,(2,3804),True),'可补')
        self.assertEqual(decide(one,two,(2,3803),True),'待核')
        self.assertEqual(decide(one,one,(None,None),True),'保留')
        self.assertEqual(decide(one,two,None,True),'待核')
        self.assertEqual(decide({}, {}, (0,0),False),'可补')
        self.assertEqual(decide(one,{'a':('y',1804)},(1,1804),True),'待核')

    def test_duplicate_and_undated_order(self):
        row={'订单号':'a','订单成交时间':'','订单状态':'已收货'}
        with self.assertRaises(ValueError):candidate_days([row])
        row['订单状态']='已取消'
        self.assertFalse(candidate_days([row]))
        with self.assertRaises(ValueError):candidate_days([row,row])
        row['订单状态']='未成交，退款成功'
        self.assertFalse(candidate_days([row]))
        with self.assertRaises(ValueError):candidate_days([dict(row,发货时间='2026-08-01 11:00:00')])
        with self.assertRaises(ValueError):candidate_days([dict(row,订单状态='已发货，退款成功')])

    def test_missing_paid_order_does_not_replace_earlier_verified_day(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            d='2026-09-15'
            with closing(ledger.connect(root)) as db,db:
                evidence.init(db)
                db.execute("insert into parts values(1,'a',1,?,'1','2','',2,1804,1804,0,1804,'已收货','old')",(d,))
                ledger.record(db,1,'orders',{d:1})
                db.execute("update source_days set stamp='2026-12-13T01:40:00+08:00'")
            with closing(sqlite3.connect(root/'pdd.db')) as main,main:
                main.executescript("""create table p_sale(mid,sn,day,income);
                  create table detail_daily(mall_id,state_date,payload);
                  create table detail_coverage(mall_id,day,kind,status,row_count,updated_at);
                  insert into p_sale values(1,'a','2026-09-15',1804);
                  insert into detail_daily values(1,'2026-09-15','{"stateDate":"2026-09-15","payOrdrCnt":1,"payOrdrAmt":18.04}');
                  insert into detail_coverage values(1,'2026-09-15','daily','complete',1,'2026-12-13T05:00:00+08:00');""")
            with patch('profit_import.save_orders') as write:
                self.assertTrue(outside_count(root,1,[],d,d,1))
                write.assert_not_called()
            with closing(ledger.connect(root,True)) as db:
                self.assertEqual(db.execute('select received,checked from parts').fetchone()[:],(1804,'old'))
                self.assertEqual(db.execute('select status from source_state').fetchone()[0],'retained')

    def test_changed_receipt_on_partial_export_blocks_day(self):
        from test_payment_evidence import order,A
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            with closing(ledger.connect(root)) as db:
                evidence.init(db)
                evidence.parts(db,5,[order('a',income='12')],A,A)
            with closing(sqlite3.connect(root/'pdd.db')) as db:
                db.executescript("""create table p_sale(mid,sn,day,income);
                    create table detail_daily(mall_id,state_date,payload);
                    create table detail_coverage(mall_id,day,kind,status,row_count,updated_at);
                    insert into p_sale values(5,'a','2026-01-07',1200);""")
            with self.assertRaisesRegex(ValueError,'0.50'):
                outside_count(root,5,[order('a',income='12.50')],A,A,2)
            with closing(ledger.connect(root,True)) as db:
                self.assertNotIn(A,ledger.verified_days(db,5,'orders'))
                self.assertEqual(db.execute('select received from parts').fetchone()[0],1200)
