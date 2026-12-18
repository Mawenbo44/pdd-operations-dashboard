'use strict';
// One planner per active shop. All pricing, eligibility and attribution come from the server.
window.OpsLaunch=(()=>{
 const list=v=>Array.isArray(v)?v:[];
 const writable=()=>['owner','operator'].includes(state.role);
 const when=t=>String(t||'时间待核').replace('T',' ').slice(0,16);
 const scaled=n=>Number.isFinite(n)?(n/100).toFixed(2):'';
 const rate=n=>Number.isFinite(n)?scaled(n)+'%':'—';
 const goal=i=>i.goalType==='rate'?'目标利润率 '+rate(i.goal):'每单目标 '+money(i.goal);
 const num=v=>Number.isFinite(v)?fmt(v):'—';
 const badge=d=>d?.demo?chip('演练数据 · 不可正式发布','warn'):'';
 const status={planned:'待选方案',selected:'方案已确认',drafted:'已生成草稿'};
 const verdict={keep:'保留',adjust:'调整',stop:'停止'};
 const source={buyer:'买家端选规格',retail:'零售参考',wholesale:'批发报价',opportunity:'机会商品'};
 const action=(k,label,style='',extra='')=>`<button type="button" data-ln="${k}" class="${style}" ${extra}>${esc(label)}</button>`;
 const opt=(k,label,chosen=false)=>`<option value="${esc(k)}" ${chosen?'selected':''}>${esc(label)}</option>`;
 const fold=(label,content,opened=false)=>`<details class="ln-fold" ${opened?'open':''}><summary>${esc(label)}</summary>${content}</details>`;
 const bullets=lines=>list(lines).length?'<ul class="ln-lines">'+lines.map(t=>'<li>'+esc(t)+'</li>').join('')+'</ul>':'';
 const card=(label,content,tail='')=>`<section class="panel ln-card"><div class="paneltop"><h2>${esc(label)}</h2>${tail}</div>${content}</section>`;
 const metric=(name,value)=>`<div><span>${esc(name)}</span><b>${esc(value)}</b></div>`;
 const textInput=(key,label,v='',max=100)=>`<label class="op-field">${esc(label)}<input name="${key}" value="${esc(v)}" maxlength="${max}"></label>`;
 const amount=(key,v,attr='')=>`<input type="number" name="${key}" value="${scaled(v)}" min="0" step="0.01" inputmode="decimal" ${attr}>`;
 const cash=(key,label,v,attr='')=>`<label class="op-field">${esc(label)}${amount(key,v,attr)}</label>`;
 const emptyNote=s=>`<p class="ln-caption">${esc(s)}</p>`;
 const selected=d=>d?.plans?.find(p=>p.id===d.selected);
 const productName=d=>d?.input?.name||'新商品';
 const demo=()=>({demo:true,input:{name:'云南一级白砂糖',cost:200,unit:'斤',goalType:'amount',goal:300,
  shipping:300,pack:50,risk:50,feeBps:100,daily:3000,promo:0,ad:300,specs:[]}});
 function steps(run){
  const step=!run?0:run.draftId?3:run.selected?2:1;
  return `<ol class="ln-steps" aria-label="当前上新进度">${['商品需求','经营方案','图文与规格','上架与测款'].map((title,i)=>
   `<li class="${step>i?'done':''}" ${step===i?'aria-current="step"':''}><span>${step>i?icon('check'):i+1}</span>${title}</li>`).join('')}</ol>`
 }
 function intro(x,run,edit){
  const rows=list(x.launch.runs);
  const choices=rows.map((r,i)=>opt(r.id,(r.demo?'演练 · ':'')+productName(r)+' · '+(status[r.state]||'待核')+' · '+when(r.checked)+' · '+(rows.length-i),r.id===run?.id)).join('');
  return `<div class="ln-intro">
   <div class="ln-top"><div class="ln-brand"><span>${icon('box')}</span><h2>AI 新品运营官</h2>${badge(run||edit)}</div>
   <div class="ln-bar">${rows.length?`<select aria-label="本店上新记录" id="lnHistory">${opt('','本店上新记录 · '+rows.length+' 份',!run)}${choices}</select>`:''}
   ${writable()&&(run||edit)?action('new','新建方案','primary'):''}
   ${writable()&&run?action('edit','载入修改'):''}</div></div>
   ${steps(run)}
  </div>`
 }
 function start(x,edit){
  if(!writable())return empty('暂无可查看的方案','当前为只读成员，运营人员保存方案后可在本页查阅。');
  const i=edit?.input||{}, f=edit?.facts||{};
  const names=[...new Set(list(x.launch.catalog).map(o=>o.title).filter(Boolean))];
  return `<form id="lnPlan" class="ln-form" autocomplete="off">
    <div class="ln-line"><h3>想上架什么商品？</h3>
    ${!edit?action('demo','用白砂糖样例演练','text'):''}</div>
    ${edit?.demo?note('这里使用演练参数。保存后仍为演练，不能提交给拼多多。要使用实际参数，请新建方案。'):''}
    <div class="ln-basics">
     <label class="op-field">商品名称<input name="name" list="lnNames" value="${esc(i.name)}" required maxlength="100" placeholder="如 云南一级白砂糖"></label>
     <datalist id="lnNames">${names.slice(0,80).map(t=>opt(t,t)).join('')}</datalist>
     <div class="op-field"><label for="lnCost">实际采购成本</label><div class="ln-pair">
      ${amount('cost',i.cost,'id="lnCost" placeholder="输入单价" required')}<select name="unit" aria-label="采购计量单位">${['斤','公斤','件'].map(k=>opt(k,'元 / '+k,k===i.unit)).join('')}</select>
     </div></div>
     <div class="op-field"><label for="lnGoal">期望利润</label><div class="ln-pair">
      ${amount('goal',i.goal,'id="lnGoal" placeholder="目标值" required')}<select name="goalType" aria-label="期望利润口径">${opt('amount','元 / 单',i.goalType!=='rate')}${opt('rate','利润率 %',i.goalType==='rate')}</select>
     </div></div>
    </div>
    ${fold('费用、预算与可售规格',`
      <p>金额单位为元。留空保留待核项，确认没有这项支出再填 0。</p>
      <div class="ln-grid">${[['shipping','每单运费'],['pack','每单包装费'],['risk','每单售后预留'],['feeBps','平台费率（%）'],['promo','每单商家优惠'],['ad','每单推广费'],['daily','每日推广预算']].map(([k,label])=>cash(k,label,i[k],k==='feeBps'?'max="99.99"':'')).join('')}
      <label class="op-field">可售规格（选填）<input name="specs" placeholder="如 2、5、10" value="${esc(list(i.specs).join('、'))}" maxlength="100"></label></div>
      <p>规格按采购单位填写正整数。品名已有净重时可留空，例如 5 斤按每公斤采购价自动换算为 2.5 公斤。预算只用于测算。</p>`,!!edit)}
    ${fold('实物信息与履约资料',`<p>填写已经确认的实物资料，用于生成文案。未核实的卖点请留空。</p>
      <div class="ln-grid">${[['category','商品类目',100],['brand','品牌',80],['origin','产地',100],['materials','材质或配料',250],['logistics','发货与物流',240],['description','已核实的商品特点',500]].map(([k,title,max])=>textInput(k,title,f[k],max)).join('')}</div>`)}
    <div class="ln-line ln-last"><small>仅在当前店铺保存。生成方案不会修改账本、发布商品或投放广告。</small>
    <button class="primary">${edit?.id?'生成新版本':'生成经营方案'} ${icon('right')}</button></div>
   </form>`
 }
 function link(url,caption){
  if(typeof url!=='string'||!/^(https:\/\/mobile\.yangkeduo\.com\/goods\.html\?goods_id=|https:\/\/pifa\.pinduoduo\.com\/goods\/detail\/\?gid=)[1-9]\d{0,19}$/.test(url))return '';
  return `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">${esc(caption)} ↗</a>`
 }
 function evidence(d){
  const market=d.market||{},samples=list(market.samples),own=list(market.own);
  const issues=[...new Set([...list(d.gaps),...list(market.gaps)])];
  const ownRows=own.map(o=>`<div class="ln-sample"><div><b>${esc(o.sku||'待核规格')}</b><span>${esc(o.title)}</span></div>
   <div><b>${ok(o.units)?'已核成交 '+num(o.units)+' 件':'成交件数待核'}</b><span>${esc(o.priceBasis||'展示价')} ${money(o.price)}</span>
   <small>${esc(o.state||'状态待核')} · ${esc(when(o.checked))}</small></div></div>`).join('');
  const peerRows=samples.map(s=>`<div class="ln-sample"><div><b>${esc(s.sku||'整款商品')}</b> ${chip(source[s.channel]||'其他来源')} <span>${esc(s.title)}</span>
   <small>${esc([s.conditions,s.salesText,when(s.checked)].filter(Boolean).join(' · '))} ${link(s.url,'核对来源')}</small></div>
   <div><b>${money(s.price)}</b><span>${ok(s.perJin)?'每斤 '+money(s.perJin):'单位价待核'}</span>
   ${ok(s.listPrice)?'<small>搜索展示价 '+money(s.listPrice)+'</small>':''}</div></div>`).join('');
  const pricing=[['运费','shipping'],['包装费','pack'],['售后预留','risk'],['平台费率','feeBps'],['商家优惠','promo'],['推广费','ad'],['日预算','daily']];
  return `<section class="panel ln-card">
   <div class="ln-line"><h2>${esc(productName(d))}</h2><small>${when(d.checked)} · 本店方案</small></div>
   <div class="ln-tags">${chip('成本 '+money(d.input.cost)+' / '+d.input.unit)}${chip(goal(d.input))}${chip((market.ownCount??own.length)+' 条本店记录')}${chip((market.buyerCount??samples.length)+' 条买家端样本')}</div>
   <div class="ln-decision">${d.historicalPricing?'<b>历史方案沿用旧定价规则，优惠与推广金额仅供回看。请用原参数重新生成后再决策。</b>':`<b>均衡方案初判 · ${esc(d.decision)}</b>`}<p>${esc(market.note)}</p></div>
   ${fold('查看测算依据与市场样本',`<div class="ln-metrics">${pricing.map(([label,k])=>metric(label,k==='feeBps'?rate(d.input[k]):money(d.input[k]))).join('')}</div>
    <h3>外部价格参考 · 展示 ${samples.length} 条</h3>${peerRows||emptyNote('未取得适合的市场样本。')}
    <h3>本店相似规格 · 展示 ${own.length} 条</h3>${ownRows||emptyNote('缺少本店同类成交样本。')}
    <small>买家端报价受账号和活动条件影响。批发报价与整款展示价仅供参考。</small>`)}
   ${issues.length?fold('待核项目 · '+issues.length,bullets(issues),!d.selected&&issues.length<=3):''}
   ${list(d.lessons).length?fold('本店复盘建议',bullets(d.lessons),true):''}
  </section>`
 }
 function unitInfo(s){
  const rates=[['采购支出',money(s.purchase)],['运费',money(s.shipping)],['包装',money(s.pack)],['平台费率',rate(s.feeBps)],
   ['单笔推广试算',money(s.ad)],['商家优惠',money(s.promo)],['售后预留',money(s.risk)],['商家优惠上限',money(s.maxPromo)],
   ['建议单买价',money(s.singlePrice)],['目标标价',money(s.target)]];
  return fold('定价明细与风险试算',`<div class="ln-metrics">${rates.map(row=>metric(...row)).join('')}</div>${bullets(s.stress)}`)
 }
 function skuRows(plan,choice,locked=false){
  return list(plan?.skus).map((s,i)=>`
   <article class="ln-sku">
    <div class="ln-line"><label class="ln-check"><input type="checkbox" name="units" value="${esc(s.units)}" ${choice.has(s.units)?'checked':''} ${writable()&&!locked?'':'disabled'}>
     <b>${esc(s.sku)}</b> ${chip(s.role,'good')}</label>${s.ready?'':chip('待补全试算','warn')}</div>
    <p>${esc(s.reason)}</p>
    <div class="ln-metrics ln-figures">${metric(s.ready?'建议拼单价':'参考试价',money(s.price))}${metric('预计单笔结余',money(s.net))}${metric('保本标价',money(s.breakEven))}${metric('单笔推广上限',money(s.maxAd))}${metric('投产比下限',fmt(s.roi,'roi'))}</div>
    ${unitInfo(s)}
   </article>`).join('')
 }
 function compare(d){
  const plans=list(d.plans);
  if(!plans.length)return empty('暂不能生成经营方案','请查看上方资料缺口并补充后重试。');
  return card('选择经营方案',`
   <form id="lnSelect">
    <div class="ln-options" role="group" aria-label="经营方案">
     ${plans.map(p=>`<button type="button" data-ln="option" data-key="${esc(p.id)}"><span class="ln-line"><b>${esc(p.name)}</b><i></i></span>
      <span>${esc(p.summary)}</span><small>${list(p.skus).length} 个规格 · 日预算 ${money(p.daily)}</small></button>`).join('')}
    </div>
    <div id="lnSpecs"></div>
    <p class="ln-caption">优惠上限按当前推广费逐分计算。单笔推广上限同时考虑拼单价、单买价和当前优惠范围。请勿同时套用两项上限。日预算限制总消耗。“—”表示数据待核或不适用。</p>
    ${writable()?`<div class="ln-line ln-last">
     <label class="ln-check"><input name="ai" type="checkbox">AI 优化文案排列</label>
     <button class="primary" id="lnApprove">确认方案，制作商品</button>
    </div>
    <small>勾选后仅将字段类型及长度用于 AI 排版。确认后可查看图文与发布资料，修改方案请另存为新版本。</small>`:''}
   </form>`,chip('仅做试算'))
 }
 function editor(d){
  const title=d.copy||{}, names=[...new Set([title.title,...list(title.titles)].filter(Boolean))];
  const rows=list(d.variants).map((v,i)=>`<div class="ln-sku" data-ln-variant="${i}">
   <div class="ln-line"><h3>${esc(v.sku)}　${chip(v.role||'待核')}</h3><small>每单 ${num(v.units)} ${esc(d.input.unit)}</small></div>
   <div class="ln-grid">${cash('price'+i,'拼单价（元）',v.price)}${cash('single'+i,'单买价（元）',v.singlePrice)}
   <label class="op-field">库存（可售整单）<input name="stock${i}" type="number" min="0" step="1" inputmode="numeric" placeholder="可售份数"></label>
   ${textInput('spec'+i,'平台规格 ID（选填）','',18)}</div>
   <label class="op-field">平台规格图地址（选填）<input type="url" name="image${i}" maxlength="500" placeholder="https://…"></label></div>`).join('');
  return card('发布资料',`<form id="lnDraft" autocomplete="off">
   <label class="op-field">商品标题<select name="title" required>${names.map(t=>opt(t,t)).join('')}</select></label>
   ${rows}
   <p>调整标价后请在草稿中重新核对利润。库存填能发出的整单份数。上图用于预览，请将选好的图片上传至拼多多图片空间后填入链接。</p>
   <div class="ln-images">${[['carousel','轮播图 · 第一张为主图'],['detail','详情图']].map(([k,label])=>`<label class="op-field">${label}<textarea rows="3" name="${k}" placeholder="每行一个平台图片地址" maxlength="5500"></textarea></label>`).join('')}</div>
   ${d.demo?note('这份草稿仅供演练。正式上架请新建方案，按实际成本及资料测算。'):
     '<label class="ln-check"><input type="checkbox" name="verified">已按实物核对品牌、规格、价格、库存、素材与发货承诺</label>'}
   <div class="ln-line ln-last"><small>缺项可先保存。正式发布前仍需管理员审核。</small><button class="primary">保存草稿并预览</button></div>
  </form>`)
 }
 function creative(x,d){
  const c=d.copy||{},p=selected(d)||{}, labels=list(d.variants).map(v=>v.sku);
  const draft=x.drafts?.find(item=>item.id===d.draftId);
  const comparisons=list(d.plans).map(plan=>fold(plan.name+(plan.id===d.selected?' · 已选':'')+'  /  '+list(plan.skus).map(s=>s.sku+' '+money(s.price)).join(' · '),
      emptyNote(plan.summary)+skuRows(plan,new Set(),true)+emptyNote(plan.stop))).join('');
  const content=`<h3>${esc(c.title||productName(d))}</h3>${bullets(c.bullets)}
   ${list(c.detail).map(t=>'<p>'+esc(t)+'</p>').join('')}
   <div class="ln-tags">${labels.map(t=>chip(t)).join('')}</div>
   <small>${esc(p.name)} · ${c.provider==='deepseek'?'DeepSeek 排版':'本地排版'}</small>
   ${list(c.checks).some(v=>v.includes('未得到可核验'))?emptyNote('此次 AI 返回未通过核验，已采用本地排版。'):''}
   ${fold('已选方案与定价依据',emptyNote(p.name+' · 方案日预算 '+money(p.daily)+'。'+p.summary)+
      skuRows({skus:d.variants},new Set(list(d.variants).map(v=>v.units)),true)+
      (d.variants?.some(v=>v.units===p.skus?.[0]?.units)?emptyNote(p.stop):emptyNote('原优先规格未选中，请复核推广预算和止损条件。')),true)}
   ${fold('回看全部经营方案',comparisons)}`;
  return card('商品图文',content,chip('方案已确认','good'))+
   '<div id="launchArt"></div>'+
   (d.draftId?card('上架与审核',`<p>${esc(draft?.product?.title||c.title)}</p>
      ${draft?draftInfo(draft):''}<p>${esc(x.publishing?.message||'正式上架前需完成平台核验。')}</p>
      <div class="ln-line ln-last"><small>${d.demo||draft?.launchBlocks?.length?'这份草稿不具备正式发布条件。':'请在草稿页申请演练，或核验权限后申请正式上架。'}</small>${action('openDraft','查看上架草稿','primary')}</div>`,chip(draft?.state==='simulated'?'演练完成 · 未提交平台':'草稿已创建')):
    writable()?editor(d):'')
 }
 function stagePanel(t,history){
  if(!t)return '';
  const stages=list(t.stages),last=stages.find(s=>s.day===t.stage)||stages[0];
  const details=s=>`
    <div class="ln-metrics">${metric('订单',num(s.orders))}${metric('件数',num(s.units))}${metric('实收',money(s.income))}${metric('推广消耗',money(s.spend))}${metric('推广费率',rate(s.rateBps))}${metric('推广后商品毛利',money(s.afterAds))}</div>
    <p>${esc(s.evidence)}</p><div class="ln-decision">${esc(s.action)}</div>
    ${list(s.gaps).length?fold('数据缺口',bullets(s.gaps)):''}`;
  const checkpoints=`<div class="ln-milestones">${stages.map(s=>`<button type="button" data-ln="stage" data-day="${s.day}" aria-pressed="${s===last}">
    <b>第 ${s.day} 天</b><span>${esc(s.status)}</span></button>`).join('')}</div>
   ${stages.map(s=>`<div class="ln-stage" data-stage="${s.day}" ${s===last?'':'hidden'}>${details(s)}</div>`).join('')}`;
  return `<div class="ln-history">
   <div class="ln-line"><b>${esc(t.title)}</b>${chip((history?'老品回放 · ':'已批准 · ')+(t.status||'待核'))}</div>
   <small>商品 ${esc(t.goodsId)} · ${esc(t.start)} 起累计</small>
   <div class="ln-tags">${chip((history?'试算':'测款')+'总预算 '+money(t.budget))}${chip('推广费率上限 '+rate(t.targetBps))}
    ${t.nextDay?chip('下次复盘 '+t.nextDay):''}</div>
   ${t.basis?emptyNote(t.basis):''}
   ${t.stale?emptyNote(t.evidence+t.action):history?checkpoints:`
    <div class="ln-stage">${t.elapsed?'<b>截至第 '+Math.min(30,t.elapsed)+' 天</b>':''}${details(t)}</div>
    ${fold('查看各复盘节点',checkpoints)}`}
  </div>`
 }
 function trial(x,d,goodsId){
  const goods=[...new Map(list(x.launch.catalog).map(o=>[o.goodsId,o])).values()];
  if(!writable()||!d?.selected||d.demo)return '';
  const active=list(x.tasks).find(t=>t.launchId===d.id&&['pending','approved','done'].includes(t.state));
  if(active)return '<div class="ln-line">'+chip(active.state==='pending'?'测款待审批':'测款已批准')+action('tasks','查看审批任务','text')+'</div>';
  if(!goods.length||goodsId&&!goods.some(g=>g.goodsId===goodsId))return emptyNote('请先同步本店实际商品，核对商品编号后再申请测款。');
  return fold('申请测款',`<form id="lnTrial">
   <p>请选择店内已同步的商品。测款按商品全部规格跟踪。申请通过后占用审批额度，系统不会操作广告账户。</p>
   <div class="ln-grid">
    <label class="op-field op-wide">本店实际商品<select name="goodsId" required>${opt('','请选择实际商品')}${goods.filter(g=>!goodsId||g.goodsId===goodsId).map(g=>opt(g.goodsId,g.title+' · '+g.goodsId,g.goodsId===goodsId)).join('')}</select></label>
    <label class="op-field">开始日期<input type="date" name="start" value="${esc(x.asOf)}" min="${shift(x.asOf,-88)}" max="${shift(x.asOf,30)}" required></label>
    ${cash('amount','测款总预算（元）',null,'required')}${cash('targetBps','推广费率上限（%）',null,'required max="100"')}
    <button class="primary">提交测款审批</button>
   </div></form>`)
 }
 function learn(x,d){
  const memory=list(x.launch.memory),trials=list(x.launch.trials);
  const draft=d?.draftId&&!d.demo&&list(x.drafts).find(row=>row.id===d.draftId);
  const submitted=draft?.submission,report=draft?.report;
  const goodsId=draft?.mode==='live'&&draft.state==='approved'&&report?.state==='approved'&&submitted?.commitId&&
      submitted.commitId===report.commitId&&submitted.goodsId===report.goodsId&&/^[1-9]\d{0,19}$/.test(report.goodsId)?report.goodsId:null;
  const receipt=goodsId?`<div class="ln-decision">平台审核通过 · 商品 ${esc(goodsId)}
    ${link('https://mobile.yangkeduo.com/goods.html?goods_id='+goodsId,'核对实际在售状态')}</div>`:'';
  const linked=new Set(list(x.tasks).filter(t=>t.launchId===d?.id&&d?.id).map(t=>t.id));
  const related=trials.filter(t=>goodsId?t.goodsId===goodsId:linked.has(t.id));
  const others=trials.filter(t=>!related.includes(t));
  const test=trial(x,d,goodsId);
  const previous=d?.replay?card('相似商品 · 30 天回放',stagePanel(d.replay,true)):'';
  const entries=memory.map(r=>`<article class="ln-memory"><div class="ln-line">
   <b>${esc(r.title)}</b>${chip(verdict[r.verdict]||'待核',r.verdict==='keep'?'good':'warn')}</div>
   <p>${esc(r.note)}</p>
   <div class="ln-line"><b>反馈前后各 7 天</b>${ok(r.changeBps)?chip('已复核','good'):chip('待核','warn')}</div>
   ${emptyNote(r.outcome||'暂无可比较的完整区间。')}
   <small>${esc(when(r.checked))} · 商品 ${esc(r.goodsId)}${r.stage?' · 第 '+esc(r.stage)+' 天':''}</small></article>`).join('');
  const tracker=related.map(t=>stagePanel(t,false)).join('')+
   (others.length?fold('本店已批准测款 · '+others.length,others.map(t=>stagePanel(t,false)).join('')):'');
  return previous+card('新品跟踪与本店知识库',`
   <p>按第 1、3、7、14、30 天核对成交与推广消耗。复盘记录仅用于本店后续经营建议。</p>
   ${receipt}${test}${tracker}
   ${entries?fold('本店复盘记录 · '+memory.length,entries):emptyNote('当前还没有复盘记录。')}
  `,action('trials','测款与复盘','text'))
 }
 function summaryRows(d){
  const summary=d.preview?.summary||{},specs=list(summary.variants);
  return list(d.product?.variants).map((v,i)=>{
   const row=specs[i]||{},input=v.input||{};
   return {sku:row.sku||v.sku||input.sku,specId:row.specId||v.specId,quantity:row.quantity??null,
     price:row.groupPrice??v.groupPrice,single:row.singlePrice??v.singlePrice,weight:row.weight,
     image:row.image||v.image,net:v.pricing?.net,blockers:row.blockers,properties:row.skuProperties}
  })
 }
 function orderSummary(d){
  return summaryRows(d).map(s=>`${s.sku} · 拼团 ${money(s.price)} · 单买 ${money(s.single)} · 整单库存 ${num(s.quantity)}`).join('。')
 }
 function platformImage(url){
  if(!url)return '';
  if(typeof url!=='string'||!/^https:\/\/(?:[a-z0-9-]+\.)+(?:pinduoduo\.com|pddpic\.com|yangkeduo\.com)\/[^?\s#\\]+$/.test(url))return esc(url);
  return `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">${esc(url)} ↗</a>`
 }
 function draftInfo(d){
  const q=d.preview?.summary||{},p=d.product||{};
  const details=summaryRows(d).map(v=>`<div class="ln-sku"><b>${esc(v.sku)}</b>
    <div class="ln-metrics">${metric('拼单价',money(v.price))}${metric('单买价',money(v.single))}
    ${metric('可售整单',num(v.quantity))}${metric('单笔结余',money(v.net))}${metric('克重',num(v.weight))}</div>
    <small>规格 ID ${esc(v.specId||'待核')} · 规格图 ${platformImage(v.image)||'待核'}</small>
    ${v.properties?emptyNote('规格属性 '+JSON.stringify(v.properties)):''}
    ${list(v.blockers).length?fold('规格核验 · '+v.blockers.length+' 项待核',bullets(v.blockers)):''}</div>`).join('');
  const gallery=(title,urls)=>list(urls).length?fold(title+' · '+urls.length+' 张',urls.map(u=>`<p>${platformImage(u)}</p>`).join(''),d.mode==='live'&&d.state==='pending'):'';
  return `<div class="ln-bundle">${badge(d)}
   ${list(d.launchBlocks).length?'<div class="ln-blocks"><b>正式上架前还需核对</b>'+bullets(d.launchBlocks)+'</div>':''}
   ${details}${gallery('轮播图',q.carouselGallery||p.carouselGallery)}${gallery('详情图',q.detailGallery||p.detailGallery)}</div>`
 }
 function planPayload(data,cents){
  const input={name:data.name.trim(),unit:data.unit,goalType:data.goalType,
    specs:data.specs.trim()?data.specs.trim().split(/[、，,\s]+/).map(s=>{
     if(!/^[1-9]\d{0,4}$/.test(s))throw Error('请输入按采购单位计算的正整数规格');
     return Number(s)
    }):[]};
  for(const k of ['cost','goal','shipping','pack','risk','ad','daily','feeBps','promo'])input[k]=cents(data[k]);
  const facts={};
  for(const k of ['brand','origin','category','logistics','description','materials'])facts[k]=data[k].trim();
  return {input,facts}
 }
 function draftPayload(d,data,cents,int){
  const split=t=>t.trim().split(/\s+/).filter(Boolean);
  const variants=d.variants.map((v,i)=>({units:v.units,stock:int(data['stock'+i]),
    price:cents(data['price'+i]),singlePrice:cents(data['single'+i]),specId:data['spec'+i].trim(),image:data['image'+i].trim()}));
  return {id:d.id,title:data.title,variants,carouselGallery:split(data.carousel),detailGallery:split(data.detail),verified:!!data.verified}
 }
 function show(x){
  if(!x.launch)return empty('智能上新暂不可用','请稍后刷新本店方案。');
  return '<div class="ln-page"><div id="lnBody"></div><div id="lnNotice" role="status" aria-live="polite" hidden></div></div>'
 }
 function bind(root,x,{jump,active,cents,int,run,post}){
  if(!x.launch)return;
  const host=root.querySelector('.ln-page'),body=host.querySelector('#lnBody'),notice=host.querySelector('#lnNotice');
  const runs=list(x.launch.runs);
  let d=runs[0]||null,editing=null,plan,choice=new Set(),busy=false;
  function repaint(align=true){
   window.LaunchArt?.destroy?.();
   notice.hidden=true;
   body.innerHTML=`<section class="panel ln-head">${intro(x,d,editing)}${d?'':start(x,editing)}</section>
    ${d?evidence(d)+(d.selected?creative(x,d):compare(d)):''}${learn(x,d)}`;
   if(d&&!d.selected&&list(d.plans).length)pick(d.plans.find(p=>p.id==='balanced')||d.plans[0]);
   if(d?.selected&&$('launchArt'))window.LaunchArt?.mount?.($('launchArt'),d,{shop:x.shop,mall:x.mall,canUpload:state.role==='owner'&&x.publishing?.uploadEnabled===true&&!d.demo&&!d.draftId});
   if(align)body.scrollIntoView({block:'start'});
  }
  function syncChoice(){
   if($('lnApprove')){
    $('lnApprove').disabled=!choice.size;
    $('lnApprove').textContent='确认 '+choice.size+' 个规格，制作商品';
   }
   $('lnStop').textContent=choice.has(plan.skus[0]?.units)?plan.stop:'未勾选原优先规格，原定推广预算与止损条件需重新核对。';
  }
  function pick(p){
   plan=p;
   choice=new Set(list(plan.skus).map(s=>s.units));
   for(const btn of body.querySelectorAll('[data-ln="option"]'))btn.setAttribute('aria-pressed',String(btn.dataset.key===p.id));
   $('lnSpecs').innerHTML='<div id="lnStop" class="ln-decision"></div>'+skuRows(plan,choice);
   syncChoice()
  }
  host.onchange=e=>{
   if(!active()||busy)return;
   const t=e.target;
   if(t.id==='lnHistory'){
    d=runs.find(item=>item.id===t.value)||null;editing=null;repaint()
   }else if(t.name==='units'){
    const n=Number(t.value);if(t.checked)choice.add(n);else choice.delete(n);syncChoice()
   }
  };
  host.onclick=e=>{
   const trigger=e.target.closest('[data-ln]');if(!trigger||busy||!active())return;
   const k=trigger.dataset.ln;
   if(k==='new'||k==='edit'||k==='demo'){
    editing=k==='edit'?d:k==='demo'?demo():null;d=null;repaint();
    body.querySelector('input[name="name"]')?.focus({preventScroll:true})
   }else if(k==='option'){
    const p=d.plans.find(item=>item.id===trigger.dataset.key);
    if(p&&p!==plan)pick(p)
   }else if(k==='openDraft')jump('drafts',{draftId:d.draftId});
   else if(k==='trials'||k==='tasks')jump(k,{});
   else if(k==='stage'){
    const parent=trigger.closest('.ln-history');
    for(const btn of parent.querySelectorAll('[data-ln="stage"]'))btn.setAttribute('aria-pressed',String(btn===trigger));
    for(const el of parent.querySelectorAll('[data-stage]'))el.hidden=el.dataset.stage!==trigger.dataset.day
   }
  };
  host.onsubmit=e=>{
   const f=e.target;
   if(!['lnPlan','lnSelect','lnDraft','lnTrial'].includes(f.id))return;
   e.preventDefault();
   if(busy||!active()||!writable())return;
   run(e.submitter,async()=>{
    busy=true;
    const data=Object.fromEntries(new FormData(f));
    body.inert=true;body.setAttribute('aria-busy','true');
    const msg={lnPlan:'正在核对市场样本与经营成本…',lnSelect:'正在制作商品文案与图文预览…',lnDraft:'正在核对规格与发布资料…',lnTrial:'正在提交测款申请…'};
    notice.hidden=false;notice.textContent=msg[f.id];
    try{
     let result;
     if(f.id==='lnPlan'){
      result=await post('plan',{...planPayload(data,cents),demo:!!editing?.demo})
     }else if(f.id==='lnSelect'){
      if(!choice.size)throw Error('请至少勾选一个规格');
      result=await post('selectPlan',{id:d.id,plan:plan.id,units:Array.from(choice),ai:!!data.ai})
     }else if(f.id==='lnDraft'){
      result=await post('launchDraft',draftPayload(d,data,cents,int));
      if(active()){toast('草稿已保存，尚未发送平台');jump('drafts',{draftId:result.id})}
      return
     }else{
      await post('launchTrial',{id:d.id,goodsId:data.goodsId,start:data.start,amount:cents(data.amount),targetBps:cents(data.targetBps)});
      if(active()){toast('测款已提交，请在多店任务中审批');jump('tasks',{})}
      return
     }
     if(!active())return;
     if(!result?.id||!result.input||result.duplicate){render();return}
     d=result;editing=null;
     const pos=runs.findIndex(item=>item.id===d.id);
     if(pos>=0)runs.splice(pos,1);
     runs.unshift(d);repaint()
    }catch(error){
     if(active()){
      notice.hidden=true;
      toast(error.message||'请刷新后核对记录，避免重复操作。')
     }
    }finally{
     busy=false;body.inert=false;body.removeAttribute('aria-busy')
    }
   })
  };
  repaint(false)
 }
 return Object.freeze({show,bind,draftInfo,orderSummary})
})();
