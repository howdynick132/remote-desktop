// A short per-tab hint avoids retrying failed UDP on every reconnect. Explicit
// choices always win; expiry lets a changed network try WebRTC again.
export class TransportMemory {
  constructor(storage, now=()=>Date.now()){this.storage=storage;this.now=now;this.key='bridge.transport.v1';}
  choose(explicit){
    if(explicit==='websocket'||explicit==='webrtc')return explicit;
    try{const hint=JSON.parse(this.storage?.getItem(this.key)||'null');
      if(hint?.transport==='websocket'&&hint.until>this.now()&&hint.until<=this.now()+300000)return 'websocket';
    }catch{}
    return 'auto';
  }
  presented(explicit,actual){
    if(explicit==='websocket'||explicit==='webrtc')return;
    try{
      if(actual==='web_socket')this.storage?.setItem(this.key,JSON.stringify({transport:'websocket',until:this.now()+300000}));
      else if(actual==='webrtc')this.clear();
    }catch{}
  }
  clear(){try{this.storage?.removeItem(this.key);}catch{}}
}
