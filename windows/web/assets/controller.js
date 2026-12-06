// Standard Gamepad API -> Moonlight's native controller channels. No key mapping,
// browser extensions, controller identifiers, or input values in logs/telemetry.
const BUTTONS=[0x1000,0x2000,0x4000,0x8000,0x100,0x200,0,0,0x20,0x10,0x40,0x80,1,2,4,8,0x400];
const SUPPORTED=BUTTONS.reduce((mask,button)=>mask|button,0);
const number=(value,min,max)=>Number.isFinite(value)?Math.max(min,Math.min(max,value)):0;
export function controllerState(pad) {
  let buttonFlags=0;
  BUTTONS.forEach((flag,index)=>{if(pad.buttons[index]?.pressed)buttonFlags|=flag;});
  return {buttonFlags,leftTrigger:number(pad.buttons[6]?.value,0,1),rightTrigger:number(pad.buttons[7]?.value,0,1),
    leftStickX:number(pad.axes[0],-1,1),leftStickY:number(pad.axes[1],-1,1),
    rightStickX:number(pad.axes[2],-1,1),rightStickY:number(pad.axes[3],-1,1)};
}
const neutral=()=>controllerState({buttons:[],axes:[]});
function channelReady(channel) {
  if(channel?.channel)return channel.channel.readyState==='open';
  return channel?.ws?.readyState===1;
}
export class ControllerBridge {
  constructor(input,{read=()=>navigator.getGamepads?.()||[],active=()=>!document.hidden&&document.hasFocus(),
    now=()=>performance.now(),onChange=()=>{},onInput=()=>{}}={}) {
    Object.assign(this,{input,read,active,now,onChange,onInput});
    this.slots=new Map();this.transport=null;this.lastPoll=-Infinity;this.stopped=false;this.focused=true;
    this.summary='';this.status={count:0,ready:false,paused:false,unsupported:0};
  }
  report(status) {
    this.status=status;
    const summary=JSON.stringify(status);
    if(summary!==this.summary){this.summary=summary;this.onChange(status);}
  }
  remove(index) {
    const entry=this.slots.get(index);if(!entry)return;
    // Always neutralize before removal; the reliable lifecycle message also
    // destroys the host device if its final state packet is lost in transit.
    try{this.input.sendController(entry.slot,neutral());}catch{}
    try{this.input.sendControllerRemove(entry.slot);}catch{}
    this.slots.delete(index);
  }
  release() {for(const index of [...this.slots.keys()])this.remove(index);this.lastPoll=-Infinity;}
  suspend(){this.focused=false;this.release();this.report({...this.status,count:0,paused:true});}
  resume(){this.focused=true;this.lastPoll=-Infinity;}
  update() {
    if(this.stopped)return;
    const input=this.input,ready=!!input.connected&&channelReady(input.controllers);
    const paused=!this.focused||!this.active();
    if(!ready||paused){this.release();this.report({count:0,ready,paused,unsupported:0});return;}
    if(this.transport!==input.controllers){
      // A replacement transport has a new host controller registry. Do not
      // carry stale "already registered" state across WebRTC/WSS fallback.
      this.slots.clear();this.transport=input.controllers;this.lastPoll=-Infinity;
    }
    const now=this.now();
    if(now-this.lastPoll<1000/120)return;
    this.lastPoll=now;
    let pads;
    try{pads=Array.from(this.read()||[]).filter(p=>p&&p.connected!==false);}
    catch{this.release();this.report({count:0,ready,paused:false,unsupported:0,blocked:true});return;}
    const supported=pads.filter(p=>p.mapping==='standard'&&p.buttons?.length>=16&&p.axes?.length>=4);
    for(const [index,entry] of this.slots){
      if(!supported.some(p=>p.index===index)||entry.channel!==input.controllerInputs[entry.slot])this.remove(index);
    }
    for(const pad of supported){
      let entry=this.slots.get(pad.index);
      if(!entry){
        const used=new Set([...this.slots.values()].map(e=>e.slot));
        const slot=Array.from({length:4},(_,i)=>i).find(i=>!used.has(i)&&channelReady(input.controllerInputs[i]));
        if(slot===undefined)continue;
        // Rumble is not advertised: baseline browser forwarding needs no
        // controller-specific haptic permissions or rejected effect promises.
        try{input.sendControllerAdd(slot,SUPPORTED,0);}catch{continue;}
        entry={slot,channel:input.controllerInputs[slot]};this.slots.set(pad.index,entry);
      }
      if(!channelReady(entry.channel)){this.remove(pad.index);continue;}
      const state=controllerState(pad);
      try{
        // Full snapshots (including releases) at <=120Hz recover packet loss
        // without accumulating a change-event queue. Analog precision is kept.
        input.sendController(entry.slot,state);
        if(state.buttonFlags||state.leftTrigger||state.rightTrigger||
          Math.abs(state.leftStickX)>0.15||Math.abs(state.leftStickY)>0.15||
          Math.abs(state.rightStickX)>0.15||Math.abs(state.rightStickY)>0.15)this.onInput();
      }catch{this.remove(pad.index);}
    }
    this.report({count:this.slots.size,ready,paused:false,unsupported:pads.length-supported.length});
  }
  stop(){if(this.stopped)return;this.release();this.stopped=true;}
}
