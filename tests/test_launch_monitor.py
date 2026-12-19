"""Offline fake buyer picker and temporary databases. Never launch a browser or use account data."""
from contextlib import closing, nullcontext
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import business_ledger as ledger
import buyer_samples as buyer
import launch_monitor as monitor


class Button:
    def __init__(self,page,labels):
        self.page,self.labels=page,labels

    def count(self):
        return len(self.labels)

    def is_visible(self):
        return bool(self.labels)

    def is_enabled(self):
        return True

    def inner_text(self,**_):
        return self.labels[0]

    def click(self,**_):
        label=self.labels[0].splitlines()[0]
        self.page.clicked.append(label)
        if label=='选择规格':
            self.page.opened=True
        else:
            self.page.selected=label


class FakePage:
    options=['4斤装\n已拼1.2万+斤','2斤装','确认付款','确认订单','发起拼单','单独购买']

    def __init__(self,*,entry=True,login=False,change=False,quantity=1):
        self.entry,self.login,self.change,self.quantity=entry,login,change,quantity
        self.clicked=[]
        self.opened=False
        self.selected='4斤装'
        self.url=''

    def goto(self,url,**_):
        self.url=url
        return SimpleNamespace(status=200)

    def get_by_text(self,text,**_):
        return SimpleNamespace(first=Button(self,[text]),
                               all=lambda:[Button(self,['验证码'])] if self.login else [])

    def get_by_role(self,role,name,**_):
        assert role=='button'
        if isinstance(name,str):
            return Button(self,['选择规格'] if self.entry and name=='选择规格' else [])
        return Button(self,[v for v in self.options if name.fullmatch(v)])

    def evaluate(self,script):
        assert script==monitor.PANEL
        if not self.opened:
            return None
        amount='¥10.00' if self.selected=='4斤装' else '¥6.20'
        if self.change and len(self.clicked)>=4:
            amount='¥55'
        return dict(amount=amount,selected='白砂糖 '+self.selected,quantity=self.quantity,conditions='2件9折')

    def wait_for_timeout(self,_):pass
    def set_default_timeout(self,_):pass
    def close(self):pass


class Watch(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.key='a'*32
        self.path=self.root/'shops'/self.key
        self.path.mkdir(parents=True)
        self.creds=self.root/'creds'
        self.creds.mkdir()
        self.profile=self.root/'buyers'/self.key/'41'
        (self.profile/'Default').mkdir(parents=True)
        self.profile.chmod(0o700)
        (self.profile/'Default/Preferences').touch()
        for p in (patch.dict('os.environ',CREDENTIALS_DIRECTORY=str(self.creds)),
                  patch.object(monitor.accounts,'BASE',self.path.parent),
                  patch.object(monitor,'PROFILES',self.root/'buyers')):
            p.start()
            self.addCleanup(p.stop)
        self.cfg=dict(shopId=self.key,mallId='41',workspace='example',enabled=True,approved=True,
                      expiresAt=int(time.time())+1200,goodsIds=['4088'])

    def authorize(self,**change):
        (self.creds/'pdd-buyer-41.json').write_text(json.dumps(dict(self.cfg,**change)),encoding='utf8')

    def shop(self,own=False):
        with closing(sqlite3.connect(self.path.parent/'registry.db')) as db,db:
            db.execute("create table accounts(id,mall,workspace,status)")
            db.execute("insert into accounts values(?,'41','example','ready')",(self.key,))
        with closing(sqlite3.connect(self.path/'pdd.db')) as db,db:
            db.execute('create table detail_goods(mall_id,goods_id)')
            db.execute('create table p_sale(mid,goods_id)')
            if own:
                db.execute("insert into detail_goods values(41,'4088')")
        prev=str(dt.datetime.now(ledger.TZ).date()-dt.timedelta(days=1))
        original=dict(mid=41,goodsId='4088',title='白砂糖四斤或二斤',store='样例店',listPrice=550,
            checked=prev+'T05:00:00+08:00',variants=[
                dict(sku='白砂糖 '+sku,selected='白砂糖 '+sku,quantity=1,price=price,recheckedPrice=price,conditions='限量')
                for sku,price in [('4斤装',1250),('2斤装',550)]])
        with closing(ledger.connect(self.path)) as db:
            buyer.save(db,41,original)

    def collect(self,page):
        with patch.object(monitor,'_session',return_value=nullcontext(SimpleNamespace(new_page=lambda:page))):
            return monitor.collect(self.path,41)

    def test_no_profile_no_auth_or_misbound_config_no_effect(self):
        with patch.object(monitor,'_session',side_effect=AssertionError()):
            self.assertEqual(monitor.collect(self.path,41)['state'],'disabled')
            self.assertEqual(monitor.status(self.path,41)['state'],'disabled')
            for change in [dict(approved=False),dict(mallId='42'),dict(expiresAt=1),
                           dict(goodsIds=['https://example.test']),dict(shopId='..')]:
                self.authorize(**change)
                self.assertEqual(monitor.collect(self.path,41)['state'],'blocked')
            self.authorize()
            (self.profile/'Default/Preferences').unlink()
            self.assertEqual(monitor.collect(self.path,41)['state'],'blocked')
        self.assertEqual(list(self.path.iterdir()),[])

    def test_one_daily_run_without_search_price_carryover(self):
        self.shop()
        self.authorize()
        page=FakePage()
        report=self.collect(page)
        self.assertEqual((report['state'],report['count']),('ok',2))
        self.assertEqual(page.clicked,['选择规格','2斤装','4斤装','2斤装','4斤装'])
        rows=buyer.read(self.path,41)['rows']
        self.assertEqual(len(rows),4)
        self.assertIsNone(rows[0]['listPrice'])
        self.assertEqual(rows[0]['price'],620)
        self.assertEqual(rows[1]['salesText'],'已拼1.2万+斤')
        self.assertEqual(rows[2]['listPrice'],550)
        other=FakePage()
        self.assertEqual(self.collect(other)['state'],'ok')
        self.assertEqual(other.clicked,[])
        self.assertFalse(other.url)

    def test_expired_or_removed_grant_does_not_look_like_live_authorization(self):
        self.shop()
        self.authorize()
        self.assertEqual(self.collect(FakePage())['state'],'ok')
        with patch.object(monitor,'_session',side_effect=AssertionError()):
            active=monitor.status(self.path,41)
            self.assertEqual(active['authorization'],'active')
            self.assertIn('到期',active['message'])
            for change in (dict(expiresAt=1),dict(workspace='other'),dict(enabled=False)):
                self.authorize(**change)
                state=monitor.status(self.path,41)
                self.assertNotEqual(state['authorization'],'active')
                self.assertIn('已停止',state['message'])
                self.assertEqual((state['state'],state['checked']),('ok',active['checked']))

    def test_no_click_without_independent_entry(self):
        self.shop()
        self.authorize()
        page=FakePage(entry=False)
        self.assertEqual(self.collect(page)['state'],'skipped')
        self.assertEqual(page.clicked,[])
        self.assertEqual(len(buyer.read(self.path,41)['rows']),2)

    def test_no_login_no_click_no_retry(self):
        self.shop()
        self.authorize()
        page=FakePage(login=True)
        self.assertEqual(self.collect(page)['state'],'login')
        self.assertEqual(page.clicked,[])
        page.login=False
        self.assertEqual(self.collect(page)['state'],'login')
        self.assertEqual(page.clicked,[])

    def test_unstable_price_or_quantity_rejected(self):
        self.shop()
        batch=buyer.read(self.path,41)['rows']
        for page in [FakePage(change=True),FakePage(quantity=2)]:
            with self.assertRaises(monitor.Skip):
                monitor._observe(page,batch,41,lambda:None)
        page=FakePage()
        page.opened=True
        monitor._observe(page,batch,41,lambda:None)
        self.assertNotIn('选择规格',page.clicked)
        self.assertNotIn('发起拼单',page.clicked)
        self.assertNotIn('确认付款',page.clicked)

    def test_own_goods_and_unknown_goods_are_never_opened(self):
        self.shop(own=True)
        self.authorize(goodsIds=['4088','5521'])
        page=FakePage()
        self.assertEqual(self.collect(page)['state'],'missing')
        self.assertFalse(page.url)

    def test_wrong_workspace_or_unknown_product_url_rejected(self):
        self.shop()
        self.authorize(workspace='wrong')
        page=FakePage()
        self.assertEqual(self.collect(page)['state'],'blocked')
        self.assertFalse(page.url)
        for link in ['https://mms.pinduoduo.com/goods.html?goods_id=4088',buyer.URL+'4088&goods_id=400',
                     buyer.URL+'400','https://mobile.yangkeduo.com/login.html']:
            self.assertFalse(monitor._same_product(link,'4088'))
        with self.assertRaises(monitor.Skip):
            monitor._button(page,'4斤装立即下单')

    def test_revocation_stops_before_write(self):
        self.shop()
        self.authorize()
        page=FakePage()
        real=monitor._observe
        def revoke(*args):
            result=real(*args)
            self.authorize(approved=False)
            return result
        with patch.object(monitor,'_observe',side_effect=revoke):
            self.assertEqual(self.collect(page)['state'],'blocked')
        self.assertEqual(len(buyer.read(self.path,41)['rows']),2)
