"""Offline checks for the dashboard, built from synthetic, shop-scoped SQLite data."""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

WORK = Path(__file__).resolve().parents[1] / "work"
sys.path.insert(0, str(WORK))

import dashboard_details as dashboard
import detail_store
import profit_store


DAY = "2025-02-03"


class DashboardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        db = self.folder / "pdd.db"
        for mocked in (patch.object(dashboard.CM, "load_shops", return_value=[]),
                       patch.object(detail_store, "DB", db), patch.object(profit_store, "DB", db)):
            mocked.start()
            self.addCleanup(mocked.stop)
        profit_store.connect().close()
        self.c = detail_store.connect()
        self.addCleanup(self.c.close)

    def capture(self, mid, sn):
        detail_store.save_rows(self.c, 'orders', mid, [
            dict(order_sn=sn, order_time=DAY+" 10:00:00", paid_yuan=19, refund_yuan=1)
        ], 'CSV import', 'orders', status='imported')

    def sale(self, mid, sn, cents=1234):
        self.c.execute("""INSERT INTO p_sale(mid,line,sn,day,income,qty,sku)
                          VALUES (?,?,?,?,?,1,'sku')""", (mid, sn, sn, DAY, cents))

    def reports(self, mid):
        self.c.executemany("INSERT INTO p_loaded VALUES (?,?,?,?,1)",
                           [(mid, kind, DAY, DAY) for kind in ('orders', 'refunds')])

    def daily(self, mid, orders=1, refunded=0):
        detail_store.save_daily(self.c, mid, [dict(stateDate=DAY, payOrdrAmt=12.34,
                                                  payOrdrCnt=orders, sucRfOrdrAmt1d=refunded, sucRfOrdrCnt1d=int(refunded>0))])

    def test_empty_official_table_preserves_captured_orders(self):
        self.capture(11, '00001')
        row, = dashboard.payload(self.c)['orders']
        self.assertEqual((row['order_sn'], row['origin'], row['paid_yuan']), ('00001', '文件导入', 19))

    def test_official_priority_is_scoped_by_shop_and_order(self):
        self.capture(11, 'same')
        self.capture(11, 'other')
        self.capture(22, 'same')
        self.sale(11, 'same')
        self.sale(11, 'no-income', None)
        result = dashboard.payload(self.c)
        orders = {(r['mall_id'], r['order_sn']): r for r in result['orders']}
        self.assertEqual(len(orders), 4)
        self.assertEqual(orders[11, 'same']['paid_yuan'], 12.34)
        self.assertEqual(orders[11, 'same']['refund_yuan'], 1)
        self.assertEqual(orders[11, 'same']['order_time'], DAY)
        self.assertEqual(orders[22, 'same']['paid_yuan'], 19)
        self.assertIsNone(orders[11, 'no-income']['paid_yuan'])

    def test_old_import_does_not_mask_a_new_failure(self):
        self.reports(11)
        detail_store.record_failure(self.c, 11, 'orders', '采集超时')
        row, = dashboard.payload(self.c)['runs']
        self.assertEqual((row['status'], row['message']), ('failed', '采集超时'))

    def test_day_checks_distinguish_missing_stale_and_verified_zero(self):
        self.daily(11)
        self.daily(22, orders=0)
        self.reports(11)
        self.sale(11, 'a')
        detail_store.save_promotion_day(self.c, 11, dt.date.fromisoformat(DAY), [], 'test')
        rows = {r['mall_id']: r for r in dashboard.payload(self.c)['checks']}
        self.assertTrue(all(rows[11][k]['ok'] for k in ('daily', 'promotion', 'orders', 'refunds')))
        self.assertFalse(rows[22]['promotion']['ok'])
        self.assertFalse(rows[22]['orders']['ok'])
        self.assertFalse(rows[22]['refunds']['ok'])
        self.c.execute("UPDATE detail_coverage SET row_count=1 WHERE kind='promotion'")
        self.daily(11, orders=2, refunded=0.01)
        row = dashboard.payload(self.c)['checks'][0]
        self.assertFalse(row['orders']['ok'])
        self.assertFalse(row['refunds']['ok'])
        self.assertFalse(row['promotion']['ok'])
        self.daily(11, orders=None)
        self.assertFalse(dashboard.payload(self.c)['checks'][0]['daily']['ok'])

    def test_quick_preview_includes_each_shop_and_excludes_unknown_shops(self):
        self.daily(11)
        self.daily(22)
        self.c.execute("CREATE TABLE quick_order(mid, ordered, sn, goods, spec, qty, status)")
        self.c.executemany("INSERT INTO quick_order(mid, sn) VALUES (?,?)",
                           [(11, 'a'), (22, 'b'), (33, 'c')])
        self.assertEqual({r['mall_id'] for r in dashboard.payload(self.c)['quick']}, {11, 22})

    def test_midday_collection_is_not_a_closed_day(self):
        self.daily(11)
        self.c.execute("UPDATE detail_coverage SET updated_at=?", (DAY+"T15:59:00+00:00",))
        row, = dashboard.payload(self.c)['checks']
        self.assertEqual(row['daily'], dict(ok=False, label='待日终补采'))
        for when in ("T16:00:00+00:00","T18:59:59+00:00"):
            self.c.execute("UPDATE detail_coverage SET updated_at=?", (DAY+when,))
            row, = dashboard.payload(self.c)['checks']
            self.assertFalse(row['daily']['ok'])
        self.c.execute("UPDATE detail_coverage SET updated_at=?", (DAY+"T19:00:00+00:00",))
        row, = dashboard.payload(self.c)['checks']
        self.assertTrue(row['daily']['ok'])

    def test_online_cache_adds_preview_and_missing_orders_without_overwriting_settled_values(self):
        self.daily(11)
        self.sale(11, "official", 400)
        cache = dict(mid=11, refunds={}, quick=[dict(sn="recent", ordered=DAY, goods="品名")],
                     sales={"official": [DAY, 500, "1", "A", 2], "recent": [DAY, 600, "2", "B", 3]})
        (self.folder / 'incremental-v1.json').write_text(json.dumps(cache), encoding='utf-8')
        with patch.dict(os.environ, PDD_ACCOUNT_DIR=str(self.folder)):
            result = dashboard.payload(self.c)
        self.assertEqual(result['quick'][0]['mall_id'], 11)
        rows = {r['order_sn']: r for r in result['orders']}
        self.assertEqual(rows['official']['paid_yuan'], 4)
        self.assertEqual(rows['recent']['goods_name'], "品名")
        self.assertEqual(rows['recent']['paid_yuan'], 6)
        self.assertEqual(rows['recent']['origin'], '增量预估')
        self.assertFalse(result['checks'][0]['orders']['ok'])

    def test_refund_checks_merge_incremental_close_date_without_double_counting(self):
        self.daily(11, refunded=1.23)
        self.reports(11)
        self.c.execute("INSERT INTO p_ref VALUES (11,'case','a','退款成功',NULL,123,'退货退款')")
        cache = dict(mid=11, refunds={'case':[DAY, DAY, 'a', 123, '退款成功']})
        path = self.folder / 'incremental-v1.json'
        path.write_text(json.dumps(cache), encoding='utf-8')
        with patch.dict(os.environ, PDD_ACCOUNT_DIR=str(self.folder)):
            self.assertTrue(dashboard.payload(self.c)['checks'][0]['refunds']['ok'])
            self.c.execute("UPDATE p_ref SET day=?", (DAY,))
            self.assertTrue(dashboard.payload(self.c)['checks'][0]['refunds']['ok'])
            self.c.execute("UPDATE p_ref SET cents=124")
            self.assertFalse(dashboard.payload(self.c)['checks'][0]['refunds']['ok'])

    def test_report_preserves_last_file_on_publish_failure(self):
        self.daily(11)
        dest = self.folder / 'dashboard.html'
        dest.write_text('previous', encoding='utf-8')
        with patch.dict(os.environ, PDD_ACCOUNT_DIR=str(self.folder)), \
             patch.object(dashboard.os, 'replace', side_effect=OSError('disk error')):
            with self.assertRaises(OSError):
                dashboard.main()
        self.assertEqual(dest.read_text(encoding='utf-8'), 'previous')

    @unittest.skipUnless(shutil.which("node"), "JavaScript coverage checks require Node")
    def test_csv_preserves_identifiers_and_refund_debits_have_expense_direction(self):
        page=(WORK/'dashboard_details.html').read_text(encoding='utf-8')
        desk=(WORK/'desk.js').read_text(encoding='utf-8')
        safe=page[page.index('const safe=v=>'):page.index('const lines=[cols[tab]')]
        metrics=desk[desk.index('const measures='):desk.index('function trendPanel(')]
        js=r"""
const assert=require('node:assert/strict');
const palette=['a'],state={page:'returns',hi:'2026-03-04'},today=()=>'2026-03-05',
      ok=Number.isInteger,esc=String,fmt=String,icon=String;
""" + safe+metrics+r"""
for(const s of [' =1','\t+SUM(1)','\r\n-2*3','  @a','1234567890123456789'])
  assert.equal(safe(s),'"\''+s+'"');
assert.equal(safe('-3.52'),'"-3.52"');
assert.equal(safe('a"b'),'"a""b"');
const compare=(k,v)=>metrics([k],{[k]:v},{[k]:100});
assert.match(compare('debited',150),/class="loss"/);
assert.match(compare('debited',50),/class="good"/);
assert.match(compare('gmv',150),/class="good"/);
"""
        result=subprocess.run(['node'],text=True,input=js,capture_output=True)
        self.assertEqual(result.returncode,0,result.stderr)

    @unittest.skipUnless(shutil.which("node"), "JavaScript coverage checks require Node")
    def test_live_refunds_mixed_coverage_and_date_gaps(self):
        self.daily(11)
        page = (WORK / 'dashboard_details.html').read_text(encoding='utf-8')
        source = page.split('<script>')[1].split('</script>')[0]
        script = """
const assert = require('node:assert/strict');
const fields = {};
const document = { getElementById(id) {
  if (!fields[id]) fields[id]={value:'',classList:{toggle(){}}};
  return fields[id];
}};
fields.data={textContent:JSON.stringify(__PAYLOAD__)};
""".replace('__PAYLOAD__', json.dumps(dashboard.payload(self.c))) + source.split("function reset()")[0] + """
const day = beijingToday();
latestSnapshot = {day,time:'09:00',income:7123,orders:3,refund:451};
assert.equal(todayCards(DATA.shops)[2][1],'4.51');
latestSnapshot.refund = null;
assert.equal(todayCards(DATA.shops)[2][1],'—');
$('start').value = '2025-02-01';
$('end').value = '2025-02-04';
const checks = checkRange(DATA.shops);
assert.deepEqual(checks.map(r=>r.days),[1,1,2]);
function renderQuick(){}
summary();
assert.ok($('check-table').innerHTML.includes('2025-02-01 至 2025-02-02'));
assert.ok(!$('kpis').innerHTML.includes('12.34'));
$('start').value = $('end').value = '2025-02-03';
summary();
assert.ok($('kpis').innerHTML.includes('12.34'));
const official={income:2000,cost:1000,refund:100,spend:200,fee:50,other:0,profit:650,gaps:[]};
const estimate={...official,estimated:true,orders:2,matched:1,other:50,profit:600,unpriced:[]};
const first='2025-02-03',second='2025-02-04';
const db={sales:[],catalog:[],costs:[],daily:[],incremental:{days:{[first]:estimate}},selected:{[first]:official,[second]:estimate}};
const manual={...db,selected:{[first]:{...official,other:null,fee_source:'manual'}}};
assert.equal(ledgerRange(manual,first,first).profit,650);
assert.equal(ledgerRange(manual,first,first).manualDays,1);
const range=ledgerRange(db,first,second);
assert.equal(range.profit,1250);
assert.equal(range.incrementDays,1);
assert.equal(range.known.get('其他经营扣款').sum,50);
assert.equal(range.matched,1);
const settlementOnly={...official,income:0,orders:0,cost:0,refund:0,spend:967,fee:122,cash:20460,profit:-1089,estimated:true};
const picked=ledgerRange({...db,selected:{[first]:settlementOnly},daily:[{day:first,payload:JSON.stringify({payOrdrAmt:0,payOrdrCnt:0})}]},first,first);
assert.equal(picked.profit,-1089);
assert.equal(picked.known.get('商家实收').sum,0);
assert.equal(picked.known.get('日报支付金额').sum,0);
assert.equal(picked.known.has('货款入账（含券）'),false);
const pendingReport=ledgerRange({...db,selected:{[first]:{...official,orders:4,income:20436,profit:null,gaps:['交易日报待补采']}}},first,first);
assert.equal(pendingReport.known.get('已采订单数').sum,4);
assert.equal(pendingReport.known.get('商家实收').sum,20436);
assert.equal(pendingReport.known.has('日报支付金额'),false);
assert.equal(ledgerRange(db,first,'2025-02-05').profit,null);
db.selected[second]={...estimate,profit:null,cost:null,gaps:['缺成本'],unpriced:['SKU2']};
const pending=ledgerRange(db,first,second);
assert.equal(pending.profit,null);
assert.equal(pending.known.get('商品成本').days,1);
assert.equal(pending.unpriced.get('SKU2'),second);
db.selected[first]={...official,gaps:['退款金额不符']};
assert.equal(ledgerRange(db,first,first).profit,null);
assert.equal(ledgerRange({...db,selected:{}},first,first).profit,null);
"""
        result = subprocess.run(['node', '-'], input=script, encoding='utf-8',
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
