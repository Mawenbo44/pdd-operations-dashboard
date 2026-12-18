'use strict';
window.OpsDesk=(()=>{
 const endpoint='/desk/v1/operations';
 const names={pending:'待审批',approved:'已通过',draft:'待核对',simulated:'演练完成',rejected:'已驳回',blocked:'未通过检查',cancelled:'已撤销',refused:'已驳回',submitted:'已送平台',uncertain:'回执待核',editing:'待编辑',reviewing:'平台审核中',unknown:'审核待核',done:'已完成',saved:'已保存',archived:'已归档',keep:'保留',stop:'停止',adjust:'调整'};
 const labels={budget:'预算设置',scan:'生成复核任务',scheduled:'同步后复核',approve:'批准',reject:'驳回',confirm:'提交平台',check:'权限检查',review:'跟踪审核',draft:'生成草稿',offer:'保存报价',trial:'测款申请',feedback:'复盘反馈',task:'运营任务',request:'申请发布',rehearse:'申请演练',discard:'撤销',archive:'归档报价',restore:'恢复报价',finish:'记录执行'};
 Object.assign(labels,{plan:'生成经营方案',selectPlan:'确认经营方案',launchDraft:'保存上新草稿',launchTrial:'申请新品测款'});
 Object.assign(names,{planned:'待选方案',selected:'已确认方案',drafted:'已保存草稿'});
 const fieldNames={name:'商品名称',brand:'品牌',category:'商品类目',origin:'产地',sku:'销售规格',materials:'材质或配料',description:'已核实的商品特点',logistics:'发货与物流',units:'每单件数',cost:'单件采购成本',shipping:'运费',pack:'包装费',ad:'推广费',risk:'风险预留',feeBps:'平台费率',targetBps:'目标利润率',price:'拼团标价',promo:'商家优惠',stock:'可售件数',catId:'末级类目 ID',templateId:'运费模板 ID',specId:'规格 ID',singlePrice:'单买价',image:'官方主图地址'};
 const amounts=['cost','shipping','pack','ad','risk','feeBps','targetBps','price','promo','singlePrice'];
 const writable=()=>state.role!=='viewer', owner=()=>state.role==='owner';
 const pct=n=>ok(n)?(n/100).toFixed(2)+'%':'—';
 const when=s=>esc(s?.slice(0,16).replace('T',' ')||'暂无');
 const section=(heading,body,tail='')=>`<section class="panel op-section"><div class="paneltop"><h2>${esc(heading)}</h2>${tail}</div>${body}</section>`;
 const tag=s=>{
  const blocked=['blocked','rejected','refused','uncertain','stop'].includes(s);
  const waiting=['pending','draft','reviewing','adjust','尚未开通'].includes(s);
  return `<span class="op-tag ${blocked?'op-bad':waiting?'op-wait':''}">${esc(names[s]||s)}</span>`
 };
 const action=(key,title,id='',cls='')=>`<button type="button" class="${cls}" data-op="${key}" data-id="${esc(id)}">${esc(title)}</button>`;
 const links=(tab,title,cls='')=>`<button type="button" data-go="operator" data-tab="${tab}" class="${cls}">${esc(title)}</button>`;
 const lineItems=entries=>`<div class="op-numbers">${entries.map(([a,b])=>`<span>${esc(a)}<b>${esc(b)}</b></span>`).join('')}</div>`;
 const warnings=values=>values?.length?`<ul class="op-notes">${values.map(t=>`<li>${esc(t)}</li>`).join('')}</ul>`:'';
 const input=(name,title,type='text',value='',attr='')=>`<label class="op-field">${esc(title)}<input type="${type}" name="${name}" value="${esc(value)}" ${attr}></label>`;
 const currency=(name,title,value='')=>input(name,title+'（元）','number',ok(value)?(value/100).toFixed(2):'','min="0" step=".01" required');
 const textArea=(name,title)=>`<label class="op-field op-wide">${esc(title)}<textarea rows="2" maxlength="500" name="${name}" required></textarea></label>`;
 const nonce=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
 const cents=s=>{
  if(s==null||s==='')return null;
  if(!/^\d*(?:\.\d{0,2})?$/.test(s))throw Error('金额或费率最多保留两位小数');
  const [a,b='']=s.split('.');return Number(a)*100+Number(b.padEnd(2,'0'))
 };
 const int=s=>s===''||s==null?null:Number(s);
 const post=(x,op,args={},token=nonce())=>request(endpoint,{...args,op,shop:x.shop,mall:x.mall,nonce:token});
 // Persist only an opaque intent digest and per-shop random keys in this tab.
 // Interrupted batches resume with the same keys. Finishing retires the
 // intent so an explicit new task may use the same title and amount.
 const pendingTasks=new Map();
 async function sendTasks(shops,op,args,active){
  const ordered=[...shops].sort((a,b)=>a.shop.localeCompare(b.shop));
  const intent=JSON.stringify([ordered.map(x=>[x.shop,x.mall]),op,args]);
  const digest=crypto.subtle&&await crypto.subtle.digest('SHA-256',new TextEncoder().encode(intent));
  const key=digest?'ops-task-'+Array.from(new Uint8Array(digest),v=>v.toString(16).padStart(2,'0')).join(''):intent;
  let batch=pendingTasks.get(key);
  if(!batch&&digest){
   try{batch=JSON.parse(sessionStorage.getItem(key))}catch{}
  }
  if(!Array.isArray(batch)||batch.length!==ordered.length||
     !batch.every(x=>typeof x?.done==='boolean'&&/^[a-f0-9]{32}$/.test(x.token))){
   batch=ordered.map(()=>({token:nonce(),done:false}))
  }
  function save(){
   const complete=batch.every(x=>x.done);
   if(complete)pendingTasks.delete(key);else pendingTasks.set(key,batch);
   if(digest){
    try{if(complete)sessionStorage.removeItem(key);else sessionStorage.setItem(key,JSON.stringify(batch))}catch{}
   }
  }
  const failed=[];
  for(const [i,shop] of ordered.entries()){
   if(!active())break;
   if(batch[i].done)continue;
   save();
   try{
    const reply=await post(shop,op,args,batch[i].token);
    if(!reply?.id)throw Error('未收到任务编号');
    batch[i].done=true;save()
   }catch(error){
    if(ordered.length===1)throw error;
    failed.push(shop.label)
   }
  }
  return failed
 }
 let picked='',seed=null,qty=1;
 function preview(r){
  const p=r.product,c=p.pricing;
  return `<div class="op-result"><div>${tag(p.generator==='deepseek'?'DeepSeek 排版':'本地生成')} ${esc(p.model||'')}</div><h3>${esc(p.title)}</h3>
   <p>${esc(p.description)}</p>${p.titles.length>1?`<details><summary>备选标题</summary>${warnings(p.titles.slice(1))}</details>`:''}
   ${warnings(p.bullets)}
   ${lineItems([['单笔预计结余',money(c.net)],['预计利润率',pct(c.marginBps)],['保本标价',money(c.breakEven)],['目标标价',money(c.target)],['最高推广费',money(c.maxAd)],['最高商家优惠',money(c.maxPromo)],['优惠后金额',money(c.receipt)],['商品及单笔支出',money(c.total)],['平台费用',money(c.fee)]])}
   <p>最高推广费按当前优惠范围计算，最高商家优惠按当前推广费计算。两项同时调整时请重新试算。</p>
   ${warnings(p.checks)}</div>`
 }
 function studio(x,initial){
  if(!writable())return empty('当前账号仅可查看','请到上架与审核查看本店已保存的草稿。');
  const fields=keys=>keys.split(' ').map(k=>{
   const scaled=amounts.includes(k),numeric=scaled||['stock','units'].includes(k);
   const v=initial[k]??(k==='units'?1:'');
   return input(k,fieldNames[k]+(scaled?k.endsWith('Bps')?'（%）':'（元）':''),numeric?'number':'text',
    scaled&&ok(v)?(v/100).toFixed(2):v,numeric?`min="${k==='units'?1:0}" step="${scaled?'.01':'1'}" ${k.endsWith('Bps')?'max="100"':''}`:k==='name'?'required maxlength="120"':k==='image'?'maxlength="500" placeholder="https://…"':'maxlength="160"')
  }).join('');
  return `<div class="op-split"><form id="opStudio" class="op-stack">
   ${section('商品资料',`<div class="op-fields">${fields('name sku category brand origin materials description logistics')}</div>`)}
   ${section('单笔定价',`<p>采购成本按件填写，其他金额按整单填写。确实无支出请填 0，留空会标记为待核。</p>
    <div class="op-fields">${fields('units stock cost shipping pack ad risk promo price singlePrice feeBps targetBps')}</div>`)}
   ${section('发布资料',`<p>保存草稿或演练可以留空。正式上架还需使用商家已审核的类目模板和平台图片。</p>
    <div class="op-fields">${fields('catId templateId specId image')}</div>`)}
   <div class="op-controls"><button value="estimate">生成预览与试算</button><button value="save">保存草稿</button><button class="primary" value="ai">AI 生成并保存</button></div>
   <p>AI 只根据字段类型和长度安排标题、卖点顺序。产品事实、售价和利润由本地处理。</p>
   </form><div class="op-stack">${section('文案与利润试算','<div id="opPreview">'+empty('填写商品资料后生成预览','成本、售价或费率缺失时保留空值。')+'</div>',links('drafts','草稿箱','text'))}
   <div id="opArt"></div></div></div>`
 }
 function draftCard(x,d){
  const id=d.id,p=d.product,q=d.preview,report=d.reviewed?d.report:d.submission||d.report;
  const pending=d.state==='pending',live=d.mode==='live',editable=['draft','blocked','refused','simulated'].includes(d.state);
  const maySubmit=!d.demo&&!d.launchBlocks?.length;
  const trace=d.submission?.goodsId;
  const approved=d.state==='approved'&&live&&!d.demo&&report?.state==='approved'&&report.goodsId===trace&&
    report.commitId===d.submission?.commitId&&/^[1-9]\d{0,19}$/.test(trace);
  const controls=[];
  if(writable()){
   if(!p.variants?.length)controls.push(action('copy','复制为新草稿',id));
   if(editable)controls.push(action('rehearse','申请上架演练',id));
   if(owner()&&editable&&maySubmit)controls.push(action('check','核验平台权限',id));
   if(editable&&maySubmit&&d.lastCheck&&d.report?.ready&&q.ready)controls.push(action('request','申请正式上架',id,'primary'));
   if(owner()&&pending){
    if(!live||maySubmit)controls.push(action(live?'confirm':'sim',live?'核对并正式发布':'批准演练',id,'primary'));
    controls.push(action('denyDraft','驳回',id))
   }
   if(owner()&&trace&&['submitted','reviewing','editing','unknown','uncertain'].includes(d.state))controls.push(action('review','查询审核结果',id));
   if(editable||pending)controls.push(action('discard','撤销',id,'text'))
  }
  const bundle=!!p.variants?.length;
  const heading=bundle?p.variants.length+' 个规格 · 逐项核对价格及库存':(p.input.sku||'规格待补')+' · 拼团 '+money(p.input.price)+' · 单买 '+money(p.singlePrice)+' · 库存 '+fmt(p.input.stock)+' 件';
  return section(p.title,`<div class="op-line"><span>${esc(heading)}</span><small>${when(d.checked)}</small></div>
    ${bundle?window.OpsLaunch.draftInfo(d):''}
    ${pending?note(live?'正式上架申请会将商品提交至拼多多审核，请逐项核实。':'本次为工作台演练，不会提交给拼多多。'):''}
    ${d.state==='simulated'?note(maySubmit?'演练记录已保存，未发送平台。正式发布仍须完成下列检查。':'演练记录已保存，未发送平台。此草稿无法正式发布。'):''}
    ${d.state==='uncertain'?note('提交结果不确定，请到官方后台核查。不要重复发布。'):''}
    ${d.state==='refused'?note(d.reason):''}
    ${trace?note('平台商品 '+trace+' · 提交号 '+(d.submission.commitId||'待核')):''}
    ${approved?`<a class="btn" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" href="https://mobile.yangkeduo.com/goods.html?goods_id=${esc(trace)}">到买家页核对商品 ↗</a>`:''}
    ${report?note([report.message,report.rejectReason].filter(Boolean).join(' · ')):''}
    <details class="op-more" ${pending&&live?'open':''}><summary>商品详情与发布检查 · ${q.blockers?.length||0} 项待确认</summary>
    ${bundle?'<p>'+esc(p.description)+'</p>':preview(d)}<p>类目 ${esc(p.catId||'待补')} · 运费模板 ${esc(p.templateId||'待补')}${bundle?'':' · 规格 '+esc(p.specId||'待补')}</p>
    <p>主图 ${esc(d.image||'待补')}</p>
    ${q.summary?.detailGallery?`<p>参考价 ${money(q.summary.marketPrice)}${bundle?'':' · 可售整单 '+fmt(q.summary.quantity)+' · 重量 '+fmt(q.summary.weight)+' 克'} · 发货承诺 ${fmt(q.summary.shipmentLimitSecond/3600)} 小时</p>
    <p>七天无理由退换 ${q.summary.isRefundable?'支持':'不支持'} · 假一赔十 ${q.summary.isFolt?'支持':'不支持'}</p>
    ${bundle?'':warnings(q.summary.detailGallery)}<p>商品属性 ${esc(JSON.stringify(q.summary.goodsProperties))}</p>
    ${bundle?'':'<p>规格属性 '+esc(JSON.stringify(q.summary.skuProperties))+'</p>'}`:''}
    ${report?.ruleDigest?note('类目核验摘要 '+report.ruleDigest):''}
    ${warnings(q.blockers)}${warnings(report?.blockers)}</details>
    <div class="op-controls" data-draft="${id}">${controls.join('')}</div>`,tag(d.state))
 }
 function drafts(x){
  return section('拼多多发布权限',`<p>${esc(x.publishing.message||'请核对平台授权。')}</p>
  <p>平台模板决定类目、素材与物流要求。演练仅在本系统流转。正式发布需要管理员在线核验并二次确认。</p>
  <div class="op-controls"><a class="btn" href="https://mms.pinduoduo.com/goods/category" target="_blank" rel="noopener noreferrer">打开官方发布页 ↗</a>
  ${links('launch','AI 智能上新','primary')}${links('studio','制作商品')}</div>`,tag(x.publishing.enabled?'已配置':'尚未开通'))+
   (x.drafts.map(d=>draftCard(x,d)).join('')||empty('暂无商品草稿','从选品页带入规格，或打开 AI 商品制作。'))
 }
 function tasks(x,all){
  const b=x.budget;
  const summary=section('各店任务与日限额',`<p>预算按批准日占用，次日重置。这里只控制本系统的任务额度，不会替你支付、采购或调整广告。</p>
   ${all.map(s=>`<button type="button" data-op="pick" data-id="${s.shop}" aria-pressed="${s.shop===x.shop}" class="op-shop ${s.shop===x.shop?'selected':''}">
    <b>${icon('store')}${esc(s.label)}</b><span>${s.tasks.filter(t=>t.state==='pending').length} 项任务待批 · ${s.drafts.filter(t=>t.state==='pending').length} 件商品待批</span>
    <span class="op-limit">可用 ${money(s.budget.available)} / ${money(s.budget.limit)}
      ${ok(s.budget.limit)&&s.budget.limit>0&&ok(s.budget.available)?`<meter aria-label="可用额度占比" value="${s.budget.available}" max="${s.budget.limit}"></meter>`:''}</span></button>`).join('')}
   ${lineItems([['本店审批占用',money(b.reserved)],['待批金额',money(b.pending)],['自动复核',b.auto?'已开启':'未开启']])}
   ${owner()?`<form id="opBudget" class="op-controls">${currency('limit','本店每日审批上限',b.limit)}
   <label><input type="checkbox" name="auto" ${b.auto?'checked':''}> 同步后生成测款复核任务</label><button class="primary">保存设置</button></form>`:''}`,
   links('drafts','上架审批','text'));
  const form=writable()?section('新建运营任务',`<form id="opTask" class="op-fields">
   ${input('title','任务名称','text','','maxlength="160" required')}${currency('amount','申请额度')}
   ${textArea('detail','执行内容与验收条件')}
   ${all.length>1?`<label class="op-wide op-multi"><input type="checkbox" name="multi"> 为上方 ${all.length} 家店各建一项任务，额度按每店计算</label>`:''}
   <button class="primary">提交审批</button></form>`):'';
  const items=x.tasks.map(t=>`<article class="op-item"><div class="op-line"><b>${esc(t.title)}</b>${tag(t.state)}</div>
   <p>${t.kind==='trial'?esc(t.start)+' 开始 · 商品 '+esc(t.goodsId)+' · 费率上限 '+pct(t.targetBps):t.kind==='review'?'测款复核':'运营任务'} · ${money(t.amount)} · ${when(t.checked)}</p>
   <p>${esc(t.detail)}</p>${t.reason?note(t.reason):''}${t.result?note(t.result):''}
   <div class="op-controls">${owner()&&t.state==='pending'?action('approve','批准',t.id,'primary')+action('reject','驳回',t.id):''}
   ${writable()&&t.state==='approved'?action('finish','登记执行结果',t.id):''}${t.kind!=='task'?links('trials','查看测款','text'):''}</div></article>`).join('');
  const history=`<details class="op-more"><summary>最近操作记录</summary>${x.history.map(r=>`<p>${when(r.checked)} · ${({owner:'管理员',operator:'运营',system:'系统'})[r.role]} · ${esc(labels[r.op]||r.op)} · ${esc(names[r.state]||r.state)} · ${esc(r.ref.slice(0,8))}</p>`).join('')}</details>`;
  return summary+`<div class="op-split"><div>${section('本店任务',items||empty('暂无任务'),owner()?action('scan','检查测款进度','','text'):'')}</div><div class="op-stack">${form}${section('审批与操作记录',history)}</div></div>`
 }

 function trials(x,initial){
  const l=x.learning,goods=[...new Map(x.opportunities.map(o=>[o.goodsId,o])).values()];
  const select=goods.map(o=>`<option value="${esc(o.goodsId)}" ${initial.goodsId===o.goodsId?'selected':''}>${esc(o.title)} · ${esc(o.goodsId)}</option>`).join('');
  const start=writable()?section('新建测款',select?`<form id="opTrial" class="op-fields">
   <label class="op-field op-wide">本店商品 · 按全规格复盘<select name="goodsId" required>${select}</select></label>
   ${input('title','测试目标','text','','maxlength="160" placeholder="如验证新包装对成交的影响" required')}
   ${input('start','开始日期','date',x.asOf,'required')}
   ${currency('amount','累计推广预算')}${input('targetBps','推广费率上限（%）','number','','step=".01" min="0" max="100" required')}
   <button class="primary">提交测款申请</button></form>
   <p>批准后按商品观察 1、3、7、14、30 天。预算仅用来预警，同一时间尽量只改一个变量。</p>`:empty('请先同步本店商品'),links('tasks','前往审批','text')):'';
  const records=l.rows.map(r=>`<div class="op-item"><b>${esc(r.title)}</b> ${tag(r.verdict)}<p>${when(r.checked)} · ${esc(x.feedback.find(f=>f.id===r.id)?.note)}</p><p>${esc(r.outcome)}</p></div>`).join('');
  const learn=section('复盘结果',lineItems([['保留',l.keep],['调整',l.adjust],['停止',l.stop]])+`<p>${esc(l.summary)}</p><p>${esc(l.action)}</p>`+records);
  const rows=x.trials.map(t=>section(t.title,`<p>${esc(t.start)} 起 · 商品 ${esc(t.goodsId)} · 预算 ${money(t.budget)} · 费率上限 ${pct(t.targetBps)}</p>
    <p>${esc(t.basis)}</p>${lineItems([['商品实收',money(t.income)],['推广消耗',money(t.spend)],['推广费率',pct(t.rateBps)]])}
    <div class="op-advice">${esc(t.action)} ${t.nextDay?'下次复盘 '+esc(t.nextDay):''}</div>
    ${t.stages.map(s=>`<details class="op-more"><summary>第 ${s.day} 天 · ${esc(s.due)}　${esc(s.status)}</summary><p>${esc(s.evidence)}</p><p>${esc(s.action)}</p>${warnings(s.gaps)}</details>`).join('')}
    ${writable()&&t.elapsed>0?`<form class="op-feedback op-fields" data-id="${t.id}"><label class="op-field">本轮决定<select name="verdict"><option value="keep">保留</option><option value="adjust">调整</option><option value="stop">停止</option></select></label>${input('note','已执行的调整或原因','text','','maxlength="500" required')}<button>保存复盘</button></form>`:''}`,tag(t.status))).join('');
  return `<div class="op-split">${start}${learn}</div>`+(rows||empty('暂无已批准的测试','可从选品页选择本店商品，提交测款申请后到多店任务审批。'))
 }
 function payload(f,ai){
  const raw=Object.fromEntries(new FormData(f)),body={input:{},ai};
  for(const k of Object.keys(fieldNames)){
   const v=amounts.includes(k)?cents(raw[k]):['stock','units'].includes(k)?int(raw[k]):raw[k].trim();
   (['catId','templateId','specId','singlePrice','image'].includes(k)?body:body.input)[k]=v
  }
  return body
 }
 function fillQuote(item){
  const form=$('opOffer');
  form.reset();
  const values={supplier:item.supplier,product:item.title,sku:item.sku,cost:item.level==='sku'?(item.price/100).toFixed(2):'',source:item.url,moq:item.moq};
  for(const [k,v] of Object.entries(values))form.elements[k].value=v??'';
  form.scrollIntoView({block:'center'});form.elements.supplier.focus({preventScroll:true});
  toast('已带入来源，请核实规格、交期和运费')
 }
 function approval(title,info,button,question=''){
  return new Promise(resolve=>{
   dialog(title,`<form id="opApproval" class="op-root"><p>${icon('file')}<span>${esc(info)}</span></p>
     ${question?input('value',question,'text','','maxlength="220" autocomplete="off" required'):''}
     <div class="op-controls"><button type="button" id="opAbort">取消</button><button class="primary">${esc(button)}</button></div></form>`);
   const modal=$('dialog');
   modal.addEventListener('close',()=>resolve(null),{once:true});
   $('opAbort').onclick=()=>modal.close();
   $('opApproval').onsubmit=e=>{e.preventDefault();resolve(question?e.target.elements.value.value.trim():true);modal.close()}
  })
 }
 function events(root,x,ticket,loaded){
  const active=()=>seq===ticket&&root.isConnected;
  const jump=(tab,initial)=>{seed={shop:x.shop,mall:x.mall,initial};go('operator',tab)};
  let busy=false;
  async function run(btn,work){
   if(busy||!active())return;
   busy=true;if(btn)btn.disabled=true;
   try{await work()}
   catch(e){if(active())toast(e.message||'操作未成功，请刷新核对')}
   finally{busy=false;if(btn)btn.disabled=false}
  }
  function refresh(msg){
   if(!active())return;
   toast(msg);render()
  }
  if(state.tab==='launch'){
   window.OpsLaunch.bind(root,x,{jump,active,cents,int,run,post:(op,body)=>
    op==='launchTrial'?sendTasks([x],op,body,active):post(x,op,body)});
   return
  }
  root.onsubmit=e=>{
   e.preventDefault();
   const form=e.target,btn=e.submitter;
   run(btn,async()=>{
    const data=Object.fromEntries(new FormData(form));
    if(form.id==='opStudio'){
     const mode=btn?.value||'estimate',trial=mode==='estimate';
     const body=payload(form,mode==='ai');
     $('opPreview').innerHTML='<div class="loading">正在检查商品资料与定价…</div>';
     let r;
     try{r=await post(x,trial?'estimate':'draft',body)}
     catch(e){if(active())$('opPreview').innerHTML=note(e.message);throw e}
     if(!active())return;
     $('opPreview').innerHTML=preview(r)+(trial?'':links('drafts','已保存，查看草稿','primary'));
     window.OpsArt.update({title:r.product.title,sku:r.product.input.sku,brand:r.product.input.brand});
     $('opPreview').scrollIntoView({block:'center'});
     if(!trial)toast('已保存在本店草稿箱');
     return
    }
    if(form.id==='opQty'){qty=int(data.qty);return render()}
    if(form.id==='opOffer'){
     const offer={...data,cost:cents(data.cost),shipping:cents(data.shipping),lead:int(data.lead),moq:int(data.moq),verified:!!data.verified};
     await post(x,'offer',{offer});return refresh('报价已保存')
    }
    if(form.id==='opBudget'){
     await post(x,'budget',{limit:cents(data.limit),auto:!!data.auto});return refresh('已更新本店预算和复核设置')
    }
    if(form.id==='opTrial'||form.id==='opTask'){
     const trial=form.id==='opTrial';
     if(!trial&&data.multi){
      const amount=cents(data.amount);
      if(!await approval('分店提交审批',loaded.map(s=>s.label).join('、')+' 每家 '+money(amount)+'，共申请 '+money(amount*loaded.length)+'。需各店独立审批。','分别创建')||!active())return;
      const failed=await sendTasks(loaded,'task',{title:data.title,amount,detail:data.detail},active);
      if(active()&&failed.length)return dialog('部分任务待核对',note(failed.join('、')+' 未收到成功回执。保持店铺和内容不变再次提交，仅重试未确认店铺。'));
      return refresh('批量申请已处理，请按店核对待审批任务')
     }
     await sendTasks([x],trial?'trial':'task',{...data,amount:cents(data.amount),targetBps:cents(data.targetBps)},active);
     if(!active())return;
     if(trial){toast('测款已提交，等待审批');go('operator','tasks')}else refresh('任务已提交')
     return
    }
    if(form.matches('.op-feedback')){
     await post(x,'feedback',{id:form.dataset.id,...data});refresh('复盘已记录')
    }
   })
  };
  root.onclick=e=>{
   const btn=e.target.closest('button[data-op]');if(!btn)return;
   const {op,id,index}=btn.dataset;
   run(btn,async()=>{
    if(op==='pick'){picked=id;return render()}
    if(op==='source')return fillQuote(x.supply.rows[index]);
    if(op==='make'||op==='test'){
     const o=x.opportunities[index];
     if(op==='test')return jump('trials',{goodsId:o.goodsId});
     return jump('studio',{name:o.title,sku:o.spec,price:o.price,stock:o.stock})
    }
    if(op==='quote'){
     const o=x.offers[index];if(!o.eligible)return;
     return jump('studio',{name:o.product,sku:o.sku,cost:o.unitCost})
    }
    const draft=x.drafts.find(d=>d.id===id),task=x.tasks.find(t=>t.id===id);
    if(op==='copy'){
     const p=draft.product;
     return jump('studio',{...p.input,singlePrice:p.singlePrice,image:draft.image,catId:p.catId,templateId:p.templateId,specId:p.specId})
    }
    const args={id},name=x.label+' · '+(draft?.product.title||task?.title||'');
    let target=op;
    if(draft){args.approval=draft.approval;args.kind='draft'}
    if(op==='denyDraft'||op==='reject'||op==='finish'){
     target=op==='finish'?'finish':'reject';
     const key=target==='finish'?'result':'reason';
     args[key]=await approval(labels[target],name,'保存',key==='result'?'实际完成情况':'驳回原因');
     if(!args[key])return
    }else if(op==='sim'){
     target='approve';
     if(!await approval('批准上架演练',name+'。仅记录演练结果，不向平台发出请求。','完成演练'))return
    }else if(op==='confirm'){
     args.fingerprint=draft.preview.fingerprint;
     const p=draft.product;
     const summary=p.variants?.length?window.OpsLaunch.orderSummary(draft):p.input.sku+' · 拼团 '+money(p.groupPrice)+' · 单买 '+money(p.singlePrice)+' · 整单库存 '+fmt(draft.preview.summary?.quantity);
     args.confirmation=await approval('正式提交拼多多审核',name+' · '+summary+'。可能在审核通过后上架。','正式发布','输入 确认发布'+x.mall);
     if(args.confirmation!=='确认发布'+x.mall)return
    }else if(['request','approve','discard','archive'].includes(op)){
     const info=op==='approve'?name+'，占用今日预算 '+money(task.amount):op==='archive'?x.label+' · '+x.offers.find(o=>o.id===id).supplier:name;
     if(!await approval(labels[op],info,'确认'+labels[op]))return
    }
    if(!active())return;
    const result=await post(x,target,args);
    const report=op==='confirm'?result.submission:result.report;
    refresh(op==='scan'?'新增 '+result.count+' 个复核任务':report?.message||names[result.state]||'已保存')
   })
  }
 }
 async function mount(ticket){
  const v=$('view'),shops=chosen(),tab=state.tab||'market';
  v.innerHTML='<div class="loading">正在读取商品、货源与已核经营数据…</div>';
  const selected=shops.find(s=>s.id===picked)||shops[0],scope=tab==='tasks'?shops:[selected];
  const all=await Promise.allSettled(scope.map(s=>request(endpoint+'?shop='+s.id+'&qty='+qty+'&view='+tab)));
  if(ticket!==seq)return;
  const loaded=all.flatMap((r,i)=>r.status==='fulfilled'&&r.value.shop===scope[i].id?[r.value]:[]);
  const missing=scope.filter(s=>!loaded.some(x=>x.shop===s.id));
  const fallback=loaded.find(s=>s.shop===picked)||loaded[0];
  const x=missing.some(s=>s.id===picked)?null:fallback;
  $('asof').textContent=(tab==='tasks'?'已读取 '+loaded.length+' / '+shops.length+' 家':selected.label)+' · 商品与货源用最近快照，测款按成交日';
  if(!x){v.innerHTML=empty('当前店铺暂不可用','请刷新或在右上角重新选择店铺。');return}
  picked=x.shop;
  const data=(seed?.shop===picked&&seed.mall===x.mall?seed.initial:null)||{};seed=null;
  const body={market:()=>window.OpsMarket.market(x),launch:()=>window.OpsLaunch.show(x),intel:()=>window.OpsIntel.show(x),supply:()=>window.OpsMarket.supply(x),studio:()=>studio(x,data),drafts:()=>drafts(x),tasks:()=>tasks(x,loaded),trials:()=>trials(x,data)};
  const tabsUI=Object.entries(tabs.operator).map(([k,t])=>links(k,t,tab===k?'active':'')).join('');
  try{
   v.innerHTML=`<div class="op-root" data-op-view="${esc(tab)}">
   ${missing.length?note('暂无法读取 '+missing.map(s=>s.label).join('、')+'，未计入下方结果。'):''}
   <div class="op-switch"><div class="tabs" aria-label="商品运营">${tabsUI}</div>
   <label>${icon('store')}操作店铺<select id="opPicker" aria-label="操作店铺">${shops.map(s=>`<option value="${s.id}" ${s.id===x.shop?'selected':''}>${esc(s.label)}</option>`).join('')}</select></label></div>
   ${body[tab]()}</div>`;
   const root=v.firstElementChild;
   root.querySelector('.op-switch .tabs .active')?.setAttribute('aria-current','page');
   $('opPicker').onchange=e=>{picked=e.target.value;render()};
   events(root,x,ticket,loaded);
   if($('opArt'))window.OpsArt.mount($('opArt'),{title:data.name,sku:data.sku,brand:data.brand});
   window.OpsMarket.bind(x);
   if(tab==='intel')window.OpsIntel.bind(x);
   if(tab==='drafts'&&data.draftId){
    const target=Array.from(root.querySelectorAll('[data-draft]')).find(el=>el.dataset.draft===data.draftId)?.closest('section');
    if(target)requestAnimationFrame(()=>{if(target.isConnected){target.tabIndex=-1;target.focus({preventScroll:true});target.scrollIntoView({block:'center'})}})
   }else if(tab==='market'&&location.hash==='#op-match'){
    const match=root.querySelector('.om-page .panel:last-child');
    if(match){match.style.scrollMarginTop='88px';match.scrollIntoView({block:'start'})}
   }else root.querySelector('.tabs .active')?.scrollIntoView({block:'nearest',inline:'nearest'})
  }catch(e){v.innerHTML=empty('商品运营暂不可用','请刷新页面重新加载');console.error(e)}
 }
 return {mount}
})();
