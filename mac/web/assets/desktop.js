import {RemoteVideoDecoder} from './video-decoder.js';
import {normalizedPoint,viewerSize} from './viewer-layout.js';
import {EdgeDwell,edgeDirection} from './edge-dwell.js';
import {setupCursorSettings} from './cursor-toggle.js';
import {makeSpaceShortcut} from './space-shortcut.js';
const $ = id => document.getElementById(id);
const canvas = $('video'), screen = $('screen'), context = canvas.getContext('2d', {alpha:false, desynchronized:true});
let socket, decoder, retry, ping, generation = 0, frames = 0, lastFrame = 0;
let audioContext, worklet;
let diagnosticTimer;
let requestedSize,resizeTimer;
let cursorRequest=0,pendingCursor;
const cursorSettings=setupCursorSettings({screen,button:$('cursor-settings'),refocus:()=>screen.focus(),
  onChange:mode=>{
    if(socket?.readyState!==WebSocket.OPEN)return;
    const id=++cursorRequest;
    return new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>{pendingCursor=null;reject(Error('Host cursor update timed out. Reconnect to retry.'));},3000);
      pendingCursor={id,resolve,reject,timer};
      send({type:'cursor',hidden:mode==='host',id});
    });
  }});
const viewportSize=()=>viewerSize(screen.clientWidth,screen.clientHeight);
const diagnosticAttempt = () => `${generation}-${Math.round(performance.timeOrigin)}`;
function report(event, details={}) {
  fetch('/api/diagnostics', {method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({event,attempt:diagnosticAttempt(),...details}),keepalive:true}).catch(()=>{});
}
const state = (text, kind='connecting', detail=text) => {
  $('status').textContent=text; $('status').dataset.state=kind;
  if (kind !== 'connected') { edgeDwell.cancel(); $('notice').textContent=detail; $('notice').hidden=false; canvas.hidden=true; }
};
function send(value) {
  if(socket?.readyState!==WebSocket.OPEN)return;
  // Discard obsolete pointer positions under congestion, never key/button
  // releases or scrolling. There is no motion replay queue after recovery.
  if(value.type==='pointer' && value.action==='move' && socket.bufferedAmount>=16384)return;
  socket.send(JSON.stringify(value));
}
let edgePointer=null,edgeSide=null;
const fullscreenMedia=matchMedia('(display-mode: fullscreen)');
const isFullscreen=()=>!!document.fullscreenElement||fullscreenMedia.matches;
const pointerEdge=()=>edgePointer?edgeDirection(edgePointer.x,window.innerWidth):null;
const edgeIndicator=$('edge-switch');let edgeFlash;
function showEdge(state,value){
  if(edgeIndicator){edgeIndicator.dataset.side=edgeSide;edgeIndicator.dataset.state=state;
    edgeIndicator.setAttribute('aria-label',`Switch to desktop on the ${edgeSide}`);
    edgeIndicator.setAttribute('aria-valuenow',String(value));edgeIndicator.hidden=false;}
}
function hideEdge(){clearTimeout(edgeFlash);if(edgeIndicator&&!edgeIndicator.hidden){edgeIndicator.hidden=true;edgeIndicator.dataset.state='idle';}}
const edgeDwell=new EdgeDwell({
  enabled:()=>isFullscreen()&&!document.hidden&&document.hasFocus()&&!canvas.hidden&&
    $('status').dataset.state==='connected'&&socket?.readyState===WebSocket.OPEN&&
    edgePointer?.buttons===0&&edgeSide!==null&&pointerEdge()===edgeSide,
  show:()=>{showEdge('holding',20);report('progress',{message:`edge-dwell-start-${edgeSide}`});},
  hide:hideEdge,
  trigger:()=>{send({type:'space',direction:edgeSide});screen.focus();report('progress',{message:`edge-dwell-${edgeSide}`});
    showEdge('sent',100);edgeFlash=setTimeout(hideEdge,300);}
});
function disconnect() {
  if(pendingCursor){clearTimeout(pendingCursor.timer);pendingCursor.reject(Error('Disconnected before cursor update completed.'));pendingCursor=null;}
  edgeDwell.cancel();
  generation++; clearTimeout(retry); clearInterval(ping); clearInterval(diagnosticTimer);
  if (socket) { socket.onclose=null; socket.close(); socket=null; }
  if (decoder && decoder.state !== 'closed') decoder.close(); decoder=null;
  worklet?.port.postMessage({reset:true});
}
async function connect() {
  disconnect(); const own=generation; state('Checking Mac');
  requestedSize=viewportSize();
  const began=performance.now(), initialFrames=frames;
  let packets=0, videoPackets=0, configReported=false;
  report('connect-start',{secure:isSecureContext,webcodecs:'VideoDecoder' in window});
  if (!('VideoDecoder' in window)) { state('Unsupported browser','error','This browser needs WebCodecs H.264 decoding. Use current Chrome, Edge, or Safari 26+.'); return; }
  try {
    const response=await fetch('/api/status', {cache:'no-store'});
    if (response.redirected) { location.href='/login'; return; }
    const host=await response.json();
    if (own!==generation) return;
    if (!host.ready) { report('status-not-ready',{message:host.message}); state('Mac not ready','error',host.message); retry=setTimeout(connect,5000); return; }
    report('status-ready');
    state('Connecting');
    socket=new WebSocket(`${location.protocol==='https:'?'wss:':'ws:'}//${location.host}/stream?width=${requestedSize.width}&height=${requestedSize.height}`);
    socket.binaryType='arraybuffer';
    socket.onmessage=event => {
      if (own!==generation) return;
      try {
      packets++;
      const data=new Uint8Array(event.data);
      if (data[0]===2) videoPackets++;
      if (data[0]===1) {
        const message=JSON.parse(new TextDecoder().decode(data.subarray(1)));
        if(message.type==='cursor'&&pendingCursor?.id===message.id){
          clearTimeout(pendingCursor.timer);
          if(message.ok)pendingCursor.resolve();else pendingCursor.reject(Error('Host cursor update failed.'));
          pendingCursor=null;
        }
        if (message.type==='error' || (message.type==='status' && !message.ready)) { state('Mac not ready','error',message.message); return; }
        if (message.type==='config') {
          if (!configReported) {
            report('config',{codec:message.codec,width:message.width,height:message.height});configReported=true;
          }
          if (!decoder || decoder.state==='closed') decoder=new RemoteVideoDecoder({output(frame) {
            try {
              // Setting even an unchanged size clears/reallocates the canvas
              // and resets its drawing context. Do this only on transitions.
              if(canvas.width!==frame.displayWidth)canvas.width=frame.displayWidth;
              if(canvas.height!==frame.displayHeight)canvas.height=frame.displayHeight;
              context.drawImage(frame,0,0); frames++; lastFrame=performance.now();
              if (frames===initialFrames+1) report('first-frame',{width:frame.displayWidth,height:frame.displayHeight,elapsedMs:Math.round(performance.now()-began)});
              canvas.hidden=false; $('notice').hidden=true; state('Connected','connected');
            } finally { frame.close(); }
          }, report:(event,details)=>{if(own===generation) report(event,details);},
          error(error) { if(own!==generation) return; console.warn('Decoder:',error.message);
            report('decoder-error',{errorName:error.name,message:error.message});
            state('Video decoder error','error',`${error.name}: ${error.message}. Connection diagnostics recorded.`);
          }});
          decoder.configure(message);
        }
      } else if (data[0]===2) {
        decoder?.push(data);
      } else if (data[0]===3 && worklet && audioContext?.state==='running') {
        const pcm=data.slice(1).buffer; worklet.port.postMessage({pcm},[pcm]);
      }
      } catch(error) {
        report('client-error',{errorName:error.name,message:error.message,decoderState:decoder?.state});
        state('Video connection error','error',`${error.name}: ${error.message}. Connection diagnostics recorded.`);
      }
    };
    socket.onopen=()=>{ report('ws-open'); send({type:'cursor',hidden:cursorSettings.mode==='host',id:0}); ping=setInterval(()=>send({type:'ping'}),5000); screen.focus(); };
    socket.onclose=event=>{ if(own===generation) { report('ws-close',{code:event.code,packets,videoPackets,frames:frames-initialFrames}); state('Reconnecting'); retry=setTimeout(connect,1000); } };
    socket.onerror=()=>{report('ws-error');};
    diagnosticTimer=setInterval(()=>{
      if(own!==generation) return;
      report(frames===initialFrames?'stalled':'progress',{packets,videoPackets,frames:frames-initialFrames,
        decoderState:decoder?.state,queue:decoder?.decodeQueueSize,elapsedMs:Math.round(performance.now()-began)});
    },10000);
  } catch(error) { if(own===generation) { state('Reconnecting','connecting',String(error)); retry=setTimeout(connect,1000); } }
}

// Physical-key map preserves shortcuts and the Mac keyboard layout.
const keys={KeyA:0,KeyS:1,KeyD:2,KeyF:3,KeyH:4,KeyG:5,KeyZ:6,KeyX:7,KeyC:8,KeyV:9,KeyB:11,KeyQ:12,KeyW:13,KeyE:14,KeyR:15,KeyY:16,KeyT:17,
  Digit1:18,Digit2:19,Digit3:20,Digit4:21,Digit6:22,Digit5:23,Equal:24,Digit9:25,Digit7:26,Minus:27,Digit8:28,Digit0:29,BracketRight:30,KeyO:31,
  KeyU:32,BracketLeft:33,KeyI:34,KeyP:35,Enter:36,KeyL:37,KeyJ:38,Quote:39,KeyK:40,Semicolon:41,Backslash:42,Comma:43,Slash:44,KeyN:45,KeyM:46,
  Period:47,Tab:48,Space:49,Backquote:50,Backspace:51,Escape:53,MetaLeft:55,ShiftLeft:56,CapsLock:57,AltLeft:58,ControlLeft:59,ShiftRight:60,
  AltRight:61,ControlRight:62,MetaRight:54,F1:122,F2:120,F3:99,F4:118,F5:96,F6:97,F7:98,F8:100,F9:101,F10:109,F11:103,F12:111,
  Home:115,PageUp:116,Delete:117,End:119,PageDown:121,ArrowLeft:123,ArrowRight:124,ArrowDown:125,ArrowUp:126};
const modifiers=e=>({meta:e.metaKey,ctrl:e.ctrlKey,alt:e.altKey,shift:e.shiftKey});
const spaceShortcut=makeSpaceShortcut(direction=>send({type:'space',direction}));
function key(e,down) {
  if(e.target instanceof HTMLButtonElement) return;
  if(spaceShortcut.handle(e,down)) return;
  if(keys[e.code]!==undefined) { e.preventDefault(); send({type:'key',code:keys[e.code],down,...modifiers(e)}); }
}
screen.addEventListener('keydown',e=>key(e,true)); screen.addEventListener('keyup',e=>key(e,false));
window.addEventListener('blur',()=>{spaceShortcut.reset();edgeDwell.cancel();edgePointer=null;send({type:'release'});});
document.addEventListener('visibilitychange',()=>{ if(document.hidden) {spaceShortcut.reset();edgeDwell.cancel();edgePointer=null;send({type:'release'});} });
function point(e) {
  return normalizedPoint(canvas.getBoundingClientRect(),canvas.width,canvas.height,e.clientX,e.clientY);
}
for(const [name,action] of [['pointerdown','down'],['pointerup','up'],['pointermove','move']]) screen.addEventListener(name,e=>{
  if(canvas.hidden) return; e.preventDefault(); screen.focus();
  if(action==='down') screen.setPointerCapture(e.pointerId);
  send({type:'pointer',action,button:e.button,...point(e),...modifiers(e)});
});
// Capture hover over the whole viewer, including the exact viewport boundary.
for(const name of ['pointermove','pointerdown','pointerup']) document.addEventListener(name,e=>{
  if(e.pointerType==='mouse'){
    edgePointer={x:e.clientX,buttons:e.buttons};const nextSide=pointerEdge();
    if(nextSide!==edgeSide){edgeDwell.update(false);edgeSide=nextSide;}
    edgeDwell.update(edgeSide!==null);
  }
  else edgeDwell.cancel();
},{capture:true,passive:true});
screen.addEventListener('pointerleave',()=>{edgePointer=null;edgeDwell.update(false);});
screen.addEventListener('pointercancel',()=>{edgePointer=null;edgeDwell.cancel();send({type:'release'});});
screen.addEventListener('contextmenu',e=>e.preventDefault());
screen.addEventListener('wheel',e=>{e.preventDefault(); send({type:'scroll',dx:e.deltaX*(e.deltaMode?16:1),dy:e.deltaY*(e.deltaMode?16:1)});},{passive:false});
$('previous').onclick=()=>{send({type:'space',direction:'left'});screen.focus();};
$('next').onclick=()=>{send({type:'space',direction:'right'});screen.focus();};
$('mission').onclick=()=>{send({type:'space',direction:'mission'});screen.focus();};
$('reconnect').onclick=connect;
$('audio').onclick=async()=>{
  try {
    if(!audioContext) {
      audioContext=new AudioContext({sampleRate:48000,latencyHint:'interactive'});
      await audioContext.audioWorklet.addModule('/assets/audio.js');
      worklet=new AudioWorkletNode(audioContext,'remote-audio',{outputChannelCount:[2]});worklet.connect(audioContext.destination);
      await audioContext.resume();$('audio').textContent='Mute audio';return;
    }
    if(audioContext.state==='running') {await audioContext.suspend();$('audio').textContent='Enable audio';}
    else {await audioContext.resume();$('audio').textContent='Mute audio';}
  } catch(error) {$('audio').textContent='Audio unavailable';console.warn(error);}
};
$('fullscreen').onclick=async()=>{
  try {await document.documentElement.requestFullscreen();
    let locked=false; try { if(navigator.keyboard?.lock) {await navigator.keyboard.lock(['Escape']);locked=true;} } catch {}
    $('fullscreen-hint').textContent=locked?'Hold Escape to exit fullscreen':'Press Escape to exit fullscreen (browser does not support keyboard lock)';
    $('fullscreen-hint').hidden=false;setTimeout(()=>$('fullscreen-hint').hidden=true,4000);screen.focus();
  } catch(error) {state('Fullscreen unavailable','error',error.message);}
};
document.addEventListener('fullscreenchange',()=>{edgeDwell.cancel();edgePointer=null;if(!document.fullscreenElement) {navigator.keyboard?.unlock?.();$('fullscreen-hint').hidden=true;}});
fullscreenMedia.addEventListener('change',()=>{edgeDwell.cancel();edgePointer=null;});
// Fullscreen/window-size changes request a real display, never object-fit:fill.
new ResizeObserver(()=>{
  clearTimeout(resizeTimer);
  resizeTimer=setTimeout(()=>{
    const next=viewportSize();
    if(requestedSize&&(next.width!==requestedSize.width||next.height!==requestedSize.height))connect();
  },600);
}).observe(screen);
window.addEventListener('beforeunload',()=>{clearTimeout(resizeTimer);send({type:'release'});disconnect();});
connect();
