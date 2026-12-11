import {AutoMouse} from './auto-mouse.js';
import {keyboardReady} from './input-control.js';
import {TransportMemory} from './transport-memory.js';
import {InputPressure} from './input-pressure.js';
import {ControllerBridge} from './controller.js';
import {MediaClock,RealtimeHealth} from './performance.js';
let modules;
export function preloadGaming(){
  if(!modules)modules=Promise.all([import('/stream/stream/index.js'),import('/stream/default_settings.js')]);
  return modules.catch(error=>{modules=null;throw error;});
}
// Narrow adapter around the pinned Moonlight client. Media does not pass
// through Python unless WebRTC is unavailable and encoded WSS is selected.
export async function createGaming(parent, ready, callbacks) {
  const [{ Stream }, { default: defaults }] = await preloadGaming().catch(cause=>{
    throw Object.assign(new Error('Fast desktop browser assets failed to load',{cause}),{code:'fast_assets'});
  });
  const transport = new URLSearchParams(location.search).get('transport');
  let transportStorage;try{transportStorage=sessionStorage;}catch{}
  const transportMemory=new TransportMemory(transportStorage);
  const profile = ready.profile;
  const canSendInput=callbacks.canSendInput??(()=>true);
  const lowResolution=callbacks.resolution==='720';
  const smooth=callbacks.latency==='smooth';
  const targetJitterMs=smooth?35:0;
  const settings = { ...defaults, fps:profile.fps, bitrate:lowResolution?Math.min(8000,profile.bitrate):profile.bitrate,
    videoSize:lowResolution?'720p':'1080p', videoCodec:'h264', hdr:false,
    videoFrameQueueSize:smooth?2:1, audioSampleQueueSize:smooth?8:4, canvasVsync:false,
    webrtcConnectTimeoutMs:transport==='webrtc'?15000:4000,
    dataTransport: transportMemory.choose(transport), mouseMode:'follow' };
  const permissions = {allow_add_hosts:false, maximum_bitrate_kbps:30000,
    allow_codec_h264:true, allow_codec_h265:false, allow_codec_av1:false,
    allow_hdr:false, allow_transport_webrtc:true, allow_transport_websockets:true};
  const api = {host_url:location.origin + '/stream/api', bearer:null};
  if (Number.isSafeInteger(ready.renderer_generation) && ready.client_id) {
    const control = new URL('/stream/api/host/stream',location.origin);
    control.protocol=location.protocol==='https:'?'wss:':'ws:';
    control.search=new URLSearchParams({client_id:ready.client_id,generation:ready.renderer_generation});
    api.control_url=control.href;
  }
  const stream = new Stream(api, ready.host_id, ready.app_id, settings, [profile.width,profile.height], permissions);
  stream.divElement.classList.add('bridge-media');
  stream.mount(parent);
  parent.tabIndex = 0;
  let stopped = false, frames = 0, lastFrame = 0, first = true, frameRequest;
  let gamepadRequest, inputAt = 0, renderedVideo;
  let closedAt=0, measuredAt=performance.now(), measuredFrames=0, presentedFps=0;
  let transportRememberedAt=0;
  const listeners = new AbortController();
  const input = stream.getInput();
  const controllers=new ControllerBridge(input,{
    active:()=>canSendInput()&&!document.hidden&&document.hasFocus(),
    onChange:state=>callbacks.controller?.(state),
    onInput:()=>{inputAt=Date.now();}});
  const inputPressure=new InputPressure();
  const health=new RealtimeHealth();
  const mediaClock=new MediaClock();
  let clockPipe,clockOriginal,clockWrapper;
  inputPressure.observe(input);
  const autoMouse=new AutoMouse(parent,input,{
    canCapture:canSendInput,onRelease:()=>{if(canSendInput())releaseKeys();}
  });
  const activeTouches=new Map();
  let cursorSocket,cursorRetry;
  const connectCursor=()=>{
    if(stopped||!ready.client_id)return;
    cursorSocket=new WebSocket(`${location.protocol==='https:'?'wss:':'ws:'}//${location.host}/api/bridge/cursor?client_id=${encodeURIComponent(ready.client_id)}`);
    cursorSocket.onmessage=event=>{try{autoMouse.observe(JSON.parse(event.data));}catch{}};
    cursorSocket.onclose=()=>{
      autoMouse.observe({available:false});
      if(!stopped)cursorRetry=setTimeout(connectCursor,2000);
    };
  };
  connectCursor();
  const rect = () => stream.getVideoRenderer()?.getStreamRect() || parent.getBoundingClientRect();
  const interaction = () => {
    inputAt = Date.now();
    stream.getAudioPlayer()?.onUserInteraction?.();
    stream.getVideoRenderer()?.onUserInteraction?.();
  };
  const frame = () => {
    if (stopped) return;
    frames++; lastFrame = Date.now();
    measuredFrames++;
    const elapsed=performance.now()-measuredAt;
    if(elapsed>=1000){presentedFps=measuredFrames*1000/elapsed;measuredFrames=0;measuredAt=performance.now();}
    if(first||Date.now()-transportRememberedAt>30000){
      transportRememberedAt=Date.now();transportMemory.presented(transport,stream.transport?.implementationName);
    }
    if (first) { first = false; callbacks.frame(); }
  };
  // Patch the final canvas commit, not packet receipt: a decoder failure
  // must never be mistaken for a visibly presented frame.
  const observeRenderer = () => {
    inputPressure.observe(input);
    const peer = stream.transport?.peer;
    if (peer) for (const receiver of peer.getReceivers()) {
      if ('jitterBufferTarget' in receiver && receiver.jitterBufferTarget !== targetJitterMs) {
        try {receiver.jitterBufferTarget=targetJitterMs;} catch { /* Browser/network may impose its own limits. */ }
      }
    }
    const renderer=stream.getVideoRenderer();
    let pipe = renderer;
    let clockAttached=false;
    while (pipe) {
      if(!clockAttached&&typeof pipe.submitFrame==='function'){
        if(pipe!==clockPipe){
          if(clockPipe&&clockPipe.submitFrame===clockWrapper)clockPipe.submitFrame=clockOriginal;
          mediaClock.reset();clockPipe=pipe;
          clockOriginal=pipe.submitFrame;
          const observedPipe=pipe;
          const submit=pipe.submitFrame.bind(pipe);
          clockWrapper=(frame,...args)=>{if(!stopped&&clockPipe===observedPipe)mediaClock.frame(frame.timestamp);return submit(frame,...args);};
          pipe.submitFrame=clockWrapper;
        }
        clockAttached=true;
      }
      if (typeof pipe.commitFrame === 'function' && !pipe.bridgeObserved) {
        const commit = pipe.commitFrame.bind(pipe);
        pipe.commitFrame = (...args) => { const result = commit(...args); if(stream.getVideoRenderer()===renderer)frame(); return result; };
        pipe.bridgeObserved = true;
      }
      pipe = pipe.getBase?.();
    }
    const video = parent.querySelector('video');
    if (video && video !== renderedVideo && video.requestVideoFrameCallback) {
      renderedVideo?.cancelVideoFrameCallback?.(frameRequest);
      renderedVideo = video;
      // Some browsers do not schedule presented-frame callbacks for a hidden
      // video. Reveal only once it has a decoded current frame; the actual
      // handoff still waits for requestVideoFrameCallback below.
      const decoded=()=>{if(!stopped && video.readyState>=2)parent.style.visibility='visible';};
      video.addEventListener('loadeddata',decoded,{once:true,signal:listeners.signal});
      decoded();
      const presented = (now,metadata) => {
        if(stopped||renderedVideo!==video)return;
        if(Number.isFinite(metadata?.mediaTime))mediaClock.frame(metadata.mediaTime*1000000);
        frame();frameRequest=video.requestVideoFrameCallback(presented);
      };
      frameRequest = video.requestVideoFrameCallback(presented);
    }
  };
  stream.addInfoListener(event => {
    const detail = event.detail;
    if (detail.type === 'addDebugLine') {
      if (detail.additional?.type?.startsWith('fatal')) {transportMemory.failed(transport,!first);callbacks.error(detail.line);}
      if (detail.line.includes('Using transport:')) callbacks.status(detail.line);
    }
    observeRenderer();
  });
  // Fallback opens a fresh signaling socket; only report its terminal closure.
  const probe = setInterval(() => {
    observeRenderer();
    if(stream.ws.readyState===WebSocket.CLOSED){
      if(!closedAt)closedAt=Date.now();
      // Upstream intentionally closes/replaces its signaling socket during
      // transport fallback. Its 500ms restart must not revoke the display lease.
      if(!stopped && Date.now()-closedAt>2500){transportMemory.failed(transport,!first);callbacks.error('Fast desktop connection closed','fast_signal');}
    }else closedAt=0;
  }, 500);
  let sampling=false;
  const healthTimer=setInterval(async()=>{
    if(stopped||sampling)return;
    sampling=true;
    try{
      const transport=stream.transport,peer=transport?.peer;
      let report;
      try{report=await peer?.getStats();}catch{/* Missing data stays unknown. */}
      if(stopped)return;
      let buffered=0;
      for(const channel of [input.keyboard,input.mouseReliable,input.mouseAbsolute,input.mouseRelative])
        buffered=Math.max(buffered,inputPressure.buffered(channel));
      health.sample({report,peer,transport:transport?.implementationName,stats:stream.getStats().getCurrentStats(),
        frames,frameAgeMs:lastFrame?Math.max(0,Date.now()-lastFrame):null,mediaDriftMs:mediaClock.drift,
        visible:!document.hidden,inputBufferedBytes:buffered});
    }finally{sampling=false;}
  },1000);
  function listen(target, name, handler, options={}) {
    target.addEventListener(name, handler, {...options, signal:listeners.signal});
  }
  function listenInput(target, name, handler, options) {
    listen(target,name,event=>{if(canSendInput())handler(event);},options);
  }
  listenInput(parent, 'keydown', event => {
    if(event.code==='KeyN'&&event.ctrlKey&&event.altKey&&event.shiftKey){event.preventDefault();return;}
    if (event.code === 'F11') return;
    if (event.code !== 'Escape') event.preventDefault();
    interaction(); input.onKeyDown(event);
  });
  listenInput(parent, 'keyup', event => {if(event.code !== 'Escape')event.preventDefault(); input.onKeyUp(event);});
  listenInput(parent, 'paste', event => {event.preventDefault(); interaction(); input.onPaste(event);});
  listenInput(parent, 'mousedown', event => {event.preventDefault(); parent.focus(); interaction(); inputPressure.discardMotion(); if(autoMouse.canSendPointer())input.onMouseDown(event,rect());});
  listenInput(window, 'mouseup', event => input.onMouseUp(event));
  listenInput(parent, 'mousemove', event => {if(!autoMouse.canSendPointer())return; inputAt = Date.now(); input.onMouseMove(event,rect());});
  listenInput(parent, 'wheel', event => {event.preventDefault(); interaction(); if(autoMouse.canSendPointer())input.onMouseWheel(event);}, {passive:false});
  listenInput(parent, 'contextmenu', event => event.preventDefault());
  for (const [eventName, method] of [['touchstart','onTouchStart'],['touchmove','onTouchMove'],['touchend','onTouchEnd'],['touchcancel','onTouchCancel']]) {
    listenInput(parent,eventName,event=>{
      event.preventDefault();
      for(const touch of event.changedTouches){
        if(eventName==='touchstart'||eventName==='touchmove')activeTouches.set(touch.identifier,touch);
        else activeTouches.delete(touch.identifier);
      }
      interaction();
      input[method](event,rect());
    },{passive:false});
  }
  function releaseKeys() {
    // Blur/cleanup can run before channels exist or after they have closed.
    // A failed key-up must never abort renderer/transport cleanup.
    try{input.raiseAllKeys();}catch{input.pressedKeys?.clear();}
    for(let button=1;button<=5;button++)try{input.sendMouseButton(false,button);}catch{ /* disconnected */ }
  }
  function releasePointerAndKeys(){
    inputPressure.discardMotion();
    if(activeTouches.size){
      try{input.onTouchCancel({changedTouches:activeTouches.values()},rect());}
      catch{ /* disconnected */ }
      activeTouches.clear();
    }
    releaseKeys();
  }
  function releaseInput(){
    if(canSendInput())releasePointerAndKeys();
    controllers.suspend();
  }
  listen(window, 'blur', releaseInput);
  listen(window, 'pagehide', releaseInput);
  listen(window, 'focus', ()=>controllers.resume());
  listen(window, 'pageshow', ()=>controllers.resume());
  listen(parent, 'focusout', ()=>{if(canSendInput())releasePointerAndKeys();});
  listen(document, 'visibilitychange', () => {if(document.hidden) releaseInput();else controllers.resume();});
  listen(window,'gamepaddisconnected',event=>controllers.remove(event.gamepad.index));
  const update = () => {
    if(stopped)return;
    if(!canSendInput()||document.hidden||!document.hasFocus()||autoMouse.relative||autoMouse.captureRequired)
      inputPressure.discardMotion();
    else inputPressure.flush();
    if(canSendInput())input.onTouchUpdate(rect());
    controllers.update();
    gamepadRequest=requestAnimationFrame(update);
  };
  update();
  stream.getStats().setEnabled(true);
  return {
    get frames() {return frames;}, get lastFrame() {return lastFrame;},
    get inputAt() {return inputAt;},
    get fps() {return presentedFps;},
    controllerState:()=>controllers.status,
    health:()=>health.snapshot(),
    performanceTimeline:()=>health.timeline(),
    mouseState:()=>({relative:autoMouse.relative,captureRequired:autoMouse.relative||autoMouse.captureRequired,
      locked:document.pointerLockElement===parent,mode:input.getConfig().mouseMode}),
    stats: () => ({...stream.getStats().getCurrentStats(),inputPressure:inputPressure.stats(),health:health.snapshot()}),
    audio: interaction,
    prepareTaskView(){autoMouse.suspend();releasePointerAndKeys();},
    suspendInput(){autoMouse.suspend();releasePointerAndKeys();controllers.release();},
    get inputReady(){return keyboardReady(input);},
    async mouse() {
      interaction(); parent.focus();
      await autoMouse.manual();
    },
    async stop() {
      if(stopped)return;
      controllers.stop();
      stopped=true; listeners.abort(); clearInterval(probe); clearInterval(healthTimer); cancelAnimationFrame(gamepadRequest);
      clearTimeout(cursorRetry);cursorSocket?.close();autoMouse.stop();
      renderedVideo?.cancelVideoFrameCallback?.(frameRequest);
      if(clockPipe&&clockPipe.submitFrame===clockWrapper)clockPipe.submitFrame=clockOriginal;
      if(document.pointerLockElement===parent)document.exitPointerLock();
      releaseKeys(); stream.getStats().setEnabled(false);
      inputPressure.close();
      clearInterval(input.gamepadRumbleInterval);
      try{await stream.stop();}catch{ /* already disconnected */ }
      try{await stream.transport?.close?.();}catch{ /* already disconnected */ }
      stream.ws.close();
      try{stream.getVideoRenderer()?.cleanup?.();}catch{ /* partial setup */ }
      try{stream.getAudioPlayer()?.cleanup?.();}catch{ /* partial setup */ }
      stream.divElement.remove();
    }
  };
}
