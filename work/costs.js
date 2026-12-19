// Owner-only editor. Always pin one shop, even for batch imports.
window.showCosts=async function(nonce){
 const v=$('view'),tab=state.tab,shops=chosen();
 const options=state.shops.map(s=>`<option value="${esc(s.id)}" ${shops.length===1&&s.id===shops[0].id?'selected':''}>${esc(s.label)}</option>`).join('');
 const picker=`<select id="costShop" aria-label="成本维护店铺">${shops.length===1?'':'<option value="">选择一家店铺</option>'}${options}</select>`;
 const top=`<div class="cb-head"><div>${icon('store')}<strong>核算店铺</strong>${picker}</div><small>按成交日匹配生效版本，调价只影响当前店铺</small></div>`;
 const choose=id=>go('costs',tab,{ids:[id]});
 function mount(html){
  v.innerHTML=top+html;
  $('costShop').onchange=e=>{if(e.target.value)choose(e.target.value)}
 }
 $('asof').textContent='商品成本与订单成本 · 按店铺独立管理';
 if(shops.length!==1){
  mount(panel('先选择要维护成本的店铺',`<div class="cb-shops">${shops.map(s=>`<button data-pick="${s.id}">${icon('store')}<b>${esc(s.label)}</b><span>进入管理 ${icon('right')}</span></button>`).join('')}</div>`));
  v.querySelectorAll('[data-pick]').forEach(btn=>btn.onclick=()=>choose(btn.dataset.pick));return
 }
 const shop=shops[0],base='/shop/'+shop.id+'/desk/',api=base+'costs';
 mount('<div class="loading">正在读取商品与成本记录…</div>');
 let book;
 try{book=await request(api)}catch(e){
  if(seq===nonce){mount(panel('成本暂时无法读取',note(e.message)+'<button id="cbRetry">重新加载</button>'));$('cbRetry').onclick=()=>load()}
  return
 }
 if(seq!==nonce)return;
 const {orders,versions,today:now,log}=book;
 const version=(sku,day=now)=>Object.keys(versions[sku]||{}).filter(d=>d<=day).sort().pop();
 const rates=(sku,day=now)=>versions[sku]?.[version(sku,day)];
 const amount=r=>!r?'未设置':r.charge==='once'?money(r.total)+' / SKU 仅一次':r.charge==='none'?'无新增成本':
  r.charge==='order'?money(r.fixed)+'/单':money(r.unit)+'/件'+(r.fixed?' + '+money(r.fixed)+'/单':'');
 const spec=(r={})=>[r.name,r.spec].filter(Boolean).join(' · ')||'未命名商品';
 const catalog=book.catalog.map(r=>({...r,since:version(r.sku),rate:rates(r.sku)}));
 const bySku=new Map(catalog.map(r=>[r.sku,r]));
 const bundleItems=r=>Array.isArray(r.items)?r.items:[];
 const bundleLabel=r=>bundleItems(r).map(i=>
  `<small>${esc(spec(bySku.get(i.sku)||{name:i.goods,spec:i.spec}))} · SKU ${esc(i.sku)} × ${esc(i.qty)}</small>`).join('');
 const missing=catalog.filter(r=>r.missing);
 // Filtering preserves the server's product order. Never split a product at a page boundary.
 function groups(rows){
  const products=new Map();
  for(const r of rows){
   const key=r.group||(r.goods_id?'id:'+r.goods_id:'sku:'+r.sku);
   if(!products.has(key))products.set(key,[]);
   products.get(key).push(r)
  }
  return [...products.values()]
 }
 function batches(products,limit){
  const pages=[];let page=[],size=0;
  for(const product of products){
   if(size&&size+product.length>limit){pages.push(page);page=[];size=0}
   page.push(product);size+=product.length
  }
  if(page.length)pages.push(page);
  return pages
 }
 const count=orders.filter(r=>r.cost===null).length;
 const nav=Object.entries(tabs.costs).map(([k,t])=>`<button class="${k===tab?'active':''}" data-go="costs" data-tab="${k}">${t}${k==='missing'?' ('+missing.length+')':''}</button>`).join('');
 const priced=catalog.filter(r=>r.rate&&(!r.supplement||r.rate.charge||!r.rate.unit)).length;
 const metricIcon={catalog:'box',missing:'alert',orders:'file',history:'calendar'};
 const metric=(k,t,n,txt)=>`<button data-go="costs" data-tab="${k}" class="cb-metric" ${k===tab?'aria-current="page"':''}>
   <span>${icon(metricIcon[k])}${t}${icon('right')}</span><b>${n}</b>
   <small>${txt}${k==='catalog'&&catalog.length?`<i class="cb-coverage" aria-hidden="true" style="--cb-width:${100*priced/catalog.length}%"></i>`:''}</small></button>`;
 const labels={set:'成本录入',adjust:'比例调价',order:'订单核算',undo:'撤销变更',import:'批量导入',legacy:'单店录入',bundleFees:'多规格费用规则',supplementLink:'标记补差价商品'};
 const feeModes={strict:'按单费用须一致',max:'快递、包装分别取最高值'};
 const feeVersions=Object.keys(book.bundleFees||{}).sort().reverse();
 const feeAt=day=>book.bundleFees?.[feeVersions.find(d=>d<=day)]?.mode||'strict';
 const modes={actual:'整单实际成本',ship:'按发货日',default:'恢复成交日'};
 const button=(op,text,attr='',cls='text')=>`<button type="button" data-cb="${op}" class="${cls}" ${attr}>${text}</button>`;
 const skuLabel=r=>`<b class="cb-product" title="${esc(spec(r))}">${esc(r.name||'未命名商品')}</b><small>${esc(r.spec||'未注明规格')} · ${esc(r.sku)}</small>`;
 const variant=r=>`<b class="cb-product cb-variant" title="${esc(r.spec||'未注明规格')}">${esc(r.spec||'未注明规格')}</b><small>SKU ${esc(r.sku)}</small>${r.supplement?'<small>补差价 · 按'+(r.supplement.denomination===100?'元':'分')+'计价</small>':''}`;
 const groupLabel=rows=>`<span class="cb-title"><strong>${esc(rows[0].name||'未命名商品')}</strong>
  <span>${rows[0].goods_id?'商品 ID '+esc(rows[0].goods_id)+' · ':''}${rows.length} 个规格</span></span>`;
 const cell=(x,cls='')=>`<td class="left ${cls}">${x}</td>`;
 const table=(head,body)=>`<div class="grid cb-grid"><table><thead><tr>${head.map(t=>`<th class="left">${t}</th>`).join('')}</tr></thead><tbody id="cbRows">${body}</tbody></table></div>`;
 const navHtml=`<div class="cb-metrics">${metric('catalog','今日已有成本',priced+' / '+catalog.length,'按 SKU 统计')+metric('missing','有历史缺口的 SKU',missing.length,'点击补录缺少成本的日期')+metric('orders','待核成本的订单行',count,'含规格、件数待核')+metric('history','成本变更',log.length,'按保存批次追溯')}</div><div class="tabs">${nav}</div>`;
 const checked=new Set();
 const inventory=tab==='catalog'||tab==='missing';
 let filter=inventory?state.view:'',pg=0,filtered=[],pageRows=[],visibleGroups=[];
 const help={catalog:'显示今天生效的成本。未调价会沿用上一版，可在历史中查看未来版本。',missing:'按已采订单列出历史成本缺项，首次建议日期为最早缺成本的成交日。请核实后保存。',orders:'按成交日从新到旧显示本店已采订单。已核实的发货前全额退款免计成本。',history:'单击详情查看变更前后金额。撤销按整批执行，同一记录如有后续变更，先撤销最新的一批。'};
 const bulk=`<div class="cb-tools"><span id="cbSelected"></span>${button('clear','清空选择','hidden')}${button('multi','批量定价','disabled','')+button('pct','比例调价','disabled','')+button('daily','今日调价','','primary')}</div>`;
 const search=`<input id="cbSearch" type="search" placeholder="搜索${tab==='orders'?'订单号、商品或 SKU':tab==='history'?'SKU、订单号或备注':'商品、规格或 SKU'}" aria-label="搜索成本记录">`;
 const sheet=up=>`<svg class="cb-sheet" viewBox="0 0 94 74" fill="none" stroke="currentColor" stroke-linejoin="round" aria-hidden="true">
   <g transform="skewY(-12) translate(0,14)">
     <rect x="8" y="7" width="58" height="45" rx="5" fill="currentColor" opacity=".15"/>
     <rect x="16" y="3" width="58" height="45" rx="5" fill="var(--panel)"/>
     <path d="M16 15H74M16 26H74M16 37H61M31 15V48M45 15V48M59 15V48" opacity=".4"/>
     <path d="M21 9H34M38 9H43" stroke-linecap="round" stroke-width="3"/>
     <path d="M32 16H44V25H32zM46 27H58V36H46z" stroke="none" fill="currentColor" opacity=".6"/>
   </g>
   <g transform="translate(71 49)"><circle r="16" fill="var(--panel)"/><g transform="rotate(${up?180:0})">
     <path class="cb-arrow" d="M0 -8V7M-6 1L0 7L6 1" stroke-linecap="round" stroke-width="2.5"/></g></g></svg>`;
 const fileInput=`<input id="cbFile" type="file" aria-label="选择成本表格" accept=".xlsx,.csv" ${inventory?'hidden':''}>`;
 const alert=`<p id="cbWarn" class="loss" role="alert"></p>`;
 const exportButton=(scope,label,available)=>button('excel',icon('export')+'<span>'+label+'</span>',
   `data-scope="${scope}" ${available?'':'disabled'}`,'cb-export');
 const instructions='同一商品的规格排在一起。只填黄色的 D 列生效日期和 E 列综合单价（元），两列都留空会跳过该行。补差价商品请将两列留空，在对应 SKU 选择计费方式。';
 const upload=`<div class="cb-import">
   <div><h3>${sheet(false)}<span>第一步</span>导出 SKU 到 Excel</h3>
     <p>${instructions}“最早缺成本日”仅供参考，请按实际生效日填写。</p>
     <div class="cb-tools">${exportButton('all','导出全部 SKU',catalog.length)}${exportButton('missing','仅导出待补 SKU',missing.length)}</div></div>
   <div><h3>${sheet(true)}<span>第二步</span>上传并预览</h3>
     <p>支持 .xlsx 和 CSV，每批最多 700 KB、2,000 条。日期示例 ${now}，金额最多两位小数。请保留表头和编号。</p>
     ${fileInput}
     <button class="primary" id="cbUpload">检查并预览</button></div></div>
   ${note('导入为单件综合成本。若同一 SKU、同一生效日已有分项费用，确认后将替换为综合单价。')}${alert}`;
 const exchange=`<div class="cb-exchange">
    <div><b>Excel 批量填写</b><p>${instructions}</p></div>
    <div class="cb-tools">${exportButton('list','导出 SKU 到 Excel',false)}
    ${fileInput}${button('upload','上传成本表','','')}</div></div>${alert}`;
 mount(navHtml+panel(tabs.costs[tab],tab==='upload'?upload:
  `${inventory?exchange:''}<p class="cb-note">${help[tab]} 不受首页日期筛选限制。</p><div id="cbTable"></div><div class="pager" id="cbPager"></div>`,
  tab==='upload'?'':`<div class="cb-tools">${search}${inventory?bulk:''}${tab==='orders'?button('bundleFees','多规格费用规则','',''):''}</div>`));
 focusTab(v);
 function toggle(){
  if(!inventory)return;
  $('cbSelected').textContent='已选 '+checked.size+' 项';
  v.querySelector('[data-cb=clear]').hidden=!checked.size;
  v.querySelectorAll('[data-cb=multi],[data-cb=pct]').forEach(b=>b.disabled=!checked.size);
  function mark(box,rows){
   const n=rows.filter(r=>checked.has(r.sku)).length;
   box.checked=n>0&&n===rows.length;box.indeterminate=n>0&&n<rows.length
  }
  if($('cbAll'))mark($('cbAll'),filtered);
  v.querySelectorAll('input[data-product-check]').forEach(box=>mark(box,visibleGroups[Number(box.dataset.productCheck)]));
  const download=v.querySelector('[data-scope=list]');
  download.disabled=!checked.size&&!filtered.length;
  download.querySelector('span').textContent=checked.size?'导出所选 Excel（'+checked.size+'）':
   filter.trim()?'导出筛选结果 Excel':tab==='missing'?'导出待补 SKU 到 Excel':'导出 SKU 到 Excel'
 }
 function draw(){
  const rows=tab==='orders'?orders:tab==='history'?log:tab==='missing'?missing:catalog;
  const query=filter.toLowerCase().trim();
  filtered=rows.filter(r=>!query||(tab==='history'?[r.memo,labels[r.kind],...r.changes.map(c=>c[0].join(' '))].join(' '):[r.sn,r.sku,bySku.get(r.sku)?.goods_id,bySku.get(r.sku)?.name,bySku.get(r.sku)?.spec,
   ...bundleItems(r).flatMap(i=>[i.sku,i.goods_id,i.goods,i.spec])].join(' ')).toLowerCase().includes(query));
  const products=inventory?groups(filtered):[],pages=batches(products,30);
  const max=Math.max(1,inventory?pages.length:Math.ceil(filtered.length/30));
  pg=Math.max(0,Math.min(pg,max-1));
  visibleGroups=pages[pg]||[];
  pageRows=inventory?visibleGroups.flat():filtered.slice(pg*30,pg*30+30);
  const heads=inventory?['<input type="checkbox" id="cbAll" aria-label="全选筛选结果" title="全选全部筛选结果"><label for="cbAll">全选筛选结果</label>','规格 / SKU','今日成本','生效日 / 沿用','历史缺口','操作']:
   tab==='orders'?['成交日 / 订单号','商品 / 规格','件数','成本合计','计价依据','操作']:['时间','操作','条数','受影响订单','备注','操作'];
  const row=(r,j)=>{
   const at='data-at="'+j+'"';
   if(inventory){
    const age=r.since?Math.floor((Date.parse(now)-Date.parse(r.since))/DAY):0;
    const scheduled=Object.keys(versions[r.sku]||{}).some(x=>x>now);
    return '<tr>'+cell(`<input aria-label="选择 ${esc(r.sku)}" type="checkbox" data-sku="${esc(r.sku)}" ${checked.has(r.sku)?'checked':''}>`)+cell(variant(r))+cell((r.supplement&&r.missing?chip('待选计费方式','warn'):r.rate?esc(amount(r.rate)):chip('未录入','warn'))+(r.rate?.parts?'<small>分项成本</small>':''))+cell((r.since||'—')+'<small>'+(r.since?(age?'沿用 '+age+' 天':'今日生效'):'')+(scheduled?' · 有后续版本':'')+'</small>')+cell(r.missing?chip(r.missing+' 单 · '+(r.supplement?money(r.qty*(r.supplement.denomination||1)):r.qty+' 件'),'warn')+'<small>最早 '+r.first+'</small>':'—')+cell(button('set',r.supplement?'补差价成本':r.rate?'调价':'录入',at)+button('versions','历史',at))+'</tr>'
   }
   if(tab==='orders'){
    const over=r.override;
    const basis=over?.charge==='once'?'本 SKU 一次性成本':over?('total' in over?'整单实际成本':'发货日 '+over.dispatch):r.supplement?'补差价计费':'成交日';
    const items=bundleItems(r);
    const label=items.length?'<b>整单 · '+items.length+' 个 SKU</b>'+bundleLabel(r):bySku.has(r.sku)?skuLabel(bySku.get(r.sku)):'待核';
    return '<tr>'+cell(esc(r.day)+'<small>'+esc(r.sn)+'</small>')+cell(label)+cell(r.supplement?esc(r.qty)+(r.denomination===100?' 元':' 分'):esc(r.qty??'—'))+cell(money(r.cost))+cell(esc(r.locked||r.costReason||(over&&r.cost==null?'覆盖记录待核':basis)))+cell(r.locked?'—':over?.charge==='once'?button('set','补差价成本',at):button('order',items.length?'设置整单成本':'设置成本',at))+'</tr>'
   }
   return '<tr>'+cell(esc(r.stamp.slice(0,19).replace('T',' ')))+cell(esc(labels[r.kind]||r.kind)+' #'+r.id+(r.undo?' → #'+r.undo:''))+cell(r.changes.length)+cell(r.impact.orders??'—')+cell(`<span class="cb-product" title="${esc(r.memo)}">${esc(r.memo||'—')}</span>`)+cell(button('log','详情',at)+(r.canUndo?button('undo','撤销',at):''))+'</tr>'
  };
  let index=0;
  const body=inventory?visibleGroups.map((rows,i)=>{
   const pick=`<input type="checkbox" data-product-check="${i}" aria-label="全选本组 ${esc(rows[0].name||rows[0].sku)} 的规格">`;
   const link=book.linkCandidates?.[rows[0].goods_id]?button('supplementLink','标记补差价',`data-product="${i}"`):'';
   const edit=rows.length>1?button('group','按规格录入',`data-product="${i}"`):'';
   return `<tr class="cb-group"><td colspan="6"><div>${pick}${groupLabel(rows)}${link}${edit}</div></td></tr>`+
     rows.map(r=>row(r,index++)).join('')
  }).join(''):pageRows.map(row).join('');
  $('cbTable').innerHTML=body?table(heads,body):empty(query?'没有匹配的记录':tab==='missing'?'已匹配的 SKU 暂无成本缺口':'暂无记录',query?'换一个关键词试试':'');
  $('cbRows')?.querySelectorAll('td').forEach(td=>{
   if(!inventory||td.cellIndex)td.dataset.label=heads[td.cellIndex]
  });
  $('cbPager').innerHTML=`<span>共 ${inventory?products.length+' 组商品 · '+filtered.length+' 个 SKU':filtered.length+' 条'}</span><span class="spacer"></span>${button('prev','上一页',pg?'':'disabled','')}${pg+1} / ${max}${button('next','下一页',pg+1<max?'':'disabled','')}`;
  toggle()
 }
 if(tab!=='upload'){
  $('cbSearch').value=filter;
  $('cbSearch').oninput=e=>{pg=0;filter=e.target.value;draw()};
  $('cbTable').onchange=e=>{
   const el=e.target;
   if(el.id==='cbAll'||el.hasAttribute('data-product-check')){
    const rows=el.id==='cbAll'?filtered:visibleGroups[Number(el.dataset.productCheck)];
    for(const r of rows)el.checked?checked.add(r.sku):checked.delete(r.sku);
    v.querySelectorAll('input[data-sku]').forEach(box=>box.checked=checked.has(box.dataset.sku));
    toggle()
   }
   if(el.dataset.sku){el.checked?checked.add(el.dataset.sku):checked.delete(el.dataset.sku);toggle()}
  };
  draw()
 }
 const partNames={purchase:'采购',pack:'包装',freight:'快递',labor:'人工',other:'其他'};
 const explain=r=>!r?'未设置':'unit' in r?amount(r):r.charge==='once'?'首笔入账 '+money(r.total)+'（已含在 SKU 一次性成本内）':'total' in r?'整单 '+money(r.total):'发货日 '+r.dispatch;
 const breakdown=r=>r?.parts?`<p class="cb-note">${Object.entries(partNames).map(([k,t])=>t+money(r.parts[k])+(r.once.includes(k)?'/单':'/件')).join(' · ')}</p>`:'';
 function differences(rows,preview=false){
  if(rows[0]?.[0][0]==='supplementLink'&&rows[0][0].length===3){
   const [[key,,rule]]=rows;
   return line('商品 ID '+key[1],rule?'补差价 · 每件 '+(rule.denomination===100?'1 元':'1 分'):'恢复原计价方式')+
    note(rule?'适用于本店该商品全部历史和后续订单。请按 SKU 登记补差价成本，平台件数不计入实物销量。':'撤销本次手动标记，恢复原有成本规则。')
  }
  if(rows[0]?.[0][0]==='bundleFees'&&rows[0][0].length===3){
   const [[key,a,b]]=rows;
   return line('多规格订单 · '+key[2],(a?feeModes[a.mode]:'沿用此前规则')+' → '+(b?feeModes[b.mode]:'撤销该版本'))
  }
  return rows.map(([key,a,b])=>`<div class="cb-diff"><strong>${esc(key.length===1?'订单 '+key[0]:spec(bySku.get(key[0])||{})+' · '+key[0])}</strong><small>${esc(key[1]||'订单专属成本')}</small><div>${esc(a?explain(a):key.length===1?'按成交日':preview?explain(rates(...key)):'无同日版本')} → <b>${esc(b?explain(b):key.length===1?'按成交日':'移除该版本')}</b></div>${a?.parts?'<small>原分项</small>'+breakdown(a):''}${b?.parts?'<small>新分项</small>'+breakdown(b):''}</div>`).join('')
 }
 function impact(info){
  if(info.orders==null)return '';
  return line('成本有变化',info.orders+' 笔订单')+(info.orders?line('成交日范围',info.first+' 至 '+info.last):'')+
   (info.compared?line('原有成本变动 · '+info.compared+' 单',money(info.delta))+line('其他项目不变时利润变动',money(-info.delta)):'')+
   (info.filled?line('补齐成本 · '+info.filled+' 单',money(info.filledCost))+note('原来缺少成本的订单单列，未按零成本计算利润变化。'):'')+
   (info.removed?note('将有 '+info.removed+' 笔订单恢复为缺成本，相关利润将暂缓核算。'):'')+
   (info.replaced?note('将替换 '+info.replaced+' 条同日版本，原值保存在变更记录中。'):'')+
   (info.examples?.length?'<details class="cb-examples"><summary>查看受影响订单（前 10 笔）</summary>'+info.examples.map(([d,sn,a,b])=>line(d+' · '+sn,money(a)+' → '+money(b))).join('')+'</details>':'')
 }
 const memo='<label>备注<input name="memo" maxlength="100" placeholder="选填，如本批进价调整"></label>';
 const dateBox=(value,field='day',label='生效日期')=>`<label>${label}<input name="${field}" type="date" required value="${esc(value)}"></label>`;
 const num=(name,val='',label='')=>`<input name="${esc(name)}" type="number" inputmode="decimal" min="0" max="99999999.99" step=".01"
  ${label?'aria-label="'+esc(label)+'"':'required'} value="${esc(val)}" placeholder="${label?'留空跳过':'0.00'}">`;
 const yuan=v=>v==null?'':(v/100).toFixed(2);
 function form(title,inner,collect){
  dialog(title,`<div class="cb-shoplabel">${icon('store')}${esc(shop.label)}</div>
   <form id="cbEdit" class="cb-form">${inner}${memo}<p role="alert" class="loss"></p>
    <div class="cb-actions"><button class="primary" type="submit">预览影响</button></div>
   </form><div id="cbPreview" hidden></div>`);
  const editor=$('cbEdit'),f=editor.elements,preview=$('cbPreview'),send=editor.querySelector('[type=submit]'),warn=editor.querySelector('[role=alert]');
  editor.onsubmit=async e=>{
   e.preventDefault();warn.textContent='';send.disabled=true;
   try{
    const payload={...collect(f),memo:f.memo.value,revision:book.revision};
    const result=await request(api,{...payload,action:'preview'});
    if(seq!==nonce||!editor.isConnected)return;
    editor.hidden=true;preview.hidden=false;
    preview.innerHTML=`<h3>确认${labels[payload.op]} · ${result.changes.length} 条</h3>${impact(result.impact)}
      <p class="cb-note">范围包含本店已采到的成交记录。成本按生效日延续至下一版本前，其他核算缺项仍保留。</p>
      <details ${result.changes.length<=4?'open':''}><summary>核对变更明细</summary>${differences(result.changes,true)}</details>
      <p class="loss" role="alert"></p><div class="cb-actions"><button id="cbBack">返回修改</button><button id="cbSave" class="primary">${payload.op==='undo'?'确认撤销':'确认保存并重算'}</button></div>`;
    $('dialog').scrollTop=0;
    const back=$('cbBack'),save=$('cbSave');
    back.onclick=()=>{editor.hidden=false;preview.hidden=true};
    save.onclick=async()=>{
     save.disabled=back.disabled=true;
     try{
      const done=await request(api,{...payload,action:'commit',ticket:result.ticket});
      if(editor.isConnected)$('dialog').close();
      await load();toast('已保存 '+done.saved+' 条，'+done.impact.orders+' 笔订单成本发生变化')
     }catch(err){preview.querySelector('[role=alert]').textContent=err.message+'。如网络中断，请刷新变更记录确认结果。';back.disabled=false}
    }
   }catch(err){warn.textContent=err.message}finally{send.disabled=false}
  };
  return f
 }
 const initialDay=item=>item.first&&(tab==='missing'||!item.rate)?item.first:now;
 function editSupplement(item){
  const info=item.supplement,current=rates(item.sku,info.day);
  const f=form('补差价成本',`<strong>${esc(item.name)} · SKU ${esc(item.sku)}</strong>
   <p>共 ${info.orders} 笔，实收 ${money(info.income)}。平台每 ${info.denomination===100?'1 元':'1 分钱'} 记 1 件，件数不能当作发货量。</p>
   <label>成本计法<select name="charge" required><option value="">请选择</option>
    <option value="none">只收差价，无新增成本</option>
    <option value="once">整个 SKU 只计一次</option>
    <option value="order">每笔补差价订单计一次</option></select></label>
   <label id="cbCharge"><span>新增成本（元）</span>${num('price')}</label>
   <p id="cbChargeInfo" class="cb-note"></p>`,fields=>{
    const charge=fields.charge.value;
    return {op:'set',rows:[{sku:item.sku,day:info.day,charge,price:charge==='none'?'0':fields.price.value}]}
   });
  if(current?.charge){
   f.charge.value=current.charge;
   f.price.value= current.charge==='once'?yuan(current.total):current.charge==='order'?yuan(current.fixed):''
  }
  function refresh(){
   const mode=f.charge.value;
   f.price.disabled=$('cbCharge').hidden=!mode||mode==='none';
   $('cbCharge').querySelector('span').textContent=mode==='once'?'一次性总成本（元）':'每单新增成本（元）';
   const moved=current?.charge==='once'&&current.anchor!==info.anchor;
   $('cbChargeInfo').textContent=mode==='once'?(info.anchor?
    (moved?'原计费订单已在发货前全额退款。确认后，':'')+'只记在 '+info.anchorDay+' 的首笔有效成交（尾号 '+info.anchor.slice(-6)+'），其他订单不重复计费。'
    :'全部订单已在发货前全退，当前没有可归属的一次性成本订单。'):
    mode==='order'?'每笔订单只计一次，与平台标记件数无关。':mode==='none'?'保留原订单成本，补收差价不再增加成本。':'只填写未在原订单中计算过的成本。'
  }
  f.charge.onchange=()=>{f.price.value='';refresh()};refresh()
 }
 function edit(ids,pct=false){
  const item=bySku.get(ids[0]),single=ids.length===1;
  if(single&&item.supplement&&!pct)return editSupplement(item);
  if(ids.some(sku=>bySku.get(sku)?.supplement))return toast('补差价商品须单独设置成本，请取消勾选该商品后再批量修改。');
  const initial=single?initialDay(item):now,rate=single?rates(item.sku,initial):null;
  const title=single?esc(spec(item))+'<small>SKU '+esc(item.sku)+'</small>':'已选 '+ids.length+' 项 SKU';
  const head=`<strong>${title}</strong>${dateBox(initial)}<p class="cb-note" id="cbBase"></p>`;
  if(pct){
   const f=form('按比例调价',head+`<label>调整范围<select name="target"><option value="all">全部成本</option><option value="purchase">仅采购价（限分项）</option></select></label>
    <label>调整百分比<input name="pct" type="number" step=".01" min="-100" max="999.99" required placeholder="上涨 10% 填 10，下降填负数"></label>
    <p>按生效日原版本逐项调价，金额四舍五入到分。未设置原价的商品须先录入。</p>`,
    f=>({op:'adjust',rows:ids.map(sku=>({sku,day:f.day.value})),percent:f.pct.value,target:f.target.value}));
   $('cbBase').textContent='相同生效日将覆盖该日原版本。';return
  }
  const fields=Object.entries(partNames).map(([k,t])=>`<label>${t}${num(k,yuan(rate?.parts?.[k]??(k==='purchase'?null:0)))}${['pack','freight'].includes(k)?`<select name="${k}Unit" aria-label="${t}计费方式"><option value="each">每件</option><option value="order" ${rate?.once?.includes(k)?'selected':''}>每单</option></select>`:'<small>每件</small>'}</label>`).join('');
  const f=form(single?'维护 SKU 成本':'批量设置相同成本',head+`<label>录入方式<select name="mode"><option value="simple">单件综合成本</option><option value="detail" ${rate?.parts?'selected':''}>分项成本</option></select></label>
   <fieldset id="cbSimple"><label>综合单价（元）${num('price',rate?.parts?'':yuan(rate?.unit))}</label><p>填每件含快递和包装的全部成本。按订单收取快递费时请使用分项成本。</p></fieldset>
   <fieldset id="cbDetail">${fields}<p id="cbSum"></p></fieldset>
   <p class="cb-note">版本按北京时间生效，早于此日的订单不会因本次定价而改变（按实际发货日计价的订单除外）。</p>`,
   f=>{const val=f.mode.value==='simple'?{price:f.price.value}:{parts:Object.fromEntries(Object.keys(partNames).map(k=>[k,f[k].value])),once:['pack','freight'].filter(k=>f[k+'Unit'].value==='order')};
     return {op:'set',rows:ids.map(sku=>({sku,day:f.day.value,...val}))}});
  function update(){
   const detail=f.mode.value==='detail';
   $('cbSimple').disabled=$('cbSimple').hidden=detail;
   $('cbDetail').disabled=$('cbDetail').hidden=!detail;
   const since=f.day.value;
   $('cbBase').textContent=single?'生效日原价　'+amount(rates(item.sku,since))+(versions[item.sku]?.[since]?' · 将覆盖同日版本':''):'所有勾选的 SKU 使用相同的新价格。不同定价请用今日调价或表格导入。';
   let unit=0,fixed=0;
   for(const k of Object.keys(partNames)){
    const price=Math.round(Number(f[k].value)*100);
    if(f[k+'Unit']?.value==='order')fixed+=price;else unit+=price
   }
   $('cbSum').textContent=amount({unit,fixed})
  }
  $('cbEdit').oninput=update;update()
 }
 function priceList(rows,perSkuDate=false){
  if(!rows.length)return toast('当前没有可维护的商品');
  if(rows.length===1&&rows[0].supplement)return editSupplement(rows[0]);
  const skipped=rows.filter(r=>r.supplement).length;
  rows=rows.filter(r=>!r.supplement);
  if(!rows.length)return toast('补差价商品请在对应 SKU 点击“补差价成本”。');
  let index=0;
  const products=groups(rows);
  const fields=products.map(group=>groupLabel(group)+group.map(r=>{
   const i=index++,initial=initialDay(r);
   const date=perSkuDate?`<label>生效日期<input type="date" aria-label="${esc(r.sku)} 生效日期" name="day${i}" value="${esc(initial)}"></label>`:'';
   const price=num('p'+i,'',r.sku+' 综合单价');
   return `<div class="cb-price"><span>${variant(r)}<small>今日 ${esc(amount(r.rate))}</small></span>${date}<label>单价（元/件）${price}</label></div>`
  }).join('')).join('');
  const text=(skipped?'已跳过 '+skipped+' 个补差价 SKU，请单独设置成本。':'')+(perSkuDate?'请核实每个规格的生效日期。缺成本的规格可从最早缺成本日补录。':'以下价格自 '+now+' 生效。');
  form(perSkuDate?'按规格录入':'今日调价',`<p>${text}填写每件综合成本（元），留空不变。按单收取快递或包装费时请单独录入分项成本。</p>
   <div class="cb-daily ${perSkuDate?'cb-dated':''}">${fields}</div>`,f=>{
    const edits=products.flat().map((r,i)=>({sku:r.sku,day:perSkuDate?f['day'+i].value:now,price:f['p'+i].value})).filter(x=>x.price!=='');
    if(!edits.length)throw Error('请至少填写一个规格的综合单价');
    return {op:'set',rows:edits}
   })
 }
 function order(r){
  const mixed=bundleItems(r).length>0;
  const f=form(mixed?'设置整单成本':'设置订单成本',`<strong>${esc(r.sn)}</strong><p>${mixed?bundleLabel(r):esc(spec(bySku.get(r.sku)))} · ${r.supplement?'补差价 '+money(r.qty*(r.denomination||1)):r.qty+' 件'}<br>成交日 ${r.day}　原合计 ${money(r.cost)}</p>
   ${mixed?'<p>默认逐个规格按件计算，同一笔整单运费或包装费只计一次。填写实际总额后整单只扣一次，保留各 SKU 原有单价。</p>':''}
   <label>核算依据<select name="mode"><option value="actual">实际整单总成本</option><option value="ship">按实际发货日</option><option value="default">恢复按成交日</option></select></label>
   <label id="cbActual">整单金额（元）${num('total',yuan(r.override?.total))}</label>
   ${dateBox(r.override?.dispatch||'','dispatch','实际发货日')}
   <p>实际整单金额已包含全部件数、包装和快递，优先于 SKU 价格。按发货日时请据实填写日期，使用该日的 SKU 版本。两种方式都在成交日计入成本。</p>`,
   f=>({op:'order',sn:r.sn,mode:f.mode.value,total:f.total.value,dispatch:f.dispatch.value}));
  f.mode.value=r.override?.dispatch?'ship':'actual';
  f.dispatch.min=r.day;f.dispatch.max=now;
  f.mode.onchange=()=>{f.total.disabled=$('cbActual').hidden=f.mode.value!=='actual';f.dispatch.disabled=f.dispatch.parentElement.hidden=f.mode.value!=='ship'};
  f.mode.onchange()
 }
 const selectedRows=()=>checked.size?catalog.filter(x=>checked.has(x.sku)):filtered;
 async function download(button,rows,part=''){
  const warning=$('cbWarn'),message=button.querySelector('span');
  warning.textContent='';button.disabled=true;
  const old=message.textContent;message.textContent='正在导出…';
  try{
   const response=await fetch(base+'costtemplate',{method:'POST',cache:'no-store',
    headers:{'Content-Type':'application/json','X-Dashboard':'sync'},
    body:JSON.stringify({revision:book.revision,skus:rows.map(r=>r.sku)})});
   if(seq!==nonce)return;
   if(response.redirected&&new URL(response.url).pathname==='/login'){location.assign('/login');return}
   if(!response.ok||!response.headers.get('Content-Type')?.includes('spreadsheetml.sheet')){
    const error=await response.json().catch(()=>({}));
    throw Error(error.error||'导出失败，请刷新后重试')
   }
   const file=await response.blob();
   if(seq!==nonce)return;
   const link=document.createElement('a');
   link.download=shop.label.replace(/[\\/:*?"<>|]/g,'_')+'-SKU成本-'+now+part+'.xlsx';
   link.href=URL.createObjectURL(file);link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000)
  }catch(err){
   if(seq!==nonce)return;
   if($('dialog').open&&button.closest('#dialog')){$('dialog').close()}
   warning.textContent=err.message
  }finally{
   button.disabled=false;message.textContent=old;
   if(seq===nonce)toggle()
  }
 }
 function exportSheet(trigger){
  const scope=trigger.dataset.scope,rows=scope==='all'?catalog:scope==='missing'?missing:selectedRows();
  if(!rows.length)return toast('当前没有可导出的 SKU');
  const limit=2000;
  if(rows.length<=limit)return download(trigger,rows);
  // Each downloaded file can be filled in full and submitted as one import.
  const parts=batches(groups(rows),limit).flatMap(batch=>{
   const rows=batch.flat(),chunks=[];
   for(let i=0;i<rows.length;i+=limit)chunks.push(rows.slice(i,i+limit));
   return chunks
  });
  dialog('分批导出 SKU',`<p>${esc(shop.label)} 共 ${rows.length} 个 SKU，每个文件最多 ${limit} 行。填写后请逐份上传。</p>
   <div class="cb-tools">${parts.map((part,i)=>`<button data-part="${i}">${icon('export')}<span>第 ${i+1} 批 · ${part.length} 个 SKU</span></button>`).join('')}</div>`);
  $('details').querySelectorAll('button[data-part]').forEach((btn,i)=>btn.onclick=()=>download(btn,parts[i],'-第'+(i+1)+'批'))
 }
 function uploadFile(){
  const file=$('cbFile').files[0],warning=$('cbWarn');
  if(!file||!/\.(xlsx|csv)$/i.test(file.name)||file.size>700000){warning.textContent='请选择 700 KB 以内的 .xlsx 或 .csv 文件';return}
  warning.textContent='';
  const reader=new FileReader();
  reader.onerror=()=>warning.textContent='文件读取失败';
  reader.onload=()=>{
   if(seq!==nonce)return;
   form('导入综合单价',`<strong>${esc(file.name)}</strong><p>系统会先检查店铺、商品、SKU、日期和单价。确认保存之前不会写入账本。</p>`,()=>({op:'import',file:reader.result.split(',')[1]}));
   $('cbEdit').requestSubmit()
  };
  reader.readAsDataURL(file)
 }
 if(tab==='upload')$('cbUpload').onclick=uploadFile;
 if(inventory)$('cbFile').onchange=uploadFile;
 v.onclick=e=>{
  const b=e.target.closest('[data-cb]');if(!b||nonce!==seq)return;
  const action=b.dataset.cb,r=pageRows[Number(b.dataset.at)];
  if(action==='next'||action==='prev'){pg+=action==='next'?1:-1;draw();return}
  if(action==='clear'){checked.clear();draw();return}
  if(action==='supplementLink'){
   const item=visibleGroups[Number(b.dataset.product)][0],gid=item.goods_id,rule=book.linkCandidates[gid];
   const unit=rule.denomination===100?'1 元':'1 分';
   return form('标记补差价商品',line('商品',item.name)+line('商品 ID',gid)+line('每件面额',unit)+
    line('覆盖记录',rule.orders+' 单 · 实收 '+money(rule.income))+
    note('作用于该商品的全部历史和今后订单。标记后不再按实物件数乘成本，需单独选择每个 SKU 的成本计法。可在变更记录中撤销。')+
    '<label><input type="checkbox" required name="confirmLink"> 确认该商品仅用于补收差价，每件代表 '+unit+'</label>',
    ()=>({op:'supplementLink',goods_id:gid,denomination:rule.denomination}))
  }
  if(action==='bundleFees')return form('多规格费用规则',
   note('只影响同一单内有多个 SKU 的商品。按件费用仍按件数计算，已填写的整单实际成本优先。')+
   line('当前规则',feeModes[feeAt(now)])+dateBox(now)+
   `<label>同单按单费用<select name="mode">${Object.entries(feeModes).map(([k,t])=>`<option value="${k}" ${feeAt(now)===k?'selected':''}>${t}</option>`).join('')}</select></label>`+
   note('只有当每单确实按最高费用收取时才选择取最高值。每单分别计算一次快递和一次包装，生效日之前的订单保持原规则。')+
   feeVersions.map(d=>line(d,feeModes[book.bundleFees[d].mode])).join(''),
   f=>({op:'bundleFees',day:f.day.value,mode:f.mode.value}));
  if(action==='excel')return exportSheet(b);
  if(action==='upload'){$('cbFile').value='';$('cbFile').click();return}
  if(action==='daily')return priceList(selectedRows());
  if(action==='group')return priceList(visibleGroups[Number(b.dataset.product)],true);
  if(action==='multi'||action==='pct')return edit(selectedRows().map(row=>row.sku),action==='pct');
  if(action==='set')return edit([r.sku]);
  if(action==='order')return order(r);
  if(action==='undo')return form('撤销第 '+r.id+' 批变更',note('撤销将恢复本批次保存前的版本及订单核算依据。'),()=>({op:'undo',event:r.id}));
  if(action==='log')return dialog('变更记录 #'+r.id,line('店铺',shop.label)+line('备注',r.memo||'—')+impact(r.impact)+differences(r.changes));
  if(action==='versions'){
   const all=Object.entries(versions[r.sku]||{}).sort(([x],[y])=>y.localeCompare(x));
   dialog('成本版本',`<strong>${esc(spec(r))}</strong><p>${esc(shop.label)} · SKU ${esc(r.sku)}</p>`+(all.length?all.map(([d,a])=>line(d+(d===r.since?' · 当前':d>now?' · 未来':''),amount(a))+breakdown(a)).join(''):note('暂无历史版本'))+'<button id="cbAdd" class="primary">添加成本版本</button>');
   $('cbAdd').onclick=()=>edit([r.sku])
  }
 }
}
