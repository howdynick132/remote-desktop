import RFB from "/novnc/core/rfb.js";
import { createGaming, preloadGaming } from './gaming.js';
import { SessionPolicy } from './session-policy.js';
import { setupCursorSettings } from './cursor-toggle.js';
import { setupMicrophone } from './microphone.js';
import { TopEdge } from './top-edge.js';

const screen=document.getElementById('screen'), status=document.getElementById('status');
const modeLabel=document.getElementById('connection-mode');
const retryButton=document.getElementById('reconnect'), cadButton=document.getElementById('cad');
const fullscreenButton=document.getElementById('fullscreen'), fullscreenHint=document.getElementById('fullscreen-hint');
const statsPanel=document.getElementById('stream-stats');
const controllerLabel=document.createElement('span');
controllerLabel.id='controller-status';controllerLabel.hidden=true;
controllerLabel.title='Connect a controller to this device and press a button. Keep this tab focused. Standard Xbox/PlayStation layouts are forwarded as an Xbox controller; rumble is not forwarded.';
document.querySelector('header .controls').prepend(controllerLabel);
const policy=new SessionPolicy();
const videoOnly=new URLSearchParams(location.search).has('video-only');
let hintTimer, fullscreenBusy=false, rfb, retries=0, reconnectTimer;
let lastInputAt=0, lastFrameHash='', lastFrameChangeAt=0, staleReported=false;
let gaming, gamingLayer, preparing=false, gamingEpoch=0, lastGamingInput=0;
let stopping, polling=false, latestState={}, pendingCad=false;
const openedAt=Date.now();
let nextHeartbeat=0;
let preparedAt=0;
const clientId=crypto.randomUUID();
const micButton=document.createElement('button');
micButton.id='microphone';micButton.type='button';
document.getElementById('audio').after(micButton);
const microphone=setupMicrophone({button:micButton,clientId,notify:showFullscreenHint});
let heartbeating=false, nextVideoRetry=0;
let bridgeRevision=null;
const recoveries=[];
const taskViewButton=document.createElement('button');
taskViewButton.id='task-view';taskViewButton.type='button';taskViewButton.textContent='Task View';
taskViewButton.title='Show all open Windows apps (Win+Tab)';
document.getElementById('cursor-settings').before(taskViewButton);
let taskViewBusy=false;
async function openTaskView(){
  if(taskViewBusy||!gaming?.frames)return;
  taskViewBusy=true;taskViewButton.disabled=true;
  try{gaming.prepareTaskView();await action('task-view');}
  catch(error){showFullscreenHint('Task View: '+error.message);}
  finally{taskViewBusy=false;taskViewButton.disabled=!gaming?.frames;if(gaming?.frames)gamingLayer?.focus({preventScroll:true});}
}
const topEdge=new TopEdge(openTaskView,{canOpen:()=>!gaming?.mouseState().captureRequired});
taskViewButton.disabled=true;
taskViewButton.addEventListener('click',()=>void openTaskView());
const cursorSettings=setupCursorSettings({screen,button:document.getElementById('cursor-settings'),
  onChange:async mode=>{if(gaming)gaming.setHostCursorHidden(mode==='host');},
  refocus:()=>{if(gaming)gamingLayer?.focus({preventScroll:true});else rfb?.focus();}});

async function requestJson(url,options={},timeout=4000){
  const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),timeout);
  try{
    const response=await fetch(url,{...options,signal:abort.signal});
    const revision=response.headers.get('X-Bridge-Revision');
    if(revision&&bridgeRevision&&revision!==bridgeRevision){
      location.reload();throw new Error('Bridge updated; reconnecting');
    }
    if(revision)bridgeRevision=revision;
    if(response.redirected && new URL(response.url).pathname==='/login'){
      location.assign('/login');throw new Error('Bridge password session expired');
    }
    if(!response.ok)throw new Error((await response.text()).slice(0,200));
    return await response.json();
  }finally{clearTimeout(timer);}
}

function endpoint(){return `${location.protocol==='https:'?'wss':'ws'}://${location.host}/websockify`;}
function setStatus(text,state){status.textContent=text; status.dataset.state=state;}
function controls(active){for(const id of ['mouse','audio','stats-toggle'])document.getElementById(id).hidden=!active;controllerLabel.hidden=!active;microphone.setAvailable(active);taskViewButton.disabled=!active;topEdge.setEnabled(active);}
function needsRecovery(state=latestState){
  // Skip the slower renderer during a normal warm reconnect, but retain it
  // for protected desktops, real host loss, or repeated media incompatibility.
  return !state.host_ready||!state.unlocked||policy.pauseUntil>Date.now()||policy.failures>=2;
}
function connect(){
  if(gaming || preparing || videoOnly || document.hidden)return;
  clearTimeout(reconnectTimer);
  const previous=rfb;rfb=null;previous?.disconnect();
  modeLabel.textContent='Login / recovery';
  setStatus('Connecting','connecting');
  const instance=new RFB(screen,endpoint());rfb=instance;
  instance.scaleViewport=true;instance.resizeSession=false;instance.focusOnClick=true;
  instance.addEventListener('connect',()=>{
    retries=0;
    if(!gaming && !preparing){setStatus('Connected','connected');instance.focus();}
    if(pendingCad){pendingCad=false;instance.sendCtrlAltDel();instance.focus();}
  });
  instance.addEventListener('disconnect',()=>{
    if(rfb!==instance)return;
    rfb=null;
    // Login can take arbitrarily long; never permanently abandon recovery.
    if(!gaming && !preparing){
      setStatus('Reconnecting','connecting');
      reconnectTimer=setTimeout(connect,Math.min(5000,1000+retries++*250));
    }
  });
}
async function action(operation,body={}){
  return requestJson('/api/bridge/'+operation,{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({...body,client_id:clientId})},
    operation==='start'?70000:4000);
}
async function stopGaming(reason,failed=false,release=true){
  microphone.setAvailable(false);
  topEdge.setEnabled(false);taskViewButton.disabled=true;
  if(stopping)return stopping;
  recoveries.push({at:Date.now(),reason,release});
  if(recoveries.length>20)recoveries.shift();
  gamingEpoch++;
  if(failed)policy.failed();
  lastInputAt=0;lastFrameHash='';staleReported=false;
  const old=gaming;gaming=null;
  // Mark preparing until cleanup completes, so another start cannot overlap.
  preparing=true;
  const layer=gamingLayer;gamingLayer=null;
  stopping=(async()=>{
    try{
      // A lost signaling socket can leave upstream close() waiting. Local
      // cleanup is bounded; it must not prevent the next connection attempt.
      await Promise.race([old?.stop().catch(()=>{}),new Promise(resolve=>setTimeout(resolve,2000))]);
      layer?.remove();
      if(release)await action('stop').catch(()=>{});
    }finally{
      preparing=false;controls(false);statsPanel.hidden=true;
      status.title=reason;setStatus(reason,'connecting');
      if(!videoOnly&&needsRecovery())connect();
    }
  })();
  try{await stopping;}finally{stopping=null;}
}
async function startGaming(){
  if(gaming || preparing || stopping || document.hidden)return;
  const epoch=++gamingEpoch;
  preparing=true;modeLabel.textContent='Fast desktop';
  setStatus(latestState.host_ready?'Connecting to ready desktop':'Preparing 1080p60','connecting');
  // Fetch/parse media modules while the native display/encoder prepares.
  // Catch here as well so a failed preload cannot create an unhandled rejection.
  preloadGaming().catch(()=>{});
  try{
    const ready=await action('start');
    if(epoch===gamingEpoch&&ready.host_ready)setStatus('Connecting to ready desktop','connecting');
    ready.client_id=clientId;
    if(epoch!==gamingEpoch)return;
    const layer=document.createElement('div');layer.className='gaming-layer';
    gamingLayer=layer;layer.style.visibility='hidden';screen.appendChild(layer);
    const candidate=await createGaming(layer,ready,{
      controller(state){
        if(epoch!==gamingEpoch)return;
        controllerLabel.textContent=state.blocked?'Controller: browser blocked':state.paused?'Controller: paused':
          !state.ready?'Controller: connecting':state.count?`Controller: ${state.count} connected`:
          state.unsupported?'Controller: use standard mode':'Controller: press a button';
      },
      frame(){
        if(epoch!==gamingEpoch || !gamingLayer)return;
        layer.style.visibility='visible';clearTimeout(reconnectTimer);
        const previous=rfb;rfb=null;previous?.disconnect();
        layer.focus({preventScroll:true});
        preparing=false;policy.succeeded();
        modeLabel.textContent='Fast desktop';setStatus('Connected · 1080p','connected');
        status.title='';controls(true);
      },
      status(text){if(epoch===gamingEpoch && !gaming?.frames)setStatus(text.replace('Using transport:','Connecting'),'connecting');},
      error(reason){if(epoch===gamingEpoch && !stopping)void stopGaming(reason,true,false);}
    });
    if(epoch!==gamingEpoch){await candidate.stop();return;}
    gaming=candidate;lastGamingInput=0;
    try{candidate.setHostCursorHidden(cursorSettings.mode==='host');}
    catch{await cursorSettings.select('none');}
    preparedAt=Date.now();
  }catch(error){if(epoch===gamingEpoch)await stopGaming('Fast desktop retry: '+error.message,true,false);}
}
window.bridgeDiagnostics=()=>({revision:bridgeRevision,microphone:microphone.active,frames:gaming?.frames || 0,presentedFps:gaming?.fps || 0,stats:gaming?.stats(),mouse:gaming?.mouseState(),cursor:gaming?.cursorState?.(),controller:gaming?.controllerState?.(),
  mode:gaming?.frames?'fast':preparing?'preparing':'recovery',failures:policy.failures,
  recoveries:[...recoveries],performanceTimeline:gaming?.performanceTimeline?.(),
  state:latestState,rfbConnected:!!rfb?._rfbConnectionState && rfb._rfbConnectionState==='connected'});
async function poll(){
  if(polling)return;
  polling=true;
  try{
    const state=await requestJson('/api/bridge/state',{cache:'no-store'});latestState=state;policy.observe(state);
    if((gaming || preparing) && state.available && !state.unlocked && !stopping)
      await stopGaming('Windows login / protected desktop');
    if((gaming || preparing) && !stopping){
      if(gaming?.frames){
        const data=gaming.stats(),fps=gaming.fps || data.transport?.webrtcFps;
        if(fps)setStatus('Connected · 1080p · '+Math.round(fps)+' FPS','connected');
        if(!statsPanel.hidden)statsPanel.textContent=`1080p · ${fps?.toFixed(1) || '60 target'} FPS · ${data.videoCodec || 'H264'}\n${data.videoPipeline || ''}\nRecent interval (signals are clues, not a root-cause verdict):\n${JSON.stringify(data.health || {},null,2)}\n${JSON.stringify(data.transport || {},null,2)}`;
      }
      if(state.phase==='recovery' && gaming && Date.now()-preparedAt>1500)
        await stopGaming(state.reason,true,false);
    }else if(!stopping && policy.canStart(state,!document.hidden)){
      void startGaming();
    }else if(!rfb && !videoOnly && !document.hidden && needsRecovery(state) &&
      (state.available || !state.enabled || Date.now()-openedAt>3000)){
      connect();status.title=state.reason || '';
    }
  }catch(error){
    // A failed control request does not imply a failed video connection.
    // Heartbeats and renderer recovery run independently of this status poll.
    if(!gaming && !preparing && !rfb && !videoOnly && Date.now()-openedAt>3000)connect();
    status.title=error.message;
  }finally{polling=false;}
}
async function heartbeat(){
  if(heartbeating || stopping || !(gaming || preparing) || Date.now()<nextHeartbeat)return;
  heartbeating=true;nextHeartbeat=Date.now()+1000;
  try{
    const input=gaming?.inputAt || 0;
    await action('heartbeat',{presented:!!gaming?.frames,frame_count:gaming?.frames || 0,
      visible:!document.hidden,input:input>lastGamingInput,health:gaming?.health?.()});
    lastGamingInput=input;
  }catch(error){status.title='Retrying connection check: '+error.message;}
  finally{heartbeating=false;}
}
// No rendered frames is a media problem: retry the renderer on the same
// display lease, rather than restoring/reapplying both physical monitors.
setInterval(()=>{
  void heartbeat();
  if(gaming && !stopping && !document.hidden && Date.now()>=nextVideoRetry){
    const age=Date.now()-(gaming.lastFrame || preparedAt);
    if(age>(gaming.frames?12000:60000)){
      nextVideoRetry=Date.now()+2000;
      void stopGaming('Video stalled; reconnecting',true,false);
    }
  }
},500);
cadButton.addEventListener('click',async()=>{
  lastInputAt=Date.now();
  if(gaming || preparing){
    policy.pauseUntil=Date.now()+8000;pendingCad=true;
    await stopGaming('Opening Windows login controls');
  }else if(rfb){rfb.sendCtrlAltDel();rfb.focus();}
  else{pendingCad=true;connect();}
});
retryButton.addEventListener('click',async()=>{
  if(gaming || preparing)await stopGaming('Reconnecting',false,false);
  else{
    clearTimeout(reconnectTimer);
    const previous=rfb;rfb=null;previous?.disconnect();retries=0;
  }
  policy.retry();
  await poll();
});
document.getElementById('mouse').addEventListener('click',()=>gaming?.mouse().catch(error=>showFullscreenHint(error.message)));
document.getElementById('audio').addEventListener('click',()=>gaming?.audio());
document.getElementById('stats-toggle').addEventListener('click',()=>{statsPanel.hidden=!statsPanel.hidden;});
document.addEventListener('visibilitychange',()=>{if(!document.hidden){policy.retry();void poll();}});
// Reload/navigation closes the signaling socket, but must not race a new
// page's start with an old keepalive stop. Abandoned pages expire server-side.
setInterval(poll,500);
void poll();

function showFullscreenHint(text) {
  clearTimeout(hintTimer);
  fullscreenHint.textContent = text;
  fullscreenHint.hidden = false;
  hintTimer = setTimeout(() => { fullscreenHint.hidden = true; }, 6000);
}

fullscreenButton.disabled = !document.fullscreenEnabled;
if (!document.fullscreenEnabled) fullscreenButton.title = "Fullscreen is unavailable in this browser or embedded page.";
fullscreenButton.addEventListener("click", async () => {
  if (fullscreenBusy) return;
  fullscreenBusy = true;
  try {
    if (document.fullscreenElement) {
      await document.exitFullscreen();
      return;
    }
    await document.documentElement.requestFullscreen({ navigationUI: "hide" });
    let locked = false;
    // Browser-supported Keyboard Lock supplies the built-in hold-Escape
    // safety exit. JS cannot suppress fullscreen Escape on other browsers.
    if (navigator.keyboard?.lock) {
      try {
        await navigator.keyboard.lock(["Escape"]);
        locked = !!document.fullscreenElement;
        if (!locked) navigator.keyboard.unlock();
      } catch { /* Permission denied: ordinary fullscreen still works. */ }
    }
    if (document.fullscreenElement) {
      showFullscreenHint(locked ? "Hold Escape for 2 seconds to exit fullscreen." : "Press Escape to exit. Hold-Escape needs Keyboard Lock support and permission (Chrome/Edge).");
      if(gaming)gamingLayer?.focus({preventScroll:true});
      else rfb?.focus();
    }
  } catch {
    showFullscreenHint("Fullscreen was blocked by your browser. Try opening this page directly.");
  } finally {
    fullscreenBusy = false;
  }
});
document.addEventListener("fullscreenchange", () => {
  fullscreenButton.textContent = document.fullscreenElement ? "Exit fullscreen" : "Fullscreen";
  if (!document.fullscreenElement) {
    navigator.keyboard?.unlock?.();
    clearTimeout(hintTimer);
    fullscreenHint.hidden = true;
  }
});
["keydown", "mousedown", "touchstart"].forEach(type => screen.addEventListener(type, () => { if(!gaming && !preparing) {lastInputAt = Date.now(); staleReported = false;} }));

function frameHash() {
  const canvas = screen.querySelector("canvas");
  if (!canvas || !canvas.width || !canvas.height) return "";
  // Sample the whole image, not just the usually-static top-left corner.
  // Read back only a tiny dedicated canvas; don't change noVNC's GPU canvas.
  probeContext.drawImage(canvas, 0, 0, probe.width, probe.height);
  const pixels = probeContext.getImageData(0, 0, probe.width, probe.height).data;
  let hash = 2166136261;
  for (const byte of pixels) hash = Math.imul(hash ^ byte, 16777619);
  return String(hash >>> 0);
}
const probe = document.createElement("canvas");
probe.width = 32;
probe.height = 18;
const probeContext = probe.getContext("2d", { willReadFrequently: true });
setInterval(() => {
  if(gaming || preparing || videoOnly)return;
  const now = Date.now();
  const current = frameHash();
  if (current && current !== lastFrameHash) {
    lastFrameHash = current;
    lastFrameChangeAt = now;
    staleReported = false;
  }
  if (!staleReported && lastInputAt && now - lastInputAt > 5000 && lastFrameChangeAt < lastInputAt) {
    staleReported = true;
    fetch("/api/diagnostic", { method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({reason:"no canvas change five seconds after input"}) }).catch(() => {});
  }
}, 500);
