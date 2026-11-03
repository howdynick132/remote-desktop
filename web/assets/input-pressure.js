// Pointer motion is disposable; keyboard/button releases are not. Bound stale
// motion queued behind a congested transport without changing normal input.
// This cannot cancel bytes already inside TCP or guarantee remote key-up time.
export class InputPressure {
  constructor(limit=16384,now=()=>performance.now()) {
    this.limit=limit;this.now=now;this.wrapped=new Map();this.dropped=0;
    this.peak=0;this.congestedAt=null;this.lastBuffered=0;
  }
  buffered(channel) {
    try {
      const value=channel?.estimatedBufferedBytes?.() ?? channel?.channel?.bufferedAmount ?? channel?.ws?.bufferedAmount ?? 0;
      return Number.isFinite(value)?Math.max(0,value):0;
    }catch{return 0;}
  }
  observe(input) {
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
        const bytes=pressure.buffered(channel);
        pressure.lastBuffered=bytes;pressure.peak=Math.max(pressure.peak,bytes);
        if(bytes>=pressure.limit) {
          pressure.congestedAt??=pressure.now();
          // Only motion opcodes: never drop clicks, releases, scroll, touch,
          // keyboard, gamepad state, or unknown/extension packets.
          const opcode=message instanceof ArrayBuffer?new Uint8Array(message)[0]:
            ArrayBuffer.isView(message)?new Uint8Array(message.buffer,message.byteOffset,message.byteLength)[0]:undefined;
          if((name==='mouseRelative'&&opcode===0)||(name==='mouseAbsolute'&&opcode===1)) {
            pressure.dropped++;return;
          }
        }else pressure.congestedAt=null;
        return original.call(this,message);
      }
      channel.send=send;
      this.wrapped.set(channel,{original,send});
    }
  }
  stats() {
    let bytes=0;
    for(const channel of this.wrapped.keys())bytes=Math.max(bytes,this.buffered(channel));
    if(bytes<this.limit)this.congestedAt=null;
    return {bufferedBytes:bytes,peakBufferedBytes:this.peak,droppedStaleMotion:this.dropped,
      congestedForMs:this.congestedAt===null?0:Math.max(0,Math.round(this.now()-this.congestedAt))};
  }
  close() {
    for(const [channel,{original,send}] of this.wrapped)if(channel.send===send)channel.send=original;
    this.wrapped.clear();
  }
}
