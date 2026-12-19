"""Offline incremental sync and partial failure tests."""
import datetime as dt
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import collect_details
import detail_store
import incremental_collect as ic
from incremental_profit import read_cache, save_cache


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.today = dt.datetime.now(ic.TZ).date()
        self.yesterday = self.today-dt.timedelta(days=1)
        self.days = sorted([str(self.yesterday),str(self.today)])
        self.prior = dict(mid=1,since=self.days[0],through=self.days[1],sales={},refunds={},bills={},
                          ads={},stamp=dt.datetime.now(ic.TZ).isoformat())
        self.mock(ic,'find_pdd_page',dict(url='https://mms.pinduoduo.com/',webSocketDebuggerUrl='stub'))
        self.mock(ic,'CDP',Mock())
        self.identity = self.mock(ic,'resolve_mall_id',1)
        self.mock(ic.time,'sleep',None)
        self.pages = self.mock(ic,'merchant_pages',{})
        self.bills = self.mock(ic,'read_bills',{})
        self.ads = self.mock(collect_details,'promotions',[])

    def mock(self, module, key, result):
        m = patch.object(module,key,return_value=result)
        self.addCleanup(m.stop)
        return m.start()

    def collect(self):
        save_cache(self.root,self.prior)
        return ic.collect(self.root,1,0)

    def test_daily_live_reader_keeps_old_rows_but_only_grants_coverage_to_today(self):
        old=str(self.today-dt.timedelta(days=18))
        old_bill={'old':[old,'',-20,'技术服务费','技术服务费','']}
        sales={'a':[old,200,'12','蓝',1]}
        refunds={'r':[old,str(self.yesterday),'a',200,'退款成功']}
        self.prior.update(since=old,through=old,bills=old_bill,sales=sales,refunds=refunds)
        save_cache(self.root,self.prior)
        result=ic.collect(self.root,1,0,daily=True)
        self.assertEqual(result['errors'],[])
        self.assertEqual((result['bills'],result['sales'],result['refunds']),(old_bill,sales,refunds))
        self.assertEqual(self.pages.call_count,2)
        order,refund=[c.args[2] for c in self.pages.call_args_list]
        self.assertEqual(order['groupStartTime'],ic.midnight(self.yesterday))
        self.assertEqual(refund['startCreatedTime'],ic.midnight(self.today))
        self.bills.assert_called_once_with(0,1,self.today,self.today)
        self.assertEqual(self.ads.call_count,1)
        self.assertEqual(self.ads.call_args.args[3:5],(self.today,self.today))
        for key in ('order_days','refund_days','bill_days','ad_days'):
            self.assertEqual(result[key],[str(self.today)])

    def test_daily_live_failure_cannot_convert_yesterdays_partial_activity_to_a_close(self):
        self.prior.update(through=str(self.yesterday),
                          refunds={'q':[str(self.yesterday),None,'a',200,'待处理']})
        save_cache(self.root,self.prior)
        self.pages.side_effect=ValueError('网络中断')
        result=ic.collect(self.root,1,0,daily=True)
        self.assertEqual(result['refunds'],self.prior['refunds'])
        self.assertTrue(result['errors'])
        self.assertEqual(result['refund_days'],[])
        self.assertEqual(result['order_days'],[])
        self.assertEqual(result['bill_days'],[str(self.today)])

    def test_live_bill_window_ignores_retired_dates_and_retries_real_gaps(self):
        import business_ledger as ledger
        import collect_phase
        from contextlib import closing
        collect_phase.initialize(self.root)
        first=self.today-dt.timedelta(days=89)
        with closing(ledger.connect(self.root)) as db:
            ledger.save_bills(db,1,first,self.yesterday,{}, {})
        for age in (89,90,91,365):
            with self.subTest(age=age):
                start=str(self.today-dt.timedelta(days=age))
                old={'old':[start,'',-10,'技术服务费','技术服务费','']}
                known_ads=dict.fromkeys(ic.calendar_days(dt.date.fromisoformat(start),self.yesterday),0)
                self.prior.update(since=start,bill_days=[],bills=old,ads=known_ads)
                self.bills.reset_mock()
                result=self.collect()
                self.assertEqual(result['errors'],[])
                self.assertEqual(result['bills'],old)
                self.bills.assert_called_once_with(0,1,self.today,self.today)
        with closing(ledger.connect(self.root)) as db:
            ledger.failure(db,1,'bills',first,first)
        self.bills.reset_mock()
        self.bills.side_effect=[{},ValueError('temporary'),{},{}]
        self.assertTrue(ic.collect(self.root,1,0)['errors'])
        recovered=ic.collect(self.root,1,0)
        self.assertEqual(recovered['errors'],[])
        self.assertEqual(recovered['bills'],old)
        self.assertEqual([c.args[2:] for c in self.bills.call_args_list],
                         [(self.today,self.today),(first,first)]*2)

    def test_incremental_window_crossing_midnight_is_not_finalized(self):
        class Clock(dt.datetime):
            current=dt.datetime.combine(self.today,dt.time(23,59,59),ic.TZ)
            @classmethod
            def now(cls,tz=None):
                return cls.current.astimezone(tz)
        def live(*args):
            Clock.current+=dt.timedelta(seconds=2)
            return {}
        self.bills.side_effect=live
        with patch.object(dt,'datetime',Clock):
            result=self.collect()
            self.assertEqual(result['bill_days'],[str(self.yesterday)])
            self.assertIn(str(self.today),result['errors'][0])
            self.assertEqual(ic.collect(self.root,1,0)['errors'],[])
            self.assertIn(str(self.today),read_cache(self.root,1)['bill_days'])

    def test_daily_quick_crossing_midnight_revokes_every_intraday_source(self):
        class Clock(dt.datetime):
            current=dt.datetime.combine(self.today,dt.time(23,59,59),ic.TZ)
            @classmethod
            def now(cls,tz=None):return cls.current.astimezone(tz)
        def read(*args):
            Clock.current+=dt.timedelta(seconds=2)
            return {}
        self.bills.side_effect=read
        with patch.object(dt,'datetime',Clock):
            result=ic.collect(self.root,1,0,daily=True)
            self.assertTrue(result['errors'])
            for key in ('order_days','refund_days','bill_days','ad_days'):
                self.assertNotIn(str(self.today),result[key])

    def test_legacy_zero_and_complete_days(self):
        result = self.collect()
        for key in ('order_days','refund_days','bill_days','ad_days'):
            self.assertEqual(result[key],self.days)
        self.assertEqual(result['ads'],dict.fromkeys(self.days,0))
        self.assertEqual(result['errors'],[])

    def test_invalid_snapshot_requeues_old_days_without_losing_stored_rows(self):
        day=str(self.today-dt.timedelta(days=4))
        self.prior.update(since=day,stamp='2099-01-01T00:00:00+08:00',order_days=[day],
                          sales={'old':[day,100,'1','red',1]})
        self.pages.side_effect=RuntimeError('offline')
        partial=self.collect()
        self.assertNotIn(day,partial['order_days'])
        self.assertEqual(partial['sales']['old'],self.prior['sales']['old'])
        self.assertNotIn(day,read_cache(self.root,1)['order_days'])

    def test_legacy_previews_preserve_rows_but_never_grant_a_closed_day(self):
        day=self.days[0]
        for changes in ({'since':None},{'through':'wrong'},{'since':str(self.today+dt.timedelta(days=1))}):
            data=dict(self.prior,order_days=self.days,**changes)
            data['quick']=[dict(sn='old',ordered=day)]
            data.pop('bills')
            save_cache(self.root,data)
            preview=read_cache(self.root,1)
            self.assertEqual(preview['quick'],data['quick'])
            self.assertFalse(preview['stamp'])
            self.assertTrue(all(preview[k]==[] for k in ('order_days','refund_days','bill_days','ad_days')))
            self.assertLessEqual(preview['since'],day)
            self.assertEqual(preview['through'],str(self.today))
            result=ic.collect(self.root,1,0)
            self.assertIn(day,result['order_days'])
            self.assertTrue(result['stamp'])

    def test_future_end_date_cannot_prevent_a_valid_recollection(self):
        tomorrow=str(self.today+dt.timedelta(days=1))
        self.prior.update(through=tomorrow,stamp=tomorrow+'T00:30:00+08:00',
                          order_days=self.days+[tomorrow])
        save_cache(self.root,self.prior)
        repaired=read_cache(self.root,1)
        self.assertFalse(repaired['order_days'])
        self.assertEqual(repaired['through'],str(self.today))
        # Reading an unusable cursor must not rewrite the file.
        import json
        self.assertEqual(json.loads((self.root/'incremental-v1.json').read_text())['through'],tomorrow)
        updated=ic.collect(self.root,1,0)
        self.assertEqual(updated['order_days'],self.days)
        self.assertEqual(updated['through'],str(self.today))
        self.assertFalse(updated['errors'])

    def test_official_ads_only_cover_the_matching_closed_shop_day(self):
        import business_ledger as ledger, merchant_exports, promotion_goods
        from contextlib import closing
        with closing(ledger.connect(self.root)) as db,db:
            merchant_exports.init(db)
            promotion_goods.init(db)
            for day in self.days:
                db.execute("insert into promotion_report values(1,?,0,?,'proof')",(day,ledger.stamp()))
                db.execute("""insert into ad_performance select mid,day,0,0,0,0,0,0,0,0,checked,digest
                              from promotion_report where day=?""",(day,))
                db.execute("insert into campaign_days values(1,?,0,0,0,?,'goods')",(day,ledger.stamp()))
        self.ads.side_effect=RuntimeError('frequency: stop')
        result=self.collect()
        self.assertEqual(result['ad_failed'],[self.days[1]])
        self.assertNotIn(self.days[0],result['ads'])
        self.assertEqual(ledger.closed_ad_reports(self.root,1,self.today,goods=True),{self.days[0]})
        self.assertFalse(ledger.closed_ad_reports(self.root,2,self.today))
        from promotion_goods import valid_days
        with closing(ledger.connect(self.root)) as db:
            for table in ('promotion_report','campaign_days'):
                with self.subTest(table=table):
                    db.execute("update "+table+" set checked='2099-01-01T12:00:00+08:00'")
                    self.assertFalse(valid_days(db,1))
                    db.rollback()
            self.assertEqual(set(valid_days(db,1)),{self.days[0]})
        with closing(ledger.connect(self.root)) as db,db:
            db.execute('update campaign_days set n=1')
        self.assertFalse(ledger.closed_ad_reports(self.root,1,self.today,goods=True))
        self.assertEqual(ledger.closed_ad_reports(self.root,1,self.today),{self.days[0]})
        with closing(ledger.connect(self.root)) as db,db:
            db.execute("update ad_performance set digest='unmatched'")
        self.assertFalse(ledger.closed_ad_reports(self.root,1,self.today))

    def test_funds_denial_does_not_hide_order_or_refund_updates(self):
        from business_ledger import CashDenied
        self.bills.side_effect=CashDenied('sensitive')
        result=self.collect()
        self.assertEqual(result['order_days'],self.days)
        self.assertEqual(result['refund_days'],self.days)
        self.assertEqual(result['bill_days'],[])
        self.assertEqual(result['errors'],['实时资金访问受限，历史账单单独核验'])

    def test_verified_quick_sync_clears_only_expired_denial_for_this_shop(self):
        from contextlib import closing
        import business_ledger as ledger
        for mid in (1,2):ledger.mark(self.root,mid,'bills','denied','denied')
        with closing(ledger.connect(self.root)) as db:
            def denied():
                return [row[0] for row in db.execute("select mid from source_state where status='denied' order by mid")]
            ledger.cash_recovered(self.root,1)
            self.assertEqual(denied(),[1,2])
            with db:db.execute("update source_state set stamp=?",(self.days[0]+'T00:00:00+08:00',))
            self.bills.side_effect=ValueError('incomplete')
            self.collect()
            self.assertEqual(denied(),[1,2])
            self.bills.side_effect=None
            self.collect()
            self.assertEqual(denied(),[2])

    def test_order_failure_preserves_cache_and_bills_still_publish(self):
        self.prior['sales'] = {'x':[self.days[0],1300,'g','s',1]}
        self.bills.return_value = {'b':[self.days[1],'x',1300,'交易收入','','']}
        result = self.collect()
        self.assertEqual(result['sales'],self.prior['sales'])
        self.assertEqual(result['order_days'],[])
        self.assertEqual(result['refund_days'],self.days)
        self.assertEqual(result['bill_days'],self.days)
        self.assertEqual(read_cache(self.root,1)['bills'],self.bills.return_value)
        self.assertIn('订单',result['errors'][0])

    def test_changed_bill_keeps_previous_identity_and_signed_amount(self):
        row=[self.days[0],'order-a',-800,'退款','退款','']
        for index,value in ((0,self.days[1]),(1,'order-b'),(2,800),(2,-799)):
            with self.subTest(index=index,value=value):
                self.prior['bills']={'a':row.copy()}
                changed=row.copy()
                changed[index]=value
                self.bills.return_value={'a':changed}
                result=self.collect()
                self.assertEqual(result['bill_days'],[])
                self.assertEqual(read_cache(self.root,1)['bills']['a'],row)

    def test_bills_missing_old_id_and_refund_exception_do_not_invent_zeros(self):
        self.prior['bills'] = {'b':[self.days[0],'x',-8,'扣款','','']}
        self.pages.side_effect = [{},ValueError('not public')]
        result = self.collect()
        self.assertEqual(result['order_days'],self.days)
        self.assertEqual(result['refund_days'],[])
        self.assertEqual(result['bill_days'],[])
        self.assertEqual(result['bills'],self.prior['bills'])
        self.assertNotIn('not public',str(result['errors']))

    def test_stale_ad_does_not_survive_failed_refresh_as_verified(self):
        self.prior['through'] = self.days[0]
        self.prior['ads'] = {self.days[0]:120}
        self.ads.side_effect = RuntimeError('frequency: endpoint unavailable')
        result = self.collect()
        self.assertEqual(result['ad_days'],[])
        self.assertEqual(result['ad_failed'],self.days)
        self.assertEqual(result['ads'],self.prior['ads'])
        self.assertEqual(self.ads.call_count,1)

    def test_reuse_verified_zero_and_ignore_incomplete_promotion_day(self):
        db = detail_store.connect(self.root/'pdd.db')
        try:
            detail_store.save_promotion_day(db,1,self.yesterday,[],'api')
            detail_store.mark_days(db,1,'promotion',[self.today],'missing')
        finally:
            db.close()
        self.ads.return_value = ['1.23',0.5]
        result = self.collect()
        self.assertEqual(self.ads.call_count,1)
        self.assertEqual(result['ads'],{self.days[1]:173})
        self.assertEqual(result['ad_days'],[self.days[1]])
        self.assertEqual(result['ad_failed'],[])

    def test_missing_historical_bill_window_retried_independently(self):
        first = self.today-dt.timedelta(days=6)
        self.prior.update(since=str(first),bill_days=sorted(ic.calendar_days(first+dt.timedelta(days=1),self.today)))
        self.bills.side_effect = [{},ValueError('partial')]
        result = self.collect()
        self.assertNotIn(str(first),result['bill_days'])
        self.assertIn(str(first),result['order_days'])
        self.assertEqual(self.bills.call_count,2)
        self.assertEqual(self.pages.call_count,2)
        self.bills.side_effect = None
        updated = ic.collect(self.root,1,0)
        self.assertIn(str(first),updated['bill_days'])
        self.assertEqual(updated['errors'],[])

    def test_shop_change_aborts_entire_publish(self):
        self.identity.side_effect = [1,ValueError('mall_id_mismatch')]
        with self.assertRaisesRegex(ValueError,'mall_id_mismatch'):
            self.collect()
        self.assertEqual(read_cache(self.root,1),self.prior)

    def test_overnight_grouping_and_unconfirmed_refund_do_not_move_revenue(self):
        order=dict(order_time=ic.midnight(self.yesterday)+80000,confirm_time=ic.midnight(self.today)+200,
                   pay_status=2,order_status_str='已发货',goods_amount=890,shipping_amount=0,
                   merchant_discount=10,goods_id=51,spec='小',goods_number=1)
        refund=dict(order,pay_status=4,order_status_str='未成交，退款成功',confirm_time=None)
        prior=dict(order,confirm_time=ic.midnight(self.yesterday)+83000)
        self.pages.return_value={'closed':order,'void':refund,'other':prior}
        ic.collect_orders(None,self.prior,self.today,self.today)
        self.assertEqual(self.pages.call_args.args[2]['groupStartTime'],ic.midnight(self.yesterday))
        self.assertEqual(self.prior['sales'],{'closed':[str(self.today),880,'51','小',1]})
        with self.assertRaises(ValueError):ic.confirmed_day(dict(refund,confirm_time=order['confirm_time']))
        with self.assertRaises(ValueError):ic.confirmed_day(dict(order,confirm_time=None))

    def test_first_attempt_failure_has_explicit_empty_coverage(self):
        self.pages.side_effect = ValueError('partial')
        self.bills.side_effect = ValueError('partial')
        self.ads.side_effect = RuntimeError('cooldown')
        result = ic.collect(self.root,1,0)
        for key in ('order_days','refund_days','bill_days','ad_days'):
            self.assertEqual(result[key],[])
        self.assertEqual(len(result['errors']),4)


if __name__ == '__main__':
    unittest.main()
