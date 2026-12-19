"""A missing row or an interrupted browser must not starve other payments."""
from contextlib import nullcontext
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import discount_evidence as de
import serve_dashboard as server
import test_payment_reconciliation as fixtures


class DiscountCollection(unittest.TestCase):
    def setUp(self):
        f=self.f=fixtures.PaymentReconciliation()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.seed([(17,17),(2,2)])
        with f.db,f.aux:
            f.aux.execute("update parts set total=145")
            f.db.execute("""update detail_daily set payload=json_set(payload,'$.payOrdrAmt',
                          json_extract(payload,'$.payOrdrCnt')*145/100.0)""")
        patcher=patch('statement_sync.portal',side_effect=lambda *args:nullcontext(object()))
        self.portal=patcher.start()
        self.addCleanup(patcher.stop)
        patcher=patch('collect_details.resolve_mall_id',return_value=1)
        self.resolve=patcher.start()
        self.addCleanup(patcher.stop)
        self.done=[]
        self.amounts=dict(marketing=25,multi=0,threshold=0)

    def fetch(self,fn=None,**kwargs):
        def read(page,sn):
            self.done.append(sn)
            return fn(sn) if fn else self.amounts
        with patch.object(de,'read_detail',side_effect=read):
            return de.collect(self.f.root,None,1,123,**kwargs)

    def test_batches_resume_and_skip_a_single_bad_row(self):
        def read(sn):
            if sn==self.done[0]:raise de.DetailUnavailable('new promotion label')
            return self.amounts
        self.assertFalse(self.fetch(read,limit=12))
        self.assertEqual(len(self.done),12)
        with patch.object(server.account_manager,'get',return_value=dict(
                mall=1,id=self.f.root.name,status='ready')),patch.object(
                    server.account_manager,'BASE',self.f.root.parent):
            self.assertTrue(server.needs_discount_refresh(self.f.root))
        self.assertFalse(self.fetch(limit=30))
        self.assertEqual(len(set(self.done)),19)
        self.assertEqual(len(self.done),19)
        self.assertEqual(self.f.aux.execute('select count(*) from order_discounts').fetchone()[0],18)
        self.assertEqual(self.portal.call_count,2)
        self.assertFalse(self.fetch(limit=30))
        self.assertEqual(self.portal.call_count,2)
        with self.f.aux:self.f.aux.execute("update discount_attempts set retry='2000-01-01T00:00:00+08:00'")
        self.assertTrue(self.fetch())
        self.assertEqual(self.done[-1],self.done[0])
        self.assertEqual(self.f.aux.execute('select count(*) from discount_attempts').fetchone()[0],0)
        self.assertTrue(self.fetch())
        self.assertEqual(self.portal.call_count,3)

    def test_known_store_discounts_need_exact_paid_totals_and_unknowns_stop_repeating(self):
        from payment_reconciliation import read_checked
        labels=('店铺关注券','收藏券','复购券','限时立减','直播间专属券')
        for label in labels:
            self.assertEqual(de.parse([('0.25',label)]),self.amounts)
        self.assertEqual(de.parse([('0.25','跨店满减')]),dict(marketing=0,multi=0,threshold=25))
        def read(sn):
            if sn==self.done[0]:return de.parse([('0.25','店铺会员尊享券')])
            return de.parse([('0.25','店铺关注券')])
        self.assertFalse(self.fetch(read,limit=30))
        f=self.f
        sales={sn:[day,120,'1','red',1] for sn,day in f.db.execute('select sn,day from p_sale')}
        proof=read_checked(f.root,1,f.aux,dict(mid=1,stamp=ledger.stamp(),order_days=[f.a,f.b],sales=sales))
        self.assertFalse(proof[f.a]['verified'])
        self.assertIn('店铺会员尊享券',proof[f.a]['reason'])
        self.assertTrue(proof[f.b]['verified'])
        self.assertEqual(proof[f.b]['marketingDiscount'],50)
        self.assertEqual(len(self.done),19)
        with f.aux:
            f.aux.execute("update discount_attempts set retry='2000-01-01T00:00:00+08:00'")
        self.assertFalse(self.fetch(limit=30))
        self.assertEqual(len(self.done),19)
        with patch.object(de,'SOURCE_VERSION',de.SOURCE_VERSION+1):
            self.assertTrue(self.fetch(limit=30))
        self.assertEqual(len(self.done),20)
        self.assertEqual(f.aux.execute('select count(*) from discount_source_gaps').fetchone()[0],0)

    def test_never_echo_free_text_or_infer_a_platform_coupon(self):
        for source in ('平台券','渠道补贴','店铺会员券 13612345678','<img>','123-456','收件人张三优惠券'):
            with self.subTest(source=source),self.assertRaises(de.DetailUnavailable) as error:
                de.parse([('0.25',source)])
            if source not in ('平台券','渠道补贴'):
                self.assertNotIn(source,str(error.exception))

    def test_wrong_amount_is_quarantined_and_other_orders_still_progress(self):
        self.assertFalse(self.fetch(lambda sn:dict(self.amounts,marketing=24) if len(self.done)==1 else self.amounts,
                                    limit=40))
        self.assertEqual(self.f.aux.execute('select count(*) from order_discounts').fetchone()[0],18)
        self.assertEqual(len(self.done),19)
        self.assertFalse(self.fetch())
        self.assertEqual(len(self.done),19)

    def test_authentication_or_export_boundary_error_must_stop_the_batch(self):
        self.resolve.side_effect=[1,ValueError('shop mismatch')]
        with self.assertRaisesRegex(ValueError,'shop mismatch'):self.fetch()
        self.assertEqual(len(self.done),1)
        self.assertEqual(self.f.aux.execute('select count(*) from order_discounts').fetchone()[0],0)

    def test_browser_error_does_not_retry_same_order_forever_or_lose_progress(self):
        def interrupted(sn):
            if len(self.done)==2:raise TimeoutError()
            return self.amounts
        with self.assertRaises(TimeoutError):self.fetch(interrupted)
        self.assertEqual(self.f.aux.execute('select count(*) from order_discounts').fetchone()[0],1)
        self.assertFalse(self.fetch(limit=30))
        self.assertEqual(len(self.done),19)
        self.assertEqual(len(set(self.done)),19)

    def test_malformed_discount_and_unlabelled_lines_do_not_create_fictitious_coupons(self):
        for item in ('满.件打1折','满2件打99折','满2件打9..5折','满2.2件打8折','满1元减2元','渠道补贴'):
            with self.subTest(item=item),self.assertRaises(ValueError):de.parse([('0.01',item)])
        self.assertEqual(de.parse([('1.23','满10元减1.23元')])['threshold'],123)

    def test_order_identifier_cannot_match_a_substring(self):
        self.assertTrue(de._mentions_order('订单编号 123-4 详情','123-4'))
        for text in ('123-45','5123-4','123-4-5','5-123-4'):
            self.assertFalse(de._mentions_order(text,'123-4'))

    def test_one_continuation_before_report_only_in_a_full_or_repair_job(self):
        for mode,today,expect in [(True,False,1),('repair',False,1),(False,False,0),(True,True,0)]:
            with self.subTest(mode=mode,today=today),patch.object(server,'run_stage') as run,patch.object(
                    server,'needs_order_refresh',return_value=False),patch.object(
                    server,'needs_trade_refresh',return_value=False),patch.object(
                    server,'needs_discount_refresh',return_value=True),patch.object(
                    server,'update'),patch.object(server,'finish'):
                server._run_stages(mode,today,self.f.root,'test',None,None)
                called=[c.args[0][0] for c in run.call_args_list]
                self.assertEqual(called.count('order-discounts'),expect)
                if expect:
                    pos=called.index('order-discounts')
                    self.assertEqual(called[pos-1],'phase-data')
                    self.assertLess(pos,called.index('report'))
