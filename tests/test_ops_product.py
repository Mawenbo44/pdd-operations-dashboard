"""Only synthetic products and providers. Never contact a supplier or a model."""
import datetime as dt
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import ops_product as ops
import shop_assistant as assistant


def product(**changes):
    data=dict(name='白砂糖',category='食糖',brand='样例商标',origin='云南',materials='甘蔗',
              description='三层袋装',sku='5kg',units=2,cost=1200,shipping=360,pack=90,
              ad=100,risk=50,feeBps=100,targetBps=1500,price=4100,promo=100,stock=8,logistics='普通快递')
    return {**data,**changes}


class Pricing(unittest.TestCase):
    def test_units_and_merchant_discount_once(self):
        self.assertEqual(ops.build(product())['pricing'],
            dict(purchase=2400,total=3000,receipt=4000,fee=40,net=960,marginBps=2400,
                 breakEven=3131,target=3672,maxAd=459,maxPromo=528))
        self.assertEqual(ops.build(product(ad=460))['pricing']['marginBps'],1500)
        self.assertLess(ops.build(product(ad=460,promo=99))['pricing']['marginBps'],1500)
        self.assertIn('用足优惠时达标',str(ops.build(product(ad=460))['checks']))
        for promo in range(101):
            self.assertGreaterEqual(ops.build(product(ad=459,promo=promo))['pricing']['marginBps'],1500)
        self.assertLess(ops.build(product(ad=461))['pricing']['marginBps'],1500)
        self.assertGreaterEqual(ops.build(product(promo=528))['pricing']['marginBps'],1500)
        self.assertLess(ops.build(product(promo=529))['pricing']['marginBps'],1500)

    def test_target_is_first_feasible_price_after_rounding(self):
        # Independent fee and target reserve rounding can change the answer by a cent.
        for cost,rate,goal in [(3,10,20),(5,4999,5000),(11,60,1300),(370,150,2000),
                               (0,0,1500),(0,1,1),(1,0,9999),(0,0,0)]:
            proposal=ops._floor_price(cost,rate,goal)
            def holds(n,*,rate=rate,goal=goal,cost=cost):
                fee=(n*rate+9999)//10000
                return (n>0 or goal==0) and (n-fee-cost)*10000>=n*goal
            self.assertTrue(holds(proposal))
            self.assertFalse(any(holds(n) for n in range(proposal)))

    def test_discount_range_cannot_cross_an_isolated_bad_receipt(self):
        def quote(price,promo=0):
            return ops.build(product(cost=472,units=1,shipping=0,pack=0,ad=0,risk=0,feeBps=60,
                                     targetBps=500,price=price,promo=promo))
        for price,goal,limit in [(499,500,None),(500,500,0),(501,502,None),(502,502,0),(510,502,8)]:
            with self.subTest(price=price):
                stats=quote(price)['pricing']
                self.assertEqual((stats['target'],stats['maxPromo']),(goal,limit))
        bad=quote(502,1)
        self.assertIn('取整',str(bad['checks']))
        self.assertEqual(bad['pricing']['target'],503)
        self.assertEqual(quote(504,2)['pricing']['maxPromo'],2)
        self.assertEqual(quote(501,1)['pricing']['net'],25)
        self.assertIsNone(quote(501,1)['pricing']['maxPromo'])

    def test_caps_against_whole_fen_oracle_including_nearly_100_percent(self):
        for total,fee,goal in [(0,1,1),(0,0,0),(3,4970,5000),(472,60,500),(16,7600,950),
                               (1,4999,5000),(7,0,9998),(499,560,0),(5,9000,950)]:
            def ok(x,*,f=fee,g=goal,c=total):
                return x>0 and (x-c-(x*f+9999)//10000)*10000>=x*g
            first=max(1,ops._floor_price(total,fee,goal))
            for price in (first-1,first,first+1,first+10,first+378,first+10020):
                if price<0:continue
                expected=next((x+1 for x in range(price,first-1,-1) if not ok(x)),first)
                for promo in (0,1,9,1000):
                    target,cap=ops._offer_window(total,fee,goal,price,promo)
                    self.assertEqual(cap,price-expected if expected<=price else None)
                    self.assertTrue(all(ok(x) for x in range(target-promo,target+1)))
                    if cap is not None and promo<=cap:
                        self.assertEqual(target,price-cap+promo)
        # The scan depends only on the rounding interval, never on money size.
        self.assertEqual(ops._offer_window(472,60,500,ops.MAX_FEN,ops.MAX_FEN-502),
                         (ops.MAX_FEN,ops.MAX_FEN-502))

    def test_max_ad_respects_every_discount_and_never_requires_free_checkout(self):
        raw=product(cost=471,units=1,shipping=0,pack=0,ad=0,risk=0,feeBps=60,
                    targetBps=500,price=501,promo=1)
        self.assertEqual(ops.build(raw)['pricing']['maxAd'],0)
        for discount,rate in [(0,499),(1,500)]:
            self.assertEqual(ops.build(dict(raw,ad=1,promo=discount))['pricing']['marginBps'],rate)
        self.assertIsNone(ops.build(dict(raw,cost=472))['pricing']['maxAd'])
        free=ops.build(dict(raw,price=10,cost=0,feeBps=0,targetBps=0,promo=0))['pricing']
        self.assertEqual((free['target'],free['maxPromo']),(1,9))
        for base,fee,goal in [(0,0,0),(471,60,500),(1,4999,5000),(8,8000,300),(0,3800,0)]:
            for price in (1,17,499,500,501,504,10003,30003):
                for promo in (0,1,3,75,price):
                    if price<=promo:
                        limit=None
                    else:
                        limit=min(v-(v*fee+9999)//10000-(v*goal+9999)//10000-base
                                  for v in range(price-promo,price+1))
                        if limit<0:limit=None
                    self.assertEqual(ops._ad_limit(base,fee,goal,price,promo),limit)

    def test_null_and_zero_are_distinct(self):
        p=ops.build(dict(name='测试品'))['pricing']
        self.assertTrue(all(v is None for v in p.values()))
        p=ops.build(product(cost=None))['pricing']
        self.assertIsNone(p['net'])
        self.assertIsNone(p['target'])
        self.assertIsNone(p['maxAd'])
        self.assertEqual(p['fee'],40)
        p=ops.build(product(ad=None))['pricing']
        self.assertEqual(p['maxAd'],459)
        self.assertIsNone(p['net'])
        p=ops.build(product(price=100,promo=100,stock=1))
        self.assertIsNone(p['pricing']['marginBps'])
        self.assertEqual(p['pricing']['net'],-3000)
        self.assertIsNone(p['pricing']['maxAd'])
        self.assertIsNone(p['pricing']['maxPromo'])
        self.assertIn('库存不足',str(p['checks']))
        p=ops.build(product(feeBps=8500))
        self.assertIsNone(p['pricing']['target'])
        self.assertIn('100%',str(p['checks']))

    def test_rejects_invalid_numbers_and_fields(self):
        for change in (dict(cost=-1),dict(price='12.34'),dict(risk=0.1),dict(stock=False),
                       dict(targetBps=10001),dict(units=0),dict(promo=4101),dict(name=' '),
                       dict(sku='<script>'),dict(origin='a\u200bb'),dict(provider='other')):
            with self.subTest(change=change),self.assertRaises(ValueError):ops.build(product(**change))


class Drafts(unittest.TestCase):
    def setUp(self):
        self.key=self.start(patch.object(assistant,'configured_key',return_value='synthetic'))
        self.connect=self.start(patch.object(ops.http.client,'HTTPSConnection'))
        self.start(patch.object(assistant,'_calls',assistant.defaultdict(assistant.deque)))

    def start(self,ctx):
        self.addCleanup(ctx.stop)
        return ctx.start()

    def reply(self,plan,model='deepseek-flash',finish='stop'):
        resp=self.connect.return_value.getresponse.return_value
        resp.status=200
        msg=dict(content=json.dumps(plan),reasoning_content='隐藏字段')
        resp.read.return_value=json.dumps(dict(model=model,choices=[dict(finish_reason=finish,message=msg)])).encode()

    def test_local_alternatives_do_not_read_keys_or_contact_provider(self):
        item=product()
        draft=ops.build(item)
        self.assertEqual(draft['input'],item)
        self.assertEqual(draft['generator'],'local')
        self.assertEqual(draft['titles'][0],draft['title'])
        self.assertGreaterEqual(len(set(draft['titles'])),3)
        for title in draft['titles']:self.assertIn(item['name'],title)
        self.assertEqual(ops.build({'name':'实物样品'},ai=True)['generator'],'local')
        with self.assertRaises(ValueError):ops.build(item,ai='false')
        self.key.assert_not_called()
        self.connect.assert_not_called()

    def test_excludes_unproved_promises_and_contacts(self):
        for text in ('全 网 最 低 价','百分百有机','国家级认证','保证包邮','添加微信领取赠品','降糖治疗'):
            with self.assertRaises(ValueError):ops.build(product(name=text))
            draft=ops.build(product(description=text,origin='联系测试人员'))
            self.assertNotIn(text,str([draft[k] for k in ('titles','bullets','description')]))
            self.assertNotIn('联系测试人员',draft['description'])
            self.assertIn('暂不采用',str(draft['checks']))

    def test_draft_model_shares_workspace_quota_with_questions(self):
        for _ in range(10):
            self.assertTrue(assistant.permit('shop-team'))
            assistant._slots.release()
        blocked=ops.build(product(),ai=True,workspace='shop-team')
        self.assertEqual(blocked['generator'],'local')
        self.connect.assert_not_called()
        self.reply(dict(titles=[['name','sku']],bullets=['origin']))
        other=ops.build(product(),ai=True,workspace='other-team')
        self.assertEqual(other['generator'],'deepseek')
        self.assertEqual(len(assistant._calls['other-team']),1)
        self.connect.assert_called_once()

    def test_ai_only_selects_layout_and_never_receives_sensitive_fields(self):
        self.reply(dict(titles=[['name','origin'],['sku','name']],bullets=['origin','brand']),
                   model='deepseek-flash-2026-11-01')
        data=product()
        result=ops.build(data,ai=True)
        self.assertEqual(result['generator'],'deepseek')
        self.assertEqual(result['title'],'白砂糖 云南')
        self.assertEqual(result['bullets'][0],'产地　云南')
        self.assertEqual(result['model'],'deepseek-flash-2026-11-01')
        self.assertNotIn('隐藏字段',str(result))
        self.assertEqual(result['pricing'],ops.build(data)['pricing'])
        body=json.loads(self.connect.return_value.request.call_args.args[2])
        prompt=body['messages'][1]['content']
        for key in ops.TEXT:self.assertNotIn(data[key],prompt)
        self.assertNotRegex(prompt,'1200|4100|synthetic|price|stock|cost|feeBps|logistics.*普通')

    def test_bad_model_or_free_text_never_enters_product_copy(self):
        ok=dict(titles=[['name']],bullets=['origin'])
        for plan,model,finish in [(ok,'wrong','stop'),(ok,'deepseek-flash','length'),
            (dict(ok,titles=[['name','全网最低价']]),'deepseek-flash','stop'),
            (dict(ok,bullets=['全网最低价']),'deepseek-flash','stop'),
            (dict(ok,price=999),'deepseek-flash','stop')]:
            self.reply(plan,model,finish)
            result=ops.build(product(),ai=True)
            self.assertEqual(result['generator'],'local')
            self.assertNotIn('全网最低价',str(result))
            self.assertIsNone(result['model'])
        self.key.return_value=''
        self.connect.reset_mock()
        self.assertEqual(ops.build(product(),ai=True)['generator'],'local')
        self.connect.assert_not_called()


def offer(id,**kw):
    today=dt.datetime.now(ops.TZ).date()
    value=dict(id=id,supplier='供应方'+id,product='糖',sku='5kg',cost=99,moq=1,shipping=10,lead=3,
               source='纸质报价单',valid=str(today),verified=True)
    return dict(value,**kw)


class Offers(unittest.TestCase):
    def test_landed_outlay_before_unit_cost_and_group_isolation(self):
        rows=ops.compare([offer('a',cost=80,moq=30),offer('b',cost=95),offer('c',sku='2kg'),
                          offer('d',product='面粉')],9)
        by_id={r['id']:r for r in rows}
        self.assertEqual([by_id[k]['rank'] for k in 'abcd'],[2,1,1,1])
        row=by_id['a']
        self.assertEqual((row['qty'],row['orderQty'],row['excess']),(9,30,21))
        self.assertEqual((row['landed'],row['unitCost'],row['demandCost']),(2410,81,268))
        self.assertIn('多购 21 件',str(row['checks']))
        self.assertTrue(row['eligible'])

    def test_expired_unknown_and_unverified_remain_unranked(self):
        rows=ops.compare([offer('a',valid='2000-01-01'),offer('b',verified=False),offer('c',valid=''),
                          offer('d',cost=0,shipping=0),offer('e',source=''),offer('f',shipping=None),
                          offer('g',moq=None),offer('h',sku='')],1)
        q={r['id']:r for r in rows}
        self.assertEqual([q[k]['state'] for k in 'abcd'],['已过期','待核实','缺有效期','可比较'])
        self.assertIsNone(q['c']['expired'])
        self.assertEqual(q['d']['landed'],0)
        self.assertIsNone(q['f']['landed'])
        self.assertIsNone(q['g']['unitCost'])
        self.assertEqual([r['id'] for r in rows if r['rank']],['d'])
        self.assertEqual(ops.compare([],1),[])

    def test_invalid_offers_never_silently_converted(self):
        for change in (dict(valid='2026-02-29'),dict(valid='20261201'),dict(verified='false'),
                       dict(lead=-1),dict(cost=False),dict(moq=0),dict(id=4),dict(source='<b>')):
            with self.assertRaises(ValueError):ops.compare([dict(offer('a'),**change)],1)
        with self.assertRaises(ValueError):ops.compare([offer('a'),offer('a')],2)
        with self.assertRaises(ValueError):ops.compare([offer('a')],True)
