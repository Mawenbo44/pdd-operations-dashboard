'use strict';
window.DecisionDesk=(()=>{
 const sections={compare:[1],sales:[2,3],products:[4,5,6],traffic:[7,8],ads:[9,10],returns:[11],
  costs:[12],profit:[13,12],funds:[14,15,16],health:[17],tasks:[17]};
 const priorities={'待核':0,'关注':1,'增长':2,'稳定':3,'样本不足':4};
 const tone={'待核':'check','关注':'warn','增长':'up','稳定':'ok','样本不足':'low'};
 const status=c=>`<span class="dc-state dc-${tone[c.status]}">${esc(c.status)}</span>`;
 const mark=c=>String(c.id).padStart(2,'0');
 const rank=(a,b)=>priorities[a.status]-priorities[b.status]||
  Math.abs(b.impact||0)-Math.abs(a.impact||0)||a.id-b.id;
 const header=(name,body)=>`<div class="dc-label"><b>${esc(name)}</b><span>${esc(body)}</span></div>`;
 const call=(c,i)=>`<article class="dc-fact">
    <div class="dc-name">${status(c)}<strong>${esc(c.label)}</strong><small>${esc(c.sample)}${c.stamp?' · 更新 '+esc(c.stamp.slice(5,16).replace('T',' ')):''}</small></div>
    <h3>${esc(c.fact)}</h3>
    ${c.evidence?header('依据',c.evidence):''}${header('建议',c.action)}${header('复核',c.check)}
    <div class="dc-foot"><span>${esc(c.basis)}</span><button class="text" data-proof="${i}">查看明细${icon('right')}</button></div>
   </article>`;
 function groupHtml(group,all,open=false){
  const c=group[0],shops=group.length>1?'（另有 '+(group.length-1)+' 家）':'';
  return `<details class="dc-card" data-num="${c.id}" ${open?'open':''}>
   <summary><span class="dc-no">${mark(c)}</span><strong>${esc(c.name)}</strong>${status(c)}
    <span class="dc-summary">${esc(c.label)} · ${esc(c.fact)}${shops}</span>${icon('right')}</summary>
   <div class="dc-list">${group.map(x=>call(x,all.indexOf(x))).join('')}</div></details>`
 }
 function byScene(cards){
  const groups=new Map();
  for(const c of cards){
   if(!groups.has(c.id))groups.set(c.id,[]);
   groups.get(c.id).push(c)
  }
  return [...groups.values()]
 }
 function priority(cards){
  const picks=[],seen=new Set();
  const causes=[12,10,11,17,5,2,7,9];
  const sorted=cards.slice().sort((a,b)=>{
   const weight=c=>causes.includes(c.id)?causes.indexOf(c.id):causes.length;
   return priorities[a.status]-priorities[b.status]||weight(a)-weight(b)||rank(a,b)
  });
  for(const c of sorted){
   if(c.status==='样本不足'||c.status==='稳定')continue;
   const kind=c.status==='待核'&&[4,12,13].includes(c.id)?'cost':c.status==='待核'&&[9,10].includes(c.id)?'ads':c.id;
   if(seen.has(kind))continue;
   seen.add(kind);picks.push(c);
   if(picks.length===3)break
  }
  return picks
 }
 function compact(cards,lo,hi,home){
  const picks=home?priority(cards):cards.slice(0,1);
  const cap=home?'优先查看':'经营提示';
  return `<div class="dc-caption"><strong>${cap}</strong><small>${esc(lo.slice(5))} 至 ${esc(hi.slice(5))}</small>
   <button class="text" data-open-center>全部决策${icon('right')}</button></div>
   ${picks.length?`<div class="dc-picks" style="--dc-n:${picks.length}">${picks.map(c=>`<button class="dc-pick" data-pick="${cards.indexOf(c)}">
    <span>${status(c)} <b>${esc(c.name)}</b> · ${esc(c.label)}</span><span>${esc(c.fact)}</span>
    <span class="dc-next">${esc(c.action)}</span></button>`).join('')}</div>`:
    '<p>本期暂无优先行动。可查看各场景的观察结果和样本情况。</p>'}`
 }
 function center(box,data,cards){
  const first=data.shops[0];
  const groups=byScene(cards);
  const heading=first?`本期 ${first.first} 至 ${first.last}　/　上期 ${first.priorFirst} 至 ${first.priorLast}`:'等待可用数据';
  const stats=['待核','关注','增长','稳定','样本不足'];
  box.innerHTML=`<div class="dc-intro">
    <div><h2>经营判断与下一步</h2><span>${esc(heading)}</span></div>
    <div class="dc-kpi"><b>${data.covered} / ${data.selected}</b><span>已读取店铺</span></div>
    <div class="dc-kpi"><b>${groups.length}</b><span>分析场景</span></div>
   </div>
   <div class="dc-tools" role="group" aria-label="按判断筛选">
     ${['全部',...stats].map((s,i)=>`<button data-filter="${s}" aria-pressed="${!i}">${s} <b>${i?cards.filter(c=>c.status===s).length:cards.length}</b></button>`).join('')}
   </div>
   <p class="dc-tip">筛选数量按判断条数统计，同一场景合并展示。点击展开各店建议和复核方法。库存按最新快照，今日未结数据不参与两期比较。</p>
   <div class="dc-groups"></div>`;
  const list=box.querySelector('.dc-groups');
  function paint(filter){
   const g=filter==='全部'?groups:byScene(cards.filter(x=>x.status===filter));
   list.innerHTML=g.map(v=>groupHtml(v,cards)).join('')||empty('当前筛选没有结果','切换到全部查看其他判断。');
   for(const b of box.querySelectorAll('[data-filter]'))b.setAttribute('aria-pressed',b.dataset.filter===filter?'true':'false');
  }
  box.querySelector('.dc-tools').onclick=e=>{
   const b=e.target.closest('[data-filter]');if(b)paint(b.dataset.filter)
  };
  paint('全部')
 }
 function link(button,all,lo,hi){
  const c=all[Number(button.dataset.proof)];
  if(!c)return;
  const [page,tab]=c.target.split('.');
  go(page,tab,{lo,hi,ids:c.shop?[c.shop]:state.ids,view:c.query||''})
 }
 function wire(box,cards,lo,hi){
  box.addEventListener('click',e=>{
   const b=e.target.closest('button');
   if(!b)return;
   if(b.hasAttribute('data-open-center'))return go('decisions','',{lo,hi});
   if(b.hasAttribute('data-proof'))return link(b,cards,lo,hi);
   if(b.hasAttribute('data-pick')){
    const c=cards[Number(b.dataset.pick)];
    dialog(c.name,call(c,cards.indexOf(c)));
    $('details').querySelector('[data-proof]').onclick=e=>link(e.currentTarget,cards,lo,hi)
   }
  })
 }
 async function mount(ticket){
  const page=state.page,main=page==='decisions',home=page==='home';
  if(!main&&!home&&!sections[page])return;
  const el=document.createElement('section');
  el.className='panel dc-box'+(main?' dc-center':'');
  el.innerHTML='<span class="dc-tip">正在核对经营指标…</span>';
  const v=$('view');
  if(main)v.replaceChildren(el);
  else if(v.firstElementChild?.classList.contains('kpis'))v.firstElementChild.after(el);
  else v.prepend(el);
  const hi=page==='costs'?shift(today(),-1):state.hi;
  const lo=(home&&hi===state.lo&&hi===shift(today(),-1)||page==='costs')?shift(hi,-6):state.lo;
  const q=new URLSearchParams({from:lo,to:hi});
  for(const s of chosen())q.append('shop',s.id);
  const path='/desk/v1/decisions?'+q;
  try{
   if(!cache.has(path))cache.set(path,request(path).catch(e=>{cache.delete(path);throw e}));
   const data=await cache.get(path);
   if(ticket!==seq||!el.isConnected)return;
   if(data.missing.length)cache.delete(path);
   const cards=[{...data.comparison,label:'所选店铺'},...data.shops.flatMap(s=>
    s.cards.map(c=>({...c,shop:s.id,label:s.label,stamp:s.stamp})))].sort(rank);
   const show=main||home?cards:cards.filter(c=>sections[page].includes(c.id));
   if(main)center(el,data,show);
   else {
    el.innerHTML=compact(show,lo,hi,home);
    if(!home&&show.length>1)el.insertAdjacentHTML('beforeend',`<details class="dc-more"><summary>本页全部判断（${show.length}）</summary>${byScene(show).map(g=>groupHtml(g,show)).join('')}</details>`)
   }
   if(data.missing.length)el.insertAdjacentHTML('afterbegin',`<div class="dc-warning">${esc(data.missing.map(x=>x.label).join('、'))} 未读取，以下仅展示可用店铺，未做全店合计。</div>`);
   if(main&&state.all.length>state.shops.length)el.insertAdjacentHTML('afterbegin',`<div class="dc-warning">另有 ${state.all.length-state.shops.length} 条店铺登记未就绪，不在本次分析范围内。</div>`);
   wire(el,show,lo,hi)
  }catch(e){
   if(ticket!==seq)return;
   el.innerHTML='<div class="dc-warning">经营分析暂不可用，原始报表仍可单独查看。<button class="text">重试</button></div>';
   el.querySelector('button').onclick=()=>load()
  }
 }
 return {mount}
})();
