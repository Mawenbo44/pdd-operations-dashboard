import datetime as dt
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
from merchant_exports import init,save_statement,parse_promotion
from refund_links import reconcile
from statement_sync import intervals


class OfficialFiles(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root=Path(root.name)
        self.db=ledger.connect(self.root)
        self.addCleanup(self.db.close)
        init(self.db)
        self.date=dt.date(2026,9,14)

    def statement(self,lines='',out='0笔0.00',income='0笔0.00',net='0.00'):
        text=f"""拼多多店铺账务明细查询

起始时间：2026-09-14 00:00:00  终止时间：2026-09-14 23:59:59
----------交易记录明细列表---------
商户订单号,发生时间,收入金额（+元）,支出金额（-元）,账务类型,备注,业务描述
{lines}
#支出合计：{out}元
#收入合计：{income}元
#总计：{net}元
#导出时间：2026-09-15 08:00:00"""
        path=self.root/'official.zip'
        with zipfile.ZipFile(path,'w') as z:z.writestr('official.csv',text.encode('gb18030'))
        return path

    def put(self,*args):
        return save_statement(self.db,1,self.statement(*args),self.date,self.date)

    def test_deposit_export_after_live_preserves_original_row(self):
        d=self.date
        at=int(dt.datetime.combine(d,dt.time(8,9,10),ledger.TZ).timestamp())
        live=[str(d),'',500,'其他','其他收入','转账-店铺保证金']
        ledger.save_bills(self.db,1,d,d,{'a':live},{'a':{'createdAt':at}})
        line='-,2026-09-14 08:09:10,5.00,0,其他,-,001|转账-店铺保证金\n'
        self.assertEqual(self.put(line,'0笔0.00','1笔5.00','5.00'),(0,1))
        self.assertEqual([tuple(r) for r in self.db.execute('select bid,detail from bills')],[('a','其他收入')])

    def test_checked_zero(self):
        self.assertEqual(self.put(),(0,0))
        self.assertIn(str(self.date),ledger.verified_days(self.db,1,'bills'))
        self.assertFalse(ledger.verified_days(self.db,2,'bills'))

    def test_missing_or_changed_lines(self):
        row='a,2026-09-14 08:09:10,0,-1.00,退款,-,100|交易退款-订单退款\n'
        self.assertEqual(self.put(row,'1笔-1.00','0笔0.00','-1.00'),(1,0))
        self.assertEqual(self.put(row,'1笔-1.00','0笔0.00','-1.00'),(0,1))
        for args in ((),(row,'2笔-1.00'),(row,'1笔-1.00','0笔0.00','-0.99'),
                     (row.replace('09-14','09-13'),'1笔-1.00','0笔0.00','-1.00')):
            with self.assertRaises(ValueError):self.put(*args)
        self.assertEqual(tuple(self.db.execute('select count(*),sum(amount) from bills').fetchone()),(1,-100))

    def test_statement_count_survives_missing_detail_rows(self):
        row='a,2026-09-14 08:09:10,0,-1.00,退款,-,100|交易退款-订单退款\n'
        full=(row+row.replace('a,','b,'),'2笔-2.00','0笔0.00','-2.00')
        self.assertEqual(self.put(*full),(2,0))
        def evidence():
            return [tuple(r) for r in self.db.execute("select * from source_days where source='bills'")], [
                tuple(r) for r in self.db.execute("select * from verified_files where kind='bills'")]
        old=evidence()
        for sn,args in [('b',(row,'1笔-1.00','0笔0.00','-1.00')),('a',())]:
            with self.db:
                self.db.execute('delete from bills where sn=?',(sn,))
            with self.assertRaisesRegex(ValueError,'少于历史核验笔数'):
                self.put(*args)
            self.assertEqual(evidence(),old)
            self.assertNotIn(str(self.date),ledger.verified_days(self.db,1,'bills'))
        self.assertEqual(self.put(*full),(2,0))
        self.assertEqual(self.put(*full),(0,2))
        self.assertIn(str(self.date),ledger.verified_days(self.db,1,'bills'))

    def test_same_second_preserves_multiplicity(self):
        row='a,2026-09-14 07:00:00,1.00,0,交易收入,-,110|交易收入-订单收入\n'
        data=(row*2,'0笔0.00','2笔2.00','2.00')
        self.assertEqual(self.put(*data),(2,0))
        self.assertEqual(self.put(*data),(0,2))

    def test_daily_report(self):
        rows=[['日期','花费(元)'],[str(self.date),'2.34'],['总计','2.34']]
        self.assertEqual(parse_promotion(rows,self.date,self.date),{str(self.date):234})
        for r in (rows[:-1],rows[:2]+rows[1:],rows[:2]+[['总计','2.33']]):
            with self.assertRaises(ValueError):parse_promotion(r,self.date,self.date)

    def test_new_promotion_layout_only_books_ad_account_spend(self):
        header=['日期','总营销花费(元)','推广花费(元)','其他','结算券花费(元)']
        day=[str(self.date),'3.01','2.34','0','0.67']
        total=['总计',*day[1:]]
        self.assertEqual(parse_promotion([header,day,total],self.date,self.date),{str(self.date):234})
        for invalid in (header[:-1],header+['推广花费(元)'],header+['花费(元)']):
            with self.assertRaises(ValueError):parse_promotion([invalid,day,total],self.date,self.date)
        for invalid in (day[:-1],day[:-1]+['0.68'],day[:-1]+['-'],[day[0],'3.00','2.34','0','0.66']):
            with self.assertRaises(ValueError):parse_promotion([header,invalid,total],self.date,self.date)

    def test_historical_order_with_current_receipt(self):
        import sqlite3
        import collect_phase,collection_report
        collect_phase.initialize(self.root)
        d=dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=5)
        with self.db:
            self.db.execute("insert into bills values(1,'bid',?,'sn',500,'交易收入','交易收入','','{}')",(str(d),))
            self.db.execute("""insert into cases(mid,ref,sn,opened,day,amount,qty,spec,status)
                values(1,'case','sn',?,?,500,1,'蓝','退款成功')""",(str(d),str(d)))
        db=sqlite3.connect(self.root/'pdd.db')
        db.executescript("""create table detail_daily(mall_id,state_date,payload);
          insert into detail_daily values(1,'2025-01-01','{}');
          create table detail_promotion(mall_id,date,spend_yuan);
          create table detail_coverage(mall_id,kind,day,status,row_count,updated_at);
          create table p_sale(mid,sn,goods_id,sku,spec,qty,day,goods);
          insert into p_sale values(1,'sn','35','21','蓝',1,'2020-01-01','商品');""")
        db.close()
        report=collection_report.report(self.root,1,'test')
        refund=report['tables']['returns']['rows'][0]
        self.assertEqual(refund[3],'21')
        self.assertEqual(refund[18],'历史订单')
        self.assertIsNone(refund[8])
        self.assertIsNone(refund[-2])

    def test_missing_windows(self):
        days=ledger.dates(self.date,self.date+dt.timedelta(days=88))
        jobs=list(intervals(set(days)-{days[15]}))
        self.assertTrue(all((b-a).days<30 for a,b in jobs))
        self.assertEqual(sorted(d for a,b in jobs for d in ledger.dates(a,b)),days[:15]+days[16:])

    def test_only_a_confirmed_different_batch_can_continue(self):
        import statement_sync
        now=dt.datetime.now(ledger.TZ).replace(microsecond=0)
        requested=(now-dt.timedelta(minutes=20)).isoformat()
        d=self.date
        with self.db:
            self.db.execute("insert into source_state values(1,'export_request','ok',?,'')",(requested,))
            self.db.execute("insert into verified_files values(2,'bills',?,?,'other',?,0)",(str(d),str(d),now.isoformat()))
        def waiting(a,b):
            return statement_sync.bill_wait(self.db,1,a,b,now)
        later=d+dt.timedelta(days=3)
        self.assertTrue(waiting(later,later))
        self.assertIsNone(statement_sync.bill_wait(self.db,1,d,d,now+dt.timedelta(hours=4)))
        save_statement(self.db,1,self.statement(),d,d)
        self.assertIsNone(waiting(later,later))
        self.assertTrue(waiting(d,later))
        with self.db:
            self.db.execute("update source_state set msg=? where mid=1",(f'{later}~{later}',))
        self.assertTrue(waiting(d,d))
        self.assertTrue(waiting(later+dt.timedelta(days=1),later+dt.timedelta(days=1)))

    def test_successive_batches_stop_immediately_on_an_error(self):
        import statement_sync
        from unittest.mock import patch
        args=(self.root,None,1,0,self.date,self.date+dt.timedelta(days=88))
        with patch.object(statement_sync,'repair_batch',side_effect=[True,False]) as batch,patch('statement_sync.time.sleep'):
            statement_sync.repair_closed_days(*args)
            self.assertEqual(batch.call_count,2)
        with patch.object(statement_sync,'repair_batch',side_effect=ValueError('pending')) as batch:
            with self.assertRaises(ValueError):statement_sync.repair_closed_days(*args)
            self.assertEqual(batch.call_count,1)

    def test_resume_only_the_owning_stores_recorded_request_in_this_window(self):
        import statement_sync as sync
        now=dt.datetime.now(ledger.TZ).replace(microsecond=0)
        end=self.date
        start=end-dt.timedelta(days=29)
        def waiting(message,age=5,mid=1):
            with self.db:
                self.db.execute("insert or replace into source_state values(1,'export_request','ok',?,?)",
                    ((now-dt.timedelta(minutes=age)).isoformat(),message))
            return sync.pending_statement(self.db,mid,start,end,{str(end)},now)
        span=f'{start}~{end}'
        self.assertEqual(waiting(span),(start,end))
        self.assertIsNone(waiting(span,mid=2))
        self.assertIsNone(waiting(span,age=240))
        self.assertIsNone(waiting(span,age=-1))
        for msg in ('',f'{end}~{start}',f'{start}~{start}',f'{start-dt.timedelta(days=1)}~{end}',span+'~'):
            self.assertIsNone(waiting(msg))

    def test_only_one_matching_complete_statement_can_be_downloaded(self):
        import statement_sync as sync
        from unittest.mock import Mock
        day=self.date
        card=f'入账时间 {day} 00:00:00 ~ {day} 23:59:59 资金流向：全部 账务类型：全部 金额：全部 商户订单号：全部'
        h=Mock()
        buttons=h.get_by_text.return_value
        def find(*values):
            links=[Mock() for _ in values]
            for link,text in zip(links,values):link.evaluate.return_value=text
            buttons.count.return_value=len(links)
            buttons.nth.side_effect=links.__getitem__
            return links,sync._bill_card(h,day,day)
        wrong=[card.replace('00:00:00','01:00:00'),card.replace('金额：全部','金额：部分'),card+card]
        self.assertIsNone(find(*wrong)[1])
        links,match=find(*wrong,card)
        self.assertIs(match,links[-1])
        with self.assertRaises(ValueError):find(card,card)

    def test_late_history_load_resumes_without_submitting_another_export(self):
        import statement_sync as sync
        from contextlib import nullcontext
        from unittest.mock import Mock,patch
        day=self.date
        archive=self.statement()
        with self.db:self.db.execute("insert into source_state values(1,'export_request','ok',?,?)",
                                 (ledger.stamp(),f'{day}~{day}'))
        page,history=Mock(),Mock()
        page.context.expect_page.return_value=nullcontext(Mock(value=history))
        page.get_by_text.return_value.count.return_value=1
        history.url='https://cashier.pinduoduo.com/main/bills/export-history'
        history.locator.return_value.inner_text.return_value=''
        with patch.object(sync,'portal',return_value=nullcontext(page)) as portal,patch.object(
                sync,'_bill_card',side_effect=[None,Mock()]),patch.object(sync,'download',return_value=nullcontext(archive)
                ) as download,patch('collect_details.resolve_mall_id'),patch('incremental_collect.select_day') as choose:
            for _ in range(2):sync.repair_closed_days(self.root,None,1,0,day,day)
        self.assertEqual(portal.call_count,1)
        self.assertEqual(download.call_count,1)
        self.assertEqual(history.wait_for_timeout.call_count,2)
        history.close.assert_called_once()
        choose.assert_not_called()
        self.assertIn(str(day),ledger.verified_days(self.db,1,'bills'))


class RefundLinks(unittest.TestCase):
    def run_link(self,amounts,debits,coupon=0,covered=True):
        cases=[dict(day='2026-09-14',amount=x,sn='order',ref=i,coupon=coupon,status='退款成功') for i,x in enumerate(amounts)]
        txs=[dict(day='2026-09-18',amount=-n,sn='order',bid=i,kind='退款',detail='退款') for i,n in enumerate(debits)]
        if coupon:txs.append(dict(txs[0],amount=-coupon,bid=80,detail='退款退优惠券',kind='优惠券结算'))
        return reconcile(cases,txs,{'2026-09-18'} if covered else set())

    def test_combined_and_split(self):
        self.assertEqual(self.run_link([130],[100],30)[0][:2],(100,30))
        self.assertEqual(self.run_link([130],[70,60])[0][0],130)
        self.assertIsNone(self.run_link([130],[110])[0][0])
        self.assertIsNone(self.run_link([130],[130],covered=False)[0][0])

    def test_repeated_order_never_reuses_a_debit(self):
        self.assertEqual([r[0] for r in self.run_link([100,200],[200,100]).values()],[100,200])
        tied=self.run_link([100,100],[100,100])
        self.assertEqual(sum(x[0] for x in tied.values()),200)
        self.assertTrue(all(x[4] is None and '未分配' in x[2] for x in tied.values()))
        self.assertTrue(all(not r[0] for r in self.run_link([100,100],[100]).values()))
