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
            self.assertEqual(result['pendingCostOrders'],['a'])
            self.assertTrue(result['adjustments'][self.day]['gaps'])

    def test_unshipped_refund_and_conflicting_dispatch_hold_both_business_dates(self):
        sold='2025-03-26'
        for status in ['待发货','已发货','已收货，退款成功','',None]:
            line=dict(self.part,status=status,day=sold)
            for lines in ([line],[line,line],[]):
                with self.subTest(status=status,parts=len(lines)):
                    result=aftercare.policy([self.case],lines,{'r':(940,60)}, {},
                        {self.day},{sold},{self.day},stages={'r':dict(stage='未发货',extent='全额')})
                    self.assertEqual(result['pendingCostOrders'],['a'])
                    self.assertFalse(result['exempt'])
                    self.assertTrue(result['adjustments'][self.day]['gaps'])
        ordinary=self.apply(case=dict(self.case,kind='退款'),part=dict(self.part,status='已发货'))
        self.assertEqual(ordinary['pendingCostOrders'],[])
        self.assertEqual(self.apply()['pendingCostOrders'],[])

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

    def test_return_defaults_are_not_stock_recovery_or_a_waiver_of_sale_costs(self):
        case=dict(self.case,kind='退货退款')
        def read(row=case,decision=None,**kw):
            return aftercare.policy([row],[self.part],{'r':(940,60)},{'r':decision or {}},
                                    {self.day},{self.day},{self.day},zero_returns=True,**kw)
        for name in aftercare.RETURN:
            r=read(dict(case,kind=name))
            self.assertEqual(r['defaulted'],['r'])
            self.assertEqual(r['rows'][0][5:9],[940,60,0,0])
            self.assertNotIn('待核',r['rows'][0][3]+r['rows'][0][9])
            self.assertEqual(r['adjustments'],{self.day:{'recovery':0,'extra':0,'gaps':[]}})
            self.assertFalse(r['exempt'])
        post=dict(signature=aftercare.signature(case),day='2025-03-29',recovery=330,extra=80,memo='',revision=1)
        actual=read(decision=post)
        self.assertFalse(actual['defaulted'])
        self.assertEqual(actual['adjustments'],{post['day']:{'recovery':330,'extra':80,'gaps':[]}})
        undo=read(decision=dict(post,day=None,recovery=None,extra=None,revision=2))
        self.assertEqual(undo['defaulted'],['r'])
        self.assertEqual(undo['rows'][0][-1],2)
        for r in (read(disputed={'r'}),read(dict(case,amount=1),decision=post),
                  read(dict(case,kind='补寄',status='确认完成补寄',day=None))):
            self.assertTrue(r['adjustments'][self.day]['gaps'])
            self.assertFalse(r['defaulted'])
            self.assertEqual(r['rows'][0][7:9],[None,None])
        for row in (dict(case,kind='退款'),dict(case,status='处理中'),dict(case,day=None)):
            self.assertFalse(read(row)['defaulted'])

    def test_reship_default_is_independent_auditable_and_never_a_refund(self):
        case=dict(self.case,kind='补寄',status='确认完成补寄',day=None,amount=9300)
        def read(row=case,post=None,**kw):
            return aftercare.policy([row],[self.part],{},{'r':post or {}},set(),set(),set(),
                                    zero_reships=True,**kw)
        result=read()
        self.assertTrue(result['zeroReships'])
        self.assertFalse(result['zeroReturns'])
        self.assertEqual(result['defaulted'],['r'])
        self.assertEqual(result['rows'][0][5:9],[None,None,0,0])
        self.assertIn('按申请日展示',result['rows'][0][9])
        self.assertFalse(result['exempt'])
        self.assertEqual(result['adjustments'],{self.day:dict(extra=0,recovery=0,gaps=[])})
        post=dict(signature=aftercare.signature(case),day='2025-03-29',recovery=0,extra=327,memo='含运费',revision=1)
        actual=read(post=post,zero_returns=True)
        self.assertEqual(actual['adjustments'],{post['day']:dict(extra=327,recovery=0,gaps=[])})
        self.assertFalse(actual['defaulted'])
        undo=read(post=dict(post,day=None,revision=2,extra=None,recovery=None))
        self.assertEqual(undo['defaulted'],['r'])
        self.assertEqual(undo['rows'][0][-1],2)
        for conflict in (read(disputed={'r'}),read(dict(case,qty=2),post)):
            self.assertFalse(conflict['defaulted'])
            self.assertTrue(conflict['adjustments'][self.day]['gaps'])
        self.assertFalse(read(dict(case,status='待补寄'))['rows'])
        self.assertFalse(read(dict(self.case,kind='退货退款'))['defaulted'])

    def test_old_return_policy_upgrade_requires_reship_instruction_and_keeps_other_workspaces(self):
        import return_rules
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            a,b,c=[root/(ch*32) for ch in 'abc']
            for f in (a,b,c):f.mkdir()
            ws='d'*32
            with closing(sqlite3.connect(root/'registry.db')) as db:
                with db:
                    db.execute("create table accounts(id text primary key,mall text,workspace text,status text)")
                    db.executemany("insert into accounts values(?,?,?,'ready')",[(a.name,'1',ws),(b.name,'1','primary')])
                    db.execute("create table return_cost_rules(revision integer primary key,workspace text,enabled integer,stamp text)")
                    db.execute("insert into return_cost_rules values(1,?,1,'old')",(ws,))
                self.assertEqual(return_rules.defaults(a,1),dict(zero_returns=True,zero_reships=False))
                self.assertEqual(len(db.execute('pragma table_info(return_cost_rules)').fetchall()),4)
                for value,rev in [(1,1),(True,0)]:
                    with self.assertRaises(ValueError):
                        return_rules.configure(a,1,ws,enabled=True,revision=rev,zero_reships=value)
                self.assertEqual(len(db.execute('pragma table_info(return_cost_rules)').fetchall()),4)
                new=return_rules.configure(a,1,ws,enabled=True,revision=1,zero_reships=True)
                self.assertEqual(return_rules.configure(a,1,ws,enabled=True,revision=new),new)
                with db:db.execute("insert into accounts values(?,'3',?,'ready')",(c.name,ws))
                self.assertEqual(return_rules.defaults(c,3),dict(zero_returns=True,zero_reships=True))
                self.assertEqual(return_rules.defaults(b,1),dict(zero_returns=False,zero_reships=False))
                self.assertEqual(return_rules.defaults(a,2),dict(zero_returns=False,zero_reships=False))
                self.assertEqual(db.execute('select zero_reships from return_cost_rules order by revision').fetchall(),[(0,),(1,)])
                rev=return_rules.configure(a,1,ws,enabled=False,revision=new)
                self.assertEqual(return_rules.defaults(a,1),dict(zero_returns=False,zero_reships=True))
                return_rules.configure(a,1,ws,enabled=True,revision=rev,zero_reships=False)
                self.assertEqual(return_rules.defaults(a,1),dict(zero_returns=True,zero_reships=False))

    def test_return_rule_is_opt_in_by_verified_registration_and_shared_with_future_shops(self):
        import return_rules
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            a,b,c=[root/(ch*32) for ch in 'abc']
            for f in (a,b,c):f.mkdir()
            ws='d'*32
            self.assertFalse(return_rules.active(a,1))
            self.assertFalse((root/'registry.db').exists())
            with closing(sqlite3.connect(root/'registry.db')) as db:
                with db:
                    db.execute("create table accounts(id text primary key,mall text,workspace text,status text)")
                    db.executemany("insert into accounts values(?,?,?,'ready')",[(a.name,'1',ws),(b.name,'1','primary')])
                self.assertFalse(return_rules.active(a,1))
                self.assertFalse(db.execute("pragma table_info(return_cost_rules)").fetchone())
                before=desk.fingerprint(a)
                for shop,mall,workspace in [(b,1,ws),(a,2,ws),(a,1,'primary'),(c,1,ws)]:
                    with self.assertRaises(ValueError):return_rules.configure(shop,mall,workspace,enabled=True,revision=0)
                version=return_rules.configure(a,1,ws,enabled=True,revision=0)
                self.assertNotEqual(before,desk.fingerprint(a))
                self.assertTrue(return_rules.active(a,1))
                self.assertFalse(return_rules.active(a,2))
                self.assertFalse(return_rules.active(b,1))
                self.assertFalse(return_rules.active(c,3))
                with db:db.execute("insert into accounts values(?,'3',?,'ready')",(c.name,ws))
                self.assertTrue(return_rules.active(c,3))
                with db:db.execute("update accounts set workspace='primary' where id=?",(c.name,))
                self.assertFalse(return_rules.active(c,3))
                with self.assertRaises(ValueError):return_rules.configure(a,1,ws,enabled=False,revision=0)
                self.assertEqual(return_rules.configure(a,1,ws,enabled=True,revision=version),version)
                return_rules.configure(a,1,ws,enabled=False,revision=version)
                self.assertFalse(return_rules.active(a,1))
                self.assertEqual(db.execute('select enabled from return_cost_rules order by revision').fetchall(),[(1,),(0,)])

    def test_unshipped_boundary_order_proves_only_the_matching_refund(self):
        from contextlib import closing
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory=sqlite3.Row
            db.executescript("""
                create table payment_orders(mid,sn,paid_at,deal_at,shipped,received,status,buyer,platform,income,checked);
                create table source_days(mid,day,source);
                create table p_sale(mid,sn,day,goods_id,sku,qty,status,income);
            """)
            old='2025-03-26'
            checked='2025-03-28T04:00:00+08:00'
            line=dict(self.part,mid=1,day=old,paid=940,platform=60,gid='1',sku='2',checked=checked)
            with db:
                db.execute('insert into payment_orders values(1,?,?,?,NULL,NULL,?,940,60,1000,?)',
                    ('a',old+'T10:00:00',old+'T10:01:00',line['status'],checked))
                db.execute("insert into p_sale values(1,'a',?,'1','2',1,?,1000)",(old,line['status']))
            def prior():return aftercare.prior_unshipped(db,db,1,self.day,[self.case],[line])
            self.assertEqual(prior(),{'a'})
            def check(**args):
                return aftercare.policy([self.case],[line],{'r':(940,60)},{},{self.day},{self.day},{self.day},
                    stages={'r':dict(stage='未发货',extent='全额')},prior=prior(),**args)
            self.assertFalse(check()['adjustments'])
            self.assertFalse(check()['exempt'])
            self.assertTrue(check(disputed={'r'})['adjustments'])
            for sql in ("update payment_orders set income=1001","update p_sale set qty=2",
                        "update payment_orders set shipped='2025-03-26T15:00:00'",
                        "update payment_orders set mid=2","update p_sale set sku='other'",
                        "insert into source_days values(1,'2025-03-26','orders')"):
                db.execute(sql)
                try:self.assertTrue(check()['adjustments'])
                finally:db.rollback()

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
