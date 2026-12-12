import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import operations_status as ops

class OperationsStatus(unittest.TestCase):
    def test_aging_difference_and_refunds(self):
        def row(day,paid,refund):
            return [day,'sn',1200,paid,None,'未收货',None,None,'一致',refund,None,'核对']
        table=dict(rows=[row('2026-11-28',None,None),row('2026-12-04',150,None),row('2026-11-23',None,350)])
        x,y=ops.backlog(table,'2026-12-13')
        self.assertEqual(x,dict(orders=2,income=2250,partial=1,longest=15,older=1))
        self.assertEqual(y['rows'][0][3],'单列退款')
        self.assertIsNone(y['rows'][0][7])
        self.assertEqual(y['rows'][1][3],'15 天及以上')
        self.assertEqual(y['rows'][2][7],1050)

    def test_no_double_charge_and_action_links(self):
        row=['2026-12-05','r','sale',None,1,700,None,0,None,'退款','退款成功']
        tables={'returns':{'rows':[row]},'cash':{'rows':[]}}
        model=dict(unposted={'older':0},days=[],balance=None,missingSku=0,carePending=0)
        items=ops.signals(model,tables)
        self.assertEqual(items[0]['query'],'sale')
        self.assertEqual(items[0]['tab'],'exceptions')
        row[6]=700
        self.assertEqual(ops.signals(model,tables),[])
