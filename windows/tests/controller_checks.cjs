// Actual adapter and pinned Moonlight packet serialization. No host input.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const uri=s=>'data:text/javascript;base64,'+Buffer.from(s).toString('base64');
(async()=>{
  const {ControllerBridge,controllerState}=await import(uri(fs.readFileSync(path.join(root,'web/assets/controller.js'),'utf8')));
  const bytes=await import(uri(fs.readFileSync(path.join(root,'vendor/moonlight-web/package/static/stream/buffer.js'),'utf8')));
  globalThis.controllerTestBytes=bytes;
  const inputSource=fs.readFileSync(path.join(root,'vendor/moonlight-web/package/static/stream/input.js'),'utf8')
    .replace(/^import .*;\r?\n/gm,'');
  const bindings=fs.readFileSync(path.join(root,'vendor/moonlight-web/package/static/api_bindings.js'),'utf8');
  const {StreamInput}=await import(uri(bindings+'\n'+
    `const {ByteBuffer,I16_MAX,U16_MAX,U8_MAX}=globalThis.controllerTestBytes; const showNotification=()=>{};\n`+inputSource));
  const input=new StreamInput(),sent=[];
  const channel=kind=>({ws:{readyState:1},send:data=>sent.push({kind,bytes:new Uint8Array(data)})});
  input.connected=true;input.controllers=channel('control');input.controllerInputs=Array.from({length:4},(_,i)=>channel(i));
  const pad=index=>({index,mapping:'standard',connected:true,buttons:Array.from({length:17},()=>({pressed:false,value:0})),axes:[0,0,0,0]});
  let pads=[pad(7)],active=true,clock=0,activity=0;
  const updates=[],bridge=new ControllerBridge(input,{read:()=>pads,active:()=>active,now:()=>clock,onChange:s=>updates.push(s),onInput:()=>activity++});
  const tick=()=>{clock+=17;bridge.update();};
  tick();assert.equal(bridge.status.count,1);assert.equal(sent[0].kind,'control');assert.equal(sent[0].bytes[0],0);assert.equal(sent[0].bytes[1],0);
  // Controller plugged in before the page opened is discovered without an event.
  assert.equal(sent[1].kind,0);assert.equal(sent[1].bytes.length,15);
  for(const [button,flag] of [[0,4096],[1,8192],[2,16384],[3,32768],[8,32],[9,16],[12,1],[15,8]]){
    pads[0].buttons.forEach(b=>b.pressed=false);pads[0].buttons[button].pressed=true;
    assert.equal(controllerState(pads[0]).buttonFlags,flag);
  }
  pads[0].buttons.forEach(b=>b.pressed=false);pads[0].buttons[0].pressed=true;
  pads[0].buttons[6].value=0.5;pads[0].buttons[7].value=1;pads[0].axes=[0.25,-0.5,-1,1];
  tick();let packet=new DataView(sent.at(-1).bytes.buffer);
  // Verify the real pinned serializer, including its network byte order/Y flip.
  assert.equal(packet.getUint32(1),4096);assert.equal(packet.getUint8(5),127);assert.equal(packet.getUint8(6),255);
  assert.equal(packet.getInt16(7),8191);assert.equal(packet.getInt16(9),16383);
  assert.equal(packet.getInt16(11),-32767);assert.equal(packet.getInt16(13),-32767);
  assert(activity>0);
  // Stable slot IDs differ from browser indexes; removing/reusing slot zero
  // must not send remove(7), collide with slot one, or stop later controllers.
  pads.push(pad(12));tick();assert.equal(bridge.status.count,2);
  sent.length=0;pads.shift();tick();
  assert(sent.some(p=>p.kind==='control'&&p.bytes[0]===1&&p.bytes[1]===0));
  assert(sent.some(p=>p.kind===1));
  pads.push(pad(22));tick();assert.equal(bridge.slots.get(22).slot,0);
  // Full snapshots resend release state even when a previous packet was lost.
  sent.length=0;tick();tick();assert.equal(sent.filter(p=>p.kind===0).length,2);
  active=false;sent.length=0;tick();assert.equal(bridge.status.count,0);
  assert.equal(sent.filter(p=>p.kind==='control'&&p.bytes[0]===1).length,2);
  assert(sent.filter(p=>p.kind!=='control').every(p=>p.bytes.slice(1).every(v=>v===0)));
  sent.length=0;tick();assert.equal(sent.length,0);
  active=true;tick();assert.equal(bridge.status.count,2);
  bridge.suspend();sent.length=0;tick();assert.equal(sent.length,0);assert.equal(bridge.status.paused,true);
  bridge.resume();tick();assert.equal(bridge.status.count,2);
  // No silent queued connect during setup. Reconnect/fallback re-registers.
  input.controllers.ws.readyState=0;sent.length=0;tick();assert.equal(bridge.status.ready,false);
  input.controllers=channel('control');tick();assert.equal(bridge.status.count,2);
  const adds=sent.filter(p=>p.kind==='control'&&p.bytes[0]===0).length;assert.equal(adds,2);
  input.controllers=channel('control');sent.length=0;tick();
  assert.equal(sent.filter(p=>p.kind==='control'&&p.bytes[0]===0).length,2);
  // Nonstandard and malformed devices never kill rendering or send NaN axes.
  pads=[{...pad(0),mapping:''},{...pad(1),buttons:[],axes:[]}];tick();assert.equal(bridge.status.unsupported,2);assert.equal(bridge.status.count,0);
  const invalid=pad(3);invalid.axes=[NaN,Infinity,-Infinity,2];invalid.buttons[6].value=-4;invalid.buttons[7].value=NaN;
  assert.deepEqual(controllerState(invalid),{buttonFlags:0,leftTrigger:0,rightTrigger:0,leftStickX:0,leftStickY:0,rightStickX:0,rightStickY:1});
  pads=[pad(3)];input.controllerInputs[0]=channel(0);input.controllerInputs[0].ws.readyState=0;tick();
  assert.equal(bridge.slots.get(3).slot,1);
  bridge.read=()=>{throw Error('denied')};tick();assert.equal(bridge.status.blocked,true);assert.equal(bridge.status.count,0);
  bridge.read=()=>[pad(3)];tick();bridge.stop();sent.length=0;tick();assert.equal(sent.length,0);
  console.log('PASS: real Moonlight controller bytes, ABXY/analog mapping, preconnected pads, sparse indexes, slot reuse, packet-loss refresh, blur neutralization, channel readiness/fallback, unsupported devices, API denial, cleanup');
})().catch(e=>{console.error(e);process.exitCode=1;});
