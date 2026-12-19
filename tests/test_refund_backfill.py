from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import collect_details
from incremental_profit import midnight
import order_evidence
import profit_store
import refund_backfill as backfill


def order(n):
    return '110101-' + f'{n:015d}'


class CrossWindow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.today = dt.datetime.now(ledger.TZ).date()
        self.first = self.today - dt.timedelta(days=89)
        self.last = self.today - dt.timedelta(days=1)
        self.opened = self.first - dt.timedelta(days=15)
        self.closed = self.first + dt.timedelta(days=1)
        self.posted = self.first + dt.timedelta(days=3)
        self.main = self.folder/'pdd.db'
        with patch.object(profit_store, 'DB', self.main), closing(profit_store.connect()) as db, db:
            db.execute('create table detail_daily(mall_id integer)')
            db.execute('insert into detail_daily values(5)')
            db.execute("insert into p_loaded values(5,'refunds',?,?,0)", (str(self.first), str(self.last)))
        with closing(ledger.connect(self.folder)) as db, db:
            order_evidence.init(db)
            ledger.record(db, 5, 'refunds', {str(self.closed): 0})
        self.patcher('profit_collect.resolve_mall_id',return_value=5)
        self.post = self.patcher('collect_details.post')
        self.identity = self.patcher('collect_details.resolve_mall_id', return_value=5)

    def patcher(self, name, **kwargs):
        ctx = patch(name, **kwargs)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def run_collect(self):
        return backfill.collect(self.folder, None, 5, self.first, self.last)

    def collect_with_history(self):
        shop=dict(mall_id=5,cdp_port=9001,name='新店铺')
        return backfill.collect(self.folder,None,5,self.first,self.last,bound_shop=shop)

    def batch_rows(self):
        for n in range(1,14):self.bill(n)
        before=self.first-dt.timedelta(days=2)
        return [self.row(n,createdAt=midnight(before)) for n in range(1,14)]

    def test_batch_only_certifies_target_debits_and_never_fills_application_days(self):
        rows=self.batch_rows()
        # Same amount in the same list but no charge in the shop.
        rows.append(dict(rows[0],id='extra',orderSn=order(99)))
        rows.append(dict(rows[0],id='closed',afterSalesTitle='退款关闭',closeTime=None))
        with patch('profit_collect.post',return_value={'total':len(rows),'list':rows}) as pages:
            result=self.collect_with_history()
            self.assertEqual((result['matched'],result['cases'],result['remaining']),(13,13,0))
            self.assertEqual(self.collect_with_history()['remaining'],0)
            pages.assert_called_once()
            req=pages.call_args.args[3]
            self.assertEqual(req['endCreatedTime'],midnight(self.first)-1)
            self.assertGreaterEqual(req['startCreatedTime'],midnight(self.first-dt.timedelta(days=14)))
        self.post.assert_not_called()
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertEqual(db.execute('select count(*) from cases').fetchone()[0],13)
            self.assertFalse(db.execute('select 1 from refund_rechecks').fetchone())
            self.assertEqual(set(ledger.verified_days(db,5,'refunds')),{str(self.closed)})
        with closing(sqlite3.connect(self.main)) as db:
            self.assertEqual(db.execute("select count(*) from p_loaded").fetchone()[0],1)
            self.assertFalse(db.execute("select 1 from profit_source where data like '%internal_field%'").fetchone())

    def test_batch_merges_only_authenticated_other_window_claims_and_recovers_missing_cash_once(self):
        rows=self.batch_rows()
        prev=self.first-dt.timedelta(days=1)
        # An unrelated new charge on the same order is not a reason to drop the first claim.
        self.bill(1,bid='later',value=-80,day=self.last)
        later=self.row(1,id='later',createdAt=midnight(self.last),closeTime=midnight(self.last),refundAmount=80)
        with closing(ledger.connect(self.folder)) as db:
            order_evidence.cases(db,5,{'later':later},self.last,self.last)
        with closing(sqlite3.connect(self.main)) as db,db:
            db.execute("insert into p_ref values(5,'later',?,'退款成功',?,80,'')",(order(1),str(self.last)))
            db.execute("create table if not exists profit_source(shop,kind,id,data,primary key(shop,kind,id))")
            db.execute("insert into profit_source values(5,'refunds','later',?)",(json.dumps(later),))
        rows.append(dict(rows[0],id='early',closeTime=midnight(prev),refundAmount=150))
        def cash(folder,cdp,mid,port,a,b):
            self.assertEqual((folder,mid,port,a,b),(self.folder,5,9001,prev,prev))
            self.bill(1,bid='early',value=-150,day=prev)
        with patch('profit_collect.post',return_value={'total':len(rows),'list':rows}),\
             patch('business_ledger.collect_cash',side_effect=cash) as pull:
            result=self.collect_with_history()
            self.assertEqual((result['matched'],result['cases'],result['remaining']),(13,14,0))
            self.assertEqual(self.collect_with_history()['remaining'],0)
            pull.assert_called_once()
        self.post.assert_not_called()
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertEqual([tuple(r) for r in db.execute('select day,amount from cases where sn=? order by day',
                (order(1),))],[(str(prev),150),(str(self.closed),300),(str(self.last),80)])
        with closing(sqlite3.connect(self.main)) as db:
            self.assertEqual(db.execute("select data from profit_source where id='later'").fetchone()[0],json.dumps(later))

    def _replay_prior_debit(self, *, intraday=False, voucher=False):
        prev=self.first-dt.timedelta(days=1)
        self.bill()
        self.result(self.row(),self.row(id='early',closeTime=midnight(prev),refundAmount=150))
        if voucher:
            self.bill(bid='separate',value=-150,coupon=True)
        if intraday:
            self.bill(bid='early',value=-150,day=prev)
            with closing(ledger.connect(self.folder)) as db,db:
                ledger.record(db,5,'bills',{str(prev):1},observed_at=str(prev)+'T22:00:00+08:00')
        def read(port,mid,start,end,*,detail):
            self.assertEqual((port,mid,start,end),(9001,5,prev,prev))
            detail['early']={}
            return {'early':[str(prev),order(1),-150,'退款','退款','']}
        with patch('incremental_collect.read_bills',side_effect=read) as pull:
            self.assertEqual(self.collect_with_history(),dict(requested=1,matched=1,cases=2,remaining=0))
            self.assertEqual(self.collect_with_history()['remaining'],0)
            pull.assert_called_once()
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertGreater(ledger.verified_days(db,5,'bills')[str(prev)][:10],str(prev))
            self.assertEqual(db.execute("select sum(amount) from bills where kind='退款'").fetchone()[0],-450)
            self.assertEqual(db.execute("select sum(amount) from cases").fetchone()[0],450)

    def test_prior_intraday_statement_requires_closed_reread_even_if_total_matches(self):
        self._replay_prior_debit(intraday=True)

    def test_separate_voucher_cannot_mask_a_missing_earlier_principal_of_equal_value(self):
        self._replay_prior_debit(voucher=True)

    def test_prior_coupon_is_rechecked_separately_when_both_principals_already_arrived(self):
        prev=self.first-dt.timedelta(days=1)
        self.bill()
        self.bill(bid='earlier',value=-150)
        self.result(self.row(),self.row(id='early',closeTime=midnight(prev),refundAmount=150,returnCouponAmount=50))
        def read(port,mid,start,end,*,detail):
            self.assertEqual((start,end),(prev,prev))
            detail['v']={}
            return {'v':[str(prev),order(1),-50,'优惠券结算','退款退优惠券','']}
        with patch('incremental_collect.read_bills',side_effect=read) as pull:
            self.assertEqual(self.collect_with_history()['matched'],1)
            pull.assert_called_once()
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertEqual(tuple(db.execute("select amount,coupon from cases where ref='early'").fetchone()),(150,50))

    def test_reopen_does_not_certify_a_partial_statement_or_overwrite_prior_cash(self):
        prev=self.first-dt.timedelta(days=1)
        self.bill()
        self.bill(bid='early',value=-150,day=prev)
        self.result(self.row(),self.row(id='early',closeTime=midnight(prev),refundAmount=150))
        with closing(ledger.connect(self.folder)) as db,db:
            ledger.record(db,5,'bills',{str(prev):1},observed_at=str(prev)+'T22:00:00+08:00')
        with patch('incremental_collect.read_bills',return_value={}) as pull:
            with self.assertRaisesRegex(ValueError,'账单少于历史核验笔数'):
                self.collect_with_history()
            self.assertEqual(self.collect_with_history()['remaining'],1)
            pull.assert_called_once()
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertNotIn(str(prev),ledger.verified_days(db,5,'bills'))
            self.assertEqual(db.execute("select amount from bills where bid='early'").fetchone()[0],-150)
            self.assertFalse(db.execute("select 1 from cases").fetchone())
        with closing(sqlite3.connect(self.main)) as db:
            self.assertFalse(db.execute("select 1 from p_ref").fetchone())

    def test_bad_prior_pages_or_wrong_shop_do_not_certify_any_claim(self):
        rows=self.batch_rows()
        with patch('profit_collect.post',return_value={'total':14,'list':rows+[dict(rows[0],id='x',mallId=8)]}):
            with self.assertRaises(ValueError):self.collect_with_history()
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertFalse(db.execute('select 1 from cases').fetchone())
        self.post.assert_not_called()

    def test_empty_batch_and_individual_budget_are_both_bounded_across_retries(self):
        self.batch_rows()
        self.result()
        with patch('profit_collect.post',return_value={'total':0,'list':[]}) as pages:
            self.assertEqual(self.collect_with_history()['remaining'],13)
            self.assertEqual(self.collect_with_history()['remaining'],13)
            pages.assert_called_once()
        self.assertEqual(self.post.call_count,12)

    def test_current_sales_never_trigger_history_or_duplicate_an_order_day(self):
        self.batch_rows()
        self.result()
        with closing(ledger.connect(self.folder)) as db,db:
            db.executemany("insert into parts(mid,sn,line,day) values(5,?,1,?)",
                           ((order(n),str(self.first)) for n in range(1,14)))
        with patch('profit_collect.post') as pages:
            self.assertEqual(self.collect_with_history()['requested'],12)
            pages.assert_not_called()

    def test_batch_rejects_a_missing_page_or_application_outside_requested_window(self):
        rows=self.batch_rows()
        with patch('profit_collect.post',side_effect=[dict(total=14,list=rows),dict(total=14,list=[])]) as pages:
            with self.assertRaisesRegex(ValueError,'分页不完整'):self.collect_with_history()
            self.assertEqual(pages.call_count,2)
        with closing(ledger.connect(self.folder)) as db,db:
            self.assertFalse(db.execute('select 1 from cases').fetchone())
            db.execute("update source_state set stamp=? where source='refund_batch_request'",
                       (str(self.last)+'T12:00:00+08:00',))
        rows[-1]['createdAt']=midnight(self.first)
        with patch('profit_collect.post',return_value=dict(total=13,list=rows)):
            with self.assertRaisesRegex(ValueError,'申请日超出范围'):self.collect_with_history()
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertFalse(db.execute('select 1 from cases').fetchone())
        self.post.assert_not_called()

    def test_neither_future_nor_naive_cash_observation_is_an_authority(self):
        self.bill()
        for stamp in (str(self.last)+'T05:00:00','2999-05-05T05:00:00+08:00'):
            with closing(ledger.connect(self.folder)) as db,db:
                db.execute("update source_days set stamp=? where mid=5 and source='bills'",(stamp,))
            self.assertEqual(backfill._save(self.folder,5,order(1),[self.row()]),0)
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertFalse(db.execute('select 1 from cases').fetchone())
        with closing(sqlite3.connect(self.main)) as db:
            self.assertFalse(db.execute('select 1 from p_ref').fetchone())

    def bill(self, n=1, mid=5, *, bid=None, value=-300, day=None, coupon=False, shipping=False):
        posted = day or self.posted
        with closing(ledger.connect(self.folder)) as db, db:
            db.execute('insert into bills values(?,?,?,?,?,?,?,?,?)',
                       (mid, bid or str(n), str(posted), order(n), value,
                        '优惠券结算' if coupon else '退款', '退款退优惠券' if coupon else '退款',
                        '售后费用-运费补偿' if shipping else '', '{}'))
            count = db.execute("select count(*) from bills where mid=? and day=?", (mid, str(posted))).fetchone()[0]
            ledger.record(db, mid, 'bills', {str(posted): count})

    def row(self, n=1, **updates):
        return dict(dict(id=f'ref{n}', orderSn=order(n), afterSalesTitle='仅退款，退款成功',
                         createdAt=midnight(self.opened), closeTime=midnight(self.closed)*1000, refundAmount=300,
                         goodsSpec='试算装', goodsNumber=1, returnCouponAmount=0, internal_field='filtered'), **updates)

    def result(self, *rows):
        self.post.return_value = {'list': list(rows), 'total': len(rows)}

    def test_unmatched_debit_has_priority_over_older_open_applications(self):
        pending=self.row(1,afterSalesTitle='待处理',closeTime=None)
        with closing(ledger.connect(self.folder)) as db,db:
            order_evidence.cases(db,5,{'ref1':pending},self.opened,self.opened)
            db.execute("update source_days set stamp=? where day=? and source='refunds'",
                       (str(self.last)+'T12:00:00+08:00',str(self.opened)))
        self.bill(2)
        self.result(self.row(2))
        with patch.object(backfill,'MAX_ORDERS',1):
            self.assertEqual(self.run_collect(),dict(requested=1,matched=1,cases=1,remaining=1))
            self.assertEqual(self.run_collect(),dict(requested=0,matched=0,cases=0,remaining=1))
        self.post.assert_called_once()
        self.assertEqual(self.post.call_args.args[3]['searchText'],order(2))

    def test_pending_coupon_survives_lookup_without_coupon_field(self):
        with closing(ledger.connect(self.folder)) as db:
            pending = self.row(afterSalesTitle='处理中',returnCouponAmount=50)
            order_evidence.cases(db,5,{'ref1':pending},self.opened,self.opened)
        self.bill()
        self.bill(bid='coupon',coupon=True,value=-50)
        self.result(self.row(refundAmount=350,returnCouponAmount=None))
        self.assertEqual(self.run_collect()['matched'],1)
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertEqual(db.execute('select coupon from cases').fetchone()[0],50)
        with closing(sqlite3.connect(self.main)) as db:
            self.assertEqual(json.loads(db.execute('select data from profit_source').fetchone()[0])['returnCouponAmount'],50)

    def test_pending_coupon_needs_matching_debit(self):
        with closing(ledger.connect(self.folder)) as db:
            pending = self.row(afterSalesTitle='处理中',returnCouponAmount=50)
            order_evidence.cases(db,5,{'ref1':pending},self.opened,self.opened)
        self.bill()
        row = self.row()
        del row['returnCouponAmount']
        self.result(row)
        self.assertEqual(self.run_collect()['matched'],0)
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertEqual(tuple(db.execute('select day,coupon from cases').fetchone()),(None,50))

    def test_recovered_transaction_preserves_evidence_and_original_dates(self):
        self.bill()
        self.bill(bid='coupon', coupon=True, value=-50)
        self.result(self.row(refundAmount=350, returnCouponAmount=50))
        self.assertEqual(self.run_collect(), dict(requested=1, matched=1, cases=1, remaining=0))
        self.assertEqual(self.identity.call_count, 2)
        self.assertEqual(self.post.call_args.args[3],
                         dict(orderByCreatedAtDesc=True, searchText=order(1), pageNumber=1, pageSize=50))
        with closing(ledger.connect(self.folder, True)) as db:
            ref = db.execute('select * from cases').fetchone()
            self.assertEqual((ref['opened'], ref['day']), (str(self.opened), str(self.closed)))
            self.assertEqual((ref['amount'], ref['coupon']), (350, 50))
            self.assertEqual(set(ledger.verified_days(db, 5, 'refunds')), {str(self.closed)})
            self.assertEqual(db.execute('select count(*) from parts').fetchone()[0], 0)
        with closing(sqlite3.connect(self.main)) as db:
            self.assertEqual(db.execute('select day,cents from p_ref').fetchall(), [(str(self.closed), 350)])
            self.assertEqual(db.execute("select lo,hi,rows from p_loaded").fetchall(),
                             [(str(self.first), str(self.last), 0)])
            source = json.loads(db.execute('select data from profit_source').fetchone()[0])
            self.assertNotIn('internal_field', source)
        self.assertEqual(self.run_collect()['remaining'], 0)
        self.post.assert_called_once()

    def test_only_authorized_verified_principal_is_searched(self):
        self.bill(1, mid=6)
        self.bill(2, shipping=True)
        self.bill(3, coupon=True)
        self.bill(4, value=300)
        self.bill(5, day=self.today)
        self.bill(6, day=self.first-dt.timedelta(days=1))
        self.bill(7, day=self.last)
        with closing(ledger.connect(self.folder)) as db, db:
            db.execute("update source_days set n=0 where mid=5 and source='bills' and day=?", (str(self.last),))
        self.assertEqual(self.run_collect()['requested'], 0)
        self.post.assert_not_called()

    def test_explicit_previous_window_after_midnight(self):
        previous_first = self.first - dt.timedelta(days=1)
        self.bill(day=previous_first)
        self.bill(2, day=previous_first-dt.timedelta(days=1))
        self.assertEqual(self.run_collect()['requested'], 0)
        self.result(self.row(closeTime=midnight(previous_first)))
        result = backfill.collect(self.folder, None, 5, previous_first-dt.timedelta(days=1), self.last)
        self.assertEqual(result, dict(requested=1, matched=1, cases=1, remaining=0))
        self.post.assert_called_once()

    def test_wrong_shop_or_search_filter_stops_without_writing(self):
        self.bill()
        self.result(self.row(2))
        with self.assertRaisesRegex(ValueError, '限定订单'):
            self.run_collect()
        with closing(ledger.connect(self.folder)) as db, db:
            self.assertFalse(db.execute('select 1 from cases').fetchone())
            db.execute("delete from refund_rechecks")
        self.result(self.row())
        self.identity.side_effect = [5, ValueError('switch')]
        with self.assertRaisesRegex(ValueError, 'switch'):
            self.run_collect()
        with closing(sqlite3.connect(self.main)) as db:
            self.assertFalse(db.execute('select 1 from p_ref').fetchone())

    def test_mismatch_in_amount_or_posting_order_cannot_be_auto_confirmed(self):
        self.bill()
        self.bill(2)
        self.bill(3)
        self.post.side_effect = [dict(total=1, list=[self.row(refundAmount=299)]),
                                 dict(total=1, list=[self.row(2, closeTime=midnight(self.last))]),
                                 dict(total=0, list=[])]
        self.assertEqual(self.run_collect(), dict(requested=3, matched=0, cases=0, remaining=3))
        self.assertEqual(self.run_collect()['requested'], 0)
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertFalse(db.execute('select 1 from cases').fetchone())
        with closing(sqlite3.connect(self.main)) as db:
            self.assertFalse(db.execute('select 1 from p_ref').fetchone())

    def test_cross_database_rollback_on_previous_confirmed_conflict(self):
        self.bill()
        self.result(self.row())
        with closing(sqlite3.connect(self.main)) as db, db:
            db.execute("insert into p_ref values(5,'ref1',?,'退款成功',?,400,'')",
                       (order(1), str(self.closed)))
        with self.assertRaisesRegex(ValueError, '已确认退款'):
            self.run_collect()
        with closing(ledger.connect(self.folder, True)) as db:
            self.assertFalse(db.execute('select 1 from cases').fetchone())
        with closing(sqlite3.connect(self.main)) as db:
            self.assertEqual(db.execute('select cents from p_ref').fetchone()[0], 400)

    def test_repeated_claims_one_search_per_order_and_daily_budget(self):
        self.bill()
        self.bill(bid='second', value=-60)
        self.bill(2)
        self.bill(3)
        self.result(self.row(), self.row(id='r2', refundAmount=60))
        with patch.object(backfill, 'MAX_ORDERS', 1):
            self.assertEqual(self.run_collect(), dict(requested=1, matched=1, cases=2, remaining=2))
            self.assertEqual(self.run_collect()['requested'], 0)
        self.post.assert_called_once()

    def test_late_second_refund_preserves_earlier_case_and_checks_all_debits(self):
        self.bill()
        self.result(self.row())
        self.assertEqual(self.run_collect()['matched'],1)
        self.bill(bid='late',value=-150,day=self.last)
        with closing(ledger.connect(self.folder)) as db,db:
            first=tuple(db.execute("select * from cases where ref='ref1'").fetchone())
            db.execute("update refund_rechecks set checked=?",(str(self.last),))
            self.assertIn(order(1),backfill.candidates(db,5,self.first,self.last))
        second=self.row(id='r2',refundAmount=150,closeTime=midnight(self.last))
        with self.assertRaisesRegex(ValueError,'未完整'):
            backfill._save(self.folder,5,order(1),[second])
        with self.assertRaisesRegex(ValueError,'冲突'):
            backfill._save(self.folder,5,order(1),[self.row(goodsNumber=2),second])
        self.assertEqual(backfill._save(self.folder,5,order(1),[self.row(),dict(second,refundAmount=151)]),0)
        self.result(self.row(),second)
        self.assertEqual(self.run_collect(),dict(requested=1,matched=1,cases=1,remaining=0))
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertEqual(first,tuple(db.execute("select * from cases where ref='ref1'").fetchone()))
            self.assertFalse(backfill.candidates(db,5,self.first,self.last))
        with closing(sqlite3.connect(self.main)) as db:
            self.assertEqual(db.execute('select count(*),sum(cents) from p_ref').fetchone(),(2,450))

    def test_split_postings_fully_explained_do_not_trigger_rechecks(self):
        self.bill(value=-180)
        self.bill(value=-120,bid='late',day=self.last)
        self.result(self.row())
        self.assertEqual(self.run_collect()['matched'],1)
        with closing(ledger.connect(self.folder,True)) as db:
            self.assertFalse(backfill.candidates(db,5,self.first,self.last))
