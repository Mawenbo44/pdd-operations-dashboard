'use strict';
// Use the actual task sender and simulate a dropped acknowledgement after commit.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const crypto=require('node:crypto').webcrypto;
const source=fs.readFileSync('work/ops.js','utf8').replace('return {mount}','return {mount,sendTasks}');
const storage=new Map(),saved=new Map(),calls=[];
const sessionStorage={
 getItem:key=>storage.get(key)??null,
 setItem:(key,value)=>storage.set(key,value),
 removeItem:key=>storage.delete(key)
};
let drop;
async function request(path,body){
 assert.equal(path,'/desk/v1/operations');
 calls.push(body);
 const key=body.shop+body.nonce;
 if(!saved.has(key))saved.set(key,{id:String(saved.size+1)});
 if(drop===body.shop){drop=null;throw Error('lost receipt')}
 return saved.get(key)
}
function reload(){
 const window={};
 vm.runInNewContext(source,{window,crypto,TextEncoder,sessionStorage,request});
 return window.OpsDesk.sendTasks
}
(async()=>{
 const a={shop:'a',mall:'1',label:'同名'},b={shop:'b',mall:'2',label:'同名'};
 const task={title:'synthetic',detail:'not persisted',amount:200};
 const active=()=>true;
 drop='b';
 assert.equal((await reload()([a,b],'task',task,active)).length,1);
 assert.equal(saved.size,2);
 assert.equal(storage.size,1);
 assert(!JSON.stringify([...storage]).includes(task.detail));
 assert.equal((await reload()([b,a],'task',task,active)).length,0);
 assert.equal(calls.length,3);
 assert.equal(calls[2].shop,'b');
 assert.equal(calls[2].nonce,calls[1].nonce);
 assert.equal(saved.size,2);
 assert.equal(storage.size,0);
 // Starting an identical task after all receipts arrived is intentional.
 await reload()([a,b],'task',task,active);
 assert.equal(saved.size,4);
 for(const op of ['task','trial','launchTrial']){
  drop='a';
  await assert.rejects(reload()([a],op,task,active),/lost receipt/);
  const before=saved.size;
  await reload()([a],op,task,active);
  assert.equal(saved.size,before);
  assert.equal(storage.size,0)
 }
})().catch(err=>{console.error(err);process.exitCode=1});
