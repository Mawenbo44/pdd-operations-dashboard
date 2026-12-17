'use strict';
(()=>{
 const pane=$('askPanel'),turns=$('askTurns'),input=$('askQuestion'),send=$('askSend');
 let mode='auto',scope='',previous='',context,limit=0,turn=0,caps=null;
 const labels={standard:'常规',deep:'深度'};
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
  const names={standard:'DeepSeek',deep:caps?.deepProvider==='deepseek'?'DeepSeek':'GPT'};
  for(const btn of $('askOptions').children){
   const k=btn.dataset.mode;
   if(k in labels)btn.textContent=labels[k]+(caps?' · '+(caps[k]?names[k]:'本地'):'')
  }
  if(!caps){$('askStatus').textContent='正在读取模型状态…';return}
  const enabled=Object.keys(labels).filter(k=>caps[k]&&(mode==='auto'||mode===k));
  const lines=enabled.map(k=>k==='standard'?'DeepSeek 常规':names[k]==='DeepSeek'?'DeepSeek 深度思考':'GPT-6.3 Astra 深度思考');
  const extra=enabled.includes('deep')&&caps.deepFallback==='deepseek'?'GPT 无法连接时由 DeepSeek 深度思考回答。':'';
  $('askStatus').textContent=lines.length?'已配置 '+lines.join('、')+'。'+extra+'仅提交问题和相关经营摘要。':'当前使用本地分析，问题和数据不会发送给外部模型。'
 }
 status();
 function selectedShops(){
  const current=state.page==='operator'?$('opPicker')?.value:null;
  return current?chosen().filter(x=>x.id===current):chosen()
 }
 function reset(){
  ++turn;limit=0;previous='';context=undefined;send.disabled=false;input.value='';
  turns.innerHTML='<div class="ask-intro"><h3>今天想先看什么？</h3><p>我会依据当前店铺的经营报表回答。可以直接说“昨天”或“近7天”切换分析日期。</p></div>';
  for(const prompt of ['近7天最该先做什么？','竞品价格有参考价值吗，应该跟价吗？','上月哪个规格快速退款变化最大？','上月双件每单省3元划算吗？','近30天推广还能加预算吗？','上周的行动达标了吗？']){
   const b=document.createElement('button');b.type='button';b.className='ask-suggest';b.textContent=prompt;
   b.onclick=()=>{input.value=prompt;input.focus()};turns.append(b)
  }
 }
 $('askOpen').onclick=async()=>{
  if(!chosen().length||state.noAccess)return;
  const sel=selectedShops();
  const id=JSON.stringify([sel.map(x=>x.id),state.lo,state.hi,state.role]);
  if(scope!==id){reset();scope=id}
  const account=document.createElement('span');
  account.textContent=account.title=sel.length===1?sel[0].label:sel.length+' 家店铺';
  $('askScope').replaceChildren(account,' · '+state.lo+(state.lo===state.hi?'':' 至 '+state.hi));
  pane.showModal();fitPanel();if(!touch.matches)input.focus();caps=null;status();
  try{caps=await request('/desk/v1/assistant');status()}catch{$('askStatus').textContent='模型状态暂不可用，请稍后重试。'}
 };
 $('askClose').onclick=()=>pane.close();
 $('askClear').onclick=reset;
 window.addEventListener('popstate',()=>{pane.close();reset();scope=''});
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
  if(!q||send.disabled||state.noAccess)return;
  if(touch.matches)input.blur();
  const key=++turn;
  if(!limit||limit>=12){turns.replaceChildren();limit=0}
  limit++;send.disabled=true;input.value='';
  const user=document.createElement('div'),reply=document.createElement('div');
  user.className='ask-user';user.textContent=q;
  reply.className='ask-reply';reply.setAttribute('aria-busy','true');reply.textContent='正在核对报表与可用证据…';
  turns.append(user,reply);scroll();
  const ids=selectedShops().map(x=>x.id);
  try{
   const res=await request('/desk/v1/assistant',{shops:ids,from:state.lo,to:state.hi,question:q,mode,previous,context});
   if(key!==turn)return;
   previous=q;context=res.context;
   const source=res.provider==='local'?'本地分析':res.model;
   const depth=res.mode==='deep'?(res.provider==='local'?'深度请求':'深度思考'):'常规';
   reply.innerHTML=`<div class="ask-meta"><b>${esc(source)}</b> · ${depth} · ${esc(res.first)}${res.first===res.last?'':' 至 '+esc(res.last)}</div><p>${esc(res.answer)}</p><small>${esc(res.reason)}</small><div class="ask-refs"></div>`;
   res.sources.forEach((r,i)=>{
    const btn=document.createElement('button');btn.type='button';btn.textContent='['+(i+1)+'] '+r.title;
    btn.onclick=()=>{
     const [page,tab]=r.target.split('.');
     if(!tabs[page]?.[tab]||r.shop&&!ids.includes(r.shop))return;
     pane.close();go(page,tab,{ids:r.shop?[r.shop]:(res.context?.shops||ids),lo:res.first,hi:res.last,view:r.query||''})
    };
    reply.querySelector('.ask-refs').append(btn)
   })
  }catch(e){
   if(key===turn){reply.textContent='这次未能读取完整数据。'+e.message;if(!input.value)input.value=q}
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
