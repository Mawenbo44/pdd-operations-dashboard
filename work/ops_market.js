'use strict';
// Render one already-authorized store. Keep original server indexes through all filtering.
(() => {
  const rows=v=>Array.isArray(v)?v:[];
  const number=Number.isFinite;
  const edit=()=>state.role==='owner'||state.role==='operator';
  const units=(v,s='')=>number(v)?fmt(v)+s:'待核';
  const cash=v=>number(v)?money(v):'待核';
  const date=v=>esc(v?String(v).replace('T',' ').slice(0,16):'时间待核');
  const small=s=>'<small>'+esc(s)+'</small>';
  const label=(name,value,cls='')=>'<div><dt>'+esc(name)+'</dt><dd class="'+cls+'">'+esc(value)+'</dd></div>';
  const stats=(...pairs)=>'<dl class="om-stats">'+pairs.join('')+'</dl>';
  const actions=html=>html?'<div class="om-actions">'+html+'</div>':'';
  const button=(op,i,title)=>edit()?'<button type="button" data-op="'+op+'" data-index="'+i+'">'+esc(title)+'</button>':'';
  const link=url=>typeof url==='string'&&/^https:\/\/pifa\.pinduoduo\.com\/goods\/detail\/\?gid=[1-9][0-9]{0,19}$/.test(url)?
    '<a href="'+esc(url)+'" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">批发详情 ↗</a>':'';
  const gaps=values=>rows(values).length?'<p class="om-warn">'+values.map(esc).join(' · ')+'</p>':'';
  function jump(names){
    return '<nav class="om-jump" aria-label="本页定位">'+names.map((name,i)=>
      '<button type="button" data-om-go="'+i+'">'+esc(name)+'</button>').join('')+'</nav>';
  }
  function list(items,{kind,search,all,render,placeholder,none}){
    if(!items.length)return empty(...none);
    const options=[...new Set(items.map(kind).filter(Boolean))];
    return '<div class="om-list" data-om-list><div class="om-controls">'+
      '<input type="search" aria-label="'+esc(placeholder)+'" placeholder="'+esc(placeholder)+'" data-om-find>'+
      '<select data-om-kind aria-label="'+esc(all)+'"><option value="">'+esc(all)+'</option>'+
      options.map(s=>'<option value="'+esc(s)+'">'+esc(s)+'</option>').join('')+'</select>'+
      '<span data-om-count aria-live="polite">'+items.length+' 条</span></div>'+
      items.map((r,i)=>'<article class="om-item" data-om-row data-kind="'+esc(kind(r))+
        '" data-key="'+esc(search(r).join(' '))+'"'+(i>=6?' hidden':'')+'>'+render(r,i)+'</article>').join('')+
      '<p class="om-quiet" data-om-none hidden>没有符合筛选条件的记录。</p>'+
      '<button type="button" class="om-more" data-om-more'+(items.length<=6?' hidden':'')+'>显示更多</button></div>';
  }

  function opportunity(r,i){
    const color=['候选规格','小样测试'].includes(r.status)?'good':r.status==='复核毛利'?'loss':'warn';
    const skuWindow=r.skuFrom&&r.skuTo?r.skuFrom+' 至 '+r.skuTo:'尚无连续已核时段';
    const when=r.start&&r.through?r.start+' 至 '+r.through+'，':'';
    return '<div class="om-head"><div><b>'+esc(r.title)+'</b>'+
      small([r.spec||'规格待核',r.state||'状态待核','SKU '+r.sku].join(' · '))+'</div>'+chip(r.status,color)+'</div>'+
      stats(label(r.priceBasis||'展示价',cash(r.price)),label('可售库存',units(r.stock,' 件')),
        label(r.skuDays?'本规格 '+units(r.skuDays,' 天')+'成交':'本规格成交',units(r.skuUnits,' 件')),
        label('整款近 7 天实收',cash(r.income)))+
      '<div class="om-line"><p>'+esc(r.action)+'</p>'+actions(button('make',i,'制作商品')+button('test',i,'记录测款'))+'</div>'+
      '<details><summary>核对销量与成本</summary><div class="om-detail">'+
      '<p>本规格成交区间为'+esc(skuWindow)+'。商品快照更新于 '+date(r.checked)+'。</p>'+
      '<p>'+esc(when)+esc(r.evidence)+'</p>'+
      stats(label('整款 30 天销量',units(r.sold30)),label('整款 7 天毛利',cash(r.gross),r.gross<0?'om-loss':''),
        label('整款 7 天推广',cash(r.spend)),label('整款推广费率',number(r.rateBps)?fmt(r.rateBps/10000,'percent'):'待核'))+
      '<p>平台 30 天销量包含全部规格。毛利未分摊推广和店铺公共费用。</p>'+gaps(r.gaps)+'</div></details>';
  }

  function peerPanel(peer){
    const source=rows(peer.rows);
    const days=[...new Set(source.map(r=>r.day).filter(Boolean))].sort().reverse();
    if(!days.length)return panel('同行同层对标',empty('暂无同层日表','店铺同步后自动读取流量报表。未取得的数据保持待核。'));
    const selected=days.find(d=>source.some(r=>r.day===d&&r.metric==='cfmUvRto'&&number(r.own)&&number(r.mean)))||days[0];
    const options=days.map(d=>'<option value="'+esc(d)+'"'+(d===selected?' selected':'')+'>'+esc(d)+'</option>').join('');
    const header='<select aria-label="选择对标日期" data-om-date>'+options+'</select>';
    const counts=peer.comparableDays?'近 '+units(peer.selectedDays||7,' 天')+'中有 '+units(peer.comparableDays,' 天')+
      '可比，其中 '+units(peer.belowDays,' 天')+'的本店成交转化率低于同层均值。':'近 7 天暂缺可比的成交转化率。';
    const metrics=[['cfmUvRto','成交转化率'],['uv','访客数'],['pv','浏览量']];
    function metric(day,[key,name]){
      const r=source.find(v=>v.day===day&&v.metric===key)||{};
      const labels=['本店','同层均值','同层优秀'];
      const values=[r.own,r.mean,r.excellent];
      const max=Math.max(0,...values.filter(number));
      const bars=values.map((v,i)=>{
        const width=max>0&&number(v)?Math.min(100,Math.max(0,v/max*100)):0;
        return '<div class="om-bar"><span>'+labels[i]+'</span><div><i style="width:'+width+'%"></i></div>'+
          '<b>'+(number(v)?fmt(v,key==='cfmUvRto'?'percent':'n'):'待核')+'</b></div>';
      }).join('');
      return '<div class="om-metric"><b>'+name+'</b>'+bars+
        (r.reason?'<small>本店数值需核实，暂不参与比较。</small>':'')+'</div>';
    }
    return panel('同行同层对标','<p class="om-intro">'+esc(counts)+' 按全店比较，不能推算单品表现。</p>'+
      days.map(d=>'<div class="om-bars" data-om-day="'+esc(d)+'"'+(d===selected?'':' hidden')+'>'+
        metrics.map(m=>metric(d,m)).join('')+'</div>').join('')+
      '<p class="om-quiet">拼多多流量日报 · 最近采集 '+date(peer.checked)+' · 每个指标按当日三组数值单独绘制。</p>',header);
  }

  function match(r){
    const wholesale=r.channel==='wholesale';
    const range=number(r.peerPriceMax)&&number(r.peerPrice)&&r.peerPriceMax!==r.peerPrice;
    const comparable=r.comparable===true&&!wholesale&&!range&&r.level==='sku'&&number(r.price)&&number(r.peerPrice);
    const sold=number(r.peerSales)&&r.salesUnit&&r.period&&!wholesale&&r.level==='sku'?
      r.period+' 规格销量 '+units(r.peerSales,r.salesUnit):'规格销量待核';
    const sales=wholesale&&number(r.goodsSales)?sold+' · 整款已售 '+fmt(r.goodsSales)+(r.salesLower?'+':'')+' 件（周期未披露，不跨规格累加）':sold;
    const ownSold=r.skuDays?'本规格近 '+units(r.skuDays,' 个已核日')+'成交 '+units(r.skuUnits,' 件'):'本规格成交待核';
    const side=(tag,title,spec,price,basis,per,sales,checked)=>
      '<div><span>'+esc(tag)+'</span><b>'+esc(title)+'</b>'+small(spec||'规格未披露')+
      '<strong>'+esc(price)+'</strong>'+small((basis||'价格待核')+(number(per)?' · '+money(per)+'/斤':''))+
      small(sales)+'<small>采集 '+date(checked)+'</small></div>';
    const otherPrice=range?money(r.peerPrice)+' – '+money(r.peerPriceMax):cash(r.peerPrice);
    return '<div class="om-line">'+chip(wholesale?'批发参考 · '+(r.match||'规格待核'):r.match||'规格待核',comparable?'good':'')+
      (comparable?'<b>本店展示价'+(r.price===r.peerPrice?'持平':(r.price>r.peerPrice?'高 ':'低 ')+money(Math.abs(r.price-r.peerPrice)))+'</b>':'')+'</div>'+
      '<div class="om-compare">'+side('本店',r.title,r.spec,cash(r.price),r.priceBasis,r.perJin,ownSold,r.ownChecked)+
      side(r.source||'同行样本',r.peerTitle,r.peerSku,otherPrice,r.peerPriceBasis,range?null:r.peerPerJin,sales,r.checked)+'</div>'+
      '<div class="om-line"><p>'+esc(r.reason)+'</p>'+link(r.url)+'</div>';
  }

  function market(x){
    const items=rows(x.opportunities),m=x.market||{},competition=m.competition||{};
    const candidates=items.filter(r=>r.status==='候选规格'||r.status==='小样测试').length;
    const opportunities=list(items,{
      kind:r=>r.status,search:r=>[r.title,r.goodsId,r.sku,r.spec],render:opportunity,
      all:'全部建议',placeholder:'搜索商品、规格或编号',
      none:['尚无可分析的商品','完成本店商品和订单同步后，再按规格选择测款对象。']});
    const matches=list(rows(m.matches),{
      kind:r=>r.channel==='wholesale'?'批发参考':r.match,search:r=>[r.title,r.peerTitle,r.spec,r.peerSku,r.sku,r.source],
      render:match,all:'全部样本',placeholder:'搜索本店或同行商品',
      none:['暂无匹配的商品','同步后按品类和规格匹配。没有可核实的同规格报价时，不计算价差。']});
    const samples=rows(competition.rows).filter(r=>r.related);
    const detail=samples.length?'<details class="om-samples"><summary>查看 '+samples.length+' 个同类机会商品</summary>'+
      '<p class="om-quiet">采集 '+date(competition.checked)+' · 展示价不等于成交价，热度不代表销量。</p>'+
      samples.map(r=>'<div class="om-line"><p>'+esc(r.title)+'</p><span>'+cash(r.cents)+
        small('热度 '+(r.heat??'待核'))+'</span></div>').join('')+'</details>':'';
    const scope=competition.outsidePeriod||competition.state==='unavailable'?
      note('机会商品未取得本期快照，已有记录仅供历史参考。'):'';
    const coverage=number(x.catalogTotal)&&x.catalogTotal>items.length?'展示 '+items.length+' / '+x.catalogTotal+' 个规格 · ':'';
    const matchCount=number(m.matchTotal)&&m.matchTotal>rows(m.matches).length?
      chip('展示 '+rows(m.matches).length+' / '+m.matchTotal+' 条'):'';
    return '<div class="om-page">'+(items.length>2?jump(['本店选品','同行对标','相近商品']):'')+
      panel('本店选品',gaps(x.gaps)+opportunities+(x.basis?'<p class="om-quiet">'+esc(x.basis)+'</p>':''),
        (items.length?chip(coverage+'候选与小样 '+candidates+' 个规格',candidates?'good':''):''))+
      peerPanel(m.peer||{})+
      panel('相近商品与规格',scope+matches+detail+gaps(m.gaps),matchCount)+'</div>';
  }

  function source(r,i){
    const sku=r.level==='sku'&&r.sku;
    const sales=number(r.goodsSales)?fmt(r.goodsSales)+(r.salesLower?'+':'')+' 件':'待核';
    return '<div class="om-head"><div><b>'+esc(r.title)+'</b>'+small(r.supplier||'供应商待核')+'</div>'+
      chip(sku?'规格批发价':'商品展示价',sku?'good':'')+'</div>'+
      '<p class="om-intro">'+esc(sku||'规格未披露，请先核实对应商品。')+'</p>'+
      '<div class="om-line">'+stats(label('批发展示价',cash(r.price)),label('起订量',units(r.moq,' 件')),label('整款已售',sales))+
      actions(link(r.url)+button('source',i,'带入报价'))+'</div>';
  }

  function offer(r,i,hasComparison){
    const usable=r.eligible===true;
    const archive=state.role==='owner'?'<button type="button" data-op="archive" data-id="'+esc(r.id)+'">归档</button>':'';
    const rank=usable&&hasComparison&&number(r.rank)?' · 同规格第 '+r.rank+' 名':'';
    const summary=[r.supplier,'交期 '+units(r.lead,' 天'),'有效期至 '+(r.valid||'待核')].join(' · ');
    return '<div class="om-head"><div><b>'+esc(r.product)+' · '+esc(r.sku||'规格待核')+'</b>'+small(summary)+'</div>'+
      chip(r.state+rank,usable?'good':r.expired?'loss':'warn')+'</div>'+
      stats(label('采购单价',cash(r.cost)),label('预计采购',units(r.orderQty,' 件')),
        label('含运每件',cash(r.unitCost)),label('本次总支出',cash(r.landed),usable?'om-green':''))+
      '<div class="om-line"><p>起订 '+units(r.moq,' 件')+' · 本次运费 '+cash(r.shipping)+
      ' · 来源 '+esc(r.source||'待核')+'</p>'+actions((usable?button('quote',i,'按此成本制作'):'')+archive)+'</div>'+gaps(r.checks);
  }

  function offerForm(){
    const input=(name,labelText,attrs)=>'<label>'+labelText+'<input name="'+name+'" required '+attrs+'></label>';
    const price='type="number" inputmode="decimal" step="0.01" min="0" max="99999999.99"';
    return '<form id="opOffer" class="om-form">'+
      input('supplier','供应商','maxlength="128"')+input('product','商品名称','maxlength="160"')+
      input('sku','规格','maxlength="160"')+input('cost','每件采购价（元）',price)+
      input('moq','起订量（件）','type="number" inputmode="numeric" min="1" max="1000000"')+
      input('shipping','本次总运费（元）',price)+input('lead','交期（天）','type="number" inputmode="numeric" min="0" max="36500"')+
      input('valid','报价有效期至','type="date"')+input('source','报价来源','maxlength="500"')+
      '<div class="om-form-end"><label><input type="checkbox" name="verified">已核实规格、价格、运费和交付条件</label>'+
      '<button class="primary" type="submit">保存报价</button></div></form>';
  }

  function supply(x){
    const supply=x.supply||{},items=rows(x.offers);
    const qty=edit()?'<form id="opQty" class="om-qty"><label>需求件数<input required type="number" min="1" max="1000000" name="qty" inputmode="numeric" value="'+
      esc(x.qty)+'"></label><button type="submit">重算</button></form>':chip('需求 '+units(x.qty,' 件'));
    const group=r=>JSON.stringify([r.product,r.sku]);
    const counts=new Map();
    for(const r of items)if(r.eligible)counts.set(group(r),(counts.get(group(r))||0)+1);
    const quotes=list(items,{
      kind:r=>r.product+' · '+(r.sku||'规格待核'),search:r=>[r.product,r.sku,r.supplier,r.source,r.state],
      render:(r,i)=>offer(r,i,counts.get(group(r))>1),all:'全部商品与规格',placeholder:'搜索供应商、规格或来源',
      none:['尚无供应商报价',edit()?'可从批发货源带入商品，再核实采购条件。':'本店尚未保存可查看的报价。']});
    const wholesale=list(rows(supply.rows),{
      kind:r=>r.level==='sku'?'规格批发价':'商品展示价',search:r=>[r.title,r.sku,r.supplier],
      render:source,all:'全部价格类型',placeholder:'搜索货源、供应商或规格',
      none:['暂无批发货源','同步后从本店已开放的批发采购入口读取。没有货源时不推算批发价。']});
    const status={unavailable:'本次批发数据暂不可用，保留的快照只供参考。',stale:'批发快照已超过 7 天，请核实最新条件。'}[supply.state];
    const nav=edit()?['报价比较','批发货源','保存报价']:['报价比较','批发货源'];
    return '<div class="om-page">'+(items.length+rows(supply.rows).length>2?jump(nav):'')+
      panel('供应商报价比较','<p class="om-intro">仅在相同商品和规格内比较已核实的有效报价。按起订量和需求量中的较大值采购，按含运总支出排序。</p>'+
        quotes+(rows(x.archived).length?'<details class="om-samples"><summary>已归档报价 '+x.archived.length+' 条</summary>'+
        x.archived.map(r=>'<div class="om-line"><p>'+esc([r.supplier,r.product,r.sku,cash(r.cost),r.valid].join(' · '))+'</p>'+
         (state.role==='owner'?'<button type="button" data-op="restore" data-id="'+esc(r.id)+'">恢复报价</button>':'')+'</div>').join('')+'</details>':''),qty)+
      panel('拼多多批发货源',(status?note(status):'')+'<p class="om-intro">整款已售未标统计周期，不能当作单个规格销量。展示价未核实运费和交期。</p>'+wholesale,
        '<span class="om-quiet">'+(supply.term?esc(supply.term)+' · ':'')+date(supply.checked)+'</span>')+
      (edit()?panel('保存供应商报价',offerForm()):'')+'</div>';
  }

  function bind(){
    document.querySelectorAll('.op-root .om-page').forEach(page=>{
      const panels=page.querySelectorAll(':scope > .panel');
      page.querySelectorAll('[data-om-go]').forEach(btn=>{
        btn.onclick=()=>panels[Number(btn.dataset.omGo)]?.scrollIntoView({block:'start'});
      });
      const day=page.querySelector('[data-om-date]');
      if(day)day.onchange=()=>page.querySelectorAll('[data-om-day]').forEach(el=>{el.hidden=day.value!==el.dataset.omDay});
      page.querySelectorAll('[data-om-list]').forEach(group=>{
        const find=group.querySelector('[data-om-find]'),kind=group.querySelector('[data-om-kind]');
        const more=group.querySelector('[data-om-more]'),items=[...group.querySelectorAll('[data-om-row]')];
        let limit=6;
        function show(){
          const term=find.value.trim().toLowerCase();
          let n=0;
          for(const el of items){
            const matched=(!kind.value||el.dataset.kind===kind.value)&&el.dataset.key.toLowerCase().includes(term);
            el.hidden=!matched||++n>limit;
          }
          group.querySelector('[data-om-count]').textContent=n+' 条';
          group.querySelector('[data-om-none]').hidden=!!n;
          more.hidden=n<=limit;
          more.textContent='再显示 '+Math.max(0,Math.min(n-limit,6))+' 条';
        }
        find.oninput=kind.onchange=()=>{limit=6;show()};
        more.onclick=()=>{limit+=6;show()};
        show();
      });
    });
  }
  window.OpsMarket=Object.freeze({market,supply,bind});
})();
