from pathlib import Path
import datetime as dt
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
import archived_orders as historical

class ArchivedOrders(unittest.TestCase):
    def setUp(self):
        self.first=dt.date(2026,9,15)
        self.sample={'订单号':'A1\t','商品id':'58','样式ID':'880','商品规格':'小号',
                     '商品数量(件)':'2\t','订单成交时间':'2026-09-12 11:21:23'}
        self.wanted={'A1':[('小号',2),('小号',1)]}

    def test_exact_order_and_all_specs_required(self):
        self.assertEqual(historical.select([self.sample],self.wanted,self.first),
                         {'A1':('2026-09-12','58','880','小号',2)})
        for k,v in [('样式ID',''),('订单号','A2'),('商品数量(件)','1'),('商品规格','中号'),('订单成交时间','2026-10-03')]:
            self.assertEqual(historical.select([{**self.sample,k:v}],self.wanted,self.first),{})
        self.assertEqual(historical.select([self.sample,self.sample],self.wanted,self.first),{})

    def test_verify_every_archived_row_before_linking_or_recording_digest(self):
        import csv
        from contextlib import closing
        import tempfile
        import merchant_exports
        start,end=dt.date(2026,9,12),dt.date(2026,9,13)
        valid={**self.sample,'mallId':'5','订单状态':'已发货','商品':'合成样本','商家实收金额(元)':'12'}
        with tempfile.TemporaryDirectory() as directory,closing(historical.connect(directory)) as db:
            historical.init(db)
            merchant_exports.init(db)
            path=Path(directory)/'archive.csv'
            def save(rows):
                with path.open('w',encoding='utf-8',newline='') as stream:
                    writer=csv.DictWriter(stream,fieldnames=list(valid))
                    writer.writeheader()
                    writer.writerows(rows)
                return historical.save(db,5,path,self.wanted,self.first,start,end)
            for bad in [dict(valid,mallId='6'),dict(valid,订单成交时间='2026-09-11 23:59:59'),
                        dict(valid,订单成交时间='2026-09-13T16:00:00+00:00')]:
                for rows in ([bad],[valid,dict(bad,订单号='other')]):
                    with self.assertRaises(ValueError):
                        save(rows)
                    for table in ('archive_lines','verified_files'):
                        self.assertFalse(db.execute(f'select 1 from {table}').fetchone())
            for _ in range(2):
                self.assertEqual(save([valid]),1)
            self.assertEqual(db.execute('select count(*) from verified_files').fetchone()[0],1)
            self.assertEqual([tuple(r) for r in db.execute('select mid,day,sku from archive_lines')],
                             [(5,str(start),'880')])
            def lines():
                return historical.prior_receipts.specifications(db,5,str(self.first))
            self.assertEqual(list(lines()),['A1'])
            for sql in ("delete from verified_files","update verified_files set mid=6",
                        "update verified_files set checked='bad'","update verified_files set n=0",
                        "update verified_files set lo='2026-09-13'","update archive_lines set qty=0"):
                with self.subTest(sql=sql):
                    db.execute(sql)
                    try:self.assertFalse(lines())
                    finally:db.rollback()
            with db:
                db.execute("update archive_lines set checked='2026-09-18T05:00:00+08:00'")
                db.execute("delete from verified_files")
            self.assertFalse(lines())
            self.assertEqual(save([valid]),1)
            self.assertEqual(list(lines()),['A1'])

    def test_history_respects_later_provider_and_shop_cooldowns(self):
        now=dt.datetime(2026,11,8,8,3,tzinfo=historical.TZ)
        stamp=now-dt.timedelta(minutes=5,seconds=1)
        latest=now-dt.timedelta(minutes=3)
        for local,platform,expected in (
                (stamp.isoformat(),[],stamp),(None,[str(latest)[:16]],latest),
                (stamp.isoformat(),[str(latest)[:16]],latest),
                (latest.isoformat(),[str(stamp)[:16]],latest)):
            with self.assertRaises(historical.ExportCooling) as wait:
                historical.check_interval(local,platform,now)
            self.assertEqual(wait.exception.until,expected+historical.ORDER_EXPORT_INTERVAL)
            historical.check_interval(local,platform,wait.exception.until)

    def test_cash_receipt_import_is_minimal_idempotent_and_shop_scoped(self):
        from contextlib import closing
        from tempfile import TemporaryDirectory
        import csv
        import merchant_exports,order_evidence,prior_receipts,business_ledger
        first=self.first
        sale={**self.sample,'商品':'测试','订单状态':'已收货','mallId':'5',
              '用户实付金额(元)':'11.21','平台优惠折扣(元)':'0.79','商家实收金额(元)':'12.00'}
        with TemporaryDirectory() as folder,closing(historical.connect(folder)) as db:
            for module in (historical,merchant_exports,order_evidence,historical):module.init(db)
            db.executescript("attach database ':memory:' as mainshop;create table mainshop.p_sale(mid,sn)")
            db.execute("insert into bills values(5,'cash',?,'A1',1121,'交易收入','交易收入','','')",(str(first),))
            path=Path(folder)/'sample.csv'
            def ingest(rows):
                with path.open('w',encoding='utf-8',newline='') as stream:
                    writer=csv.DictWriter(stream,fieldnames=list(sale))
                    writer.writeheader()
                    writer.writerows(rows)
                return historical.save(db,5,path,{},first,first-dt.timedelta(days=5),first,credits={'A1'})
            self.assertFalse(prior_receipts.needed(db,5,first))
            with db:business_ledger.record(db,5,'bills',{str(first):1})
            self.assertFalse(prior_receipts.needed(db,5,first))
            with db:business_ledger.record(db,5,'orders',{str(first):0})
            self.assertEqual(prior_receipts.needed(db,5,first),{'A1'})
            for invalid in ([sale,sale],[dict(sale,**{'平台优惠折扣(元)':'0.78'})],
                            [dict(sale,订单成交时间=str(first)+' 00:02:00')]):
                self.assertFalse(ingest(invalid))
                self.assertFalse(prior_receipts.originals(db,5,str(first)))
            with self.assertRaises(ValueError):ingest([sale,dict(sale,订单号='B',mallId='6')])
            for _ in range(2):ingest([sale,dict(sale,订单号='unrelated')])
            self.assertFalse(prior_receipts.needed(db,5,first))
            self.assertEqual(db.execute("select count(*) from verified_files").fetchone()[0],1)
            self.assertEqual(db.execute("select count(*) from parts").fetchone()[0],0)
            self.assertEqual(db.execute("select sum(n) from source_days where source='orders'").fetchone()[0],0)
            self.assertFalse(prior_receipts.originals(db,6,str(first)))
            def read(conflicts=()):
                return prior_receipts.sources(db,5,str(first),{},{'A1'},conflicts)
            self.assertFalse(read({'A1'}))
            self.assertEqual(list(read()),['A1'])
            record=read()['A1']
            self.assertEqual((record['paid'],record['platform'],record['received']),(1121,79,1200))
            entries=[(str(first),'订单回款',1121,'cash',''),
                     (str(first),'优惠券补贴',79,'coupon','交易收入-优惠券结算')]
            def valid(rows,ids=None):
                return prior_receipts.matching(record,rows,str(first),{str(first)},ids or {'cash':1,'coupon':1})
            self.assertTrue(valid(entries))
            self.assertFalse(valid(entries[:1]))
            self.assertFalse(valid(entries,{'cash':2,'coupon':1}))
            self.assertFalse(valid([('2026-09-14',*entries[0][1:]),entries[1]]))
            self.assertFalse(valid([(d,k,n+delta,i,t) for (d,k,n,i,t),delta in zip(entries,(1,-1))]))
            with self.assertRaises(ValueError):
                ingest([dict(sale,**{'用户实付金额(元)':'11.22','平台优惠折扣(元)':'0.78'})])
            self.assertEqual(db.execute("select count(*) from verified_files").fetchone()[0],1)
            with db:db.execute("insert into mainshop.p_sale values(5,'A1')")
            self.assertFalse(read())
            with db:db.execute("delete from verified_files")
            self.assertEqual(prior_receipts.needed(db,5,first),{'A1'})
            # A later import must be able to restore provenance without editing an amount.
            with db:
                db.execute("delete from mainshop.p_sale")
                db.execute("update archive_receipts set checked='2026-09-18T05:00:00+08:00'")
            ingest([sale,dict(sale,订单号='unrelated')])
            self.assertEqual(list(read()),['A1'])
            self.assertEqual(read()['A1']['received'],1200)
            self.assertFalse(prior_receipts.needed(db,5,first))
            for sql in ("update verified_files set checked=''", "update verified_files set hi='bad'",
                        "update verified_files set n=0","update verified_files set kind='archive_sku'",
                        "alter table mainshop.p_sale rename column sn to legacy"):
                with self.subTest(sql=sql):
                    db.execute("savepoint damaged")
                    db.execute(sql)
                    try:self.assertFalse(read())
                    finally:
                        db.execute("rollback to damaged")
                        db.execute("release damaged")

    def test_earlier_report_only(self):
        full='拼单成功时间 2026-06-16 03:14 到 2026-09-14 03:14 订单状态 全部 售后状态 全部 商品ID 全部 订单编号 全部'
        self.assertTrue(historical.range_of(full,self.first))
        self.assertIsNone(historical.range_of(full.replace('商品ID 全部','商品ID 123'),self.first))
        for bad in (full+'未发货',full+' 订单编号 123',full+'\n'+full,
                    full.replace('06-16 03:14','06-16 28:14')):
            self.assertIsNone(historical.range_of(bad,self.first))
        self.assertIsNone(historical.range_of(full.replace('2026-09-14','2026-12-14'),self.first))
