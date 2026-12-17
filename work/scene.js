'use strict';

// Decorative light sculptures for the report headers. No plotted values or remote assets.
window.SectionArt = (() => {
 const host=document.getElementById('sectionArt'), canvas=host.querySelector('canvas');
 const g=canvas.getContext('2d'), root=document.documentElement;
 const sky=document.createElement('canvas'), backdrop=sky.getContext('2d');
 const tau=2*Math.PI, {sin,cos}=Math;
 const designs={
  decisions:[atom,'#66f7d4','#68a7ff'], operator:[crystal,'#9bd1ff','#ab8aff'],
  compare:[braid,'#59f6da','#729eff'], sales:[ribbon,'#64f9da','#41a6ff'],
  products:[cubes,'#6fdcff','#8a90ff'], traffic:[sphere,'#6eeed7','#529aff'],
  ads:[vortex,'#83dfff','#ac80ff'], returns:[loops,'#ffb483','#58dde7'],
  funds:[coins,'#ffcf8a','#51e8dc'], profit:[terrain,'#5afada','#498aff'],
  costs:[layers,'#72cffa','#58efc0'], health:[radar,'#60fad3','#58abff'],
  tasks:[transmission,'#a7b8ff','#63dce6'], orderchecks:[scanner,'#80e3ff','#42f5bd'],
  home:[sphere,'#79f6dc','#77cfff']
 };
 let section='',paint,a,b,w,h,size,cx,cy,frame=0,last=0,visible=true,phase=0;
 let x=0,y=0,dx=0,dy=0;
 function path(points,stroke,width=1,fill=null){
  g.beginPath();
  for(const [u,v] of points)g.lineTo(u,v);
  if(fill){g.closePath();g.fillStyle=fill;g.fill()}
  if(stroke){g.strokeStyle=stroke;g.lineWidth=width;g.stroke()}
 }
 function halo(ctx,u,v,r,color){
  const light=ctx.createRadialGradient(u,v,0,u,v,r);
  light.addColorStop(0,color);light.addColorStop(1,color.slice(0,7)+'00');
  ctx.fillStyle=light;ctx.fillRect(u-r,v-r,r*2,r*2)
 }
 function beacon(u,v,color,r=2){
  halo(g,u,v,r*8,color+'4f');halo(g,u,v,r*3,color+'b5');
  g.fillStyle='#e9ffff';g.beginPath();g.arc(u,v,r*.76,0,tau);g.fill()
 }
 function gradient(u,v,r,c,d){
  const grad=g.createLinearGradient(u,v,u+r,v+r*.32);
  grad.addColorStop(0,c);grad.addColorStop(1,d);return grad
 }
 function arc(rx,ry,tilt,stroke,width=1,start=0,end=tau,offset=0){
  g.strokeStyle=stroke;g.lineWidth=width;g.beginPath();g.ellipse(0,offset,rx,ry,tilt,start,end);g.stroke()
 }
 function orbit(rx,ry,tilt,color,t,alpha='4d'){
  arc(rx,ry,tilt,color+alpha,.8);
  arc(rx,ry,tilt,color+'a1',1.2,t-.26,t);
  beacon(rx*cos(t)*cos(tilt)-ry*sin(t)*sin(tilt),rx*cos(t)*sin(tilt)+ry*sin(t)*cos(tilt),color)
 }
 function backdropForPage(){
  let seed=52;
  function rand(){seed=(seed*16807)%2147483647;return seed/2147483647}
  const s=backdrop;
  s.clearRect(0,0,w,h);
  halo(s,cx+size*80,cy,size*312,b+'3b');
  halo(s,cx-size*64,cy+22,size*203,a+'24');
  for(let i=0;i<Math.floor(w*h/430);i++){
   const u=rand()*w,v=rand()*h,r=.25+rand()*.98;
   s.fillStyle=i%3?'#c2e7ff':'#81fff0';s.globalAlpha=rand()*.75;
   s.fillRect(u,v,r,r);
   if(i%39===0)halo(s,u,v,6,a+'bd')
  }
  s.globalAlpha=1;
  s.strokeStyle='#98cdff16';s.lineWidth=.6;s.beginPath();
  for(let i=-18;i<=18;i++){
   s.moveTo(cx+i*16*size,cy+60*size);s.lineTo(cx+i*67*size,cy+180*size)
  }
  for(let i=0;i<9;i++){
   const v=cy+(60+i**1.7*2.7)*size;
   s.moveTo(0,v);s.lineTo(w,v)
  }
  s.stroke();
 }
 function floor(t){
  g.save();g.translate(0,81);g.scale(1,.11);
  halo(g,0,0,225,a+'48');
  for(let i=0;i<4;i++)arc(88+i*25,88+i*25,0,a+(i===0?'94':'32'),2);
  g.restore();
  arc(164,16,0,a+'90',1, .4+t*.2,1.2+t*.2,81);
  arc(191,19,0,b+'88',1, 2-t*.18,2.65-t*.18,81)
 }
 function sphere(t){
  const r=89;
  halo(g,0,0,127,a+'4d');
  g.save();g.rotate(-.23);
  const sea=g.createRadialGradient(-42,-52,6,4,15,112);
  sea.addColorStop(0,'#195b82');sea.addColorStop(.63,'#092647');sea.addColorStop(.82,'#081b36');sea.addColorStop(1,a+'a8');
  g.fillStyle=sea;g.beginPath();g.arc(0,0,r,0,tau);g.fill();
  for(let n=-19;n<=19;n++){
   const lat=n*.075,rad=r*cos(lat),v=r*sin(lat);
   for(let j=0;j<106;j++){
    const lon=j*tau/106+t*.13,depth=cos(lon);
    if(depth<0)continue;
    const detail=sin(lon*5-t*.65+lat*2)+cos(lat*8-lon*3+t*.39)+sin(lat*14+4*lon-t*.52);
    g.fillStyle=detail>.4?a+'ce':b+'61';
    const side=detail>.4?2.6:1.15;g.fillRect(rad*sin(lon),v,side,side)
   }
  }
  for(let i=0;i<8;i++)arc(Math.max(.1,r*Math.abs(sin(i*Math.PI/8+t*.13))),r,0,'#b7eaff28',.7);
  arc(r,r,0,a+'b0',1.5);arc(r+4,r+4,0,b+'66');
  g.restore();
  orbit(171,37,-.24,a,t*.48);orbit(140,47,.38,b,3+t*.63);
  beacon(-61,-66,a,3.3)
 }
 function atom(t){
  const mix=gradient(-90,-70,196,a,b);
  halo(g,0,0,91,a+'74');
  for(let j=0;j<4;j++){
   const tilt=j*Math.PI/4+.28*sin(t*.22);
   orbit(99,35,tilt,j%2?a:b,t*.63+j*1.45,'85');
   arc(104,41,tilt,mix,.8,t*.4+j,t*.4+j+1)
  }
  g.fillStyle=mix;
  for(let i=0;i<620;i++){
   const z=1-i/310,q=Math.sqrt(1-z*z),angle=i*2.399+t*.16;
   const radius=47+sin(angle*4+t)*cos(z*7)*6;
   g.globalAlpha=.55+.45*cos(angle);
   g.fillRect(radius*q*sin(angle),radius*z,2.1,2.1)
  }
  g.globalAlpha=1;beacon(0,0,a,5);orbit(206,50,-.24,b,3+t*.27,'43')
 }
 function braid(t){
  for(let strand=0;strand<2;strand++){
   const col=strand?b:a;
   const wave=(u,j)=>[u*293,-15*u+sin(u*5.1+t*.55+strand*Math.PI+j*.034)*59+j*1.3];
   const ink=g.createLinearGradient(-293,0,293,0);
   for(const [p,opacity] of [[0,'00'],[.32,'bf'],[.56,'ff'],[.82,'aa'],[1,'00']])ink.addColorStop(p,col+opacity);
   for(let j=-10;j<=10;j++){
    g.globalAlpha=j%5===0?.96:.26;
    path(Array.from({length:87},(_,i)=>wave(i/43-1,j)),ink,j===0?1.5:.84)
   }
   g.globalAlpha=1;
   for(let i=0;i<5;i++){
    const u=1.6*((t*.095+i/5+strand*.14)%1)-.8;
    beacon(...wave(u,0),col,i%2?1.6:2.7)
   }
  }
  for(let j=-25;j<=25;j++){
   const u=j/30,d=sin(u*5.1+t*.55)*59;
   path([[u*293,-15*u-d],[u*293,-15*u+d]],a+'33',.8);
  }
 }
 function loops(t){
  for(const side of [-1,1]){
   const c=side===1?a:b,turn=t*.72*side;
   g.save();g.translate(side*69,0);g.rotate(-.52*side+.16*sin(t*.62));
   halo(g,0,0,123,c+'33');
   for(let j=-11;j<=11;j++){
    const u=turn+j*.07;
    arc(102+j,58+j*.55,0,c+(j%5?'69':'df'),j%5 ? .75 : 1.45,u,u+5.93);
    if(j%5===0)beacon((102+j)*cos(u),(58+j*.55)*sin(u),c,1.85)
   }
   orbit(125,73,0,c,turn+2);
   g.restore()
  }
  beacon(0,0,a,3.5)
 }
 function ribbon(t){
  // A twisted, closed band. Perspective highlights the crossing strands.
  g.save();g.rotate(-.18);
  const ink=gradient(-170,-75,340,a,b),band=(u,q)=>{
   const r=159+q*cos(1.5*u+t*.32);
   return [r*cos(u),54*sin(2*u+t*.24)+q*sin(1.5*u+t*.32)]
  };
  for(let j=-15;j<=15;j++){
   g.globalAlpha=j%5===0?.93:.3;
   path(Array.from({length:161},(_,i)=>band(i*tau/160,j*2.2)),ink,j%5===0?1.4:.85)
  }
  g.globalAlpha=1;
  for(let i=0;i<9;i++)beacon(...band(t*.28+i*.71,0),i%2?a:b,i%3===0?3:1.5);
  g.restore();orbit(238,54,.12,a,t*.28,'29')
 }
 function vortex(t){
  g.save();g.rotate(-.32);g.scale(1.48,.76);
  for(let i=0;i<52;i++){
   const r=16+i*2.35,start=t*.28+i*.135;
   const color=i%5===0?a:b;
   arc(r,r,0,color+'36',.65);arc(r,r,0,color+(i%3?'8b':'d9'),1.65,start,start+2.7);
   if(i%6===0)beacon(r*cos(start),r*sin(start),color,1.8)
  }
  halo(g,0,0,69,b+'ac');beacon(0,0,a,5);
  g.restore();orbit(222,31,.16,a,t*.58)
 }
 function terrain(t){
  g.save();g.translate(0,-18);
  const ink=gradient(-245,-67,490,b,a);
  function point(i,j){
   const u=i/40,v=j/28;
   return [u*(215+v*130),60+57*v-117*Math.exp(-((u-.1-.11*cos(t*.28+v*3))**2*10+(v-.4)**2*9))-65*Math.exp(-((u+.6)**2*22+(v-.24)**2*9))+9*sin(u*10+v*5+t*.35)]
  }
  for(let j=0;j<=28;j++){
   const row=Array.from({length:81},(_,i)=>point(i-40,j));
   g.globalAlpha=.39+.47*(j/28);
   path([...row,[350,182],[-350,182]],null,1,'#071934a8');
   path(row,ink,j%4===0?1.5:.64);
   for(let i=0;i<81;i+=2){
    const [u,v]=row[i];
    if(j<28)path([[u,v],point(i-40,j+1)],a+'70',.55);
    if(i%4===0){g.fillStyle='#cafff9';g.fillRect(u-1,v-1,1.75,1.75)}
   }
  }
  g.globalAlpha=1;
  for(const [i,j] of [[-22,8],[4,11],[14,16]])beacon(...point(i,j),a,2.6);
  g.restore()
 }

 function disk(z,r,color,t){
  const fill=gradient(-r,z-r*.18,r*2,'#0e263d',color+'73');
  const outline=[[r,z-8],[r,z]];
  for(let j=1;j<=48;j++)outline.push([r*cos(Math.PI*j/48),z+.29*r*sin(Math.PI*j/48)]);
  outline.push([-r,z-8]);
  path(outline,color+'9c',1,fill);
  g.beginPath();g.ellipse(0,z-8,r,r*.29,0,0,tau);g.fillStyle='#091d34';g.fill();
  g.fillStyle=fill;g.fill();arc(r,r*.29,0,color+'df',1,0,tau,z-8);
  arc(.88*r,.246*r,0,color+'88',.9,0,tau,z-8);
  arc(r,r*.29,0,'#f4ffff',1.8,t,t+.46,z-8)
 }
 function coins(t){
  floor(t);
  for(let i=0;i<5;i++)disk(54-i*16-4*sin(t+i*.48),92,i%2?a:b,i+t*.64);
  const z=-58-5*sin(t*.84);
  disk(z,92,a,t*.8);halo(g,0,z,55,a+'53');
  g.save();g.translate(0,z-8);g.scale(1,.37);g.fillStyle=a;g.font='600 64px system-ui';g.textAlign='center';g.fillText('¥',0,22);g.restore();
  orbit(179,48,-.23,a,t*.33)
 }
 function scanner(t){
  floor(t);
  const scan=59*sin(t*.93);
  for(const side of [-1,1]){
   const u=side*(79+sin(t*.58)*10),c=side===1?a:b;
   g.save();g.translate(u,0);g.transform(1,.12*side,0,1,0,0);
   for(const offset of [13,6,0]){
    g.save();g.translate(offset*side,-offset);
    path([[-54,-69],[54,-69],[54,69],[-54,69]],c+'aa',1,gradient(-46,-59,102,'#0a203bf0',c+'42'));
    g.restore()
   }
   for(let i=0;i<7;i++){
    const v=-48+i*16;
    path([[-38,v],[-30,v]],c,4);
    path([[-22,v],[i%3?38:17,v]],Math.abs(v-scan)<10?'#fff':c+'85',2)
   }
   g.restore();
   beacon(u,scan,c,3)
  }
  g.save();g.translate(0,scan);g.scale(1,.075);halo(g,0,0,194,b+'b4');g.restore();
  path([[-178,scan],[178,scan]],gradient(-180,scan,360,b,a),1.75);
  beacon(0,scan,a,3.5)
 }
 function radar(t){
  g.save();g.scale(1,.95);
  const angle=t*.44-.5;
  for(let i=1;i<7;i++)arc(i*17,i*17,0,i===5?a+'b7':b+'66',i===5?1.5:.7);
  for(let i=0;i<100;i++){
   const u=tau*i/100,r=i%5?97:92;
   path([[r*cos(u),r*sin(u)],[101*cos(u),101*sin(u)]],a+'ac',1)
  }
  for(let i=0;i<12;i++){
   const u=tau*i/12;path([[0,0],[92*cos(u),92*sin(u)]],a+'25')
  }
  for(let j=0;j<42;j++){
   const u=angle-j*.024;
   path([[0,0],[85*cos(u),85*sin(u)],[85*cos(u-.025),85*sin(u-.025)]],null,1,a+Math.round(87*(1-j/42)).toString(16).padStart(2,'0'))
  }
  path([[0,0],[85*cos(angle),85*sin(angle)]],a,1.6);
  for(let i=0;i<6;i++){
   const u=i*2.4,r=33+(i*37)%49,beat=cos(u-angle);
   beacon(r*cos(u),r*sin(u),i%2?a:b,1.7+Math.max(0,beat)**10*2.5)
  }
  beacon(0,0,a);g.restore();orbit(195,49,-.2,b,t*.27+.5,'43')
 }
 function plate(u,v,r,color,opacity){
  const top=[u,v-.43*r],right=[u+r,v],bottom=[u,v+.43*r],left=[u-r,v];
  const drop=p=>[p[0],p[1]+r*.12];
  path([left,bottom,drop(bottom),drop(left)],color+'a5',.9,'#092945');
  path([right,bottom,drop(bottom),drop(right)],color+'9e',.9,color+'60');
  const fill=gradient(u-r,v-r*.4,2*r,color+opacity,'#103966ac');
  path([left,top,right,bottom],color+'d3',1,fill);
  path([left,bottom,right],color,1.3)
 }
 function layers(t){
  floor(t);
  for(let i=0;i<3;i++){
   const v=34-i*43+5*sin(t*.82+i*.9),center=(1-i)*24;
   plate(center,v,99,i%2?b:a,'56');
   const p=(t*.32+i*.32)%1;
   beacon(center+(2*p-1)*99,v+(1-Math.abs(2*p-1))*42.6,i%2?b:a,2.4);
   for(let n=0;n<3;n++){
    const u=center+(n-1)*12;
    path([[u-27,v-7],[u+8,v+8],[u+28,v-1]],a+'9e',1.1)
   }
  }
  orbit(176,59,-.2,b,t*.48,'3d')
 }
 function transmission(t){
  floor(t);
  halo(g,0,11,106,a+'55');
  for(let j=0;j<3;j++){
   const v=52-j*57,c=j===1?a:b;
   disk(v,j===1?106:86,c,t+j*1.3);
   arc(121,31,0,c+'75',1.4,t+j,t+j+3.2,v-8)
  }
  for(let j=0;j<52;j++){
   const u=(j*71%147)-73,v=69-(t*46+29*j)%164,c=j%2?a:b;
   path([[u,v],[u,v-17]],c+'47',.75);
   if(j%6===0)beacon(u,v,c,2.3)
  }
  orbit(193,44,-.28,b,t*.52)
 }
 function cubes(t){
  floor(t);
  for(let j=0;j<5;j++)for(let i=0;i<3;i++){
   if(j-i<0||j-i>2)continue;
   const u=(2*i-j)*39,v=(j-2)*18+15;
   const r=36,z=v-38-9*cos(t*.8+i+j)+(i===1&&j===2?-31:0),c=(i+j)%2?b:a;
   path([[u-r,z],[u-r,v],[u,v+r*.43],[u,z+r*.43]],c+'a9',.85,'#102749ed');
   path([[u+r,z],[u+r,v],[u,v+r*.43],[u,z+r*.43]],c+'a9',.85,c+'51');
   plate(u,z,r,c,i===1&&j===2?'fc':'87')
  }
  orbit(170,35,-.32,a,t*.42,'35')
 }
 function crystal(t){
  floor(t);
  const vertices=[[0,-98],[0,73]];
  for(let i=0;i<10;i++){
   const u=i*tau/5+(i>4?.62:0)+t*.15;
   vertices.push([99*cos(u),sin(u)*23+(i>4?25:-41)])
  }
  for(let i=0;i<5;i++){
   const j=(i+1)%5;
   const u=vertices[i+2],v=vertices[j+2],p=vertices[i+7],q=vertices[j+7];
   path([vertices[0],u,v],a+'7a',1,a+'1a');
   path([u,p,v],b+'c4',1.2,b+(i%2?'48':'26'));
   path([p,v,q],a+'ac',1,a+'2e');
   path([p,q,vertices[1]],a+'89',1,b+'28')
  }
  for(const p of vertices)beacon(...p,a,1.8);
  orbit(154,42,.26,b,t*.5)
 }
 function draw(){
  g.setTransform(1,0,0,1,0,0);g.clearRect(0,0,canvas.width,canvas.height);
  g.drawImage(sky,0,0);
  const scale=canvas.width/w;
  g.setTransform(scale*size,0,0,scale*size,scale*(cx+x*11),scale*(cy+y*7));
  g.save();
  for(let i=-1;i<=1;i+=2){
   g.save();g.scale(i,1);
   for(let k=0;k<6;k++){
    const u=125+21*k,v=16*k-46;
    path([[u,v],[u+32,v],[u+65,v-20],[405,v-20]],a+'23',.75);
    const head=145+(phase*27+91*k)%270;
    path([[head,v-20],[head+27,v-20]],b+'5c',1);
    if(k%2===0)beacon(u+65,v-20,a,1.3)
   }
   g.restore()
  }
  g.restore();
  paint(phase)
 }
 function fit(){
  if(!section||!g||!backdrop)return;
  w=host.clientWidth;h=host.clientHeight;
  if(!w||!h)return;
  const dpr=Math.min(2,devicePixelRatio||1);
  canvas.width=sky.width=Math.round(w*dpr);canvas.height=sky.height=Math.round(h*dpr);
  const compact=w<660;
  cx=w*(compact ? .79 : .765);cy=h*(compact&&h>175 ? .28 : .5);
  size=Math.min(h/236,w/(compact?720:920),compact ? .64 : 1.32);
  backdrop.setTransform(dpr,0,0,dpr,0,0);backdropForPage();draw()
 }
 function step(now){
  if(now-last>=40){
   phase+=Math.min(.08,(now-last)/1000);last=now;
   x+=.09*(dx-x);y+=.09*(dy-y);draw()
  }
  frame=requestAnimationFrame(step)
 }
 function resume(){
  cancelAnimationFrame(frame);
  if(!section||!visible||document.hidden||!g||!backdrop)return;
  if(root.classList.contains('still')){x=y=0;draw();return}
  last=performance.now();frame=requestAnimationFrame(step)
 }
 function show(page,tab){
  const key=tab==='orderchecks'?tab:page;
  if(section===key)return;
  section=key;phase=.76;x=y=dx=dy=0;
  if(!section){
   delete host.dataset.scene;
   document.body.style.removeProperty('--accent');resume();return
  }
  [paint,a,b]=designs[section]||designs.home;
  document.body.style.setProperty('--accent',a);
  host.style.setProperty('--aura',b+'31');
  host.dataset.scene=section;
  fit();resume()
 }
 host.parentElement.addEventListener('pointermove',e=>{
  if(!section||e.pointerType!=='mouse')return;
  const r=host.getBoundingClientRect();
  dx=2*(e.clientX-r.left)/w-1;dy=2*(e.clientY-r.top)/h-1
 });
 host.parentElement.addEventListener('pointerleave',()=>{dx=dy=0});
 new ResizeObserver(fit).observe(host);
 new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;resume()}).observe(host);
 document.addEventListener('visibilitychange',resume);
 return {show,resume};
})();
