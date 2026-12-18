import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import service_expenses


class BillIdentityTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.db=ledger.connect(self.root)
        self.addCleanup(self.db.close)
        self.d=dt.date(2026,12,12)
        self.at=int(dt.datetime.combine(self.d,dt.time(0,1),ledger.TZ).timestamp())
        self.row=[str(self.d),'order',-300,'服务消费','其他','业务支出']
        self.live={'createdAt':self.at*1000+123}
        self.export={'createdAt':self.at,'source':'export','code':'73'}

    def seed(self,key,values,meta,mid=1):
        with self.db:
            self.db.execute('insert into bills values(?,?,?,?,?,?,?,?,?)',
                            (mid,key,*values,json.dumps(meta)))

    def snapshot(self):
        return [list(map(tuple,self.db.execute('select * from '+t+' order by rowid')))
                for t in ('bills','source_days')]

    def save(self,rows,meta=None,mid=1,day=None):
        meta={key:self.live for key in rows} if meta is None else meta
        ledger.save_bills(self.db,mid,day or self.d,day or self.d,rows,meta)

    def reject(self,*args,**kwargs):
        before=self.snapshot()
        with self.assertRaises(ValueError):
            self.save(*args,**kwargs)
        self.assertEqual(self.snapshot(),before)

    def test_deposit_alias_only_for_positive_orderless_transfer(self):
        d=str(self.d)
        row=[d,'',500,'其他','其他','转账-店铺保证金']
        live=[*row[:4],'其他收入',row[-1]]
        self.seed('导出-1',row,self.export)
        def conflicts(values):
            return ledger.bill_conflicts(list(self.db.execute('select * from bills')),values,{d})
        self.assertEqual(conflicts({'one':live}),set())
        self.assertEqual(conflicts({'one':live,'two':live}),{d})
        for index,value in ((1,'order'),(2,-500),(2,501),(3,'转账'),(4,'其他支出'),(5,'转账-广告账户')):
            changed=live.copy()
            changed[index]=value
            self.assertEqual(conflicts({'one':changed}),{d})
            self.reject({'one':changed})
        self.reject({'one':live},{'one':{'createdAt':self.at+1}})
        self.save({'one':live})
        self.save({'one':live})
        self.assertEqual(conflicts({'one':live}),set())
        self.assertEqual(conflicts({'different':live}),{d})
        saved=self.snapshot()[0]
        self.assertEqual(len(saved),1)
        self.assertEqual(saved[0][2:8],tuple(row))
        self.assertEqual(json.loads(saved[0][-1])['platformBillId'],'one')

    def test_failed_withdrawal_return_is_one_orderless_credit_never_income(self):
        import cash_rules
        day=str(self.d)
        exported=[day,'',201,'提现','提现','提现-提现申请']
        live=[*exported[:4],'提现失败返还',exported[-1]]
        self.seed('导出-2',exported,self.export)
        def conflicts(values):
            return ledger.bill_conflicts(list(self.db.execute('select * from bills')),values,{day})
        self.assertEqual(conflicts({'a':live}),set())
        self.assertEqual(conflicts({'a':live,'b':live}),{day})
        for posting in (exported,live):
            self.assertEqual(cash_rules.classify(*posting[1:]),cash_rules.TRANSFER)
        for ix,value in ((1,'order'),(2,-201),(2,202),(3,'转账'),(4,'提现待处理'),(5,'提现')):
            changed=live.copy()
            changed[ix]=value
            self.assertEqual(conflicts({'a':changed}),{day})
            self.reject({'a':changed})
            if ix!=2 or value<0:self.assertEqual(cash_rules.classify(*changed[1:]).leg,'unknown')
        self.reject({'a':live},{'a':{'createdAt':self.at-1}})
        self.save({'a':live})
        self.save({'a':live})
        self.assertEqual(conflicts({'a':live}),set())
        self.assertEqual(conflicts({'b':live}),{day})
        self.assertEqual(len(self.snapshot()[0]),1)

    def test_small_after_sale_payout_is_one_signed_order_payment(self):
        row=[str(self.d),'order',-250,'其他','其他','售后费用-小额打款']
        live=row.copy()
        live[4]='其他支出'
        self.seed('导出-1',row,self.export)
        for i,value in [(1,''),(1,'other'),(2,250),(2,-251),(3,'其他支出'),(5,'售后费用-其他')]:
            changed=live.copy()
            changed[i]=value
            self.reject({'one':changed})
        self.reject({'one':live},{'one':{'createdAt':self.at+1}})
        self.save({'one':live})
        self.save({'one':live})
        self.assertEqual(len(self.snapshot()[0]),1)
        self.assertEqual(self.snapshot()[0][0][2:8],tuple(row))

    def test_similar_labels_cannot_clear_other_transactions(self):
        d=str(self.d)
        for sn,amount,desc in [('order',100,'转账-店铺保证金'),('',-100,'转账-店铺保证金'),
                               ('',0,'转账-店铺保证金'),('',100,'其他收入-申诉补回')]:
            fact=dict(bid='same',day=d,sn=sn,amount=amount,kind='其他',detail='其他',description=desc)
            cache={'same':[d,sn,amount,'其他','其他收入',desc]}
            self.assertEqual(ledger.bill_conflicts([fact],cache,{d}),{d})

    def test_mixed_day_preserves_local_keys_manual_reviews_and_source(self):
        rows={}
        for i in range(13):
            key='live-'+str(i)
            row=[*self.row]
            row[1]=str(i)
            rows[key]=row
            self.seed('导出-'+str(i) if i<7 else key,row,self.export if i<7 else self.live)
        bid='导出-0'
        service_expenses.save(self.root,1,dict(action='post',purpose='business',memo='已确认',bid=bid,
            signature=service_expenses.fingerprint(1,bid,rows['live-0']),revision=0))
        self.save(dict(reversed(rows.items())))
        self.save(rows)
        stored=self.snapshot()[0]
        self.assertEqual(len(stored),13)
        self.assertEqual(self.snapshot()[1][0][3:5],('complete',13))
        for i,r in enumerate(stored):
            key='live-'+str(i)
            self.assertEqual(r[1],'导出-'+str(i) if i<7 else key)
            self.assertEqual(r[2:8],tuple(rows[key]))
            self.assertEqual(json.loads(r[8]),dict(self.export,platformBillId=key) if i<7 else self.live)
        choices=service_expenses.decisions(self.root,1)
        self.assertEqual(service_expenses.match(choices,1,bid,stored[0][2:8]),'business')
        rows['replacement']=rows.pop('live-0')
        self.reject(rows)

    def test_whole_day_only_and_all_fields_must_match(self):
        self.seed('导出-1',self.row,self.export)
        self.reject({})
        self.reject({'a':self.row,'b':self.row})
        for index,value in enumerate(('other',300,'交易收入','其他服务','业务支出。'),1):
            with self.subTest(field=index):
                changed=[*self.row]
                changed[index]=value
                self.reject({'a':changed})
        for value in ({},{'createdAt':None},{'createdAt':self.at+1},{'createdAt':self.at-86400},
                      {'createdAt':True},{'createdAt':10**30},dict(self.live,mallId=2),dict(self.live,billId='z')):
            self.reject({'a':self.row},{'a':value})
        self.reject({'导出-1':self.row})

    def test_unknown_export_time_and_ambiguous_duplicates_fail(self):
        self.seed('导出-1',self.row,{})
        self.reject({'a':self.row})
        with self.db:
            self.db.execute('update bills set meta=?',(json.dumps(self.export),))
        self.seed('导出-2',self.row,self.export)
        self.reject({'a':self.row,'b':self.row})

    def test_direct_id_reserved_before_identical_unbound_export(self):
        self.seed('导出-1',self.row,self.export)
        self.seed('a',self.row,self.live)
        self.reject({'b':self.row,'c':self.row})
        self.save({'b':self.row,'a':self.row})
        self.assertEqual(json.loads(self.snapshot()[0][0][-1])['platformBillId'],'b')
        self.reject({'a':self.row,'b':self.row},{'a':{},'b':self.live})

    def test_bound_aliases_are_shop_scoped_and_cannot_cross_days(self):
        self.seed('导出-1',self.row,self.export)
        self.save({'a':self.row},mid=2)
        self.assertNotIn('platformBillId',json.loads(self.snapshot()[0][0][-1]))
        self.save({'a':self.row})
        day=self.d+dt.timedelta(days=1)
        row=[str(day),*self.row[1:]]
        later={'createdAt':self.at+86400}
        self.reject({'a':row},{'a':later},day=day)
        self.seed('导出-2',row,dict(later,source='export'))
        self.reject({'a':row},{'a':later},day=day)
        self.seed('导出-2',row,dict(later,source='export'),mid=2)
        self.reject({'a':row},{'a':later},mid=2,day=day)

    def test_direct_keys_remain_immutable_but_new_live_rows_allowed(self):
        self.save({'a':self.row})
        self.save({'a':self.row,'b':self.row})
        self.reject({'a':self.row,'b':[*self.row[:-1],'已变更']})
        self.reject({'a':self.row,'c':self.row})
        day=self.d+dt.timedelta(days=1)
        row=[str(day),*self.row[1:]]
        self.reject({'a':row},{'a':{'createdAt':self.at+86400}},day=day)

    def test_missing_physical_rows_cannot_clear_previous_coverage(self):
        with self.db:
            ledger.record(self.db,1,'bills',{str(self.d):2})
        self.reject({})
        self.reject({'a':self.row})
        self.save({'a':self.row,'b':self.row})
        self.assertEqual(len(self.snapshot()[0]),2)
