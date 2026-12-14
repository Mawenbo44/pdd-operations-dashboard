"""Read-time integration of official payment, daily, sales and incremental evidence."""
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import ad_ledger
import business_ledger as ledger
import collection_report
import detail_store
import incremental_profit
import order_evidence
import payment_evidence
import payment_reconciliation
import profit_store
import traffic
import trade_display


class PaymentReconciliation(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        path=self.root/'pdd.db'
        with patch.object(profit_store,'DB',path):
            profit_store.connect().close()
        self.db=detail_store.connect(path)
        self.addCleanup(self.db.close)
        self.aux=ledger.connect(self.root)
        self.addCleanup(self.aux.close)
        for module in (order_evidence,ad_ledger,traffic):module.init(self.aux)
        start=dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=46)
        self.days=ledger.dates(start,start+dt.timedelta(days=38))
        self.a,self.b=self.days[:2]

    def seed(self,counts,*,cross=False,save=True):
        calendar=self.days[:len(counts)]
        rows=[]
        deals=dict.fromkeys(calendar,0)
        daily=[]
        with self.db,self.aux:
            self.db.execute("insert into p_cost(mid,sku,since,cents) values(1,'sku',?,20)",(self.a,))
            for index,(payments,same) in enumerate(counts):
                day=calendar[index]
                daily.append(dict(stateDate=day,payOrdrCnt=payments,payOrdrAmt=payments*120/100,
                                  payOrdrUsrCnt=payments,payUvRto=1,sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0))
                for n in range(payments):
                    sn=f'case-{index}-{n}'
                    sold=day if n<same else self.b if cross and index==0 and n==same else None
                    rows.append({'订单号':sn,'订单状态':'已发货' if sold else '未成交，退款成功',
                        '支付时间':day+' 09:00:00','订单成交时间':sold+' 10:00:00' if sold else '',
                        '用户实付金额(元)':'1.00','平台优惠折扣(元)':'0.20',
                        '商家实收金额(元)':'1.20' if sold else ''})
                    if not sold:continue
                    deals[sold]+=1
                    self.aux.execute("""insert into parts(mid,sn,line,day,gid,sku,spec,qty,paid,platform,received,status)
                        values(1,?,1,?,'1','sku','red',1,100,20,120,'已发货')""",(sn,sold))
                    self.db.execute("""insert into p_sale(mid,sn,line,day,goods_id,sku,spec,qty,income)
                        values(1,?,?,?,'1','sku','red',1,120)""",(sn,sn,sold))
            self.db.executemany('insert into p_loaded values(1,?,?,?,?)',[
                (kind,calendar[0],calendar[-1],size) for kind,size in (('orders',sum(deals.values())),('refunds',0))])
            for source in ('bills','refunds','orders'):
                ledger.record(self.aux,1,source,deals if source=='orders' else dict.fromkeys(calendar,0))
        detail_store.save_daily(self.db,1,daily)
        for day in calendar:
            detail_store.save_promotion_day(self.db,1,dt.date.fromisoformat(day),[],'test')
        if save:payment_evidence.save(self.root,1,rows,calendar[0],calendar[-1])
        return rows

    def reports(self):
        report=collection_report.report(self.root,1,'test')
        data=profit_store.data(self.root,1)
        return report,data['selected'],data['incremental']['days']

    def test_39_differences_explained_without_booking_unconfirmed_sales(self):
        self.seed([(277,35)]+[(2,1)]*37+[(1,0)])
        original=self.db.execute("select state_date,payload from detail_daily order by state_date").fetchall()
        report,settled,estimated=self.reports()
        self.assertEqual(len(report['paymentProof']),39)
        for d in self.days:
            self.assertTrue(report['availability'][d]['orders'])
            self.assertTrue(report['availability'][d]['paymentProof'])
            self.assertTrue(settled[d]['paymentVerified'])
            self.assertTrue(estimated[d]['paymentVerified'])
        proof=report['paymentProof'][self.a]
        self.assertEqual((proof['paidOrders'],proof['dealOrders'],proof['noDealRefunds']),(277,35,242))
        self.assertEqual((proof['paidAmount'],proof['dealIncome']),(33240,4200))
        for days in (settled,estimated):
            first=days[self.a]
            self.assertEqual((first['orders'],first['income'],first['refund'],first['cost'],first['profit']),
                             (35,4200,0,700,3500))
            self.assertEqual([days[d]['profit'] for d in self.days[1:]],[100]*37+[0])
        self.assertFalse(settled[self.a]['estimated'])
        self.assertEqual(original,self.db.execute("select state_date,payload from detail_daily order by state_date").fetchall())

    def test_cross_day_paid_and_prior_paid_book_revenue_only_on_deal_day(self):
        self.seed([(2,0),(0,0)],cross=True)
        report,settled,estimated=self.reports()
        self.assertEqual(report['paymentProof'][self.a]['laterDeals'],1)
        self.assertEqual(report['paymentProof'][self.b]['priorPaid'],1)
        for days in (settled,estimated):
            self.assertEqual([days[d]['income'] for d in (self.a,self.b)],[0,120])
            self.assertEqual([days[d]['profit'] for d in (self.a,self.b)],[0,100])
        incremental_profit.save_cache(self.root,dict(mid=1,since=self.a,through=self.b,stamp=ledger.stamp(),
            sales={'case-0-0':[self.b,119,'1','red',1]},bills={},refunds={},
            order_days=[self.b],refund_days=[],bill_days=[]))
        report,settled,estimated=self.reports()
        for day in (self.a,self.b):
            self.assertFalse(report['paymentProof'][day]['verified'])
            for data in (settled,estimated):self.assertIsNone(data[day]['profit'])

    def test_same_count_does_not_hide_incorrect_original_amount(self):
        self.seed([(1,1)])
        detail_store.save_daily(self.db,1,[dict(stateDate=self.a,payOrdrCnt=1,payOrdrAmt=1.19,
                    payOrdrUsrCnt=1,payUvRto=1,sucRfOrdrAmt1d=0,sucRfOrdrCnt1d=0)])
        report,settled,estimated=self.reports()
        self.assertFalse(report['availability'][self.a]['orders'])
        for data in (settled,estimated):
            self.assertFalse(data[self.a]['paymentVerified'])
            self.assertIsNone(data[self.a]['profit'])

    def test_nine_partial_days_require_complete_independent_trade_proof(self):
        self.seed([(0,0)]*8+[(2,1)])
        window=self.days[:9]
        trade_display.init(self.aux)
        with self.aux,self.db:
            for day in window:
                payload={'stateDate':day}
                markers='------'
                visitors=0
                if day==window[-1]:
                    payload.update(payOrdrCnt=2,payOrdrAmt=2.4,payOrdrUsrCnt=2,payUvRto=1)
                    markers='VVVV--'
                    visitors=2
                self.db.execute('update detail_daily set payload=? where mall_id=1 and state_date=?',
                                (json.dumps(payload),day))
                self.db.execute("update detail_coverage set status='partial' where kind='daily' and day=?",(day,))
                self.aux.execute("insert into trade_display values(1,?,?,?)",(day,markers,ledger.stamp()))
                self.aux.execute("insert into traffic values(1,?,'',?,?,NULL,?)",(day,visitors,visitors,ledger.stamp()))
            ledger.record(self.aux,1,'traffic',dict.fromkeys(window,1))
        report,settled,estimated=self.reports()
        for day in window:
            self.assertTrue(report['availability'][day]['paymentProof'],day)
            self.assertTrue(report['availability'][day]['trade'])
            self.assertTrue(report['availability'][day]['orders'])
            for rows in (settled,estimated):
                self.assertTrue(rows[day]['paymentVerified'])
                self.assertEqual(rows[day]['profit'],100 if day==window[-1] else 0)
        self.assertEqual(len(report['tables']['evidence']['rows']),9)
        stored=self.db.execute("select payload from detail_daily where state_date=?",(self.a,)).fetchone()[0]
        self.assertNotIn('payOrdrCnt',json.loads(stored))
        self.assertEqual(self.db.execute("select count(*) from detail_coverage where kind='daily' and status='partial'").fetchone()[0],9)
        with self.aux:
            self.aux.execute('delete from trade_display where day=?',(self.a,))
            self.aux.execute("delete from source_days where source='bills' and day=?",(self.b,))
            self.aux.execute("update trade_display set checked=day||'T02:00:00+08:00' where day=?",(window[2],))
        report,settled,estimated=self.reports()
        for day in window[:3]:
            self.assertFalse(report['availability'][day]['paymentProof'])
            for rows in (settled,estimated):self.assertIsNone(rows[day]['profit'])

    def test_original_count_gap_remains_without_payment_dates_or_with_a_bad_amount(self):
        rows=self.seed([(3,1)],save=False)
        report,settled,estimated=self.reports()
        self.assertFalse(report['paymentProof'])
        for data in (settled,estimated):
            self.assertIsNone(data[self.a]['profit'])
            self.assertIn('支付 3 单，明细 1 单',data[self.a]['gaps'])
        rows[0]['用户实付金额(元)']='1.01'
        payment_evidence.save(self.root,1,rows,self.a,self.a)
        report,settled,estimated=self.reports()
        self.assertFalse(report['availability'][self.a]['orders'])
        for data in (settled,estimated):self.assertIsNone(data[self.a]['profit'])

    def test_effective_ledger_and_latest_sales_must_match_by_order(self):
        self.seed([(3,2),(1,0)])
        first=[self.a,120,'1','red',1]
        for bad in ([self.a,121,'1','red',1],[self.b,120,'1','red',1],
                    [self.a,120,'2','red',1],[self.a,120,'1','blue',1],
                    [self.a,120,'1','red',2],None):
            with self.subTest(bad=bad):
                sales={'case-0-0':first}
                if bad:sales['case-0-1']=bad
                incremental_profit.save_cache(self.root,dict(mid=1,since=self.a,through=self.b,stamp=ledger.stamp(),
                    sales=sales,bills={},refunds={},order_days=[self.a],refund_days=[],bill_days=[]))
                report,settled,estimated=self.reports()
                self.assertFalse(report['paymentProof'][self.a]['verified'])
                self.assertIn('增量',report['paymentProof'][self.a]['reason'])
                if bad and bad[0]==self.b:self.assertFalse(report['paymentProof'][self.b]['verified'])
                for data in (settled,estimated):self.assertIsNone(data[self.a]['profit'])

    def test_partial_proof_and_malformed_counts_never_authorize_a_difference(self):
        self.seed([(2,1)])
        good=payment_evidence.read(self.root,1)[self.a]
        self.assertTrue(payment_reconciliation.matches(good,2,240,1,120))
        for change in (dict(paymentVerified=False),dict(dealVerified=False),dict(pending=1),
                       dict(other=1),dict(missingPayment=1),dict(dealOrders=True),dict(paidAmount=241),
                       dict(priorPaid=1),dict(noDealRefunds=0),dict(dealIncome=None)):
            self.assertFalse(payment_reconciliation.matches(dict(good,**change),2,240,1,120))

    def test_verified_payment_does_not_clear_missing_cost_or_cash(self):
        self.seed([(2,1)])
        with self.db:self.db.execute('delete from p_cost')
        _,settled,estimated=self.reports()
        for data in (settled,estimated):
            self.assertTrue(data[self.a]['paymentVerified'])
            self.assertIsNone(data[self.a]['profit'])
            self.assertIsNone(data[self.a]['cost'])
        with self.aux:self.aux.execute("delete from source_days where source='bills'")
        _,settled,estimated=self.reports()
        for data in (settled,estimated):
            self.assertIsNone(data[self.a]['profit'])
            self.assertIn('资金流水待补采',data[self.a]['gaps'])
