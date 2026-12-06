// Pointer motion is disposable; keyboard/button releases are not. Bound stale
// motion queued behind a congested transport without changing normal input.
// This cannot cancel bytes already inside TCP or guarantee remote key-up time.
export class InputPressure {
  constructor(limit=16384,now=()=>performance.now()) {
    this.limit=limit;this.now=now;this.wrapped=new Map();this.dropped=0;
    this.peak=0;this.congestedAt=null;this.lastBuffered=0;
    this.latestAbsolute=null;this.input=null;this.coalesced=0;
  }
  buffered(channel) {
    try {
      const value=channel?.estimatedBufferedBytes?.() ?? channel?.channel?.bufferedAmount ?? channel?.ws?.bufferedAmount ?? 0;
      return Number.isFinite(value)?Math.max(0,value):0;
    }catch{return 0;}
  }
  observe(input) {
    this.input=input;
    if(this.latestAbsolute?.channel!==input?.mouseAbsolute)this.latestAbsolute=null;
    const active=new Set([input?.mouseRelative,input?.mouseAbsolute]);
    for(const [channel,{original,send}] of this.wrapped)if(!active.has(channel)) {
      if(channel.send===send)channel.send=original;
      this.wrapped.delete(channel);
    }
    for(const name of ['mouseRelative','mouseAbsolute']) {
      const channel=input?.[name];
      if(!channel?.send||this.wrapped.has(channel))continue;
      const original=channel.send;
      const pressure=this;
      function send(message) {
        const opcode=message instanceof ArrayBuffer?new Uint8Array(message)[0]:
          ArrayBuffer.isView(message)?new Uint8Array(message.buffer,message.byteOffset,message.byteLength)[0]:undefined;
        const bytes=pressure.buffered(channel);
        pressure.lastBuffered=bytes;pressure.peak=Math.max(pressure.peak,bytes);
        if(bytes>=pressure.limit) {
          pressure.congestedAt??=pressure.now();
          // Only motion opcodes: never drop clicks, releases, scroll, touch,
          // keyboard, gamepad state, or unknown/extension packets.
          if((name==='mouseRelative'&&opcode===0)||(name==='mouseAbsolute'&&opcode===1)) {
            if(name==='mouseAbsolute'&&message.byteLength===9){
              // Absolute position is a state, not a history: retain ONE latest
              // value, so a stationary pointer catches up after congestion.
              const bytes=message instanceof ArrayBuffer?new Uint8Array(message):new Uint8Array(message.buffer,message.byteOffset,message.byteLength);
              pressure.latestAbsolute={channel,message:Uint8Array.from(bytes).buffer};
            }
            pressure.dropped++;return;
          }
        }else pressure.congestedAt=null;
        if(name==='mouseAbsolute'&&opcode===1)pressure.latestAbsolute=null;
        return original.call(this,message);
      }
      channel.send=send;
      this.wrapped.set(channel,{original,send});
    }
  }
  discardMotion(){this.latestAbsolute=null;}
  flush(){
    const pending=this.latestAbsolute;
    if(!pending)return;
    if(this.input?.getConfig?.().mouseMode!=='follow'){this.discardMotion();return;}
    if(this.buffered(pending.channel)>=this.limit)return;
    this.latestAbsolute=null;
    pending.channel.send(pending.message);this.coalesced++;
  }
  stats() {
    let bytes=0;
    for(const channel of this.wrapped.keys())bytes=Math.max(bytes,this.buffered(channel));
    if(bytes<this.limit)this.congestedAt=null;
    return {bufferedBytes:bytes,peakBufferedBytes:this.peak,droppedStaleMotion:this.dropped,coalescedAbsolute:this.coalesced,
      congestedForMs:this.congestedAt===null?0:Math.max(0,Math.round(this.now()-this.congestedAt))};
  }
  close() {
    for(const [channel,{original,send}] of this.wrapped)if(channel.send===send)channel.send=original;
    this.wrapped.clear();
    this.latestAbsolute=null;this.input=null;
  }
}
