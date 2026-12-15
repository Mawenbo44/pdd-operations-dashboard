'use strict';
// Render only shop-owned assets and verified attributes. No tracking scripts or remote fonts.
window.LaunchArt=(()=>{
 let handle=null;
 const themes=[
  ['松石绿','#0a473e','#edf5ee','#cbefab','#132c25'],
  ['暖杏色','#7e3920','#fff4e4','#ffd893','#492d1e'],
  ['靛蓝色','#233559','#f2f6ff','#aedcff','#16253b']
 ];
 const button=(id,text,cls='')=>'<button type="button" data-art="'+id+'" class="'+cls+'">'+text+'</button>';
 function draw(run,model,index,theme,src,heading){
  const c=document.createElement('canvas');
  c.width=1080;c.height=index===6||index===7?1440:1080;
  const g=c.getContext('2d'),[_,deep,paper,tint,ink]=themes[theme],h=c.height;
  function box(x,y,w,k,r,fill){g.beginPath();g.roundRect(x,y,w,k,r);g.fillStyle=fill;g.fill()}
  function text(content,x,y,max,size,color,weight=700,align='left'){
   if(!content)return;
   let s=String(content),font=()=>g.font=weight+' '+size+'px "Microsoft YaHei","PingFang SC",sans-serif';
   font();
   while(size>27&&g.measureText(s).width>max){size-=2;font()}
   if(g.measureText(s).width>max){
    while(s.length&&g.measureText(s+'…').width>max)s=s.slice(0,-1);
    s+='…'
   }
   g.textAlign=align;g.textBaseline='middle';g.fillStyle=color;g.fillText(s,x,y);
  }
  function photo(x,y,w,k,r=22){
   box(x,y,w,k,r,'#fff');
   if(src){
    const f=Math.min(w/src.width,k/src.height),a=src.width*f,b=src.height*f;
    g.save();g.beginPath();g.roundRect(x,y,w,k,r);g.clip();
    g.drawImage(src,x+(w-a)/2,y+(k-b)/2,a,b);g.restore()
   }else text('请选择本店实物图',x+w/2,y+k/2,w*.85,38,ink,500,'center');
  }
  const specs=run.variants.map(s=>s.sku),name=run.input.name;
  const desc=run.copy.detail.map(l=>l.replace('　','  '));
  const identity=run.facts.brand&&desc.some(l=>l.includes(run.facts.brand))?run.facts.brand:name;
  const spec=specs.join('   /   '),light='#ffffff';
  box(0,0,1080,h,0,paper);
  if(index===0){
   box(0,0,1080,600,0,deep);
   text(heading,540,101,974,77,light,800,'center');
   photo(158,189,764,764,24);
   text(spec,540,1016,980,46,deep,700,'center')
  }else if(index===1){
   photo(0,0,1080,1080,0);
  }else if(index===2||index===6){
   const tall=index===6;
   text(heading,60,94,968,68,ink);
   text(name,63,187,954,37,deep,500);
   photo(58,257,964,tall?674:424);
   const cols=specs.length>4?3:2,rows=Math.ceil(specs.length/cols);
   const spacing=(h-(tall?984:731)-46)/rows;
   specs.forEach((item,i)=>{
    const row=Math.floor(i/cols),n=Math.min(cols,specs.length-row*cols);
    const width=962/n,top=(tall?984:731)+row*spacing,x=59+(i%cols)*width;
    box(x+5,top,width-10,spacing-12,19,i%2?deep:tint);
    text(item,x+width/2,top+spacing/2-6,width-34,49,i%2?light:ink,700,'center')
   })
  }else if(index===3){
   photo(0,0,1080,805,0);
   box(0,805,1080,275,0,deep);
   text(heading,64,902,960,62,tint);
   text(model.subtitle,64,1008,965,41,light,500)
  }else if(index===4){
   box(0,0,1080,1080,0,deep);
   photo(69,65,942,718);
   text(heading,540,885,958,66,light,700,'center');
   text(model.subtitle,540,996,961,41,tint,500,'center')
  }else if(index===5){
   text(heading,540,105,973,70,deep,800,'center');
   photo(130,197,820,820)
  }else if(index===7){
   box(0,0,1080,254,0,deep);
   text(heading,62,97,972,68,light);
   text(identity,65,193,947,36,tint,500);
   photo(64,303,952,493);
   desc.slice(0,8).forEach((l,i,a)=>{
    const top=846+i*538/a.length;
    box(57,top,966,538/a.length-6,12,i%2?'#fff':paper);
    text(l,80,top+269/a.length,908,40,ink,500)
   })
  }else if(index>=8&&!src){
   const v=run.variants[index-8],unit=run.input.unit;
   box(0,0,1080,1080,0,deep);
   box(52,52,976,976,36,paper);
   text(name,540,185,864,65,deep,700,'center');
   box(122,277,836,2,0,deep);
   text(heading,540,501,842,205,deep,800,'center');
   const converted=unit==='斤'?v.units/2+' 千克':unit==='公斤'?v.units*2+' 斤':'每份 '+v.units+' 件';
   box(288,686,504,108,54,tint);
   text(converted,540,740,465,48,ink,600,'center');
   text('请确认所选规格',540,913,870,37,deep,500,'center')
  }else{
   box(0,0,1080,265,0,deep);
   text(heading,540,111,956,84,light,800,'center');
   photo(123,204,834,834,16)
  }
  return c
 }
 const crcTable=Array.from({length:256},(_,i)=>{
  let v=i;for(let j=0;j<8;j++)v=v&1?(v>>>1)^0xedb88320:v>>>1;return v
 });
 // ZIP store format, JPEG bytes are already compressed.
 function archive(files){
  const out=[],central=[];
  function header(len,items){
   const bytes=new Uint8Array(len),view=new DataView(bytes.buffer);
   for(const [off,v,w] of items)if(w===4)view.setUint32(off,v,true);else view.setUint16(off,v,true);
   return bytes
  }
  let offset=0,length=0;
  for(const {name,data} of files){
   const key=new TextEncoder().encode(name),size=data.length;
   let crc=0xffffffff;for(const b of data)crc=(crc>>>8)^crcTable[(crc^b)&255];crc^=0xffffffff;
   const props=[[4,20],[6,2048],[12,33],[14,crc,4],[18,size,4],[22,size,4],[26,key.length]];
   out.push(header(30,[[0,0x04034b50,4],...props]),key,data);
   central.push(header(46,[[0,0x02014b50,4],[4,20],...props.map(([a,b,w])=>[a+2,b,w]),[42,offset,4]]),key);
   offset+=30+key.length+size;length+=46+key.length
  }
  const n=files.length;
  return new Blob([...out,...central,header(22,[[0,0x06054b50,4],[8,n],[10,n],[12,length,4],[16,offset,4]])],{type:'application/zip'})
 }
 function save(blob,name){
  const a=document.createElement('a'),href=URL.createObjectURL(blob);
  a.href=href;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(href),10000)
 }
 async function jpeg(canvas){
  for(const q of [.92,.82,.7,.56]){
   const data=await new Promise(r=>canvas.toBlob(r,'image/jpeg',q));
   if(data&&data.size<=1048576)return data
  }
  throw Error('图片较大，请更换素材')
 }
 function destroy(){if(handle){handle.abort();handle=null}}
 function mount(el,d,scope={}){
  destroy();const ctrl=handle=new AbortController(),signal=ctrl.signal;
  const photos=(d.photos||[]).filter(p=>/^\/desk\/v1\/launch-photo\?shop=[a-f0-9]{32}&key=[a-f0-9]{64}$/.test(p.src));
  const detail=d.copy.detail.filter(v=>!v.startsWith('品名')&&!v.startsWith('可选规格')&&!v.startsWith('规格'));
  const name=d.input.name,specs=d.variants.map(t=>t.sku).join(' / ');
  const parts=[['主图',name],['实物图',''],['规格对照','规格选择'],['商品特点',detail[0]||name,specs],
    ['包装展示',name,detail[1]||'请按所选规格下单'],['主图备选',d.copy.title],['详情 · 规格','按需选择规格'],['详情 · 参数','商品信息'],
    ...d.variants.map(v=>['规格图 · '+v.sku,v.sku])].map(([label,title,subtitle])=>({label,title,subtitle}));
  let index=0,theme=0,current=null,version=0,busy=false,canvas,base=null;
  const overrides=new Map(),sources=new Set();
  el.innerHTML='<section class="la-box"><header><div><h3>主图与详情设计</h3><p>6 张轮播候选 · 2 张详情 · '+d.variants.length+' 张规格图</p></div><span>本店素材</span></header>'+
    '<div class="la-grid"><div class="la-frame"></div><div class="la-tools"><div class="la-tabs">'+parts.map((p,i)=>button('part'+i,esc(p.label))).join('')+'</div>'+
    '<label>版面文字<input class="la-heading" maxlength="60"></label><div class="la-row">'+themes.map((p,i)=>button('theme'+i,p[0])).join('')+'</div>'+
    '<div class="la-pics">'+photos.map((p,i)=>'<button data-art="pic'+i+'" type="button" title="'+esc(p.title)+'"><img loading="lazy" alt="'+esc(p.title)+'" src="'+esc(p.src)+'"></button>').join('')+'</div>'+
    '<small class="la-source"></small>'+(d.missingImages?.length?'<p class="la-missing">缺少明确匹配的 '+esc(d.missingImages.join('、'))+' 实拍图。已生成文字规格卡，正式上传前需换成对应实拍图。</p>':'')+
    '<div class="la-row">'+button('local','选择本机实拍图')+button('all','全套用这张图')+'</div><input class="la-file" type="file" accept="image/png,image/jpeg,image/webp" hidden>'+
    '<label class="la-confirm"><input type="checkbox">已逐张核实图片、品名、规格、包装和使用权</label>'+
    '<div class="la-row">'+button('save','下载当前图')+button('pack','整套下载','primary')+(scope.canUpload?button('upload','上传并填入发布资料'):'')+'</div>'+
    '<p class="la-status" role="status"></p><small>本机排版，原图不改动。'+(scope.canUpload?'只有确认上传才会发送到拼多多。':'如需上传，请先核实店铺图片空间权限和方案状态。')+'</small></div></div></section>';
  const q=s=>el.querySelector(s),msg=t=>q('.la-status').textContent=t,conf=q('.la-confirm input');
  function imageFor(i){
   const img=overrides.get(i)||base;
   if(i>=8&&img?.num!==undefined&&d.photoSizes?.[photos[img.num].key]!==d.variants[i-8].units)return null;
   return img
  }
  function render(){
   current=imageFor(index);
   q('.la-heading').value=parts[index].title;q('.la-heading').disabled=index===1;
   q('.la-source').textContent=current?'当前原图 · '+current.label:index>=8?'当前为文字规格卡 · 未采用其他重量的图片':'等待选择实物图';
   canvas=draw(d,parts[index],index,theme,current?.image,parts[index].title);
   canvas.setAttribute('aria-label',parts[index].label+'预览');canvas.setAttribute('role','img');
   q('.la-frame').replaceChildren(canvas);
   for(const b of el.querySelectorAll('[data-art]')){
    const k=b.dataset.art;
    if(/^(pic|part|theme)/.test(k))b.setAttribute('aria-pressed',String(['pic'+current?.num,'part'+index,'theme'+theme].includes(k)))
   }
  }
  signal.addEventListener('abort',()=>{for(const i of sources)i.close?.()});
  async function decode(item,num){
   let file=item;
   if(num!==undefined){
    const r=await fetch(item.src,{signal,credentials:'same-origin'});
    if(!r.ok)throw Error();
    file=await r.blob()
   }
   if(!['image/webp','image/jpeg','image/png'].includes(file.type)||file.size>20*1024*1024)throw Error();
   const image=await createImageBitmap(file);
   if(signal.aborted||image.width*image.height>40000000){image.close();throw Error()}
   sources.add(image);
   return {label:num!==undefined?item.title:file.name,image,num}
  }
  function release(){
   const used=new Set([base,...overrides.values()].filter(Boolean).map(v=>v.image));
   for(const s of sources)if(!used.has(s)){s.close();sources.delete(s)}
  }
  async function arrange(){
   const turn=++version;
   msg('正在匹配本店商品图…');
   const results=await Promise.allSettled(photos.slice(0,4).map(decode));
   if(signal.aborted||turn!==version){release();return}
   const choices=results.filter(v=>v.status==='fulfilled').map(v=>v.value);
   if(!choices.length){msg('本店实物图暂不可用，请另选图片。');return}
   base=choices[0];
   for(const [i,v] of [0,1,2,1,2,0,1,2].entries())overrides.set(i,choices[v%choices.length]);
   d.variants.forEach((item,i)=>{
    const match=choices.find(v=>d.photoSizes?.[photos[v.num].key]===item.units);
    if(match)overrides.set(i+8,match)
   });
   conf.checked=false;render();msg('已按本店素材排版，旧商品图上的文字和规格需逐张核对。')
  }
  async function pick(item,num){
   const turn=++version,at=index;
   msg('正在读取图片…');
   try{
    const value=await decode(item,num);
    if(turn!==version||signal.aborted){value.image.close();return}
    if(!base)base=value;else overrides.set(at,value);
    release();
    conf.checked=false;render();msg('请检查实物图上的品牌、净重与选中规格是否相符。')
   }catch{if(!signal.aborted)msg('这张图片不可用，请选择另一张 JPG、PNG 或 WebP 实拍图。')}
  }
  async function exportSet(remote){
   if(!base||!conf.checked)throw Error('请先核对整套图片及文字，再勾选确认。');
   for(const [i,v] of d.variants.entries()){
    if(remote&&!imageFor(i+8))throw Error('请为 '+v.sku+' 选择与规格相符的实拍图后再上传。')
   }
   if(remote&&(!scope.canUpload||!confirm('将本方案的 '+parts.length+' 张图片上传到当前店铺的拼多多图片空间，并填入草稿表单。确认继续？')))return;
   const output=[],links=[];
   for(const [i,p] of parts.entries()){
    if(signal.aborted)return;
    const img=imageFor(i)?.image;
    const data=await jpeg(draw(d,p,i,theme,img,p.title));
    msg((remote?'正在上传':'正在导出')+' '+(i+1)+' / '+parts.length);
    if(remote){
     const res=await fetch('/desk/v1/launch-upload?'+new URLSearchParams({shop:scope.shop,mall:scope.mall,run:d.id}),{
      method:'POST',headers:{'Content-Type':'image/jpeg','X-Dashboard':'sync','X-Confirm-Upload':'yes'},body:data,signal});
     if(!res.ok){
      const err=res.status===400?await res.json().catch(()=>null):null;
      if(err?.notSent===true)throw Error('第 '+(i+1)+' 张图片尚未发出，请核对店铺授权后重试。已成功的图片将复用原地址。');
      throw Error('有素材未确认上传，请先检查平台图片空间。已成功的素材地址已填入。');
     }
     const link=(await res.json()).url;
     if(!link)throw Error('没有可用回执，请核查图片空间。');
     links.push(link);
     if(signal.aborted||!el.isConnected)return;
     const f=document.getElementById('lnDraft');
     if(!f)return;
     if(i<6)f.elements.carousel.value=[...new Set(links)].join('\n');
     else if(i<8)f.elements.detail.value=[...new Set(links.slice(6))].join('\n');
     else f.elements['image'+(i-8)].value=link
    }else output.push({name:String(i+1).padStart(2,'0')+'-'+p.label.replace(/[\\/:*?"<>|]/g,'')+'.jpg',data:new Uint8Array(await data.arrayBuffer())})
   }
   if(!remote)save(archive(output),'商品素材.zip');
   msg(remote?'已填入本次上传地址。请复核再保存草稿。':'整套图片已导出。')
  }
  el.onclick=async e=>{
   const btn=e.target.closest('[data-art]');if(!btn||busy)return;
   const action=btn.dataset.art;
   if(action.startsWith('part')){index=Number(action.slice(4));render();return}
   if(action.startsWith('theme')){theme=Number(action.slice(5));conf.checked=false;render();return}
   if(action==='all'&&current){base=current;overrides.clear();release();conf.checked=false;render();return}
   if(action==='local'){q('.la-file').click();return}
   if(action.startsWith('pic')){const n=Number(action.slice(3));await pick(photos[n],n);return}
   try{
    busy=true;q('.la-heading').disabled=true;
    if(action==='save'){
     if(!current&&index<8)throw Error('请先选择实物图。');
     save(await jpeg(canvas),'商品图片-'+(index+1)+'.jpg')
    }
    if(action==='pack'||action==='upload')await exportSet(action==='upload')
   }catch(err){if(!signal.aborted)msg(err.message||'导出失败，请检查图片。')}
   finally{busy=false;q('.la-heading').disabled=index===1}
  };
  q('.la-heading').oninput=e=>{
   const pos=e.target.selectionStart;
   parts[index].title=e.target.value;conf.checked=false;render();e.target.setSelectionRange(pos,pos)
  };
  q('.la-file').onchange=e=>{const item=e.target.files[0];e.target.value='';if(item)pick(item)};
  render();if(photos.length)arrange()
 }
 return Object.freeze({mount,destroy})
})();
