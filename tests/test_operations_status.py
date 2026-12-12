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

    def test_only_reconciled_positive_spend_without_net_is_flagged(self):
        row=dict(day='2026-12-11',spend=967,adAccount=967,adReport=967,adNet=0,adStatus='金额相符')
        old=dict(row,day='2026-12-05')
        changed=[dict(row,**v) for v in [dict(spend=0),dict(adAccount=None),dict(adReport=968),dict(adNet=None),
                   dict(adNet=1),dict(day='2026-12-13'),dict(adStatus='总额待核')]]
        self.assertEqual(ops.quiet_ad_days([row,old,*changed],'2026-12-13'),[row])
        self.assertTrue(old['spentWithoutNet'])
        self.assertFalse(any(x['spentWithoutNet'] for x in changed))

    def test_publish_wait_does_not_hide_other_failures(self):
        sync=dict(failed=['昨日交易与流量复查'],busy=False)
        s=dict(sync=sync,days=[{},{}],coverage=dict(trade=1,traffic=0))
        ops.show_waiting(s)
        self.assertNotIn('waiting',sync)
        s['coverage']['traffic']=1
        sync['failed'].append('生成看板')
        ops.show_waiting(s)
        self.assertNotIn('waiting',sync)
        sync['failed'].pop()
        ops.show_waiting(s)
        self.assertTrue(sync['waiting'])

    def test_no_double_charge_and_action_links(self):
        row=['2026-12-05','r','sale',None,1,700,None,0,None,'退款','退款成功']
        tables={'returns':{'rows':[row]},'cash':{'rows':[]}}
        model=dict(unposted={'older':0},days=[],balance=None,missingSku=0,carePending=0)
        items=ops.signals(model,tables)
        self.assertEqual(items[0]['query'],'sale')
        self.assertEqual(items[0]['tab'],'exceptions')
        row[6]=700
        self.assertEqual(ops.signals(model,tables),[])
