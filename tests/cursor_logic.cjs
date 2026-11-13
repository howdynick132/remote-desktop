// Deterministic lifecycle checks: no real desktop, game or mouse changes.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const source=name=>fs.readFileSync(path.join(__dirname,'../web/assets',name),'utf8');
const uri=text=>'data:text/javascript;base64,'+Buffer.from(text).toString('base64');
const load=async name=>import(uri(source(name).replace("'./input-control.js'",JSON.stringify(uri(source('input-control.js'))))));
const tick=()=>new Promise(resolve=>setImmediate(resolve));

(async()=>{
  const {HostCursor}=await load('host-cursor.js');
  const values=new Map();const storage={getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v)};
  let keys=[];const input={connected:false,keyboard:{channel:{readyState:'open',ordered:true}},raiseAllKeys(){keys.push('release');},sendKey(...args){keys.push(args);}};
  const cursor=new HostCursor('epoch-one',storage);
  cursor.setHidden(true);cursor.sync(input);assert.equal(keys.length,0);
  input.connected=true;cursor.sync(input);
  assert.deepEqual(keys,['release',...[0x11,0x12,0x10,0x4e].map(k=>[true,k,0]),...[0x4e,0x10,0x12,0x11].map(k=>[false,k,0])]);
  cursor.sync(input);assert.equal(keys.length,9,'unchanged mode sends nothing');
  keys=[];new HostCursor('epoch-one',storage).sync(input);assert.equal(keys.length,9,'reload restores default on same engine');
  keys=[];new HostCursor('epoch-two',storage).sync(input);assert.equal(keys.length,0,'new engine starts visible');
  assert.throws(()=>new HostCursor(null,storage).setHidden(true),/Restart/);
  // A connected flag alone is stale during reconnect. Never commit a dropped
  // toggle, or accept a channel that can reorder a multi-key shortcut.
  const pendingCursor=new HostCursor('epoch-three',storage);pendingCursor.setHidden(true);
  keys=[];input.keyboard.channel.readyState='closed';
  assert.equal(pendingCursor.sync(input),false);assert.equal(pendingCursor.applied,false);assert.equal(keys.length,0);
  input.keyboard.channel.readyState='open';input.keyboard.channel.ordered=false;
  assert.equal(pendingCursor.sync(input),false);input.keyboard.channel.ordered=true;
  input.keyboard.channel.maxRetransmits=0;
  assert.equal(pendingCursor.sync(input),false,'Shortcut accepted a lossy key channel');
  input.keyboard.channel.maxRetransmits=null;
  assert.equal(pendingCursor.sync(input),true);assert.equal(keys.length,9);
  // A replacement tab uses the same engine state; old/new instances reread it.
  new HostCursor('epoch-three',storage).sync(input);keys=[];
  pendingCursor.sync(input);assert.equal(keys.length,9);

  const {AutoMouse}=await load('auto-mouse.js');
  const doc=new EventTarget(),win=new EventTarget(),parent=new EventTarget();
  let mode='follow',requests=0,removed=false;
  doc.hidden=false;doc.hasFocus=()=>true;doc.pointerLockElement=null;
  const hint={hidden:true,setAttribute(){},remove(){removed=true;}};
  doc.createElement=()=>hint;parent.append=()=>{};
  let shape;parent.style={setProperty(k,v){shape=v;}};
  const change=()=>doc.dispatchEvent(new Event('pointerlockchange'));
  doc.exitPointerLock=()=>{doc.pointerLockElement=null;change();};
  parent.requestPointerLock=async()=>{requests++;doc.pointerLockElement=parent;change();};
  let releaseHold=null;
  const mouse=new AutoMouse(parent,{setConfig(c){mode=c.mouseMode;}},{doc,win,
    setTimer(fn,ms){assert.equal(ms,150);releaseHold=fn;return 1;},clearTimer(){releaseHold=null;}});
  const hostRelease=()=>{mouse.observe({available:true,relative:false,shape:'text'});releaseHold?.();releaseHold=null;};
  mouse.observe({available:true,relative:true,shape:'ew-resize'});await tick();
  assert.equal(requests,1);assert.equal(mode,'relative');assert.equal(shape,'ew-resize');
  mouse.observe({available:true,relative:true,shape:'text'});await tick();assert.equal(requests,1);
  assert.equal(mouse.canSendPointer(),true);
  mouse.observe({available:false});assert.equal(mode,'relative');assert.equal(doc.pointerLockElement,parent);
  mouse.observe({available:true,relative:false});assert.equal(doc.pointerLockElement,parent,'Transient host cursor release unlocked browser');
  mouse.observe({available:true,relative:true});assert.equal(releaseHold,null);
  hostRelease();assert.equal(mode,'follow');assert.equal(doc.pointerLockElement,null);assert.equal(mouse.canSendPointer(),true);
  mouse.observe({available:true,relative:true});await tick();
  mouse.observe({available:true,relative:false,releaseStable:true});
  assert.equal(doc.pointerLockElement,null,'Host-confirmed release was double debounced');
  // Denial blocks dangerous absolute motion; an engagement click can retry.
  parent.requestPointerLock=async()=>{requests++;throw Error('gesture required');};
  mouse.observe({available:true,relative:true});await tick();assert.equal(hint.hidden,false);assert.equal(mode,'follow');
  assert.equal(mouse.canSendPointer(),false,'Denied capture allowed camera-warping absolute motion');
  parent.requestPointerLock=async()=>{requests++;doc.pointerLockElement=parent;change();};
  const click=new Event('pointerdown',{cancelable:true});click.button=0;parent.dispatchEvent(click);await tick();
  assert(click.defaultPrevented);assert.equal(mode,'relative');
  // Escape must not trap/re-capture the user while the host stays in game mode.
  const escape=new Event('keydown');escape.code='Escape';doc.dispatchEvent(escape);doc.exitPointerLock();
  assert.equal(mouse.canSendPointer(),false,'Game still captured host but client forwarded absolute movement');
  const before=requests;mouse.observe({available:true,relative:true});await tick();assert.equal(requests,before);
  hostRelease();mouse.observe({available:true,relative:true});await tick();
  assert.equal(mode,'relative');
  win.dispatchEvent(new Event('blur'));assert.equal(mode,'follow');
  assert.equal(mouse.canSendPointer(),false);
  await mouse.manual();assert.equal(mode,'relative');
  mouse.observe({available:false,relative:true,shape:'url(evil)'});assert.equal(mode,'relative');
  mouse.observe({available:true,relative:true,shape:'url(evil)'});assert.equal(shape,'default');
  // A real lost browser lock blocks movement before pointerlockchange fires.
  doc.pointerLockElement=null;assert.equal(mouse.canSendPointer(),false);change();
  // A late pointer-lock grant after teardown cannot strand the pointer.
  let grant;parent.requestPointerLock=()=>new Promise(resolve=>{grant=()=>{doc.pointerLockElement=parent;resolve();};});
  const pending=mouse.manual();mouse.stop();grant();await pending;
  assert.equal(doc.pointerLockElement,null);assert.equal(mode,'follow');assert(removed);
  const {TopEdge}=await load('top-edge.js');let timer,cleared=0,views=0;
  win.innerWidth=1000;doc.pointerLockElement=null;
  const edge=new TopEdge(()=>views++,{doc,win,setTimer:(fn,ms)=>{assert.equal(ms,3000);timer=fn;return 7;},clearTimer:()=>{timer=null;cleared++;}});
  edge.setEnabled(true);
  const move=(y,buttons=0)=>edge.move({clientX:50,clientY:y,buttons,pointerType:'mouse'});
  move(0);const first=timer;move(1);assert.equal(timer,first,'move at edge restarted hold');timer();assert.equal(views,1);
  move(0);assert.equal(views,1,'edge repeated without leaving');move(40);move(0);win.dispatchEvent(new Event('blur'));assert.equal(timer,null);
  move(0);move(3);assert.equal(timer,null);move(0,1);assert.equal(timer,null);
  move(0);edge.setEnabled(false);assert.equal(timer,null);assert(cleared>=3);edge.stop();
  console.log('PASS cursor logic: exclusive shortcut transitions, reconnect epoch, automatic capture, menu release, Escape, gesture denial/retry, blur, disconnect and late cleanup');
})().catch(error=>{console.error(error);process.exitCode=1;});
