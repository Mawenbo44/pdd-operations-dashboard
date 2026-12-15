"""Synthetic portal pages, aggregate-only review snapshots and store boundaries."""
from contextlib import closing, nullcontext
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import ops_reviews as reviews


def ref(n):
    return f'000001-{n:014d}'


def page_fixture(pages,total):
    page=Mock(url='https://'+reviews.HOST+reviews.PAGE)
    page.get_by_text.return_value.first.get_attribute.return_value='btn_checked'
    controls={k:Mock() for k in ['count','size','headers','next']}
    controls['count'].first.inner_text.return_value=f'共有 {total} 条'
    controls['size'].first.input_value.return_value=str(reviews.SIZE)
    index=0
    def next_page(**kwargs):
        nonlocal index
        index+=1
    controls['next'].first.click.side_effect=next_page
    controls['headers'].evaluate_all.side_effect=lambda script:pages[index]
    def locate(selector):
        if 'totalText' in selector:return controls['count']
        if 'sizeChanger' in selector:return controls['size']
        if 'PGT_next' in selector:return controls['next']
        if selector=='.evaluation-item-header':return controls['headers']
        raise AssertionError('unexpected portal control')
    page.locator.side_effect=locate
    return page,controls


class ReviewCapture(unittest.TestCase):
    checked='2026-11-15T05:00:00+08:00'
    date='2026-11-14'

    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.db=ledger.connect(self.root)
        self.addCleanup(self.db.close)
        with closing(sqlite3.connect(self.root/'pdd.db')) as db,db:
            db.execute('create table p_sale(mid integer,sn text,day text,goods_id text,sku text,qty integer,private text)')
            db.executemany("insert into p_sale values (?,?,?,?,?,?,'synthetic-private-name')",[
                (1,ref(1),'2026-11-08','101','11',1000),
                (1,ref(2),'2026-11-08','101','11',1),
                (1,ref(3),'2026-11-10','101','12',7),
                (1,ref(4),'2026-11-08','101','11',5),
                (1,ref(4),'2026-11-08','102','22',5),
                (1,ref(5),'2026-11-14','101','11',1),
                (1,ref(6),'2026-11-15','101','11',1),
                (1,ref(7),'2026-11-08','101',None,1),
                (1,ref(8),'2026-01-02','101','11',1),
                (2,ref(9),'2026-11-08','201','99',50)])
        clock=patch.object(ledger,'stamp',return_value='2026-11-15T06:00:00+08:00')
        self.now=clock.start()
        self.addCleanup(clock.stop)

    def aggregate(self,rows=None,total=None,mid=1,checked=None):
        if rows is None:rows=[(self.date,ref(1)),(self.date,ref(2)),(self.date,ref(3))]
        return reviews.aggregate(self.root,mid,checked or self.checked,rows,len(rows) if total is None else total)

    def test_pagination_last_short_page_and_capped_portal(self):
        rows=[(self.date,ref(i)) for i in range(1,84)]
        pages=[rows[:40],rows[40:80],rows[80:]]
        page,controls=page_fixture(pages,83)
        self.assertEqual(reviews.fetch(page),(rows,83))
        self.assertEqual(controls['next'].first.click.call_count,2)
        page,controls=page_fixture(pages,83)
        with patch.object(reviews,'MAX_PAGES',2):
            limited,total=reviews.fetch(page)
        self.assertEqual((len(limited),total),(80,83))
        self.assertEqual(self.aggregate(limited,total)['state'],'partial')
        self.assertEqual(controls['next'].first.click.call_count,1)

    def test_page_switch_total_and_identity_fail_closed(self):
        batch=[(self.date,ref(i)) for i in range(40)]
        page,_=page_fixture([batch,batch],80)
        with self.assertRaises(ValueError):reviews.fetch(page)
        page,controls=page_fixture([batch],40)
        controls['count'].first.inner_text.side_effect=['共40条','共39条']
        with self.assertRaises(ValueError):reviews.fetch(page)
        page,_=page_fixture([batch],40)
        page.url='https://example.org'+reviews.PAGE
        with self.assertRaises(ValueError):reviews.fetch(page)
        page,_=page_fixture([batch],40)
        page.get_by_text.return_value.first.get_attribute.return_value='not-selected'
        with self.assertRaises(ValueError):reviews.fetch(page)

    def test_page_signatures_allow_equal_first_rows_and_reject_nonadjacent_replay(self):
        a=[(self.date,'')]+[(self.date,ref(i)) for i in range(1,40)]
        b=[(self.date,'')]+[(self.date,ref(i)) for i in range(40,79)]
        page,_=page_fixture([a,b],80)
        self.assertEqual(reviews.fetch(page),(a+b,80))
        page,_=page_fixture([a,b,list(reversed(a))],120)
        with self.assertRaises(ValueError):reviews.fetch(page)

    def test_order_link_is_deduplicated_and_never_weighted_by_order_quantity(self):
        rep=self.aggregate()
        self.assertEqual((rep['state'],rep['matched'],rep['seen'],rep['unique']),('ok',3,3,3))
        self.assertEqual([(r['sku'],r['count']) for r in rep['rows']],[('11',2),('12',1)])
        self.assertEqual(sum(r['count'] for r in rep['rows']),3)
        dup=self.aggregate([(self.date,ref(1)),(self.date,ref(1)),('2026-11-13',ref(1)),('2026-11-11',ref(3))])
        self.assertEqual((dup['state'],dup['matched'],dup['seen'],dup['unique']),('partial',2,4,2))
        self.assertEqual((dup['start'],dup['end']),('2026-11-11',self.date))

    def test_missing_identity_ambiguous_order_wrong_shop_and_date_are_excluded(self):
        rows=[('2026-11-15',ref(6)),(self.date,ref(4)),(self.date,ref(7)),(self.date,ref(8)),
              (self.date,ref(9)),(self.date,''),(self.date,'unconfirmed'),(self.date,ref(3)),
              ('2026-11-13',ref(5)),('',ref(2))]
        result=self.aggregate(rows)
        self.assertEqual(result['matched'],1)
        self.assertEqual(result['rows'],[dict(mid=1,day='2026-11-10',reviewDay=self.date,
                                              goodsId='101',sku='12',count=1)])
        self.assertEqual(self.aggregate(rows,mid=2)['rows'][0]['goodsId'],'201')
        missing=self.aggregate([(self.date,None),(self.date,ref(1))])
        self.assertEqual((missing['matched'],missing['state']),(1,'partial'))
        with self.assertRaises(ValueError):self.aggregate([(self.date,ref(9))])
        with self.assertRaises(ValueError):self.aggregate(rows+[('',ref(1))])
        with self.assertRaises(ValueError):self.aggregate([],0)
        with self.assertRaises(ValueError):self.aggregate(total=2)
        with self.assertRaises(ValueError):self.aggregate(checked='2026-11-15T05:00:00')
        for invalid in ('2026-11-16','2026-06-01','not-a-date'):
            with self.assertRaises(ValueError):self.aggregate([(invalid,ref(1))])
        with self.assertRaises(ValueError):
            self.aggregate([('2026-11-11',ref(1)),('2026-11-12',ref(2))])

    def test_persisted_snapshot_has_no_identifiers_text_or_private_data(self):
        report=self.aggregate()
        extra=dict(report,rawText='synthetic-private-review',
                   rows=[dict(r,order=ref(1),qty=999,name='synthetic-private-name') for r in report['rows']])
        reviews.save(self.db,1,extra)
        self.assertEqual(reviews.read(self.root,1),report)
        payload=self.db.execute('select report from review_mix where mid=1').fetchone()[0]
        self.assertNotIn('synthetic-private-name',payload)
        self.assertNotIn('synthetic-private-review',payload)
        self.assertNotIn('qty',payload)
        self.assertFalse(any(ref(n) in payload for n in range(1,10)))
        for row in json.loads(payload)['rows']:
            self.assertEqual(set(row),{'mid','day','reviewDay','goodsId','sku','count'})
        with self.assertRaises(ValueError):reviews.save(self.db,2,report)
        self.assertEqual(reviews.read(self.root,2)['state'],'missing')
        # A legacy snapshot must pass the same filter as a new capture.
        with self.db:
            self.db.execute('update review_mix set report=? where mid=1',(json.dumps(extra),))
        self.assertEqual(reviews.read(self.root,1),report)

    def test_invalid_counts_or_identity_never_replace_a_good_capture(self):
        report=self.aggregate()
        reviews.save(self.db,1,report)
        later=self.aggregate(checked='2026-11-15T05:40:00+08:00')
        for bad in (dict(later,matched=4),dict(later,seen=2),dict(later,unique=False),
                    dict(later,rows=[]),dict(later,state='unavailable'),
                    dict(later,start='2026-11-16'),dict(later,end='2026-09-36')):
            with self.assertRaises(ValueError):reviews.save(self.db,1,bad)
        for field in (dict(day='2026-11-15'),dict(reviewDay='2026-11-16'),dict(mid=2),
                      dict(count=True),dict(count=-1),dict(sku=ref(1)),dict(goodsId=None)):
            bad=dict(later,rows=[dict(r,**field) for r in later['rows']])
            with self.assertRaises(ValueError):reviews.save(self.db,1,bad)
        self.assertEqual(reviews.read(self.root,1),report)
        with self.db:
            self.db.execute("update review_mix set report='corrupt'")
        reviews.save(self.db,1,later)
        self.assertEqual(reviews.read(self.root,1),later)

    def test_fewer_matches_older_snapshot_and_stale_or_failed_attempt(self):
        report=self.aggregate()
        reviews.save(self.db,1,report)
        reviews.save(self.db,1,self.aggregate(checked='2026-11-14T20:00:00+00:00'))
        reviews.save(self.db,1,self.aggregate([(self.date,ref(1))],checked='2026-11-15T05:30:00+08:00'))
        self.assertEqual(reviews.read(self.root,1),report)
        self.now.return_value='2026-11-22T09:00:00+08:00'
        self.assertEqual(reviews.read(self.root,1)['state'],'ok')
        self.now.return_value='2026-11-23T09:00:00+08:00'
        self.assertEqual(reviews.read(self.root,1)['state'],'unavailable')
        self.now.return_value='2026-11-15T07:00:00+08:00'
        ledger.mark(self.root,1,'review_mix','error','本次未取得数据')
        result=reviews.read(self.root,1)
        self.assertEqual(result['state'],'unavailable')
        self.assertEqual(result['rows'],report['rows'])

    def test_bad_data_cannot_leak_another_shops_snapshot(self):
        report=self.aggregate()
        reviews.save(self.db,1,report)
        other=self.aggregate([(self.date,ref(9))],mid=2)
        for damaged in ('{',json.dumps(other),json.dumps(dict(report,matched=99))):
            with self.db:
                self.db.execute('update review_mix set report=? where mid=1',(damaged,))
            result=reviews.read(self.root,1)
            self.assertEqual(result['state'],'unavailable')
            self.assertFalse(result['rows'])

    def test_portal_switch_is_checked_before_and_after_read(self):
        with patch('collect_details.resolve_mall_id',side_effect=[1,ValueError('模拟换店')]) as verify, \
                patch('statement_sync.portal',return_value=nullcontext(object())), \
                patch.object(reviews,'fetch',return_value=([(self.date,ref(1))],1)):
            with self.assertRaises(ValueError):reviews.collect(self.root,None,1,0)
            self.assertEqual(verify.call_count,2)
        self.assertEqual(reviews.read(self.root,1)['state'],'missing')
