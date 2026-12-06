// Mac client only. Negotiate real support instead of assuming hardware H.264.
export class RemoteVideoDecoder {
  constructor({output, error, report=()=>{}}, Decoder=globalThis.VideoDecoder, Chunk=globalThis.EncodedVideoChunk) {
    this.output=output; this.error=error; this.report=report;
    this.Decoder=Decoder; this.Chunk=Chunk;
    this.native=null; this.closed=false; this.ticket=0; this.waitingKey=true;
    this.modes=['prefer-hardware','no-preference','prefer-software'];
    this.signature=null; this.selected=-1; this.selection=null;
  }
  get state() { return this.closed?'closed':(this.native?.state || 'unconfigured'); }
  get decodeQueueSize() { return this.native?.decodeQueueSize || 0; }
  configure(message) {
    const signature=JSON.stringify([message.codec,message.width,message.height,message.description]);
    if (this.closed || signature===this.signature) return this.selection;
    this.signature=signature;
    this.base={codec:message.codec,codedWidth:message.width,codedHeight:message.height,
      description:Uint8Array.from(atob(message.description),c=>c.charCodeAt(0)),optimizeForLatency:true};
    this.selection=this.select(0);
    return this.selection;
  }
  releaseNative() {
    if (this.native && this.native.state!=='closed') this.native.close();
    this.native=null;
    this.waitingKey=true;
  }
  async select(first) {
    const ticket=++this.ticket;
    this.releaseNative();
    for (let index=first; index<this.modes.length; index++) {
      const mode=this.modes[index], config={...this.base,hardwareAcceleration:mode};
      try {
        const support=await this.Decoder.isConfigSupported(config);
        if (this.closed || ticket!==this.ticket) return;
        this.report('decoder-supported',{supported:support.supported,codec:config.codec,message:mode});
        if (!support.supported) continue;
        const native=new this.Decoder({
          output:frame=>{
            if (this.closed || this.native!==native) frame.close();
            else this.output(frame);
          },
          error:error=>this.failed(error,native,index),
        });
        this.native=native;
        this.selected=index;
        this.config=config;
        native.configure(config);
        // No unbounded buffering while probing: the next IDR starts a fresh chain.
        this.waitingKey=true;
        return;
      } catch (error) {
        if (this.closed || ticket!==this.ticket) return;
        this.report('decoder-error',{errorName:error.name,message:mode+': '+error.message});
        this.releaseNative();
      }
    }
    if (!this.closed && ticket===this.ticket) {
      this.error(new DOMException('This browser cannot decode the Mac H.264 stream in hardware or software. Connection diagnostics recorded.','NotSupportedError'));
    }
  }
  failed(error, native, index) {
    if (this.closed || this.native!==native) return;
    this.report('decoder-error',{errorName:error.name,message:this.modes[index]+': '+error.message});
    this.selection=this.select(index+1);
  }
  push(data) {
    const native=this.native;
    if (this.closed || native?.state!=='configured') return;
    const key=data[1]===1;
    try {
      if (native.decodeQueueSize>3) {
        native.reset();
        // reset() leaves a WebCodecs decoder UNCONFIGURED, not ready for decode().
        native.configure(this.config);
        this.waitingKey=true;
      }
      if (this.waitingKey && !key) return;
      const timestamp=Number(new DataView(data.buffer,data.byteOffset,data.byteLength).getBigUint64(2,false));
      native.decode(new this.Chunk({type:key?'key':'delta',timestamp,data:data.subarray(10)}));
      this.waitingKey=false;
    } catch(error) { this.failed(error,native,this.selected); }
  }
  close() {
    this.closed=true; this.ticket++;
    this.releaseNative();
  }
}
