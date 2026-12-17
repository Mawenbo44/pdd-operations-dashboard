'use strict';

// Keep motion independent from the data lifecycle. A transition snapshots the
// synchronous page shell; it must never await an API request or delay a write.
window.DeskMotion = (() => {
  const root=document.documentElement, body=document.body;
  const media=matchMedia('(prefers-reduced-motion: reduce)');
  const toggle=document.getElementById('motionToggle');
  const drawer=matchMedia('(max-width:870px)');
  const reduced=()=>root.classList.contains('still');
  let current, ticket=0, saved=false;
  try{saved=localStorage.getItem('desk.motion')==='off'}catch{}
  function cancel(){
    ++ticket;
    current?.skipTransition();
    current=null;
  }
  function preference(){
    const quiet=saved||media.matches;
    root.classList.toggle('still',quiet);
    toggle.setAttribute('aria-pressed',String(!quiet));
    toggle.title=media.matches?'已按系统设置减少动态效果':quiet?'开启动效':'关闭动效';
    toggle.disabled=media.matches;
    if(quiet){
      current?.skipTransition();
      document.getElementById('splash').hidden=true;
      document.getElementById('workspace').getAnimations?.({subtree:true}).forEach(a=>{
        if(a.effect.getComputedTiming().iterations!==Infinity)a.finish()
      });
    }
    window.OrbitScene?.resume();
  }
  toggle.onclick=()=>{
    saved=!saved;
    try{localStorage.setItem('desk.motion',saved?'off':'on')}catch{}
    preference();
  };
  media.addEventListener?.('change',preference);
  window.addEventListener('storage',e=>{
    if(e.key==='desk.motion'||e.key===null){saved=e.newValue==='off';preference()}
  });
  preference();

  function route(target,action){
    cancel();
    const token=ticket;
    const old=body.dataset.section;
    if(!document.startViewTransition||reduced()||old===target||document.hidden||!old){
      action();
      return;
    }
    root.dataset.direction=old==='home'?'out':target==='home'?'return':'side';
    current=document.startViewTransition(()=>{if(token===ticket)action()});
    // The browser rejects ready on an intentional skip (e.g. a second click).
    current.ready.catch(()=>{});
    current.finished.then(()=>{if(token===ticket)current=null},()=>{if(token===ticket)current=null});
  }
  function rail(){
    const collapsed=drawer.matches||body.classList.contains('wide-desk');
    const open=body.classList.contains('menu');
    document.getElementById('rail').inert=collapsed&&!open;
    document.getElementById('open').setAttribute('aria-expanded',String(open));
    document.getElementById('page').inert=collapsed&&open;
  }
  drawer.addEventListener?.('change',()=>{hideMenus();rail()});
  document.getElementById('closeRail').onclick=()=>{hideMenus();$('open').focus()};
  function layout(){
    const focus=chosen().length>0&&!state.noAccess;
    const home=focus&&state.page==='home';
    body.dataset.section=state.page;
    body.dataset.report=state.tab;
    body.classList.toggle('landing',home);
    body.classList.toggle('wide-desk',focus&&(home||state.page==='compare'||state.tab==='orderchecks'));
    document.querySelector('meta[name="theme-color"]').content=home?'#050e1b':'#ffffff';
    rail();
    for(const a of document.querySelectorAll('#quickNav a,#wordmark,.brand')){
      const page=a.dataset.quick||'home',tab=a.dataset.tab||'';
      a.href=href(page,tab);
      const selected=a.dataset.quick&&state.page===page&&(!tab||state.tab===tab);
      if(selected)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');
      a.onclick=e=>{
        if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
        e.preventDefault();
        go(page,tab);
      };
    }
  }
  function plot(canvas){
    if(reduced()||!canvas.animate)return;
    const a=canvas.animate([{clipPath:'inset(0 100% 0 0)'},{clipPath:'inset(0)'}],
       {duration:760,easing:'cubic-bezier(.17,.75,.3,1)'});
    const reveal=()=>a.finish();
    const cleanup=()=>canvas.removeEventListener('pointermove',reveal);
    canvas.addEventListener('pointermove',reveal,{once:true});
    a.finished.then(cleanup,cleanup);
  }
  return {layout,route,cancel,rail,plot};
})();
