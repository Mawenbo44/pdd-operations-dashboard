"""Cross-check spend totals, complete product snapshots, and explicit scheduler modes."""
from contextlib import closing
import datetime as dt
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "work"))
import business_ledger as ledger
import daily_sync
import merchant_console as console
import morning_review
import ops_insights
import traffic


class DailyMode(unittest.TestCase):
    def test_restart_at_eleven_is_full_unless_explicitly_requested(self):
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 16, 11, 5, tzinfo=tz)
        with (patch.object(dt, 'datetime', Clock),
              patch.object(daily_sync.account_manager, 'listing', return_value=[dict(status='ready', id='a'*32)]),
              patch.object(daily_sync, 'post_review'), patch('market_reference.refresh') as market,
              patch.object(daily_sync, 'refresh', return_value='ok') as sync):
            for args in ([], ['--full']):
                self.assertEqual(daily_sync.main(args), 0)
                sync.assert_called_with('a'*32, False)
            market.assert_not_called()
            daily_sync.main(['--repair'])
            sync.assert_called_with('a'*32, True)
            market.assert_called_once()
        cfg=ROOT/'deploy'/'systemd'
        self.assertIn('Unit=pdd-operations-repair.service', (cfg/'pdd-operations-repair.timer').read_text())
        for key,mode in [('daily','--full'),('repair','--repair'),('review','--review')]:
            self.assertIn(mode, (cfg/f'pdd-operations-{key}.service').read_text())


class ProductTraffic(unittest.TestCase):
    def test_coherent_replacement_including_zero_and_incomplete(self):
        d=dt.date(2026, 12, 14)
        with tempfile.TemporaryDirectory() as p, closing(ledger.connect(Path(p))) as db:
            traffic.init(db)
            def save(uv,pv,n):
                traffic.save(db,1,'g',[dict(statDate=str(d),goodsUv=uv,goodsPv=pv,payOrdrGoodsQty=n)],d,d)
                return tuple(db.execute("select uv,pv,sold,stamp from traffic where mid=1 and gid='g'").fetchone())
            original=save(5,8,1)
            self.assertEqual(save(20,None,None), original)
            self.assertEqual(save(20,21,None), original)
            self.assertEqual(save(None,None,2), original)
            self.assertEqual(db.execute('select status from product_checks').fetchone()[0],'partial')
            self.assertEqual(save(0,0,0)[:3], (0,0,0))
            self.assertEqual(db.execute('select status from product_checks').fetchone()[0],'complete')

    def test_recheck_empty_goods_without_requerying_complete_goods(self):
        day=dt.date(2026,12,14)
        class Clock(dt.datetime):
            @classmethod
            def now(cls,tz=None):
                return cls(2026,12,15,6,45,tzinfo=tz)
        def shop(cdp,mid,first,last,**kwargs):
            return [dict(statDate=d,uv=1,pv=2) for d in ledger.dates(first,last)]
        calls=[]
        def response(cdp,shop,endpoint,payload,validate, *, mid):
            g=payload['goodsId']
            value=None if g==2 and 2 not in calls else 0
            calls.append(g)
            return dict(dayGoodsDetailList=[dict(statDate=str(day),goodsUv=value,goodsPv=value,payOrdrGoodsQty=value)])
        with (tempfile.TemporaryDirectory() as p, patch.object(dt,'datetime',Clock),
              patch('traffic._mall_rows',shop),patch('traffic.catalog',return_value=['1','2']),
              patch('traffic.peer_daily.save',return_value=0),patch('collect_details.resolve_mall_id'),
              patch('traffic.time.sleep'),patch('collect_details.post',response)):
            folder=Path(p)
            import sqlite3
            with closing(sqlite3.connect(folder/'pdd.db')) as db:
                db.execute("create table detail_coverage(mall_id,day,kind,status,row_count,updated_at)")
            with closing(ledger.connect(folder)) as db:
                db.execute("create table parts(mid,day)")
                for waiting in (True,False,False):
                    traffic.collect(folder,None,1,retry=True)
                    state=db.execute("select status from source_state where source='product_traffic'").fetchone()
                    self.assertEqual(state[0],'waiting' if waiting else 'ok')
                    self.assertEqual(morning_review.due(folder,1,day)[2],waiting)
            self.assertEqual(calls,[1,2,2])
            # A successful job marker is insufficient when the latest product
            # row was lost or damaged. Never redownload the intact product.
            for sql in ("delete from traffic where gid='1'",
                        "update traffic set sold=null where gid='1'",
                        "update traffic set stamp='2026-12-14T23:59:59+08:00' where gid='1'"):
                with self.subTest(sql=sql),closing(ledger.connect(folder)) as db:
                    with db:db.execute(sql)
                    self.assertTrue(morning_review.due(folder,1,day)[2])
                    calls.clear()
                    traffic.collect(folder,None,1,retry=True)
                    self.assertEqual(calls,[1])
                    self.assertFalse(morning_review.due(folder,1,day)[2])


class SharedAdProof(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Web checks require Node')
    def test_desk_and_trial_share_spend_and_pending_rules(self):
        source=(ROOT/'work'/'desk.js').read_text(encoding='utf8')
        fn=source[source.index('function fullRows('):source.index('async function tableFor(')]
        program="""
        const ok=Number.isFinite,between=()=>true,period=()=>[1];
        const sum=arr=>arr.length&&arr.every(ok)?arr.reduce((a,b)=>a+b,0):null;
        const ratio=(a,b)=>ok(a)&&ok(b)&&b>0?a/b:null;
        """+fn+"""
        const data=JSON.parse(require('fs').readFileSync(0,'utf8'));
        console.log(JSON.stringify(data.map(x=>fullRows(x.tables,'economics',[x.day]).rows[0])));
        """
        args=[]
        date='2026-12-14'
        for amount,account,expected in [(0,0,0),(100,None,None),(100,100,100),(100,99,None)]:
            row=[date,'o','g','sku','商品','件',1,1000,1000,0,1000,500,'已收货','已核',0,0,0,'已核',0,500]
            d=dict(day=date,adAccount=account,adReport=amount,adAssigned=amount,spend=amount,unassigned=0,
                   adStatus='金额相符' if account is not None else '待核',available={'ads':account is not None},
                   orders=1,income=1000)
            ads=[[date,'g','商品','全店托管' if not amount else '计划',amount or None,0,0,0,0,0,0]]
            tables=dict(items={'rows':[row]},returns={'rows':[]},catalog={'rows':[]},adproducts={'rows':ads})
            d['adByProduct']=console.product_spend(d,ads)
            facts=ops_insights._Facts({'days':[d]},tables,dt.date(2026,12,15))
            self.assertEqual(facts.spend[date]['g'] if date in facts.spend else None,expected)
            args.append(dict(tables=tables,day=d))
        output=subprocess.check_output(['node','-e',program],input=json.dumps(args).encode())
        self.assertEqual([(r[3],r[10],r[11]) for r in json.loads(output)],
                         [(0,500,'可核对'),(None,None,'推广消耗或归属待核'),
                          (100,400,'可核对'),(None,None,'推广消耗或归属待核')])
