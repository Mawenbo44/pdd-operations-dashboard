'use strict';
// Single-store monitoring. No browser fetch, inferred competitor sales or persisted shop filters.
(() => {
  const items=v=>Array.isArray(v)?v:[];
  const known=Number.isFinite;
  const text=(v,fallback='—')=>v==null||v===''?fallback:String(v);
  const num=(v,suffix='')=>known(v)?fmt(v)+suffix:'—';
  const pct=v=>known(v)?fmt(v,'percent'):'—';
  const stamp=v=>v?String(v).replace('T',' ').slice(0,16):'时间待核';
  const period=r=>[r.from,r.to].filter(Boolean).join(' 至 ')||'日期待核';
  const sign=(v,format)=>known(v)?(v<0?'−':v>0?'+':'')+format(Math.abs(v)):'—';
  const channels={buyer:'买家端选规格',retail:'零售',wholesale:'批发',opportunity:'机会商品'};
  const grades={S:'规格销量下限',A:'同规格披露',B:'单规格可核',C:'经验证估算',D:'销量未披露或其他线索'};
  const states={ok:'已取得',missing:'未取得',unavailable:'暂不可用',stale:'已过期',disabled:'未启用',limited:'权限受限'};
  const value=(labels,key)=>Object.prototype.hasOwnProperty.call(labels,key)?labels[key]:null;
  const source=t=>value(channels,t.channel)||'其他来源';
  const buyer=t=>t.channel==='buyer';
  const grade=t=>buyer(t)&&t.grade==='D'?'D · 规格销量未披露':
    value(grades,t.grade)?t.grade+' · '+grades[t.grade]:'等级待核';
  const record=(title,main,sub='',tone='')=>`<div class="oi-stat ${tone}"><span>${esc(title)}</span><b>${esc(main)}</b>${sub?'<small>'+esc(sub)+'</small>':''}</div>`;
  const details=(title,content)=>content?`<details class="oi-details"><summary>${esc(title)}</summary>${content}</details>`:'';
  const warnings=list=>items(list).length?'<ul class="oi-notes">'+list.map(s=>'<li>'+esc(s)+'</li>').join('')+'</ul>':'';
  const field=(label,body)=>`<label><span>${esc(label)}</span>${body}</label>`;
  const option=(key,label)=>`<option value="${esc(key)}">${esc(label)}</option>`;
  const button=(key,label)=>`<button type="button" data-oi-action="${key}">${esc(label)}</button>`;
  const inlineNumber=n=>known(n)?n.toLocaleString('zh-CN',{maximumFractionDigits:2}):'—';
  function price(r){
    if(!known(r.price))return known(r.priceMax)?'≤ '+money(r.priceMax):'—';
    if(known(r.priceMax)&&r.priceMax!==r.price)return money(r.price)+' – '+money(r.priceMax);
    return money(r.price);
  }
  function sold(t,r){
    if(!known(r.sales))return '—';
    return (r.salesLower?'≥ ':'')+num(r.sales,t.salesUnit?' '+t.salesUnit:'');
  }
  function salesBasis(t){
    if(t.channel==='wholesale')return '整款已售 · 周期未披露';
    return [t.level==='sku'?'规格':'整款',t.period||'周期未披露'].join(' · ');
  }
  function external(t){
    const url=t.url;
    if(typeof url!=='string'||/\s/.test(url))return '';
    const retail=buyer(t)&&/^https:\/\/mobile\.yangkeduo\.com\/goods\.html\?goods_id=[1-9][0-9]{0,19}$/.test(url);
    const wholesale=t.channel==='wholesale'&&/^https:\/\/pifa\.pinduoduo\.com\/goods\/detail\/\?gid=[1-9][0-9]{0,19}$/.test(url);
    if(!retail&&!wholesale)return '';
    return `<a target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer" href="${esc(url)}">${retail?'查看买家端商品':'查看批发来源'} ↗</a>`;
  }
  function sources(d){
    const data=items(d.sources);
    const rows=data.map(r=>`<div class="oi-source"><div><b>${esc(r.name)}</b>
      <small>${esc(stamp(r.checked))}${known(r.count)?' · '+num(r.count,' 条'):''}</small></div>
      ${chip(value(states,r.state)||'状态待核',r.state==='ok'?'good':'warn')}
      ${r.message?'<p>'+esc(r.message)+'</p>':''}</div>`).join('');
    const pending=data.filter(r=>r.state!=='ok');
    const hint=pending.slice(0,2).map(r=>r.name+' '+(value(states,r.state)||'待核')).join(' · ');
    return details('数据来源与覆盖情况'+(hint?' · '+hint+(pending.length>2?' 等':''):''),rows+warnings(d.gaps));
  }
  function overview(d){
    const s=d.summary||{};
    const links=`<div class="oi-links">${button('alerts','查看提醒')}${button('validation','查看销量验证')}</div>`;
    return panel('竞品监控',`<div class="oi-stats">
      ${record('追踪对象',num(s.tracks),(known(s.buyer)?'买家端 '+num(s.buyer)+' · ':'')+'零售 '+num(s.retail)+' · 批发 '+num(s.wholesale)+' · 机会商品 '+num(s.opportunity))}
      ${record('明确规格价',num(s.skuPrices),num(s.comparable,' 个可比展示价'))}
      ${record('已核规格销量',num(s.dated,' 条'),'有统计期的规格记录')}
      ${record('异常提醒',num(s.alerts,' 条'),'截至 '+text(d.asOf),s.alerts>0?'oi-amber':'')}
    </div>${sources(d)}`,links);
  }

  function dayPoints(t){
    const days=new Map();
    for(const r of items(t.points)){
      if(!r||!/^\d{4}-\d{2}-\d{2}$/.test(r.day)||!known(Date.parse(r.day)))continue;
      // A pair of same-day samples cannot establish a trend. Keep one daily point.
      days.set(r.day,r);
    }
    return [...days.values()].sort((a,b)=>a.day.localeCompare(b.day));
  }
  function graphSeries(t,metric){
    const rows=dayPoints(t);
    return rows.map(r=>{
      let v=r[metric];
      if((metric==='sales'||metric==='delta')&&r.salesLower)v=null;
      if(metric==='price'&&known(r.priceMax)&&r.priceMax!==v)v=null;
      return {day:r.day,time:Date.parse(r.day),v:known(v)?v:null,
        shown:metric==='price'?price(r):metric==='sales'?sold(t,r):sign(v,n=>num(n,t.salesUnit?' '+t.salesUnit:''))};
    });
  }
  function graph(t,metric){
    const points=graphSeries(t,metric);
    const valid=points.filter(p=>known(p.v));
    const name={price:'价格',sales:'来源显示量',delta:'已核日增量'}[metric];
    const explanation=metric==='sales'?'下限记录只列在明细中。':metric==='delta'?'仅显示连续、同口径的精确累计数之差。':'区间价仅供查阅。';
    if(valid.length<2){
      const first=valid[0];
      const headline=first?first.day+' · '+first.shown:'暂无可绘制的'+name;
      const note=first?'只有一个有效采集日，暂不判断趋势。':explanation;
      return `<div class="oi-nochart"><b>${esc(headline)}</b><span>${esc(note)}</span></div>`;
    }
    const start=points[0].time,end=points.at(-1).time;
    const values=valid.map(p=>p.v);
    let low=Math.min(...values),high=Math.max(...values);
    if(metric==='delta'){low=Math.min(0,low);high=Math.max(0,high)}
    if(low===high){
      const pad=Math.max(1,Math.round(Math.abs(low)*.05));
      low=Math.max(0,low-pad);high+=pad;
    }
    const heading=metric==='price'?money:inlineNumber;
    const left=p=>end===start?50:(p.time-start)/(end-start)*100;
    const top=v=>100-(v-low)/(high-low)*100;
    const x=p=>left(p)*10,y=p=>top(p.v)*2;
    // Never join across a missing day, a cumulative lower bound or an unknown amount.
    let previous=null,segments='',dots='',area='';
    for(const p of valid){
      if(previous&&p.time-previous.time===86400000){
        segments+=`<line x1="${x(previous)}" y1="${y(previous)}" x2="${x(p)}" y2="${y(p)}"/>`;
        // Shade only measured intervals. A signed delta has no bottom baseline.
        if(metric!=='delta')area+=`M${x(previous)} 200V${y(previous)}L${x(p)} ${y(p)}V200Z`;
      }
      dots+=`<line class="oi-dot" x1="${x(p)}" y1="${y(p)}" x2="${x(p)}" y2="${y(p)}"/>`;
      previous=p;
    }
    const current=valid.at(-1);
    const fill=area?`<defs><linearGradient id="oiPlotWash" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="0" y2="200">
      <stop stop-color="#12b6a7" stop-opacity=".3"/><stop offset="1" stop-color="#12b6a7" stop-opacity=".015"/>
      </linearGradient></defs><path d="${area}" fill="url(#oiPlotWash)"/>`:'';
    const labels=[high,(high+low)/2,low].map((v,i)=>i===1&&high-low<2?'':
      `<span style="top:${50*i}%">${esc(heading(v))}</span>`).join('');
    return `<div class="oi-graph"><output aria-live="polite">${esc(current.day+'  '+current.shown)}</output>
      <div class="oi-plot"><div class="oi-labels">${labels}</div>
      <div class="oi-drawing" tabindex="0" role="slider" aria-label="${esc(name)}采集点" aria-valuemin="1" aria-valuemax="${valid.length}" aria-valuenow="${valid.length}" aria-valuetext="${esc(current.day+' '+current.shown)}">
        <svg viewBox="0 0 1000 200" preserveAspectRatio="none" aria-hidden="true">${fill}${segments}${dots}</svg>
        <i class="oi-guide" aria-hidden="true" style="left:${left(current)}%"></i>
        <i class="oi-focus" style="left:${left(current)}%;top:${top(current.v)}%"></i>
        <div class="oi-axis"><span>${esc(points[0].day.slice(5))}</span><span>${esc(points.at(-1).day.slice(5))}</span></div>
      </div></div><small>${valid.length} 个采集日 · ${esc(explanation)}缺日不连线。</small></div>`;
  }
  function daily(t){
    const observations=dayPoints(t).reverse();
    if(!observations.length)return '';
    if(buyer(t)){
      if(observations.length===1)return '';
      const entries=observations.map(r=>{
        // Do not attach today's terms or quantity to an older observation.
        const current=t.checked?.slice(0,10)===r.day;
        const raw=r.salesText||(current?t.salesText:null);
        const terms=r.conditions||(current?t.conditions:null);
        return `<tr><td>${esc(r.day)}</td><td>${esc(price(r))}</td><td>${esc(text(terms))}</td><td>${esc(text(raw))}</td></tr>`;
      }).join('');
      return details('核验记录 · '+observations.length+' 天',table(['日期',t.priceBasis||'单件拼单价','优惠条件','页面原文'],entries));
    }
    const rows=observations.map(r=>`<tr><td>${esc(r.day)}</td><td>${esc(price(r))}</td>
      <td>${esc(sold(t,r))}</td><td>${r.salesLower?'—':esc(sign(r.delta,fmt))}</td><td>${esc(text(r.heat))}</td></tr>`).join('');
    return details('每日记录 · '+observations.length+' 天',table(['日期','展示价','来源显示量','已核日增量','热度'],rows));
  }
  function sameItem(t){
    if(!t.ownTitle&&!t.reason&&!t.match)return '';
    const canCompare=t.comparable===true&&t.channel==='retail'&&known(t.price)&&known(t.ownPrice)&&
      (!known(t.priceMax)||t.priceMax===t.price);
    const gap=canCompare?'本店减同行 '+sign(t.ownPrice-t.price,money):'不计算零售价差';
    const own=t.ownTitle?`<p>本店 · ${esc(t.ownTitle)} ${esc(t.ownSpec)} · ${money(t.ownPrice)}</p>`:'';
    const weight=canCompare&&known(t.ownPerJin)&&known(t.perJin)?
      `<p>每斤展示价 · 本店 ${money(t.ownPerJin)} · 同行 ${money(t.perJin)}</p>`:'';
    return `<div class="oi-match"><div class="oi-line"><b>${esc(text(t.match,'同品核对'))}</b>${chip(gap,canCompare?'good':'')}</div>
      ${own}${weight}${t.reason?'<small>'+esc(t.reason)+'</small>':''}</div>`;
  }
  function buyerFacts(t){
    // The lower bound applies only to this selected SKU in the disclosed unit.
    // Never infer a unit count, time interval or daily delta from a buyer reading.
    const bounded=t.grade==='S'&&known(t.sales)&&t.salesUnit;
    const shown=bounded?'≥ '+num(t.sales,' '+t.salesUnit):t.grade==='S'&&t.salesText?'见原文':'未披露';
    const raw=t.salesText?`<div><span>${t.grade==='S'?'销量原文':'页面原文'}</span><b>${esc(t.salesText)}</b></div>`:'';
    const unit=known(t.perJin)?'每斤 '+money(t.perJin):'所选规格标价';
    return `<div class="oi-latest oi-buyer-facts">
      ${record(t.priceBasis||'单件拼单价',money(t.price),unit)}
      ${record('搜索展示价',money(t.listPrice),known(t.listPrice)?'可能对应其他规格':'搜索页未披露')}
      ${record(t.grade==='S'?'规格销量下限':'规格销量',shown,t.grade==='S'?(t.period||'统计期未披露'):'不按整款销量分摊')}
      </div>
      <div class="oi-buyer-proof">
        <div><span>优惠条件</span><b>${esc(text(t.conditions,'本次未显示'))}</b></div>
        ${raw}
        <small>单个账号单次核验。优惠仅适用于符合条件的订单，单件拼单标价不代表实际结算金额。</small>
      </div>`;
  }
  function track(t,metric){
    if(!t)return empty('没有匹配的对象','换个关键词或放宽筛选条件。');
    const range=known(t.priceMax)&&t.priceMax!==t.price;
    const change=numberedChange(t,range);
    const tabs=[['price','价格'],['sales','来源显示量'],['delta','已核日增量']].map(([k,label])=>
      `<button type="button" data-oi-metric="${k}" aria-pressed="${metric===k}">${label}</button>`).join('');
    const metrics=buyer(t)?buyerFacts(t):`<div class="oi-latest">
      ${record(t.channel==='wholesale'?'批发展示价':'展示价',price(t),change)}
      ${record(t.grade==='C'?'估算量':'来源显示量',sold(t,t),salesBasis(t))}
      ${record('已核日增量',t.salesLower?'—':sign(t.delta,n=>num(n,t.salesUnit?' '+t.salesUnit:'')),t.heat!=null?'热度 '+t.heat:'相邻两个采集日')}
      </div>`;
    const trend=buyer(t)?(dayPoints(t).length>1?'<b>规格拼单价走势</b>'+graph(t,'price'):''):
      `<div class="oi-segment" role="group" aria-label="趋势指标">${tabs}</div>${graph(t,metric)}`;
    return `<div class="oi-line">${chip(grade(t),['A','B'].includes(t.grade)?'good':t.grade==='S'?'warn':'')}<small>${esc(stamp(t.checked))}</small></div>
      <h3>${esc(t.title)}</h3><p class="oi-sub">${esc([t.sku||(buyer(t)?'规格待核':'整款商品'),t.source||source(t)].join(' · '))} ${external(t)}</p>
      ${metrics}${trend}${daily(t)}${sameItem(t)}
      ${t.action?'<p class="oi-advice">'+esc(t.action)+'</p>':''}${t.basis?'<small>'+esc(t.basis)+'</small>':''}`;
  }
  function numberedChange(t,range){
    return !range&&known(t.change)?'较上次 '+sign(t.change,money):'变化待核';
  }
  function table(head,body){
    return `<div class="oi-table" tabindex="0"><table><thead><tr>${head.map(h=>'<th>'+esc(h)+'</th>').join('')}</tr></thead><tbody>${body}</tbody></table></div>`;
  }
  function choices(d,indexes,active){
    return indexes.map(i=>{
      const t=d.tracks[i];
      return `<button type="button" class="oi-choice" data-oi-track="${i}" aria-pressed="${active===i}">
        <span>${esc(t.title)}</span><small>${esc(t.sku||(buyer(t)?'规格待核':'整款商品'))}</small>
        <div><b>${esc(buyer(t)?money(t.price):price(t))}</b><small>${esc(source(t))} · ${esc(text(t.grade))}</small></div>
        </button>`;
    }).join('')||'<p class="oi-sub">未找到匹配的商品</p>';
  }
  function trackOrder(tracks){
    const priority=t=>!buyer(t)?4:(t.current===false?2:0)+(t.grade==='S'?0:1);
    return tracks.map((_,i)=>i).sort((a,b)=>priority(tracks[a])-priority(tracks[b]));
  }
  function firstTrack(d,indexes){
    return indexes.find(i=>buyer(d.tracks[i]))
      ??indexes.find(i=>dayPoints(d.tracks[i]).filter(p=>known(p.price)||known(p.sales)&&!p.salesLower).length>1)
      ??indexes.find(i=>d.tracks[i].comparable)??indexes[0];
  }
  function watch(d){
    const tracks=items(d.tracks);
    if(!tracks.length)return panel('同品追踪',empty('暂无可追踪的商品','店铺同步取得商品和货源快照后，价格与销量记录会出现在这里。'));
    const indexes=trackOrder(tracks),active=firstTrack(d,indexes);
    const select=Object.entries(channels).map(([key,name])=>option(key,name)).join('');
    const filters=Object.entries(grades).map(([key,name])=>option(key,key+' · '+name)).join('');
    const toolbar=`<div class="oi-controls">
      ${field('关键词','<input type="search" data-oi-search placeholder="商品、规格或来源">')}
      ${field('渠道','<select data-oi-channel>'+option('','全部渠道')+select+'</select>')}
      ${field('关注范围','<select data-oi-scope>'+option('','全部记录')+option('alert','有提醒')+option('comparable','可比零售价')+
        option('history','多日追踪')+filters+'</select>')}
      <small data-oi-count aria-live="polite">${num(tracks.length,' 个对象')}</small>
    </div>`;
    return panel('同品追踪',toolbar+`<div class="oi-watch"><div class="oi-choices" role="group" aria-label="选择监控商品">
      ${choices(d,indexes,active)}</div><div class="oi-track" data-oi-selected="${active}">${track(tracks[active],'price')}</div></div>`);
  }
  function alerts(d){
    const entries=items(d.alerts).map(a=>{
      const index=items(d.tracks).findIndex(t=>t.key&&t.key===a.key);
      const choose=index>=0?`<button type="button" data-oi-locate="${index}">查看趋势</button>`:'';
      return `<div class="oi-event"><div>${chip(a.kind||'提醒','warn')}<b>${esc(a.title)} ${esc(a.sku)}</b></div>
        <p>${esc(a.message)}</p><div class="oi-line"><span>${esc(a.action)}</span>${choose}</div></div>`;
    }).join('');
    const advice=items(d.advice).map(a=>`<div class="oi-event"><b>${esc(a.title)}</b>
      <p>${esc(a.message)}</p><span>${esc(a.action)}</span></div>`).join('');
    const none=items(d.tracks).length?'当前追踪对象暂无已确认的异常。':'暂无监控记录。';
    return `<div class="oi-events" data-oi-alerts>${panel('异常提醒',entries||'<p class="oi-sub">'+none+'</p>')}
      ${advice?panel('下一步',advice):''}</div>`;
  }
  function coverage(c){
    if(!c||!known(c.days))return '';
    const body=`<div class="oi-coverage">
      ${record('已核成交',num(c.units,' 件'),num(c.goodsCount,' 款')+' · '+num(c.skuCount,' 个规格'))}
      ${record('留出检验',num(c.heldUnits,' 件'),num(c.heldDays,' 天'))}
      ${record('纳入历史评分',num(c.scoredUnits,' 件'),'仅计可复核样本')}
      ${record('单规格另计',num(c.singleUnits,' 件'),'训练期无销量另计 '+num(c.coldUnits,' 件'))}
    </div>`;
    const ranges=items(c.ranges).map(r=>`<tr><td>${esc(period(r))}</td><td>${num(r.days)}</td><td>${num(r.units)}</td></tr>`).join('');
    const dates=c.first&&c.last?' · '+c.first+' 至 '+c.last:'';
    return details('本店成交样本 · '+num(c.days,' 个已核日')+dates,body+(ranges?table(['连续区间','已核天数','成交件数'],ranges):''));
  }
  function windowTable(rows,groups=false){
    const content=rows.map(w=>`<tr>
      <td>${groups?num(w.trainDays,' 天'):esc(period(w))}${w.trainFrom&&w.trainTo?'<small>训练 '+esc(w.trainFrom)+' 至 '+esc(w.trainTo)+'</small>':''}</td>
      <td>${num(w.skuCount)}</td><td>${num(w.units)}</td><td>${pct(w.wape)}</td><td>${pct(w.baselineWape)}</td>
      <td>${inlineNumber(w.mae)}</td><td>${inlineNumber(w.baselineMae)}</td></tr>`).join('');
    return content?table([groups?'训练期':'验证期','规格 × 窗口','真实件数','加权误差','基线误差','平均误差（件）','基线平均误差（件）'],content):'';
  }
  function validationRows(data,review){
    if(!data.length)return '<p class="oi-sub">没有符合筛选条件的样本。</p>';
    const max=Math.max(0,...data.flatMap(r=>[r.actual,r.allocated,r.baseline].filter(known)));
    const bars=(values)=>values.map(([label,v])=>{
      const width=max>0&&known(v)?Math.max(0,100*v/max):0;
      return `<div class="oi-bar"><span>${label}</span><div><i style="width:${width}%"></i></div><b>${inlineNumber(v)}</b></div>`;
    }).join('');
    return data.map(r=>{
      const error=known(r.actual)&&known(r.allocated)?r.allocated-r.actual:null;
      const heading=r.title||r.goodsId||'商品待核';
      const attrs=[r.spec||'规格待核',r.sku?'SKU '+r.sku:''].filter(Boolean).join(' · ');
      const detail=review?'对应评价 '+num(r.reviewCount,' 条'):'训练期成交 '+num(r.trainUnits,' 件');
      const absolute=known(r.absoluteError)?r.absoluteError:known(error)?Math.abs(error):null;
      return `<details class="oi-sample"><summary>
        <span class="oi-item"><b>${esc(heading)}</b><small>${esc(attrs)}</small><small>${esc(period(r))}</small></span>
        <span class="oi-comparison">${bars([['真实',r.actual],['估计',r.allocated],['基线',r.baseline]])}</span>
        <span class="oi-diff"><small>估计减真实</small><b>${sign(error,inlineNumber)} 件</b></span>
        </summary><div class="oi-sample-detail">${esc(detail)} · 商品编号 ${esc(text(r.goodsId))}
        ${r.newSku?(review?' · 该规格未获评':' · 训练期未见'):''}${known(r.productUnits)?' · 当期整款成交 '+num(r.productUnits,' 件'):''} · 绝对误差 ${inlineNumber(absolute)} 件</div></details>`;
    }).join('');
  }
  function validation(d,mode){
    const review=mode==='reviews';
    const v=d.validation?.[mode]||{},rows=items(v.rows);
    const metric=review?'按同期评价构成分配':'按历史成交份额分配';
    const method=v.method||metric;
    const baseline=review?'基线将整款实际总件数均分给有有效评价的规格，其他规格分配为零。':
      '基线将整款实际总件数均分给训练期有成交的规格，训练期未售的规格分配为零。';
    const note=review?'同期评价单独评分。':'';
    const reviews=review&&['ok','partial'].includes(v.state)?`<div class="oi-review"><b>评价来源 · ${esc(v.state==='partial'?'部分取得':value(states,v.state)||'待核')}</b>
      <span>采集 ${num(v.seen,' 条')} · 匹配到订单 ${num(v.matched,' 条')} · 匹配率 ${pct(v.matchedRatio)} · 计入评分 ${num(v.reviewCount,' 条')}</span>
      ${known(v.reviewCoverage)?'<span>评分范围内有 '+num(v.eligibleOrders,' 笔订单')+'，有效评价覆盖率 '+pct(v.reviewCoverage)+'。</span>':''}
      ${v.uncoveredReviewUnits>0?'<small>未获评规格实际成交 '+num(v.uncoveredReviewUnits,' 件')+'，按分配量 0 件计入误差。</small>':''}
      <small>${v.start&&v.end?'来源区间 '+esc(v.start)+' 至 '+esc(v.end)+' · ':''}${esc(stamp(v.checked))} · 按订单成交日期核对件数</small></div>`:'';
    const header=`<div class="oi-line"><b>${esc(method)}</b>${chip(v.status||'暂无样本',v.status==='可复盘'?'good':'warn')}</div>
      <p class="oi-sub">${note} 结果只适用于本店已核样本，不能推算竞品销量或未来需求。</p>${reviews}`;
    const limits=warnings([v.uncertainty].filter(Boolean))+
      (items(v.gaps).length>2?details('样本限制 · '+items(v.gaps).length+' 项',warnings(v.gaps)):warnings(v.gaps));
    if(!rows.length&&!known(v.wape))return header+limits+empty(review?'暂无可核评价':'暂无可评分的历史窗口',
      review?'需要同一商品、同一时段的规格评价和真实成交。':'取得连续、已核的多规格成交明细后再做验证。');
    const stats=`<div class="oi-stats">
      ${record('真实成交',num(v.units,' 件'),num(v.goodsCount,' 款商品')+' · '+num(v.productWindows,' 个商品窗口'))}
      ${record('规格 × 验证窗口',num(v.skuCount),review?'有效评价 '+num(v.reviewCount,' 条'):'同一规格可跨多个窗口')}
      ${record('加权百分比误差 WAPE',pct(v.wape),'均分基线 '+pct(v.baselineWape))}
      ${record('平均绝对误差 MAE',inlineNumber(v.mae)+' 件','均分基线 '+inlineNumber(v.baselineMae)+' 件')}
    </div>`;
    const info=details('计算口径与均分基线',`<p>${baseline}</p>
      <p>绝对误差合计 ${inlineNumber(v.absoluteError)} 件，基线为 ${inlineNumber(v.baselineAbsoluteError)} 件。
      用绝对误差合计除以真实总件数得到 WAPE，除以规格与窗口的有效组合数得到 MAE。两项越低，偏差越小。</p>`);
    const groups=details('按训练期长度核对',windowTable(items(v.groups),true));
    const windows=details('逐期误差',windowTable(items(v.windows)));
    const choices=[...new Set(rows.map(period))].map(s=>option(s,s)).join('');
    const tools=rows.length?`<div class="oi-controls">
      ${field('样本检索','<input type="search" data-oi-sample placeholder="商品名、规格或编号">')}
      ${field('验证期','<select data-oi-period>'+option('','全部验证期')+choices+'</select>')}
      <small data-oi-sample-count></small></div>
      <p class="oi-sub">单位为件，按绝对误差从高到低展示${v.skuCount>rows.length?'前 '+rows.length+' 条':''}。筛选只改变下方明细。</p>
      <div class="oi-samples">${validationRows(rows.slice(0,5),review)}</div>
      <button type="button" data-oi-more ${rows.length<=5?'hidden':''}>查看更多样本</button>`:'';
    return header+stats+limits+info+groups+windows+tools;
  }
  function validationPanel(d){
    const tabs=`<div class="oi-segment" role="group" aria-label="选择验证方法">
      <button type="button" data-oi-mode="history" aria-pressed="true">历史份额盲测</button>
      <button type="button" data-oi-mode="reviews" aria-pressed="false">评价构成对照</button></div>`;
    return `<div data-oi-validation>${panel('本店规格销量验证',warnings(d.validation?.gaps)+coverage(d.validation?.coverage)+
      '<div class="oi-validation">'+validation(d,'history')+'</div>',tabs)}</div>`;
  }
  function show(x){
    const d=x?.intelligence;
    if(!d)return empty('竞品情报暂不可用','请确认本店的最新同步状态。');
    return `<div class="oi-page" data-oi-shop="${esc(x.shop)}">${overview(d)}${watch(d)}${alerts(d)}${validationPanel(d)}</div>`;
  }
  function bindGraph(parent,t,metric){
    const plot=parent.querySelector('.oi-drawing');
    if(!plot)return;
    const all=graphSeries(t,metric),points=all.filter(p=>known(p.v));
    const start=all[0].time,end=all.at(-1).time;
    const dots=plot.querySelectorAll('.oi-dot'),marker=plot.querySelector('.oi-focus');
    const guide=plot.querySelector('.oi-guide');
    let index=points.length-1;
    function select(i){
      if(i<0||i>=points.length||i===index)return;
      index=i;
      const p=points[i],label=p.day+'  '+p.shown;
      parent.querySelector('output').textContent=label;
      marker.style.left=Number(dots[i].getAttribute('x1'))/10+'%';
      guide.style.left=marker.style.left;
      marker.style.top=Number(dots[i].getAttribute('y1'))/2+'%';
      plot.setAttribute('aria-valuenow',String(i+1));
      plot.setAttribute('aria-valuetext',label);
    }
    function pointer(e){
      const rect=plot.getBoundingClientRect();
      if(!rect.width)return;
      const pick=start+(end-start)*(e.clientX-rect.left)/rect.width;
      const dist=i=>Math.abs(points[i].time-pick);
      select(points.reduce((best,_,i)=>dist(i)<dist(best)?i:best,0));
    }
    plot.onpointerdown=pointer;
    plot.onpointermove=pointer;
    plot.onkeydown=e=>{
      const key={ArrowRight:index+1,ArrowUp:index+1,ArrowLeft:index-1,ArrowDown:index-1,Home:0,End:points.length-1};
      if(Object.hasOwn(key,e.key)){e.preventDefault();select(key[e.key])}
    };
  }
  function bindWatch(root,d){
    const chosen=root.querySelector('.oi-track');
    if(!chosen)return;
    const data=items(d.tracks),flags=new Set(items(d.alerts).map(a=>a.key).filter(Boolean));
    const list=root.querySelector('.oi-choices'),term=root.querySelector('[data-oi-search]');
    const channel=root.querySelector('[data-oi-channel]'),scope=root.querySelector('[data-oi-scope]');
    let active=Number(chosen.dataset.oiSelected),metric='price';
    function display(){
      const t=data[active];
      chosen.innerHTML=track(t,metric);
      chosen.dataset.oiSelected=t?String(active):'';
      if(t)bindGraph(chosen,t,buyer(t)?'price':metric);
    }
    function matches(t){
      if(channel.value&&channel.value!==t.channel)return false;
      if(scope.value==='alert'){if(!flags.has(t.key))return false}
      else if(scope.value==='comparable'){if(t.comparable!==true||t.channel!=='retail')return false}
      else if(scope.value==='history'){if(dayPoints(t).length<2)return false}
      else if(scope.value&&scope.value!==t.grade)return false;
      return [t.title,t.sku,t.source,t.ownTitle,t.ownSpec,t.conditions,t.salesText].join(' ').toLowerCase().includes(term.value.trim().toLowerCase());
    }
    function filter(){
      const indexes=trackOrder(data).filter(i=>matches(data[i]));
      if(!indexes.includes(active))active=firstTrack(d,indexes);
      list.innerHTML=choices(d,indexes,active);
      root.querySelector('[data-oi-count]').textContent=indexes.length+' / '+data.length+' 个对象';
      display();
    }
    term.oninput=channel.onchange=scope.onchange=filter;
    list.onclick=e=>{
      const trigger=e.target.closest('[data-oi-track]');
      if(!trigger)return;
      active=Number(trigger.dataset.oiTrack);
      list.querySelectorAll('[data-oi-track]').forEach(btn=>btn.setAttribute('aria-pressed',String(btn===trigger)));
      display();
    };
    chosen.onclick=e=>{
      const btn=e.target.closest('[data-oi-metric]');
      if(!btn||metric===btn.dataset.oiMetric)return;
      metric=btn.dataset.oiMetric;
      display();
      chosen.querySelector('[aria-pressed=true]')?.focus({preventScroll:true});
    };
    for(const btn of root.querySelectorAll('[data-oi-locate]')){
      btn.onclick=()=>{
        active=Number(btn.dataset.oiLocate);
        term.value=channel.value=scope.value='';
        metric='price';
        filter();
        const target=list.querySelector('[aria-pressed=true]');
        target?.scrollIntoView({block:'nearest',inline:'nearest'});
        target?.focus({preventScroll:true});
        root.querySelector('.oi-watch').scrollIntoView({block:'start'});
      };
    }
    bindGraph(chosen,data[active],metric);
  }
  function bindValidation(root,d){
    const container=root.querySelector('.oi-validation');
    const tabs=root.querySelectorAll('[data-oi-mode]');
    function bindRows(mode){
      const term=container.querySelector('[data-oi-sample]');
      if(!term)return;
      const periodSelect=container.querySelector('[data-oi-period]'),more=container.querySelector('[data-oi-more]');
      let limit=5;
      function update(){
        const key=term.value.trim().toLowerCase();
        const results=items(d.validation?.[mode]?.rows).filter(r=>
          (!periodSelect.value||period(r)===periodSelect.value)&&
          [r.goodsId,r.title,r.sku,r.spec].join(' ').toLowerCase().includes(key));
        container.querySelector('[data-oi-sample-count]').textContent=results.length+' 条';
        container.querySelector('.oi-samples').innerHTML=validationRows(results.slice(0,limit),mode==='reviews');
        more.hidden=results.length<=limit;
      }
      term.oninput=periodSelect.onchange=()=>{limit=5;update()};
      more.onclick=()=>{limit+=5;update()};
      update();
    }
    tabs.forEach(btn=>btn.onclick=()=>{
      tabs.forEach(t=>t.setAttribute('aria-pressed',String(t===btn)));
      const mode=btn.dataset.oiMode;
      container.innerHTML=validation(d,mode);
      bindRows(mode);
    });
    bindRows('history');
  }
  function bind(x){
    const d=x?.intelligence;
    if(!d)return;
    for(const root of document.querySelectorAll('.op-root .oi-page')){
      if(root.dataset.oiShop!==String(x.shop??''))continue;
      bindWatch(root,d);
      bindValidation(root,d);
      for(const btn of root.querySelectorAll('[data-oi-action]')){
        const target=btn.dataset.oiAction==='alerts'?'[data-oi-alerts]':'[data-oi-validation]';
        btn.onclick=()=>root.querySelector(target)?.scrollIntoView({block:'start'});
      }
    }
  }
  window.OpsIntel=Object.freeze({show,bind});
})();
