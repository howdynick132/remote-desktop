// Pure automatic routing policy, shared with deterministic flow tests.
export class SessionPolicy {
  constructor() {this.lastUnlocked=false; this.retryAt=0; this.failures=0; this.pauseUntil=0;}
  observe(state, now=Date.now()) {
    if(state.available && state.unlocked && !this.lastUnlocked) {
      this.retryAt=0; this.failures=0; this.pauseUntil=0;
    }
    if(state.available)this.lastUnlocked=!!state.unlocked;
  }
  canStart(state, visible=true, now=Date.now()) {
    return !!(state.enabled && state.available && state.unlocked && visible && now>=this.retryAt && now>=this.pauseUntil);
  }
  failed(now=Date.now()) {
    this.failures++;
    this.retryAt=now+Math.min(15000,1000*2**Math.min(this.failures,4));
  }
  succeeded() {this.failures=0; this.retryAt=0;}
  retry() {this.retryAt=0; this.pauseUntil=0;}
}
