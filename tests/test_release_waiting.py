"""Publication delays cannot hide transaction, ad or product failures."""
import datetime as dt
import subprocess
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import collect_details as cd
import serve_dashboard as sd
import operations_status as ops


class PublicationTiming(unittest.TestCase):
    def test_only_yesterdays_early_publication_is_pending(self):
        now=dt.datetime(2026,12,15,2,59,tzinfo=cd.TZ)
        parts=dict(goods=dict(ok=True),promotion=dict(ok=True,remaining=0),
                   daily=dict(ok=False,pending=['2026-12-14','2026-12-15']))
        result=dict(ok=False,sections=parts)
        self.assertTrue(cd.awaiting_yesterday(result,now))
        self.assertFalse(cd.awaiting_yesterday(result,now+dt.timedelta(minutes=1)))
        self.assertTrue(cd.pending_yesterday_only(result,now+dt.timedelta(minutes=1)))
        for key,value in (('goods',dict(ok=False)),('promotion',dict(ok=False)),
                          ('promotion',dict(ok=True,remaining=1)),('daily',dict(reason='permission')),
                          ('daily',dict(pending=['2026-12-13','2026-12-14']))):
            self.assertFalse(cd.awaiting_yesterday(dict(result,sections={**parts,key:value}),now))

    def test_stage_and_next_job_keep_separate_states(self):
        failures={'details':3}
        def run(args):
            if args[0] in failures:raise subprocess.CalledProcessError(failures[args[0]],args)
        with patch.object(sd,'run_stage',run),patch.object(sd,'persist'),patch.dict(sd.state),patch.object(sd.job_history,'begin',return_value=None):
            sd.sync_stages(False,False)
            self.assertTrue(sd.state['waiting'])
            self.assertFalse(sd.state['ok'])
            self.assertEqual(sd.state['failed'],[])
            self.assertIn('05:00',sd.state['message'])
            failures['quick-sync']=4
            sd.sync_stages(False,False)
            self.assertFalse(sd.state['waiting'])
            self.assertIn('实时资金明细',sd.state['failed'])
            self.assertIn('昨日日报待发布',sd.state['failed'])
            failures.clear()
            sd.sync_stages(False,False)
            self.assertTrue(sd.state['ok'])
            self.assertFalse(sd.state['waiting'])

    def test_final_recheck_uses_same_shop_after_import_without_hiding_other_failures(self):
        calls=[]
        def run(args):
            calls.append(args[0])
            if args[0]=='details':raise subprocess.CalledProcessError(5,args)
            if args[0]=='quick-sync' and cash_failed:raise subprocess.CalledProcessError(4,args)
        def needs(folder,day):
            self.assertEqual(folder,'synthetic')
            self.assertIn('phase-data',calls)
            self.assertIn('profit-refresh',calls)
            return missing
        with patch.object(sd,'run_stage',run),patch.object(sd,'persist'),patch.dict(sd.state),\
             patch.dict(sd.os.environ,{'PDD_ACCOUNT_DIR':'synthetic'}),\
             patch.object(sd,'needs_trade_refresh',needs),patch.object(sd.job_history,'begin',return_value=None):
            for missing,cash_failed,expected in [(False,False,[]),(True,False,['昨日日报待核']),
                                                  (False,True,['实时资金明细'])]:
                calls.clear()
                sd.sync_stages(True,False)
                self.assertEqual(sd.state['failed'],expected)
                self.assertEqual(sd.state['ok'],not expected)
                self.assertFalse(sd.state['waiting'])

    def test_opposing_payment_deltas_never_cancel_out(self):
        now=dt.datetime(2026,12,15,5,tzinfo=ops.TZ)
        sync=dict(ok=False,busy=False,failed=['生成看板'])
        rows=[dict(day=f'2026-12-{i}',payment=dict(orderDelta=0,amountDelta=n))
              for i,n in [(12,101),(13,-101)]]
        ops.explain_sync('.',1,dict(days=rows,today='2026-12-15',sync=sync),{},now)
        self.assertIn('2 天支付笔数一致',sync['message'])
        self.assertIn('¥2.02',sync['message'])
