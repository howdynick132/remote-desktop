// Exercise actual patched transports/renderer with deterministic stalls. No host.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
require('node:events').setMaxListeners(0);
const root=process.env.PREVNC_TEST_STATIC;
const original=process.env.PREVNC_ORIGINAL_STATIC;
const project=path.resolve(__dirname,'..');
const uri=s=>'data:text/javascript;base64,'+Buffer.from(s).toString('base64');
const read=(base,file)=>fs.readFileSync(path.join(base,file),'utf8');
const mapping=read(path.resolve(root,'..'),'api_bindings.js').match(/export const TransportChannelId = (\{[^;]+\});/)[1];
function wsModule(base){return read(base,'transport/web_socket.js')
 .replace('import { TransportChannelId } from "../../api_bindings.js";',`const TransportChannelId=${mapping};`)
 .replace('import { allVideoCodecs } from "../video.js";','const allVideoCodecs=()=>({});');}
class Socket extends EventTarget {
 constructor(){super();this.readyState=1;this.bufferedAmount=0;this.listeners=new Map();this.sent=[];}
 addEventListener(type,listener,...rest){super.addEventListener(type,listener,...rest);if(!this.listeners.has(type))this.listeners.set(type,new Set());this.listeners.get(type).add(listener);}
 removeEventListener(type,listener,...rest){super.removeEventListener(type,listener,...rest);this.listeners.get(type)?.delete(listener);}
 send(data){this.bufferedAmount+=data.byteLength;this.sent.push(Uint8Array.from(new Uint8Array(data.buffer??data,data.byteOffset??0,data.byteLength)));}
}
async function listenerRun(base,ByteBuffer){
 const {WebSocketTransport}=await import(uri(wsModule(base)));
 const socket=new Socket();let callbacks=0;
 for(let i=0;i<40;i++){
  const transport=new WebSocketTransport(socket,new ByteBuffer(4096),null);
  transport.getChannel(2).addReceiveListener(()=>callbacks++);
  await transport.close();
 }
 socket.dispatchEvent(new MessageEvent('message',{data:Uint8Array.from([2,1,2]).buffer}));
 return {retiredCallbacks:callbacks,messageListeners:socket.listeners.get('message')?.size??0,closeListeners:socket.listeners.get('close')?.size??0};
}
function canvasModule(base){return read(base,'video/canvas_frame.js')
 .replace('import { copyIntoYuv, yuvBufferSize } from "../../libopenh264/index.js";','const copyIntoYuv=()=>{},yuvBufferSize=()=>0;')
 .replace('import { globalObject } from "../../util.js";','const globalObject=()=>globalThis;')
 .replace('import { addPipePassthrough } from "../pipeline/pipes.js";','const addPipePassthrough=()=>{};')
 .replace('import { allVideoCodecs } from "../video.js";','const allVideoCodecs=()=>({});');}
async function canvasRun(base){
 let now=1000,next=0,drawn=[],closed=new Set();const scheduled=new Map();
 Object.defineProperty(globalThis,'performance',{configurable:true,value:{now:()=>now}});
 globalThis.requestAnimationFrame=fn=>{scheduled.set(++next,fn);return next;};
 globalThis.cancelAnimationFrame=id=>scheduled.delete(id);
 const {CanvasFrameDrawPipe}=await import(uri(canvasModule(base)));
 const make=id=>({id,displayWidth:1920,displayHeight:1080,close(){assert(!closed.has(id),'double closed');closed.add(id);}});
 const context={clearRect(){},drawImage(frame){drawn.push(frame.id);}};
 const basePipe={implementationName:'fixture',useCanvasContext:()=>({context}),setCanvasSize(){},commitFrame(){}};
 const pipe=new CanvasFrameDrawPipe(basePipe,null,{drawOnSubmit:true});
 for(let i=0;i<100;i++)pipe.submitFrame(make(i));
 now+=17;for(const [id,fn] of [...scheduled]){scheduled.delete(id);fn();}
 const burstDraws=drawn.length,last=drawn.at(-1);
 pipe.cleanup();assert.equal(closed.size,100);
 drawn=[];closed=new Set();scheduled.clear();
 const normal=new CanvasFrameDrawPipe(basePipe,null,{drawOnSubmit:true});
 for(let i=0;i<60;i++){now+=1000/60;normal.submitFrame(make(i));}
 assert.equal(drawn.length,60);normal.cleanup();assert.equal(closed.size,60);
 return {burstDraws,lastFrame:last,normal60fpsDraws:drawn.length};
}
(async()=>{
 const {ByteBuffer}=await import(uri(read(root,'buffer.js')));
 const beforeListeners=await listenerRun(original,ByteBuffer);
 const afterListeners=await listenerRun(root,ByteBuffer);
 assert.equal(afterListeners.retiredCallbacks,0);assert.equal(afterListeners.messageListeners,0);assert.equal(afterListeners.closeListeners,0);
 const {InputPressure}=await import(uri(read(path.join(project,'web/assets'),'input-pressure.js')));
 const {WebSocketTransport}=await import(uri(wsModule(root)));
 const socket=new Socket();const transport=new WebSocketTransport(socket,new ByteBuffer(4096),null);
 let activeCallbacks=0;
 transport.getChannel(2).addReceiveListener(()=>activeCallbacks++);
 socket.dispatchEvent(new MessageEvent('message',{data:Uint8Array.from([2,1,2]).buffer}));
 assert.equal(activeCallbacks,1,'Active WebSocket receiver must still dispatch exactly once');
 const input={mouseRelative:transport.getChannel(6),mouseAbsolute:transport.getChannel(5),keyboard:transport.getChannel(7),mouseReliable:transport.getChannel(4)};
 let now=0;const pressure=new InputPressure(16384,()=>now);pressure.observe(input);
 for(let i=0;i<10000;i++)input.mouseRelative.send(Uint8Array.from([0,0,1,0,1]).buffer);
 const motionBuffered=socket.bufferedAmount;assert(motionBuffered<=16390);
 const dropped=pressure.dropped;assert(dropped>7000);
 const sent=socket.sent.length;
 input.keyboard.send(Uint8Array.from([0,0,0,0,65]).buffer); // Synthetic key-up packet.
 input.mouseReliable.send(Uint8Array.from([2,0,1]).buffer); // Synthetic button-up.
 input.mouseRelative.send(Uint8Array.from([3,0,1,0,1]).buffer); // Scroll must not be silently lost.
 assert.equal(socket.sent.length,sent+3);assert.equal(pressure.dropped,dropped);
 now=1500;assert(pressure.stats().congestedForMs>=1500);
 socket.bufferedAmount=0;const drained=socket.sent.length;
 input.mouseRelative.send(Uint8Array.from([0,0,1,0,1]).buffer);
 assert.equal(socket.sent.length,drained+1,'Old discarded motion was replayed');
 assert.equal(pressure.stats().congestedForMs,0);
 const old=input.mouseRelative;input.mouseRelative={send(){}};pressure.observe(input);
 assert(!pressure.wrapped.has(old),'Retired input channel retained');
 pressure.close();assert.equal(pressure.wrapped.size,0);await transport.close();await transport.close();
 assert.equal(socket.readyState,1,'Transport closed its shared signaling socket');
 const beforeCanvas=await canvasRun(original),afterCanvas=await canvasRun(root);
 assert(afterCanvas.burstDraws<=2);assert.equal(afterCanvas.lastFrame,99);
 const rtcSource=read(root,'transport/webrtc.js')
  .replace('import { TransportChannelId } from "../../api_bindings.js";',`const TransportChannelId=${mapping};`)
  .replace('import { CAPABILITIES_CODECS, emptyVideoCodecs, maybeVideoCodecs } from "../video.js";','const CAPABILITIES_CODECS={},emptyVideoCodecs=()=>({}),maybeVideoCodecs=()=>({});');
 const {WebRTCTransport,WebRTCDataTransportChannel}=await import(uri(rtcSource+'\nexport {WebRTCDataTransportChannel};'));
 // Exercise the actual RTC channel wrapper too: congestion on pointer data
 // must not suppress reliable releases or leave a retained replacement channel.
 const dataChannel=()=>Object.assign(new Socket(),{readyState:'open'});
 const relative=dataChannel(),absolute=dataChannel(),keys=dataChannel();
 const rtcInput={mouseRelative:new WebRTCDataTransportChannel('mouseRelative',relative),
  mouseAbsolute:new WebRTCDataTransportChannel('mouseAbsolute',absolute),
  keyboard:new WebRTCDataTransportChannel('keyboard',keys)};
 const rtcPressure=new InputPressure();rtcPressure.observe(rtcInput);
 for(let i=0;i<10000;i++)rtcInput.mouseRelative.send(Uint8Array.from([0,0,1,0,1]).buffer);
 assert(relative.bufferedAmount<=16390);assert(rtcPressure.dropped>6000);
 rtcInput.keyboard.send(Uint8Array.from([0,0,0,0,65]).buffer);
 assert.equal(keys.sent.length,1,'RTC key-up was suppressed by pointer congestion');
 absolute.bufferedAmount=32768;
 rtcInput.mouseAbsolute.send(Uint8Array.from([1,0,1,0,1]).buffer);
 assert.equal(absolute.sent.length,0,'Stale absolute pointer admitted');
 rtcInput.mouseAbsolute.send(Uint8Array.from([2,0,1]).buffer);
 assert.equal(absolute.sent.length,1,'RTC button release suppressed');
 const replaced=dataChannel();
 rtcInput.mouseRelative.replaceChannel(replaced);
 rtcInput.mouseRelative.send(Uint8Array.from([0,0,1,0,1]).buffer);
 assert.equal(replaced.sent.length,1,'Replacement RTC channel did not recover');
 assert.equal(relative.listeners.get('message').size,0);
 assert.equal(relative.listeners.get('open').size,0);
 const rtcDropped=rtcPressure.dropped;rtcPressure.close();
 const rtc=new WebRTCTransport(null);
 const statsFor=async scale=>{rtc.videoReceiver={getStats:async()=>new Map([['video',{
  jitterBufferDelay:.6*scale,jitterBufferTargetDelay:.9*scale,jitterBufferMinimumDelay:.3*scale,
  jitterBufferEmittedCount:30*scale,jitter:.002,totalDecodeTime:.06*scale,
 }]])};return rtc.getStats();};
 const fresh=await statsFor(1),aged=await statsFor(1000);
 for(const stats of [fresh,aged]){assert.equal(stats.webrtcJitterBufferDelayMs,20);assert.equal(stats.webrtcJitterBufferTargetDelayMs,30);assert.equal(stats.webrtcJitterBufferMinimumDelayMs,10);assert.equal(stats.webrtcJitterMs,2);}
 rtc.videoReceiver={getStats:async()=>new Map([['video',{jitterBufferDelay:0,jitterBufferEmittedCount:0}]])};
 assert.equal((await rtc.getStats()).webrtcJitterBufferDelayMs,null);
 console.log(JSON.stringify({scope:'Actual installed client modules; isolated synthetic transport/frame stalls',
  listenerCycles:40,beforeListeners,afterListeners,beforeCanvas,afterCanvas,
  motionPressure:{offeredPackets:10000,queuedBytes:motionBuffered,discardedStaleMotion:dropped,reliableKeyButtonAndScrollPreserved:true,staleReplay:false},
  rtcPressure:{offeredPackets:10000,discardedStaleMotion:rtcDropped,reliableReleasesPreserved:true,replacementRecovered:true},
  stats:{freshAndAgedJitterBufferMs:20,interarrivalJitterMs:2,unknownSampleCountIsNull:true},
  hostInputInjected:false,productionChanged:false},null,2));
})().catch(e=>{console.error(e.message);process.exitCode=1;});
