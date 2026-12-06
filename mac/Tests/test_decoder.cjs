const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../web/assets/video-decoder.js'),'utf8');
const modulePromise=import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
const config={codec:'avc1.64002A',width:1710,height:1112,description:'AQ=='};
function packet(key=true) {
  const result=new Uint8Array(11); result[0]=2; result[1]=key?1:0;
  new DataView(result.buffer).setBigUint64(2,123n,false); result[10]=9; return result;
}
async function setup(supported) {
  const {RemoteVideoDecoder}=await modulePromise;
  const checked=[], instances=[], errors=[], reports=[], outputs=[];
  class Mock {
    static async isConfigSupported(value) {
      checked.push(value.hardwareAcceleration);
      return {supported:supported(value.hardwareAcceleration)};
    }
    constructor(callbacks) {this.callbacks=callbacks;this.state='unconfigured';this.decodeQueueSize=0;this.configures=0;this.chunks=[];instances.push(this);}
    configure(value) {this.config=value;this.state='configured';this.configures++;}
    decode(value) {assert.equal(this.state,'configured');this.chunks.push(value);}
    reset() {this.state='unconfigured';this.decodeQueueSize=0;}
    close() {this.state='closed';}
  }
  class Chunk {constructor(value){Object.assign(this,value);}}
  const decoder=new RemoteVideoDecoder({output:frame=>outputs.push(frame),error:e=>errors.push(e),report:(...args)=>reports.push(args)},Mock,Chunk);
  return {decoder,checked,instances,errors,reports,outputs};
}
test('unsupported hardware falls back to no-preference before configuring',async()=>{
  const s=await setup(mode=>mode==='no-preference');
  await s.decoder.configure(config);
  assert.deepEqual(s.checked,['prefer-hardware','no-preference']);
  assert.equal(s.instances[0].config.hardwareAcceleration,'no-preference');
  assert.equal(s.errors.length,0);
});
test('software is available when both earlier paths are unsupported',async()=>{
  const s=await setup(mode=>mode==='prefer-software'); await s.decoder.configure(config);
  assert.equal(s.instances[0].config.hardwareAcceleration,'prefer-software');
});
test('working hardware remains preferred',async()=>{
  const s=await setup(()=>true);await s.decoder.configure(config);
  assert.deepEqual(s.checked,['prefer-hardware']);
});
test('asynchronous hardware failure retries browser-selected decoding',async()=>{
  const s=await setup(()=>true);await s.decoder.configure(config);
  s.instances[0].callbacks.error(new DOMException('Unsupported configuration','OperationError'));
  await s.decoder.selection;
  assert.equal(s.instances[0].state,'closed');
  assert.equal(s.instances[1].config.hardwareAcceleration,'no-preference');
  assert.equal(s.errors.length,0);
});
test('queue overflow reconfigures after reset and waits for a keyframe',async()=>{
  const s=await setup(()=>true);await s.decoder.configure(config);
  const native=s.instances[0];native.decodeQueueSize=4;
  s.decoder.push(packet(false));
  assert.equal(native.configures,2);assert.equal(native.state,'configured');assert.equal(native.chunks.length,0);
  s.decoder.push(packet());assert.equal(native.chunks.length,1);assert.equal(native.chunks[0].type,'key');
});
test('repeated IDR config does not repeatedly rebuild the decoder',async()=>{
  const s=await setup(()=>true);await s.decoder.configure(config);await s.decoder.configure({...config});
  assert.equal(s.instances.length,1);assert.equal(s.checked.length,1);
});
test('all unsupported modes fail once and do not repeat each keyframe',async()=>{
  const s=await setup(()=>false);await s.decoder.configure(config);await s.decoder.configure(config);
  assert.equal(s.errors.length,1);assert.equal(s.errors[0].name,'NotSupportedError');assert.equal(s.checked.length,3);
});
test('close during support probing cannot resurrect a decoder',async()=>{
  const s=await setup(()=>true);const pending=s.decoder.configure(config);s.decoder.close();await pending;
  assert.equal(s.instances.length,0);assert.equal(s.decoder.state,'closed');
});
test('packets during support probing are dropped and a fresh keyframe recovers',async()=>{
  const s=await setup(()=>true);const pending=s.decoder.configure(config);s.decoder.push(packet());await pending;
  s.decoder.push(packet(false));assert.equal(s.instances[0].chunks.length,0);
  s.decoder.push(packet());assert.equal(s.instances[0].chunks.length,1);
});
