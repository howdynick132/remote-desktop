// 20ms mono frames, one outstanding message; no unbounded main-thread queue.
class BridgeMicrophone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new DataView(new ArrayBuffer(1920));
    this.offset = 0;
    this.pending = false;
    this.port.onmessage = () => { this.pending = false; };
  }
  process(inputs) {
    const channel = inputs[0]?.[0];
    if (!channel) return true;
    for (const sample of channel) {
      const value = Math.max(-1, Math.min(1, sample));
      this.frame.setInt16(this.offset * 2, value < 0 ? value * 32768 : value * 32767, true);
      if (++this.offset === 960) {
        if (!this.pending) {
          const packet = this.frame.buffer;
          this.port.postMessage(packet, [packet]);
          this.frame = new DataView(new ArrayBuffer(1920));
          this.pending = true;
        }
        this.offset = 0;
      }
    }
    return true; // Outputs remain silent: never monitor mic into local speakers.
  }
}
registerProcessor('bridge-microphone', BridgeMicrophone);
