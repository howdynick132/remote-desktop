// Exercise the pinned packet parser with real ByteBuffer, without a host stream.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const dir=path.join(__dirname,'../vendor/moonlight-web/package/static/stream');
const uri=s=>'data:text/javascript;base64,'+Buffer.from(s).toString('base64');
(async()=>{
  let source=fs.readFileSync(path.join(dir,'video/depackitize_pipe.js'),'utf8')
    .replace('"../buffer.js"',JSON.stringify(uri(fs.readFileSync(path.join(dir,'buffer.js'),'utf8'))))
    .replace('import { addPipePassthrough } from "../pipeline/pipes.js";', 'const addPipePassthrough=()=>{};')
    .replace('import { allVideoCodecs } from "../video.js";', 'const allVideoCodecs=()=>[];');
  const {DepacketizeVideoPipe}=await import(uri(source));
  const units=[],pipe=new DepacketizeVideoPipe({implementationName:'test',submitDecodeUnit:u=>units.push(u)});
  for(const timestamp of [4294967000,4294967290,1234,17900,0,16667]){
    const packet=new ArrayBuffer(6),view=new DataView(packet);
    view.setUint8(0,1);view.setUint32(1,timestamp);view.setUint8(5,42);
    pipe.submitPacket(packet);
  }
  assert.deepEqual(units.map(u=>u.durationMicroseconds),[4294967000,290,0,16666,0,16667]);
  assert(units.every(u=>u.data.byteLength===1&&new Uint8Array(u.data)[0]===42));
  console.log('PASS video timestamp wrap/reset: non-negative durations and intact frame data');
})().catch(e=>{console.error(e);process.exitCode=1;});
