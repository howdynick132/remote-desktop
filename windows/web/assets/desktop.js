import { createGaming, preloadGaming } from './gaming.js';
import { SessionPolicy } from './session-policy.js';
import { setupCursorSettings } from './cursor-toggle.js';
import { setupMicrophone } from './microphone.js';
import { TopEdge } from './top-edge.js';

const screen=document.getElementById('screen'), status=document.getElementById('status');
const statusMessage=document.getElementById('status-message'), statusFps=document.getElementById('status-fps');
const videoNotice=document.getElementById('video-notice');
const modeLabel=document.getElementById('connection-mode');
const retryButton=document.getElementById('reconnect'), cadButton=document.getElementById('cad');
const fullscreenButton=document.getElementById('fullscreen'), fullscreenHint=document.getElementById('fullscreen-hint');
const statsPanel=document.getElementById('stream-stats'), statsToggle=document.getElementById('stats-toggle');
const settingsDrawer=document.getElementById('settings');
const settingsButton=document.getElementById('settings-button');
const fullscreenSettings=document.getElementById('fullscreen-settings');
const canSendInput=()=>!settingsDrawer.open;
const resolutionControl=document.getElementById('resolution');
const latencyControl=document.getElementById('latency');
const connectionSummary=document.getElementById('connection-summary');
let savedStreamSettings;
try{savedStreamSettings=JSON.parse(sessionStorage.getItem('remote-stream-settings'));}catch{}
const streamSettings={
  resolution:savedStreamSettings?.resolution==='720'?'720':'1080',
  latency:savedStreamSettings?.latency==='smooth'?'smooth':'low',
};
const controllerLabel=document.createElement('span');
controllerLabel.id='controller-status';controllerLabel.hidden=true;
controllerLabel.title='Connect a controller to this device and press a button. Keep this tab focused. Standard Xbox/PlayStation layouts are forwarded as an Xbox controller; rumble is not forwarded.';
connectionSummary.after(controllerLabel);
const policy=new SessionPolicy();
const videoOnly=new URLSearchParams(location.search).has('video-only');
let hintTimer, fullscreenBusy=false, keyboardLocked=false, rfb, retries=0, reconnectTimer;
let loadingVnc=false, vncLoadFailed=false, vncStartedAt=0, vncConnectedAt=0, vncVisible=false;
let emptyVncSince=0, retriedVncImage=false;
let vncProblem='', fastProblem='', stateProblem='';
let fastImageSeen=false, fastBlackSince=0;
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
const microphone=setupMicrophone({button:micButton,clientId,notify:showFullscreenHint,canSendInput});
let nextVideoRetry=0;
let bridgeRevision=null;
const recoveries=[];
const taskViewButton=document.createElement('button');
taskViewButton.id='task-view';taskViewButton.type='button';taskViewButton.textContent='Task View';
taskViewButton.title='Show all open Windows apps (Win+Tab)';
document.getElementById('cursor-settings').before(taskViewButton);
let taskViewBusy=false;
async function openTaskView(){
  if(!canSendInput()||taskViewBusy||!gaming?.frames)return;
  taskViewBusy=true;taskViewButton.disabled=true;
  try{gaming.prepareTaskView();await action('task-view');}
  catch(error){showFullscreenHint('Task View: '+error.message);}
  finally{taskViewBusy=false;taskViewButton.disabled=!gaming?.frames;if(canSendInput()&&gaming?.frames)gamingLayer?.focus({preventScroll:true});}
}
const topEdge=new TopEdge(openTaskView,{canOpen:()=>canSendInput()&&!gaming?.mouseState().captureRequired});
taskViewButton.disabled=true;
taskViewButton.addEventListener('click',()=>{
  closeSettings();
  void openTaskView();
});
const cursorButton=document.getElementById('cursor-settings');
const cursorSettings=setupCursorSettings({screen,button:cursorButton,
  onChange:(mode,previous)=>{
    rfb?.setCursorMode(mode);
    if((mode==='host')===(previous==='host'))return;
    // Drop the old renderer before committing a different capture policy.
    if(gamingLayer)gamingLayer.hidden=true;
    if(gaming||preparing)void stopGaming('Applying cursor setting',false,false);
    if(rfb){
      const old=rfb;rfb=null;
      old.retire();
      setTimeout(()=>void connect(),0);
    }
  },
  refocus:()=>{
    if(!canSendInput())return;
    if(gaming)gamingLayer?.focus({preventScroll:true});
    else rfb?.focus();
  }});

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
    if(!response.ok){
      const message=(await response.text()).slice(0,200);
      const error=new Error(message);
      if(url==='/api/bridge/start'&&response.status===503)error.bridgeMessage=message;
      throw error;
    }
    return await response.json();
  }finally{clearTimeout(timer);}
}

function endpoint(){
  const cursor=cursorSettings.mode==='host'?'hidden':'visible';
  return `${location.protocol==='https:'?'wss':'ws'}://${location.host}/websockify?cursor=${cursor}`;
}
function setStatus(text,state,fps=''){
  if(statusMessage.textContent!==text)statusMessage.textContent=text;
  if(statusFps.textContent!==fps)statusFps.textContent=fps;
  if(status.dataset.state!==state)status.dataset.state=state;
}
function showVideoNotice(){
  const issues=[latestState.video_issue || fastProblem, latestState.vnc_issue || vncProblem, stateProblem];
  videoNotice.textContent=issues.filter(Boolean).join(' · ');
  videoNotice.hidden=!videoNotice.textContent||!!gaming?.frames;
}
function reportVideoIssue(code){
  fetch('/api/diagnostic',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({code})}).catch(()=>{});
}
function controls(active){for(const id of ['mouse','audio','stats-toggle'])document.getElementById(id).hidden=!active;controllerLabel.hidden=!active;microphone.setAvailable(active);taskViewButton.disabled=!active;topEdge.setEnabled(active);}
function needsRecovery(state=latestState){
  // Skip the slower renderer during a normal warm reconnect, but retain it
  // for protected desktops, real host loss, or media incompatibility.
  return cursorSettings.mode==='host'||
    !state.host_ready||!state.unlocked||policy.pauseUntil>Date.now()||policy.failures>0;
}
async function connect(){
  if(gaming || preparing || loadingVnc || vncLoadFailed || document.hidden ||
    (videoOnly && cursorSettings.mode!=='host'))return;
  clearTimeout(reconnectTimer);
  const previous=rfb;rfb=null;previous?.disconnect();
  vncConnectedAt=0;vncVisible=false;emptyVncSince=0;lastFrameHash='';lastInputAt=0;
  loadingVnc=true;
  try{
    const {default:RFB}=await import('./recovery-rfb.js');
    if(gaming || preparing || document.hidden)return;
    connectVnc(RFB);
  }catch{
    vncLoadFailed=true;vncProblem='VNC viewer failed to load. Check the noVNC installation.';
    reportVideoIssue('vnc_assets');
    if(!gaming&&!preparing)setStatus('VNC viewer unavailable','error');
    showVideoNotice();
  }finally{loadingVnc=false;}
}
function connectVnc(RFB){
  modeLabel.textContent='Login / recovery';
  setStatus('Connecting to VNC','connecting');
  vncStartedAt=Date.now();
  const instance=new RFB(screen,endpoint());rfb=instance;
  instance.setCursorMode(cursorSettings.mode);
  instance.setInputPaused(!canSendInput());
  instance.scaleViewport=true;instance.resizeSession=false;instance.focusOnClick=true;
  instance.addEventListener('connect',()=>{
    if(rfb!==instance)return;
    retries=0;
    vncConnectedAt=Date.now();
    if(!gaming && !preparing){
      setStatus('Waiting for VNC image','connecting');
      if(canSendInput()&&cursorButton.getAttribute('aria-expanded')!=='true')instance.focus();
    }
    sendPendingCad();
  });
  instance.addEventListener('disconnect',()=>{
    if(rfb!==instance)return;
    rfb=null;
    // Login can take arbitrarily long; never permanently abandon recovery.
    if(!gaming && !preparing){
      vncProblem='VNC browser connection closed; retrying.';
      showVideoNotice();
      setStatus('Reconnecting to VNC','connecting');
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
  if(failed){policy.failed();fastProblem=reason;showVideoNotice();}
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
      preparing=false;controls(false);setStatsVisible(false);
      setStatus(reason,failed?'error':'connecting');
      // Keep an existing recovery canvas visible while retrying fast video.
      if(vncVisible&&rfb)setStatus('Connected · VNC','connected');
      if(!rfb&&needsRecovery())void connect();
    }
  })();
  try{await stopping;}finally{stopping=null;}
}
async function startGaming(){
  const hidden=cursorSettings.mode==='host';
  if(gaming || preparing || stopping || document.hidden || (hidden&&!latestState.fast_cursor_exclusion))return;
  const epoch=++gamingEpoch;
  fastImageSeen=false;fastBlackSince=0;
  preparing=true;modeLabel.textContent='Fast desktop';
  setStatus(latestState.host_ready?'Connecting to ready desktop':'Preparing Fast Desktop','connecting');
  // Fetch/parse media modules while the native display/encoder prepares.
  // Catch here as well so a failed preload cannot create an unhandled rejection.
  preloadGaming().catch(()=>{});
  try{
    const ready=await action('start',{host_cursor_hidden:hidden});
    if(epoch===gamingEpoch&&ready.host_ready)setStatus('Connecting to ready desktop','connecting');
    ready.client_id=clientId;
    if(epoch!==gamingEpoch)return;
    if((ready.host_cursor_hidden===true)!==hidden){
      await stopGaming('Capture did not confirm the requested cursor setting',true,false);
      return;
    }
    const layer=document.createElement('div');layer.className='gaming-layer';
    gamingLayer=layer;layer.style.visibility='hidden';screen.appendChild(layer);
    const candidate=await createGaming(layer,ready,{
      ...streamSettings,
      canSendInput,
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
        vncVisible=false;fastProblem='';showVideoNotice();
        if(!settingsDrawer.open&&cursorButton.getAttribute('aria-expanded')!=='true')layer.focus({preventScroll:true});
        preparing=false;policy.succeeded();
        modeLabel.textContent='Fast Desktop';setStatus('Connected · '+streamSettings.resolution+'p','connected');
        status.title='';controls(true);
      },
      status(text){if(epoch===gamingEpoch && !gaming?.frames)setStatus(text.replace('Using transport:','Connecting'),'connecting');},
      error(_reason,code='fast_decode'){
        if(epoch!==gamingEpoch || stopping)return;
        reportVideoIssue(code);
        void stopGaming(code==='fast_signal'?'Fast desktop signaling disconnected':
          'Fast desktop video transport or browser decoding failed',true,false);
      }
    });
    if(epoch!==gamingEpoch){await candidate.stop();return;}
    gaming=candidate;lastGamingInput=0;
    preparedAt=Date.now();
  }catch(error){
    if(epoch!==gamingEpoch)return;
    const reason=error.bridgeMessage || (error.code==='fast_assets'?
      'Fast desktop browser assets failed to load':'Fast desktop could not start');
    if(error.code==='fast_assets')reportVideoIssue(error.code);
    await stopGaming(reason,true,false);
  }
}
window.bridgeDiagnostics=()=>({revision:bridgeRevision,microphone:microphone.active,frames:gaming?.frames || 0,presentedFps:gaming?.fps || 0,stats:gaming?.stats(),mouse:gaming?.mouseState(),controller:gaming?.controllerState?.(),
  mode:gaming?.frames?'fast':preparing?'preparing':'recovery',failures:policy.failures,
  recoveries:[...recoveries],performanceTimeline:gaming?.performanceTimeline?.(),
  state:latestState,rfbConnected:!!rfb?._rfbConnectionState && rfb._rfbConnectionState==='connected'});
async function poll(){
  const active=(gaming || preparing) && !stopping;
  if(polling || (active && Date.now()<nextHeartbeat))return;
  polling=true;
  try{
    let state;
    if(active){
      const renderer=gaming,input=renderer?.inputAt || 0;
      nextHeartbeat=Date.now()+1000;
      try{
        const reply=await action('heartbeat',{presented:!!renderer?.frames,frame_count:renderer?.frames || 0,
          visible:!document.hidden,input:input>lastGamingInput,health:renderer?.health?.()});
        if(renderer===gaming)lastGamingInput=input;
        state=reply.state;
      }catch(error){status.title='Retrying connection check: '+error.message;}
    }
    // Handles recovery and older gateway builds that reply with only {ok:true}.
    state ??= await requestJson('/api/bridge/state',{cache:'no-store'});
    latestState=state;policy.observe(state);
    stateProblem='';showVideoNotice();
    if((gaming || preparing) && state.available && !state.unlocked && !stopping)
      await stopGaming('Windows login / protected desktop');
    if((gaming || preparing) && !stopping){
      if(gaming?.frames){
        const data=(!statsPanel.hidden || !gaming.fps)?gaming.stats():null;
        const fps=gaming.fps || data?.transport?.webrtcFps;
        if(fps)setStatus('Connected · '+streamSettings.resolution+'p','connected',' · '+Math.round(fps)+' FPS');
        if(!statsPanel.hidden)statsPanel.textContent=`${streamSettings.resolution}p · ${fps?.toFixed(1) || '60 target'} FPS · ${data.videoCodec || 'H264'}\n${data.videoPipeline || ''}\n${JSON.stringify(data.health || {},null,2)}\n${JSON.stringify(data.transport || {},null,2)}`;
      }
      if(state.phase==='recovery' && gaming && Date.now()-preparedAt>1500)
        await stopGaming(state.reason,true,false);
    }else if(!stopping && (cursorSettings.mode!=='host'||state.fast_cursor_exclusion) && policy.canStart(state,!document.hidden)){
      void startGaming();
    }else if(!rfb && !document.hidden && needsRecovery(state) &&
      (state.available || !state.enabled || Date.now()-openedAt>3000)){
      void connect();
    }
  }catch{
    // A failed control request does not imply a failed video connection.
    // Heartbeats and renderer recovery run independently of this status poll.
    if(!gaming && !preparing && !rfb && Date.now()-openedAt>3000)void connect();
    stateProblem='Could not check the host video state.';showVideoNotice();
  }finally{polling=false;}
}
// No rendered frames is a media problem: retry the renderer on the same
// display lease, rather than restoring/reapplying both physical monitors.
setInterval(()=>{
  if(gaming && !stopping && !document.hidden && Date.now()>=nextVideoRetry){
    const now=Date.now(),age=now-(gaming.lastFrame || preparedAt);
    if(age>(gaming.frames?12000:25000)){
      nextVideoRetry=now+2000;
      reportVideoIssue(gaming.frames?'fast_stalled':'fast_no_frame');
      void stopGaming(gaming.frames?'Fast desktop video stopped delivering frames':
        'Fast desktop timed out waiting for its first video frame',true,false);
    }else if(gaming.frames && !fastImageSeen && age<2000){
      const surface=gamingLayer?.querySelector('.video-stream, video, canvas');
      const frame=probeFrame(surface);
      if(frame?.visible)fastImageSeen=true;
      else if(frame){
        fastBlackSince ||= now;
        if(now-fastBlackSince>8000){
          reportVideoIssue('fast_black');
          void stopGaming('Fast desktop is receiving only black frames',true,false);
        }
      }
    }
  }
},500);
function sendPendingCad(){
  if(!pendingCad||!canSendInput()||!rfb||!vncConnectedAt)return;
  pendingCad=false;
  rfb.sendCtrlAltDel();
  rfb.focus();
}
cadButton.addEventListener('click',async()=>{
  closeSettings();
  lastInputAt=Date.now();
  pendingCad=true;
  if(gaming || preparing){
    policy.pauseUntil=Date.now()+8000;
    await stopGaming('Opening Windows login controls');
  }else{
    sendPendingCad();
    if(!rfb)void connect();
  }
});
async function reconnect(){
  if(vncLoadFailed){location.reload();return;}
  if(gaming || preparing)await stopGaming('Reconnecting',false,false);
  else{
    clearTimeout(reconnectTimer);
    const previous=rfb;rfb=null;previous?.disconnect();retries=0;retriedVncImage=false;
  }
  policy.retry();
  await poll();
}
retryButton.addEventListener('click',()=>void reconnect());
document.getElementById('stream-settings').addEventListener('submit',event=>{
  event.preventDefault();
  const resolution=resolutionControl.value, latency=latencyControl.value;
  if(resolution===streamSettings.resolution&&latency===streamSettings.latency)return;
  Object.assign(streamSettings,{resolution,latency});
  try{sessionStorage.setItem('remote-stream-settings',JSON.stringify(streamSettings));}catch{}
  if(gaming||preparing){
    closeSettings();
    showFullscreenHint('Applying stream settings and reconnecting.');
    void reconnect();
  }else{
    document.getElementById('stream-setting-status').textContent='Saved for the next Fast Desktop connection.';
  }
});
function updateConnectionSummary(){
  if(!settingsDrawer.open)return;
  const ping=gaming?.health().rttMs;
  const parts=[modeLabel.textContent,status.textContent];
  if(Number.isFinite(ping))parts.push(Math.round(ping)+' ms network latency');
  if(videoNotice.textContent&&!gaming?.frames)parts.push(videoNotice.textContent);
  const summary=parts.join(' · ');
  if(connectionSummary.textContent!==summary)connectionSummary.textContent=summary;
}
function setStatsVisible(visible){
  statsPanel.hidden=!visible;
  statsToggle.setAttribute('aria-expanded',String(visible));
}
function resumeAfterSettings(){
  if(settingsDrawer.open)return;
  rfb?.setInputPaused(false);
  setStatsVisible(false);
  sendPendingCad();
}
function closeSettings(){
  if(!settingsDrawer.open)return;
  settingsDrawer.close();
  resumeAfterSettings();
}
function toggleSettings(opener){
  if(settingsDrawer.open){closeSettings();return;}
  resolutionControl.value=streamSettings.resolution;
  latencyControl.value=streamSettings.latency;
  rfb?.setInputPaused(true);
  // Native dialog focus restoration returns to the visible local control.
  opener.focus({preventScroll:true});
  settingsDrawer.showModal();
  gaming?.suspendInput();
  topEdge.reset();
  updateConnectionSummary();
}
settingsButton.addEventListener('click',()=>toggleSettings(settingsButton));
fullscreenSettings.addEventListener('click',()=>toggleSettings(fullscreenSettings));
document.getElementById('close-settings').addEventListener('click',closeSettings);
settingsDrawer.addEventListener('close',()=>{
  if(settingsDrawer.open)return;
  resumeAfterSettings();
  // The original control may have become hidden as fullscreen ended.
  if(document.activeElement===document.body)
    (document.fullscreenElement?fullscreenSettings:settingsButton).focus({preventScroll:true});
});
const settingsKeys=new Set();
function settingsShortcut(event){
  if(event.type==='keyup'){
    if(!settingsKeys.delete(event.code))return;
  }else if(event.repeat){
    if(!settingsKeys.has(event.code))return;
  }else{
    settingsKeys.delete(event.code);
    if(!document.fullscreenElement||!event.ctrlKey||event.altKey||event.metaKey)return;
    const matches=event.shiftKey?event.code==='Space':keyboardLocked&&event.code==='Tab';
    if(!matches)return;
    settingsKeys.add(event.code);
  }
  event.preventDefault();
  event.stopImmediatePropagation();
  if(event.type==='keydown'&&!event.repeat)toggleSettings(fullscreenSettings);
}
document.addEventListener('keydown',settingsShortcut,true);
document.addEventListener('keyup',settingsShortcut,true);
window.addEventListener('blur',()=>settingsKeys.clear());
document.getElementById('mouse').addEventListener('click',()=>gaming?.mouse().catch(error=>showFullscreenHint(error.message)));
document.getElementById('audio').addEventListener('click',()=>gaming?.audio());
statsToggle.addEventListener('click',()=>setStatsVisible(statsPanel.hidden));
document.addEventListener('visibilitychange',()=>{if(!document.hidden){policy.retry();void poll();}});
// Reload/navigation closes the signaling socket, but must not race a new
// page's start with an old keepalive stop. Abandoned pages expire server-side.
setInterval(()=>{void poll();updateConnectionSummary();},500);
void poll();

function showFullscreenHint(text) {
  clearTimeout(hintTimer);
  fullscreenHint.textContent = text;
  fullscreenHint.hidden = false;
  hintTimer = setTimeout(() => { fullscreenHint.hidden = true; }, 6000);
}

// Keep the authenticated viewer top-level. A fresh frame would compete for
// its renderer lease, lose history-backed choices, and disable Keyboard Lock.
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
    // Browser-supported Keyboard Lock supplies the built-in hold-Escape
    // safety exit. JS cannot suppress fullscreen Escape on other browsers.
    if (navigator.keyboard?.lock) {
      try {
        await navigator.keyboard.lock(["Escape","Tab"]);
        keyboardLocked = !!document.fullscreenElement;
        if (!keyboardLocked) navigator.keyboard.unlock();
      } catch { /* Permission denied: ordinary fullscreen still works. */ }
    }
    if (document.fullscreenElement) {
      showFullscreenHint(keyboardLocked ? "Ctrl+Tab or Ctrl+Shift+Space opens settings. Hold Escape to exit fullscreen." :
        "Ctrl+Shift+Space opens settings. Press Escape to exit fullscreen.");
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
  fullscreenSettings.hidden=!document.fullscreenElement;
  document.getElementById('exit-fullscreen').hidden=!document.fullscreenElement;
  fullscreenButton.textContent = document.fullscreenElement ? "Exit fullscreen" : "Fullscreen";
  if (!document.fullscreenElement) {
    keyboardLocked=false;
    navigator.keyboard?.unlock?.();
    clearTimeout(hintTimer);
    fullscreenHint.hidden = true;
  }
});
document.getElementById('exit-fullscreen').addEventListener('click',async()=>{
  closeSettings();
  if(document.fullscreenElement)await document.exitFullscreen();
  fullscreenButton.focus({preventScroll:true});
});
["keydown", "mousedown", "touchstart"].forEach(type => screen.addEventListener(type, () => { if(!gaming && !preparing) {lastInputAt = Date.now(); staleReported = false;} }));

function probeFrame(surface) {
  if(!surface || !(surface.videoWidth || surface.width) || !(surface.videoHeight || surface.height))return;
  // Read back a small whole-image sample from a separate canvas.
  let pixels;
  try{
    probeContext.clearRect(0,0,probe.width,probe.height);
    probeContext.drawImage(surface,0,0,probe.width,probe.height);
    pixels=probeContext.getImageData(0,0,probe.width,probe.height).data;
  }catch{return;}
  let hash = 2166136261;
  let visible=false;
  for(let pixel=0;pixel<pixels.length;pixel+=4){
    if(pixels[pixel+3] && (pixels[pixel] || pixels[pixel+1] || pixels[pixel+2])){visible=true;break;}
  }
  for (const byte of pixels) hash = Math.imul(hash ^ byte, 16777619);
  return {hash:String(hash >>> 0),visible};
}
const probe = document.createElement("canvas");
probe.width = 32;
probe.height = 18;
const probeContext = probe.getContext("2d", { willReadFrequently: true });
setInterval(() => {
  if(gaming || preparing || !rfb || document.hidden)return;
  const now = Date.now();
  if(!vncConnectedAt){
    if(now-vncStartedAt>12000){
      reportVideoIssue('vnc_socket');rfb.disconnect();
    }
    return;
  }
  const frame=probeFrame(screen.querySelector('canvas'));
  if(frame?.visible){
    emptyVncSince=0;retriedVncImage=false;
    if(!vncVisible){
      vncVisible=true;vncProblem='';showVideoNotice();
      setStatus('Connected · VNC','connected');
    }
  }else{
    emptyVncSince ||= now;
    if(now-emptyVncSince>8000 && vncProblem!=='VNC has no visible desktop image.'){
      vncVisible=false;
      reportVideoIssue('vnc_no_frame');
      if(!retriedVncImage){
        retriedVncImage=true;
        rfb.disconnect();
        return;
      }
      vncProblem='VNC has no visible desktop image.';
      setStatus('No VNC image · check the Windows display','error');
      showVideoNotice();
    }
  }
  const current = frame?.hash;
  if (current && current !== lastFrameHash) {
    lastFrameHash = current;
    lastFrameChangeAt = now;
    staleReported = false;
  }
  if (!staleReported && lastInputAt && now - lastInputAt > 5000 && lastFrameChangeAt < lastInputAt) {
    staleReported = true;
    reportVideoIssue('vnc_unchanged');
  }
}, 500);
