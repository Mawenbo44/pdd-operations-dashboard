'use strict';
const $=id=>document.getElementById(id), esc=v=>String(v??'').replace(/[&<>"']/g,k=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[k]));
const paths={
 home:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
 chart:'M3 3v17h18M7 16V9M12 16V5M17 16v-5',
 store:'M4 11v10h16V11M3 10l2-7h14l2 7a3 3 0 01-6 0 3 3 0 01-6 0 3 3 0 01-6 0M9 21v-6h6v6',
 file:'M5 3h14v18l-3-2-4 2-4-2-3 2zM9 8h6M9 12h6',
 box:'M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10M8 4l9 5',
 ad:'M3 10v5h5l11 4V5L8 10zM8 10v5l2 6H7l-2-6M22 10v4',
 flow:'M2 12h5l3-8 4 16 3-8h5',
 back:'M9 5l-6 6 6 6M4 11h10a6 6 0 010 12',
 wallet:'M20 7H5a2 2 0 010-4h13v4M3 5v14a2 2 0 002 2h15V7M21 12h-6v4h6z',
 money:'M4 6V4h16v16H4zM9 8l3 4 3-4M9 12h6m-6 3h6m-3-3v5',
 sync:'M20 11a8 8 0 00-14-4L3 10M3 4v6h6M4 13a8 8 0 0014 4l3-3M21 20v-6h-6',
 calendar:'M3 6h18v15H3zM7 3v5M17 3v5M3 11h18',
 bell:'M4 17h16c-4-4 1-13-8-13s-4 9-8 13M10 20q2 3 4 0M12 2v2',
 check:'M3 12a9 9 0 1018 0 9 9 0 10-18 0M8 12l3 3 5-6',
 menu:'M3 6h18M3 12h18M3 18h18',close:'M5 5l14 14M5 19L19 5',
 help:'M3 12a9 9 0 1018 0 9 9 0 10-18 0M9 9a3 3 0 116 0c0 2-3 2-3 5M12 17h.01',
 export:'M12 3v12M7 10l5 5 5-5M4 15v6h16v-6',
 alert:'M12 3L2 21h20zM12 10v4m0 3h.01',right:'M8 5l7 7-7 7',
 team:'M9 3a4 4 0 100 8 4 4 0 100-8M2 21v-2a7 5 0 0114 0v2M16 4a4 4 0 010 7m2 4q4 1 4 6',
};
const icon=k=>' <svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="'+paths[k]+'"/></svg>';
const palette=['#59f5d3','#68b8ff','#ffbe78','#ff8e91','#b59cff','#eefe75','#6cefff'];
const menu=[
 ['经营概览',[['home','经营总览','home'],['decisions','经营决策','check'],['operator','商品运营','box'],['compare','多店对比','chart']]],
 ['经营分析',[['sales','交易订单','file'],['products','商品与 SKU','box'],['traffic','流量分析','flow'],['ads','推广分析','ad'],['returns','售后分析','back']]],
 ['财务管理',[['funds','资金结算','wallet'],['profit','利润分析','money'],['costs','成本管理','box']]],
 ['系统管理',[['health','数据健康','check'],['tasks','同步记录','sync']]]
];
const pages=Object.fromEntries(menu.flatMap(([_,links])=>links.map(([id,name])=>[id,name])));
const tabs={
 operator:{market:'选品与同行',launch:'AI 智能上新',intel:'竞品情报',supply:'货源比价',studio:'AI 商品制作',drafts:'上架与审核',tasks:'多店任务',trials:'测款与复盘'},
 costs:{catalog:'商品成本',missing:'待录入成本',orders:'订单成本',history:'变更记录',upload:'Excel 导入导出'},
 compare:{comparison:'店铺对比',vsPrior:'环比变化',quietAds:'有消耗无净成交',negative:'负余额日'},
 sales:{dailySales:'交易日报',payments:'支付与成团核对',items:'订单明细',changes:'订单状态变化'},
 products:{top:'商品排行',variants:'SKU 排行',products:'商品日报',goods:'SKU 日报',items:'订单明细',stock:'在售与库存'},
 traffic:{trend:'店铺流量',traffic:'商品流量'},
 ads:{attribution:'推广表现',adproducts:'商品推广',economics:'商品盈亏',ads:'消耗核验',adjustments:'返款与退款',campaigns:'列表快照'},
 returns:{refundTrend:'退款日报',refundstages:'退款分类',refundlinks:'退款关联',exceptions:'退款复核',returns:'售后明细',refundCash:'售后资金流水',ordercoupons:'整单退券',care:'售后核算',impact:'售后影响',skuReturns:'退款排行',causes:'售后原因'},
 funds:{receipts:'分笔回款',orderchecks:'逐单对账',marketing:'营销补贴',marketingflows:'补贴流水',subsidies:'优惠对账',pending:'待核回款',aging:'回款账龄',cash:'资金流水',expenses:'费用日报',charges:'费用明细',moves:'提现划转',balance:'余额快照',limits:'资金限制',fundchanges:'限制变化',deposits:'保证金'},
 profit:{profits:'利润明细',orderMargin:'订单核算',costGaps:'待核成本'},
 health:{daily:'逐日核验',reconciliation:'差异明细',sources:'数据来源',evidence:'日报补核',exceptions:'退款复核',ads:'推广核验',changes:'订单变化'},
 tasks:{tasks:'同步状态',history:'执行历史'}
};
const analysisTabs=new Set(['refundstages','refundlinks','marketing','marketingflows','orderchecks']);
const checkStates=['','有差异','待核','待发布','待回款','待日终','已核对'];
const fundingGroups={
 coupon:['优惠券','优惠券入账','退款退券','优惠券待核'],
 subsidy:['平台补贴','平台补贴汇入','平台补贴退回','平台补贴待核']
};
const fmt=(v,type='n')=>!Number.isFinite(v)?'—':type==='money'?(v<0?'−':'')+'¥'+(Math.abs(v)/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2}):type==='percent'?(v*100).toFixed(2)+'%':type==='roi'?v.toFixed(2):v.toLocaleString('zh-CN');
const money=v=>fmt(v,'money'), ok=Number.isFinite;
const sum=arr=>arr.length&&arr.every(ok)?arr.reduce((a,b)=>a+b,0):null;
const ratio=(a,b)=>ok(a)&&ok(b)&&b>0?a/b:null;
const between=(d,lo=state.lo,hi=state.hi)=>d>=lo&&d<=hi;
let serverDay='';
function profitView(row){
 if(row?.profit==null)return row;
 const audit=row.accounting||{};
 if(serverDay&&typeof audit==='object'&&Number.isSafeInteger(row.profit)&&!row.gaps?.length){
  if(row.day<serverDay&&row.profitConfirmed===true&&!row.estimated&&!row.incomeEstimated&&
     (!('state' in audit)||audit.state==='verified')&&(!('replay' in audit)||audit.replay==='verified'))return row;
  if(row.day===serverDay&&row.profitConfirmed===false&&(row.estimated===true||audit.state==='open')&&
     (!('state' in audit)||audit.state==='open')&&(!('replay' in audit)||audit.replay==='open'))return {...row,estimated:true}
 }
 return {...row,profit:null,profitConfirmed:false,gaps:row.gaps?.length?row.gaps:[row.profitPendingReason||'利润待核']}
}
const DAY=86400000,shift=(d,n)=>new Date(Date.parse(d)+n*DAY).toISOString().slice(0,10);
function observeDay(day){
 if(/^\d{4}-\d{2}-\d{2}$/.test(day)&&day>serverDay&&Number.isFinite(Date.parse(day))&&shift(day,0)===day)serverDay=day
}
// The local clock can render the date picker offline, never authorize a profit.
const today=()=>serverDay||new Date(Date.now()+8*3600000).toISOString().slice(0,10);
const days=(a,b)=>Array.from({length:Math.round((Date.parse(b)-Date.parse(a))/DAY)+1},(_,i)=>shift(a,i));
const state={page:'home',tab:'',shops:[],all:[],ids:[],lo:'',hi:'',view:'',busy:false};
const deskVersion=document.currentScript?.src?new URL(document.currentScript.src).searchParams.get('v'):null;
let newerDesk=false,reloadingDesk=false;
let seq=0,refreshSeq=0,tableData,chartObserver,toastTimer;
const cache=new Map();
let reports=reportBatch(),byShop=reports.data;
const chosen=()=>state.shops.filter(s=>state.ids.includes(s.id));
const aggregate=(list)=>{const out={};for(const key of ['income','gmv','success','refund','reportedOrders','detailOrders','receivableRefund','spend','fee','other','profit','uv','pv','buyers','cash','refundOrders','reportedRefund','detailRefund','refundCases','refundPending','refundCoupon','refundUnallocated','unallocatedCouponCases','orderCouponCash','experienceFee','subsidy','subsidyReturn','serviceDebit','shippingCompensation','cashRefund','cashRefundCoupon','debited','adCash','adReport','adCredit','cost','beforeCost','cashback','otherGross','extra','recovery','adRevenue','adNet','adOrders','adNetOrders','adSettled','views','clicks','adAssigned','unassigned'])out[key]=sum(list.map(x=>x?.[key]));
 out.orders=out.reportedOrders;out.aov=ratio(out.gmv,out.reportedOrders);out.convert=ratio(out.buyers,out.uv);out.share=ratio(out.spend,out.income);
 out.adROI=ratio(out.adRevenue,out.spend);out.netROI=ratio(out.adNet,out.spend);out.ctr=ratio(out.clicks,out.views);
 out.roas=ratio(out.income,out.spend);out.netRatio=ok(out.refund)&&ok(out.income)?ratio(out.income-out.refund,out.spend):null;
 out.incomeEstimated=list.some(x=>x?.incomeEstimated);out.estimated=list.some(x=>x?.estimated);out.incomplete=list.some(x=>!x||x.gaps?.length);return out};
const slice=(list=chosen(),lo=state.lo,hi=state.hi)=>list.flatMap(s=>days(lo,hi).map(d=>profitView(byShop.get(s.id)?.map.get(d))));
const summary=(list=chosen(),lo=state.lo,hi=state.hi)=>aggregate(slice(list,lo,hi));
const period=()=>days(state.lo,state.hi);
const drill=(label,page,tab='',extra='')=>`<button class="text" data-go="${page}" data-tab="${tab}" ${extra}>${esc(label)}${icon('right')}</button>`;
const note=s=>`<div class="hint">${esc(s)}</div>`;
const chip=(t,c='')=>`<span class="chip ${c}">${esc(t)}</span>`;
const line=(k,v,c='')=>`<div class="ledgerline ${c}"><span>${esc(k)}</span><b>${esc(v)}</b></div>`;
const panel=(title,body,control='')=>`<section class="panel"><div class="paneltop"><h2>${esc(title)}</h2>${control}</div>${body}</section>`;
const empty=(t,desc='')=>`<div class="empty"><h3>${esc(t)}</h3>${esc(desc)}</div>`;
function toast(t){clearTimeout(toastTimer);$('toast').textContent=t;$('toast').hidden=false;toastTimer=setTimeout(()=>$('toast').hidden=true,4000)}
function dialog(title,content){$('dialogtitle').textContent=title;$('details').innerHTML=content;if(!$('dialog').open)$('dialog').showModal();$('dialog').scrollTop=0}
async function request(path,body,signal){
 const opt=body?{method:'POST',headers:{'X-Dashboard':'sync','Content-Type':'application/json'},body:JSON.stringify(body)}:{};
 if(signal)opt.signal=signal;
 let res=await fetch(path,{...opt,cache:'no-store'});
 if(!body&&res.status===503&&path.includes('/desk/')){
  await new Promise(done=>setTimeout(done,800));
  res=await fetch(path,{cache:'no-store',signal})
 }
 if(res.redirected&&new URL(res.url).pathname==='/login'){location.assign('/login');throw Error('请重新登录')}
 if(res.status===400){const bad=await res.json().catch(()=>({}));throw Error(bad.error||'请检查输入内容')}
 if(!res.ok)throw Error(res.status===409?'正在同步，请稍后刷新':res.status===403?'当前账号无权操作':'数据暂不可用，请刷新或检查店铺状态');
 const version=res.headers.get('X-Desk-Version');
 observeDay(res.headers.get('X-Desk-Today'));
 if(deskVersion&&version&&/^[a-f0-9]{20}$/.test(version)&&version!==deskVersion)newerDesk=true;
 return res.json()
}
function detail(shop,name){
 const k=shop.id+'/'+name;
 if(!cache.has(k)){
  const pending=request('/shop/'+shop.id+'/desk/'+name).catch(e=>{
   if(cache.get(k)===pending)cache.delete(k);
   throw e
  });
  cache.set(k,pending)
 }
 return cache.get(k)
}
function selection(shops,q){
 const requested=new Set(q.getAll('shop'));
 const list=requested.size?shops.filter(s=>requested.has(s.id)):shops;
 const noAccess=requested.size>0&&list.length!==requested.size;
 return {requested:[...requested],noAccess,list:noAccess?[]:list}
}
function params(){
 const q=new URLSearchParams(location.search),d=shift(today(),-1);
 const review=q.get('page')==='health'&&q.get('tab')==='reconciliation';
 let lo=q.get('from')||(q.get('page')==='decisions'?shift(d,-6):d),hi=q.get('to')||d;
 if(review&&!q.has('from')&&!q.has('to')){lo=shift(today(),-89);hi=today()}
 state.category=review?q.get('category')||'':'';
 state.status=review?q.get('status')||'':'';
 state.checkStatus=q.get('tab')==='orderchecks'&&checkStates.includes(q.get('checkStatus'))?q.get('checkStatus'):'';
 state.missingOrder=q.get('tab')==='marketingflows'&&q.get('missing')==='order';
 state.match=q.get('gid')?['商品ID',q.get('gid')]:q.get('sn')?['订单号',q.get('sn')]:null;
 if(q.get('tab')==='refundlinks'&&q.get('stage'))state.match=['退款分类',q.get('stage')];
 if(q.get('tab')==='marketingflows'&&q.has('funding')){
  const group=Object.hasOwn(fundingGroups,q.get('funding'))?fundingGroups[q.get('funding')]:['未知项目'];
  state.match=['统计项目',group[0],group.slice(1)]
 }
 if(q.get('tab')==='cash'&&q.get('bid'))state.match=['对账编号',q.get('bid')];
 const valid=x=>/^\d{4}-\d{2}-\d{2}$/.test(x)&&Number.isFinite(Date.parse(x))&&shift(x,0)===x;
 const page=Object.hasOwn(pages,q.get('page'))?q.get('page'):'home',tab=q.get('tab');
 const outside=!valid(lo)||!valid(hi)||lo>hi||lo<shift(today(),-89)||hi>today();
 // An expiring bookmark must not silently switch the customer to yesterday.
 state.invalidPeriod=page==='home'&&(outside||['from','to'].some(k=>q.has(k)&&(!q.get(k)||q.getAll(k).length!==1)));
 if(outside){lo=d;hi=d}
 const {requested,noAccess,list}=selection(state.shops,q);
 Object.assign(state,{page,tab:Object.hasOwn(tabs[page]||{},tab)?tab:Object.keys(tabs[page]||{})[0]||'',lo,hi,ids:list.map(s=>s.id),requested,noAccess,view:q.get('q')||''})
}
function href(page,tab='',patch={}){
 if(page==='decisions'&&state.page!=='decisions'&&!patch.lo&&state.lo===state.hi&&state.hi===shift(today(),-1))patch={...patch,lo:shift(state.hi,-6)};
 const v={...state,page,tab,view:'',...patch},q=new URLSearchParams({page:v.page,from:v.lo,to:v.hi});
 if(v.tab)q.set('tab',v.tab);if(v.view)q.set('q',v.view);
 if(patch.gid)q.set('gid',patch.gid);
 if(patch.sn)q.set('sn',patch.sn);
 if(patch.stage)q.set('stage',patch.stage);
 if(patch.funding)q.set('funding',patch.funding);
 if(patch.bid)q.set('bid',patch.bid);
 if(patch.missing)q.set('missing',patch.missing);
 if(v.tab==='orderchecks'&&v.checkStatus)q.set('checkStatus',v.checkStatus);
 // A date change should not widen an associated-order or missing-order investigation.
 if(page===state.page&&tab===state.tab&&patch.lo&&!patch.ids){
  const current=new URLSearchParams(location.search);
  for(const key of ['stage','funding','missing','sn','bid','gid'])if(current.has(key)&&!q.has(key))q.set(key,current.get(key));
  if(tab==='orderchecks'&&!Object.hasOwn(patch,'view')){
   const sn=$('query')?.value??state.view;
   if(sn)q.set('q',sn)
  }
 }
 if(v.page==='health'&&v.tab==='reconciliation'){
  if(v.category)q.set('category',v.category);
  if(v.status)q.set('status',v.status)
 }
 // Navigation must not silently widen an invalid or explicitly selected scope.
 for(const k of patch.ids??state.requested??[])q.append('shop',k);
 return '/desk?'+q
}
function revealReport(){
 const anchor=document.querySelector('#analysisSummary, #view .tabs');
 if(anchor)anchor.scrollIntoView({block:'start'})
}
function go(page,tab='',patch={}){
 const jump=!!patch.view||!!tab&&((page===state.page&&state.tab!==tab)||$('dialog').open||!!patch.ids);
 const url=href(page,tab,patch)+(jump?'#report':'');
 $('dialog').close();hideMenus();
 const navigate=()=>{
  history.pushState({},'',url);
  params();const ticket=seq+1,done=render();
  if(jump)done.then(()=>{if(seq===ticket)revealReport()});else window.scrollTo(0,0)
 };
 // A scoped drill-down must retire the previous rows synchronously. The new
 // report animates in place after scrolling, without snapshotting stale data.
 if(jump){window.DeskMotion?.cancel();navigate()}
 else if(window.DeskMotion)DeskMotion.route(page,navigate);
 else navigate()
}
function hideMenus(){
 $('shopmenu').hidden=$('datemenu').hidden=$('shade').hidden=true;
 for(const key of ['shop','dateBtn'])$(key).setAttribute('aria-expanded','false');
 document.body.classList.remove('menu');window.DeskMotion?.rail()
}
function dateSpans(){
 const t=today(),y=shift(t,-1),m=t.slice(0,8)+'01',last=shift(m,-1);
 return {'今天':[t,t],'昨天':[y,y],'近7天':[shift(y,-6),y],'近30天':[shift(y,-29),y],'本月':[m,t],'上月':[last.slice(0,8)+'01',last],'近89天':[shift(y,-88),y],'近90天（含今天）':[shift(t,-89),t]}
}
function navigation(){
 $('nav').innerHTML=menu.map(([group,items])=>`<div class="group">${group}</div>`+items.map(([key,label,ic])=>`<a class="navlink ${state.page===key?'current':''}" ${state.page===key?'aria-current="page"':''} href="${esc(href(key))}" data-go="${key}">${icon(ic)}${label}</a>`).join('')).join('');
 const heading=state.tab==='orderchecks'?'逐单对账':state.page==='compare'?'多店分析':pages[state.page];
 const group=menu.find(([,items])=>items.some(([key])=>key===state.page))?.[0];
 const report=tabs[state.page]?.[state.tab];
 $('sectionPath').innerHTML=esc(group)+(report&&report!==heading?'<i></i><span>'+esc(report)+'</span>':'');
 $('title').textContent=$('crumb').textContent=heading;document.title=heading+' ｜ 店账';
 const sel=chosen();
 $('shop').innerHTML=icon('store')+'<span>'+esc(state.noAccess?'请重选店铺':sel.length===1?sel[0].label:sel.length===state.shops.length?(state.all.length===sel.length?'全部店铺':'已就绪店铺')+'（'+sel.length+'）':'已选 '+sel.length+' 家店铺')+'</span>';
 $('shopmenu').innerHTML=`<div class="row"><b>选择店铺</b><button class="text" id="chooseAll">全选</button></div>`+state.shops.map(s=>`<label><input type="checkbox" value="${s.id}" ${state.ids.includes(s.id)?'checked':''}>${esc(s.label)}</label>`).join('')+`<div class="row">${state.role==='owner'?'<a href="/accounts/manage">管理店铺</a>':'<span></span>'}<button id="shopsDone" class="primary">应用</button></div>`;
 $('dateBtn').innerHTML=icon('calendar')+esc(state.invalidPeriod?'选择日期':state.lo===state.hi?state.lo:state.lo+' 至 '+state.hi);
 const choices=Object.entries(dateSpans()).map(([label,[a,b]])=>`<button type="button" data-span="${label}" class="${!state.invalidPeriod&&a===state.lo&&b===state.hi?'active':''}">${label}</button>`);
 $('shortcuts').innerHTML=choices.slice(0,4).join('');$('moreDates').innerHTML=choices.slice(4).join('');
 for(const id of ['lo','hi'])Object.assign($(id),{min:shift(today(),-89),max:today(),value:state[id]});
 showAsOf(sel)
}
function showAsOf(sel){
 if(state.invalidPeriod){$('asof').textContent=sel.length+' 家店铺';return}
 const stamps=sel.map(s=>byShop.get(s.id)?.sync?.finished||byShop.get(s.id)?.stamp).filter(Boolean).sort();
 $('asof').textContent=`${sel.length} 家店铺  /  ${state.lo===state.hi?'单日数据':period().length+' 天汇总'}`+(stamps.length?'  /  最近同步 '+stamps.at(-1).slice(5,16).replace('T',' '):'');
}
const measures={adRevenue:['推广交易额','money','money','ads'],adNet:['推广净交易额','money','money','ads'],adROI:['推广投产比','chart','roi','ads'],netROI:['净投产比','chart','roi','ads'],ctr:['点击率','flow','percent','ads'],reportedRefund:["日报退款额","back","money","returns"],
 gmv:['支付金额','money','money','sales'],income:['订单实收','money','money','sales'],orders:['支付单数','file','n','sales','单'],detailOrders:['成交单数','file','n','sales','单'],spend:['推广消耗','ad','money','ads'],success:['成功退款','back','money','returns'],refund:['核算退款','back','money','returns'],profit:['经营利润','chart','money','profit'],
 buyers:['支付买家','team','n','sales','人次'],aov:['支付单均','money','money','sales'],uv:['访客数 UV','team','n','traffic'],pv:['浏览量 PV','flow','n','traffic'],convert:['支付转化率','chart','percent','traffic'],share:['推广费用占比','ad','percent','ads'],adCash:['推广现金消耗','wallet','money','ads'],adCredit:['推广返款净额','back','money','ads'],roas:['实收 / 推广费','chart','roi','ads'],netRatio:['扣退款后倍数','chart','roi','ads'],cash:['货款到账','wallet','money','funds'],debited:['退款已核扣款','back','money','returns'],refundOrders:['退款订单','file','n','returns','单'],fee:['平台净费用','file','money','funds'],other:['其他经营净扣款','wallet','money','funds'],cost:['商品成本','box','money','profit'],beforeCost:['扣商品成本前余额','money','money','profit'],cashback:['申诉补回','wallet','money','funds']
};
function metrics(keys,cur,prev){
 return `<div class="kpis" style="--cols:${keys.length}">`+keys.map((k,i)=>{
  const scope=cur.profitScope;
  const missing=k==='profit'&&!ok(cur.profit)&&scope?.pending.length;
  const partial=missing&&ok(scope.subtotal)&&!scope.onlyReversed;
  const [name,ic,type,page,unit]=measures[k],v=partial?scope.subtotal:cur[k],prior=partial?null:prev[k],fg=palette[i%palette.length];
  const label=partial?'已确认利润小计':missing&&scope.total>1?'区间经营利润':name;
  let change=state.page==='home'?'':'上期暂无数据',direction='';
  if(partial)change=`已计入 ${scope.verified.length}/${scope.total} ${scope.unit} · ${scope.pending.length} ${scope.unit}待核算`;
  else if(missing&&scope.costDays)change=scope.missingOrders?fmt(scope.missingOrders)+' 单缺成本 · 查看详情':scope.costDays+' '+scope.unit+'缺成本';
  else if(missing&&scope.onlyReversed)change='仅有退款或费用的日期已核';
  else if(!ok(v))change=k==='profit'?'查看核算缺口':'查看数据来源';
  else if(state.hi>=today())change='当日尚未结账';
  else if(prior===0)change=v===0?'上期同为零':'上期为零';
  else if(ok(prior)){const delta=(v-prior)/Math.abs(prior);change=(delta>0?'↑ ':delta<0?'↓ ':'')+fmt(Math.abs(delta),'percent');direction=delta===0?'':(delta>0)!==['spend','success','refund','debited','fee','other','cost','share','refundOrders'].includes(k)?'good':'loss'}
  const reviewing=state.page==='profit'&&scope?.pending.length&&['beforeCost','cost'].includes(k);
  let value=ok(v)?esc(fmt(v,type))+(unit?' <small>'+unit+'</small>':''):missing&&scope.costDays?'待补成本':k==='profit'||reviewing?'待核算':'待补齐';
  const home=state.page==='home',headline=home&&(i===0||k==='profit');
  const width=home&&ok(v)?';--digits:'+Math.max(1,fmt(v,type).length-(headline?2:0)+(unit?2:0)):'';
  if(type==='money')value=value.replace('¥','<span class="unit">¥</span>');
  if(headline&&ok(v))value=value.replace(/\.(\d{2})$/,'<span class="fraction">.$1</span>');
  if(state.page==='home'&&i===0&&ok(v)){
   // Reveal the actual digits in sequence. Never count through made-up amounts.
   let n=0;
   value=value.replace(/\d/g,d=>`<span class="reel" style="--i:${n++}">${d}</span>`);
   if(state.hi<today()&&ok(prior)&&prior!==0&&v!==prior){
    change+='　'+(v>prior?'+':'−')+money(Math.abs(v-prior))
   }
  }
  return `<button class="kpi" style="--tint:${fg};--order:${i}${width}" data-go="${!ok(v)&&k!=='profit'?'health':page}" data-tab="${!ok(v)&&k!=='profit'?'sources':''}" data-metric="${k}"><div class="khead"><span>${label}${ok(v)&&((k==='income'&&cur.incomeEstimated)||(k==='profit'&&!partial&&cur.estimated))?'（含预估）':''}</span><span class="tile">${icon(ic)}</span></div><strong class="${ok(v)?v<0?'loss':'':'unknown'}">${value}</strong><div class="subline">${state.hi<today()&&ok(v)&&ok(prior)&&prior!==0?'较上期 ':''}<span class="${direction}">${change}</span></div></button>`
 }).join('')+'</div>'
}

function trendPanel(){
 const multi=state.page==='compare';
 const options=multi?'<option value="periodGmv">支付金额 · 对比上期</option><optgroup label="各店趋势">'+
  ['income','gmv','orders','spend','success','uv','profit'].map(k=>`<option value="${k}">${measures[k][0]}</option>`).join('')+'</optgroup>':
  [['income,spend','实收与推广'],['adNet,spend','推广净交易额与花费'],['gmv,success','支付与退款'],['orders','支付单数'],['uv,pv','访客与浏览'],['profit','经营利润'],['cash','货款到账']].map(([v,l])=>`<option value="${v}">${l}</option>`).join('');
 return panel(multi?'各店趋势':'经营趋势',`
  ${multi?'<div id="chartTotal" hidden></div>':''}
  <div class="legend${multi?' shops':''}" id="legend"></div>
  <div class="plot">
   <div id="chart" tabindex="0" role="group" aria-describedby="range"></div>
   <div class="tip" id="tip" role="status" hidden></div>
  </div>
  <div class="caption" id="range"></div>`,
  `<select id="trend" aria-label="${multi?'对比':'趋势'}指标">${options}</select>`)
}

// Every date reserves one slot per series, even if only one shop has data.
function drawColumns(chart,labels,series,type,compare){
 const nums=series.flatMap(s=>s.values).filter(ok);
 const min=Math.min(0,...nums),max=Math.max(0,...nums),moneyAxis=type==='money';
 const target=Math.max(1,(max-min)/4),unit=10**Math.floor(Math.log10(target));
 const step=Math.ceil(target/unit)*unit;
 const base=Math.floor(min/step)*step,cap=Math.ceil(max/step)*step||(!min?(moneyAxis?100:1):0);
 const ticks=min===max?[0]:Array.from({length:Math.round((cap-base)/step)+1},(_,i)=>base+step*i);
 const pct=v=>100*v/(cap-base)+'%';
 const compact=v=>Math.abs(v)>=10000?(v/10000).toFixed(1)+'万':v.toLocaleString('zh-CN',{maximumFractionDigits:2});
 const start=labels[0],end=labels.at(-1),count=labels.length;
 const signed=series.length===1&&min<0;
 const tone=(s,v)=>signed&&v<0?'#ff8b76':s.color;
 const swatch=color=>`<i class="dotkey" style="background:${color}"></i>`;
 const name=(s,k,i)=>s.title+(compare&&k?' '+shift(labels[i],-count):'');
 $('legend').innerHTML=series.map((s,i)=>`<span title="${esc(s.title)}">${swatch(tone(s,max||min))}${esc(s.title)}${compare&&i?' '+shift(start,-count)+' 至 '+shift(start,-1):''}</span>`).join('')+
  (signed&&max?'<span>'+swatch(tone(series[0],min))+'负值</span>':'')+
  (moneyAxis?'<span>单位 元</span>':'');
 const scale=ticks.map(v=>`<span>${compact(v/(moneyAxis?100:1))}</span>`).join('');
 const grid=ticks.map(v=>`<i class="plot-rule${v?'':' baseline'}" style="bottom:${pct(v-base)}"></i>`).join('');
 const groups=labels.map((date,i)=>{
  const bars=series.map((s,k)=>{
   const v=s.values[i];
   if(!ok(v))return '';
   const kind=v===0?' zero':v<0?' negative':'';
   return `<i class="plot-bar${kind}" style="grid-column:${k+1};color:${tone(s,v)};height:${pct(Math.abs(v))}"></i>`
  }).join('');
  const detail=series.map((s,k)=>name(s,k,i)+' '+(ok(s.values[i])?fmt(s.values[i],type):'待补齐')).join('，');
  return `<div class="plot-day" data-column="${i}" role="img" aria-label="${date}，${esc(detail)}" style="--lag:${Math.round(155*i/count)}ms">
   <div class="plot-bars">${bars}</div><span class="plot-date" hidden>${date.slice(5).replace('-','/')}</span>
  </div>`
 }).join('');
 const peak=compare?Math.max(...series[0].values.filter(ok)):null;
 const peakIndex=compare?series[0].values.indexOf(peak):-1;
 const highlight=peakIndex>=0?`<b class="plot-peak">${labels[peakIndex].slice(5).replace('-','/')}　${money(peak)}</b>`:'';
 chart.innerHTML=`<div class="plot-scale">${scale}</div>
  <div class="plot-days" style="--series:${series.length};--baseline:${pct(-base)};min-width:${count*(series.length*6+5)}px">
   ${grid}${groups}${highlight}
  </div>`;
 const tip=$('tip'),scaleBox=chart.firstElementChild,track=chart.lastElementChild;
 const slots=track.querySelectorAll('.plot-day');
 const marker=track.querySelector('.plot-peak');
 let active=-1;
 tip.hidden=true;
 const plot=chart.parentElement;
 plot.querySelector('.plot-empty')?.remove();
 if(!nums.length)plot.insertAdjacentHTML('beforeend','<span class="plot-empty">当前日期范围暂无完整数据</span>');
 function position(){
  if(active<0)return;
  const box=chart.getBoundingClientRect(),slot=slots[active].getBoundingClientRect();
  const x=slot.left+slot.width/2-box.left;
  tip.hidden=x<scaleBox.offsetWidth||x>box.width;
  if(tip.hidden)return;
  const gap=Math.min(28,slot.width*.4)+6;
  const left=x>box.width/2?x-gap-tip.offsetWidth:x+gap;
  tip.style.left=Math.max(0,Math.min(box.width-tip.offsetWidth,left))+'px'
 }
 function select(i,keyboard=false){
  if(active===i&&!keyboard)return;
  slots[active]?.classList.remove('selected');
  active=i;
  if(i<0){tip.hidden=true;return}
  const slot=slots[i];
  track.classList.add('inspected');
  slot.classList.add('selected');
  if(keyboard){
   const box=chart.getBoundingClientRect(),day=slot.getBoundingClientRect();
   const left=day.left-box.left-scaleBox.offsetWidth;
   if(left<0)chart.scrollLeft+=Math.floor(left);
   else if(day.right>box.right)chart.scrollLeft+=Math.ceil(day.right-box.right)
  }
  tip.innerHTML=labels[i]+series.map((s,k)=>`<div>${swatch(tone(s,s.values[i]))}<span>${esc(name(s,k,i))}</span><b>${fmt(s.values[i],type)}</b></div>`).join('');
  position()
 }
 function dates(){
  const slot=track.clientWidth/count,limit=chart.clientWidth-scaleBox.offsetWidth;
  const stride=Math.max(1,Math.ceil(54/slot));
  slots.forEach((day,i)=>{
   const x=(i+.5)*slot-chart.scrollLeft;
   const clipped=(i>0&&x<19)||(i<count-1&&x>limit-19);
   day.lastElementChild.hidden=clipped||(count-1-i)%stride!==0
  })
 }
 function resize(){
  if(!chart.isConnected)return;
  if(marker){
   const half=marker.offsetWidth/2,x=(peakIndex+.5)*track.clientWidth/count;
   marker.style.left=Math.max(half,Math.min(track.clientWidth-half,x))+'px'
  }
  dates();
  const overflow=chart.scrollWidth>chart.clientWidth;
  $('range').textContent=start+' 至 '+end+(state.page==='home'?'':'　缺失数据留空')+(state.lo===state.hi?'，单日筛选展示截至当日的近期趋势':'')+(overflow?'。可左右滑动查看全部日期':'');
  position()
 }
 function point(e){
  const day=e.target.closest('.plot-day');
  select(day?Number(day.dataset.column):-1)
 }
 chart.onpointermove=e=>{if(e.pointerType!=='touch')point(e)};
 chart.onpointerleave=e=>{if(e.pointerType!=='touch')select(-1)};
 chart.onclick=point;
 chart.onscroll=()=>{dates();position()};
 chart.onkeydown=e=>{
  const next={ArrowRight:Math.min(count-1,active+1),ArrowLeft:Math.max(0,active-1),Home:0,End:count-1,Escape:-1};
  if(Object.hasOwn(next,e.key)){e.preventDefault();select(next[e.key],true)}
 };
 chart.onblur=()=>select(-1);
 chartObserver?.disconnect();
 chartObserver=new ResizeObserver(resize);
 chartObserver.observe(chart);
 chartObserver.observe(track);
 resize();
 chart.scrollLeft=chart.scrollWidth
}
function mountTrend(){
 const c=$('chart');if(!c)return;
 const end=state.hi;
 const startDate=span=>state.hi===state.lo?[shift(end,1-span),shift(today(),-89)].sort().at(-1):state.lo;
 let labels=days(startDate(14),end);
 if(state.page==='home')labels=labels.slice(1+labels.findLastIndex(d=>!homeReady(d,d)));
 const totalValues=labels.map(d=>summary(chosen(),d,d));
 const multi=state.page==='compare',stores=chosen(),sets=stores.slice(0,5).map(s=>[s.label,[s]]);
 if(stores.length>5)sets.push(['其余 '+(stores.length-5)+' 家',stores.slice(5)]);
 const storeValues=multi?labels.map(d=>sets.map(([,shops])=>summary(shops,d,d))):null;
 const sel=$('trend');
 if(state.page==='home'&&totalValues.some(d=>!Number.isSafeInteger(d.adNet)))
  sel.querySelector('[value="adNet,spend"]')?.remove();
 if(state.page==='ads')sel.value='adNet,spend';
 if(state.page==='traffic')sel.value='uv,pv';
 if(state.page==='profit')sel.value='profit';
 if(state.page==='returns')sel.value='gmv,success';
 if(state.page==='funds')sel.value='cash';
 if(state.page==='sales')sel.value=ok(totalValues.at(-1).gmv)?'gmv,success':'orders';
 if((state.page==='home'||multi)&&totalValues.some(d=>!ok(d.income)&&ok(d.gmv)))sel.value=multi?'gmv':'gmv,success';
 // Compare equal windows using the existing daily summaries. Missing stores or
 // days invalidate the total and leave gaps, including outside the 90-day window.
 let periods;
 if(multi){
  const span=days(startDate(30),end);
  const prior=span.map(d=>shift(d,-span.length));
  const paid=day=>summary(stores,day,day).gmv;
  periods=span.map((d,i)=>[paid(d),paid(prior[i])]);
  const total=sum(periods.map(v=>v[0])),before=sum(periods.map(v=>v[1]));
  const change=end<today()&&ok(total)&&before>0?(total-before)/before:null;
  const delta=ok(change)?`<span class="${change<0?'loss':'good'}">${change>0?'+':''}${fmt(change,'percent')}</span>`:'';
  $('chartTotal').innerHTML=`<b>${ok(total)?money(total):'待补齐'}</b>${delta}`;
  sel.value=ok(total)&&ok(before)&&end<today()?'periodGmv':totalValues.some(d=>ok(d.income))?'income':'gmv';
 }
 function configure(){
  const compare=sel.value==='periodGmv',metric=compare?'gmv':sel.value;
  const keys=metric.split(',');
  const dates=compare?days(startDate(30),end):labels;
  const series=compare?['本期','上期'].map((title,i)=>({title,color:i?'#669dec':'#53eed3',values:periods.map(v=>v[i])})):
   multi?sets.map(([title],i)=>({title,color:palette[i]||'#8daecf',values:storeValues.map(arr=>arr[i][metric])})):
   keys.map((key,i)=>({title:measures[key][0],color:palette[i],values:totalValues.map(row=>row[key])}));
  const title=compare?'支付金额 · '+dates.length+' 天':multi?'各店趋势':'经营趋势';
  if(multi){
   c.closest('.split').classList.toggle('period-chart',compare);
   $('chartTotal').hidden=!compare;
   c.closest('.panel').querySelector('h2').textContent=title
  }
  c.setAttribute('aria-label',title+'柱形图，方向键查看日期');
  drawColumns(c,dates,series,measures[keys[0]][2],compare)
 }
 sel.onchange=configure;
 configure()
}
function bars(list,style='money'){
 const max=Math.max(0,...list.map(r=>r[1]).filter(ok));
 return '<div class="mix">'+list.map(([label,v,more,color],i)=>`<div class="rank"><label><span>${esc(label)}</span><b>${fmt(v,style)}</b></label><div class="bar"><i style="background:${color||palette[i%palette.length]};width:${max&&ok(v)?100*Math.max(v,0)/max:0}%"></i></div>${more?'<small>'+esc(more)+'</small>':''}</div>`).join('')+'</div>'
}
function refundTimingPanel(a){
 const shops=chosen(),dates=period(),title='跨期扣账核对';
 const fields=[['principal','退款本金','debited','cashRefund'],['coupon','退券','refundCoupon','cashRefundCoupon']];
 const emptyFlow=()=>({principal:0,coupon:0,principalCount:0,couponCount:0});
 const before=emptyFlow(),after=emptyFlow(),issues=[];
 const valid=n=>Number.isSafeInteger(n)&&n>=0;
 const date=d=>typeof d==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(d)&&ok(Date.parse(d))&&shift(d,0)===d;
 const traced=(r,d)=>r&&date(r.completed)&&date(r.posted)&&r.completed<r.posted&&
  (r.completed===d||r.posted===d)&&fields.every(([k])=>valid(r[k])&&valid(r[k+'Count'])&&
   (r[k]===0)===(r[k+'Count']===0));
 const ready=(d,i)=>d?.day===dates[i]&&d.available?.bills&&d.available?.debits&&!d.available.unmatchedRefundPosting&&
  d.refundPending===0&&d.refundUnallocated===0&&d.unallocatedCouponCases===0&&
  fields.every(([,,base,cash])=>valid(d[base])&&valid(d[cash]))&&
  Array.isArray(d.refundTiming)&&d.refundTiming.every(r=>traced(r,d.day));
 const add=(to,from)=>{for(const k of Object.keys(to))to[k]+=from[k]};
 for(const shop of shops){
  const rows=slice([shop]),missing=rows.findIndex((d,i)=>!ready(d,i));
  if(missing>=0){issues.push(shop.label+' · '+dates[missing]+' 的退款或扣账明细待核');continue}
  const incoming=emptyFlow(),outgoing=emptyFlow();
  for(const d of rows)for(const r of d.refundTiming){
   // Both dates can carry the same posting. Count only the in-period endpoint.
   if(r.completed<state.lo&&r.posted===d.day)add(incoming,r);
   if(r.completed===d.day&&r.posted>state.hi)add(outgoing,r)
  }
  for(const [k,label,base,cash] of fields){
   const expected=sum(rows.map(d=>d[base]))+incoming[k]-outgoing[k],actual=sum(rows.map(d=>d[cash]));
   if(!valid(expected)||!valid(actual)||expected!==actual)
    issues.push(shop.label+' · '+label+'按跨期推算 '+money(expected)+'，实际扣账 '+money(actual))
  }
  add(before,incoming);add(after,outgoing)
 }
 if(!shops.length||shops.length!==state.ids.length||!dates.length)issues.push('选中店铺或日期不完整');
 if(issues.length)return panel(title,note(issues.slice(0,3).join('。')+'。'+(issues.length>3?'另有 '+(issues.length-3)+' 处待核。':'')+'请查看退款复核和售后资金流水。'),chip('待核','warn'));
 if(fields.some(([k,,base,cash])=>!valid(a[base])||!valid(a[cash])||a[base]+before[k]-after[k]!==a[cash]))
  return panel(title,note('退款与扣账汇总不完整，暂无法核对。'),chip('待核','warn'));
 const status=chip(shops.length>1?shops.length+' 家店逐店已对平':'本金与退券已对平','good');
 if(!before.principal&&!before.coupon&&!after.principal&&!after.coupon)
  return panel(title,note('本期无跨期扣账。退款本金 '+money(a.debited)+'、退券 '+money(a.refundCoupon)+' 均与资金流水相符。'),status);
 const entry=(x,k)=>fmt(x[k+'Count'])+' 笔 · '+money(x[k]);
 const details=fields.map(([k,label,base,cash])=>'<div>'+
  line(label+' · 退款完成日',money(a[base]))+
  line('＋ 以前退款，本期扣账',entry(before,k))+
  line('− 本期退款，以后扣账',entry(after,k))+
  line('本期实际扣账',money(a[cash]),'total')+'</div>').join('');
 return panel(title,'<div class="dual">'+details+'</div>'+note('笔数按资金流水统计。本期内完成且扣账的退款不重复计算。'),status)
}
// Keep this display-only subtotal separate from whole-period totals, trends and exports.
function profitReasons(pending){
 const buckets=new Map();
 for(const {row} of pending){
  const stops=row?.accounting?.stops||[];
  const tags=new Set();
  for(const {domain,reason} of stops){
   if(reason?.includes('发货状态或全额扣回'))tags.add('未发货退款');
   else if(domain==='care'){
    if(reason?.includes('补寄'))tags.add('补寄日期或成本');
    if(reason?.includes('回收价值')||reason?.includes('退货'))tags.add('退货收支');
    if(!/补寄|回收价值|退货/.test(reason||''))tags.add('售后成本')
   }else{
    tags.add(({cost:'商品成本',orderCost:'整单成本',ads:'推广费用',payment:'支付数据',
     deal:'成交明细',cash:'资金流水',refund:'退款凭据',profit:'利润明细'})[domain]||'其他资料')
   }
  }
  if(!tags.size)tags.add(row?'核算资料':'当日报表');
  const rank=['商品成本','整单成本','退货收支','补寄日期或成本'];
  const label=[...rank.filter(k=>tags.has(k)),...[...tags].filter(k=>!rank.includes(k)).sort()].join('和');
  buckets.set(label,1+(buckets.get(label)||0))
 }
 return [...buckets].sort((a,b)=>b[1]-a[1])
}
function profitScope(){
 const verified=[],pending=[],shops=chosen(),range=period(),now=today();
 let open=0;
 for(const shop of shops){
  for(const day of range){
   if(day>=now){open++;continue}
   const row=byShop.get(shop.id)?.map.get(day);
   if(row?.profitConfirmed===true&&Number.isSafeInteger(row.profit)&&!row.estimated&&!row.incomeEstimated&&!row.gaps?.length){
    verified.push({shop,day,row});
   }else{
    const reasons=row?.gaps?.length?row.gaps:[row?.profitPendingReason||(row?'利润待核':'缺少当日报表')];
    pending.push({shop,day,row,reasons:[...new Set(reasons)]})
   }
  }
 }
 const subtotal=sum(verified.map(x=>x.row.profit));
 const need=pending.filter(x=>x.row?.missingCostOrders>0);
 const missingOrders=sum(need.map(x=>x.row.missingCostOrders));
 const onlyReversed=!!pending.length&&verified.length>0&&verified.every(({row:r})=>
  r.cost===0&&Number.isSafeInteger(r.detailOrders)&&r.detailOrders>=0&&(r.detailOrders===0||r.detailOrders===r.exemptOrders));
 const closed=[...verified,...pending];
 const payments=closed.some(({row})=>row?.accounting?.paymentBasis==='legacy'||row&&!row.accounting?.paymentBasis)
  ?null:closed.filter(({row})=>row?.available?.paymentProof===true&&
   ['direct','discount','settlement'].includes(row.accounting?.paymentBasis)).length;
 return {verified,pending,open,payments,reasons:profitReasons(pending),subtotal:Number.isSafeInteger(subtotal)?subtotal:null,
  costDays:need.length,missingOrders,onlyReversed,total:verified.length+pending.length,unit:shops.length===1?'天':'条店铺日报'}
}
function reviewAction(reason){
 if(/退款|退券|售后|发货|扣回/.test(reason))return ['查看退款','returns','exceptions'];
 if(/整单实际成本/.test(reason)&&state.role==='owner')return ['补整单成本','costs','orders'];
 if(/成本|SKU/.test(reason))return ['查看成本','profit','costGaps'];
 if(/推广/.test(reason))return ['查看推广','ads','ads'];
 if(/资金|费用|扣款/.test(reason))return ['查看流水','funds','cash'];
 if(/支付|成交|订单/.test(reason))return ['查看订单','funds','orderchecks'];
 return ['查看原因','health','reconciliation']
}
function accountingGuide(scope){
 const sources=chosen().map(shop=>byShop.get(shop.id)?.accountingRules);
 const catalog=sources[0];
 if(!catalog?.version||!sources.every(c=>c?.version===catalog.version))return '';
 const guide=Object.values(catalog.domains).filter(({page,tab})=>(page!=='costs'||state.role==='owner')&&Object.hasOwn(tabs[page]||{},tab))
  .map(({label,page,tab,basis})=>'<a href="'+esc(href(page,tab))+'#report"><span>'+esc(basis)+'</span><strong>'+esc(label)+' ›</strong></a>').join('');
 const snapshots=scope.verified.filter(x=>x.row.receivableAsOf&&x.row.receivableRefund);
 const asOf=snapshots.length?'<details><summary>查看应收冲减及核对时间</summary>'+note('部分退款按上次账单冲减应收，结算后再核对实际扣款。')+
  snapshots.map(({shop,day,row})=>'<a href="'+esc(href('returns','exceptions',{ids:[shop.id],lo:day,hi:day}))+
   '#report"><span>'+esc(shop.label+' · '+day+' · 资金核至 '+row.receivableAsOf.slice(0,16).replace('T',' '))+'</span><strong>'+
   money(row.receivableRefund)+' ›</strong></a>').join('')+'</details>':'';
 const legacy=scope.verified.some(x=>x.row.accounting?.paymentBasis==='legacy');
 return asOf+'<details id="accountRules"><summary>查看对账依据</summary>'+
  (legacy?note('部分历史日期只有成交报表，未分解支付时间。'):'')+guide+'</details>'
}
function profitReview(scope){
 const {verified,pending,open,subtotal,total,unit}=scope;
 const title='利润核算进度';
 const paymentText=scope.payments===null?'部分历史报表未区分支付和成交':`支付与成交已核实 ${scope.payments}/${total} ${unit}`;
 const progress=total?`<div class="profit-progress"><span>${paymentText}</span><span>计入利润 ${verified.length}/${total} ${unit}</span></div>`:'';
 const grouped=scope.reasons.map(([reason,n])=>`<li>${esc(reason)} ${n} ${unit}</li>`).join('');
 const explanation=total&&pending.length?note((unit==='天'?'':'每家店每天计一条日报。')+
   '只有实收、商品成本、退款、推广和其他费用都确认后，才计入利润。未计入的日期不按零利润算。'):'';
 const notes=open?'今天尚未结账，今日数据仅供估算。':'';
 const list=pending.slice().sort((a,b)=>b.day.localeCompare(a.day)).map(({day,shop,row,reasons})=>{
  const actions=new Map();
  const rules=byShop.get(shop.id)?.accountingRules,stops=row?.accounting?.stops;
  if(rules&&stops?.length)for(const item of stops){
   const rule=rules.domains?.[item.domain];
   if(!rule||!Object.hasOwn(tabs[rule.page]||{},rule.tab)||!item.reason)continue;
   const readOnly=rule.page==='costs'&&state.role!=='owner';
   const label=(rule.page==='costs'&&!readOnly?'补':'查看')+rule.label;
   if(!actions.has(label))actions.set(label,{page:readOnly?'profit':rule.page,tab:readOnly?'orderMargin':rule.tab,items:[]});
   actions.get(label).items.push([rules.kinds?.[item.kind],item.reason].filter(Boolean).join(' · '))
  }
  if(!actions.size)for(const reason of reasons){
   const [label,page,tab]=reviewAction(reason);
   if(!actions.has(label))actions.set(label,{page,tab,items:[]});
   actions.get(label).items.push(reason)
  }
  const links=[...actions].map(([label,{page,tab,items}])=>{
   const url=href(page,tab,{ids:[shop.id],lo:day,hi:day});
   return `<a href="${esc(url)}#report"><span>${esc(items.join('、'))}</span><strong>${esc(label)} ›</strong></a>`
  }).join('');
  const reference=row?.accounting?.state==='blocked'&&row.accounting.reference;
  const detail=reference?`<p class="profit-reference">${esc(reference)}</p>`:'';
  return `<div class="profit-gap"><b>${esc(shop.label)} · ${esc(day)}</b>${detail}${links}</div>`
 });
 const rest=list.length>2?`<details><summary>另有 ${list.length-2} ${unit}待核</summary>${list.slice(2).join('')}</details>`:'';
 const kind=scope.onlyReversed?'已核 '+verified.length+' '+unit+'净收支':'已确认利润小计';
 const why=[];
 if(scope.onlyReversed){
  const empty=verified.filter(x=>x.row.detailOrders===0).length;
  const unshipped=sum(verified.map(x=>x.row.detailOrders));
  const sold=verified.length-empty;
  if(empty)why.push(empty+' '+unit+'无成交');
  if(sold)why.push(sold+' '+unit+'共 '+fmt(unshipped)+' 单，均在发货前全额退款');
  why.push('这些日期无需计商品成本，仍会发生推广费、平台费用或跨日退款。仅凭这部分收支无法判断整个区间的盈亏')
 }
 const whole=pending.some(x=>x.row?.accounting?.stops?.some(s=>s.domain==='orderCost'));
 const editable=scope.costDays&&chosen().length===1&&state.role==='owner';
 const needSku=pending.some(x=>x.row?.missingCostOrders>0&&(!x.row.accounting?.stops?.some(s=>s.domain==='orderCost')||x.row.accounting.stops.some(s=>s.domain==='cost')));
 const action=editable?((needSku?drill('去补成本','costs','missing'):'')+(whole?drill('补整单成本','costs','orders'):'')):'';
 const needed=scope.costDays?'<div class="cost-link"><span>'+scope.costDays+' '+unit+'共 '+fmt(scope.missingOrders)+
  ' 单缺少商品成本，未按零成本计算。</span>'+action+'</div>':'';
 const context=(why.length?note(why.join('。')+'。'):'')+needed;
 const partial=(list.length||open)&&ok(subtotal)?`<details class="verified-days"><summary>${kind} ${money(subtotal)} · 查看计入的日期</summary>`+
  verified.map(({day,shop,row})=>`<a href="${esc(href('profit','profits',{ids:[shop.id],lo:day,hi:day}))}#report"><span>${esc(shop.label)} · ${esc(day)}</span><strong>${money(row.profit)}</strong></a>`).join('')+'</details>':'';
 return `<section id="profitReview" class="panel owner-review"><h2>${open&&!total?'今日利润仅供估算':title}</h2>`+progress+explanation+context+partial+
  (list.length?`<h3>未计入利润 · ${list.length} ${unit}</h3><ul class="profit-reasons">${grouped}</ul>`+(notes?note(notes):'')+list.slice(0,2).join('')+rest:
   note(notes+'经营利润 = 订单实收 − 商品成本 − 核算退款 − 推广消耗 − 平台净费用 − 其他经营净扣款。'))+accountingGuide(scope)+'</section>'
}

function refundOffset(table){
 const at=table.fields?.indexOf('应收冲减¥')??-1;
 return r=>at>=0&&Number.isSafeInteger(r[at])&&r[at]>0&&r[at]===r[5]&&r[6]===null&&r[7]===null?r[at]:0
}
function reasonEvidence(data,daily){
 const offset=refundOffset(data.returns);
 const buckets=new Map(),byDay=new Map(),prior=new Map();
 const from=shift(state.lo,-period().length);
 for(const row of data.returns.rows){
  if(row[10]!=='退款成功'||!row[16]||!between(row[16],from,state.hi))continue;
  const key=String(row[11]||'').trim()||'原因未提供';
  if(row[16]<state.lo)prior.set(key,(prior.get(key)||0)+1);
  else{
   if(!buckets.has(key))buckets.set(key,[]);
   buckets.get(key).push(row)
  }
  if(!byDay.has(row[16]))byDay.set(row[16],[]);
  byDay.get(row[16]).push(row)
 }
 const calendar=new Map(daily.map(d=>[d.day,d]));
 const covered=day=>{
  const d=calendar.get(day),rows=byDay.get(day)||[];
  return day<today()&&d?.available?.refunds&&d.refundCases===rows.length&&
   new Set(rows.map(r=>r[2])).size===d.refundOrders&&rows.every(r=>r[2]&&r[1])&&
   new Set(rows.map(r=>r[1])).size===rows.length
 };
 const complete=period().every(covered);
 const comparable=complete&&days(from,shift(state.lo,-1)).every(covered);
 const amounts=complete&&period().every(day=>{
  const d=calendar.get(day);
  const rows=byDay.get(d.day)||[],posted=rows.filter(r=>!offset(r)),total=i=>posted.length?sum(posted.map(r=>r[i])):0;
  if(rows.reduce((n,r)=>n+offset(r),0)!==(d.receivableRefund??0))return false;
  return d.available.debits&&d.available.bills&&ok(d.debited)&&total(6)===d.debited&&
   ok(d.refundCoupon)&&total(7)===d.refundCoupon
 });
 const total=[...buckets.values()].reduce((n,group)=>n+group.length,0);
 const result=new Map();
 for(const [reason,claims] of buckets){
  const sku=new Map();
  for(const row of claims)if(row[3])sku.set(row[3],(sku.get(row[3])||0)+1);
  const first=[...sku].sort((a,b)=>b[1]-a[1])[0];
  const advice=Object.hasOwn(data.causeAdvice||{},reason)?data.causeAdvice[reason]:'抽查该原因下的售后记录，核对规格和履约经过。';
  result.set(reason,{claims,advice,previous:comparable?(prior.get(reason)||0):null,sku:first?'SKU '+first[0]+' · '+first[1]+' 笔':'规格待核',share:complete?ratio(claims.length,total):null})
 }
 return {result,complete,amounts}
}

function reasonReview(reports){
 const cards=reports.map((report,i)=>{
  const shop=chosen()[i],row=report.rows[0],e=report.evidence;
  const title=esc(shop.label)+' · '+(e.complete?'高频原因':'已采样本，覆盖待核');
  if(!row)return '<article><h3>'+title+'</h3>'+note(e.complete?'本期没有成功退款。':'暂未见成功退款，系统将在补采后复核。')+'</article>';
  const [,reason,n,orders,,principal,,coupon,,accrued]=row.cells;
  const info=row.cause;
  return '<article><h3>'+title+'</h3>'+line(reason,n+' 笔 · '+orders+' 单')+
   (e.complete?line('占本店成功退款笔数',fmt(info.share,'percent')):'')+
   (ok(info.previous)?line('上个等长周期',info.previous+' 笔'):'')+line('优先抽查',info.sku)+
   (e.amounts?line('已核本金 / 退券',money(principal)+' / '+money(coupon)):note('扣账或分摊待核，暂不估算损失。'))+
   (e.amounts&&accrued?line('另有应收冲减',money(accrued)):'')+
   '<p>'+esc(info.advice)+'</p></article>'
 }).join('');
 return '<section class="panel owner-review" id="reasonReview"><h2>先查哪些售后</h2><div class="reason-grid">'+cards+'</div>'+
  note('按退款成功日计笔，同单可有多笔。占比只反映退款构成。点表格行查订单，复盘时请同时比较同规格销量。')+'</section>'
}

function refundPanels(a){
 const periodText=state.lo===state.hi?state.lo:state.lo+' 至 '+state.hi;
 const days=slice(),pending=days.filter(d=>ok(d?.refundPending)),known=sum(pending.map(d=>d.refundPending));
 const count=ok(known)?(pending.length<days.length?'已见 ':'')+fmt(known)+' 笔':'待核';
 const incomplete=days.filter(d=>!ok(d?.debited)).length;
 const success=panel('退款完成日 · '+periodText,
  line('平台日报成功退款',money(a.reportedRefund))+line('已采售后成功金额',money(a.detailRefund))+
  line('商家已核退款本金',money(a.debited))+line('关联退券',money(a.refundCoupon))+
  (a.receivableRefund?line('未回款订单冲减应收',money(a.receivableRefund)):'')+
  line('计入经营利润的退款本金',money(a.refund))+
  line('待匹配扣账',count,known?'loss':'')+line('已核金额，流水号未分配',fmt(a.refundUnallocated))+
  (a.unallocatedCouponCases?line('整单退券未拆分的售后',fmt(a.unallocatedCouponCases)+' 笔'):'')+
  note((incomplete?incomplete+' 个店铺日的本金合计待核。':'')+'同一订单多次成功退款分别计笔。售后金额可能含券，核算退款不重复扣券。'),
  drill('看原因与改进建议','returns','causes')+drill('查异常','returns','exceptions'));
 const cash=panel('资金发生日 · '+periodText,
  line('退款本金支出',money(a.cashRefund))+line('退券支出',money(a.cashRefundCoupon))+
  line('其中整单退券',money(a.orderCouponCash))+
  line('售后补偿支出',money(a.serviceDebit))+line('其中运费补偿',money(a.shippingCompensation))+
  line('申诉补回收入',money(a.cashback))+
  note('扣账可能晚于退款。两栏按不同日期归集，不能直接相减。申诉补回冲抵店铺其他扣款，未分配至具体退款。'),
  drill('看流水','returns','refundCash'));
 return '<div class="dual">'+success+cash+'</div>'+refundTimingPanel(a)
}
function discountMatched(p){
 return p?.verified===true&&p.orderDelta===0&&p.remainingDelta===0&&p.marketingDiscount>0&&p.amountDelta===-p.marketingDiscount
}
function receiptsMatched(row){
 const p=row?.payment, s=p?.settledReceipts;
 if(!s)return false;
 const reversed=s.reversed??0,valid=v=>Number.isSafeInteger(v)&&v>=0;
 const population=s.bridge?
  [p.sameDay,p.laterDeals,p.priorPaid,s.reversed].every(valid)&&
   s.orders===p.sameDay+p.priorPaid&&p.paidOrders===p.sameDay+p.laterDeals&&
   s.orders===row.detailOrders&&p.paidAmount===p.sameDayAmount+p.laterDealsAmount&&
   row.income===p.sameDayAmount+p.priorPaidAmount:
  !reversed&&s.orders>0&&s.orders===p.paidOrders&&s.total===p.paidAmount;
 return population&&row.accounting?.paymentBasis==='settlement'&&p.settlementVerified===true&&p.verification==='settled'&&
  row.available?.paymentProof===true&&p.receiptDelta===0&&p.orderDelta===0&&p.amountDelta>0&&s.day===row.day&&
  [s.buyer,s.coupon,s.total,s.orders,p.paidAmount,p.paidOrders].every(valid)&&
  p.paidOrders===p.reportedOrders&&s.total===row.income&&
  s.total===s.buyer+s.coupon+reversed&&s.reported===p.reportedAmount&&p.paidAmount-s.reported===p.amountDelta
}
function paymentDifferences(){
 const rows=chosen().flatMap(shop=>slice([shop]).filter(d=>Number.isSafeInteger(d?.payment?.amountDelta)&&d.payment.amountDelta!==0)
  .map(row=>({shop,row,p:row.payment})));
 if(!rows.length)return null;
 rows.sort((a,b)=>b.row.day.localeCompare(a.row.day));
 const amount=list=>money(sum(list.map(x=>Math.abs(x.p.amountDelta))));
 const receipts=rows.filter(x=>receiptsMatched(x.row)),discounts=rows.filter(x=>discountMatched(x.p));
 const unresolved=rows.filter(x=>!discountMatched(x.p)&&!receiptsMatched(x.row));
 const verified=!unresolved.length;
 const scope=verified?rows:unresolved;
 const dates=new Set(scope.map(x=>x.row.day)).size,shops=new Set(scope.map(x=>x.shop.id)).size;
 const count=(chosen().length>1?shops+' 家店共涉及 ':'')+dates+' 天';
 const counts=scope.every(x=>x.p.orderDelta===0)?'订单数一致':'部分订单数待核';
 const mixed=receipts.some(x=>x.p.settledReceipts.bridge);
 const message=verified?(receipts.length?
  count+'的订单已核实。'+(mixed?'已按支付日和成交日分别核对，回款及全退冲销差额 ¥0.00。':
   fmt(sum(receipts.map(x=>x.p.paidOrders)))+' 笔订单的买家回款和平台券均与实收一致，回款差额 ¥0.00。')+
   (discounts.length?'另核实商家营销优惠 '+amount(discounts)+'。':'')+'利润按实收计算。':
  count+'的订单已对平。日报包含商家营销优惠 '+amount(discounts)+'，核对后差额 ¥0.00。利润按实收计算。'):
  count+'的日报和订单金额不同，'+counts+'。待核部分'+
  [unresolved.filter(x=>x.p.amountDelta<0),unresolved.filter(x=>x.p.amountDelta>0)]
   .map((list,i)=>list.length?(i?'明细高出 ':'日报高出 ')+amount(list):'').filter(Boolean).join('，')+'。系统将随同步复核，未核实的利润暂不合计。';
 return {rows,message,verified}
}
function paymentDetails({rows}){
 const items=rows.map(({shop,row,p})=>{
  const url=href('funds','orderchecks',{ids:[shop.id],lo:row.day,hi:row.day,checkStatus:''});
  const profit=row.profitConfirmed===true&&ok(row.profit)?'已确认利润 '+money(row.profit):
   '利润待核 · '+(row.profitPendingReason||row.gaps?.join('、')||'需核对其他收支');
  const offset=row.receivableRefund?' · 其中退款冲减应收 '+money(row.receivableRefund):'';
  const split=discountMatched(p)&&(p.laterDeals||p.priorPaid||p.noDealRefunds)?
   '同日成交 '+money(p.sameDayAmount)+'，以后成交 '+money(p.laterDealsAmount)+'，未成团退款 '+money(p.noDealRefundAmount)+'。以前付款、当日成交 '+money(p.priorPaidAmount)+'。':'';
  const reason=discountMatched(p)?'商品总价 '+money(p.goodsTotal)+(p.freight?'，邮费 '+money(p.freight):'')+'，满件折扣 '+money(p.multiDiscount)+'，满减 '+money(p.thresholdDiscount)+'。日报再减商家营销优惠 '+money(p.marketingDiscount)+'，等于支付明细。'+split+'成交日实收 '+money(row.income)+'。':p.reason||'支付明细与日报待核对';
  return `<a href="${esc(url)}#report"><span><b>${esc(row.day)} · ${esc(shop.label)}</b>
    <small>日报 ${money(p.reportedAmount)}（${fmt(p.reportedOrders)} 单） · 明细 ${money(p.paidAmount)}（${fmt(p.paidOrders)} 单）</small>
    <small>${esc(reason)}</small><small>${esc(profit+offset)}</small></span>
    <strong>${receiptsMatched(row)?'回款差额 ¥0.00':discountMatched(p)?'已对平 ¥0.00':(p.amountDelta<0?'日报高 ':'明细高 ')+money(Math.abs(p.amountDelta))} ›</strong></a>`
 }).join('');
 return '<section class="panel owner-review" id="paymentDetails" hidden><h2>支付与回款依据</h2>'+
  note('明细按支付日汇总买家实付和平台优惠。利润按成交日的商家实收计算。商家营销优惠已在实收中扣除，不重复扣费。点击日期查看当日对账。')+items+'</section>'
}
function paymentPanel(){
 const selected=slice(),covered=selected.filter(d=>d?.payment?.verified&&d.available?.paymentProof||receiptsMatched(d));
 const diff=paymentDifferences();
 const details=diff?note(diff.message):'';
 const tally=k=>sum(covered.map(d=>d.payment[k]));
 const volume=k=>sum(covered.map(d=>d[k]));
 const label=(covered.some(receiptsMatched)?'已核对 ':'已双向核对 ')+covered.length+' / '+selected.length+(chosen().length===1?' 天':' 条店铺日报');
 const data=covered.length?
  line('支付单数',fmt(volume('reportedOrders')),'total')+
  line('其中当日成团',fmt(tally('sameDay')))+line('后续成团',fmt(tally('laterDeals')))+
  line('未成交退款',fmt(tally('noDealRefunds')))+
  line('当日成交单数',fmt(volume('detailOrders')),'total')+
  line('其中以前支付、本日成团',fmt(tally('priorPaid'))):
  note('支付与成交凭据尚未齐全，系统将在同步时继续核验。');
 return panel('支付与成团',details+note(label)+data+
  note('仅汇总支付与成交均已核实的日期。未成交退款不计入售后损失，跨日成团按实际成交日计实收。'),
  drill('逐日核对','sales','payments'))
}
function secondary(a){
 if(state.page==='sales')return paymentPanel();
 if(state.page==='home'&&chosen().length>1||state.page==='compare'){
  const list=chosen().map((s,i)=>[s.label,summary([s]).income,null,palette[i]||'#8daecf']).sort((a,b)=>(b[1]??-1)-(a[1]??-1));
  return panel('店铺实收分布',`<div class="mixsum"><b>${money(a.income)}</b><small>合计实收</small></div>`+bars(list)+`<p class="caption" style="margin-top:22px">按成交日汇总，货款到账另列。${a.incomeEstimated?'含预估数据。':''}</p>`,state.page==='compare'?drill('回总览','home'):drill('对比','compare'))
 }
 if(state.page==='traffic')return panel('访问与支付',line('浏览量 PV',fmt(a.pv))+line('访客数 UV（每日合计）',fmt(a.uv))+line('支付买家（每日合计）',fmt(a.buyers))+line('支付转化率',fmt(a.convert,'percent'),'total')+note('转化率按每天的支付买家数之和除以访客数之和计算。跨天、跨店未去重。'));
 if(state.page==='funds')return recentFunds();
 if(state.page==='ads')return panel('推广效率',line('推广现金消耗',money(a.adCash))+line('推广净成交',fmt(a.adNetOrders)+' 笔')+line('点击量 / 曝光量',fmt(a.clicks)+' / '+fmt(a.views))+line('未分配到商品的花费',money(a.unassigned))+line('消耗占全店实收',fmt(a.share,'percent'))+note('净投产比按平台归因的净交易额除以花费计算。全店托管未明示的单品花费不做分摊。'));
 if(state.page==='returns')return panel('退款复核',line('成功退款',money(a.success))+line('已采售后成功金额',money(a.detailRefund))+line('商家已核退款本金',money(a.debited))+line('关联退券',money(a.refundCoupon))+line('售后补偿（资金日）',money(a.serviceDebit))+line('计入核算的退款',money(a.refund))+line('所选期间待核扣账笔数',fmt(a.refundPending))+note('日报金额缺失时显示已采售后金额。退券、售后补偿按资金发生日计入其他经营扣款，不能再从核算退款中扣除。'),drill('复核','returns','exceptions'));
 if(state.page==='profit'){
  const part=!ok(a.profit)&&ok(a.profitScope?.subtotal);
  const onlyReversed=part&&a.profitScope.onlyReversed;
  if(part)a=aggregate(a.profitScope.verified.map(x=>x.row));
  const deduction=(name,value)=>line(ok(value)&&value<0?'加 '+name+'冲回':'减 '+name,money(ok(value)?Math.abs(value):null));
  const extra='<details class="profit-net"><summary>其他经营净扣款怎么算</summary>'+
   line('经营扣款（含退券）',money(a.otherGross))+line('其中消费者体验提升计划',money(a.experienceFee))+(a.subsidyReturn?line('其中平台补贴退回',money(a.subsidyReturn)):'')+
   line('加 售后额外成本',money(a.extra))+line('减 平台补贴汇入',money(a.subsidy))+
   line('减 申诉补回',money(a.cashback))+line('减 售后回收价值',money(a.recovery))+
   note('以上项目已计入净扣款，不再从利润重复扣减。')+'</details>';
  return panel(onlyReversed?'已核日期收支拆解':part?'利润拆解 · 仅已核部分':'利润拆解',line('订单实收',money(a.income))+deduction('商品成本',a.cost)+
   deduction('核算退款',a.refund)+deduction('推广消耗',a.spend)+deduction('平台净费用',a.fee)+
   deduction('其他经营净扣款',a.other)+line(onlyReversed?'已核日期净收支':part?'已确认利润小计':a.estimated?'预估经营利润':'经营利润',ok(a.profit)?money(a.profit):'待核算','total')+
   (a.receivableRefund?note('核算退款中有 '+money(a.receivableRefund)+' 已冲减未回款订单的应收，实际扣账以结算流水为准。'):'')+extra)
 }
 return panel('经营支出',bars([['核算退款',a.refund],['推广消耗',a.spend],['平台净费用',a.fee],['其他经营扣款',a.other]])+'<p class="caption" style="margin-top:22px">支出按各自发生日统计，不含商品成本。</p>',drill('去核算','profit'))
}
const moneyName=name=>name.endsWith('¥');
const col=(t,kind)=>({t:t.replace(/¥$/,'（元）'),kind:kind||(moneyName(t)?'money':/订单号|SKU|编号|日期|状态|店铺|商品|原因|名称|规格|时间|核验|核对日|核对建议|待办|说明|依据|项目|类型|类别|范围|摘要|用途|业务|异常|分类|履约阶段|退款成功日|成交日|入账日|发生日|售后单|操作|ID/.test(t)?'text':'n')});
const columns=s=>s.split(' ').map(t=>t.endsWith('%')?col(t.slice(0,-1),'percent'):t.endsWith('倍')?col(t,'roi'):col(t));
const display=(v,k)=>v==null||v===''?'—':typeof v==='number'&&k!=='text'?fmt(v,k):String(v);
function shopRows(){
 return chosen().map(s=>{const v=summary([s]);return {shop:s.id,cells:[s.label,v.gmv,v.income,v.orders,v.detailOrders,v.spend,v.success,v.profit]}})
}
const tableUI=(title,search=true,filters='')=>panel(title,`${filters}<div class="grid"><table><thead id="heads"></thead><tbody id="body"></tbody></table></div><div class="pager" id="pager"></div>`,`<div class="tools">${search?'<input type="search" id="query" placeholder="搜索当前明细" aria-label="搜索当前明细">':''}<button id="download">${icon('export')} 导出</button></div>`);
function purposeForm(item){
 const info=item.service;
 if(!info)return;
 if(info.memo)$('details').insertAdjacentHTML('beforeend',line('核对依据',info.memo));
 if(state.role!=='owner')return;
 const form=document.createElement('form');form.className='review';
 form.innerHTML='<h3>核对服务消费</h3><p>请根据平台服务订单或发票确认用途。经营支出按入账日扣一次，非经营支出不影响利润。暂时无法确认可直接关闭。</p>'+
  '<label>实际用途<select name="purpose" required><option value="">请选择</option><option value="business">经营服务费</option><option value="transfer">非经营支出</option></select></label>'+
  '<label>核对依据<input name="memo" maxlength="100" required placeholder="填写用途和依据，请勿填写个人信息"></label>'+
  '<div class="row">'+(info.purpose?'<button type="button" class="text">撤销登记</button>':'<span></span>')+
  '<button type="submit" class="primary">确认用途</button></div><p role="alert" class="loss"></p>';
 form.elements.purpose.value=info.purpose||'';form.elements.memo.value=info.memo||'';
 async function save(action){
  for(const b of form.querySelectorAll('button'))b.disabled=true;
  const body={action,bid:item.cells[9],signature:info.signature,revision:info.revision,purpose:form.elements.purpose.value,memo:form.elements.memo.value};
  try{
   await request('/shop/'+item.shop+'/desk/purpose',body);
   $('dialog').close();await load();toast(action==='undo'?'已恢复为用途待核':'用途已确认，原始流水保持不变')
  }catch(e){form.querySelector('[role=alert]').textContent=e.message}
  finally{for(const b of form.querySelectorAll('button'))b.disabled=false}
 }
 form.onsubmit=e=>{e.preventDefault();save('post')};
 const undo=form.querySelector('[type=button]');
 if(undo)undo.onclick=()=>{if(confirm('撤销本笔用途核对并重新计算？'))save('undo')};
 $('details').append(form)
}
function reviewForm(item){
 const [,day,ref,,mode,,,,recovery,extra]=item.cells,revision=item.revision;
 if(state.role!=='owner'||!item.signature||!['退货待核','退货或取回','补寄'].includes(mode))return;
 const replacement=mode==='补寄';
 const auto=replacement?item.zeroReships:item.zeroReturns;
 const rule=replacement?'补寄新增成本为 0 元':'回收价值和账单外支出均为 0 元';
 const note=(auto?'未单独登记时，默认'+rule+'。有例外时，':'')+(replacement?
  '填写实际补寄日和另行发生的商品、快递与包装费用。':'填写退回商品的实际可回收价值和额外费用。');
 const form=document.createElement('form');form.className='review';
 form.innerHTML='<h3>核对售后成本</h3><p>'+note+'只记录未在平台账单中扣过的费用。金额单位为元。</p>'+
  '<label>实际核算日<input type="date" name="day" required></label>'+
  (replacement?'':'<label>回收价值<input type="number" name="recovery" min="0" max="1000000" step="0.01" required></label>')+
  '<label>额外成本<input type="number" name="extra" min="0" max="1000000" step="0.01" required></label>'+
  '<label>核对备注<input name="memo" maxlength="100" placeholder="可选，请勿填写个人信息"></label>'+
  '<div class="row">'+(ok(extra)&&!item.defaulted&&revision>0?'<button type="button" class="text">撤销登记</button>':'<span></span>')+
  '<button type="submit" class="primary">保存核算</button></div><p role="alert" class="loss"></p>';
 const el=form.elements;
 el.day.value=replacement&&(!ok(extra)||item.defaulted)?'':day;el.day.max=today();
 if(!replacement&&ok(recovery))el.recovery.value=(recovery/100).toFixed(2);
 if(ok(extra))el.extra.value=(extra/100).toFixed(2);
 el.memo.value=item.cells[11]||'';
 async function post(action){
  for(const b of form.querySelectorAll('button'))b.disabled=true;
  try{
   const body={action,ref,revision,signature:item.signature,day:el.day.value,memo:el.memo.value,extra:Math.round(Number(el.extra.value)*100),recovery:replacement?0:Math.round(Number(el.recovery.value)*100)};
   await request('/shop/'+item.shop+'/desk/care',body);
   $('dialog').close();await load();toast(action==='undo'?(auto?'已恢复默认金额，'+rule:'登记已撤销，恢复为待核'):'核算已更新，原始账单保持不变')
  }catch(e){form.querySelector('[role=alert]').textContent=e.message}
  finally{for(const b of form.querySelectorAll('button'))b.disabled=false}
 }
 form.onsubmit=e=>{e.preventDefault();post('post')};
 const undo=form.querySelector('[type=button]');
 if(undo)undo.onclick=()=>{if(confirm(auto?'撤销单独登记，恢复默认规则（'+rule+'）？':'撤销这次核算并恢复为待核？'))post('undo')};
 $('details').append(form)
}
function downloadCsv(title,output){
  function csv(v){v=String(v??'');if((/^\s*[=+@-]/.test(v)&&!/^[-+]?\d+(\.\d+)?$/.test(v))||/^\d{12,}$/.test(v)||/^[\t\r\n]/.test(v))v="'"+v;return '"'+v.replaceAll('"','""')+'"'}
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\ufeff',output.map(row=>row.map(csv).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}));a.download=pages[state.page]+'-'+title+'-'+state.lo+'_'+state.hi+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),5000)
}

// Match against every selected day before presenting the export as complete.
function refundTypes(fields,list){
 const index=name=>fields.findIndex(x=>x.t===name);
 const [ref,type,status,day,amount,principal,coupon]=['售后编号','类型','状态','完成日','售后金额（元）','商家退款扣账（元）','退券扣账（元）'].map(index);
 if([ref,type,status,day,amount,principal,coupon].includes(-1))throw Error('售后字段不完整，请刷新后再核对。');
 const paid=list.filter(r=>r.cells[status]==='退款成功'),success=paid.filter(r=>r.cells[day]&&between(r.cells[day]));
 const seen=new Set(),types=new Map(),byDay=new Map(),accrual=index('应收冲减（元）');
 const valid=v=>Number.isSafeInteger(v)&&v>=0;
 const reduced=r=>accrual>=0&&valid(r.cells[accrual])&&r.cells[accrual]>0&&r.cells[accrual]===r.cells[amount]&&
  r.cells[principal]===null&&r.cells[coupon]===null;
 for(const r of success){
  const id=JSON.stringify([r.shop,r.cells[ref]]);
  if(!String(r.cells[ref]??'').trim()||seen.has(id))return {html:panel('退款类型汇总',note('售后编号缺失或重复，暂停汇总，系统将在同步时重新采集。'))};
  seen.add(id);
  const name=String(r.cells[type]??'').trim()||'类型未提供',key=r.shop+'/'+r.cells[day];
  if(!types.has(name))types.set(name,[]);
  if(!byDay.has(key))byDay.set(key,[]);
  types.get(name).push(r);byDay.get(key).push(r)
 }
 const complete=paid.length===success.length&&chosen().every(shop=>period().every(d=>{
  const record=byShop.get(shop.id).map.get(d),rows=byDay.get(shop.id+'/'+d)||[];
  return d<today()&&record?.available?.refunds&&rows.every(r=>r.order&&valid(r.cells[amount]))&&
   (state.match||record.refundCases===rows.length&&record.refundOrders===new Set(rows.map(r=>r.order)).size&&
    record.detailRefund===(rows.length?sum(rows.map(r=>r.cells[amount])):0)&&
    (record.receivableRefund??0)===rows.filter(reduced).reduce((n,r)=>n+r.cells[amount],0))
 }));
 const scope=state.match?'仅统计关联筛选内的售后。':'';
 const basis=(complete?'':'仅统计已采明细，部分日期待核。')+scope+
  '按退款成功日统计，同店同单跨类型去重。点类型筛选明细，搜索仅作用于下表。';
 if(!success.length)return {html:panel('退款类型汇总',note(basis)+note(complete?'该范围没有成功退款。':'暂未见有完成日期的成功退款。'))};
 const groups=[...types].sort((a,b)=>b[1].length-a[1].length||a[0].localeCompare(b[0],'zh-CN'));
 groups.push(['成功退款合计',success]);
 const columns=['退款类型','退款笔数','笔数占比','涉及订单数','售后金额（元）','已见商家扣账（元）','已见退券扣账（元）','应收冲减（元）','扣账待核笔数'];
 const totals=groups.map(([name,rows])=>{
  const known=i=>sum(rows.map(r=>r.cells[i]).filter(valid));
  const missing=rows.filter(r=>!reduced(r)&&(!valid(r.cells[principal])||!valid(r.cells[coupon]))).length;
  const accrued=rows.filter(reduced).reduce((n,r)=>n+r.cells[amount],0);
  return [name,rows.length,ratio(rows.length,success.length),rows.every(r=>r.order)?new Set(rows.map(r=>r.shop+'/'+r.order)).size:null,
   rows.every(r=>valid(r.cells[amount]))?sum(rows.map(r=>r.cells[amount])):null,known(principal),known(coupon),accrued,missing]
 });
 const body=totals.map(([name,n,share,orders,value,paid,returned,accrued,pending],i)=>{
  const parts=[fmt(n)+' 笔',fmt(share,'percent'),ok(orders)?fmt(orders)+' 单':'—',money(value),money(paid),money(returned),money(accrued),fmt(pending)+' 笔'];
  return `<tr><td><button class="text" type="button" data-refund-group="${i}" aria-pressed="false">${esc(name)}</button></td>`+
   parts.map((v,k)=>`<td data-label="${columns[k+1].replace('（元）','')}"${k===7&&pending?' class="loss"':''}>${k===1?`<progress max="1" value="${share}" aria-hidden="true"></progress>`:''}${v}</td>`).join('')+'</tr>'
 }).join('');
 const actions=`<div class="tools"><button id="refundReset" aria-pressed="true">全部售后</button><button id="refundExport">${icon('export')} 导出汇总</button></div>`;
 const caption=(totals.at(-1)[7]?'应收冲减已计入退款，到账结算时不会重复扣减。':'')+
  (totals.at(-1)[8]?'商家扣账、退券仅加总已有金额，待核部分未按零计入。':'');
 const html='<div id="refundTypes">'+panel('退款类型汇总',
  `<div class="grid"><table aria-label="退款类型汇总"><thead><tr>${columns.map(c=>'<th>'+c+'</th>').join('')}</tr></thead><tbody>${body}</tbody></table></div>`+note(basis+caption),actions)+'</div>';
 return {html,bind(){
  const buttons=[...$('refundTypes').querySelectorAll('[data-refund-group]')];
  const select=i=>{
   $('refundReset').setAttribute('aria-pressed',i===-1);
   buttons.forEach((b,k)=>b.setAttribute('aria-pressed',i===k));
   renderTable(fields,i===-1?list:groups[i][1],null,$('query').value)
  };
  buttons.forEach((b,i)=>b.onclick=()=>select(b.getAttribute('aria-pressed')==='true'?-1:i));
  $('refundReset').onclick=()=>select(-1);
  $('refundExport').onclick=()=>downloadCsv('退款类型汇总',[columns.concat('统计范围'),...totals.map(row=>row.map((v,i)=>
   i===2?fmt(v,'percent'):i>=4&&i<=7&&ok(v)?(v/100).toFixed(2):v).concat((complete?'已核对笔数及金额':'仅已采明细')+(state.match?'，关联筛选':'')))])
 }}
}

function renderTable(fields,list,onrow,initial=''){
 const size=25,t={sort:-1,asc:false,page:0,query:initial,rows:[]};tableData=t;
 const search=$('query');
 const checks=state.tab==='orderchecks',status=fields.findIndex(f=>f.t==='核验状态');
 const detailColumn=fields.map(({t},i)=>checks&&i>4&&!t.endsWith('差额（元）')&&t!=='平台补贴净额（元）'?' data-extra':'');
 if(checks){
  search.placeholder='输入完整订单号';
  search.setAttribute('aria-label','按完整订单号查询');
  $('showCheckDetails').onchange=e=>$('results').classList.toggle('all-columns',e.target.checked);
  for(const button of document.querySelectorAll('[data-check-status]'))button.onclick=()=>{
   state.checkStatus=button.dataset.checkStatus;
   const url=new URL(location.href);
   if(state.checkStatus)url.searchParams.set('checkStatus',state.checkStatus);
   else url.searchParams.delete('checkStatus');
   history.replaceState({},'',url);
   t.page=0;paint()
  }
 }
 function paint(){
  const q=t.query.toLowerCase().trim();
  if(checks){
   const sn=t.query.trim(),matches=sn?list.filter(x=>String(x.order??'')===sn):list;
   for(const button of document.querySelectorAll('[data-check-status]')){
    const key=button.dataset.checkStatus;
    button.setAttribute('aria-pressed',key===state.checkStatus);
    button.querySelector('b').textContent=fmt(key?matches.filter(x=>x.cells[status]===key).length:matches.length)+' 单'
   }
   t.rows=state.checkStatus?matches.filter(x=>x.cells[status]===state.checkStatus):matches.slice()
  }else t.rows=q?list.filter(x=>x.cells.join(' ').toLowerCase().includes(q)):list.slice();
  if($('analysisCount')){
   const linked=t.rows.filter(row=>row.order),orders=new Set(linked.map(row=>row.shop+'/'+row.order));
   $('analysisCount').textContent='已见 '+fmt(t.rows.length)+' 笔 · 关联 '+fmt(orders.size)+' 单'+(linked.length<t.rows.length?' · 未关联 '+fmt(t.rows.length-linked.length)+' 笔':'')
  }
  if(t.sort>=0)t.rows.sort((a,b)=>{const x=a.cells[t.sort],y=b.cells[t.sort];if(x==null||y==null)return Number(x==null)-Number(y==null);return (t.asc?1:-1)*(typeof x==='number'&&typeof y==='number'?x-y:String(x).localeCompare(String(y),'zh-CN',{numeric:true}))});
  $('heads').innerHTML='<tr>'+fields.map(({t:title,kind},j)=>`<th${detailColumn[j]} class="${kind==='text'?'left':''}" aria-sort="${t.sort===j?t.asc?'ascending':'descending':'none'}"><button data-sort="${j}">${esc(title)}<span class="faint">${t.sort===j?t.asc?'↑':'↓':'↕'}</span></button></th>`).join('')+'</tr>';
  const max=Math.ceil(t.rows.length/size)||1;t.page=Math.min(max-1,Math.max(0,t.page));
  const offset=t.page*size;
  $('body').innerHTML=t.rows.slice(offset,offset+size).map(({cells},i)=>`<tr data-row="${i+offset}" tabindex="0"${checks?' aria-expanded="false"':''}>`+fields.map(({kind,t:name},j)=>{
   const v=cells[j],title=display(v,kind),special=/状态|核验结果|核算进度/.test(name)&&title.length<14;
   const mobile=analysisTabs.has(state.tab)?' data-label="'+esc(name.replace(/（元）$/,''))+'"'+detailColumn[j]:'';
   return `<td${mobile} class="${kind==='text'?'left ':''}${v==null?'faint':typeof v==='number'&&v<0?'loss':''}" title="${esc(title)}">${special?chip(title,/待|差|未|失败|缺资料/.test(title)?'warn':/已核|通过|一致|正常|成功|已解释/.test(title)?'good':''):esc(title)}</td>`
  }).join('')+'</tr>').join('')||`<tr><td colspan="${fields.length}">${empty(q?'没有匹配项':'所选范围暂无记录',q?'试试其他关键词':'可以切换日期或查看数据健康')}</td></tr>`;
  $('pager').innerHTML=`<span>共 ${t.rows.length.toLocaleString('zh-CN')} 条</span><span class="spacer"></span><button id="prev" ${t.page===0?'disabled':''}>上一页</button>${t.page+1} / ${max}<button id="next" ${t.page+1>=max?'disabled':''}>下一页</button>`;
  $('prev').onclick=()=>{t.page--;paint()};$('next').onclick=()=>{t.page++;paint()};$('body').closest('.grid').scrollTop=0;$('download').disabled=!t.rows.length
 }
 function foldProof(){
  const selected=$('body').querySelector('[aria-expanded="true"]');
  selected?.setAttribute('aria-expanded','false');
  $('body').querySelector('.proof-row')?.remove();
  return selected
 }
 function showProof(tr,item,related){
  // Use the same cells and shop-scoped link targets as the full evidence dialog.
  const pairs=['买家实付','订单回款','平台优惠','券入账','对照本金','退款扣账','应退券','退券扣账','补贴汇入','补贴退回','平台补贴净额','对账编号'];
  const cell=name=>{
   const j=fields.findIndex(f=>f.t===name||f.t===name+'（元）');
   return j<0?'—':esc(display(item.cells[j],fields[j].kind))
  };
  const summary=pairs.map(name=>`<div><dt>${name}</dt><dd>${cell(name)}</dd></div>`).join('');
  const links=related.map(([id,text])=>`<button class="text" id="${id}">${text}</button>`).join('');
  if(!$('dialog').open)$('details').replaceChildren();
  tr.setAttribute('aria-expanded','true');
  tr.insertAdjacentHTML('afterend',`<tr class="proof-row"><td colspan="${fields.length}">
    <div class="proof-fold"><div class="proof-inner"><div class="proof-info">
     <div class="row"><b>${cell('核对建议')}</b><span class="spacer"></span><button id="fullProof">全部凭据 ${icon('right')}</button></div>
     <dl>${summary}</dl>
     <p>平台优惠、券入账与平台补贴分列，活动归属待核。关联查询仅看本店近 90 天。</p>
     <div class="row">${links}</div>
    </div></div></div></td></tr>`);
  $('fullProof').onclick=()=>{tr.focus({preventScroll:true});openRow(tr,true)};
  for(const [id,,page,key,patch] of related)$(id).onclick=()=>go(page,key,patch)
 }
 function openRow(tr,full=false){
  const idx=Number(tr.dataset.row),item=t.rows[idx];
  if(onrow)return onrow(item);
  if(checks&&foldProof()===tr&&!full)return;
  const label=state.tab&&tabs[state.page]?.[state.tab]||'明细';
  const facts=fields.map(({t,kind},i)=>line(t,display(item.cells[i],kind)));
  if(checks&&fields.at(-1).t==='核对建议')facts.splice(5,0,facts.pop());
  let detail=facts.join('');
  const related=[],day=item.cells[1],scope={ids:[item.shop],lo:day,hi:day};
  const order={ids:[item.shop],sn:item.order,lo:shift(today(),-89),hi:today()};
  if(item.cause){
   const orders=[...new Set(item.cause.claims.map(r=>r[2]).filter(Boolean))];
   detail+='<h3>涉及订单</h3><div class="claim-orders">'+orders.map(sn=>`<button class="text" data-claim-order="${esc(sn)}">${esc(sn)} ›</button>`).join('')+'</div>'
  }
  if(state.tab==='profits')related.push(['dayProfit','核对当天差异','health','reconciliation',scope],['daySales','逐单对账','funds','orderchecks',scope]);
  if(state.tab==='refundstages')related.push(['stageLinks','查看退款明细','returns','refundlinks',{...scope,stage:item.cells[2]==='合计'?'':item.cells[2]}]);
  if(state.tab==='marketing')related.push(['marketingOrders','本日优惠订单','funds','subsidies',scope],['marketingFlows','本日补贴流水','funds','marketingflows',scope]);
  if(['marketing','refundstages','refundTrend','dailySales','payments','expenses'].includes(state.tab))related.push(['dayOrderChecks','当日逐单对账','funds','orderchecks',scope]);
  if(state.tab==='marketingflows'){
   const bid=item.cells[fields.findIndex(f=>f.t==='对账编号')];
   if(bid)related.push(['sourceFlow','查看原始流水','funds','cash',{...scope,bid}])
  }
  if(item.order&&!checks)related.push(['relatedOrderCheck','本单对账','funds','orderchecks',order]);
  if(item.order&&['refundlinks','marketingflows','subsidies','returns','orderchecks'].includes(state.tab)){
   related.push(['relatedOrder','查本单成交','sales','items',order]);
   if(state.tab!=='refundlinks')related.push(['relatedStages','查本单退款分类','returns','refundlinks',order]);
   if(state.tab!=='marketingflows')related.push(['relatedMarketing','查本单补贴流水','funds','marketingflows',order]);
   if(checks)related.push(['relatedCash','查本单流水','funds','cash',order])
  }
  if(state.tab==='returns')detail=note('本笔售后金额与买家实付单独比较。同单分次退款时，累计本金可能已退足，请查看本单退款分类。')+detail;
  if(checks)detail+=note('对照本金优先取已核本金。扣账未匹配且明确不含退券时，按售后金额对照。');
  if(related.length)detail='<div class="row">'+related.map(([id,text])=>'<button class="text" id="'+id+'">'+text+'</button>').join('')+'</div>'+detail;
  if(state.tab==='payments'||state.tab==='dailySales'){
   const day=byShop.get(item.shop)?.map.get(item.cells[1]),p=day?.payment;
   if(discountMatched(p))detail=note('日报 '+money(p.reportedAmount)+' − 商家营销优惠 '+money(p.marketingDiscount)+' = 支付明细 '+money(p.paidAmount)+'。核对后差额 ¥0.00。')+detail;
   else if(receiptsMatched(day))detail=note(p.reason+' 订单与回款差额 '+money(p.receiptDelta)+'。')+detail;
   else if(p?.amountDelta)detail=note((p.orderDelta===0?'支付单数相符。':'')+'按支付日汇总用户实付与平台优惠，减日报支付额后差 '+money(p.amountDelta)+'。差额不入账。'+(p.reason||'原因待核。'))+detail
  }
  if(state.tab==='ads'){
   const day=byShop.get(item.shop)?.map.get(item.cells[1]);
   if(ok(day?.marketingSpend)&&ok(day?.settlementCoupons)&&ok(day?.adReport)){
    detail=note('总营销花费 '+money(day.marketingSpend)+' = 推广花费 '+money(day.adReport)+' + 结算券花费 '+money(day.settlementCoupons)+'。核算推广成本只取与账户对平的推广花费，结算券不重复扣减。')+detail
   }
  }
  if(item.order){
   const links=[['relatedPay','查本单回款','funds','receipts',order],['relatedRefund','查本单售后','returns','returns',order]];
   if(!checks)links.push(['relatedCash','查本单流水','funds','cash',order]);
   detail+='<div class="row">'+links.map(([id,text])=>'<button class="text" id="'+id+'">'+text+'</button>').join('')+'</div>';
   related.push(...links)
  }
  if(item.order)detail+=note('关联查询只看当前店铺，日期自动扩展到近 90 天，以便核对跨日记录。');
  if(state.tab==='dailySales')detail+='<button class="text" id="dayPayments">查看当日支付与成团</button>';
  if(state.tab==='refundTrend')detail+='<div class="row"><button class="text" id="dayAfter">本日售后</button><button class="text" id="dayCases">本日退款复核</button><button class="text" id="dayCash">本日售后资金</button></div>';
  const gid=item.shop&&item.cells[fields.findIndex(c=>c.t==='商品ID')];
  const linked=[['sales','items','成交订单'],['products','goods','SKU 日报'],['traffic','traffic','商品流量'],['ads','adproducts','商品推广']].filter(([,k])=>k!==state.tab);
  if(gid)detail+='<div class="row crosslinks">'+linked.map(([,k,label])=>`<button class="text" id="product-${k}">${label}</button>`).join('')+'</div>';
  if(checks&&!full)return showProof(tr,item,related);
  dialog(label,detail);
  if(item.cause)for(const button of $('details').querySelectorAll('[data-claim-order]')){
   button.onclick=()=>go('returns','returns',{ids:[item.shop],sn:button.dataset.claimOrder})
  }
  for(const [id,,page,key,patch] of related)$(id).onclick=()=>go(page,key,patch);
  if(gid)for(const [page,key] of linked)$('product-'+key).onclick=()=>go(page,key,{gid,ids:[item.shop]});
  if(state.tab==='care')reviewForm(item);
  if(state.tab==='dailySales')$('dayPayments').onclick=()=>go('sales','payments',{ids:[item.shop],lo:item.cells[1],hi:item.cells[1]});
  if(state.tab==='refundTrend')for(const [id,key] of [['dayAfter','returns'],['dayCases','exceptions'],['dayCash','refundCash']]){
   $(id).onclick=()=>go('returns',key,{ids:[item.shop],lo:item.cells[1],hi:item.cells[1]})
  }
  if(item.service)purposeForm(item);
 }
 $('heads').onclick=e=>{const btn=e.target.closest('button[data-sort]');if(!btn)return;const n=Number(btn.dataset.sort);t.asc=n===t.sort?!t.asc:false;t.sort=n;t.page=0;paint()};
 $('body').onclick=e=>{const tr=e.target.closest('[data-row]');if(tr)openRow(tr)};
 $('body').onkeydown=e=>{
  if(checks&&e.key==='Escape')foldProof()?.focus();
  if((e.key==='Enter'||(checks&&e.key===' '))&&e.target.matches('tr[data-row]')){e.preventDefault();openRow(e.target)}
 };
 if(search){search.value=initial;search.oninput=()=>{t.page=0;t.query=search.value;paint()}}
 $('download').onclick=()=>{
  const output=[fields.map(f=>f.t),...t.rows.map(x=>x.cells.map((v,i)=>fields[i].kind==='money'&&ok(v)?(v/100).toFixed(2):fields[i].kind==='percent'&&ok(v)?(100*v).toFixed(2)+'%':v))];
  downloadCsv(tabs[state.page]?.[state.tab]||'汇总',output)
 };
 paint()
}

const dailyViews={
 attribution:['日期 花费¥ 推广交易额¥ 投产倍 推广净交易额¥ 净投产倍 结算交易额¥ 成交笔数 净成交笔数 点击量 曝光量 点击率% 已分配花费¥ 未分配花费¥ 核验','day spend adRevenue adROI adNet netROI adSettled adOrders adNetOrders clicks views ctr adAssigned unassigned adStatus'],
 dailySales:['日期 日报支付额¥ 支付单数 成交单数 订单实收¥ 支付买家 支付单均¥ 成功退款¥ 日报依据 支付核验状态 明细支付单数 支付单数差额 按支付时间订单合计¥ 明细减日报¥ 商家营销优惠¥ 营销核对后差额¥ 逐单回款差额¥','day gmv reportedOrders detailOrders income buyers aov success tradeBasis payment.status payment.paidOrders payment.orderDelta payment.paidAmount payment.amountDelta payment.marketingDiscount payment.remainingDelta payment.receiptDelta'],
 trend:['日期 访客数 浏览量 支付买家 支付转化率% 支付单数 支付金额¥','day uv pv buyers convert reportedOrders gmv'],
 profits:['日期 订单实收¥ 核算退款¥ 推广消耗¥ 平台费用¥ 其他扣款¥ 申诉补回¥ 回收价值¥ 售后额外成本¥ 扣成本前余额¥ 商品成本¥ 经营利润¥ 核算状态 其中消费者体验提升计划¥ 平台补贴汇入¥ 退款中冲减应收¥','day income refund spend fee otherGross cashback recovery extra beforeCost cost profit reason experienceFee subsidy receivableRefund'],
 refundTrend:['日期 退款单数 成功退款¥ 核算退款¥ 已核扣账¥ 待核扣账笔数 关联退券¥ 成功退款依据 日报成功退款¥ 日报退款单数 售后成功金额¥ 明细退款订单数 成功售后笔数 流水号未分配笔数 资金日退款本金¥ 资金日退券¥ 售后补偿支出¥ 其中运费补偿¥ 申诉补回¥ 待分配退券涉及笔数 资金日退券中整单退券¥ 退款中冲减应收¥','day refundOrders success refund debited refundPending refundCoupon refundBasis reportedRefund reportedRefundOrders detailRefund detailRefundOrders refundCases refundUnallocated cashRefund cashRefundCoupon serviceDebit shippingCompensation cashback unallocatedCouponCases orderCouponCash receivableRefund']
};
const fullSet=new Set(['top','variants','goods','products','orderMargin','costGaps','causes','skuReturns','items','campaigns','adproducts','economics','traffic']);
function fullRows(d,k,daily){
 const active=d.items.rows.filter(r=>between(r[0])),returns=d.returns.rows;
 const supplements=new Set(d.items.supplements||[]);
 function physicalUnits(rows){
  const goods=rows.filter(r=>!supplements.has(r[1]));
  return goods.length?add(goods,6):null
 }
 const success=returns.filter(r=>r[10]==='退款成功'&&r[16]);
 const accrued=r=>Number.isSafeInteger(r[20])&&r[20]>0&&r[14]===null&&r[15]===null?r[20]:0;
 const orderMargin=r=>r.length>19?r[19]:[10,11,14,15,16].every(j=>ok(r[j]))?r[10]-r[14]-r[15]-r[16]-r[11]:null;
 const names=new Map(d.catalog.rows);
 if(k==='items')return {fields:d.items.fields,rows:active.map(r=>supplements.has(r[1])?r.map((value,i)=>i===6?value+(d.items.denominations?.[r[2]]===100?' 元':' 分'):value):r)};
 if(['traffic','goods','products'].includes(k))return {fields:['日期','商品ID','商品名称',...d[k].fields.slice(2).map((label,i)=>k==='traffic'&&i===4?'成交日差异':label)],rows:d[k].rows.filter(r=>between(r[0])).map(r=>[r[0],r[1],names.get(String(r[1])),...r.slice(2)])};
 if(k==='campaigns')return {fields:[...d.campaigns.fields,'归因投产倍'],rows:d.campaigns.rows.filter(r=>between(r[0])).map(r=>[...r,ratio(r[5],r[4])])};
 const group=(rows,key)=>{const m=new Map();for(const r of rows){const id=key(r);if(!m.has(id))m.set(id,[]);m.get(id).push(r)}return m};
 const add=(rows,i)=>sum(rows.map(r=>r[i]));
 if(k==='adproducts')return {fields:[...d.adproducts.fields,'归因投产倍','净投产倍','点击率%','每次点击费用¥'],rows:d.adproducts.rows.filter(r=>between(r[0])).map(r=>[...r,ratio(r[5],r[4]),ratio(r[6],r[4]),ratio(r[10],r[9]),ratio(r[4],r[10])])};
 if(k==='economics'){
  const marketed=group(d.adproducts.rows.filter(r=>between(r[0])),r=>r[1]);
  // A cross-product checkout is paid once. Its advertising can be known per
  // product even though its share of revenue, returns and costs is unknown.
  const parts=group((d.components?.rows||[]).filter(r=>between(r[0])),r=>r[1]);
  const mixed=new Set(),separate=[],rows=[];
  for(const order of active){
   const lines=parts.get(order[1])||[];
   if(order[2]||lines.length<2||lines.some(x=>!x[2]||x[0]!==order[0])||add(lines,6)!==order[6]){
    separate.push(order);continue
   }
   for(const line of lines)mixed.add(line[2])
  }
  const items=group(separate,r=>r[2]),byDay=group(active,r=>r[0]);
  const covered=period().length===daily.length&&daily.every(r=>r.adByProduct!=null);
  const ordersReady=separate.every(r=>r[2])&&daily.length===period().length&&daily.every(r=>{
   const sales=byDay.get(r.day)||[];
   return !r.available?.dealConflict&&ok(r.income)&&r.income===(sales.length?add(sales,10):0)
    &&sales.length===(r.detailOrders===undefined?r.orders:r.detailOrders)&&new Set(sales.map(x=>x[1])).size===sales.length
  });
  for(const gid of new Set([...items.keys(),...mixed,...marketed.keys()])){
   const ads=marketed.get(gid)||[],sales=items.get(gid)||[];
   if(!mixed.has(gid)&&!sales.length&&!ads.some(x=>x[4]>0||x[5]>0||x[9]>0))continue;
   const spend=covered&&gid?sum(daily.map(r=>Object.hasOwn(r.adByProduct,gid)?r.adByProduct[gid]:0)):null;
   const amount=!covered?null:ads.length?add(ads,6):0;
   const allocated=ordersReady&&!mixed.has(gid);
   const income=!allocated?null:sales.length?add(sales,10):0;
   const charged=!allocated?null:sales.length?sum(sales.map(x=>sum(accrued(x)?[accrued(x),x[16]]:[x[14],x[15],x[16]]))):0;
   const cost=!allocated?null:sales.length?add(sales,11):0;
   const loss=[income,charged,cost].every(ok)?income-charged-cost:null;
   const maxSpend=ok(loss)?Math.max(0,loss):null;
   const margin=ok(loss)&&ok(spend)?loss-spend:null;
   const status=mixed.has(gid)?'含跨商品整单，金额未分摊':!covered||!ok(spend)?'推广消耗或归属待核':!ok(income)?'订单待核':!ok(charged)?'售后待核':!ok(cost)?'缺商品成本':margin<0?'推广后毛利为负':'可核对';
   rows.push([gid?sales[0]?.[4]||names.get(gid)||ads[0]?.[2]||gid:'商品待核',gid,income,spend,amount,ratio(amount,spend),charged,cost,maxSpend,ratio(income,maxSpend),margin,status])
  }
  rows.sort((a,b)=>(b[3]??-1)-(a[3]??-1));
  return {fields:['商品名称','商品ID','订单实收¥','推广花费¥','推广净交易额¥','推广净投产倍','退款及售后净扣¥','商品成本¥','可承受推广费上限¥','保本实收投产倍','推广后毛利¥','核算状态'],rows}
 }
 const tail=success.filter(r=>between(r[16]));
 if(k==='causes'||k==='skuReturns'){
  const offset=refundOffset(d.returns);
  const groups=group(tail,r=>k==='causes'?String(r[11]||'').trim()||'原因未提供':r[3]||(r[18]==='多规格整单退款'?r[18]:'SKU 待核'));
  const unallocated=r=>!ok(r[7])&&String(r[14]||'').includes('同单退券待分配');
  return {fields:[k==='causes'?'售后原因':'SKU','成功退款笔数','订单数','售后金额¥','已核扣账¥','待核笔数','退券¥','整单退券涉及笔数','应收冲减¥'],rows:[...groups].map(([key,v])=>{
   const posted=v.filter(r=>!offset(r));
   return [key,v.length,new Set(v.map(r=>r[2])).size,add(v,5),add(posted,6),
    posted.filter(r=>!ok(r[6])||(!ok(r[7])&&!unallocated(r))).length,add(posted,7),v.filter(unallocated).length,sum(v.map(offset))]
  }).sort((a,b)=>b[1]-a[1])}
 }
 const perOrder=group(success,r=>r[2]),costs=active.filter(r=>!ok(r[11]));
 if(k==='costGaps')return {fields:['SKU','商品','规格','涉及件数','订单数','首单日期','最近成交日'],rows:[...group(costs,r=>JSON.stringify([r[2],r[3],r[5],r[3]?'':r[1]]))].map(([_,v])=>{
  const dates=v.map(r=>r[0]).sort();return [v[0][3]||(v[0][4]?.startsWith('整单 · ')||v[0][5]?.startsWith('整单 · ')?'整单 '+v[0][1]:'待补充'),v[0][4],supplements.has(v[0][1])?'补差价，请选择成本计法':v[0][5],physicalUnits(v),v.length,dates[0],dates.at(-1)]
 }).sort((a,b)=>b[3]-a[3])};
 if(k==='orderMargin')return {fields:['成交日','订单号','商品','订单实收¥','已关联退款扣账¥','退券¥','售后净成本¥','商品成本¥','商品毛利¥','核算说明','其中售后补偿¥','应收冲减¥'],
  rows:active.map(r=>[r[0],r[1],r[4],r[10],r[14],r[15],r[16],r[11],orderMargin(r),r[17],r[18],accrued(r)||null])};
 const groups=group(active,r=>!r[2]?'order:'+r[1]:k==='top'?r[2]:JSON.stringify([r[2],r[3]||r[5]]));
 const result=[];
 for(const [,rows] of groups){
  const r=rows[0],orderIds=new Set(rows.map(x=>x[1])),refunds=[...orderIds].flatMap(sn=>perOrder.get(sn)||[]);
  const posted=rows.filter(x=>!accrued(x));
  const charged=add(posted,14),coupon=add(posted,15),extra=add(rows,16),received=add(rows,10),cost=add(rows,11),claims=new Set(refunds.map(x=>x[2])).size;
  const margin=sum(rows.map(orderMargin));
  result.push([r[2]||r[4]?.startsWith('整单 · ')?r[4]:'商品待核',r[2],...(k==='top'?[]:[r[3],r[5]]),physicalUnits(rows),orderIds.size,received,claims,ratio(claims,orderIds.size),charged,coupon,extra,cost,sum(rows.map(accrued)),margin])
 }
 return {fields:['商品名称','商品ID',...(k==='top'?[]:['SKU','规格']),'成交件数','订单数','订单实收¥','关联退款单数','退款率%','已核退款扣账¥','退券¥','售后净成本¥','成本¥','应收冲减¥','商品毛利¥'],rows:result.sort((a,b)=>(b.at(-9)??-1)-(a.at(-9)??-1))}
}
async function tableFor(shop,key){
 const a=byShop.get(shop.id);
 if(!a)throw Error('部分店铺数据未能读取，请刷新后重试');
 const daily=a.days.filter(x=>between(x.day)).map(profitView);
 let f,rows,reviews,signatures,coverage,evidence,defaulted,zeroReturns,zeroReships;
 if(dailyViews[key]){
  const [labels,keys]=dailyViews[key];f=columns(labels);
  rows=daily.map(d=>{const x={...d,adROI:ratio(d.adRevenue,d.spend),netROI:ratio(d.adNet,d.spend),ctr:ratio(d.clicks,d.views),adStatus:d.adStatus||'待补采',aov:ratio(d.gmv,d.reportedOrders),convert:ratio(d.buyers,d.uv),reason:d.gaps.join('、')||(!ok(d.profit)?'待核算':d.estimated?'含预估':'已核算')};return keys.split(' ').map(k=>k.startsWith('payment.')?x.payment?.[k.slice(8)]:x[k])})
 }else if(key==='impact'){
  const raw=await detail(shop,'care'),groups=new Map();
  for(const row of raw.rows.filter(x=>between(x[0]))){
   const k=row[3]==='退货待核'?'退货或取回':row[3];
   if(!groups.has(k))groups.set(k,[]);
   groups.get(k).push(row)
  }
  f=columns('处理方式 笔数 商家扣账¥ 已核退券¥ 额外成本¥ 回收价值¥ 已核净支出¥ 待核或未分配笔数');
  rows=[...groups].map(([k,group])=>{
   const refund=k!=='补寄',review=['退货或取回','补寄'].includes(k);
   const net=group.map(x=>{
    const parts=[refund?x[5]:0,refund?x[6]:0,review?x[8]:0,review&&k!=='补寄'?x[7]:0];
    return parts.every(ok)&&!/待核|重新核对/.test(x[9])?parts[0]+parts[1]+parts[2]-parts[3]:null
   });
   const column=i=>sum(group.map(x=>x[i]));
   return [k,group.length,refund?column(5):null,refund?column(6):null,review?column(8):null,k==='退货或取回'?column(7):null,sum(net),net.filter(v=>!ok(v)).length]
  })
 }else if(key==='tasks'){
  f=columns('最近同步 同步状态 可用资金天数 日报天数 推广天数 流量天数 提示');
  rows=[[a.sync.finished?.slice(0,19).replace('T',' ')||'暂无记录',a.sync.busy?'同步中':a.sync.waiting?'待平台发布':a.sync.ok?'已完成':'部分待补',a.coverage.bills,a.coverage.trade,a.coverage.ad_account,a.coverage.traffic,a.sync.message]]
 }else{
  let tab;
  if(fullSet.has(key)){
   const items=await detail(shop,'items');
   if(key==='economics'&&(typeof a.snapshot!=='string'||!a.snapshot||a.snapshot!==items.snapshot)){
    throw Error('无法确认商品明细和推广汇总来自同一版本，请刷新看板后再核对商品盈亏。')
   }
   if(key==='causes'||key==='skuReturns'){
    if(!a.snapshot||a.snapshot!==items.snapshot)throw Error('售后明细与汇总版本不同，请刷新后再核对。');
    evidence=reasonEvidence(items,a.days)
   }
   tab=fullRows(items,key,daily);
   if(evidence){
    tab.fields.push('核验状态');
    for(const cells of tab.rows){
     if(!evidence.amounts)cells[4]=cells[6]=null;
     cells.push(!evidence.complete?'仅已采样本':!evidence.amounts?'扣账或分摊待核':'已核')
    }
   }
  }
  else{
   const raw=await detail(shop,['charges','refundCash'].includes(key)?'cash':key);
   if(key==='returns'&&(!a.snapshot||a.snapshot!==raw.snapshot))throw Error('售后明细与汇总版本不同，请刷新后再核对。');
   reviews=raw.serviceReviews;signatures=raw.signatures;coverage=raw.coverage;
   if(key==='care'){defaulted=new Set(raw.defaulted||[]);zeroReturns=raw.zeroReturns===true;zeroReships=raw.zeroReships===true}
   tab={fields:raw.fields,rows:raw.rows.filter(x=>(['history','aging','sources','stock'].includes(key)||between(key==='returns'&&x[10]==='退款成功'?x[16]||x[0]:x[0]))&&(key!=='refundCash'||['订单退款','退款退券','售后补偿','申诉补回'].includes(x[3]))&&(key!=='charges'||!['订单回款','优惠券补贴','订单退款'].includes(x[3])&&x[4]!==0))}
  }
  f=tab.fields.map(k=>k.endsWith('%')?col(k.slice(0,-1),'percent'):k.endsWith('倍')?col(k,'roi'):col(k));rows=tab.rows
 }
 const index=f.findIndex(c=>c.t==='订单号');
 if(key==='care')return {f:f.slice(0,-1),rows:rows.map(cells=>({shop:shop.id,order:cells[index],cells:[shop.label,...cells.slice(0,-1)],zeroReturns,zeroReships,defaulted:defaulted?.has(cells[1]),revision:cells.at(-1),signature:signatures?.[cells[1]]}))};
 if(key==='causes'){
  f.push(col('本店成功退款笔数占比','percent'),col('上期同原因笔数'),col('高频 SKU'),col('建议核对','text'));
  return {f,evidence,rows:rows.map(cells=>{
   const cause=evidence.result.get(cells[0]);
   return {shop:shop.id,cause,cells:[shop.label,...cells,cause.share,cause.previous,cause.sku,cause.advice]}
  })}
 }
 return {f,coverage,rows:rows.map(cells=>({shop:shop.id,order:index>=0?cells[index]:null,service:reviews&&Object.hasOwn(reviews,cells[8])?reviews[cells[8]]:null,cells:[shop.label,...cells]}))}
}
const messages={
 refundstages:'按退款成功时的发货、收货状态分类。卡片展示退款笔数和售后金额。订单数在同店同日去重，跨日或跨类不能直接相加。点击分类查看明细。',
 refundlinks:'按退款成功时间累计同单已核本金。发货后分次退款，累计退足买家实付时，该笔归为全额。退券另列，原单及同单金额不能重复相加。',
 orderchecks:'系统按成交日逐单核对。跨期回款按本期首次相关业务日显示，不重复计入销售。待发布、待回款和待日终由后续同步自动复核。差额为流水金额减对照金额，补贴单列。',
 marketing:'订单平台优惠已含在成交实收中。券和平台补贴按入账日统计，退券和退回列为正数。三项不相加，具体活动归属待核。',
 marketingflows:'按入账日列示，收入为正，扣回为负。在商家后台「对账中心 → 货款明细导出」按入账时间和订单号核对「平台补贴-补贴汇入」「交易收入-优惠券结算」等业务描述。缺少活动凭据时不归入具体活动。',
 payments:'支付明细按支付日汇总买家实付与平台优惠，日报保留平台原值。逐单回款已核表示买家回款与券入账逐笔等于成交实收，统计差异不入账。',
 dailySales:'支付单均按日报支付金额除以支付单数。订单实收按成交日归集。点击日期可查看该店当日支付与成团核对。',
 ordercoupons:'按退券资金发生日列示。该笔退券已核实到订单，无法唯一分配至某一笔售后。已在资金日和订单毛利中各按对应口径扣一次，请勿重复扣减。',
 exceptions:'按退款完成日列出未匹配和金额已核但流水编号未分配的记录。点击一笔查看核验说明和同单资金流水。当日待结扣账仅作线索。',
 refundCash:'所选资金发生日内的退款、退券、售后补偿和申诉补回。支出为负，收入为正。点击一笔可查同单售后。未结日流水仅供核对。',
 stock:'显示最新库存快照，不随历史日期回溯。近 30 天销量为商品级数据，同款各规格不能重复相加。单买和拼团均为标价，实际到手价请查订单。',
 traffic:'支付日差异为同日同商品的订单支付件数减平台支付件数。成交日差异为订单成交件数减平台支付件数，跨日成团或未成交退款均可能产生差额。仅按核实的支付日判断是否一致。平台逐步积累近 30 天的商品流量，未披露的数据留空，商品访客不能相加作为店铺独立访客。',
 refundTrend:'成功退款和退款单数优先取平台日报，缺项时分别显示已采售后明细。同一订单每天只计一单，多次成功退款分别计笔。本金与退券按退款完成日核对，补偿支出及申诉补回按资金日统计。',
 impact:'按售后核算日汇总商家退款本金、退券及额外成本，减回收价值。按单扣取的补偿另见费用日报与订单核算。组内有未核项时不汇总净支出。',
 goods:'销售件数按成交日汇总，涉及退款的件数和金额按退款完成日汇总。售后金额取平台记录，商家承担额请查售后明细。',
 products:'按商品和日期汇总。销售按成交日、退款按退款完成日统计。点击商品可查看同期 SKU、流量和推广。',
 subsidies:'按成交日核对买家实付和平台优惠，分别匹配订单回款与优惠券入账。已含在订单实收中的优惠不重复计入收入。退款与退券另列。',
 fundchanges:'比较同一店铺相邻有效快照，按限制原因汇总。采集时间只表示何时观察到变化。金额未披露时留空，“本次未见”仍需在平台核实是否解除。',
 aging:'固定核对最近 90 天。仅列未见全额回款的订单，按成交日至今天计算账龄。退款订单另列，未确认的资金扣账不作实收冲减。',sources:'按近 89 个已结束经营日计算覆盖，记录时间为北京时间。历史资金与实时资金权限分别显示，成本暂缺会影响利润核算。',
 attribution:'推广交易额与净交易额取自官方推广分天报表，平台归因可能随退款变化。列表快照仅反映采集时可见的计划。',adproducts:'官方报表按日期和推广商品列示。全店托管不提供逐件分摊的花费，相关花费和单品投产比保留为空。',economics:'按成交日归集商品实收，扣同单退款、退券、售后净成本和商品成本，得到可承受推广费上限。保本实收投产倍数按实收除以上限，未分摊店铺级费用。跨商品整单无法分开实收时，只展示涉及商品的推广数据，整单毛利见订单明细。',
 care:'按核算日归集。未核实的补寄暂按申请日提示。管理员点击退货或补寄记录可确认回收价值和额外成本，平台退款与退券已单独计算。',expenses:'流水按资金发生日列示，支出为负，收入为正。售后补偿已含运费补偿。其他经营净扣款含消费者体验提升计划及售后额外成本，已冲抵平台补贴汇入、申诉补回和回收价值。',
 top:'按成交日归集订单，关联同单已采到的成功退款扣账。毛利未扣推广及店铺公共费用，缺成本或扣款凭证时留空。跨商品整单单独列示，金额仅计一次。',variants:'多规格一起购买的订单单列，按整单计金额，不分摊到各 SKU。退款按原订单关联，未分摊店铺级推广支出。',orderMargin:'按成交日核算订单已知收入、成本和已关联退款。售后净成本含按单扣取的补偿和额外成本，减回收价值。申诉补回只在店铺利润按入账日冲抵。',profits:'其他扣款含消费者体验提升计划，扣成本前余额已冲抵平台补贴汇入、申诉补回和已确认的回收价值，尚未扣除商品成本。资料不全时经营利润保持待核算。',costGaps:'按成交日期检查当时有效的成本。没有成本记录的规格保留待核，不按零计算。',ads:'推广账户与分天报表分别列示。充值不计消耗，返款与冲正单列。',campaigns:'只列平台提供的推广计划明细。归因投产倍数使用计划成交额除以该计划消耗，明细汇总可能与账户总消耗不同。',returns:'按退款完成日统计，未完成的售后按申请日列示。「部分退款」只比较本笔售后金额与实付，同单累计是否退足见退款分类。商家实扣和退券分列。',causes:'按退款完成日分组，同单多次售后分别计笔。本金和退券分别核对，各项有未核记录时对应合计留空。',receipts:'按资金入账日查看回款，优惠券单独列示。回款已计入原成交日的订单实收，不重复计入营业额。',pending:'按成交日筛选待核回款订单。报表实收与已到账差额仅供核对，不代表平台官方待结算余额。',evidence:'只有明细相互印证的无成交或无成功退款日才补零。原始空值保留，无访客时转化率不适用。',daily:'核心核验检查已采数据，成本和利润请另看利润分析。点击某行查看详细原因。',tasks:'每日 05:00 依次同步各店，05:30 和 06:45 只复查有缺项的交易与流量，11:35 再核推广账户等延迟数据。下方展示最近一次任务状态。',cash:'按账单发生日统计。按订单号追踪到账、扣费与退券。管理员可点击用途待核的服务消费，依据凭证确认用途或撤销。'
};
function profitHolds({pending,verified,unit}){
 // Use the same closed shop/date pairs as the profit card. Multiple reasons
 // on a day and a core warning on a confirmed profit are different cases.
 const needsData=({row})=>row?.audit!=='核心核验通过';
 const shared=pending.filter(needsData),extra=pending.filter(x=>!needsData(x));
 const separate=verified.filter(x=>x.row.audit&&needsData(x));
 const count=rows=>rows.length+' '+unit;
 let headline=pending.length?count(pending)+(unit==='天'?'':'的')+'利润待核算':'';
 if(shared.length){
  const label=shared.every(({row})=>row?.audit?.includes('退款'))?'退款':'基础数据';
  headline+='，'+(extra.length?'其中 '+count(shared):shared.length>1?'均有':'')+label+'待核验';
 }
 if(extra.length){
  const reasons=profitReasons(extra);
  const label=reasons.length===1?reasons[0][0]:'多项核算资料';
  headline+=shared.length?'，另 '+count(extra)+label+'待确认':'，涉及'+label;
 }
 if(headline)headline+='。';
 if(separate.length)headline+=(pending.length?'另有 ':'')+count(separate)+'的明细待核验，不影响已确认利润。';
 return headline
}
function dayBanner(a){
 const list=chosen(),bad=list.filter(s=>!byShop.has(s.id));
 const scopeRows=slice();
 const pending=scopeRows.filter(x=>!x||x.audit!=='核心核验通过');
 const cn=new Date(Date.now()+8*3600000),minutes=cn.getUTCHours()*60+cn.getUTCMinutes();
 const hasY=between(shift(today(),-1)),early=minutes<300&&hasY;
 const adPending=hasY&&minutes<695&&list.some(s=>{
  const status=byShop.get(s.id)?.map.get(shift(today(),-1))?.adStatus;
  return status==='分天报表，待账户复核'||status?.includes('待 11:35 复核');
 });
 const syncing=list.filter(s=>byShop.get(s.id)?.sync?.busy).length;
 const overview=a.profitScope?profitHolds(a.profitScope):'';
 const warning=a.profitScope?overview:pending.length?'当前范围有 '+pending.length+(list.length===1?' 天':' 条店铺日报')+'的基础数据待核验，缺失的指标保留为空。':'';
 const alert=bad.length?'部分店铺暂时无法读取，已暂停合计。':syncing?syncing+' 家店铺正在同步。数据可能继续变化，完成后会自动检查更新。':early&&!ok(a.gmv)?'昨日日报通常在凌晨 03:00 后更新，05:00 开始采集。先展示已采到的订单实收。':adPending?'昨日推广消耗取自官方分天报表，11:35 将再次核对推广账户。':warning||(state.hi===today()?'今天尚未结账，数据将随采集更新。':'');
 const reportOnly=scopeRows.filter(d=>d?.orderSource==='交易日报');
 const split=scopeRows.filter(d=>d?.orderSource==='支付与成交分列').length;
 function datesFor(rows){
  if(list.length>1)return rows.length+' 条店铺日报';
  const dates=rows.map(r=>r.day).sort(),first=dates[0],last=dates.at(-1);
  if(rows.length===1)return first;
  return days(first,last).length===rows.length?first+' 至 '+last+' 共 '+rows.length+' 天':rows.length+' 天'
 }
 const reportIssue=list.length===1?byShop.get(list[0].id)?.orderExportIssue:'';
 const gap=reportOnly.length?(reportIssue?reportIssue+' ':'')+datesFor(reportOnly)+'只有支付日报。系统将补采订单明细，这些日期的实收、成本和利润暂不合计。':'';
 const tip=bad.length||syncing?alert:gap|| (split?'有 '+split+(list.length===1?' 天':' 条店铺日报')+'的支付单数与成交单数不同，系统将按支付和成团时间复核。':alert);
 const diff=!bad.length&&!syncing&&paymentDifferences();
 const openPayments=diff&&(state.page==='sales'||!diff.verified&&state.page!=='profit');
 const message=openPayments?diff.message:tip;
 const gaps=state.page==='profit'&&state.tab==='profits'&&!bad.length&&!syncing&&!openPayments&&!adPending&&!reportOnly.length&&!split?a.profitScope.pending:[];
 const overviewReview=!gaps.length&&overview&&message===overview&&a.profitScope.pending.length;
 if(overviewReview||gaps.length){
  const {day,reasons}=gaps[0]||{};
  const headline=overviewReview?overview:gaps.length===1?day.slice(5)+' 利润待核 · '+reasons[0]+(reasons.length>1?'，另有 '+(reasons.length-1)+' 项':''):
   gaps.length+' '+a.profitScope.unit+'尚未计入利润，'+(a.profitScope.reasons.length===1?'涉及'+a.profitScope.reasons[0][0]+'。':'下方已按原因归类。');
  $('info').innerHTML=`<div class="banner">${icon('alert')}<span>${esc(headline)}</span><button class="text" id="seeProfitGaps">查看原因${icon('right')}</button></div>`;
  $('seeProfitGaps').onclick=()=>{
   const review=$('profitReview');
   if(review)review.scrollIntoView({block:'start'});
   else go('profit','profits')
  }
 }else{
  $('info').innerHTML=message?`<div class="banner${openPayments&&diff.verified?' balanced':''}">${icon(openPayments&&diff.verified?'check':'alert')}<span>${esc(message)}</span>${openPayments?"<button class='text' id='showPayments' aria-controls='paymentDetails' aria-expanded='false'>查看核验依据</button>":drill('查看详情','health')}</div>`:''
 }
 if(openPayments){
  $('info').insertAdjacentHTML('beforeend',paymentDetails(diff));
  $('showPayments').onclick=()=>{
   const panel=$('paymentDetails'),button=$('showPayments');
   panel.hidden=!panel.hidden;
   button.setAttribute('aria-expanded',String(!panel.hidden));
   button.textContent=panel.hidden?'查看核验依据':'收起核验依据'
  }
 }
 $('notice').classList.toggle('dot',!!alert||!!gaps.length||list.some(s=>byShop.get(s.id)?.signals.length))
}
function comparison(a,prev){
 const tab=state.tab;
 const options=tabs.compare;
 const tabsView='<div class="tabs" aria-label="对比维度">'+Object.entries(options).map(([k,v])=>`<button class="${tab===k?'active':''}" data-go="compare" data-tab="${k}">${v}</button>`).join('')+
  '<a class="btn" href="'+esc(href('operator','market'))+'#op-match">同行与相近 SKU</a></div>';
 const begin=shift(state.lo,-period().length),end=shift(state.lo,-1);
 const explain={
  comparison:'各店按同一日期范围比较。点击一行查看该店交易日报。',
  vsPrior:'对照期间为 '+begin+' 至 '+end+'。数据不齐、上期为零或涉及尚未结束的今天时不计算增幅。',
  quietAds:'仅列推广账户和分天报表金额一致、有消耗且归因净交易额为零的日期。点击查看当日商品推广。后续退款可能改变归因结果。',
  negative:'列出已核算利润为负、或扣除商品成本前余额已为负的日期。退款与费用按各自发生日归集，点击查看当日拆解。'
 };
 const labels={
  comparison:'店铺 支付金额¥ 订单实收¥ 支付单数 成交单数 访客数 支付转化率% 推广占比% 退款金额¥ 订单实收投产倍 经营利润¥ 实收状态 利润状态 已有利润天数 选期天数 最近同步时间',
  vsPrior:'店铺 本期实收¥ 上期实收¥ 实收环比% 本期成交 上期成交 成交环比% 本期推广¥ 上期推广¥ 推广环比% 本期退款¥ 上期退款¥ 退款环比% 本期实收状态 上期实收状态 最近同步时间',
  quietAds:'店铺 日期 推广花费¥ 点击量 归因订单 归因交易额¥ 归因净交易额¥ 全店实收¥',
  negative:'店铺 日期 订单实收¥ 核算退款¥ 推广消耗¥ 平台费用¥ 其他净扣¥ 扣商品成本前余额¥ 经营利润¥'
 };
 const change=(x,y)=>state.hi<today()&&ok(x)&&ok(y)&&y>0?(x-y)/y:null;
 const rows=[];
 for(const shop of chosen()){
  const x=summary([shop]),prior=summary([shop],begin,end);
  const add=cells=>rows.push({shop:shop.id,cells:[shop.label,...cells]});
  const report=byShop.get(shop.id),stamp=report?.sync?.finished||report?.stamp||'未知';
  const incomeStatus=s=>!ok(s.income)?'待核':s.incomeEstimated?'含预估':'已核实';
  if(tab==='comparison'){
   const days=slice([shop]);
   add([x.gmv,x.income,x.orders,x.detailOrders,x.uv,x.convert,x.share,x.success,x.roas,x.profit,
    incomeStatus(x),!ok(x.profit)?'待核算':x.estimated?'含预估':'已核算',
    days.filter(d=>ok(d?.profit)).length,days.length,stamp])
  }else if(tab==='vsPrior')add([...['income','detailOrders','spend','success'].flatMap(k=>[x[k],prior[k],change(x[k],prior[k])]),
    incomeStatus(x),incomeStatus(prior),stamp]);
  else for(const r of slice([shop])){
   if(!r||r.day>=today())continue;
   if(tab==='quietAds'&&r.spentWithoutNet)add([r.day,r.spend,r.clicks,r.adOrders,r.adRevenue,r.adNet,r.income]);
   if(tab==='negative'&&!r.incomeEstimated&&(r.profit<0||r.beforeCost<0))add([r.day,r.income,r.refund,r.spend,r.fee,r.other,r.beforeCost,r.profit])
  }
 }
 const byDay=['negative','quietAds'].includes(tab);
 if(byDay)rows.sort((x,y)=>y.cells[1].localeCompare(x.cells[1]));
 $('view').innerHTML=`<div class="split">${trendPanel()}${secondary(a)}</div>`+
   metrics(['income','orders','spend','success','profit'],a,prev)+tabsView+note(explain[tab])+tableUI(options[tab],false);
 focusTab($('view'));mountTrend();
 renderTable(columns(labels[tab]),rows,item=>{
  const scope={ids:[item.shop]};
  if(byDay)scope.lo=scope.hi=item.cells[1];
  if(tab==='quietAds')return go('ads','adproducts',scope);
  if(tab==='negative')return go('profit','profits',scope);
  go('sales','dailySales',scope)
 })
}
// The server certifies each closed day. An absent result never grants access
// to a partial period, even while replacing an earlier generation of reports.
const homeFields=['gmv','profit','reportedOrders','spend','success','income','detailOrders',
 'cost','refund','fee','other','cash','cashback','buyers','uv','pv'];
function releasedDays(report){
 const h=report.home;
 if(h?.version!==1||!Array.isArray(h.ready)||!h.blocked||!report.snapshot||
    report.map.size!==report.days.length||report.sync?.busy)return new Set();
 const ready=new Set(h.ready);
 if(ready.size!==h.ready.length)return new Set();
 for(const day of ready){
  const r=report.map.get(day);
  if(!r||day>=report.today||Object.hasOwn(h.blocked,day)||r.profitConfirmed!==true||
     r.estimated||r.incomeEstimated||r.audit!=='核心核验通过'||r.gaps?.length!==0||
     r.accounting?.state!=='verified'||r.accounting.replay!=='verified'||r.accounting.stops?.length!==0||
     !['direct','discount','settlement'].includes(r.accounting.paymentBasis)||
     (r.accounting.paymentBasis==='settlement'&&!receiptsMatched(r))||
     homeFields.some(k=>!Number.isSafeInteger(r[k])))ready.delete(day)
 }
 return ready
}
function homeReady(lo,hi,list=chosen()){
 if(state.invalidPeriod||!serverDay||hi>=serverDay||lo>hi||!list.length)return false;
 const dates=days(lo,hi),totals=homeFields.map(()=>0);
 return dates.length>0&&list.every(s=>{
  const report=byShop.get(s.id);
  if(s.syncBusy||report?.today!==serverDay)return false;
  return dates.every(d=>{
   if(!report.released.has(d))return false;
   const row=report.map.get(d);
   // Refuse a total outside the range of exact JS integers, including
   // intermediate shop subtotals which might later cancel one another.
   return homeFields.every((k,i)=>Number.isSafeInteger(totals[i]+=Math.abs(row[k])))
  })
 })
}
function latestReport(span){
 // Only a contiguous interval shared by all selected shops can be offered.
 const first=shift(today(),-89);
 let count=0;
 for(let d=state.hi;d>=first;d=shift(d,-1)){
  count=homeReady(d,d)?count+1:0;
  if(count>=span&&homeReady(d,shift(d,span-1)))return {lo:d,hi:shift(d,span-1)}
 }
}
function homeNotice(){
 const shops=chosen(),selected=period();
 const hasCode=(s,code)=>selected.some(d=>byShop.get(s.id)?.home?.blocked?.[d]?.includes(code));
 const cost=shops.find(s=>hasCode(s,'owner.cost')||hasCode(s,'owner.orderCost'));
 const auth=shops.some(s=>byShop.get(s.id)?.needsLogin);
 const owner=state.role==='owner',busy=shops.some(s=>s.syncBusy||byShop.get(s.id)?.sync?.busy);
 let title='经营报表准备中',text='所选日期的交易和收支全部确认后，这里会自动显示完整报表。',action='';
 if(shops.some(s=>!byShop.has(s.id))){
  title='暂时无法读取报表';text='请稍后刷新。所有选中店铺的数据到齐后才会展示合计。'
 }else if(busy){
  title='正在更新经营报表';text='同步结束后，系统会检查整段数据并更新报表。'
 }else if(auth){
  title='店铺需要重新授权';text=owner?'授权后可继续获取平台报表。':'请联系店铺管理员恢复授权。';
  if(owner)action='<a class="btn primary" href="/accounts/manage">重新授权</a>'
 }else if(cost){
  title='还需要商品成本';
  text=owner?cost.label+' 的商品成本尚未填全，保存成本后系统会重新计算利润。':'店铺管理员录入商品成本后，系统会重新计算利润。';
  if(owner)action='<button class="primary" id="enterCosts">填写成本</button>'
 }else if(state.hi===today()){
  title='今天的交易还在进行中';text='平台发布日终数据后，系统会生成完整报表。现在可以查看实时订单。';
  action='<button class="primary" data-go="sales" data-tab="items">查看实时订单</button>'
 }
 return {title,text,action,cost,orderCost:cost&&hasCode(cost,'owner.orderCost')}
}
function prepareHome(){
 $('info').replaceChildren();
 tableData=null;
 if(homeReady(state.lo,state.hi))return true;
 const notice=homeNotice(),q=new URLSearchParams(location.search);
 const latest=latestReport(period().length)||latestReport(1);
 // On an undated landing page the date selector, links and table all move
 // together. Explicit customer selections are never changed automatically.
 const fallback=latest&&!q.has('from')&&!q.has('to')&&state.lo===state.hi&&state.hi===shift(today(),-1);
 if(fallback){
  state.lo=state.hi=latest.hi;
  navigation()
 }
 const range=latest&&(latest.lo===latest.hi?latest.hi:latest.lo+' 至 '+
  (latest.lo.slice(0,4)===latest.hi.slice(0,4)?latest.hi.slice(5):latest.hi));
 const previous=latest&&!fallback?'<button id="lastComplete">查看 '+range+' 完整报表</button>':'';
 const actions='<div class="release-actions">'+notice.action+previous+'<button id="refreshReport">'+icon('sync')+'刷新报表</button></div>';
 if(fallback){
  $('info').innerHTML='<div class="release-strip" role="status"><span>昨日报表尚未生成，当前展示 '+latest.hi+' 完整报表。</span>'+actions+'</div>'
 }else{
  $('view').innerHTML='<section class="panel release-panel" role="status">'+icon('calendar')+
   '<h2>'+esc(notice.title)+'</h2><p>'+esc(notice.text)+'</p>'+actions+'</section>'
 }
 if($('enterCosts'))$('enterCosts').onclick=()=>go('costs',notice.orderCost?'orders':'missing',{ids:[notice.cost.id]});
 if($('lastComplete'))$('lastComplete').onclick=()=>go('home','',latest);
 $('refreshReport').onclick=()=>load();
 return !!fallback
}
function home(){
 if(!prepareHome())return;
 const from=shift(state.lo,-period().length),to=shift(state.lo,-1);
 const a=summary(),prev=homeReady(from,to)?summary(chosen(),from,to):{};
 const cards=metrics(['gmv','profit','orders','spend','success'],a,prev);
 $('view').innerHTML=(window.OrbitScene?.hero(cards)||cards)+
   `<div class="split">${trendPanel()}${secondary(a)}</div>`+
   tableUI('店铺经营明细',false)+
   `<div class="dual">${panel('资金变动',line('货款到账（按入账日）',money(a.cash))+line('平台净费用',money(a.fee))+line('申诉补回（已冲抵扣款）',money(a.cashback)),drill('查回款','funds'))}${panel('交易质量',line('访客数（逐日合计）',fmt(a.uv))+line('支付转化率',a.uv?fmt(a.convert,'percent'):'无访客')+line('推广费用占比',a.income?fmt(a.share,'percent'):'无实收'),drill('查流量','traffic'))}</div>`;
 window.OrbitScene?.mount();
 mountTrend();
 const fields=columns('店铺 支付金额¥ 订单实收¥ 支付单数 成交单数 推广消耗¥ 成功退款¥ 经营利润¥');
 renderTable(fields,shopRows(),item=>go('sales','dailySales',{ids:[item.shop]}))
}
function healthTop(){
 const count=chosen().length*89;
 return panel('近 89 个已结束经营日',`<div class="mix">${[['订单报表','orders'],['售后记录','refunds'],['资金账单','bills'],['交易日报','trade'],['推广账户','ad_account'],['推广效果','ad_performance'],['推广商品','ad_products'],['流量趋势','traffic']].map(([l,k])=>{
 const n=sum(chosen().map(s=>byShop.get(s.id)?.coverage[k]));
 return `<div class="rank"><label>${l}<b>${n??'—'} / ${count}</b></label><div class="bar"><i style="width:${n?100*n/count:0}%"></i></div></div>`
 }).join('')}</div>`,drill('同步记录','tasks'))
}
function healthIssues(expand=false){
 const rows=[];
 for(const shop of chosen()){
  const a=byShop.get(shop.id);
  if(!a)rows.push({shop,title:'店铺数据暂不可用',why:'请检查同步记录',page:'tasks',tab:'history',severity:'loss'});
  for(const x of a?.signals||[])rows.push({shop,...x})
 }
 const order={loss:0,warn:1,neutral:2};
 rows.sort((a,b)=>order[a.severity]-order[b.severity]);
 const auth=state.role==='owner'&&chosen().some(s=>byShop.get(s.id)?.needsLogin);
 const list=expand?rows:rows.slice(0,4);
 const entries=list.map(x=>{
  const dest=href(x.page,x.tab,{view:x.query,lo:x.lo||shift(today(),-89),hi:x.hi||today(),ids:[x.shop.id]});
  return `<a class="issue ${x.severity}" href="${esc(dest)}#report"><span class="marker"></span><div><b>${esc(x.title)}</b><small>${esc(x.shop.label)} · ${esc(x.why)}</small></div>${icon('right')}</a>`
 }).join('');
 const blocked=chosen().filter(s=>byShop.get(s.id)?.onlineDenied);
 const noteText=blocked.length?note(blocked.length+' 家店实时资金明细权限受限。已结日使用官方账单复核，实时入账数据可能延迟。'):'';
 const addon=auth?'<a class="btn" href="/accounts/manage">重新登录店铺</a>':'';
 return panel('数据与经营提醒 · 近 90 天',entries+(rows.length?'':empty('暂无异常或待补事项'))+noteText+addon,!expand&&rows.length>4?'<button class="text" data-issues>查看全部 '+rows.length+' 项</button>':drill('数据来源','health','sources'))
}
function showIssues(){
 dialog('待办事项',healthIssues(true))
}
function recentFunds(){
 const list=chosen().map(s=>byShop.get(s.id));
 const total=k=>sum(list.map(a=>a?.unposted[k]));
 const available=sum(list.map(a=>a?.balance?.[3]));
 const moneyline=(title,v)=>line(title,ok(v)?money(v):'待核');
 return panel('近 90 天待核回款',line('待核回款订单',fmt(total('orders'))+' 单')+
  moneyline('报表待核差额',total('income'))+line('其中满 15 天',fmt(total('older'))+' 单')+
  line('另有部分退款待核',fmt(total('partial'))+' 单')+
  line('部分退款中满 15 天',fmt(total('partialOlder'))+' 单')+
  line('部分退款中扣账待核',fmt(total('partialUnverified'))+' 单')+moneyline('最近可用余额',available)+
  note('普通订单差额按报表实收减去已见回款计算。部分退款单另列，退款后参考额不能代替平台待结算金额。')+
  drill('核对退款与售后补偿','returns','refundTrend'),drill('查账龄','funds','aging'))
}
const reconciliationFields=['日期','类别','状态','核对依据','金额/笔数','处理建议'];
function reconciliationRows(shops,reports,lo,hi){
 const rows=[],missing=[];
 for(const shop of shops){
  const report=reports.get(shop.id)?.reconciliation;
  if(!Array.isArray(report?.fields)||report.fields.length!==reconciliationFields.length||
     !reconciliationFields.every((f,i)=>report.fields[i]===f)||!Array.isArray(report.rows)||
     !report.rows.every(r=>Array.isArray(r)&&r.length===reconciliationFields.length&&r.every(v=>typeof v==='string')&&
      /^\d{4}-\d{2}-\d{2}$/.test(r[0])&&Number.isFinite(Date.parse(r[0]))&&shift(r[0],0)===r[0]&&r[1]&&r[2])){
   missing.push(shop.label);continue
  }
  for(const row of report.rows)if(between(row[0],lo,hi))rows.push({shop:shop.id,cells:[shop.label,...row]})
 }
 rows.sort((a,b)=>b.cells[1].localeCompare(a.cells[1]));
 return {rows,missing}
}
function reconciliationDetail(item){
 const [shop,day,category,status,evidence,amount,action]=item.cells;
 const links=new Map([
  ['支付',[['sales','payments']]],['成交',[['sales','items'],['sales','payments']]],
  ['退款',[['returns','exceptions'],['returns','refundCash']]],['退券',[['returns','returns'],['returns','ordercoupons'],['returns','refundCash']]],
  ['跨日扣款',[['returns','refundCash'],['funds','cash']]],['账单',[['funds','cash']]],
  ['回款',[['funds','pending'],['funds','receipts']]],['推广',[['ads','ads'],['ads','adproducts']]],
  ['费用',[['funds','charges']]],['成本',[['profit','costGaps'],['profit','orderMargin']]],
  ['售后成本',[['returns','care'],['returns','impact']]]
 ]);
 const targets=[...(links.get(category)||[]),['health','daily']];
 dialog('差异明细',line('店铺',shop)+line('日期',day)+line('类别',category)+line('状态',status)+
  line('金额/笔数',amount||'—')+`<div class="rc-evidence"><h3>核对依据</h3><p>${esc(evidence||'暂无可核依据')}</p>
  <h3>处理建议</h3><p>${esc(action||'请先检查逐日核验结果')}</p></div><div class="rc-links">`+
  targets.map(([p,k],i)=>`<button type="button" id="rc-open-${i}">${esc(tabs[p][k])}${icon('right')}</button>`).join('')+
  '</div>'+note('仅查看本店当日记录。跨日到账或扣款请按各自业务日期另查。'));
 targets.forEach(([p,k],i)=>$('rc-open-'+i).onclick=()=>go(p,k,{ids:[item.shop],lo:day,hi:day}))
}
function showReconciliation(){
 const shops=chosen(),{rows,missing}=reconciliationRows(shops,byShop,state.lo,state.hi);
 const box=$('results'),seen=shops.length-missing.length;
 box.className='rc-table';
 const warning=missing.length?`<div class="banner">${icon('alert')}<span>已读取 ${seen}/${shops.length} 家店铺。${esc(missing.join('、'))} 的差异清单暂不可用，请刷新或查看逐日核验。仅列可读取的记录。</span>${drill('逐日核验','health','daily')}</div>`:'';
 if(!seen){box.innerHTML=warning;return}
 const categories=[...new Set(rows.map(r=>r.cells[2]))].sort((a,b)=>a.localeCompare(b,'zh-CN'));
 if(state.category&&!categories.includes(state.category))categories.push(state.category);
 const statuses=[...new Set(['','待核','缺资料','待结算','已解释',...rows.map(r=>r.cells[3]),state.status])];
 const filters=`<div class="rc-filters">
  <label>类别 <select id="rc-category"><option value="">全部类别</option>${categories.map(c=>`<option value="${esc(c)}">${esc(c)}</option>`).join('')}</select></label>
  <div role="group" aria-label="核对状态">${statuses.map((s,i)=>`<button type="button" id="rc-status-${i}">${esc(s||'全部')} <b></b></button>`).join('')}</div>
  <button type="button" class="text" data-span="近90天（含今天）">近 90 天（含今天）</button></div>
  <p class="small">状态计数按当前类别、搜索前的记录统计。差额仅供核对，不计入利润。点击行查看依据与建议。</p>`;
 box.innerHTML=warning+tableUI('差异明细',true,filters);
 const fields=['店铺',...reconciliationFields].map(k=>col(k,'text'));
 function apply(query){
  const group=rows.filter(r=>!state.category||r.cells[2]===state.category);
  statuses.forEach((s,i)=>{
   const button=$('rc-status-'+i);
   button.setAttribute('aria-pressed',String(state.status===s));
   button.querySelector('b').textContent=fmt(s?group.filter(r=>r.cells[3]===s).length:group.length);
   button.onclick=()=>{state.status=s;refresh()}
  });
  renderTable(fields,group.filter(r=>!state.status||r.cells[3]===state.status),reconciliationDetail,query)
 }
 function refresh(){
  history.replaceState({},'',href('health','reconciliation',{view:state.view})+location.hash);
  apply($('query').value)
 }
 const select=$('rc-category');
 select.value=state.category;
 select.onchange=()=>{state.category=select.value;refresh()};
 apply(state.view)
}
function focusTab(v){
 const active=v.querySelector('.tabs .active');
 if(active){const strip=active.parentElement;strip.scrollLeft=Math.max(0,active.offsetLeft-(strip.clientWidth-active.offsetWidth)/2)}
}
function analysisSummary(tab,fields,reports,rows){
 const shops=chosen(),dates=period(),expected=shops.length*dates.length;
 const scope=shops.length+' 家店铺 · '+dates.length+' 天';
 const root=$('analysisSummary');
 const missingButton='<button id="missingOrders" aria-pressed="'+state.missingOrder+'">'+(state.missingOrder?'查看全部补贴流水':'查看缺订单号流水')+'</button>';
 function missingLink(){
  $('missingOrders').onclick=()=>go('funds','marketingflows',state.missingOrder?{}:{missing:'order'})
 }
 if(tab==='orderchecks'){
  const filters=checkStates.map(status=>'<button data-check-status="'+status+'">'+(status||'全部')+'<b></b></button>').join('');
  root.innerHTML=panel('逐单对账 · 已见订单','<div class="check-states" role="group" aria-label="按核验状态筛选">'+filters+'</div>',chip(scope));
  return
 }
 if(tab==='refundlinks'||tab==='marketingflows'){
  root.innerHTML='<div class="row analysis-count">'+chip(scope)+'<span id="analysisCount"></span>'+(tab==='marketingflows'?missingButton:'')+'</div>';
  if(tab==='marketingflows')missingLink();
  return
 }
 const coverage=new Map(shops.map((s,i)=>[s.id,reports[i].coverage]));
 const field=label=>fields.findIndex(f=>f.t===col(label).t);
 const gaps=[];
 // Require exactly one covered row for every selected shop-day. A measured
 // zero is valid, but an incomplete category or a missing amount is not.
 function amounts(group,source,caption){
  const seen=new Set();
  for(const row of group){
   const day=row.cells[1],info=coverage.get(row.shop)?.[day];
   const key=info&&['coupon','platform'].includes(source)&&!Object.hasOwn(info,source)?'bills':source;
   if(info?.[key]===true)seen.add(row.shop+'/'+day)
  }
  if(caption&&seen.size<expected)gaps.push(caption+'有 '+(expected-seen.size)+' 个店铺日待核');
  return label=>{
   const i=field(label);
   return i>=0&&seen.size===expected&&group.length===expected?sum(group.map(row=>row.cells[i])):null
  }
 }
 const amount=v=>ok(v)?money(v):'待核';
 const cards=body=>'<div class="analysis-cards">'+body+'</div>';
 let title,body;
 if(tab==='marketing'){
  const order=amounts(rows,'orders','订单'),coupon=amounts(rows,'coupon','优惠券'),platform=amounts(rows,'platform','平台补贴');
  const card=(key,label,value,detail)=>'<button data-funding="'+key+'"><span>'+label+icon('right')+'</span><strong>'+amount(value)+'</strong><small>'+detail+'</small></button>';
  title='营销补贴汇总';
  body=cards(card('orders','订单平台优惠',order('订单平台优惠¥'),'按成交日 · 查看优惠对账')+
   card('coupon','券净额',coupon('券净额¥'),'优惠券入账 '+amount(coupon('优惠券入账¥'))+' · 退款退券 '+amount(coupon('退款退券¥')))+
   card('subsidy','平台补贴净额',platform('平台补贴净额¥'),'汇入 '+amount(platform('平台补贴汇入¥'))+' · 退回 '+amount(platform('平台补贴退回¥'))))
 }else{
  const groups=new Map([['合计',[]]]),category=field('退款分类'),count=field('退款笔数');
  for(const row of rows){
   const name=row.cells[category];
   if(!groups.has(name))groups.set(name,[]);
   groups.get(name).push(row)
  }
  title='退款分类汇总';
  body=cards([...groups].map(([name,group])=>{
   if(name!=='合计'&&!group.some(r=>r.cells[count]>0))return '';
   const value=amounts(group,'refunds',name==='合计'?'售后':''),n=value('退款笔数');
   return '<button data-stage="'+esc(name)+'"><span>'+esc(name)+icon('right')+'</span><strong>'+
    (ok(n)?fmt(n)+' 笔 · '+amount(value('售后金额¥')):'待核')+
    '</strong><small>已核本金 '+amount(value('已核本金¥'))+' · 退券 '+amount(value('退券扣账¥'))+'</small></button>'
  }).join(''))
 }
 const warning=reports.some(report=>!report.coverage)?'部分店铺尚未提供覆盖信息，请等待更新后再核对汇总。':
  gaps.length?gaps.join('，')+'。相关合计暂停，逐日表保留已见记录。':'';
 root.innerHTML=panel(title,body+(warning?note(warning):''),tab==='marketing'?missingButton:chip(scope));
 if(tab==='marketing')missingLink();
 for(const button of root.querySelectorAll('[data-stage]'))button.onclick=()=>go('returns','refundlinks',{stage:button.dataset.stage==='合计'?'':button.dataset.stage});
 for(const button of root.querySelectorAll('[data-funding]'))button.onclick=()=>{
  const funding=button.dataset.funding;
  if(funding==='orders')go('funds','subsidies');
  else go('funds','marketingflows',{funding})
 }
}
// One overview per shop and refresh. Navigation can use a completed shop while
// other requests are still in flight, without publishing a partial aggregate.
function reportBatch(){
 return {tasks:new Map(),done:new Set(),data:new Map()}
}
async function readShop(batch,id){
 const controller=new AbortController();
 const timer=setTimeout(()=>controller.abort(),30000);
 try{
  const a=await request('/shop/'+id+'/desk/summary',null,controller.signal);
  if(Array.isArray(a?.days)){
   observeDay(a.today);
   a.days=a.days.map(profitView);
   a.map=new Map(a.days.map(row=>[row.day,row]));
   a.released=releasedDays(a);
   batch.data.set(id,a)
  }
 }catch{/* Missing shops are shown explicitly and never contribute zero. */}
 finally{clearTimeout(timer);batch.done.add(id)}
}
function readShops(batch,list,progress){
 return Promise.all(list.map(({id})=>{
  if(!batch.tasks.has(id))batch.tasks.set(id,readShop(batch,id));
  return batch.tasks.get(id).then(()=>progress?.(id))
 }))
}
function loadingShops(list,nonce){
 const v=$('view'),quick=state.page==='home'&&list.length>1;
 v.innerHTML='<div class="loading">正在读取经营数据…</div>'+(quick?'<div class="ready-shops"></div>':'');
 const title=v.querySelector('.loading'),links=v.querySelector('.ready-shops');
 let completed=0;
 return id=>{
  if(nonce!==seq)return;
  title.textContent=`正在读取经营数据（${++completed}/${list.length}）…`;
  if(!quick||!byShop.has(id))return;
  const s=list.find(x=>x.id===id);
  const button=document.createElement('button');
  button.innerHTML=`<span>${esc(s.label)}</span><b>已读取</b>先看这家 ${icon('right')}`;
  button.onclick=()=>go('home','',{ids:[id]});
  links.append(button)
 }
}
async function render(){
 const ticket=seq+1;
 await renderPage();
 if(ticket!==seq||newerDesk||!chosen().length||state.noAccess||!window.DecisionDesk||state.page==='operator'||state.tab==='reconciliation'||analysisTabs.has(state.tab))return;
 if(state.page==='home'&&!homeReady(state.lo,state.hi))return;
 if(state.page!=='costs'||(chosen().length===1&&state.role==='owner'))window.DecisionDesk.mount(ticket)
}
async function renderPage(){
 window.OrbitScene?.stop();
 $('splash').hidden=true;
 window.LaunchArt?.destroy?.();
 window.OpsArt?.destroy();
 const nonce=++seq,tab=state.tab,page=state.page,v=$('view');
 window.DeskAssistant?.checkScope();
 $('askOpen').disabled=state.noAccess||!chosen().length||page==='operator';
 $('sync').disabled=!canSync();
 if(chartObserver)chartObserver.disconnect();
 navigation();window.DeskMotion?.layout();
 $('nav').querySelector('[data-go="costs"]').hidden=state.role!=='owner';
 $('toolbar').classList.toggle('costpage',page==='costs');
 $('toolbar').classList.toggle('op-page',page==='operator');
 if(!chosen().length||state.noAccess){
  $('info').replaceChildren();
  const first=!state.noAccess&&!state.primary&&state.role==='owner'&&!state.all.length;
  v.innerHTML=panel(first?'独立商家工作空间':'店铺管理',empty(state.noAccess?'当前店铺不可用':'尚未绑定可用店铺',state.noAccess?'原选择中有不可用的店铺，请在顶部重新选择后再操作。':first?'你的独立空间目前有 0 家店铺。绑定自己的第一家店铺后，经营数据将在这里显示。':state.role==='owner'?'添加店铺并在官方页面完成登录，即可开始采集。':'请联系管理员检查店铺绑定与登录状态。')+(state.role==='owner'?'<a class="btn primary" href="/accounts/manage">'+(first?'绑定第一家店铺':'管理店铺')+'</a>':''));
  return
 }
 if(state.invalidPeriod){
  $('info').replaceChildren();tableData=null;$('askOpen').disabled=true;
  v.innerHTML='<section class="panel release-panel" role="status">'+icon('calendar')+
    '<h2>请重新选择日期</h2><p>链接中的日期无效或已超出范围。请在最近 90 天内选择报表日期。</p></section>';
  return
 }
 const list=chosen();
 if(list.some(s=>!reports.done.has(s.id))){
  $('info').replaceChildren();tableData=null;
  $('askOpen').disabled=true;
  await readShops(reports,list,loadingShops(list,nonce));
  if(nonce!==seq||refreshDeskVersion())return;
  showAsOf(list);
  $('askOpen').disabled=page==='operator'
 }
 if(page==='operator'){
  $('info').replaceChildren();
  await window.OpsDesk.mount(nonce);
  if(nonce===seq){
   $('askOpen').disabled=!$('opPicker')?.value;
   window.DeskAssistant?.checkScope()
  }
  return
 }
 if(page==='costs'){
  $('info').replaceChildren();
  if(state.role!=='owner'){v.innerHTML=empty('仅管理员可以维护成本','请联系本店管理员');return}
  if(!window.showCosts)await new Promise(resolve=>window.addEventListener('DOMContentLoaded',resolve,{once:true}));
  if(nonce===seq&&window.showCosts)await window.showCosts(nonce);
  return
 }
 if(page==='home')return home();
 const a=summary(),prev=summary(chosen(),shift(state.lo,-period().length),shift(state.lo,-1));
 if(['compare','profit'].includes(page))a.profitScope=profitScope();
 dayBanner(a);
 if(page==='decisions'){v.innerHTML='<div class="loading">正在核对各店业务数据…</div>';return}
 if(page==='compare')return comparison(a,prev);
 const keys={sales:['gmv','income','orders','detailOrders','aov'],products:['income','orders','success','cost'],traffic:['uv','pv','buyers','convert'],ads:['spend','adRevenue','adNet','netROI','ctr'],funds:['cash','fee','other','cashback'],returns:['success','refundOrders','debited','refund'],profit:['income','beforeCost','cost','profit']}[page];
 const reviewLink=['funds','returns','profit'].includes(page)?'<button data-go="health" data-tab="reconciliation">差异明细</button>':'';
 const opts=tabs[page],links=`<div class="tabs" aria-label="明细类别">${reviewLink}${Object.entries(opts).map(([k,v])=>`<button class="${k===tab?'active':''}" data-go="${page}" data-tab="${k}">${v}</button>`).join('')}</div>`;
 if(tab==='reconciliation'){
  v.innerHTML=links+'<div id="results"></div>';
  focusTab(v);showReconciliation();return
 }
 const heading=(keys?metrics(keys,a,prev):'')+(state.role==='owner'&&page==='profit'?'<div class="cost-link"><span>按店铺维护 SKU 价格和订单成本</span>'+drill('去成本管理','costs',tab==='costGaps'?'missing':'catalog')+'</div>':'');
 const snapshot=tab==='traffic'?chosen().map(s=>{
  const report=byShop.get(s.id)?.productTraffic;
  const excluded=report?.adjustments?'，另有 '+report.adjustments+' 个补差价链接不计实物销量':'';
  if(!report?.through)return s.label+' 暂无实物商品流量快照'+excluded;
  const off=report.unpublished?'，其中 '+report.unpublished+' 个当前已下架，昨日未披露流量，保留空值':'';
  return s.label+' 覆盖 '+report.first+' 至 '+report.through+'，'+report.goods+' 个商品'+off+'，'+report.published+' 条记录披露访客和浏览量'+excluded+(report.waiting?'，昨日部分商品数据待补':'')
 }).join('。'):'';
 const analysis=analysisTabs.has(tab);
 const panels=analysis?'':['refundTrend','exceptions','refundCash','ordercoupons'].includes(tab)?refundPanels(a):page==='health'?`<div class="dual">${healthTop()}${healthIssues()}</div>`:page==='tasks'?healthIssues():page==='products'?'':`<div class="split">${trendPanel()}${secondary(a)}</div>`;
 const review=tab==='profits'?profitReview(a.profitScope):'';
 v.innerHTML=(analysis?'<div id="analysisSummary"></div>':heading+(a.profitScope?.pending.length?review+panels:panels+review))+links+(messages[tab]?note(messages[tab]+snapshot):'')+'<div id="results"><div class="loading">正在读取明细…</div></div>';
 focusTab(v);
 mountTrend();
 try{
  const result=await Promise.all(chosen().map(s=>tableFor(s,tab)));
  if(nonce!==seq)return;
  const f=[col('店铺','text'),...result[0].f],rows=result.flatMap(t=>t.rows);
  if(analysis){
   if(result.some(t=>t.f.length!==f.length-1||t.f.some((x,i)=>x.t!==f[i+1].t))||rows.some(r=>r.cells.length!==f.length))throw Error('各店报表字段不一致');
   analysisSummary(tab,f,result,rows);
   $('results').className='analysis-table '+tab
  }
  if(['日期','成交日','发生日','归档日','入账日','入账日期','核算日','核对日','退款完成日','退款成功日','采集日期'].includes(f[1].t))rows.sort((a,b)=>String(b.cells[1]).localeCompare(String(a.cells[1])));
  let scoped=rows,filter='';
  if(state.match){
   const [name,id,values=[id]]=state.match,index=f.findIndex(field=>field.t===name);
   scoped=rows.filter(row=>index>=0&&values.includes(String(row.cells[index]??'')));
   filter='<div class="row">'+chip(name+' · '+id)+'<button class="text" id="clearMatch">清除关联筛选</button></div>'
  }
  if(state.missingOrder){
   scoped=scoped.filter(row=>!String(row.order??'').trim());
   filter+='<div class="row">'+chip('仅看缺订单号的补贴流水','warn')+'</div>'
  }
  if(tab==='refundstages')filter+='<label class="stage-zero"><input id="stageZero" type="checkbox"> 显示零笔及缺少记录的分类</label>';
  if(tab==='orderchecks')filter+='<label class="stage-zero"><input id="showCheckDetails" type="checkbox"> 显示全部核对字段</label>';
  const types=tab==='returns'?refundTypes(f,scoped):null;
  $('results').innerHTML=(types?.html||'')+(tab==='causes'?reasonReview(result):'')+tableUI(opts[tab],true,filter);
  types?.bind?.();
  if($('clearMatch'))$('clearMatch').onclick=()=>go(page,tab);
  if(tab==='refundstages'){
   const show=$('stageZero'),active=scoped.filter(r=>r.cells[2]==='合计'||r.cells[3]>0);
   show.onchange=()=>renderTable(f,show.checked?scoped:active,null,$('query').value);
   renderTable(f,active,null,state.view)
  }else renderTable(f,scoped,null,state.view)
 }catch(e){
  if(nonce!==seq)return;
  if(analysis)$('analysisSummary').replaceChildren();
  if(['economics','causes','skuReturns','returns'].includes(tab))$('fresh').hidden=false;
  $('results').innerHTML=analysis?panel(opts[tab],empty('明细未加载完整','部分店铺尚未提供完整报表，请等待更新后刷新。')):empty('明细未加载完整',e.message)
 }
}

function help(){
 dialog('指标与统计口径',[
  ['支付与成交','支付金额和支付单数以平台交易日报为准。成交单数和订单实收按订单成交日汇总。只有支付与成交两端核实后才分解差异。未成团退款不计成交和售后损失。'],
  ['环比','与所选期间之前等长的一段日期比较。上期为零、数据缺失时不显示增长率。'],
  ['访客与买家','多个日期或店铺相加时，同一个人可能被统计多次。支付转化率使用支付买家与访客的合计值计算，同行的成交转化率另列。'],
  ['经营利润','订单实收减核算退款、商品成本、推广消耗、平台净费用和其他经营净扣款。后者包括退券和售后额外成本，含消费者体验提升计划，按到账日冲抵平台补贴汇入、申诉补回和回收价值。缺少商品成本或对账证据时保留待核算。'],
  ['成功退款与核算退款','成功退款优先取平台日报，日报金额缺失时显示已采的售后成功金额，可能含退券。退款扣账未核实的日期，核算退款与经营利润留空。'],
  ['售后和退券','已核实的券退款单列扣除，避免与退款本金重复扣除。平台出资需有凭证。明确标注的申诉补回按实际入账日冲减经营扣款。'],
  ['到账与销售','一笔订单可在数日后分笔到账。到账按账单日统计，已按成交日计算的收入不会再加一次。'],
  ['空白与零值','横线代表暂无可核数据。多店中有任意一天数据缺失的指标不展示不完整合计，真实的零保留为零。']
 ].map(([title,txt])=>`<h3>${title}</h3><p>${txt}</p>`).join(''))
}
function keepDuringSync(rows){
 // Keep only the already visible, dated, complete selection. No disk or
 // browser storage, stale fallback on error, or reuse across a binding change.
 if(state.page!=='home'||!state.loadedDay||!homeReady(state.lo,state.hi)||
    !$('view').querySelector('[data-metric="profit"]'))return false;
 const same=selection(rows.filter(s=>s.status==='ready'),new URLSearchParams(location.search));
 if(same.noAccess||same.list.length!==chosen().length||!same.list.some(s=>s.syncBusy)||
    !same.list.every(s=>chosen().some(old=>old.id===s.id&&old.mall===s.mall&&old.label===s.label)))return false;
 if(!$('syncNotice'))$('info').insertAdjacentHTML('beforeend','<div class="release-strip" role="status" id="syncNotice">正在同步，当前显示上次生成的完整报表。</div>');
 return true
}
async function load(){
 window.DeskMotion?.cancel();
 // A navigation changes the view, not the in-flight data generation.
 const tick=++refreshSeq;
 let view=seq;
 try{
  const [rows,me]=await Promise.all([request('/accounts/data'),request('/me')]);
  if(tick!==refreshSeq)return;
  observeDay(me.today);
  const shops=rows.filter(s=>s.status==='ready'),loadedDay=today();
  if(state.loadedDay&&(state.role!==me.role||state.primary!==me.primary||
    state.shops.some(old=>!shops.some(s=>s.id===old.id&&s.mall===old.mall))))return changeAccount(true);
  if(refreshDeskVersion()||keepDuringSync(rows))return;
  // Expose the selector immediately on entry. During a refresh keep the last
  // complete view navigable until the replacement for this scope is ready.
  const next=reportBatch();
  if(state.loadedDay){
   await readShops(next,selection(shops,new URLSearchParams(location.search)).list);
   if(tick!==refreshSeq||refreshDeskVersion())return
  }
  state.role=me.role;state.primary=me.primary;
  $('manage').hidden=me.role!=='owner';$('sync').hidden=me.role==='viewer';
  $('identity').textContent={owner:'管',operator:'运',viewer:'阅'}[me.role]||'店';
  state.all=rows;state.shops=shops;
  state.loadedDay=loadedDay;$('fresh').hidden=true;
  params();cache.clear();reports=next;byShop=reports.data;
  view=seq+1;
  await render()
 }catch(e){
  if(tick!==refreshSeq||view!==seq)return;
  $('asof').textContent='等待刷新';$('view').innerHTML=empty('暂时无法打开工作台',e.message);console.error(e)
 }
}
// A dashboard left open overnight should show the newly completed run without disturbing a review.
let checking=false;
function changeAccount(keepScope=false){
 window.DeskMotion?.cancel();window.OrbitScene?.stop();
 chartObserver?.disconnect();state.loadedDay=null;tableData=null;
 ++seq;++refreshSeq;cache.clear();byShop.clear();document.body.replaceChildren();
 if(keepScope)location.reload();else location.replace('/desk')
}
window.addEventListener('storage',e=>{if(e.key==='desk-account-changed')changeAccount()});
try{new BroadcastChannel('desk-account-changed').onmessage=()=>changeAccount()}catch{}
const runVersion=rows=>JSON.stringify(rows.map(s=>[s.id,s.label,s.status,s.lastRun,s.syncBusy,s.reportVersion]));
// Loading newer figures into older reconciliation code can turn a verified
// receipt back into an alarm. Never discard edits or repeat a failed reload.
function refreshDeskVersion(manual=false){
 if(!newerDesk)return false;
 if(reloadingDesk)return true;
 const busy=state.busy||$('dialog').open||$('askPanel').open||$('askQuestion').value||
  !$('datemenu').hidden||!$('shopmenu').hidden||!$('shade').hidden||
  document.activeElement?.closest('input,select,textarea,[contenteditable=true]')||$('query')?.value;
 const safe=!document.hidden&&!busy&&(!state.loadedDay||['home','health','tasks','profit','sales'].includes(state.page));
 if(manual||safe&&Date.now()-(history.state?.deskReload||0)>60000){
  history.replaceState({...history.state,deskReload:Date.now()},'');
  reloadingDesk=true;
  location.reload();
  return true
 }
 $('fresh').hidden=false;
 $('fresh').querySelector('span').textContent=busy||!safe?'页面已更新，请保留未保存的内容后刷新':'页面版本已变化，请重新加载';
 $('applyUpdate').textContent='加载新版';
 if(!state.loadedDay)$('view').textContent='等待加载新版工作台';
 return true
}
async function checkUpdates(){
 if(checking||document.hidden||!state.loadedDay||state.busy||$('dialog').open)return;
 const initial=seq,refresh=refreshSeq;checking=true;
 try{
  const rows=await request('/accounts/data');
  if(seq!==initial||refresh!==refreshSeq||!Array.isArray(rows))return;
  if(state.all.some(previous=>!rows.some(row=>row.id===previous.id&&row.mall===previous.mall&&
    (previous.status!=='ready'||row.status==='ready'))))return changeAccount(true);
  if(refreshDeskVersion()||!$('fresh').hidden)return;
  if(!$('syncNotice')&&state.loadedDay===today()&&chosen().every(s=>byShop.has(s.id))&&runVersion(state.all)===runVersion(rows))return;
  if(keepDuringSync(rows)||rows.some(s=>s.syncBusy&&state.ids.includes(s.id)))return;
  const editing=$('dialog').open||$('askPanel').open||!$('datemenu').hidden||!$('shopmenu').hidden||!$('shade').hidden||
   state.busy||document.activeElement?.closest('input,select,button,textarea')||window.scrollY>60||$('query')?.value;
  if(editing||!['home','tasks','health','decisions'].includes(state.page)||document.querySelector('.dc-card[open]')){$('fresh').hidden=false;return}
  await load()
 }catch(e){/* Keep the last visible snapshot on a transient connection failure. */}
 finally{checking=false}
}
document.addEventListener('visibilitychange',checkUpdates);
window.addEventListener('pageshow',e=>{if(e.persisted)changeAccount(true)});
setInterval(checkUpdates,120000);
$('applyUpdate').onclick=()=>{if(!refreshDeskVersion(true))load()};
function syncResult(label,v){
 if(!v || typeof v==='string')return line(label,v||'等待读取');
 if(!v.busy&&v.waiting)return `<section class="sync-result"><header><strong>${esc(label)}</strong><span>待平台发布</span></header><p>${esc(v.message)}</p></section>`;
 if(v.busy||!v.notices?.length)return line(label,v.message||(v.busy?'同步中':'空闲'));
 const p=v.sourceProgress;
 const sources=p?.rows?.length?`<div class="sync-through">已采天数 · 截至 ${esc(p.through)}</div>
  <dl class="sync-sources">${p.rows.map(r=>`<div><dt>${esc(r.label)}</dt>
   <dd class="${r.days===p.total?'covered':'partial'}">${esc(r.days)} / ${esc(p.total)} 天</dd></div>`).join('')}</dl>`:'';
 const verification=sources?`<div>各项同时通过核验的天数为 ${esc(p.passed)} / ${esc(p.total)}。下列步骤未完整执行。</div>`:'';
 return `<section class="sync-result"><header><strong>${esc(label)}</strong><span>上次任务部分完成</span></header>
  ${sources}
  <ul>${v.notices.slice(sources?1:0).map(note=>`<li>${esc(note)}</li>`).join('')}</ul>
  <details><summary>查看核验结果和未完整的步骤</summary>${verification}${v.failed.map(step=>`<div>${esc(step)}</div>`).join('')}</details></section>`;
}
function canSync(shops=chosen()){
 return !state.noAccess&&['owner','operator'].includes(state.role)&&shops.length>0&&
  shops.length===state.ids.length&&shops.every(s=>state.ids.includes(s.id)&&state.shops.some(row=>row.id===s.id))
}
async function syncDialog(){
 const shops=chosen();
 if(!canSync(shops))return;
 dialog('同步店铺数据',`<p>已选 ${shops.length} 家店铺。快速更新近期订单与交易，补采缺口会检查订单报表、资金、推广和流量，全量对账会重新核对官方报表。</p><div id="jobs">${shops.map(s=>line(s.label,'等待读取')).join('')}</div><div class="row" id="jobcontrols"><button data-job="/sync">快速更新</button><button data-job="/sync/repair">补采缺口</button><button data-job="/sync/full" class="primary">全量对账</button></div><p class="small">首次绑定采集历史数据，每天 05:00 采集昨天并补查历史缺口，05:30 和 06:45 复查交易与流量，11:35 补采。正在同步的店铺会跳过。</p>`);
 const jobs=$('jobs'),controls=$('jobcontrols');
 const status=new Map();
 const paint=()=>{jobs.innerHTML=shops.map(s=>syncResult(s.label,status.get(s.id))).join('')};
 const read=async s=>{
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),15000);
  try{
   const v=await request('/shop/'+s.id+'/status',undefined,controller.signal);
   if(typeof v?.busy!=='boolean')throw Error('状态读取失败');
   return v
  }catch(e){
   if(controller.signal.aborted)throw Error('状态读取超时');
   throw e
  }finally{clearTimeout(timeout)}
 };
 async function current(watched){
  let busy=false,unknown=false;
  await Promise.all(shops.map(async s=>{
   if(watched&&!watched.has(s.id))return;
   try{
    const v=await read(s),previous=watched?.get(s.id);
    if(v.busy)busy=true;
    else if(Number.isInteger(previous)&&(!Number.isInteger(v.revision)||v.revision<=previous)){
     unknown=true;status.set(s.id,'尚未读到本次同步结果');return
    }
    status.set(s.id,v)
   }catch(e){unknown=true;status.set(s.id,e.message==='状态读取超时'?e.message:'状态读取失败')}
  }));
  paint();
  return {busy,unknown}
 }
 controls.onclick=async e=>{
  const job=e.target.dataset.job;if(!job||state.busy)return;
  if(!canSync(shops)){toast('店铺范围已变化，请重新选择');return}
  state.busy=true;controls.hidden=true;
  const watched=new Map();
  try{
   for(const s of shops){
    try{
     const initial=await read(s);
     if(!canSync(shops)){toast('店铺范围已变化，已停止提交后续任务');return}
     if(!initial.busy)await request('/shop/'+s.id+job,{});
     watched.set(s.id,initial.revision);
     status.set(s.id,initial.busy?'已有同步任务':'已启动');paint()
    }catch(e){status.set(s.id,e.message);paint()}
   }
   if(!watched.size){toast('未能确认同步是否启动，请检查逐店状态');return}
   toast('可关闭面板，已启动的同步将在后台继续');
   let misses=0;
   for(let attempt=0;attempt<480;attempt++){
    await new Promise(r=>setTimeout(r,5000));
    const {busy,unknown}=await current(watched);
    if(!busy&&!unknown){
     await load();
     toast(watched.size===shops.length?'同步已结束，请查看逐店核验结果':'部分店铺未确认启动，请检查逐店状态');
     return
    }
    misses=unknown&&!busy?misses+1:0;
    if(misses>=3)break
   }
   toast('尚未确认同步结果，请稍后重新查看逐店状态')
  }finally{
   state.busy=false;controls.hidden=false;
   if($('dialog').open&&$('jobcontrols')&&!controls.isConnected)await syncDialog()
  }
 };
 controls.hidden=true;await current();controls.hidden=state.busy
}
$('help').innerHTML=icon('help')+'指标说明';$('manage').innerHTML=icon('store')+'店铺管理';
for(const [key,ic] of Object.entries({open:'menu',notice:'bell',reload:'sync',dismiss:'close'}))$(key).innerHTML=icon(ic);
$('sync').innerHTML=icon('sync')+'同步数据';
$('help').onclick=$('notes').onclick=help;
$('dismiss').onclick=()=>$('dialog').close();
$('notice').onclick=showIssues;
$('sync').onclick=syncDialog;
$('identity').onclick=()=>{
 const role={owner:'管理员',operator:'运营成员',viewer:'只读成员'}[state.role]||'成员';
 const area=state.primary?'主工作空间':'商家工作空间';
 dialog('我的账号',line('当前身份',role)+line('工作空间',area)+line('已就绪店铺',state.shops.length+' 家')+
  '<div class="row" style="margin-top:20px">'+(state.role==='owner'?'<a class="btn" href="/team">成员与邀请</a>':'<span></span>')+
  '<form method="post" action="/logout"><button>退出登录</button></form></div>'+
  (state.role==='owner'&&state.shops.length?'<div class="review"><h3>导出整店报表</h3><p>包含近 90 天的订单、资金、售后、推广与经营日报。请妥善保存下载文件。</p>'+
   state.shops.map(s=>`<div class="row"><span>${esc(s.label)}</span><button class="text" data-archive="${s.id}">下载 ZIP</button></div>`).join('')+'<p role="alert" class="loss"></p></div>':''));
 for(const button of $('details').querySelectorAll('[data-archive]'))button.onclick=async()=>{
  const shop=state.shops.find(s=>s.id===button.dataset.archive);if(!shop)return;
  const alert=button.closest('.review').querySelector('[role=alert]');
  button.disabled=true;button.textContent='整理中…';alert.textContent='';
  try{
   const r=await fetch('/shop/'+shop.id+'/desk/export',{cache:'no-store'});
   if(r.redirected&&new URL(r.url).pathname==='/login'){location.assign('/login');return}
   if(!r.ok||r.headers.get('content-type')!=='application/zip')throw Error();
   const a=document.createElement('a');a.href=URL.createObjectURL(await r.blob());
   a.download=shop.label.replace(/[\\/:*?"<>|]/g,'_')+'-近90天经营报表-'+today()+'.zip';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000)
  }catch(e){alert.textContent='报表暂时无法生成，请刷新后重试'}
  finally{button.disabled=false;button.textContent='下载 ZIP'}
 };
};
$('fullscreen').hidden=!document.fullscreenEnabled;
$('fullscreen').onclick=async()=>{
 try{
  if(document.fullscreenElement)await document.exitFullscreen();
  else await document.documentElement.requestFullscreen()
 }catch{toast('当前浏览器不支持全屏')}
};
document.addEventListener('fullscreenchange',()=>{
 const button=$('fullscreen');
 button.title=document.fullscreenElement?'退出全屏':'全屏显示';button.setAttribute('aria-label',button.title)
});
$('reload').onclick=async e=>{
 const button=e.currentTarget;
 try{button.disabled=true;await load()}finally{button.disabled=false}
};
$('open').onclick=()=>{hideMenus();$('shade').hidden=false;document.body.classList.add('menu');window.DeskMotion?.rail();$('closeRail').focus()};
$('shade').onclick=hideMenus;
document.addEventListener('keydown',e=>{
 if(e.key!=='Escape')return;
 const trigger=document.body.classList.contains('menu')?'open':!$('shopmenu').hidden?'shop':!$('datemenu').hidden?'dateBtn':null;
 hideMenus();if(trigger)$(trigger).focus()
});
document.addEventListener('click',e=>{
 if(e.target.closest('[data-issues]'))return showIssues();
 const picked=e.target.closest('[data-go]');
 if(picked){if(e.ctrlKey||e.metaKey)return;e.preventDefault();go(picked.dataset.go,picked.dataset.tab||'');return}
 if(e.target.closest('[data-span]')){const [lo,hi]=dateSpans()[e.target.closest('[data-span]').dataset.span];go(state.page,state.tab,{lo,hi});return}
 if(e.target.id==='chooseAll')for(const n of $('shopmenu').querySelectorAll('input'))n.checked=true;
 if(e.target.id==='shopsDone'){
  const ids=Array.from($('shopmenu').querySelectorAll(':checked'),x=>x.value);
  if(!ids.length)return toast('请至少选择一家店铺');
  go(state.page,state.tab,{ids});return
 }
 if(!e.target.closest('.picker,#open,#rail'))hideMenus()
});
for(const [btn,id] of [['shop','shopmenu'],['dateBtn','datemenu']])$(btn).onclick=()=>{
 const hidden=$(id).hidden;hideMenus();$(id).hidden=!hidden;$(btn).setAttribute('aria-expanded',String(hidden))
};
$('datemenu').onsubmit=e=>{
 e.preventDefault();const lo=$('lo').value,hi=$('hi').value;
 if(lo>hi){$('datewarn').textContent='开始日期不能晚于结束日期';return}
 $('datewarn').textContent='';go(state.page,state.tab,{lo,hi})
};
window.onpopstate=()=>{window.DeskMotion?.cancel();hideMenus();params();render().then(()=>{if(location.hash==='#report')revealReport()})};
load().then(()=>{if(location.hash==='#report')revealReport()})
