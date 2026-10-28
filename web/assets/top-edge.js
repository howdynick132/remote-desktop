// One timer, not a polling loop. Re-arm only after actually leaving the edge.
export class TopEdge {
  constructor(action,{doc=document,win=window,delay=3000,setTimer=(fn,ms)=>setTimeout(fn,ms),clearTimer=id=>clearTimeout(id),canOpen=()=>true}={}){
    this.doc=doc;this.win=win;this.action=action;this.delay=delay;this.canOpen=canOpen;
    this.setTimer=setTimer;this.clearTimer=clearTimer;this.timer=null;this.enabled=false;this.latched=false;
    this.listeners=new AbortController();
    const listen=(target,event,fn)=>target.addEventListener(event,fn,{signal:this.listeners.signal});
    listen(doc,'pointermove',event=>this.move(event));
    listen(doc,'pointerdown',()=>this.cancel());
    listen(doc,'pointerleave',()=>this.reset());
    listen(doc,'pointerlockchange',()=>this.reset());
    listen(doc,'visibilitychange',()=>this.reset());
    listen(win,'blur',()=>this.reset());
  }
  cancel(){if(this.timer!==null)this.clearTimer(this.timer);this.timer=null;}
  reset(){this.cancel();this.latched=false;}
  setEnabled(value){this.enabled=!!value;if(!value)this.reset();}
  move(event){
    if(!this.enabled||!this.canOpen()||this.doc.hidden||!this.doc.hasFocus()||this.doc.pointerLockElement
        ||event.buttons||event.pointerType==='touch'){this.reset();return;}
    const edge=event.clientY>=0&&event.clientY<=2&&event.clientX>=0&&event.clientX<this.win.innerWidth;
    if(!edge){this.reset();return;}
    if(this.latched||this.timer!==null)return;
    this.timer=this.setTimer(()=>{
      this.timer=null;
      if(!this.enabled||!this.canOpen()||this.doc.hidden||!this.doc.hasFocus()||this.doc.pointerLockElement)return;
      this.latched=true;void this.action();
    },this.delay);
  }
  stop(){this.reset();this.listeners.abort();}
}
