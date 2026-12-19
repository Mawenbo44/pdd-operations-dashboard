'use strict';
window.DecisionDesk=(()=>{
 const sections={compare:[1],sales:[2,3,19],products:[4,5,6,18,21,23,25,27,28,29],traffic:[7,8,24,26],ads:[9,10,22],returns:[11,20],
  costs:[12,25,28],profit:[13,12,21],funds:[14,15,16],health:[17,18],tasks:[17]};
 const priorities={'待核':0,'关注':1,'增长':2,'稳定':3,'样本不足':4};
 const tone={'待核':'check','关注':'warn','增长':'up','稳定':'ok','样本不足':'low'};
 const status=c=>`<span class="dc-state dc-${tone[c.status]}">${esc(c.status)}</span>`;
 const mark=c=>String(c.id).padStart(2,'0');
 const rank=(a,b)=>(a.priority??60)-(b.priority??60)||priorities[a.status]-priorities[b.status]||
  Math.abs(b.impact||0)-Math.abs(a.impact||0)||a.id-b.id;
 const header=(name,body)=>`<div class="dc-label"><b>${esc(name)}</b><span>${esc(body)}</span></div>`;
 const call=(c,i)=>`<article class="dc-fact">
    <div class="dc-name">${status(c)}<strong>${esc(c.label)}</strong><small>${esc(c.sample)}${c.stamp?' · 更新 '+esc(c.stamp.slice(5,16).replace('T',' ')):''}</small></div>
    <h3>${esc(c.fact)}</h3>
    ${c.evidence?header('依据',c.evidence):''}${header('建议',c.action)}${header('复核',c.check)}
    ${c.stop?header('边界',c.stop):''}
    <div class="dc-foot"><span>${esc(c.basis)} ${c.url?'<a href="'+esc(c.url)+'" target="_blank" rel="noopener noreferrer">查看原文</a>':''}</span>
    ${c.canPlan?'<button class="text" data-plan="'+i+'">加入计划</button>':''}
    ${c.shop?'<button class="text" data-ask="'+i+'">追问助手</button>':''}
    <button class="text" data-proof="${i}">查看明细${icon('right')}</button></div>
   </article>`;
 function groupHtml(group,all,open=false){
  const c=group[0],shops=group.length>1?'（另有 '+(group.length-1)+' 家）':'';
  return `<details class="dc-card" data-num="${c.id}" data-tone="${tone[c.status]}" ${open?'open':''}>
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
   return (a.priority??60)-(b.priority??60)||priorities[a.status]-priorities[b.status]||weight(a)-weight(b)||rank(a,b)
  });
  for(const c of sorted){
   if(c.status==='样本不足'||c.status==='稳定'||c.priority>=100)continue;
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
   ${picks.length?`<div class="dc-picks" style="--dc-n:${picks.length}">${picks.map(c=>`<button class="dc-pick" data-tone="${tone[c.status]}" data-pick="${cards.indexOf(c)}">
    <span>${status(c)} <b>${esc(c.name)}</b> · ${esc(c.label)}</span><span>${esc(c.fact)}</span>
    <span class="dc-next">${esc(c.action)}</span></button>`).join('')}</div>`:
    '<p>本期暂无优先行动。可查看各场景的观察结果和样本情况。</p>'}`
 }
 function brief(data,cards){
  const quick=priority(cards);
  return '<section class="dc-brief"><h3>先做这几件事</h3>'+
   (quick.length?'<div class="dc-picks" style="--dc-n:'+quick.length+'">'+quick.map(c=>
    `<button class="dc-pick" data-tone="${tone[c.status]}" data-pick="${cards.indexOf(c)}">
      <span>${status(c)}<b>${esc(c.name)}</b></span>
      <small>${esc(c.label)} · ${esc(c.owner||'运营')}</small>
      <span>${esc(c.fact)}</span><span class="dc-next">${esc(c.action)}</span></button>`).join('')+'</div>':'<p>暂无优先事项。展开下方场景查看依据。</p>')+
   data.shops.map((s,k)=>{
    if(!s.book)return '';
    const p=s.book.profile,owner=state.role==='owner';
    return `<div class="dc-book"><div class="dc-name">${icon('store')}<strong>${esc(s.label)}</strong>
    <small>${esc(p.state)} · ${esc(p.goal)}${p.resume?' · 恢复日 '+esc(p.resume):''} · ${esc(s.coverage)}</small>
    </div><div class="dc-actions">
    ${owner?`<button class="text" data-profile="${k}">经营档案</button>`:''}
    ${[26,27].map(id=>{const index=cards.findIndex(c=>c.shop===s.id&&c.id===id);
      return index<0?'':'<button class="text" data-proof="'+index+'">'+(id===26?'同行对比':'竞品线索')+'</button>'}).join('')}
    <button class="text" data-observe="${k}">原料与历史记录 (${s.book.observations.length})</button>
    <button class="text" data-review="${k}">行动复盘 (${s.book.actions.filter(t=>t.status==='进行中').length})</button></div></div>`
   }).join('')+'</section>'
 }
 function record(box,data,cards){
  const owner=state.role==='owner',write=state.role!=='viewer';
  const select=(key,title,options,value)=>`<label>${title}<select name="${key}">${Object.entries(options).map(([k,v])=>`<option value="${esc(k)}" ${k===value?'selected':''}>${esc(v)}</option>`).join('')}</select></label>`;
  const field=(key,title,value='',type='text',required=true,extra='')=>`<label>${title}<input name="${key}" type="${type}" value="${esc(value)}" ${required?'required':''} ${extra}></label>`;
  const menu=list=>Object.fromEntries(list.map(x=>[x,x]));
  const money=(key,title,value)=>field(key,title,value==null?'':(value/100).toFixed(2),'number',false,'min="0" step="0.01"');
  const decimal=value=>{
   if(value===''||value==null)return null;
   if(!/^\d+(\.\d{1,2})?$/.test(value))throw Error('请填写非负数字，最多两位小数');
   const [a,b='']=value.split('.');
   return Number(a)*100+Number(b.padEnd(2,'0'))
  };
  const form=(op,body,submit)=>`<form class="dc-form" data-op="${op}">${body}<p role="alert" class="loss"></p><button class="primary">${submit}</button></form>`;
  function edit(s,title,html,initial={}){
   dialog(title+' · '+s.label,html);
   const panel=$('details');
   for(const f of panel.querySelectorAll('form.dc-form'))f.onsubmit=async ev=>{
    ev.preventDefault();
    const btn=f.querySelector('button'),error=f.querySelector('[role=alert]');
    const payload={...Object.fromEntries(new FormData(f)),...initial,shop:s.id,mall:s.book.mall,revision:s.book.revision,op:f.dataset.op};
    btn.disabled=true;error.textContent='';
    try{
     for(const key of ['budget','loss','value'])if(key in payload)payload[key]=decimal(payload[key]);
     if('target' in payload)payload.target=['orders','uv'].includes(payload.metric)?Number(payload.target):decimal(payload.target);
     if('id' in payload)payload.id=Number(payload.id);
     await request('/desk/v1/action',payload);
     $('dialog').close();await load()
    }catch(err){error.textContent=err.message;btn.disabled=false}
   }
  }
  function handle(b){
   const a=b.dataset;
   if(a.plan!==undefined&&write){
    const c=cards[Number(a.plan)],s=data.shops.find(x=>x.id===c.shop);
    if(!s?.book)return;
    const metrics={orders:'支付单数（笔）',uv:'访客（人次）',income:'成交实收（元）',spend:'推广消耗（元）',profit:'经营利润（元）',debited:'退款扣账（元）'};
    edit(s,'加入行动计划','<p>比较今天前后各 7 个完整自然日的全店指标，不含今天。开始前需核齐前 7 天数据。只记录计划，不会改动店铺。</p>'+form('plan',
      field('title','要验证的改变',c.action,'text',true,'maxlength="160"')+field('owner','负责人',c.owner,'text',true,'maxlength="24"')+
      select('metric','观察指标',metrics,({9:'spend',10:'spend',22:'spend',20:'debited',11:'debited',13:'profit',7:'uv'})[c.id]||'orders')+
      select('direction','目标方向',menu(['至少','至多']),[9,10,11,20,22].includes(c.id)?'至多':'至少')+
      field('target','目标值（按上方单位）','','number',true,'min="0" step="0.01"')+field('stopRule','何时停止',c.stop,'text',true,'maxlength="120"'),'记录计划'),{scene:c.id});
    return
   }
   if(a.ask!==undefined){
    const c=cards[Number(a.ask)];
    if($('dialog').open)$('dialog').close();
    $('askOpen').click();
    $('askQuestion').value=c.label+' '+data.shops[0].first+' 至 '+data.shops[0].last+' '+c.name+(c.query&&[20,21,23,25].includes(c.id)?' SKU:'+c.query:'')+(c.id===21?' 每笔省3元划算吗？':'。为什么，先改哪一项，怎样验证？');
    $('askQuestion').focus();
    return
   }
   if(a.profile!==undefined&&owner){
    const s=data.shops[Number(a.profile)],p=s.book.profile;
    edit(s,'经营档案','<p>明确记录的目标和限制将用于后续建议。留空代表尚未设定。</p>'+form('profile',
     select('state','店主确认的状态',menu(['待确认','正常经营','计划暂停','准备复售','已确认可购买']),p.state)+
     select('goal','优先目标',menu(['保利润','稳销量','控退款','促回款']),p.goal)+field('resume','计划恢复日（仅暂停时填写）',p.resume,'date',false)+
     money('budget','日推广预算上限（元）',p.budget)+money('loss','可接受的周利润降幅（元）',p.loss),'保存档案'));
    const f=$('details').querySelector('form'),resume=f.elements.resume;
    const toggle=()=>{resume.disabled=f.elements.state.value!=='计划暂停';resume.parentNode.hidden=resume.disabled};
    f.elements.state.onchange=toggle;toggle()
   }
   if(a.observe!==undefined){
    const s=data.shops[Number(a.observe)];
    edit(s,'原料与历史记录','<p>同行对比和竞品线索随店铺自动更新。原料到仓价按本店一个销售规格的用量折算。相同来源、日期和规格的更正会替代原记录。</p>'+
     (owner?form('observe','<input type="hidden" name="kind" value="原料到仓价">'+
      field('day','报价日',s.last,'date',true,'max="'+today()+'"')+field('source','报价来源','','text',true,'maxlength="60"')+
      field('sku','本店 SKU 编号','','text',true,'maxlength="40"')+field('match','可比条件（产地、等级、运费）','','text',true,'maxlength="100"')+
      field('value','单件原料到仓价（元）','','number',true,'step="0.01" min="0"'),'保存报价'):'')+
     s.book.observations.map(r=>`<article class="dc-entry"><strong>${esc(r.kind)} · ${(r.value/100).toFixed(2)}${r.kind==='同行支付转化率'?'%':' 元'}</strong>
     <p>${esc([r.day,r.source,r.sku,r.match].filter(Boolean).join(' · '))}</p>
     ${owner?form('withdraw','<input type="hidden" name="id" value="'+r.id+'">','撤回此样本'):''}</article>`).join(''));
   }
   if(a.review!==undefined){
    const s=data.shops[Number(a.review)];
    edit(s,'行动复盘',s.book.actions.map(p=>`<article class="dc-entry"><strong>${esc(p.status)} · ${esc(p.title)}</strong>
      <p>${esc(p.owner)} · ${esc(p.start)} 启动，观察至 ${esc(p.due)}</p>
      ${header('停止',p.stopRule)}${header('对照',p.result.text)}${p.note?header('结论',p.note):''}
      ${write&&p.status==='进行中'?form('review','<input type="hidden" name="id" value="'+p.id+'">'+select('status','结果',menu(p.result.actual==null?['已停止']:['已复盘','已停止']))+field('note','实际改动与复核结论','','text',true,'maxlength="180"'),'保存结果'):''}</article>`).join('')||'<p>还没有行动记录。展开一条建议，选择“加入计划”设置目标。</p>')
   }
  }
  box.addEventListener('click',ev=>{
   const b=ev.target.closest('button');if(!b)return;
   if(b.hasAttribute('data-pick')){
    for(const btn of $('details').querySelectorAll('[data-plan],[data-ask]'))btn.onclick=()=>handle(btn)
   }else handle(b)
  })
 }
 function center(box,data,cards){
  const first=data.shops[0];
  const groups=byScene(cards);
  const heading=first?`<span>本期 ${esc(first.first)} 至 ${esc(first.last)}</span><span>上期 ${esc(first.priorFirst)} 至 ${esc(first.priorLast)}</span>`:'等待可用数据';
  const stats=['待核','关注','增长','稳定','样本不足'];
  const counts=stats.map(s=>cards.filter(c=>c.status===s).length);
  box.innerHTML=`<div class="dc-intro">
    <div><h2>经营判断与下一步</h2><div class="dc-dates">${heading}</div></div>
    <div class="dc-kpi"><b>${data.covered} / ${data.selected}</b><span>已读取店铺</span></div>
    <div class="dc-kpi"><b>${groups.length}</b><span>分析场景</span></div>
   </div>
   ${brief(data,cards)}
   <div class="dc-distribution"><h3>场景分析</h3>
     <div aria-hidden="true">${stats.map((s,i)=>counts[i]?`<i data-tone="${tone[s]}" style="flex:${counts[i]}"></i>`:'').join('')}</div>
   </div>
   <div class="dc-tools" role="group" aria-label="按判断筛选">
     ${['全部',...stats].map((s,i)=>`<button data-filter="${s}" data-tone="${tone[s]||'all'}" aria-pressed="${!i}">${s} <b>${i?counts[i-1]:cards.length}</b></button>`).join('')}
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
 function benchmarks(c,lo,hi){
  const p=c.peer||c.competition,stamp=p.checked?String(p.checked).slice(0,16).replace('T',' '):'待同步';
  const row=cols=>'<tr>'+cols.map(x=>'<td>'+esc(x)+'</td>').join('')+'</tr>';
  const grid=(head,body)=>'<div class="dc-ledger"><table><thead><tr>'+head.map(x=>'<th scope="col">'+x+'</th>').join('')+
    '</tr></thead><tbody>'+body+'</tbody></table></div>';
  const intro='<p class="dc-when">'+esc(c.label)+' · 采集 '+esc(stamp)+'</p><h3>'+esc(c.fact)+'</h3>'+
   (c.shop?'<a class="btn" href="'+esc(href('operator','market',{ids:[c.shop]}))+'#op-match">对比相近规格与已售件数</a>':'');
  if(!p.rows?.length)return dialog(c.name,intro+'<p>'+esc(c.action)+'</p>');
  if(c.peer){
   const metrics={uv:'访客数',pv:'浏览量',cfmUvRto:'成交转化率'},order=['uv','pv','cfmUvRto'];
   dialog('同行同层对比',intro+'<p>'+esc(lo)+' 至 '+esc(hi)+' · 成交转化可比 '+esc(p.comparableDays)+' / '+esc(p.selectedDays)+
    ' 天。按日比较，空缺保留为待核。</p><div class="dc-switch">'+order.map(k=>'<button data-metric="'+k+'">'+metrics[k]+'</button>').join('')+
    '</div><div class="dc-market"></div><p>来源为拼多多流量看板。成交转化与支付转化口径不同，差值以百分点表示。</p>');
   const buttons=$('details').querySelectorAll('[data-metric]');
   const paint=metric=>{
    for(const btn of buttons)btn.setAttribute('aria-pressed',String(btn.dataset.metric===metric));
    const ratio=metric==='cfmUvRto',fmt=n=>!Number.isFinite(n)?'待核':ratio?(n*100).toFixed(2)+'%':n.toLocaleString('zh-CN');
    const items=p.rows.filter(r=>r.metric===metric);
    const gaps=items.map(r=>Number.isFinite(r.own)&&Number.isFinite(r.mean)?r.own-r.mean:null);
    const largest=Math.max(0,...gaps.map(Math.abs));
    const market=$('details').querySelector('.dc-market');
    market.innerHTML=items.length?grid(['日期','本店','同层均值','优秀值','与均值差'],items.map((r,i)=>{
     const diff=gaps[i];
     return row([r.day,r.reason||fmt(r.own),fmt(r.mean),fmt(r.excellent),
       diff==null?'—':(diff>0?'+':'')+(ratio?(diff*100).toFixed(2)+' 个百分点':Math.round(diff*100)/100)])
    }).join('')):'<p>所选日期暂无该指标</p>';
    market.querySelectorAll('tbody td:last-child').forEach((cell,i)=>{
     const diff=gaps[i];
     if(diff==null)return;
     cell.className='dc-gap'+(diff<0?' dc-negative':'');
     cell.style.setProperty('--dc-length',(largest?50*Math.abs(diff)/largest:0)+'%')
    })
   };
   for(const btn of buttons)btn.onclick=()=>paint(btn.dataset.metric);
   paint(order.find(m=>p.rows.some(r=>r.metric===m))||'uv')
  }else{
   const rows=p.rows.map(r=>row([r.title,'¥'+(r.cents/100).toFixed(2),r.heat??'—',r.related?'标题相关':'未命中'])).join('');
   dialog('机会商品展示价',intro+'<p>'+esc(p.keyword||'平台推荐')+' · '+esc(p.day)+(p.outsidePeriod?' · 选期外快照':'')+
    ' · 相关 '+esc(p.relatedCount)+' / '+esc(p.rows.length)+' 条</p><p>来源为拼多多机会商品。热度不能折算销量，展示价未核对规格、运费及优惠，不能直接跟价。</p>'+
    grid(['平台标题','展示价','热度','品类筛选'],rows))
  }
 }
 function link(button,all,lo,hi){
  const c=all[Number(button.dataset.proof)];
  if(!c)return;
  if(c.peer||c.competition)return benchmarks(c,lo,hi);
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
  const hi=page==='costs'?shift(today(),-1):state.hi;
  const lo=(home&&hi===state.lo&&hi===shift(today(),-1)||page==='costs')?shift(hi,-6):state.lo;
  if(home&&!homeReady(shift(lo,-days(lo,hi).length),hi))return;
  const el=document.createElement('section');
  el.className='panel dc-box'+(main?' dc-center':home?'':' dc-inline');
  if(home)el.hidden=true;
  else el.innerHTML='<span class="dc-tip">正在核对经营指标…</span>';
  const v=$('view'),anchor=v.querySelector(':scope > :is(.kpis,.orbit-hero)');
  if(main)v.replaceChildren(el);
  else if(anchor)anchor.after(el);
  else v.prepend(el);
  const q=new URLSearchParams({from:lo,to:hi});
  for(const s of chosen())q.append('shop',s.id);
  const path='/desk/v1/decisions?'+q;
  try{
   if(!cache.has(path))cache.set(path,request(path).catch(e=>{cache.delete(path);throw e}));
   const data=await cache.get(path);
   if(ticket!==seq||!el.isConnected)return;
   if(data.missing.length)cache.delete(path);
   if(home&&(data.version!==1||data.missing.length||data.shops.length!==chosen().length||
     chosen().some(s=>!data.shops.some(d=>d.id===s.id&&d.snapshot===byShop.get(s.id)?.snapshot&&
       d.first===lo&&d.last===hi&&d.priorFirst===shift(lo,-days(lo,hi).length)&&d.priorLast===shift(lo,-1)&&
       d.home?.version===1&&d.home.current===true&&d.home.prior===true)))){
    cache.delete(path);el.remove();return
   }
   const cards=[{...data.comparison,label:'所选店铺'},...data.shops.flatMap(s=>
    [...s.cards,...(s.insights||[])].map(c=>({...c,shop:s.id,label:s.label,stamp:s.stamp,
      canPlan:!!s.book&&state.role!=='viewer'&&c.status!=='样本不足'&&c.priority!==100})))].sort(rank);
   const show=home?cards.filter(c=>c.id!==17&&['增长','关注','稳定'].includes(c.status)&&
    ![c.fact,c.action,c.sample,c.evidence].some(t=>/待核|待补|缺成本/.test(t))):main?cards:cards.filter(c=>sections[page].includes(c.id));
   if(home&&!priority(show).length){el.remove();return}
   if(main)center(el,data,show);
   else {
    el.innerHTML=compact(show,lo,hi,home);
    el.hidden=false;
    if(!home&&show.length>1)el.insertAdjacentHTML('beforeend',`<details class="dc-more"><summary>本页全部判断（${show.length}）</summary>${byScene(show).map(g=>groupHtml(g,show)).join('')}</details>`)
   }
   if(data.missing.length)el.insertAdjacentHTML('afterbegin',`<div class="dc-warning">${esc(data.missing.map(x=>x.label).join('、'))} 未读取，以下仅展示可用店铺，未做全店合计。</div>`);
   if(main&&state.all.length>state.shops.length)el.insertAdjacentHTML('afterbegin',`<div class="dc-warning">另有 ${state.all.length-state.shops.length} 条店铺登记未就绪，不在本次分析范围内。</div>`);
   wire(el,show,lo,hi)
   record(el,data,show)
  }catch(e){
   if(ticket!==seq)return;
   if(home){el.remove();return}
   el.innerHTML='<div class="dc-warning">经营分析暂不可用，原始报表仍可单独查看。<button class="text">重试</button></div>';
   el.querySelector('button').onclick=()=>load()
  }
 }
 return {mount}
})();
