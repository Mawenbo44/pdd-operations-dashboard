"""Offline evidence checks for the shop-scoped cashier collector."""
from contextlib import closing
import datetime as dt
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import collect_phase
import incremental_collect as collector
from incremental_profit import midnight, save_cache
import operations_status as ops


class FundsAccess(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder=Path(folder.name)
        collect_phase.initialize(self.folder)
        self.today=dt.datetime.now(ledger.TZ).date()
        self.yesterday=self.today-dt.timedelta(days=1)
        self.start=self.today-dt.timedelta(days=2)

    def test_only_requested_list_matches(self):
        begin=midnight(self.today)
        request=Mock(url='https://cashier.pinduoduo.com/bill/pagingQueryMallBalanceBillListForMms',
            method='POST',post_data_json=dict(pageNum=1,inclusiveBeginTime=begin,exclusiveEndTime=begin+86400))
        def matches():
            return collector.is_bill_query(request,self.today,self.today,1)
        self.assertTrue(matches())
        request.post_data_json['exclusiveEndTime']-=1
        self.assertTrue(matches())
        for change in (dict(pageNum=2),dict(inclusiveBeginTime=begin-86400),dict(exclusiveEndTime=begin)):
            old=request.post_data_json
            request.post_data_json=dict(old,**change)
            self.assertFalse(matches())
            request.post_data_json=old
        request.method='OPTIONS'
        self.assertFalse(matches())
        request.method='POST'
        request.url='https://example.invalid/bill/pagingQueryMallBalanceBillListForMms'
        self.assertFalse(matches())

    def quick(self,reader):
        info=dict(url='https://mms.pinduoduo.com/',webSocketDebuggerUrl='mock')
        save_cache(self.folder,dict(mid=1,since=str(self.start),through=str(self.today),sales={},
            refunds={},bills={},bill_days=[],order_days=[],refund_days=[]))
        with patch.object(collector,'find_pdd_page',return_value=info),patch.object(collector,'CDP'), \
             patch.object(collector,'resolve_mall_id',return_value=1),patch.object(collector,'merchant_pages',return_value={}), \
             patch.object(collector,'read_bills',reader),patch.object(collector,'collect_ads'):
            return collector.collect(self.folder,1,0)

    def test_quick_reuses_verified_closed_days_without_inventing_live_zeros(self):
        with closing(ledger.connect(self.folder)) as db:
            ledger.save_bills(db,1,self.start,self.yesterday,{}, {})
        read=Mock(return_value={})
        cache=self.quick(read)
        read.assert_called_once_with(0,1,self.today,self.today)
        self.assertEqual(cache['bill_days'],[str(self.today)])
        self.assertEqual(ledger.enrich(cache,self.folder,1)['bill_days'],ledger.dates(self.start,self.today))
        with closing(ledger.connect(self.folder)) as db,db:
            ledger.save_bills(db,2,self.yesterday,self.yesterday,{}, {})
            db.execute("update source_days set n=1 where mid=1 and day=?",(str(self.yesterday),))
        read.reset_mock()
        self.quick(read)
        read.assert_called_once_with(0,1,self.yesterday,self.today)

    def test_cooldown_skips_reads_then_rechecks_today_only(self):
        ledger.mark(self.folder,1,'bills','denied','拒绝访问（403）')
        read=Mock(return_value={})
        cache=self.quick(read)
        read.assert_not_called()
        self.assertEqual(cache['errors'],[ledger.CASH_DENIED_NOTE])
        with closing(ledger.connect(self.folder)) as db,db:
            db.execute("update source_state set stamp=? where mid=1",(str(self.start)+'T00:00:00+08:00',))
        result=self.quick(read)
        read.assert_called_once_with(0,1,self.today,self.today)
        self.assertEqual(result['bill_days'],[str(self.today)])
        with closing(ledger.connect(self.folder,True)) as db:
            status=db.execute("select status from source_state where mid=1 and source='bills'").fetchone()[0]
            self.assertEqual(status,'ok')

    def test_official_repair_keeps_expired_recheck_to_today(self):
        ledger.mark(self.folder,1,'bills','denied','拒绝访问（403）')
        with closing(ledger.connect(self.folder)) as db,db:
            db.execute("update source_state set stamp=? where mid=1",(str(self.start)+'T00:00:00+08:00',))
        with patch.object(collector,'read_bills',return_value={}) as read,patch('collect_details.resolve_mall_id'):
            ledger.collect_cash(self.folder,None,1,0,self.start,self.today)
        read.assert_called_once_with(0,1,self.today,self.today,detail={})

    def test_notice_keeps_real_time_and_historical_evidence_separate(self):
        now=dt.datetime.now(ledger.TZ)
        sync=dict(ok=False,busy=False,failed=['实时资金明细'])
        summary=dict(sync=sync,days=[dict(day=str(self.yesterday)),dict(day=str(self.today),cash=None,spend=0)],
                     today=str(self.today),coverage={'bills':1})
        bill=dict(status='denied',msg='拒绝访问（403）',stamp=now.isoformat())
        ops.explain_sync(self.folder,1,summary,dict(bills=bill),now)
        self.assertIn('已结日资金账单已核齐',sync['message'])
        self.assertIn('今日资金流水待核',sync['message'])
        self.assertIn('403',sync['message'])
        self.assertFalse(sync['ok'])
