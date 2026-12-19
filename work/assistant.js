'use strict';
(()=>{
 const pane=$('askPanel'),turns=$('askTurns'),input=$('askQuestion'),send=$('askSend');
 let mode='auto',scope=null,previous='',context,limit=0,turn=0,caps=null;
 const grants=$('askAccess');
 function showAccess(keepInputs=false){
  const a=caps?.access;
  grants.hidden=!a||state.role!=='owner';
  if(grants.hidden){grants.open=false;return}
  grants.querySelector('summary').textContent='在线问答设置 · '+(a.monthlyLimit?
   '本月已用 '+a.used+'/'+a.monthlyLimit+' 次':'未开启');
  if(keepInputs)return;
  $('askApply').textContent=a.enabled?'保存设置':'开启并保存';
  $('askCap').value=a.monthlyLimit||'';
  $('askAccessNote').textContent=''
 }
 async function changeAccess(disable){
  const a=caps?.access,current=scope,note=$('askAccessNote');
  if(!a||state.role!=='owner'||!current||!checkScope()||$('askApply').disabled)return;
  const cap=disable?0:Number($('askCap').value);
  if(!disable&&(!Number.isSafeInteger(cap)||cap<1||cap>1000000||
     !/^\d+$/.test($('askCap').value))){note.textContent='请填写 1 到 1000000 之间的整数上限。';return}
  $('askApply').disabled=$('askDisable').disabled=true;
  try{
   const result=await request('/desk/v1/assistant',{action:'access',enabled:!disable,monthlyLimit:cap,revision:a.revision});
   if(current!==scope)return;
   caps=result;status();showAccess();
   note.textContent=disable?'已停用在线问答。':'设置已保存。'
  }catch{if(current===scope)note.textContent='设置未保存，请重新打开助手核对设置。'}
  finally{$('askApply').disabled=$('askDisable').disabled=false}
 }
 $('askApply').onclick=()=>changeAccess(false);
 $('askDisable').onclick=()=>changeAccess(true);
 $('askCap').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();changeAccess(false)}};
 // On iOS the keyboard shrinks the visual viewport while the layout viewport stays tall.
 const viewport=window.visualViewport;
 const touch=window.matchMedia('(pointer: coarse)');
 function fitPanel(){
  if(!pane.open)return;
  const mobile=viewport&&touch.matches&&viewport.scale===1;
  pane.style.setProperty('--ask-height',mobile?viewport.height+'px':'100dvh');
  pane.style.setProperty('--ask-top',mobile?viewport.offsetTop+'px':'0px');
  pane.classList.toggle('short',mobile&&viewport.height<530);
 }
 viewport?.addEventListener('resize',fitPanel);
 viewport?.addEventListener('scroll',fitPanel);
 function status(){
  const message=$('askStatus');
  if(!caps){message.textContent='正在读取问答状态…';return}
  const a=caps.access;
  if(a&&!a.enabled)message.textContent='在线问答未开启。可在下方设置每月请求上限并开启。';
  else if(a&&a.used>=a.monthlyLimit)message.textContent='本月请求次数已用完。';
  else if(state.role==='viewer')message.textContent='只读成员暂不能使用在线问答。';
  else message.textContent=(mode==='auto'?caps.standard||caps.deep:caps[mode])?
   '在线问答已开启，仅提交问题和相关经营摘要。':'在线问答暂不可用，请稍后重试。'
 }
 status();
 function selectedShops(){
  if(state.noAccess)return [];
  if(state.page!=='operator')return chosen();
  const current=$('opPicker')?.value;
  return chosen().filter(x=>x.id===current)
 }
 function selection(shops=selectedShops()){
  const ids=shops.map(s=>s.id),from=state.lo,to=state.hi;
  return {ids,from,to,key:JSON.stringify([shops.map(s=>[s.id,s.mall,s.label]),from,to,state.role,state.primary])}
 }
 function checkScope(){
  if(!scope||scope.key===selection().key)return true;
  scope=null;reset();
  if(pane.open){pane.close();toast('店铺或日期已变化，请重新打开助手核对范围')}
  return false
 }
 window.DeskAssistant={checkScope};
 // Concentric strokes keep the assistant mark crisp at either drawer width.
 const halo=`<svg class="ask-halo" viewBox="-150 -56 300 112" aria-hidden="true" fill="none">
  <defs>
   <linearGradient id="askSpectrum" x1="0" y1="0" x2="1" y2="1">
    <stop stop-color="#ecfffd"/><stop offset=".24" stop-color="#6cf9dd"/><stop offset=".58" stop-color="#58bcff"/><stop offset="1" stop-color="#bc93ff"/>
   </linearGradient>
   <radialGradient id="askGlow"><stop stop-color="#19dcb9" stop-opacity=".4"/><stop offset=".62" stop-color="#247acc" stop-opacity=".15"/><stop offset="1" stop-color="#348de9" stop-opacity="0"/></radialGradient>
  </defs>
  <ellipse rx="128" ry="56" fill="url(#askGlow)"/>
  <g stroke="url(#askSpectrum)" opacity=".5">
    <path d="M-143 0H-83L-74-9H-56M143 0H83L74 9H56M-118 6H-72L-64 14H-55M118-6H72L64-14H55"/>
    <circle cx="-103" cy="6" r="2" fill="#91d8ff"/><circle cx="103" cy="-6" r="2" fill="#82f5ec"/>
  </g>
  <circle class="ask-ring" r="50" stroke="#73cffb" stroke-width="1.5" stroke-dasharray="1 5.28 1 5.28" opacity=".55"/>
  <g class="ask-core" stroke="url(#askSpectrum)">
   ${Array.from({length:15},(_,i)=>`<ellipse rx="44" ry="23" transform="rotate(${i*12})" stroke-width=".85" opacity=".75"/>`).join('')}
  </g>
  <path d="M0-17Q1-2 17 0Q1 1 0 17Q-1 1-17 0Q-1-2 0-17" fill="url(#askSpectrum)"/>
 </svg>`;
 function reset(){
  ++turn;limit=0;previous='';context=undefined;send.disabled=false;input.value='';
  turns.innerHTML=`<div class="ask-intro">${halo}<h3>今天想先看什么？</h3><p>我会依据当前店铺的经营报表回答。可以直接说“昨天”或“近7天”切换分析日期。</p></div><div class="ask-suggestions"></div>`;
  const prompts=[['chart','近7天最该先做什么？'],['store','竞品价格有参考价值吗，应该跟价吗？'],
   ['back','上月哪个规格快速退款变化最大？'],['box','上月双件每单省3元划算吗？'],
   ['ad','近30天推广还能加预算吗？'],['check','上周的行动达标了吗？']];
  const suggestions=turns.querySelector('.ask-suggestions');
  for(const [symbol,prompt] of prompts){
   const b=document.createElement('button');b.type='button';b.className='ask-suggest';b.innerHTML=icon(symbol)+'<span>'+esc(prompt)+'</span>';
   b.onclick=()=>{input.value=prompt;input.focus()};suggestions.append(b)
  }
 }
 $('askOpen').onclick=async()=>{
  const sel=selectedShops();
  if(!sel.length)return;
  const current=selection(sel);
  if(scope?.key!==current.key)reset();
  scope=current;
  const account=document.createElement('span');
  account.textContent=account.title=sel.length===1?sel[0].label:sel.length+' 家店铺';
  $('askScope').replaceChildren(account,' · '+scope.from+(scope.from===scope.to?'':' 至 '+scope.to));
  pane.showModal();fitPanel();if(!touch.matches)input.focus();caps=null;status();showAccess();
  try{
   const result=await request('/desk/v1/assistant');
   if(current===scope){caps=result;status();showAccess()}
  }catch{if(current===scope)$('askStatus').textContent='在线问答暂不可用，请稍后重试。'}
 };
 $('askClose').onclick=()=>pane.close();
 $('askClear').onclick=reset;
 window.addEventListener('popstate',()=>{pane.close();reset();scope=null});
 $('askOptions').onclick=e=>{
  const b=e.target.closest('[data-mode]');if(!b)return;
  mode=b.dataset.mode;
  for(const btn of $('askOptions').children)btn.setAttribute('aria-pressed',String(btn===b));
  status()
 };
 input.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('askForm').requestSubmit()}};
 const scroll=()=>{turns.scrollTop=turns.scrollHeight};
 $('askForm').onsubmit=async e=>{
  e.preventDefault();
  const q=input.value.trim();
  if(!q||send.disabled||$('askApply').disabled||!pane.open||!scope||!checkScope())return;
  if(touch.matches)input.blur();
  const key=++turn;
  if(!limit||limit>=12){turns.replaceChildren();limit=0}
  limit++;send.disabled=true;input.value='';
  const user=document.createElement('div'),reply=document.createElement('div');
  user.className='ask-user';user.textContent=q;
  reply.className='ask-reply';reply.setAttribute('aria-busy','true');reply.textContent='正在核对报表与可用证据…';
  turns.append(user,reply);scroll();
  const {ids,from,to}=scope;
  try{
   const res=await request('/desk/v1/assistant',{shops:ids,from,to,question:q,mode,previous,context});
   if(key!==turn||!checkScope())return;
   if(res.modelStatus&&(!caps?.access||!res.modelStatus.access||
       res.modelStatus.access.revision>=caps.access.revision)){
    const same=caps?.access?.revision===res.modelStatus.access?.revision;
    caps=res.modelStatus;status();showAccess(same)
   }
   const notice=res.kind==='notice';
   if(!notice&&res.kind!=='answer')throw Error();
   if(!notice){previous=q;context=res.context}
   const title=notice?'提示':res.mode==='deep'?'深度思考':'常规';
   const warning=!notice&&res.warning?'<strong>'+esc(res.warning)+'</strong>':'';
   const legend=!notice&&res.legend?'<small>'+esc(res.legend)+'</small>':'';
   const note=notice?'':legend+'<small>依据所选报表生成，请结合实际情况决策。</small>';
   reply.innerHTML='<div class="ask-meta"><b>'+title+'</b> · '+esc(res.first)+
    (res.first===res.last?'':' 至 '+esc(res.last))+'</div>'+warning+'<p>'+esc(res.answer)+'</p>'+note+'<div class="ask-refs"></div>';
   res.sources.forEach((r,i)=>{
    const btn=document.createElement('button');btn.type='button';btn.textContent='['+(i+1)+'] '+r.title;
    const caution='最新关联明细，可能与原补充查询不同';
    if(r.supplemental)btn.textContent+=' · '+caution;
    btn.onclick=()=>{
     const [page,tab]=r.target.split('.');
     const targets=r.shop?[r.shop]:(res.context?.shops||ids);
     if(!checkScope()||!tabs[page]?.[tab]||!targets.length||targets.some(id=>!ids.includes(id)))return;
     pane.close();go(page,tab,{ids:targets,lo:res.first,hi:res.last,view:r.query||''});
     if(r.supplemental)toast(caution)
    };
    reply.querySelector('.ask-refs').append(btn)
   })
  }catch{
   if(key===turn){reply.textContent='这次未能获取回答，请稍后重试。';if(!input.value)input.value=q}
  }finally{
   if(key===turn){
    send.disabled=false;
    reply.removeAttribute('aria-busy');
    // A long answer opens at its first line. Preserve the position of readers revisiting older turns.
    if(pane.open){
     const start=reply.getBoundingClientRect().top-turns.getBoundingClientRect().top;
     if(start<=turns.clientHeight)turns.scrollTop+=Math.max(0,start-14);
     if(!touch.matches)input.focus({preventScroll:true})
    }
   }
  }
 };
})();
