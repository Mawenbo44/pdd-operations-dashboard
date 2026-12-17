'use strict';

// The traces on the globe are illustration coordinates only. Never infer customer
// locations or transaction counts from this layer. All numbers come from the desk.
window.OrbitScene = (() => {
  // Quadratic arcs projected onto the prerendered 1440 × 900 background.
  const routes = [
  [1115,416,1069.8,351.1,1043.6,504.2],
  [1115,416,1143.5,369.3,1166.1,470.7],
  [1166.1,470.7,1146.6,451.6,1121.7,548.5],
  [1166.1,470.7,1242.2,328,1273.8,405.4],
  [1115,416,1142.8,297.5,1163.9,361],
  [1163.9,361,1138.8,233.5,1107.8,310],
  [1043.6,504.2,965.2,356.7,943.2,423.2],
  [1121.7,548.5,1078.2,470.3,1043.6,504.2],
  [1073.5,468.3,1090.4,373.1,1115,416],
  [1166.1,470.7,1143.5,423.3,1116.3,487.8],
  [1166.1,470.7,1101.7,395.4,1043.6,504.2],
  [1121.7,548.5,1075.9,491.6,1039.8,550.8],
  [1121.7,548.5,1163.1,492.1,1191.9,609.6],
  [1121.7,548.5,1095.4,532.6,1079.2,748.7],
  [1121.7,548.5,1153.3,491.4,1179.7,518.3],
  [1163.9,361,1173.4,321.8,1166.1,470.7],
  [1115,416,1071.7,294.7,1044.1,355.5],
  [1116.3,487.8,1118.7,454.2,1121.7,548.5],
  [1043.6,504.2,1031.4,464.5,1039.8,550.8],
  [1166.1,470.7,1119.4,350.5,1073.5,468.3],
  [1115,416,1000.2,267.6,943.2,423.2],
  [1166.1,470.7,1184.4,378,1188,415.3],
  [943.2,423.2,863.2,334.8,860.8,418.4],
  [1073.5,468.3,1047.9,407.6,1037.9,462.9],
  [1039.8,550.8,1028.2,540.9,1036.1,645],
  [1273.8,405.4,1312.5,196.7,1257.7,304.1],
  [1273.8,405.4,1390,265.7,1393.1,385.9],
  [1036.1,645,935.1,520.1,897.6,595.2],
  [870.3,548.6,905.8,405.7,1039.8,550.8],
  [1039.8,550.8,902.4,476.7,848.8,632.7],
  [943.2,423.2,764.9,238.7,786.8,434.3],
  [943.2,423.2,880.3,223.7,922.8,296.1],
  [1163.9,361,1240.1,172.5,1257.7,304.1],
  [1107.8,310,1198.8,179.1,1257.7,304.1],
  [1107.8,310,1108.1,205,1115,416],
  [1044.1,355.5,1101.3,283.2,1163.9,361],
  [1393.1,385.9,1343,353.8,1191.9,609.6],
  [1043.6,504.2,1064.3,287.1,1115,416],
  [1115,416,1223.3,217.7,1273.8,405.4],
  [1166.1,470.7,1024.7,228.9,943.2,423.2],
  [897.6,595.2,849.4,337.2,943.2,423.2],
  [1273.8,405.4,1254.6,412.5,1191.9,609.6],
  [1116.3,487.8,1157.2,370.6,1188,415.3],
  [1039.8,550.8,1106.7,405.5,1179.7,518.3],
  [1043.6,504.2,1097,248.6,1163.9,361],
  [1273.8,405.4,1220.1,151.7,1107.8,310],
  [1121.7,548.5,1225.1,301.9,1273.8,405.4],
  [1166.1,470.7,1094.8,406.8,1036.1,645],
  [1115,416,923.6,221.3,870.3,548.6],
  [1115,416,911.6,139.2,860.8,418.4],
  [1044.1,355.5,911.4,71.8,922.8,296.1],
  [1188,415.3,1341.9,252.6,1393.1,385.9],
  [1115,416,1220.3,105,1257.7,304.1],
  [870.3,548.6,738.9,342.4,786.8,434.3]
  ];
  let frame = 0;
  let visible = false;
  let observer;
  let canvas;
  let clock = 0;
  let last = 0;
  let first = true;
  const colors = ['#ffc474', '#6bffdc', '#9fcaff', '#70ffee'];

  function spot(g, x, y, radius, color) {
    g.beginPath();
    g.arc(x, y, radius, 0, 2 * Math.PI);
    g.fillStyle = color;
    g.fill();
  }

  function position([a,b,c,d,x,y], t) {
    const u = 1 - t;
    return [a*u*u + 2*c*u*t + x*t*t, b*u*u + 2*d*u*t + y*t*t];
  }

  function draw(now) {
    frame = 0;
    if (!canvas?.isConnected || !visible || document.hidden || document.documentElement.classList.contains('still')) return;
    frame = requestAnimationFrame(draw);
    if (now - last < 32) return;
    clock += Math.min(64, now - last);
    last = now;
    const g = canvas.getContext('2d');
    if (!g) return stop();
    g.clearRect(0, 0, canvas.width, canvas.height);
    g.globalCompositeOperation = 'lighter';
    routes.forEach((route, i) => {
      const color = colors[i % 4];
      const t = (clock * (.00014 + (i%9)*.000022) + i * .618) % 1;
      const [x,y] = position(route, t);
      if (x > 1460) return;
      const [u,v] = position(route, Math.max(0, t - .12));
      g.globalAlpha = Math.min(t*12, (1-t)*14, i<22 ? .95 : .74);
      const trail = g.createLinearGradient(u,v,x,y);
      trail.addColorStop(0,color+'00');
      trail.addColorStop(1,color);
      g.lineWidth = 1.6;
      g.strokeStyle = trail;
      g.beginPath();
      g.moveTo(u,v);
      for(let j=4;j>=0;j--) g.lineTo(...position(route, Math.max(0,t-.024*j)));
      g.stroke();
      spot(g,x,y,6,color+'23');
      spot(g,x,y,3,color+'62');
      spot(g,x,y,1.45,'#fff');
      if(i<4){
        const phase = (clock*.0005 + .24*i)%1;
        g.globalAlpha = .6 * (1-phase);
        g.beginPath();
        g.arc(route[0], route[1], 4+23*phase, 0, 2*Math.PI);
        g.lineWidth = 1;
        g.strokeStyle = color;
        g.stroke();
      }
    });
  }
  function resume() {
    cancelAnimationFrame(frame);
    if (canvas) draw(performance.now());
  }
  function stop() {
    cancelAnimationFrame(frame);
    observer?.disconnect();
    visible = false;
    canvas = null;
  }
  document.addEventListener('visibilitychange',resume);

  function storeColumns(shop, index) {
    const dates = days(shift(state.hi,-6),state.hi);
    const values = dates.map(d => byShop.get(shop.id)?.map.get(d)?.gmv);
    const known = values.filter(ok);
    if(!known.length) return '';
    const low = Math.min(0,...known), high = Math.max(0,...known);
    const scale = 38/(high-low || 1), baseline = 41+low*scale;
    const id = 'storeFill'+index;
    const labels = dates.map((day,i)=>day+' '+(ok(values[i])?money(values[i]):'待补齐'));
    const columns = values.map((value,i)=>{
      // Keep each date in its own slot. Only a confirmed zero gets a baseline tick.
      if(!ok(value))return '';
      const x = 2+15*i, height = Math.max(2,Math.abs(value)*scale);
      const mark = value===0
        ? `class="store-zero" x="${x+2}" width="6" y="${baseline-1}" height="2" rx="1"`
        : `class="store-column" x="${x}" width="10" y="${value>0?baseline-height:baseline}" height="${height}" rx="2" style="--slot:${i};transform-origin:center ${baseline}px"`;
      return `<rect data-day="${dates[i]}" ${mark}><title>${esc(labels[i])}</title></rect>`;
    }).join('');
    return `<svg class="store-columns" viewBox="0 0 104 44" role="img" aria-label="近七天支付金额，${esc(labels.join('，'))}">
      <title>${esc(labels.join('\n'))}</title>
      <defs><linearGradient id="${id}" x2="0" y2="1"><stop stop-color="currentColor"/><stop offset="1" stop-color="currentColor" stop-opacity=".56"/></linearGradient></defs>
      <g fill="url(#${id})">${columns}</g>
    </svg>`;
  }
  function ranking() {
    const previous = shift(state.lo,-period().length);
    const list = chosen().map(shop => ({
      shop, value:summary([shop]).gmv,
      prior:summary([shop],previous,shift(state.lo,-1)).gmv
    }));
    const complete = list.every(s=>ok(s.value));
    if(complete)list.sort((a,b)=>b.value-a.value);
    const html = list.map(({shop,value,prior},i)=>{
      const delta = state.hi<today() && ok(value) && prior>0 ? (value-prior)/prior : null;
      const change = ok(delta) ? (delta>0?'+':'')+fmt(delta,'percent') :
         !ok(value)?'支付数据待补齐':state.hi>=today()?'当日未结':prior===0?'上期为零':'上期待补齐';
      return `<button type="button" class="orbit-shop ${delta<0?'decline':''}" data-focus="${esc(shop.id)}" title="${esc(shop.label)} · ${list.length===1?'查看交易日报':'只看这家店'}">
        <span class="store-name"><i>${esc(Array.from(shop.label||'店')[0])}</i><span>${esc(shop.label)}</span>${icon('right')}</span>
        <span class="store-total"><span><b>${money(value)}</b><small>${change}</small></span>${storeColumns(shop,i)}</span>
      </button>`;
    }).join('');
    const more = list.length>1?'<button id="nextShops" type="button" title="下一组店铺" aria-label="下一组店铺">'+icon('right')+'</button>':'';
    return `<section class="orbit-dock"><div class="dock-header"><h2>${complete&&list.length>1?'店铺支付排名':'店铺支付金额'}</h2><small>较上期 · 近 7 天走势</small>
       <span class="spacer"></span>${list.length===1?'<button id="scopePicker">切换店铺</button>':''}${more}</div>
       <div class="orbit-shops">${html}</div></section>`;
  }

  function hero(metricsHtml) {
    return `<section class="orbit-hero" aria-label="经营全景">
      <div class="orbit-stage" aria-hidden="true"><div class="orbit-camera"><div class="orbit-sky"><canvas width="1440" height="900"></canvas><i></i></div></div></div>
      <div class="orbit-copy">
       ${metricsHtml}
       <div class="orbit-actions">
         <button data-go="compare" data-tab="comparison">查看经营趋势 ${icon('chart')}</button>
         <button id="openDifferences" data-go="funds" data-tab="orderchecks">核对差异 ${icon('right')}</button>
       </div>
      </div>
      ${ranking()}
    </section>`;
  }
  function replay() {
    if(document.documentElement.classList.contains('still'))return;
    const hero=document.querySelector('.orbit-hero');
    if(!hero)return;
    hero.classList.remove('enter');
    void hero.offsetWidth;
    hero.classList.add('enter');
    const logo=$('splash');
    logo.hidden=false;
    logo.getAnimations().forEach(a=>a.cancel());
    if(!logo.animate){logo.hidden=true;return}
    const fade=logo.animate([{opacity:1},{opacity:1,offset:.22},{opacity:0}],{duration:760,easing:'ease-out'});
    fade.onfinish=()=>{logo.hidden=true};
  }

  function mount() {
    const hero=document.querySelector('.orbit-hero');
    if(!hero)return;
    if(!$('earthSkin')){
      const link=document.createElement('link');
      Object.assign(link,{id:'earthSkin',rel:'stylesheet',href:'/desk/atmosphere.css'});
      document.head.append(link);
    }
    const sky=hero.querySelector('.orbit-sky');
    canvas=sky.querySelector('canvas');
    if(window.IntersectionObserver){
      observer=new IntersectionObserver(entries=>{
        for(const entry of entries)if(entry.target===canvas){visible=entry.isIntersecting;resume()}
      });
      observer.observe(canvas);
    }else{visible=true;resume()}
    hero.onpointermove=e=>{
      if(e.pointerType!=='mouse'||document.documentElement.classList.contains('still'))return;
      sky.style.setProperty('--dx',Math.round((e.clientX/innerWidth-.5)*16)+'px');
      sky.style.setProperty('--dy',Math.round((e.clientY/innerHeight-.5)*14)+'px');
    };
    const shops=hero.querySelector('.orbit-shops');
    shops.onclick=e=>{
      const id=e.target.closest('[data-focus]')?.dataset.focus;
      if(!id||!chosen().some(s=>s.id===id))return;
      if(chosen().length===1)go('sales','dailySales',{ids:[id]});
      else go('home','',{ids:[id]});
    };
    const next=$('nextShops');
    if(next){
      const size=()=>{next.hidden=shops.scrollWidth<=shops.clientWidth+1};
      size();
      if(window.ResizeObserver){
        const watch=new ResizeObserver(size);
        watch.observe(shops);
        cleanup=()=>watch.disconnect();
      }
      next.onclick=()=>shops.scrollTo({
        left:shops.scrollLeft+shops.clientWidth>=shops.scrollWidth-2?0:shops.scrollLeft+shops.clientWidth,
        behavior:document.documentElement.classList.contains('still')?'instant':'smooth'
      });
    }
    if($('scopePicker'))$('scopePicker').onclick=e=>{e.stopPropagation();$('shop').click()};
    $('replayIntro').onclick=replay;
    if(first){first=false;replay()}
  }
  let cleanup;
  return {hero,mount,resume,stop(){cleanup?.();cleanup=null;stop()}};
})();
