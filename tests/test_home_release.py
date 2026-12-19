"""Only complete, replayed shop days may enter the customer overview."""
import copy
import datetime as dt
import unittest

import test_accounting_rules
import operations_status
import reconciliation_rules


def verified_day(day='2025-01-01'):
    row=test_accounting_rules.DailyPolicy().sample()
    row.update(day=day,audit='核心核验通过',uv=21,pv=42,buyers=2,cash=960,
               success=180,reportedRefundOrders=1,detailRefundOrders=1,missingCostOrders=0)
    row['available']['traffic']=True
    reconciliation_rules.certify(row,str(dt.date.fromisoformat(day)+dt.timedelta(days=1)))
    row['accounting']['replay']='verified'
    return row


class HomeRelease(unittest.TestCase):
    first='2025-01-01'
    today='2025-01-02'

    def release(self,row):
        return operations_status.home_release([row,dict(day=self.today)],self.first,self.today)

    def test_no_partial_profit_or_current_day_and_no_ledger_mutation(self):
        row=verified_day()
        saved=copy.deepcopy(row)
        self.assertEqual(self.release(row),dict(version=1,ready=[self.first],blocked={}))
        self.assertEqual(saved,row)
        for key in ('profit','spend','reportedRefund','income','gmv','cost','refund','fee','other','success'):
            with self.subTest(key=key):
                self.assertFalse(self.release(dict(row,**{key:row[key]+1}))['ready'])
        for key in ('cash','cashback','uv','pv','buyers','reportedOrders','success','detailOrders','profit','missingCostOrders'):
            for value in (None,False,0.0):
                with self.subTest(key=key,value=value):
                    self.assertFalse(self.release(dict(row,**{key:value}))['ready'])
        for value in (0,-1):
            changed=dict(row,profit=value,cost=row['cost']+row['profit']-value)
            self.assertEqual(self.release(changed)['ready'],[self.first])

    def test_source_and_second_engine_must_both_be_explicit(self):
        row=verified_day()
        self.assertEqual(row['accounting']['paymentBasis'],'discount')
        for key in row['available']:
            with self.subTest(key=key):
                self.assertFalse(self.release(dict(row,available=dict(row['available'],**{key:False})))['ready'])
        for fields in [dict(estimated=True),dict(incomeEstimated=True),dict(profitConfirmed=False),
                       dict(gaps=['异常']),dict(audit='商品销量有差异'),dict(missingCostOrders=1),
                       dict(accounting={}),dict(accounting=dict(row['accounting'],replay='conflict')),
                       dict(accounting=dict(row['accounting'],paymentBasis='legacy')),
                       dict(accounting=dict(row['accounting'],paymentBasis='settlement')),
                       dict(accounting=dict(row['accounting'],paymentBasis='direct')),
                       dict(accounting=dict(row['accounting'],stops=[dict(kind='conflict',domain='care')]))]:
            with self.subTest(fields=fields):
                self.assertFalse(self.release(dict(row,**fields))['ready'])

    def test_operator_reasons_are_structured_unique_and_do_not_contain_order_data(self):
        first=dt.date.fromisoformat(self.first)
        rows=[]
        for i in range(89):
            row=verified_day(str(first+dt.timedelta(days=i)))
            if i<16:
                row.update(profitConfirmed=False,profit=None,gaps=['测试隐私值'])
                audit=row['accounting']
                audit.update(state='blocked',replay='incomplete')
                if i<11:
                    row['available']['debits']=False
                    audit['stops'].append(dict(kind='collect',domain='refund',reason='测试隐私值'))
                if 7<=i<16:
                    audit['stops'].append(dict(kind='owner',domain='care',reason='测试隐私值'))
            rows.append(row)
        today=str(first+dt.timedelta(days=89))
        rows.append(dict(day=today))
        result=operations_status.home_release(rows,self.first,today)
        self.assertEqual((len(result['ready']),len(result['blocked'])),(73,16))
        self.assertNotIn('测试隐私值',repr(result))
        self.assertEqual(result['blocked'][rows[7]['day']],['collect.refund','owner.care'])
        self.assertNotIn(today,result['ready']+list(result['blocked']))
        for broken in (rows[1:],rows+[rows[0]],rows[:-1]):
            with self.assertRaises(ValueError):
                operations_status.home_release(broken,self.first,today)
