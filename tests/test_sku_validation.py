"""Synthetic, shop-scoped SKU allocation experiments. No external requests or private files."""
import datetime as dt
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import sku_validation as validation
import test_payment_reconciliation as fixture


class AllocationChecks(unittest.TestCase):
    start=dt.date(2026,10,1)

    def date(self,n):
        return str(self.start+n*dt.timedelta(days=1))

    def data(self,parts):
        days,rows=[],[]
        for index,goods in enumerate(parts):
            if goods is None:
                continue
            day=self.date(index)
            count=0
            for gid,skus in goods.items():
                for sku,qty in skus.items():
                    if not qty:
                        continue
                    count+=1
                    rows.append([day,f'private-reference-{index}-{count}',gid,sku,'商品'+str(index),
                                 '规格'+sku,qty,None,None,None,100,5,'已发货'])
            days.append(dict(day=day,detailOrders=count,income=100*count,
                             available=dict(dealEvidence=True)))
        return [['irrelevant future inventory']],dict(days=days),{'items':{'rows':rows}},[]

    def validate(self,parts,reviews=None,n=None):
        n=len(parts) if n is None else n
        with patch.object(validation.ops,'_read',return_value=self.data(parts)):
            result=validation.validate(Path('synthetic'),1,reviews,self.date(n))
        text=json.dumps(result,allow_nan=False)
        self.assertNotIn('private-reference-',text)
        self.assertNotIn('irrelevant future inventory',text)
        return result

    def test_historical_roster_excludes_future_candidates_and_single_sku_from_both_baselines(self):
        before={'g':{'A':3,'B':1},'single':{'S':10000},'transition':{'Z':1}}
        after={'g':{'A':1,'B':2,'C':1},'single':{'S':10000},
               'transition':{'Z':1,'Y':1},'cold':{'X':5}}
        periods=[before]*14+[after]*7
        result=self.validate(periods)
        h,c=result['history'],result['coverage']
        self.assertEqual((h['skuCount'],h['goodsCount'],h['units'],h['newSkuUnits']),(3,1,28,7))
        self.assertEqual((h['absoluteError'],h['wape'],h['baselineWape']),(28,1,0.5))
        self.assertAlmostEqual(h['mae'],28/3)
        scores={r['sku']:r for r in h['rows']}
        self.assertEqual(set(scores),{'A','B','C'})
        self.assertEqual([scores[k]['allocated'] for k in 'ABC'],[21,7,0])
        self.assertEqual([scores[k]['baseline'] for k in 'ABC'],[14,14,0])
        self.assertEqual([scores[k]['actual'] for k in 'ABC'],[7,14,7])
        self.assertEqual(scores['A']['title'],'商品13')
        self.assertTrue(scores['C']['newSku'])
        self.assertEqual((c['heldDays'],c['singleUnits'],c['coldUnits'],c['scoredUnits']),(7,70014,35,28))
        self.assertEqual(c['heldUnits'],c['singleUnits']+c['coldUnits']+c['scoredUnits'])
        self.assertEqual(h['singleToMulti']['wape'],1)
        self.assertFalse(h['windows'][0]['extrapolatable'])
        # Change all future sales while keeping the same product total. Neither method learns new weights.
        other=self.validate([before]*14+[{'g':{'D':4}}]*7+[{'g':{'B':70000}}],n=21)['history']
        rows={r['sku']:r for r in other['rows']}
        self.assertEqual([rows[k]['allocated'] for k in 'ABD'],[21,7,0])
        self.assertEqual([rows[k]['baseline'] for k in 'ABD'],[14,14,0])
        self.assertEqual(other['wape'],2)

    def test_nonoverlap_fallback_and_unverified_days_do_not_become_zero(self):
        sample={'g':{'A':1,'B':1}}
        data=[sample]*14+[None]+[sample]*28+[None]+[sample]*13
        result=self.validate(data)
        c,h=result['coverage'],result['history']
        self.assertEqual([r['days'] for r in c['ranges']],[14,28,13])
        self.assertEqual((c['days'],c['units'],c['heldDays'],c['spanGaps']),(55,110,21,2))
        self.assertEqual([(group['trainDays'],group['windowCount']) for group in h['groups']],[(14,2),(7,1)])
        seen=set()
        for w in h['windows']:
            self.assertLess(w['trainTo'],w['from'])
            start=dt.date.fromisoformat(w['from'])
            dates={start+n*dt.timedelta(days=1) for n in range(7)}
            self.assertTrue(seen.isdisjoint(dates))
            seen.update(dates)
            self.assertFalse(any(data[(d-self.start).days] is None for d in dates))
        self.assertEqual(h['wape'],0)
        damaged=self.data([sample]*14)
        damaged[1]['days'][7]['incomeEstimated']=True
        with patch.object(validation.ops,'_read',return_value=damaged):
            result=validation.validate(Path('synthetic'),1,today=self.date(14))
        self.assertEqual(result['coverage']['days'],13)
        self.assertEqual(result['history']['windowCount'],0)

    def test_zeros_and_fractions_do_not_create_artificial_accuracy(self):
        before={'g':{'A':1,'B':2}}
        empty=self.validate([before]*14+[{}]*7)['history']
        self.assertEqual((empty['skuCount'],empty['units'],empty['zeroActualCount']),(2,0,2))
        self.assertIsNone(empty['wape'])
        self.assertIsNone(empty['baselineWape'])
        self.assertEqual(empty['status'],'样本不足')
        data=[before]*14+[{'g':{'A':1}}]+[{}]*6
        h=self.validate(data)['history']
        self.assertAlmostEqual(h['absoluteError'],4/3)
        self.assertAlmostEqual(h['baselineAbsoluteError'],1)
        self.assertAlmostEqual(sum(r['allocated'] for r in h['rows']),1)
        self.assertEqual(h['zeroActualCount'],1)

    def test_aggregate_errors_are_weighted_by_actual_units_not_window_count(self):
        before={'g':{'A':1,'B':1}}
        series=[before]*14+[{'g':{'A':1}}]*7+[{'g':{'A':200,'B':100}}]*7
        h=self.validate(series)['history']
        self.assertEqual(h['windowCount'],2)
        self.assertEqual(h['absoluteError'],7)
        self.assertEqual(h['units'],2107)
        self.assertAlmostEqual(h['wape'],7/2107)
        self.assertAlmostEqual(h['mae'],7/4)

    def reviews(self,sku='B'):
        return dict(state='partial',checked=self.date(5)+'T07:30:00+08:00',start=self.date(3),
                    end=self.date(4),seen=4,total=25,matched=2,unique=3,
                    rows=[dict(mid=1,goodsId='g',day=self.date(i),reviewDay=self.date(r),sku=k,count=1)
                          for i,r,k in [(0,3,'A'),(2,4,sku)]])

    def review_sales(self):
        return [{'g':{'A':5,'B':1}}, {'g':{'B':10},'other':{'C':999}}, {'g':{'A':2,'B':2,'C':1}}]

    def test_partial_reviews_score_full_deal_span_not_the_dates_of_reviews_or_only_reviewed_orders(self):
        data=self.review_sales()
        raw=self.reviews()
        res=self.validate(data,raw,n=6)
        r=res['reviews']
        self.assertEqual((r['state'],r['seen'],r['matched'],r['reviewCount']),('partial',4,2,2))
        self.assertEqual((r['eligibleOrders'],r['units'],r['skuCount'],r['uncoveredReviewUnits']),(6,21,3,1))
        self.assertAlmostEqual(r['reviewCoverage'],2/6)
        self.assertAlmostEqual(r['wape'],7/21)
        self.assertEqual([r['windows'][0][k] for k in ('from','to')],[self.date(0),self.date(2)])
        self.assertEqual(r['windows'][0]['trainDays'],0)
        self.assertTrue(all(x['trainUnits'] is None for x in r['rows']))
        self.assertEqual(res['history']['windowCount'],0)
        self.assertIn('评价延迟',r['uncertainty'])
        with patch.object(validation.ops,'_read',return_value=self.data(data)):
            self.assertEqual(r,validation.validate_reviews(Path('synthetic'),1,raw,self.date(6)))

    def test_one_reviewed_variant_in_a_multi_sku_listing_is_not_dropped(self):
        r=self.validate(self.review_sales(),self.reviews('A'),n=6)['reviews']
        self.assertEqual(r['singleReviewProductWindows'],1)
        self.assertEqual((r['reviewCount'],r['skuCount'],r['newSkuUnits']),(2,3,14))
        self.assertAlmostEqual(r['wape'],28/21)
        self.assertEqual(r['wape'],r['baselineWape'])
        true_single=[{'g':{'A':5}}, {}, {'g':{'A':1}}]
        single=self.validate(true_single,self.reviews('A'),n=6)['reviews']
        self.assertIsNone(single['wape'])
        self.assertEqual(single['reviewCount'],0)

    def test_review_integrity_age_and_store_guards(self):
        raw=self.reviews()
        for invalid in [None,dict(raw,state='missing'),dict(raw,state='unavailable'),dict(raw,matched=1),
                        dict(raw,seen=1),dict(raw,checked=self.date(7)+'T05:00:00+08:00'),
                        dict(raw,rows=[dict(r,mid=2) for r in raw['rows']]),
                        dict(raw,rows=[dict(r,sku='not-ours') for r in raw['rows']]),
                        dict(raw,rows=[dict(r,day=self.date(5)) for r in raw['rows']])]:
            with self.subTest(raw=invalid):
                r=self.validate(self.review_sales(),invalid,n=6)['reviews']
                self.assertFalse(r['rows'])
                self.assertIsNone(r['wape'])
                self.assertTrue(r['gaps'])
        stale=self.validate(self.review_sales(),raw,n=20)['reviews']
        self.assertEqual(stale['state'],'unavailable')

    def late_reviews(self, pairs, posted):
        return dict(state='partial', checked=self.date(posted+1)+'T05:00:00+08:00',
                    start=self.date(posted),end=self.date(posted),seen=8,total=20,matched=len(pairs),
                    rows=[dict(mid=1,day=self.date(day),reviewDay=self.date(posted),
                               goodsId=gid,sku=sku,count=1) for gid,sku,day in pairs])

    def test_head_to_head_checks_same_product_and_week_without_refitting_history(self):
        before={'g':{'A':3,'B':1},'one':{'X':1},'lost':{'s':2,'t':1},'unreviewed':{'L':1,'M':1}}
        after={'g':{'A':1,'B':2,'C':1},'one':{'X':1,'Y':1},'lost':{'s':2},'unreviewed':{'L':1,'M':1}}
        parts=[before]*14+[after]*7
        snapshot=self.late_reviews([('g','A',14),('g','B',3),('one','X',15),('lost','s',16)],22)
        with patch.object(validation,'LIMIT',1):
            report=self.validate(parts,snapshot,n=24)
            no_reviews=self.validate(parts,n=24)
        self.assertEqual(report['history'],no_reviews['history'])
        # Only g meets both multi-variant requirements. B's late review belongs to the training week.
        # Actual A/B/C = 7/14/7, prior = 21/7/0, uniform = 14/14/0, reviews = 28/0/0.
        self.assertEqual(report['headToHead'],dict(units=28,goodsCount=1,productWindows=1,reviewCount=1,
                                                    historyWape=1,reviewWape=1.5,baselineWape=.5))
        empty=dict(units=0,goodsCount=0,productWindows=0,reviewCount=0,
                   historyWape=None,reviewWape=None,baselineWape=None)
        self.assertEqual(no_reviews['headToHead'],empty)
        self.assertEqual(self.validate(parts,snapshot,n=31)['headToHead'],empty)
        wrong_shop=dict(snapshot,rows=[dict(r,mid=2) for r in snapshot['rows']])
        self.assertEqual(self.validate(parts,wrong_shop,n=24)['headToHead'],empty)

    def test_head_to_head_weights_weeks_by_units_and_groups_reviews_by_deal_day(self):
        parts=[{'g':{'A':1,'B':1}}]*21+[{'g':{'A':3,'B':1}}]*7
        snapshot=self.late_reviews([('g','A',14),('g','B',21)],28)
        h=self.validate(parts,snapshot,n=30)['headToHead']
        self.assertEqual((h['units'],h['goodsCount'],h['productWindows'],h['reviewCount']),(42,1,2,2))
        self.assertAlmostEqual(h['historyWape'],14/42)
        self.assertAlmostEqual(h['baselineWape'],14/42)
        self.assertAlmostEqual(h['reviewWape'],56/42)

    def test_empty_directory_remains_read_only(self):
        with tempfile.TemporaryDirectory() as folder:
            result=validation.validate(folder,1,today=self.date(22))
            self.assertIsNone(result['history']['absoluteError'])
            self.assertFalse(result['coverage']['ranges'])
            self.assertFalse(list(Path(folder).iterdir()))

    def test_integration_with_verified_store_and_sku_alignment(self):
        shop=fixture.PaymentReconciliation()
        shop.setUp()
        self.addCleanup(shop.doCleanups)
        shop.seed([(2,2)]*21)
        with shop.db,shop.aux:
            shop.db.execute("update p_sale set sku='B' where sn like '%-1'")
            shop.aux.execute("update parts set sku='B' where sn like '%-1'")
        end=dt.date.fromisoformat(shop.a)+21*dt.timedelta(days=1)
        result=validation.validate(shop.root,1,today=end)
        self.assertEqual(result['history']['skuCount'],2)
        self.assertEqual(result['history']['wape'],0)
        with shop.db:
            shop.db.execute('update p_sale set qty=2 where day=?',(shop.days[13],))
        result=validation.validate(shop.root,1,today=end)
        self.assertEqual(result['history']['windowCount'],0)
        self.assertEqual(result['coverage']['days'],20)
        with self.assertRaises(ValueError):
            validation.validate(shop.root,2,today=end)
