// Isolated actual browser codecs/RTC, owned synthetic pixels only. No live bridge.
const {chromium}=require('playwright');
const http=require('node:http'),fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),out=process.env.PREVNC_TEST_OUTPUT;
if(!out)throw Error('Set PREVNC_TEST_OUTPUT outside the repository.');
fs.mkdirSync(out,{recursive:true});
const server=http.createServer((req,res)=>{
  if(req.url==='/stream/default_settings.js'){res.setHeader('Content-Type','text/javascript');res.end('export default {};');return;}
  if(req.url==='/stream/stream/index.js'){
    res.setHeader('Content-Type','text/javascript');res.end(`
      export class Stream {
        constructor(){window.ownedFixtureStream=this;this.divElement=document.createElement('div');this.listeners=[];
          this.ws={readyState:1,close(){}};this.stats={setEnabled(){},getCurrentStats:()=>({})};
          let config={mouseMode:'follow'};
          this.input={connected:false,getConfig:()=>config,setConfig:c=>Object.assign(config,c),onTouchUpdate(){},
            raiseAllKeys(){},sendMouseButton(){},pressedKeys:new Set()};
          this.renderer={getStreamRect:()=>new DOMRect(0,0,800,600)};this.swap();
        }
        swap(){const video=document.createElement('video');video.callbacks=new Map();video.next=0;video.cancelled=0;
          Object.defineProperty(video,'readyState',{value:2});
          video.requestVideoFrameCallback=fn=>{video.callbacks.set(++video.next,fn);return video.next;};
          video.cancelVideoFrameCallback=id=>{video.cancelled++;video.callbacks.delete(id);};
          this.divElement.replaceChildren(video);this.video=video;
          for(const fn of this.listeners)fn({detail:{type:'fixture-renderer-replaced'}});return video;
        }
        mount(parent){parent.append(this.divElement);}getInput(){return this.input;}
        getStats(){return this.stats;}getVideoRenderer(){return this.renderer;}getAudioPlayer(){return null;}
        addInfoListener(fn){this.listeners.push(fn);}async stop(){}
      }`);return;
  }
  if(req.url==='/'){res.setHeader('Content-Type','text/html');res.end('<title>Owned performance probe</title><h1>Controlled 1080p media test</h1><p>No connection to a personal desktop</p><canvas id="source" width="1920" height="1080" style="width:45%"></canvas><canvas id="target" width="1920" height="1080" style="width:45%"></canvas><video muted autoplay style="width:45%"></video>');return;}
  const base=req.url.startsWith('/static/')?(process.env.PREVNC_BROWSER_STATIC||path.join(root,'vendor/moonlight-web/package/static')):path.join(root,'web/assets');
  const name=req.url.startsWith('/static/')?req.url.slice(8):req.url.slice(1);
  const target=path.resolve(base,name);
  if(!target.startsWith(path.resolve(base)+path.sep)||!target.endsWith('.js')||!fs.existsSync(target)){res.statusCode=404;res.end();return;}
  res.setHeader('Content-Type','text/javascript');res.end(fs.readFileSync(target));
});
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const base='http://127.0.0.1:'+server.address().port;
  let browser;
  try{
    browser=await chromium.launch({headless:true,channel:process.env.PREVNC_BROWSER_CHANNEL||'chrome',args:['--autoplay-policy=no-user-gesture-required']});
    const page=await browser.newPage({viewport:{width:1366,height:900}}),errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.goto(base);assert.equal(await page.title(),'Owned performance probe');
    const result=await page.evaluate(async({soakMs,forceTranslator})=>{
      if(forceTranslator){
        const supported=VideoDecoder.isConfigSupported.bind(VideoDecoder);
        VideoDecoder.isConfigSupported=config=>config.codec.startsWith('avc3')?Promise.resolve({supported:false}):supported(config);
      }
      const {RealtimeHealth}=await import('/performance.js');
      const {VideoDecoderPipe}=await import('/static/stream/video/video_decoder_pipe.js');
      const {CanvasFrameDrawPipe}=await import('/static/stream/video/canvas_frame.js');
      const source=document.querySelector('#source'),target=document.querySelector('#target'),ctx=source.getContext('2d'),output=target.getContext('2d');
      const sleep=ms=>new Promise(r=>setTimeout(r,ms));
      const until=async(fn,timeout=15000)=>{const end=performance.now()+timeout;while(!fn()){if(performance.now()>end)throw Error('Media condition timed out');await sleep(20);}};
      const percentile=(arr,p)=>[...arr].sort((a,b)=>a-b)[Math.min(arr.length-1,Math.floor(arr.length*p))];
      const draw=n=>{ctx.fillStyle=n%2?'#243e80':'#227453';ctx.fillRect(0,0,1920,1080);ctx.fillStyle='white';ctx.fillRect(n%1800,100,120,180);ctx.font='60px sans-serif';ctx.fillText('Owned test frame '+n,100,600);};
      // Real local RTC track and presented-frame callbacks; no school WAN claim.
      const a=new RTCPeerConnection({iceServers:[]}),b=new RTCPeerConnection({iceServers:[]});
      a.onicecandidate=e=>{if(e.candidate)b.addIceCandidate(e.candidate).catch(()=>{});};
      b.onicecandidate=e=>{if(e.candidate)a.addIceCandidate(e.candidate).catch(()=>{});};
      const media=source.captureStream(0),track=media.getVideoTracks()[0],sender=a.addTrack(track,media);
      track.contentHint='detail';
      const transceiver=a.getTransceivers().find(value=>value.sender===sender);
      const h264Codecs=RTCRtpSender.getCapabilities('video').codecs.filter(value=>value.mimeType.toLowerCase()==='video/h264');
      if(h264Codecs.length)transceiver.setCodecPreferences(h264Codecs);
      const video=document.querySelector('video');let presented=0,lastPresented=0,paused=false,n=0;
      const gaps=[],rtts=[];
      video.requestVideoFrameCallback(function frame(now){if(lastPresented)gaps.push(now-lastPresented);lastPresented=now;presented++;video.requestVideoFrameCallback(frame);});
      b.ontrack=e=>{video.srcObject=new MediaStream([e.track]);void video.play();};
      const control=a.createDataChannel('owned-input-probe',{ordered:true});
      b.ondatachannel=e=>{e.channel.onmessage=message=>e.channel.send(message.data);};
      control.onmessage=e=>rtts.push(performance.now()-Number(e.data));
      await a.setLocalDescription(await a.createOffer());await b.setRemoteDescription(a.localDescription);
      await b.setLocalDescription(await b.createAnswer());await a.setRemoteDescription(b.localDescription);
      const parameters=sender.getParameters();parameters.degradationPreference='maintain-resolution';parameters.encodings[0].scaleResolutionDownBy=1;parameters.encodings[0].maxBitrate=20000000;parameters.encodings[0].maxFramerate=60;await sender.setParameters(parameters);
      const timer=setInterval(()=>{if(!paused){draw(n++);track.requestFrame();}},1000/60);
      await until(()=>presented>=30&&control.readyState==='open');
      const health=new RealtimeHealth();
      health.sample({report:await b.getStats(),peer:b,transport:'webrtc',frames:presented,frameAgeMs:performance.now()-lastPresented});
      let sampling=false;
      const healthTimer=setInterval(async()=>{if(sampling)return;sampling=true;try{
        health.sample({report:await b.getStats(),peer:b,transport:'webrtc',frames:presented,frameAgeMs:performance.now()-lastPresented});
      }finally{sampling=false;}},1000);
      for(let i=0;i<100;i++){control.send(String(performance.now()));await sleep(2);}
      await sleep(1000);
      if(soakMs)await sleep(soakMs);
      const rtcHealth=health.snapshot();
      const cleanGaps=[...gaps],pauseStarted=performance.now();
      paused=true;await until(()=>health.snapshot().signals?.includes('frame-stall'),7000);
      const pauseAge=performance.now()-lastPresented,beforeResume=presented;
      const stalled=health.snapshot(),pauseDuration=performance.now()-pauseStarted;
      const resumedAt=performance.now();paused=false;await until(()=>presented>=beforeResume+10);
      const rtc={decodedPresented:presented,width:video.videoWidth,height:video.videoHeight,soakMs,
        boundedHealthSamples:health.timeline().length,
        dataRttMedianMs:percentile(rtts,.5),dataRttP95Ms:percentile(rtts,.95),
        frameIntervalP50Ms:percentile(cleanGaps,.5),frameIntervalP95Ms:percentile(cleanGaps,.95),
        producerPauseMs:pauseDuration,observedPauseMs:pauseAge,stalledSignal:stalled.signals.includes('frame-stall'),
        tenPresentedFramesAfterResumeMs:performance.now()-resumedAt,health:rtcHealth};
      clearInterval(timer);clearInterval(healthTimer);track.stop();a.close();b.close();video.srcObject=null;
      // Real pinned H264 decoder + canvas pipe under a deterministic delivery
      // stall. Encoded packets are held in this OWNED harness, not the live net.
      let decoded=0,lastTimestamp=0,needIdr=false,holding=false,queued=[],idrs=0,maxQueue=0;
      const latencies=[],freshAfter=[];
      const context={clearRect:(...args)=>output.clearRect(...args),drawImage:(frame,...args)=>{lastTimestamp=frame.timestamp;output.drawImage(frame,...args);}};
      const canvas=new CanvasFrameDrawPipe({implementationName:'owned-canvas',
        setup(){},cleanup(){},pollRequestIdr(){return false;},reportStats(){},
        useCanvasContext:()=>({context}),setCanvasSize(w,h){if(target.width!==w)target.width=w;if(target.height!==h)target.height=h;},
        commitFrame(){decoded++;latencies.push(performance.now()-lastTimestamp/1000);if(!holding)freshAfter.push(performance.now()-lastTimestamp/1000);}},null,{drawOnSubmit:true});
      const pipe=new VideoDecoderPipe(canvas);await pipe.setup({codec:'H264',fps:60,width:1920,height:1080});
      const deliver=unit=>{pipe.submitDecodeUnit(unit);maxQueue=Math.max(maxQueue,pipe.decoder.decodeQueueSize);if(pipe.pollRequestIdr()){needIdr=true;idrs++;}};
      const encoder=new VideoEncoder({error:e=>{throw e;},output:chunk=>{
        const data=new Uint8Array(chunk.byteLength);chunk.copyTo(data);
        const unit={type:chunk.type,data:data.buffer,timestampMicroseconds:chunk.timestamp,durationMicroseconds:16667};
        if(holding)queued.push(unit);else deliver(unit);
      }});
      const config={codec:'avc1.42E02A',width:1920,height:1080,bitrate:20000000,framerate:60,latencyMode:'realtime',avc:{format:'annexb'}};
      const support=await VideoEncoder.isConfigSupported(config);if(!support.supported)throw Error('Synthetic H264 encoder unavailable');encoder.configure(config);
      const encodeTimer=setInterval(()=>{draw(n++);const frame=new VideoFrame(source,{timestamp:Math.round(performance.now()*1000)});encoder.encode(frame,{keyFrame:needIdr||n%30===0});needIdr=false;frame.close();},1000/60);
      await until(()=>decoded>=60);const startup=[...latencies],baseline=latencies.slice(20);holding=true;await sleep(1500);
      const held=queued.length,releasedAt=performance.now(),countBefore=decoded;holding=false;freshAfter.length=0;
      for(const unit of queued)deliver(unit);queued=[];
      await until(()=>decoded>=countBefore+30&&freshAfter.at(-1)<150,15000);
      const h264={decodedDraws:decoded,heldEncodedPackets:held,idrRequests:idrs,maxDecodeQueue:maxQueue,translated:!!pipe.translator,
        includingColdStartupP95Ms:percentile(startup,.95),steadySampleExcludesFirstDraws:20,
        encodeDecodeDrawP50Ms:percentile(baseline,.5),encodeDecodeDrawP95Ms:percentile(baseline,.95),
        thirtyFreshDrawsAfterReleaseMs:performance.now()-releasedAt,lastDrawAgeMs:freshAfter.at(-1),
        configuredSize:[config.width,config.height],configuredFps:config.framerate,configuredBitrate:config.bitrate};
      clearInterval(encodeTimer);await encoder.flush();encoder.close();pipe.cleanup();
      const {VideoMediaStreamTrackGeneratorPipe}=await import('/static/stream/video/media_stream_track_generator_pipe.js');
      const generatedVideo=document.createElement('video');generatedVideo.muted=true;document.body.append(generatedVideo);
      let generatedPresented=0,generatorStopped=false;
      generatedVideo.requestVideoFrameCallback(function presented(){generatedPresented++;if(!generatorStopped)generatedVideo.requestVideoFrameCallback(presented);});
      const generator=new VideoMediaStreamTrackGeneratorPipe({implementationName:'owned-real-video-element',
        setTrack(track){generatedVideo.srcObject=new MediaStream([track]);void generatedVideo.play();},
        cleanup(){generatedVideo.srcObject=null;}});
      const nativeWrite=generator.writer.write.bind(generator.writer);let releaseOutput;
      const gate=new Promise(resolve=>{releaseOutput=resolve;});let firstWrite=true,maxPending=0;
      generator.writer.write=async frame=>{if(firstWrite){firstWrite=false;await gate;}return nativeWrite(frame);};
      setTimeout(releaseOutput,500);const ownedFrames=[];
      const generatedCount=soakMs?Math.max(90,Math.ceil(soakMs*60/1000)):90;
      for(let i=0;i<generatedCount;i++){
        draw(n++);const frame=new VideoFrame(source,{timestamp:Math.round(performance.now()*1000)});ownedFrames.push(frame);generator.submitFrame(frame);
        const state={};generator.reportStats(state);maxPending=Math.max(maxPending,state.videoPendingFrames);await sleep(1000/60);
      }
      await until(()=>generatedPresented>=20);await until(()=>!generator.writing);
      const sinkState={};generator.reportStats(sinkState);const generatedSize=[generatedVideo.videoWidth,generatedVideo.videoHeight];generatorStopped=true;await generator.cleanup();
      let closedFrames=0;for(const frame of ownedFrames){try{frame.allocationSize();}catch{closedFrames++;}}
      const generatedOutput={realPresentedFrames:generatedPresented,maxPendingFrames:maxPending,
        droppedOlderDecodedFrames:sinkState.videoDroppedOutputFrames,offeredFrames:ownedFrames.length,
        closedFrames,decodedSize:generatedSize};
      if(maxPending>2||sinkState.videoDroppedOutputFrames<10||closedFrames!==generatedCount||generatedSize[0]!==1920||generatedSize[1]!==1080)throw Error('Real generated-video backpressure/ownership regression');
      generatedVideo.remove();
      // Separate lifecycle-only fixture exercises the REAL gaming adapter. Its
      // synthetic callbacks are not counted as decoded-video evidence above.
      const {createGaming}=await import('/gaming.js');
      const parent=document.createElement('div');parent.style.height='200px';document.body.append(parent);
      const adapter=await createGaming(parent,{host_id:1,app_id:1,profile:{bitrate:20000},cursor_epoch:'owned'},
        {frame(){},status(){},error:message=>{throw Error(message);}});
      await sleep(600);const stream=window.ownedFixtureStream,retired=stream.video;
      const stale=[...retired.callbacks.values()][0];if(!stale)throw Error('Fixture renderer was not observed');
      stale(performance.now(),{mediaTime:1});const firstCount=adapter.frames;
      for(let cycle=0;cycle<40;cycle++){
        const old=stream.video,late=[...old.callbacks.values()][0];stream.swap();
        const before=adapter.frames;late?.(performance.now(),{mediaTime:cycle+2});
        if(adapter.frames!==before)throw Error('Retired renderer counted a frame');
        const current=[...stream.video.callbacks.values()][0];current(performance.now(),{mediaTime:cycle+2});
        if(adapter.frames!==before+1||old.cancelled!==1)throw Error('Replacement renderer lifecycle failed');
      }
      await adapter.stop();parent.remove();
      return {scope:'Owned local browser RTC and actual pinned H264 decoder/canvas; no host/WAN or physical display latency claim',rtc,h264,generatedOutput,
        adapterLifecycle:{retiredRendererCycles:40,retiredFramesCounted:0,activeFrameCallbacksKept:true,firstCount}};
    },{soakMs:Number(process.env.PREVNC_SOAK_MS||0),forceTranslator:process.env.PREVNC_FORCE_TRANSLATOR==='1'});
    console.log(JSON.stringify(result,null,2));
    assert.equal(result.rtc.width,1920);assert.equal(result.rtc.height,1080);assert(result.rtc.decodedPresented>=40);
    assert(result.rtc.stalledSignal);assert(result.rtc.tenPresentedFramesAfterResumeMs<2000);
    assert(result.h264.heldEncodedPackets>30);assert(result.h264.lastDrawAgeMs<150);assert.equal(errors.length,0,errors.join('\n'));
    await page.screenshot({path:path.join(out,'perf-media-owned-'+(process.env.PREVNC_BROWSER_CHANNEL||'chrome')+'.png')});
    fs.writeFileSync(path.join(out,'performance-media-'+(process.env.PREVNC_BROWSER_CHANNEL||'chrome')+'.json'),JSON.stringify(result,null,2));
  }finally{await browser?.close();server.close();}
})().catch(e=>{console.error(e.stack||e);process.exitCode=1;});
