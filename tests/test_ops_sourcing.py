"""Offline parsing, shop selection and durable snapshots for authorized wholesale cards."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import ops_sourcing as source


class SourcingTests(unittest.TestCase):
    now='2026-11-15T12:00:00+08:00'
    stamp='2026-11-15T05:00:00+08:00'

    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.db=ledger.connect(self.root)
        self.addCleanup(self.db.close)
        clock=patch.object(ledger,'stamp',return_value=self.now)
        self.clock=clock.start()
        self.addCleanup(clock.stop)
        self.card=dict(link=source.BASE+'12345&from=search',text='云南甘蔗白砂糖\n￥19.80\n已售 1.25万+件\n全店5件起批')

    def offer(self,stamp=None,**fields):
        raw=source.parse(self.card,'白砂糖',stamp or self.stamp)
        return dict(raw,**fields)

    def test_price_order_minimum_and_sold_lower_bound_are_separate(self):
        row=self.offer()
        self.assertEqual((row['channel'],row['level'],row['price'],row['moq']),('wholesale','goods',1980,5))
        self.assertEqual((row['goodsSales'],row['salesLower'],row['sales']),(12500,True,None))
        self.assertEqual(row['url'],source.BASE+'12345')
        for text,expected in [('已售0件',0),('已售23件',23),('热度400+',None),('已售1.2件',None),
                              ('已售10件\n已售20件',None),('已售5件\n已售5+件',None)]:
            card=dict(self.card,text='云南白砂糖\n¥3.01\n'+text)
            result=source.parse(card,'白砂糖',self.stamp)
            self.assertEqual(result['goodsSales'],expected)
            self.assertIsNone(result['sales'])

    def test_unrelated_cards_invalid_amounts_and_unknown_targets_are_ignored(self):
        for link in ('http://pifa.pinduoduo.com/goods/detail/?gid=1','https://example.com/goods/detail/?gid=1',
                     'https://pifa.pinduoduo.com/order/?gid=1',source.BASE+'1&gid=2',source.BASE+'abc'):
            self.assertIsNone(source.parse(dict(self.card,link=link),'白砂糖',self.stamp))
        for text in ('砂糖橘\n¥9','云南白砂糖\n¥0','白砂糖\n¥1.999','白砂糖\n¥2\n¥3',
                     '白砂糖\n¥1-5','白砂糖手机号\n¥5','<b>白砂糖</b>\n¥5'):
            self.assertIsNone(source.parse(dict(self.card,text=text),'白砂糖',self.stamp))

    def test_sku_identity_requires_same_title_and_unambiguous_price(self):
        row=self.offer()
        detail=dict(title=row['title'],supplier='批发示例店',skus=[['2斤装','¥4.00'],['10斤装','¥18.25'],
                                                          ['2斤装','¥4.00'],['1斤装','--']])
        variants=source.variants(row,detail)
        self.assertEqual([(r['sku'],r['price']) for r in variants],[('2斤装',400),('10斤装',1825)])
        self.assertTrue(all(r['sales'] is None and r['goodsSales']==12500 for r in variants))
        self.assertEqual(source.variants(row,dict(detail,title='不同商品')),[])
        self.assertEqual(source.variants(row,dict(detail,skus=[['同一款','¥3'],['同一款','¥4']])),[])
        page=Mock()
        tab=page.context.new_page.return_value
        tab.url=source.BASE+'9999'
        self.assertEqual(source._detail(page,row['url'],row),[])
        tab.evaluate.assert_not_called()
        tab.close.assert_called_once()

    def test_search_opens_only_a_bounded_sample_and_keeps_card_after_detail_timeout(self):
        page=Mock(url='https://pifa.pinduoduo.com/')
        box,goods=Mock(),Mock()
        page.locator.side_effect=[box,goods]
        box.input_value.return_value='白砂糖'
        page.get_by_text.return_value.click.side_effect=lambda **kw: setattr(page,'url','https://pifa.pinduoduo.com/search')
        goods.evaluate_all.return_value=[self.card,self.card,dict(self.card,link=source.BASE+'54321')]
        with patch.dict(sys.modules,{'playwright.sync_api':SimpleNamespace(TimeoutError=TimeoutError)}), \
                patch.object(source,'_detail',side_effect=TimeoutError) as read:
            rows=source.search(page,'白砂糖',self.stamp)
        self.assertEqual([r['url'] for r in rows],[source.BASE+'12345',source.BASE+'54321'])
        self.assertEqual(read.call_count,1)
        page.get_by_text.assert_called_once_with('搜索',exact=True)

    def test_beijing_day_older_capture_and_merchant_isolation(self):
        old='2026-11-14T20:15:00+00:00'
        source.save(self.db,1,'白砂糖',old,[self.offer(old)])
        row=self.db.execute('select day,checked from supply_snapshot where mid=1').fetchone()
        self.assertEqual(tuple(row),('2026-11-15','2026-11-15T04:15:00+08:00'))
        source.save(self.db,1,'白砂糖',self.stamp,[self.offer(price=300)])
        source.save(self.db,2,'白砂糖',self.stamp,[self.offer(price=500)])
        source.save(self.db,1,'白砂糖',old,[self.offer(old,price=100)])
        self.assertEqual(source.read(self.root,1)['rows'][0]['price'],300)
        self.assertEqual(source.read(self.root,2)['rows'][0]['price'],500)
        self.assertEqual(source.read(self.root,3)['state'],'missing')

    def test_field_whitelist_timestamp_and_failed_refresh_keep_last_snapshot(self):
        source.save(self.db,1,'白砂糖',self.stamp,[self.offer(sales=93,secret='synthetic',source='unknown')])
        result=source.read(self.root,1)
        self.assertNotIn('secret',str(result))
        self.assertIsNone(result['rows'][0]['sales'])
        self.assertEqual(result['rows'][0]['source'],'拼多多批发 · 搜索展示价')
        for row in (self.offer(price=-10),self.offer(price=0),self.offer(level='sku'),self.offer(checked=self.now),
                    self.offer(url='https://example.com/detail'),self.offer(goodsSales=-1),self.offer(salesLower=123)):
            with self.assertRaises(ValueError):
                source.save(self.db,1,'白砂糖',self.stamp,[row])
        with self.assertRaises(ValueError):
            source.save(self.db,1,'白砂糖',self.stamp,[])
        self.assertEqual(source.read(self.root,1),result)
        self.clock.return_value='2026-11-22T08:00:00+08:00'
        self.assertEqual(source.read(self.root,1)['state'],'ok')
        self.clock.return_value='2026-11-23T01:00:00+08:00'
        self.assertEqual(source.read(self.root,1)['state'],'stale')
        ledger.mark(self.root,1,'wholesale','error','待重新采集')
        unavailable=source.read(self.root,1)
        self.assertEqual(unavailable['state'],'unavailable')
        self.assertEqual(unavailable['rows'],result['rows'])

    def test_malformed_latest_snapshot_falls_back_to_verified_previous_data(self):
        old='2026-11-14T04:15:00+08:00'
        source.save(self.db,1,'白砂糖',old,[self.offer(old)])
        for raw in ('{', json.dumps([self.offer(price=-12)]), json.dumps([self.offer(url='invalid')])):
            with self.db:
                self.db.execute('insert or replace into supply_snapshot values(?,?,?,?,?)',
                                (1,'2026-11-15','白砂糖',self.stamp,raw))
            info=source.read(self.root,1)
            self.assertEqual((info['state'],info['checked']),('unavailable',old))
            self.assertEqual(info['rows'][0]['price'],1980)
