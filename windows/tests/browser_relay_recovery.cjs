// Real H264 encode -> real two-process WebSocket -> pinned decoder -> canvas.
// Controlled slow sends are confined to this owned, loopback-only test server.
const {chromium}=require('playwright');
const {spawn}=require('node:child_process');
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),out=process.env.PREVNC_TEST_OUTPUT;
if(!out||!process.env.PREVNC_BROWSER_STATIC)throw Error('Set external output and staged static paths');
fs.mkdirSync(out,{recursive:true});
(async()=>{
  const child=spawn(path.join(root,'.venv/Scripts/python.exe'),['-u',path.join(__dirname,'media_probe_server.py'),
    '--candidate',process.env.PREVNC_BROWSER_STATIC,'--baseline',path.join(root,'vendor/moonlight-web/package/static')],
    {cwd:root,stdio:['pipe','pipe','pipe'],windowsHide:true});
  let browser;const stderr=[];child.stderr.on('data',data=>stderr.push(String(data)));
  try{
    const port=await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('Owned server startup timeout')),10000);
      child.once('exit',()=>{clearTimeout(timer);reject(Error('Owned server exited'));});
      child.stdout.once('data',data=>{clearTimeout(timer);try{resolve(JSON.parse(String(data)).port);}catch(e){reject(e);}});
    });
    browser=await chromium.launch({headless:true,channel:process.env.PREVNC_BROWSER_CHANNEL||'chrome'});
    const page=await browser.newPage({viewport:{width:1366,height:900}}),errors=[];
    page.on('pageerror',e=>errors.push(e.message));await page.goto('http://127.0.0.1:'+port);
    assert.equal(await page.title(),'Owned relay recovery test');
    const results={};
    for(const mode of (process.env.PREVNC_TEST_ORDER||'baseline,candidate').split(',')){
      results[mode]=await page.evaluate(async({mode,translated,soakMs})=>{
        const {VideoDecoderPipe}=await import('/'+mode+'/static/stream/video/video_decoder_pipe.js');
        const {DepacketizeVideoPipe}=await import('/'+mode+'/static/stream/video/depackitize_pipe.js');
        const {DepacketizeAudioPipe}=await import('/'+mode+'/static/stream/audio/depacketize_pipe.js');
        const {AudioDecoderPipe}=await import('/'+mode+'/static/stream/audio/audio_decoder_pipe.js');
        const {AudioMediaStreamTrackGeneratorPipe}=await import('/'+mode+'/static/stream/audio/media_stream_track_generator_pipe.js');
        const supported=VideoDecoder.isConfigSupported.bind(VideoDecoder);
        if(translated)VideoDecoder.isConfigSupported=config=>config.codec.startsWith('avc3')?Promise.resolve({supported:false}):supported(config);
        const [source,target]=document.querySelectorAll('canvas'),ctx=source.getContext('2d'),draw=target.getContext('2d');
        const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
        const percentile=(a,p)=>[...a].sort((a,b)=>a-b)[Math.min(a.length-1,Math.floor(a.length*p))];
        let phase='warm',offered=0,decoded=0,needKey=true,requests=0,maxQueue=0,lastAge=null,stopped=false;
        const ages={warm:[],slow:[],recovery:[]},gaps={warm:[],recovery:[]};let lastDraw=0;
        const audio=document.createElement('audio');audio.autoplay=true;audio.muted=true;document.body.append(audio);
        const audioTimes=new Map(),audioDecodeTimes=new Map(),audioAges={warm:[],slow:[],recovery:[]};
        let audioDecoded=0,audioEnergy=0,audioFrames=0,audioN=0;
        const fingerprint=bytes=>Array.from(bytes).join(','); // Owned tone only; never logged.
        const audioOutput=new AudioMediaStreamTrackGeneratorPipe({implementationName:'owned-muted-audio',setup(){},setTrack(track){audio.srcObject=new MediaStream([track]);void audio.play();},cleanup(){audio.srcObject=null;}});
        const submitAudio=audioOutput.submitSample.bind(audioOutput);
        audioOutput.submitSample=sample=>{
          const sentAt=audioDecodeTimes.get(sample.timestamp);audioDecodeTimes.delete(sample.timestamp);
          if(sentAt!==undefined)audioAges[phase].push(performance.now()-sentAt);
          const pcm=new Float32Array(sample.numberOfFrames);sample.copyTo(pcm,{planeIndex:0,format:'f32-planar'});
          for(const value of pcm)audioEnergy+=value*value;audioFrames+=sample.numberOfFrames;audioDecoded++;submitAudio(sample);
        };
        const audioDecoder=new AudioDecoderPipe(audioOutput);
        const audioPackets=new DepacketizeAudioPipe(audioDecoder);audioPackets.setup({channels:2,sampleRate:48000,samplesPerFrame:960});
        const decodeAudio=audioDecoder.decodeAndPlay.bind(audioDecoder);
        audioDecoder.decodeAndPlay=unit=>{const key=fingerprint(new Uint8Array(unit.data)),at=audioTimes.get(key);audioTimes.delete(key);audioDecodeTimes.set(unit.timestampMicroseconds,at);decodeAudio(unit);};
        const pipe=new VideoDecoderPipe({implementationName:'owned-canvas',setup(){},cleanup(){},pollRequestIdr(){return false;},
          submitFrame(frame){const now=performance.now();lastAge=now-frame.timestamp/1000;ages[phase].push(lastAge);
            if(gaps[phase]&&lastDraw)gaps[phase].push(now-lastDraw);lastDraw=now;draw.drawImage(frame,0,0);decoded++;frame.close();}});
        await pipe.setup({codec:'H264',fps:60,width:1920,height:1080});
        const depacketize=new DepacketizeVideoPipe(pipe);
        const ws=new WebSocket(location.origin.replace('http','ws')+'/ws/'+mode);ws.binaryType='arraybuffer';
        await new Promise((resolve,reject)=>{ws.onopen=resolve;ws.onerror=()=>reject(Error('Owned WebSocket failed'));});
        ws.onmessage=event=>{
          if(stopped)return;
          if(typeof event.data==='string'){if(JSON.parse(event.data).requestIdr){needKey=true;requests++;}return;}
          const bytes=new Uint8Array(event.data);
          if(bytes[0]===26&&bytes[1]===1){ws.send(bytes);return;}
          if(bytes[0]===3){audioPackets.submitPacket(bytes.slice(1).buffer);return;}
          if(bytes[0]!==2)return;
          depacketize.submitPacket(bytes.slice(1).buffer);maxQueue=Math.max(maxQueue,pipe.decoder.decodeQueueSize);
          if(pipe.pollRequestIdr()){needKey=true;requests++;}
        };
        const encoder=new VideoEncoder({error:error=>{throw error;},output:chunk=>{
          if(stopped||ws.readyState!==WebSocket.OPEN)return;
          const packet=new Uint8Array(chunk.byteLength+6);packet[0]=2;packet[1]=chunk.type==='key'?1:0;
          new DataView(packet.buffer).setUint32(2,chunk.timestamp%4294967296);chunk.copyTo(packet.subarray(6));ws.send(packet);offered++;
        }});
        encoder.configure({codec:'avc1.42E02A',width:1920,height:1080,bitrate:20000000,framerate:60,latencyMode:'realtime',avc:{format:'annexb'}});
        const audioEncoder=new AudioEncoder({error:error=>{throw error;},output:chunk=>{
          if(stopped||ws.readyState!==WebSocket.OPEN)return;
          const packet=new Uint8Array(chunk.byteLength+1);packet[0]=3;chunk.copyTo(packet.subarray(1));
          audioTimes.set(fingerprint(packet.subarray(1)),performance.now());ws.send(packet);
        }});
        audioEncoder.configure({codec:'opus',sampleRate:48000,numberOfChannels:2,bitrate:128000});
        const audioTimer=setInterval(()=>{
          const pcm=new Float32Array(960);for(let i=0;i<480;i++)pcm[i]=pcm[i+480]=.2*Math.sin(2*Math.PI*(440+audioN%40)*(audioN*480+i)/48000);
          const sample=new AudioData({format:'f32-planar',sampleRate:48000,numberOfFrames:480,numberOfChannels:2,timestamp:audioN++*10000,data:pcm});
          audioEncoder.encode(sample);sample.close();
        },10);
        let n=0;const timer=setInterval(()=>{
          ctx.fillStyle=n%2?'#174b5b':'#23335d';ctx.fillRect(0,0,1920,1080);ctx.fillStyle='#f7fafc';ctx.font='60px sans-serif';
          ctx.fillText('Owned frame '+n,80,180);ctx.fillRect(n*7%1800,400,100,200);
          const frame=new VideoFrame(source,{timestamp:Math.round(performance.now()*1000)});
          encoder.encode(frame,{keyFrame:needKey||n%120===0});needKey=false;n++;frame.close();
        },1000/60);
        try{
          await sleep(1800+soakMs);
          phase='slow';ws.send(JSON.stringify({delayMs:50}));await sleep(2000);
          phase='recovery';lastDraw=0;const recoveryStarted=performance.now();ws.send(JSON.stringify({delayMs:16}));
          await sleep(3000);
          const state=await (await fetch('/state/'+mode)).json();
          return {actualDecodedFrames:decoded,offered,translated:!!pipe.translator,maxDecodeQueue:maxQueue,idrRequests:requests,
            warmDraws:ages.warm.length,warmSampleExcludesFirstDraws:80,
            warmAgeP50Ms:percentile(ages.warm.slice(80),.5),warmAgeP95Ms:percentile(ages.warm.slice(80),.95),
            recoveryLastFrameAgeMs:lastAge,recoveryAgeP50Ms:percentile(ages.recovery,.5),recoveryAgeP95Ms:percentile(ages.recovery,.95),
            recoveryDraws:ages.recovery.length,recoveryObservedMs:performance.now()-recoveryStarted,
            audio:{decodedPackets:audioDecoded,rms:Math.sqrt(audioEnergy/audioFrames),recoveryLastDecodeAgeMs:audioAges.recovery.at(-1),
              recoveryDecodeAgeP95Ms:percentile(audioAges.recovery,.95),sampleRate:48000,channels:2,bitrate:128000,
              writerError:audioOutput.writerError||null},
            warmFrameIntervalP95Ms:percentile(gaps.warm.slice(20),.95),size:[target.width,target.height],
            encoderQuality:{width:1920,height:1080,fps:60,bitrate:20000000},relay:state};
        }finally{
          clearInterval(timer);clearInterval(audioTimer);stopped=true;encoder.close();audioEncoder.close();
          pipe.cleanup();audioDecoder.cleanup();audio.remove();ws.close();VideoDecoder.isConfigSupported=supported;
        }
      },{mode,translated:process.env.PREVNC_FORCE_TRANSLATOR==='1',soakMs:Number(process.env.PREVNC_SOAK_MS||0)});
    }
    assert(results.baseline.relay.peakLegacyQueue>40);
    assert(results.candidate.relay.peakVideoQueued<=5);assert(results.candidate.relay.probeSupported);
    assert(results.candidate.recoveryLastFrameAgeMs<200);
    assert(results.baseline.recoveryLastFrameAgeMs>500);
    assert(results.baseline.recoveryLastFrameAgeMs>results.candidate.recoveryLastFrameAgeMs*3);
    assert(results.candidate.actualDecodedFrames>100);assert.equal(results.candidate.size[0],1920);assert.equal(results.candidate.size[1],1080);
    assert(results.candidate.audio.decodedPackets>100&&results.candidate.audio.rms>.05);
    assert(results.candidate.audio.recoveryLastDecodeAgeMs<200);assert.equal(results.candidate.audio.writerError,null);
    assert.equal(errors.length,0,errors.join('\n'));
    const report={scope:'Actual owned H264/WebSocket/decoder/canvas with isolated egress limits, not a school-WAN claim',browser:process.env.PREVNC_BROWSER_CHANNEL||'chrome',results,errors};
    console.log(JSON.stringify(report,null,2));fs.writeFileSync(path.join(out,'relay-recovery-'+(process.env.PREVNC_BROWSER_CHANNEL||'chrome')+'.json'),JSON.stringify(report,null,2));
    await page.screenshot({path:path.join(out,'relay-owned-'+(process.env.PREVNC_BROWSER_CHANNEL||'chrome')+'.png')});
    assert(!stderr.some(line=>/Traceback|Error handling request/.test(line)),stderr.join('\n'));
  }finally{
    await browser?.close();child.stdin.end();
    if(child.exitCode===null)await new Promise(resolve=>{
      const timer=setTimeout(()=>{child.kill();resolve();},2000);
      child.once('exit',()=>{clearTimeout(timer);resolve();});
    });
  }
})().catch(error=>{console.error(error.stack||error);process.exitCode=1;});
