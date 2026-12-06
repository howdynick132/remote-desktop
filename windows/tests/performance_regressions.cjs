// Actual pinned serializers/listeners plus deterministic metric counters. No host input.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),staged=process.env.PREVNC_TEST_STATIC,original=process.env.PREVNC_ORIGINAL_STATIC;
const uri=s=>'data:text/javascript;base64,'+Buffer.from(s).toString('base64');
const read=(base,file)=>fs.readFileSync(path.join(base,file),'utf8');
const strip=s=>s.replace(/^import .*;\r?\n/gm,'');
(async()=>{
  const bytes=await import(uri(read(staged,'buffer.js')));globalThis.perfBytes=bytes;
  const bindings=read(path.resolve(staged,'..'),'api_bindings.js');
  const mouse=strip(read(staged,'mouse.js'));
  async function inputModule(base){return import(uri(bindings+'\n'+
    'const {ByteBuffer,I16_MAX,U16_MAX,U8_MAX}=globalThis.perfBytes; const showNotification=()=>{};\n'+
    mouse+'\n'+strip(read(base,'input.js'))));}
  async function probeInput(base,verify){
    const {StreamInput}=await inputModule(base),input=new StreamInput(),sent=[];
    const channel=name=>({send(data){sent.push({name,bytes:Uint8Array.from(new Uint8Array(data))});}});
    input.mouseReliable=channel('reliable');input.mouseAbsolute=channel('absolute');input.mouseRelative=channel('relative');
    input.streamerSize=[1920,1080];
    const rect={left:100,top:50,width:960,height:540};
    input.onMouseDown({button:0,clientX:820,clientY:455},rect);
    const clickPosition=sent.length===2&&sent[0].name==='reliable'&&sent[0].bytes[0]===1;
    if(verify){
      assert(clickPosition,'Click did not send reliable position before button');
      assert(sent.every(p=>p.name==='reliable'));
      const view=new DataView(sent[0].bytes.buffer);
      assert.equal(view.getInt16(1),3072);assert.equal(view.getInt16(3),3072);
      assert.equal(sent[1].bytes[0],2);assert.equal(sent[1].bytes[1],1);
      sent.length=0;input.onMouseDown({button:0,clientX:10,clientY:20},rect);
      assert.equal(sent.length,0,'Letterbox click forwarded to stale position');
      input.setConfig({mouseMode:'relative'});sent.length=0;
      input.onMouseDown({button:0,clientX:820,clientY:455},rect);
      assert.equal(sent.length,1);assert.equal(sent[0].bytes[0],2,'Captured game got absolute warp');
    }
    input.setConfig({mouseMode:'relative'});sent.length=0;
    const large={left:0,top:0,width:3840,height:2160};
    for(let i=0;i<1000;i++)input.sendMouseMoveClientCoordinates(1,-1,large);
    const sum=sent.reduce((s,p)=>{const v=new DataView(p.bytes.buffer);return [s[0]+v.getInt16(1),s[1]+v.getInt16(3)];},[0,0]);
    if(verify){
      assert.deepEqual(sum,[500,-500],'Fractional pointer movement was lost');
      input.sendMouseMoveClientCoordinates(.5,.5,large);input.setConfig({mouseMode:'follow'});input.setConfig({mouseMode:'relative'});
      sent.length=0;input.sendMouseMoveClientCoordinates(1,0,large);assert.equal(sent.length,0,'Old fractional delta replayed after mode change');
      input.sendMouseMoveClientCoordinates(Infinity,0,large);assert.equal(sent.length,0);
      input.sendMouseMoveClientCoordinates(100000,0,{width:1920,height:1080});
      assert.equal(new DataView(sent.at(-1).bytes.buffer).getInt16(1),32767,'Large delta wrapped negative');
    }
    return {clickPositionOrdered:clickPosition,fractionalMovementSum:sum};
  }
  async function probeStats(base,verify){
    const {StreamStats}=await import(uri(bindings+'\nconst BIG_BUFFER=new globalThis.perfBytes.ByteBuffer(4096);\n'+strip(read(base,'stats.js'))));
    const callbacks=[],channel={type:'data',addReceiveListener(fn){callbacks.push(fn);},removeReceiveListener(fn){const i=callbacks.indexOf(fn);if(i>=0)callbacks.splice(i,1);}};
    let release,calls=0;const transport={getChannel:()=>channel,getStats:()=>{calls++;return new Promise(resolve=>{release=resolve;});}};
    const stats=new StreamStats();stats.setTransport(transport);
    for(let n=0;n<40;n++)stats.setEnabled(true);
    const repeatedListeners=callbacks.length;
    let parsed=0;stats.onMessage=()=>parsed++;
    const buffer=new bytes.ByteBuffer(100);const message='{"BrowserRtt":{"rtt_ms":5}}';
    buffer.putU16(message.length);buffer.putUtf8Raw(message);buffer.flip();
    for(const cb of [...callbacks])cb(buffer.getRemainingBuffer().buffer);
    if(verify){
      assert.equal(repeatedListeners,1);assert.equal(parsed,1);
      const a=stats.updateLocalStats(),b=stats.updateLocalStats();assert.equal(calls,1,'Slow getStats calls overlapped');
      release({recent:1});await Promise.all([a,b]);
      const old=stats.updateLocalStats();stats.setTransport({getChannel:()=>channel,getStats:async()=>({new:1})});
      release({retired:1});await old;assert(!stats.getCurrentStats().transport.retired);
      for(let n=0;n<500;n++){stats.setEnabled(false);assert.equal(callbacks.length,0);stats.setEnabled(true);assert.equal(callbacks.length,1);}
    }
    stats.setEnabled(false);const retiredListeners=callbacks.length;
    if(verify)assert.equal(retiredListeners,0);
    return {repeatedListeners,parseCallsForOnePacket:parsed,retiredListeners};
  }
  const beforeInput=await probeInput(original,false),afterInput=await probeInput(staged,true);
  const beforeStats=await probeStats(original,false),afterStats=await probeStats(staged,true);
  async function probeVideoOutput(base,verify){
    const writes=[],releases=[],closed=new Set();let stopped=false;
    const writer={write(frame){writes.push(frame.id);return new Promise(resolve=>releases.push(resolve));},
      async abort(){for(const release of releases.splice(0))release();},releaseLock(){}};
    globalThis.MediaStreamTrackGenerator=class{constructor(){this.writable={getWriter:()=>writer};}stop(){stopped=true;}};
    const source=strip(read(base,'video/media_stream_track_generator_pipe.js'));
    const pipes=read(base,'pipeline/pipes.js');
    const {VideoMediaStreamTrackGeneratorPipe}=await import(uri('const globalObject=()=>globalThis;\n'+pipes+'\n'+source));
    const pipe=new VideoMediaStreamTrackGeneratorPipe({implementationName:'owned',setTrack(){},cleanup(){}});
    for(let id=0;id<1000;id++)pipe.submitFrame({id,close(){assert(!closed.has(id),'Video frame double closed');closed.add(id);}});
    const duringStall={writerCalls:writes.length,retainedFrames:1000-closed.size};
    if(verify){
      assert.equal(writes.length,1,'Unbounded writes entered video output');assert.equal(closed.size,998);
      const stats={};pipe.reportStats(stats);assert.equal(stats.videoPendingFrames,2);
      releases.shift()();await new Promise(r=>setImmediate(r));assert.deepEqual(writes,[0,999],'Stale intermediate video frames replayed');
      releases.shift()();await new Promise(r=>setImmediate(r));assert.equal(closed.size,1000);
      await pipe.cleanup();assert(stopped);pipe.submitFrame({id:1000,close(){closed.add(1000);}});assert(closed.has(1000));
      await pipe.cleanup();
      const failedClosed=new Set();
      globalThis.MediaStreamTrackGenerator=class{constructor(){this.writable={getWriter:()=>({
        write:async()=>{throw Error('owned sink rejection');},abort:async()=>{},releaseLock(){}})};}stop(){}};
      const failed=new VideoMediaStreamTrackGeneratorPipe({implementationName:'owned-failure',setTrack(){},cleanup(){}});
      for(let id=0;id<3;id++)failed.submitFrame({id,close(){failedClosed.add(id);}});
      await new Promise(r=>setImmediate(r));assert.equal(failed.writerError,true);assert.equal(failedClosed.size,3);
      failed.submitFrame({id:3,close(){failedClosed.add(3);}});assert(failedClosed.has(3));await failed.cleanup();
    }else{await writer.abort();await pipe.cleanup();}
    return duringStall;
  }
  const beforeVideoOutput=await probeVideoOutput(original,false),afterVideoOutput=await probeVideoOutput(staged,true);
  const {InputPressure}=await import(uri(read(path.join(root,'web/assets'),'input-pressure.js')));
  let buffered=100000,mode='follow';const motion=[];
  const channel={estimatedBufferedBytes:()=>buffered,send:data=>motion.push(new Uint8Array(data))};
  const pressure=new InputPressure();pressure.observe({mouseAbsolute:channel,getConfig:()=>({mouseMode:mode})});
  for(let i=0;i<10000;i++){
    const packet=new ArrayBuffer(9);const view=new DataView(packet);view.setUint8(0,1);view.setInt16(1,i);
    channel.send(packet);
  }
  assert.equal(motion.length,0);assert.equal(pressure.latestAbsolute.message.byteLength,9);
  buffered=0;pressure.flush();assert.equal(motion.length,1);assert.equal(new DataView(motion[0].buffer).getInt16(1),9999);
  pressure.flush();assert.equal(motion.length,1,'A flushed position was replayed');
  buffered=100000;channel.send(Uint8Array.from([1,0,1,0,1,16,0,16,0]).buffer);mode='relative';buffered=0;
  pressure.flush();assert.equal(motion.length,1,'Desktop position warped a captured game');
  mode='follow';buffered=100000;channel.send(Uint8Array.from([1,0,1,0,1,16,0,16,0]).buffer);pressure.discardMotion();buffered=0;
  pressure.flush();assert.equal(motion.length,1,'Blur/click discard replayed old position');pressure.close();
  const {MediaClock,RealtimeHealth}=await import(uri(read(path.join(root,'web/assets'),'performance.js')));
  let clockNow=0;const mediaClock=new MediaClock(()=>clockNow);
  mediaClock.frame(0);assert.equal(mediaClock.drift,null);clockNow=1000;mediaClock.frame(1000000);assert.equal(mediaClock.drift,0);
  clockNow=3000;mediaClock.frame(1016667);assert(mediaClock.drift>1980,'Encoded media clock did not reveal stale delivered content');
  mediaClock.frame(3000000);assert.equal(mediaClock.drift,0,'Catch-up not reflected');
  mediaClock.frame(0);assert.equal(mediaClock.drift,null,'Timestamp reset reported fake growing latency');
  for(let n=0;n<1000;n++){clockNow+=1000;mediaClock.frame(0);assert.equal(mediaClock.drift,null,'Frozen sender timestamps were called real media delay');}
  mediaClock.reset();assert.equal(mediaClock.drift,null,'Fresh stream invented zero latency');
  let now=0;const health=new RealtimeHealth({now:()=>now,limit:120}),peer={};
  const video={id:'private-video-id',type:'inbound-rtp',kind:'video',timestamp:1000000,
    jitterBufferDelay:1200,jitterBufferEmittedCount:60000,totalDecodeTime:120,framesDecoded:60000,
    bytesReceived:2500000000,packetsReceived:1000000,packetsLost:0,freezeCount:0};
  const report=()=>new Map([['v',{...video}],['pair',{id:'pair',type:'candidate-pair',state:'succeeded',nominated:true,
    currentRoundTripTime:.035,localCandidateId:'local',remoteCandidateId:'remote'}],
    ['local',{candidateType:'host',address:'must-not-escape'}],['remote',{candidateType:'srflx',address:'must-not-escape'}]]);
  const sample=()=>health.sample({report:report(),peer,transport:'webrtc',frames:60000+now*60/1000,frameAgeMs:3});
  assert.equal(sample().videoJitterBufferMs,null);now=1000;
  Object.assign(video,{timestamp:1001000,jitterBufferDelay:1218,jitterBufferEmittedCount:60060,
    totalDecodeTime:120.12,framesDecoded:60060,bytesReceived:2502500000,packetsReceived:1000100,packetsLost:5,freezeCount:1});
  const spike=sample();assert.equal(spike.videoJitterBufferMs,300);assert.equal(spike.decodeMs,2);assert.equal(spike.receiveMbps,20);
  assert.equal(spike.lossPercent,4.76);assert.equal(spike.rttMs,35);assert(spike.signals.includes('network-or-receiver'));
  for(let n=0;n<10000;n++){
    now+=1000;video.timestamp+=1000;video.jitterBufferDelay+=1.2;video.jitterBufferEmittedCount+=60;
    video.totalDecodeTime+=.12;video.framesDecoded+=60;video.bytesReceived+=2500000;video.packetsReceived+=100;
    const point=sample();assert.equal(point.videoJitterBufferMs,20);assert.equal(point.decodeMs,2);
  }
  assert.equal(health.timeline().length,120,'Aged diagnostic timeline grew unbounded');
  assert(!JSON.stringify(health.timeline()).includes('must-not-escape'));
  assert(!JSON.stringify(health.timeline()).includes('private-video-id'));
  video.timestamp+=1000;video.framesDecoded=0;video.jitterBufferEmittedCount=0;video.jitterBufferDelay=0;
  now+=1000;assert.equal(sample().videoJitterBufferMs,null,'Counter reset became fake zero latency');
  now+=2000;const busy=health.sample({transport:'web_socket',frames:2,frameAgeMs:2000,inputBufferedBytes:20000});
  assert(busy.signals.includes('browser-scheduling'));assert(busy.signals.includes('input-backpressure'));assert(busy.signals.includes('frame-stall'));
  now+=3000;assert.deepEqual(health.sample({visible:false}).signals,[],'Background timer throttling misdiagnosed as a live stall');
  console.log(JSON.stringify({scope:'Actual pinned input/stats modules; controlled counters, not school WAN',
    beforeInput,afterInput,beforeStats,afterStats,beforeVideoOutput,afterVideoOutput,recentSpikeMs:spike.videoJitterBufferMs,
    oldLifetimeAverageMs:Math.round(1218*1000/60060*100)/100,agedSamples:10000,boundedTimeline:120,
    congestionRecovery:{offeredAbsolutePositions:10000,retainedBytes:9,flushedLatestPositions:1,capturedModeWarp:false},
    hostInputInjected:false,qualityProfileUnchanged:true},null,2));
})().catch(error=>{console.error(error.stack||error);process.exitCode=1;});
