'use strict';
// Local composition only. No remote images, uploads, persistent storage or generated product details.
(() => {
  const SIDE=1200;
  const themes={
    pine:['#07594d','#ffffff','#cbefe0','#92e3bf'],
    white:['#ffffff','#172f2a','#315e53','#007565'],
    oat:['#fff2d9','#482913','#76401c','#ad5625']
  };
  const icon=(path)=>'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="'+path+'"/></svg>';
  const upload=icon('M12 16V3m-5 5 5-5 5 5M4 14v5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5');
  const download=icon('M12 3v13m-5-5 5 5 5-5M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3');
  const template='\
  <div class="opa-head"><h3>商品主图</h3><span>1200 × 1200 · JPEG</span></div>\
  <div class="opa-grid">\
    <div class="opa-media">\
      <div class="opa-stage">\
        <input type="file" hidden accept="image/jpeg,image/png,image/webp" aria-label="实拍图片">\
        <button type="button" class="opa-upload">'+upload+'<b>选择商品实拍图</b><span>也可将照片拖到这里</span><small>JPG、PNG 或 WebP，最大 20 MB</small></button>\
        <canvas hidden width="1200" height="1200" role="img" aria-label="商品主图预览"></canvas>\
      </div>\
      <div class="opa-replace" hidden><button type="button" class="opa-change">'+upload+'更换照片</button><button type="button" class="opa-remove">移除</button></div>\
      <p class="opa-note">图片仅在当前浏览器处理，离开前请下载保存。</p>\
    </div>\
    <div class="opa-tools">\
      <div class="opa-group" role="group" aria-label="主图主题">\
        <span>主题</span><div class="opa-themes">\
          <button type="button" data-theme="pine" aria-pressed="true"><i></i>青绿</button>\
          <button type="button" data-theme="white" aria-pressed="false"><i></i>素白</button>\
          <button type="button" data-theme="oat" aria-pressed="false"><i></i>暖杏</button>\
          <button type="button" data-theme="plain" aria-pressed="false">仅图片</button>\
        </div>\
      </div>\
      <div class="opa-fields">\
        <label>主图标题<input type="text" data-field="title" maxlength="120" placeholder="建议使用商品名和关键特征" autocomplete="off"></label>\
        <div class="opa-pair">\
          <label>规格<input type="text" data-field="sku" maxlength="160" placeholder="按实际包装填写" autocomplete="off"></label>\
          <label>品牌<input type="text" data-field="brand" maxlength="80" placeholder="选填" autocomplete="off"></label>\
        </div>\
      </div>\
      <div class="opa-group" role="group" aria-label="图片构图">\
        <span>构图</span><div class="opa-fits">\
          <button type="button" data-fit="contain" aria-pressed="true">完整展示</button>\
          <button type="button" data-fit="cover" aria-pressed="false">裁切铺满</button>\
        </div>\
      </div>\
      <div class="opa-pan" hidden><label><span>调整画面</span><input type="range" min="0" max="100" value="50"></label><button type="button">居中</button></div>\
      <p class="opa-message" role="status" aria-live="polite"></p>\
      <button type="button" class="opa-save" disabled>'+download+'下载 JPEG</button>\
    </div>\
  </div>';

  function font(ctx,weight,size){
    ctx.font=weight+' '+size+'px "PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif';
  }
  function lines(ctx,text,width,maxLines,weight,start,min){
    // Avoid silent ellipses or truncated SKU/weight units in a downloaded listing.
    for(let size=start;size>=min;size-=2){
      font(ctx,weight,size);
      const rows=[];
      let current='';
      for(const ch of text){
        if(ctx.measureText(current+ch).width>width){
          rows.push(current.trim());
          current='';
          if(rows.length>=maxLines)break;
        }
        current+=ch;
      }
      if(current.trim())rows.push(current.trim());
      if(rows.length<=maxLines&&rows.join('').replace(/\s/g,'')===text.replace(/\s/g,'')){
        return {rows,size};
      }
    }
    return null;
  }

  function caption(ctx,theme,top,text){
    const [paper,ink,muted,accent]=themes[theme];
    ctx.fillStyle=paper;
    ctx.fillRect(0,top,SIDE,SIDE-top);
    if(theme==='white'){
      ctx.fillStyle='#d9e7df';
      ctx.fillRect(58,top,1084,3);
    }
    const errors=[];
    const details=[text.brand,text.sku].filter(Boolean).join('   /   ');
    const meta=lines(ctx,details,1026,1,600,42,30);
    const title=lines(ctx,text.title,1080,2,700,84,42);
    ctx.textAlign='left';
    ctx.textBaseline='middle';
    if(details){
      if(meta){
        ctx.fillStyle=accent;
        ctx.fillRect(60,top+51,36,6);
        font(ctx,600,meta.size);
        ctx.fillStyle=muted;
        ctx.fillText(details,116,top+54);
      }else errors.push('品牌或规格');
    }
    if(!title)errors.push('主图标题');
    else if(text.title){
      const gap=Math.round(title.size*1.18);
      const center=(top+SIDE+(details?74:0))/2;
      font(ctx,700,title.size);
      ctx.fillStyle=ink;
      title.rows.forEach((row,i)=>{
        ctx.fillText(row,60,center+(i-(title.rows.length-1)/2)*gap);
      });
    }
    return errors.length?errors.join('、')+'过长，请精简后再下载。':'';
  }

  async function photo(file){
    if(!file||!file.size||file.size>20*1024*1024)throw Error('请选择不超过 20 MB 的实拍图。');
    const head=new Uint8Array(await file.slice(0,12).arrayBuffer());
    const matches=(bytes,at=0)=>bytes.every((byte,i)=>head[i+at]===byte);
    if(!matches([255,216,255])&&!matches([137,80,78,71,13,10,26,10])&&
       !(matches([82,73,70,70])&&matches([87,69,66,80],8))){
      throw Error('仅支持 JPG、PNG 和 WebP 实拍图。');
    }
    const url=URL.createObjectURL(file);
    const img=new Image();
    try{
      await new Promise((resolve,reject)=>{
        img.onload=resolve;
        img.onerror=()=>reject(Error('无法读取图片，请换一张清晰的实拍图。'));
        img.src=url;
      });
      if(!img.naturalWidth||!img.naturalHeight||img.naturalWidth*img.naturalHeight>48000000){
        throw Error('图片像素过大，请先缩小到 4800 万像素以内。');
      }
      return img;
    }finally{URL.revokeObjectURL(url)}
  }

  let current=null;
  function mount(element,initial={}){
    if(!element||element.nodeType!==1)throw TypeError('请选择主图编辑区域');
    if(current)current.destroy();
    const root=document.createElement('div');
    root.className='ops-art';
    root.innerHTML=template;
    element.replaceChildren(root);
    const get=selector=>root.querySelector(selector);
    const stage=get('.opa-stage'),canvas=get('canvas'),ctx=canvas.getContext('2d',{alpha:false});
    const file=get('[type=file]'),save=get('.opa-save'),message=get('.opa-message'),pan=get('[type=range]');
    const fields=[...root.querySelectorAll('[data-field]')];
    let image=null,theme='pine',fit='contain',busy=false,saving=false,alive=true,generation=0,error='';

    function note(text,warning=false){
      message.textContent=text;
      message.classList.toggle('opa-warning',warning);
    }
    function values(){
      return Object.fromEntries(fields.map(i=>[i.dataset.field,i.value.trim().replace(/\s+/g,' ')]));
    }
    function render(){
      if(!alive)return;
      error='';
      const text=values();
      const labelled=theme!=='plain'&&(text.title||text.brand||text.sku);
      get('.opa-fields').hidden=theme==='plain';
      get('.opa-replace').hidden=!image;
      get('.opa-upload').hidden=!!image;
      canvas.hidden=!image;
      get('.opa-pan').hidden=true;
      if(image){
        const top=labelled?SIDE-(text.title?(text.brand||text.sku?324:242):110):SIDE;
        const w=image.naturalWidth,h=image.naturalHeight;
        const scale=(fit==='cover'?Math.max:Math.min)(SIDE/w,top/h);
        const offset=fit==='cover'?Number(pan.value)/100:0.5;
        const dx=(SIDE-w*scale)*offset,dy=(top-h*scale)*offset;
        if(fit==='cover'&&Math.abs(SIDE-w*scale)+Math.abs(top-h*scale)>1){
          get('.opa-pan').hidden=false;
          get('.opa-pan span').textContent=w*scale>SIDE+1?'左右取景':'上下取景';
        }
        ctx.fillStyle='#ffffff';
        ctx.fillRect(0,0,SIDE,SIDE);
        ctx.save();
        ctx.beginPath();
        ctx.rect(0,0,SIDE,top);
        ctx.clip();
        ctx.imageSmoothingQuality='high';
        ctx.drawImage(image,dx,dy,w*scale,h*scale);
        ctx.restore();
        if(labelled)error=caption(ctx,theme,top,text);
      }
      save.disabled=!image||!!error||busy||saving;
      if(error)note(error,true);
      else if(busy)note('正在读取实拍图…');
      else if(saving)note('正在导出 JPEG…');
      else if(image)note(image.naturalWidth<600||image.naturalHeight<600?
        '原图较小，放大后可能模糊。':'请核对照片、文字和包装规格后下载。');
      else note('');
    }
    async function select(source){
      if(!source)return;
      const key=++generation;
      busy=true;
      render();
      try{
        const next=await photo(source);
        if(!alive||generation!==key)return;
        image=next;
        pan.value='50';
        busy=false;
        render();
      }catch(e){
        if(!alive||generation!==key)return;
        busy=false;
        render();
        note((e.message||'未能读取图片。')+(image?' 已保留原图。':''),true);
      }
    }
    function clear(){
      ++generation;
      busy=false;
      image=null;
      file.value='';
      ctx.clearRect(0,0,SIDE,SIDE);
      render();
    }
    function update(data={}){
      if(!alive)return;
      for(const input of fields){
        const key=input.dataset.field;
        if(Object.prototype.hasOwnProperty.call(data,key))input.value=String(data[key]??'');
      }
      render();
    }
    function destroy(){
      if(!alive)return;
      alive=false;
      observer.disconnect();
      clear();
      canvas.width=canvas.height=0;
      root.remove();
      if(current===api)current=null;
    }
    get('.opa-upload').onclick=get('.opa-change').onclick=()=>file.click();
    get('.opa-remove').onclick=clear;
    file.onchange=()=>{const source=file.files[0];file.value='';select(source)};
    stage.ondragover=e=>{e.preventDefault();stage.classList.add('opa-over')};
    stage.ondragleave=()=>stage.classList.remove('opa-over');
    stage.ondrop=e=>{
      e.preventDefault();
      stage.classList.remove('opa-over');
      select(e.dataTransfer.files[0]);
    };
    for(const input of fields)input.oninput=render;
    for(const attr of ['theme','fit']){
      const buttons=root.querySelectorAll('[data-'+attr+']');
      for(const button of buttons)button.onclick=()=>{
        for(const other of buttons)other.setAttribute('aria-pressed',String(button===other));
        if(attr==='theme')theme=button.dataset.theme;
        else fit=button.dataset.fit;
        render();
      };
    }
    pan.oninput=render;
    get('.opa-pan button').onclick=()=>{pan.value='50';render()};
    save.onclick=()=>{
      if(save.disabled)return;
      const key=generation;
      const filename=(values().title||'商品主图').replace(/[\\/:*?"<>|\x00-\x1f]/g,'').slice(0,44);
      saving=true;
      render();
      function done(blob){
        saving=false;
        if(!alive)return;
        render();
        if(key!==generation)return;
        if(!blob||blob.type!=='image/jpeg'){
          note('导出失败，请重新选择实拍图后再试。',true);
          return;
        }
        const url=URL.createObjectURL(blob);
        const link=document.createElement('a');
        link.download=(filename||'商品主图')+'.jpg';
        link.href=url;
        root.append(link);
        link.click();
        link.remove();
        window.setTimeout(()=>URL.revokeObjectURL(url),30000);
        note('已生成 JPEG，请在浏览器下载列表中查看。');
      }
      try{canvas.toBlob(done,'image/jpeg',0.94)}catch{done(null)}
    };
    const api={update,destroy};
    current=api;
    // The dashboard replaces its view on store and date changes. Release the old
    // photo even when the next view has no editor and never calls mount again.
    const observer=new MutationObserver(()=>{if(!root.isConnected)destroy()});
    if(root.isConnected)observer.observe(document.body,{childList:true,subtree:true});
    update(initial);
    return api;
  }
  window.OpsArt=Object.freeze({mount,update:data=>current?.update(data),destroy:()=>current?.destroy()});
})();
