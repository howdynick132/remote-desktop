// Bounded numeric diagnostics only. Never export raw RTC reports, identifiers,
// addresses, SDP, input events, text, screenshots or audio. Internal report IDs
// are used only to avoid differencing counters from unrelated streams.
const finite=value=>typeof value==='number'&&Number.isFinite(value);
const rounded=value=>finite(value)?Math.round(value*100)/100:null;
function delta(current,previous,key){
  return finite(current?.[key])&&finite(previous?.[key])&&current[key]>=previous[key]
    ?current[key]-previous[key]:null;
}
function mean(current,previous,total,count){
  const amount=delta(current,previous,total),samples=delta(current,previous,count);
  return amount!==null&&samples>0?amount*1000/samples:null;
}
export class MediaClock {
  constructor(now=()=>performance.now()){this.now=now;this.reset();}
  reset(){this.base=null;this.last=null;this.drift=null;}
  frame(timestampMicroseconds){
    if(!finite(timestampMicroseconds)||timestampMicroseconds<0)return;
    const time=this.now(),media=timestampMicroseconds/1000;
    if(this.last!==null&&media<=this.last)this.reset(); // frozen, wrap, reset or new pipeline
    const advancing=this.last!==null;
    this.last=media;
    const offset=time-media;
    this.base=this.base===null?offset:Math.min(this.base,offset);
    this.drift=advancing?rounded(Math.max(0,offset-this.base)):null;
  }
}
export class RealtimeHealth {
  constructor({now=()=>performance.now(),limit=120}={}){
    this.now=now;this.limit=finite(limit)?Math.max(1,Math.min(300,limit)):120;this.previous=new Map();
    this.peer=null;this.history=[];this.lastAt=null;this.lastFrames=0;this.visible=false;
    this.current={protocol:1,transport:'unknown',route:'unknown'};
  }
  sample({report,peer=null,transport='unknown',stats={},frames=0,frameAgeMs=null,mediaDriftMs=null,visible=true,inputBufferedBytes=0}={}){
    const now=this.now(),elapsed=this.lastAt===null?null:now-this.lastAt;
    if(peer!==this.peer){this.previous.clear();this.peer=peer;}
    const point={protocol:1,transport:['webrtc','web_socket'].includes(transport)?transport:'unknown',
      route:'unknown',visible:!!visible,rttMs:transport==='web_socket'?rounded(stats.browserRtt):null,
      videoJitterBufferMs:null,audioJitterBufferMs:null,decodeMs:null,receiveMbps:null,
      videoPendingFrames:rounded(stats.video?.videoPendingFrames),
      videoDroppedOutputFrames:rounded(stats.video?.videoDroppedOutputFrames),
      lossPercent:null,receivedFps:null,freezeDelta:null,
      hostProcessingMs:rounded(stats.avgHostProcessingLatencyMs),
      presentedFps:elapsed>0&&frames>=this.lastFrames?rounded((frames-this.lastFrames)*1000/elapsed):null,
      frameAgeMs:rounded(frameAgeMs),mediaDriftMs:rounded(mediaDriftMs),inputBufferedBytes:rounded(inputBufferedBytes),
      timerLateMs:visible&&this.visible&&elapsed!==null?rounded(Math.max(0,elapsed-1000)):null};
    const pipeline=typeof stats.videoPipeline==='string'?stats.videoPipeline:'';
    point.videoOutput=pipeline.includes('video_media_stream_track_generator')?'track-generator':
      pipeline.includes('canvas')?'canvas':pipeline.includes('video_element')?'video-element':'unknown';
    const next=new Map();
    if(report){
      let pair;
      for(const value of report.values()){
        if(value.type==='transport'&&value.selectedCandidatePairId)pair=report.get(value.selectedCandidatePairId);
      }
      if(!pair)for(const value of report.values())if(value.type==='candidate-pair'&&value.state==='succeeded'&&value.nominated){pair=value;break;}
      if(pair){
        point.rttMs=rounded(finite(pair.currentRoundTripTime)?pair.currentRoundTripTime*1000:null);
        const local=report.get(pair.localCandidateId),remote=report.get(pair.remoteCandidateId);
        if(local&&remote)point.route=local.candidateType==='relay'||remote.candidateType==='relay'?'relay':'direct';
      }
      for(const value of report.values()){
        if(value.type!=='inbound-rtp'||value.isRemote)continue;
        const kind=value.kind??value.mediaType;
        if(kind!=='video'&&kind!=='audio')continue;
        // Save only the counters used for deltas, never the rest of the report.
        const counters={};
        for(const key of ['timestamp','jitterBufferDelay','jitterBufferEmittedCount','totalDecodeTime',
          'framesDecoded','bytesReceived','packetsReceived','packetsLost','freezeCount'])counters[key]=value[key];
        next.set(value.id,counters);
        const previous=this.previous.get(value.id);
        if(!previous||!finite(value.timestamp)||value.timestamp<=previous.timestamp)continue;
        const jitter=mean(value,previous,'jitterBufferDelay','jitterBufferEmittedCount');
        if(kind==='audio'){point.audioJitterBufferMs=rounded(jitter);continue;}
        point.videoJitterBufferMs=rounded(jitter);
        point.decodeMs=rounded(mean(value,previous,'totalDecodeTime','framesDecoded'));
        const milliseconds=value.timestamp-previous.timestamp;
        const bytes=delta(value,previous,'bytesReceived'),decoded=delta(value,previous,'framesDecoded');
        point.receiveMbps=rounded(bytes===null?null:bytes*8/milliseconds/1000);
        point.receivedFps=rounded(decoded===null?null:decoded*1000/milliseconds);
        const received=delta(value,previous,'packetsReceived'),lost=delta(value,previous,'packetsLost');
        point.lossPercent=rounded(received!==null&&lost!==null&&received+lost>0?lost*100/(received+lost):null);
        point.freezeDelta=delta(value,previous,'freezeCount');
      }
    }
    this.previous=next;this.lastAt=now;this.lastFrames=frames;this.visible=visible;
    point.signals=[];
    if(visible){
      if(point.inputBufferedBytes>=16384)point.signals.push('input-backpressure');
      if(point.timerLateMs>100)point.signals.push('browser-scheduling');
      if(point.rttMs>150||point.lossPercent>2||point.videoJitterBufferMs>80)point.signals.push('network-or-receiver');
      if(point.decodeMs>1000/60)point.signals.push('decode-pressure');
      if(frames>0&&point.frameAgeMs>1500)point.signals.push('frame-stall');
      if(point.mediaDriftMs>150)point.signals.push('media-falling-behind');
      if(point.videoPendingFrames>1)point.signals.push('video-output-backpressure');
    }
    this.current=point;this.history.push({...point,atMs:rounded(now),signals:[...point.signals]});
    if(this.history.length>this.limit)this.history.shift();
    return this.snapshot();
  }
  snapshot(){return {...this.current,signals:[...(this.current.signals??[])]};}
  timeline(){return this.history.map(point=>({...point,signals:[...point.signals]}));}
}
