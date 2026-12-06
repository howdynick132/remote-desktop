// Actual pinned decoder/parser with a controllable WebCodecs executor.
// Real hardware decoding is tested separately by browser_decoder_recovery.cjs.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const staged=process.env.PREVNC_TEST_STATIC,original=process.env.PREVNC_ORIGINAL_STATIC;
const read=(base,name)=>fs.readFileSync(path.join(base,name),'utf8');
const strip=s=>s.replace(/^import .*;\r?\n/gm,'');
const uri=s=>'data:text/javascript;base64,'+Buffer.from(s).toString('base64');
let now=0,translated=false,probeGate=null;
globalThis.performance={now:()=>now};
class Decoder {
  static async isConfigSupported(config){if(probeGate)await probeGate;return {supported:!translated||!config.codec.startsWith('avc3')};}
  constructor(callbacks){this.callbacks=callbacks;this.state='unconfigured';this.decodeQueueSize=0;this.decoded=[];this.resets=0;}
  configure(config){assert.notEqual(this.state,'closed');this.config=config;this.state='configured';}
  decode(chunk){assert.equal(this.state,'configured');this.decodeQueueSize++;this.decoded.push(chunk);}
  reset(){assert.notEqual(this.state,'closed');this.decodeQueueSize=0;this.resets++;this.state='unconfigured';}
  close(){this.state='closed';}
}
globalThis.VideoDecoder=Decoder;
globalThis.EncodedVideoChunk=class {constructor(value){Object.assign(this,value);}};
const key=()=>({type:'key',data:Uint8Array.from([0,0,0,1,0x67,0x42,0xe0,0x2a,0x80,0,0,1,0x68,0x80,0,0,1,0x65,0x80]).buffer,timestampMicroseconds:1,durationMicroseconds:16667});
const delta=()=>({type:'delta',data:Uint8Array.from([0,0,1,0x41,0x80]).buffer,timestampMicroseconds:2,durationMicroseconds:16667});
(async()=>{
  globalThis.decoderBytes=await import(uri(read(staged,'buffer.js')));
  const translator=await import(uri('const {ByteBuffer}=globalThis.decoderBytes;const numToHex=n=>n.toString(16).padStart(2,"0");\n'+strip(read(staged,'video/annex_b_translator.js'))));
  globalThis.decoderTranslator=translator;
  const base=()=>({implementationName:'owned',setup(){},pollRequestIdr(){return false;},cleanup(){},reportStats(){},submitFrame(frame){frame.close();}});
  async function moduleFor(dir){return import(uri('const globalObject=()=>globalThis;const emptyVideoCodecs=()=>({});const maybeVideoCodecs=emptyVideoCodecs;\n'+
    'const {H264StreamVideoTranslator,H265StreamVideoTranslator,VIDEO_DECODER_CODECS_OUT_OF_BAND}=globalThis.decoderTranslator;\n'+read(dir,'pipeline/pipes.js')+'\n'+strip(read(dir,'video/video_decoder_pipe.js'))));}
  async function probe(dir,verify){
    const {VideoDecoderPipe}=await moduleFor(dir);translated=true;now=0;
    const pipe=new VideoDecoderPipe(base());await pipe.setup({codec:'H264',fps:60});pipe.submitDecodeUnit(key());
    assert(pipe.translator,'Forced out-of-band path was not selected');
    pipe.decoder.decodeQueueSize=99;const requested=pipe.pollRequestIdr();
    const translatorQueueAfterRecovery=pipe.decoder.decodeQueueSize;
    if(verify){
      assert(requested);assert.equal(translatorQueueAfterRecovery,0,'Translator did not flush the REAL decoder');
      const before=pipe.decoder.decoded.length;
      for(let i=0;i<1000;i++){pipe.submitDecodeUnit(delta());assert(!pipe.pollRequestIdr(),'IDR flood within cooldown');}
      assert.equal(pipe.decoder.decoded.length,before,'Dependent delta decoded after reset');
      now=251;assert(pipe.pollRequestIdr(),'Lost keyframe request cannot retry');
      pipe.submitDecodeUnit(key());assert.equal(pipe.decoder.decoded.length,before+1);assert.equal(pipe.needsKeyFrame,false);
      pipe.decoder.decodeQueueSize=0;assert(!pipe.pollRequestIdr());
      for(let i=0;i<600;i++){pipe.decoder.decodeQueueSize=0;pipe.submitDecodeUnit(delta());}
      assert.equal(pipe.decoder.decoded.length,before+601,'Normal playback unnecessarily dropped frames');
      pipe.cleanup();pipe.cleanup();pipe.submitDecodeUnit(key());
      let retiredClosed=0;pipe.onOutput({close(){retiredClosed++;}});assert.equal(retiredClosed,1);
    }else pipe.cleanup();
    translated=false;let release;probeGate=new Promise(resolve=>{release=resolve;});
    const pending=new VideoDecoderPipe(base()),setup=pending.setup({codec:'H264',fps:60});
    let maxSetupQueue=0;
    for(let i=0;i<10000;i++){pending.submitDecodeUnit(i%60===0?key():delta());maxSetupQueue=Math.max(maxSetupQueue,pending.bufferedUnits.length);}
    const retainedBeforeSetup=pending.bufferedUnits.length;probeGate=null;release();await setup;
    if(verify){assert(maxSetupQueue<=5);assert(pending.decoder.decoded.length<=5);assert.equal(pending.bufferedUnits.length,0);}
    pending.cleanup();
    if(verify){
      let resume;probeGate=new Promise(resolve=>{resume=resolve;});const retired=new VideoDecoderPipe(base());
      const lateSetup=retired.setup({codec:'H264',fps:60});retired.cleanup();probeGate=null;resume();await lateSetup;
      assert.equal(retired.decoder.state,'closed','Retired async setup reopened decoder');
      // Admission bound applies before decode(), without requiring the caller
      // to poll between a burst of packets.
      const burst=new VideoDecoderPipe(base());await burst.setup({codec:'H264',fps:60});let max=0;
      for(let i=0;i<10000;i++){burst.submitDecodeUnit(i%60===0?key():delta());max=Math.max(max,burst.decoder.decodeQueueSize);}
      assert(max<=5);assert(burst.droppedDecodeUnits>9000);burst.cleanup();
      translated=true;
      const noHeaders=new VideoDecoderPipe(base());await noHeaders.setup({codec:'H264',fps:60});
      noHeaders.submitDecodeUnit({...delta(),type:'key'});
      assert.equal(noHeaders.decoder.decoded.length,0,'Unconfigured translator tried decoding');
      assert(noHeaders.pollRequestIdr());noHeaders.submitDecodeUnit(key());assert.equal(noHeaders.decoder.decoded.length,1);noHeaders.cleanup();
    }
    return {translatorQueueAfterRecovery,maxSetupQueue,retainedBeforeSetup};
  }
  const before=await probe(original,false),after=await probe(staged,true);
  console.log(JSON.stringify({executorModel:true,actualPinnedClasses:true,before,after}));
})().catch(e=>{console.error(e.stack);process.exitCode=1;});
