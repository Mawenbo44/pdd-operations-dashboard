import sys
import datetime as dt
import json
import tempfile
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import operations_status as ops

class OperationsStatus(unittest.TestCase):
    def test_old_partial_job_is_preserved_separately_from_current_data(self):
        now=dt.datetime(2026,5,3,12,tzinfo=ops.TZ)
        days=[dict(day=d,audit='核心核验通过') for d in ('2026-05-01','2026-05-02')]
        fields=('trade','orders','bills','refunds','ad_report','traffic')
        for missing in (0,1):
            failed=['交易、售后、推广、流量和资金补采']
            sync=dict(ok=False,busy=False,revision=8,failed=failed,message='请查看缺口后重试')
            counts=dict(trade=0,orders=0,refunds=0,debits=missing,ads=0,bills=0,traffic=0)
            inspection=dict(expected=2,verified=1,beforeCost=1-missing,incomplete=missing,
                            replayConflicts=0,missing=counts)
            info=dict(today='2026-05-03',days=days,sync=sync,coverage=dict.fromkeys(fields,2),
                      inspection=inspection)
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as tmp:
                ops.explain_sync(tmp,1,info,{},now)
                self.assertEqual((sync['ok'],sync['revision'],sync['failed']),(False,8,failed))
                self.assertIn('已确认利润 1 天',sync['message'])
                self.assertNotIn('重试',sync['message'])
                self.assertEqual(len(sync['sourceProgress']['rows']),6)
                if missing:
                    self.assertNotIn('七项资料已齐',sync['message'])
                    self.assertIn('退款扣账缺 1 天',sync['message'])
                else:
                    self.assertIn('七项资料已齐',sync['message'])
                    self.assertIn('1 天仅核到扣商品成本前',sync['message'])

    def test_bill_export_wait_is_independent_of_a_realtime_block(self):
        now=dt.datetime(2026,12,14,15,tzinfo=ops.TZ)
        pending=dict(status='ok',stamp=(now-dt.timedelta(hours=2)).isoformat(),msg='')
        sources={'export_request':pending}
        def run(now,bills):
            sync=dict(busy=False,ok=False,failed=['推广、流量和资金补采'])
            summary=dict(sync=sync,today='2026-12-14',days=[dict(day='2026-12-13')],coverage=dict(bills=bills))
            with tempfile.TemporaryDirectory() as tmp:ops.explain_sync(tmp,1,summary,sources,now)
            return sync.get('message','')
        self.assertIn('12-14 17:00:00',run(now,0))
        self.assertNotIn('17:00:00',run(now,1))
        self.assertNotIn('17:00:00',run(now+dt.timedelta(hours=2),0))

    def test_hidden_order_gap_is_visible_even_without_realtime_restrictions(self):
        now=dt.datetime(2026,12,14,15,tzinfo=ops.TZ)
        sync=dict(ok=False,busy=False,failed=['官方订单报表'])
        row=dict(day='2026-11-22',reportedOrders=8,orderSource='交易日报',audit='订单未结或待补')
        summary=dict(today='2026-12-14',days=[row,dict(row,day='2026-11-23',reportedOrders=0)],sync=sync)
        with tempfile.TemporaryDirectory() as tmp:
            ops.explain_sync(tmp,1,summary,{},now)
        self.assertIn('1 天有成交',sync['message'])
        self.assertIn('0/2 天',sync['message'])
        self.assertFalse(sync['ok'])
        summary.update(coverage=dict(trade=2,orders=0,bills=1,traffic=2,refunds=2,ad_report=2))
        with tempfile.TemporaryDirectory() as tmp:
            ops.explain_sync(tmp,1,summary,{},now)
        self.assertEqual(sync['sourceProgress']['passed'],0)
        self.assertEqual([x['days'] for x in sync['sourceProgress']['rows']],[2,0,1,2,2,2])
        self.assertIn('交易日报',sync['notices'][0])
        self.assertIn('订单报表 0/2 天',sync['notices'][0])
        self.assertIn('资金账单 1/2 天',sync['notices'][0])
        self.assertNotIn('0/2 天通过核心核验',sync['message'])

    def test_restrictions_are_not_history_or_zero(self):
        now=dt.datetime(2026,12,14,14,tzinfo=ops.TZ)
        bill=dict(status='denied',stamp=now.isoformat(),msg='资金中心拒绝访问（403），raw')
        current=dict(day='2026-12-14',cash=None,spend=0)
        closed=dict(day='2026-12-13',audit='核心核验通过',profit=None)
        summary=dict(today=current['day'],days=[current,closed,dict(day='2026-12-12',audit='待核')])
        def check(root,items,**changes):
            sync=dict(dict(ok=False,busy=False,failed=['交易日报、商品和推广'],message='原始任务'),**changes)
            ops.explain_sync(root,1,dict(summary,sync=sync),items,now)
            return sync
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            key='/mms-gateway/venus/api/goods/promotion/v3/list#新店铺'
            limited=dict(last_error='frequency: raw',cooldown_until=now.timestamp()+60)
            (root/'health.json').write_text(json.dumps({key:limited}),encoding='utf8')
            result=check(root,{'bills':bill})
            self.assertFalse(result['ok'])
            self.assertEqual(result['failed'],['交易日报、商品和推广'])
            for part in ('1/2 天','403','12-15 02:00:00','12-14 14:01:00','今日资金流水待核'):
                self.assertIn(part,result['message'])
            self.assertNotIn('raw',result['message'])
            self.assertNotIn('推广消耗待核',result['message'])
            for change in (dict(ok=True),dict(busy=True),dict(failed=['昨日交易与流量复查'])):
                self.assertEqual(check(root,{'bills':bill},**change)['message'],'原始任务')
            limited['cooldown_until']=now.timestamp()
            (root/'health.json').write_text(json.dumps({key:limited}),encoding='utf8')
            self.assertNotIn('notices',check(root,{}))
            (root/'health.json').write_text('{',encoding='utf8')
            self.assertNotIn('notices',check(root,{}))

    def test_aging_difference_and_refunds(self):
        def row(day,paid,refund):
            return [day,'sn',1200,paid,None,'未收货',None,None,'一致',refund,None,'核对']
        table=dict(rows=[row('2026-11-28',None,None),row('2026-12-04',150,None),row('2026-11-23',None,350)])
        x,y=ops.backlog(table,'2026-12-13')
        self.assertEqual(x,dict(orders=2,income=2250,partial=1,longest=15,older=1,
                                partialOlder=1,partialLongest=20,partialUnverified=1))
        self.assertEqual(y['rows'][0][3],'单列退款')
        self.assertIsNone(y['rows'][0][7])
        self.assertEqual(y['rows'][1][3],'15 天及以上')
        self.assertEqual(y['rows'][2][7],1050)

    def test_only_reconciled_positive_spend_without_net_is_flagged(self):
        row=dict(day='2026-12-11',spend=967,adAccount=967,adReport=967,adNet=0,adStatus='金额相符')
        old=dict(row,day='2026-12-05')
        changed=[dict(row,**v) for v in [dict(spend=0),dict(adAccount=None),dict(adReport=968),dict(adNet=None),
                   dict(adNet=1),dict(day='2026-12-13'),dict(adStatus='总额待核')]]
        self.assertEqual(ops.quiet_ad_days([row,old,*changed],'2026-12-13'),[row])
        self.assertTrue(old['spentWithoutNet'])
        self.assertFalse(any(x['spentWithoutNet'] for x in changed))

    def test_publish_wait_does_not_hide_other_failures(self):
        sync=dict(failed=['昨日交易与流量复查'],busy=False)
        s=dict(sync=sync,days=[{},{}],coverage=dict(trade=1,traffic=0))
        ops.show_waiting(s)
        self.assertNotIn('waiting',sync)
        s['coverage']['traffic']=1
        sync['failed'].append('生成看板')
        ops.show_waiting(s)
        self.assertNotIn('waiting',sync)
        sync['failed'].pop()
        ops.show_waiting(s)
        self.assertTrue(sync['waiting'])

    def test_refund_alert_uses_confirmed_offsets_and_distinguishes_open_debits(self):
        from refund_links import ACCRUAL_NOTE
        today='2026-11-08'
        d='2026-11-06'
        row=[d,'refund','order','a',1,230,None,None,None,'退款','退款成功','',1,None,ACCRUAL_NOTE,d,d,0]
        present=[today,'next','other','a',1,405,None,None,None,'退款','退款成功','',1,None,
                 '已见当日扣账，待日终确认',today,today,0]
        source={'returns':{'rows':[row]},'cash':{'rows':[]}}
        model=dict(today=today,unposted={'older':0},days=[],balance=None,missingSku=0,carePending=0)
        def messages(value):
            return ops.signals(model,source,offsets={'refund':value})
        self.assertEqual(messages(('order',230)),[])
        for value in (('order',231),('other',230),None):
            self.assertIn('缺少扣账凭证',messages(value)[0]['title'])
        source['returns']['rows'].append(present)
        alerts=messages(('order',230))
        self.assertEqual(len(alerts),1)
        self.assertEqual(alerts[0]['severity'],'neutral')
        self.assertIn('待日终',alerts[0]['title'])
        model['today']='2026-11-09'
        self.assertIn('缺少扣账凭证',messages(('order',230))[0]['title'])

    def test_no_double_charge_and_action_links(self):
        row=['2026-12-05','r','sale',None,1,700,None,0,None,'退款','退款成功']
        tables={'returns':{'rows':[row]},'cash':{'rows':[]}}
        model=dict(unposted={'older':0},days=[],balance=None,missingSku=0,carePending=0)
        items=ops.signals(model,tables)
        self.assertEqual(items[0]['query'],'sale')
        self.assertEqual(items[0]['tab'],'exceptions')
        row[6]=700
        self.assertEqual(ops.signals(model,tables),[])
