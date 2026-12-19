"""Exercise the real reconciliation filters and drill-down using only synthetic shops."""
from pathlib import Path
import shutil
import subprocess
import unittest


class ReconciliationUI(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for Web checks")
    def test_scope_window_legacy_and_evidence(self):
        source = (Path(__file__).resolve().parents[1] / 'work' / 'desk.js').read_text(encoding='utf8')
        program = """
const assert=require('node:assert/strict');
const dom={},location={search:'?page=health&tab=reconciliation',hash:''};
const history={replaceState:(_data,_title,url)=>location.search=url.split('?')[1]};
const document={getElementById(id){
 if(!dom[id])dom[id]={id,value:'',innerHTML:'',setAttribute(k,v){this[k]=v},querySelector(){return this}};
 return dom[id]
}};
let shown,link,content;
function renderTable(fields,rows,open,q){shown={fields,rows,open,q}}
function dialog(title,html){content=html}
function go(...args){link=args}
"""
        for start,end in [('function reportBatch(', 'async function readShop('),
                          ('const $=', 'function toast('), ('function selection(', 'function revealReport('),
                          ('const moneyName=', 'function purposeForm('),
                          ('const reconciliationFields=', 'function focusTab(')]:
            program += source[source.index(start):source.index(end)]
        program += """
const a={id:'a',label:'可读取'},b={id:'b',label:'旧版'},c={id:'c',label:'同组二店'};
state.shops=[a,b,c];
params();
assert.equal(period().length,90);
assert.equal(state.hi,today());
const report=rows=>({reconciliation:{fields:reconciliationFields,rows}});
const row=(day,kind,status)=>[day,kind,status,'<付款依据>','0 元','核对<平台>'];
byShop.set('a',report([row(shift(today(),-90),'售后成本','待核'),row(state.lo,'退款','待核'),
                      row(state.hi,'退款','已解释'),row(state.hi,'新增类型','缺资料')]));
byShop.set('b',{});
byShop.set('c',report([row(state.hi,'支付','待结算')]));
showReconciliation();
assert.equal(shown.rows.length,4);
assert.equal(shown.fields.length,7);
assert.ok(shown.fields.every(x=>x.kind==='text'));
assert.ok($('results').innerHTML.includes('已读取 2/3 家店铺'));
assert.ok($('results').innerHTML.includes('新增类型'));
assert.equal(shown.rows[0].cells[1],state.hi);
assert.equal(shown.rows.at(-1).cells[1],state.lo);
$('rc-category').value='退款';$('rc-category').onchange();
assert.equal(shown.rows.length,2);
$('query').value='依据';$('rc-status-1').onclick();
assert.equal(shown.q,'依据');
assert.equal(shown.rows.length,1);
assert.equal(shown.rows[0].cells[5],'0 元');
assert.equal(new URLSearchParams(location.search).get('status'),'待核');
assert.equal(new URLSearchParams(location.search).get('category'),'退款');
shown.open(shown.rows[0]);
assert.ok(content.includes('&lt;付款依据&gt;')&&content.includes('核对&lt;平台&gt;'));
$('rc-open-0').onclick();
assert.deepEqual(link,['returns','exceptions',{ids:['a'],lo:state.lo,hi:state.lo}]);
location.search='?page=health&tab=reconciliation&shop=c&status=待结算&from='+today()+'&to='+today();
params();showReconciliation();
assert.deepEqual(shown.rows.map(x=>x.shop),['c']);
assert.equal(state.category,'');
assert.equal(state.status,'待结算');
assert.equal(href('profit','profits').includes('status='),false);
byShop.set('c',report([['wrong']]));
showReconciliation();
assert.ok($('results').innerHTML.includes('暂不可用'));
assert.ok(!$('results').innerHTML.includes('<table>'));
location.search='?page=health&tab=reconciliation&shop=other';
params();assert.equal(state.noAccess,true);
"""
        result = subprocess.run(['node','-'],input=program,encoding='utf8',
                                capture_output=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
