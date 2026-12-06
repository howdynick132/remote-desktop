// Sunshine's documented Ctrl+Alt+Shift+N affects capture composition only.
// A non-secret engine epoch scopes the remembered toggle to one Sunshine process,
// so reload/reconnect can restore it without restarting video or touching OS cursors.
import {keyboardReady,shortcut} from './input-control.js';
export class HostCursor {
  constructor(epoch,storage){
    this.epoch=epoch;this.storage=storage;this.desired=false;this.applied=false;
    try{const saved=JSON.parse(storage?.getItem('bridge-capture-cursor') || 'null');
      this.applied=saved?.epoch===epoch && saved.hidden===true;
    }catch{/* Storage is optional on restricted browsers. */}
  }
  setHidden(hidden){
    if(hidden&&!this.epoch)throw Error('Host cursor control needs the updated PC console worker. Restart the bridge first.');
    this.desired=hidden;
  }
  sync(input){
    // Shared origin storage also covers a replacement tab (sessionStorage did
    // not). Read it again before each transition; an older page may have exited.
    try{const saved=JSON.parse(this.storage?.getItem('bridge-capture-cursor')||'null');
      if(saved?.epoch===this.epoch)this.applied=saved.hidden===true;
    }catch{}
    if(this.desired===this.applied)return true;
    if(!keyboardReady(input))return false;
    shortcut(input,[0x11,0x12,0x10,0x4e]);
    this.applied=this.desired;
    try{this.storage?.setItem('bridge-capture-cursor',JSON.stringify({epoch:this.epoch,hidden:this.applied}));}catch{}
    return true;
  }
}
