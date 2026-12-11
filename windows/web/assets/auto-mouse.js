const shapes=new Set(['default','text','wait','crosshair','nwse-resize','nesw-resize','ew-resize','ns-resize','move','not-allowed','pointer','progress','help']);

// Pointer motion stays entirely in the browser's native pointer-lock path.
// Only host visibility/confinement transitions enter this state machine.
export class AutoMouse {
  constructor(parent,input,{doc=document,win=window,canCapture=()=>true,setTimer=(fn,ms)=>setTimeout(fn,ms),clearTimer=id=>clearTimeout(id),onRelease=()=>{}}={}){
    this.parent=parent;this.input=input;this.doc=doc;this.win=win;this.canCapture=canCapture;
    this.relative=false;this.suppressed=false;this.owner=null;this.pending=false;this.stopped=false;this.requestId=0;
    this.captureRequired=false;this.releaseTimer=null;this.setTimer=setTimer;this.clearTimer=clearTimer;
    this.listeners=new AbortController();
    this.hint=doc.createElement('div');this.hint.className='mouse-capture-hint';
    this.hint.textContent='Click the game to resume mouse capture · Escape releases';
    this.hint.setAttribute('role','status');this.hint.hidden=true;parent.append(this.hint);
    const listen=(target,type,handler,extra={})=>target.addEventListener(type,handler,{...extra,signal:this.listeners.signal});
    listen(doc,'pointerlockchange',()=>{
      const locked=doc.pointerLockElement===parent;
      this.setMode(locked?'relative':'follow');
      parent.classList?.toggle('pointer-captured',locked);
      if(!locked&&this.owner){this.suppressed=this.relative;this.owner=null;onRelease();}
      this.showHint();
    });
    listen(doc,'pointerlockerror',()=>{this.showHint(true);});
    listen(parent,'pointerdown',event=>{
      if(!this.canCapture()||event.button!==0||!(this.relative||this.captureRequired)||doc.pointerLockElement===parent)return;
      // The browser may require this engagement gesture after Escape.
      event.preventDefault();event.stopImmediatePropagation();this.suppressed=false;
      void this.capture('auto');
    },{capture:true});
    listen(doc,'keydown',event=>{if(event.code==='Escape'){this.suppressed=true;++this.requestId;this.showHint();}},{capture:true});
    listen(win,'blur',()=>this.release());
    listen(doc,'visibilitychange',()=>{if(doc.hidden)this.release();});
  }
  setMode(mode){if(this.input.getConfig?.().mouseMode!==mode)this.input.setConfig({mouseMode:mode});}
  showHint(force=false){this.hint.hidden=!((this.relative||this.captureRequired)&&!this.stopped&&this.doc.pointerLockElement!==this.parent&&(force||!this.pending));}
  canSendPointer(){
    if(this.stopped||this.doc.hidden||!this.doc.hasFocus())return false;
    // Check the real browser lock on every event, not just its asynchronous
    // change notification. Never send absolute warps into a captured game.
    if(this.doc.pointerLockElement===this.parent){this.setMode('relative');return true;}
    if(this.relative||this.captureRequired)return false;
    this.setMode('follow');return true;
  }
  async capture(owner){
    if(!this.canCapture()||this.pending||this.stopped||this.doc.hidden||!this.doc.hasFocus()||this.doc.pointerLockElement===this.parent)return;
    this.pending=true;this.owner=owner;this.captureRequired=true;this.showHint();
    const requestId=++this.requestId;
    this.captureRequestId=requestId;
    try{
      await this.parent.requestPointerLock();
      if(!this.canCapture()||this.stopped||requestId!==this.requestId||this.doc.hidden||!this.doc.hasFocus()||(owner==='auto'&&!this.relative)){
        if(this.doc.pointerLockElement===this.parent)this.doc.exitPointerLock();return;
      }
      if(this.doc.pointerLockElement===this.parent)this.setMode('relative');
    }catch{if(requestId===this.requestId)this.owner=null;}
    finally{if(this.captureRequestId===requestId)this.pending=false;this.showHint();}
  }
  release(){
    ++this.requestId;
    this.owner=null;
    this.captureRequired=this.relative;
    if(this.doc.pointerLockElement===this.parent)this.doc.exitPointerLock();
    this.parent.classList?.remove('pointer-captured');
    this.setMode('follow');this.showHint();
  }
  observe(state){
    // Missing telemetry is not proof that the host released its mouse. Keep
    // the last known capture state through a cursor-WebSocket reconnect.
    if(this.stopped)return;
    if(state.available!==true){
      if(this.releaseTimer!==null){this.clearTimer(this.releaseTimer);this.releaseTimer=null;}
      return;
    }
    this.parent.style.setProperty('--remote-cursor',shapes.has(state.shape)?state.shape:'default');
    const relative=state.relative===true;
    if(relative&&this.releaseTimer!==null){this.clearTimer(this.releaseTimer);this.releaseTimer=null;}
    // Games can briefly show a cursor during fullscreen transitions. Require
    // a stable release; fresh captured telemetry cancels the pending unlock.
    if(!relative&&this.relative){
      if(state.releaseStable===true){
        if(this.releaseTimer!==null)this.clearTimer(this.releaseTimer);
        this.releaseTimer=null;this.relative=false;this.captureRequired=false;
        this.suppressed=false;this.release();return;
      }
      if(this.releaseTimer===null)this.releaseTimer=this.setTimer(()=>{
        this.releaseTimer=null;this.relative=false;this.captureRequired=false;
        this.suppressed=false;this.release();
      },150);
      return;
    }
    if(relative===this.relative)return;
    this.relative=relative;
    if(!relative){this.suppressed=false;this.release();}
    else if(!this.suppressed)void this.capture('auto');
    this.showHint();
  }
  manual(){
    if(this.doc.pointerLockElement===this.parent){this.suppressed=true;this.release();}
    else{this.suppressed=false;return this.capture('manual');}
  }
  suspend(){this.suppressed=true;this.release();}
  stop(){this.stopped=true;if(this.releaseTimer!==null)this.clearTimer(this.releaseTimer);this.releaseTimer=null;this.release();this.listeners.abort();this.hint.remove();}
}
