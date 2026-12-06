const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const uri=s=>'data:text/javascript;base64,'+Buffer.from(s).toString('base64');
const root=process.env.PREVNC_TEST_STATIC||path.join(__dirname,'../vendor/moonlight-web/package/static/stream');
const tick=()=>new Promise(r=>setImmediate(r));
(async()=>{
 const packetSource=fs.readFileSync(path.join(root,'audio/depacketize_pipe.js'),'utf8')
  .replace('import { addPipePassthrough } from "../pipeline/pipes.js";','const addPipePassthrough=()=>{};');
 const {DepacketizeAudioPipe}=await import(uri(packetSource));const units=[];
 const packets=new DepacketizeAudioPipe({implementationName:'test',decodeAndPlay:u=>units.push(u)});
 packets.setup({samplesPerFrame:960,sampleRate:48000});
 for(let i=0;i<100;i++)packets.submitPacket(new ArrayBuffer(1));
 assert.deepEqual(units.map(u=>u.timestampMicroseconds),Array.from({length:100},(_,i)=>i*20000));
 assert(units.every(u=>u.durationMicroseconds===20000));
 packets.setup({samplesPerFrame:480,sampleRate:48000});packets.submitPacket(new ArrayBuffer(1));
 assert.equal(units.at(-1).timestampMicroseconds,0);assert.equal(units.at(-1).durationMicroseconds,10000);
 console.log('PASS Opus packet clock: 100 monotonic timestamps, correct duration and fresh-session reset');
 const moduleSource=dir=>fs.readFileSync(path.join(dir,'audio/media_stream_track_generator_pipe.js'),'utf8')
  .replace('import { globalObject } from "../../util.js";','const globalObject=()=>globalThis;')
  .replace('import { addPipePassthrough } from "../pipeline/pipes.js";','const addPipePassthrough=()=>{};');
 let release;const writes=[],closed=[],base={implementationName:'test',setTrack(){},cleanup(){}};
 const writer={write:s=>{writes.push(s.id);return new Promise(r=>{release=r;});},abort:async()=>release?.(),releaseLock(){}};
 global.MediaStreamTrackGenerator=class{constructor(){this.writable={getWriter:()=>writer};}stop(){}};
 let beforeWrites=null;
 if(process.env.PREVNC_ORIGINAL_STATIC&&moduleSource(process.env.PREVNC_ORIGINAL_STATIC).includes('this.writer.write(sample);')){
  const {AudioMediaStreamTrackGeneratorPipe:Original}=await import(uri(moduleSource(process.env.PREVNC_ORIGINAL_STATIC)));
  const original=new Original(base);
  for(let i=0;i<1000;i++)original.submitSample({id:i,duration:10000,close(){}});
  beforeWrites=writes.length;assert.equal(beforeWrites,1000);
  writes.length=0;
 }
 const {AudioMediaStreamTrackGeneratorPipe:Pipe}=await import(uri(moduleSource(root)));
 const pipe=new Pipe(base);
 const sample=id=>({id,duration:10000,close(){closed.push(id);}});
 for(let i=0;i<1000;i++)pipe.submitSample(sample(i));
 assert.equal(writes.length,1,'Writes ignored output backpressure');
 assert(pipe.pendingDuration<=100000,'More than 100ms stale audio queued');
 assert.equal(pipe.pendingSamples.length,10);
 const dropped=pipe.droppedSamples;
 while(pipe.pendingSamples.length||pipe.writing){release();await tick();}
 assert.equal(closed.length,1000);assert.equal(new Set(closed).size,1000);
 assert.deepEqual(writes,[0,...Array.from({length:10},(_,i)=>990+i)]);
 const normal=new Pipe(base);writes.length=0;closed.length=0;
 for(let i=0;i<100;i++){normal.submitSample(sample(i));release();await tick();}
 assert.equal(normal.droppedSamples,0);assert.equal(writes.length,100);assert.equal(closed.length,100);
 normal.submitSample(sample(100));normal.submitSample(sample(101));normal.cleanup();await tick();
 assert.equal(normal.pendingSamples.length,0);
 console.log(JSON.stringify({audioQueue:'PASS',blockedSamples:1000,unboundedBeforeWrites:beforeWrites,boundedPendingAfterMs:100,discardedStale:dropped,normalSamplesUnchanged:100,allSamplesClosed:true}));
 const memorySource=fs.readFileSync(path.join(__dirname,'../web/assets/transport-memory.js'),'utf8');
 const {TransportMemory}=await import(uri(memorySource));let time=1000;const values=new Map();
 const storage={getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)};
 const memory=new TransportMemory(storage,()=>time);
 assert.equal(memory.choose(null),'auto');memory.presented(null,'web_socket');assert.equal(memory.choose(null),'websocket');
 assert.equal(memory.choose('webrtc'),'webrtc');time+=300001;assert.equal(memory.choose(null),'auto');
 memory.presented(null,'web_socket');memory.clear();assert.equal(memory.choose(null),'auto');
 memory.presented(null,'web_socket');memory.failed(null,true);assert.equal(memory.choose(null),'websocket');
 time+=240000;memory.presented(null,'web_socket');time+=120000;
 assert.equal(memory.choose(null),'websocket','Aged but actively presenting session lost its working transport');
 memory.failed(null,false);assert.equal(memory.choose(null),'auto','Failed cached reconnect must allow transport discovery again');
 console.log('PASS transport hint: proven first frame only, explicit overrides, expiry, error invalidation');
})().catch(e=>{console.error(e);process.exitCode=1;});
