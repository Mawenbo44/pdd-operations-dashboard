'use strict';
// Run with node tests/refund_timing.js. Exercise the actual desk renderer with synthetic rows.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'..','work','desk.js'),'utf8');
const ctx=vm.createContext({});
function render(lo,hi,shops,overrides){
 state.lo=lo;state.hi=hi;state.shops=shops;state.ids=shops.map(s=>s.id);
 byShop.clear();
 for(const s of shops)if(s.rows)byShop.set(s.id,{map:new Map(s.rows.map(r=>[r.day,r]))});
 return refundPanels({...summary(),...overrides})
}
// Load the formatting and selection helpers without running the page's event handlers.
vm.runInContext(source.slice(0,source.indexOf('function toast('))+
 source.slice(source.indexOf('function refundTimingPanel('),source.indexOf('function paymentPanel('))+
 render.toString(),ctx);
const first='2026-11-14',last='2026-11-15';
const posting=(completed,posted,principal,coupon,principalCount=+!!principal,couponCount=+!!coupon)=>
 ({completed,posted,principal,coupon,principalCount,couponCount});
const old=posting('2026-11-13',first,555,17,3,2);
const internal=posting(first,last,300,40,2,1);
const later=posting(last,'2026-11-16',125,15,1,2);
const day=(day,props={})=>({day,available:{bills:true,debits:true,unmatchedRefundPosting:false},
 refundPending:0,refundUnallocated:0,unallocatedCouponCases:0,
 debited:0,refundCoupon:0,cashRefund:0,cashRefundCoupon:0,refundTiming:[],...props});
const a=day(first,{debited:500,refundCoupon:50,cashRefund:755,cashRefundCoupon:27,refundTiming:[old,internal]});
const b=day(last,{debited:225,refundCoupon:65,cashRefund:400,cashRefundCoupon:90,refundTiming:[internal,later]});
const shop=(id,rows)=>({id,label:id,rows});
const view=(rows,lo=first,hi=last,overrides)=>ctx.render(lo,hi,[shop('甲店',rows)],overrides);
const timing=html=>html.slice(html.indexOf('跨期扣账核对'));
const pending=html=>{
 assert.doesNotMatch(html,/已对平/);
 assert.match(timing(html),/待核/);
};

const full=view([a,b]);
assert.ok(full.indexOf('跨期扣账核对')>full.indexOf('资金发生日'));
assert.match(full,/本金与退券已对平/);
assert.match(timing(full),/3 笔 · ¥5\.55/);
assert.match(timing(full),/2 笔 · ¥0\.17/);
assert.match(timing(full),/1 笔 · ¥1\.25/);
assert.match(timing(full),/2 笔 · ¥0\.15/);
assert.match(timing(full),/¥11\.55/);
assert.match(timing(full),/¥1\.17/);
assert.doesNotMatch(timing(full),/¥3\.00|¥0\.40/);
// The internal pair becomes a boundary posting when only one date is selected.
for(const d of [a,b]){
 const result=timing(view([d],d.day,d.day));
 assert.match(result,/已对平/);
 assert.match(result,/2 笔 · ¥3\.00/);
 assert.match(result,/1 笔 · ¥0\.40/);
}
const blank=day(first);
assert.match(view([blank],first,first),/本期无跨期扣账/);
assert.match(view([{...a,gaps:['SKU 成本或件数待核']},b]),/已对平/);
assert.match(ctx.render(first,last,[shop('甲店',[a,b]),shop('乙店',[a,b])]),/2 家店逐店已对平/);

// Equal and opposite differences cannot offset between stores or between principal and coupon.
for(const key of ['cashRefund','cashRefundCoupon']){
 const result=ctx.render(first,last,[shop('甲店',[{...a,[key]:a[key]+1},b]),shop('乙店',[a,{...b,[key]:b[key]-1}])]);
 pending(result);
 assert.match(timing(result),/甲店/);
 assert.match(timing(result),/乙店/);
}
pending(view([{...a,cashRefund:756,cashRefundCoupon:26},b]));
pending(view([a]));
pending(ctx.render(first,last,[shop('甲店',[a,b]),shop('乙店',null)]));
pending(view([a,b],first,last,{cashRefund:1154}));
for(const bad of [
 {debited:null},{refundCoupon:null},{cashRefund:null},{cashRefundCoupon:null},
 {refundTiming:null},{refundTiming:undefined},{refundPending:1},{refundPending:null},
 {refundUnallocated:1},{unallocatedCouponCases:1},{available:{bills:false,debits:true}},
 {available:{bills:true,debits:false}},{available:{bills:true,debits:true,unmatchedRefundPosting:true}},
 {refundTiming:[{...old,principalCount:null},internal]},
 {refundTiming:[{...old,couponCount:0},internal]},
 {refundTiming:[{...old,completed:'2026-02-30'},internal]}
])pending(view([{...a,...bad},b]));
console.log('Refund timing checks passed.');
