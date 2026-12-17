from contextlib import closing
import datetime as dt
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import aftercare
import merchant_console as desk

class Proof(unittest.TestCase):
    def setUp(self):
        self.day='2025-03-27'
        self.case=dict(sn='a',ref='r',day=self.day,opened=self.day,kind='未发货退款',
                       status='退款成功',qty=1,amount=940,coupon=60)
        self.part=dict(sn='a',day=self.day,received=1000,status='未发货，退款成功',qty=1)

    def apply(self,amount=940,coupon=60,case=None,part=None,posts=None,complete=True,verified=True):
        days={self.day}
        return aftercare.policy([case or self.case],[part or self.part],{'r':(amount,coupon)},posts or {},
                                days if complete else set(),days,days,
                                stages={'r':dict(stage='未发货',extent='全额')} if verified else None)

    def test_waive_cost_only_after_matching_complete_pre_shipment_refund(self):
        result=self.apply()
        self.assertTrue(aftercare.no_fulfilment(result['exempt'],'a',self.day,1000,1))
        self.assertFalse(aftercare.no_fulfilment(result['exempt'],'a',self.day,1001,1))
        for options in [dict(verified=False),dict(complete=False),dict(coupon=None),dict(amount=None),
                        dict(part=dict(self.part,qty=3)),dict(part=dict(self.part,status='已收货，退款成功'))]:
            result=self.apply(**options)
            self.assertFalse(result['exempt'])
            self.assertTrue(result['adjustments'][self.day]['gaps'])

    def test_retained_cost_recovery_and_replacement(self):
        case=dict(self.case,kind='退货退款')
        self.assertFalse(self.apply(case=dict(case,kind='退款'))['adjustments'])
        for kind in aftercare.RETURN:
            self.assertTrue(self.apply(case=dict(case,kind=kind))['adjustments'][self.day]['gaps'])
        post=dict(signature=aftercare.signature(case),day='2025-03-29',recovery=330,extra=80,memo='',revision=1)
        result=self.apply(case=case,posts={'r':post})
        self.assertEqual(result['adjustments'],{'2025-03-29':{'recovery':330,'extra':80,'gaps':[]}})
        case['amount']=950
        self.assertTrue(self.apply(case=case,posts={'r':post})['adjustments'][self.day]['gaps'])
        case=dict(case,status='确认完成补寄',kind='补寄',day=None)
        self.assertTrue(self.apply(case=case)['adjustments'][self.day]['gaps'])

    def test_auditable_reviews_are_shop_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            with closing(sqlite3.connect(folder/'collection.db')) as c,c:
                c.execute('create table cases(mid,sn,ref,day,opened,kind,status,qty,amount,coupon)')
                c.execute('insert into cases values(1,:sn,:ref,:day,:opened,:kind,:status,:qty,:amount,:coupon)',
                          dict(self.case,kind='退货退款'))
            source=dict(self.case,kind='退货退款')
            body=dict(action='post',revision=0,ref='r',day=self.day,recovery=200,extra=100,
                      signature=self.apply(case=source)['signatures']['r'])
            for options in [dict(extra=None),dict(recovery=-1),dict(day='2025-01-01'),dict(extra=0.5)]:
                with self.assertRaises(ValueError):aftercare.save(folder,1,dict(body,**options))
            with self.assertRaises(ValueError):aftercare.save(folder,2,body)
            for change in (dict(qty=2),dict(amount=999),dict(kind='退款（消费者同意商家取回商品）')):
                stale=self.apply(case=dict(source,**change))['signatures']['r']
                with self.assertRaisesRegex(ValueError,'原始售后已变化'):
                    aftercare.save(folder,1,dict(body,signature=stale))
            with self.assertRaisesRegex(ValueError,'原始售后已变化'):
                aftercare.save(folder,1,dict(body,signature=None))
            self.assertEqual(aftercare.reviews(folder,1),{})
            aftercare.save(folder,1,body)
            with self.assertRaises(ValueError):aftercare.save(folder,1,body)
            self.assertEqual(aftercare.reviews(folder,1)['r']['recovery'],200)
            self.assertEqual(aftercare.reviews(folder,2),{})
            with closing(sqlite3.connect(folder/'collection.db')) as c,c:
                c.execute('update cases set qty=2')
            for action in ('post','undo'):
                with self.assertRaisesRegex(ValueError,'原始售后已变化'):
                    aftercare.save(folder,1,dict(body,action=action,revision=1))
            fresh=self.apply(case=dict(source,qty=2))['signatures']['r']
            aftercare.save(folder,1,dict(body,revision=1,signature=fresh,action='undo'))
            with self.assertRaisesRegex(ValueError,'没有可撤销'):
                aftercare.save(folder,1,dict(body,revision=2,signature=fresh,action='undo'))
            self.assertIsNone(aftercare.reviews(folder,1)['r']['recovery'])
            with closing(sqlite3.connect(folder/aftercare.DB)) as c:
                self.assertEqual(c.execute('select count(*) from review').fetchone()[0],2)

    def test_desk_signature_matches_source_and_updates_after_change(self):
        from test_reconciliation_guards import ReconciliationGuards
        fixture=ReconciliationGuards()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.sale_rows([('a',1000,1000)])
        f=fixture.f
        f.case('ref',f.b,700)
        f.bill('debit',f.b,-700)
        f.report(f.b,700,1)
        with f.ledger:
            f.ledger.execute("UPDATE cases SET kind='退货退款',qty=2")
        f.results()
        def fetch():
            return desk.fetch(f.root,1,'合成店铺','care')
        care=fetch()
        source=care['signatures']['ref']
        self.assertNotIn(source,care['rows'][0])
        body=dict(action='post',signature=source,revision=0,ref='ref',day=f.b,recovery=400,extra=0)
        with f.ledger:
            f.ledger.execute('UPDATE cases SET qty=1')
        with self.assertRaisesRegex(ValueError,'原始售后已变化'):
            aftercare.save(f.root,1,body)
        self.assertFalse(aftercare.reviews(f.root,1))
        current=fetch()['signatures']['ref']
        self.assertNotEqual(current,source)
        aftercare.save(f.root,1,dict(body,signature=current))
        self.assertEqual(fetch()['rows'][0][7:9],[400,0])

    def test_before_cost_requires_all_other_evidence(self):
        d=self.day
        row=dict(income=900,fee=6,other=-42,refund=40,spend=100,orders=2,gaps=['SKU 成本或件数待核'])
        flows={d:dict(bill_ready=True,appeal=52,other_gross=10)}
        trade=[d,900,2]+[None]*11
        audit=[d,'核心核验通过']+[None]*10
        ad=[d,100,100,0,100,0]
        v=desk.day_model({d:row},flows,trade,audit,ad)
        self.assertEqual(v['beforeCost'],796)
        self.assertEqual(v['cashback'],52)
        row['gaps'].append('账单与售后待核')
        self.assertIsNone(desk.day_model({d:row},flows,trade,audit,ad)['beforeCost'])
