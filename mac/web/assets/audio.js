class RemoteAudio extends AudioWorkletProcessor {
  constructor() {
    super(); this.queue=[];this.offset=0;this.samples=0;
    this.port.onmessage=({data})=>{
      if(data.reset) {this.queue=[];this.samples=0;this.offset=0;return;}
      if(data.pcm) {const pcm=new Float32Array(data.pcm);this.queue.push(pcm);this.samples+=pcm.length;
        // Never accumulate more than 100 ms; discard old audio, not increasing latency.
        while(this.samples>9600 && this.queue.length>1) {this.samples-=this.queue.shift().length-this.offset;this.offset=0;}
      }
    };
  }
  process(inputs,outputs) {
    const output=outputs[0];
    for(let i=0;i<output[0].length;i++) {
      let pcm=this.queue[0];
      if(!pcm) break;
      output[0][i]=pcm[this.offset++];if(output[1]) output[1][i]=pcm[this.offset++];this.samples-=2;
      if(this.offset>=pcm.length) {this.queue.shift();this.offset=0;}
    }
    return true;
  }
}
registerProcessor('remote-audio',RemoteAudio);
