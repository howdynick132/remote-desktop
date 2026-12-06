// One action per edge entry; remaining at the edge never repeats the action.
export function edgeDirection(x,width) {
  if(!Number.isFinite(x)||!Number.isFinite(width)||width<=16)return null;
  if(x>=-1&&x<=8)return 'left';
  if(x>=width-8&&x<=width+1)return 'right';
  return null;
}
export class EdgeDwell {
  constructor({enabled,trigger,show=()=>{},hide=()=>{},delay=1000,showDelay=200,setTimer=(fn,ms)=>setTimeout(fn,ms),clearTimer=id=>clearTimeout(id)}) {
    Object.assign(this,{enabled,trigger,show,hide,delay,showDelay,setTimer,clearTimer});
    this.timer=null;this.visualTimer=null;this.latched=false;
  }
  update(atEdge) {
    if(!atEdge){this.cancel();this.latched=false;return;}
    if(!this.enabled()){this.cancel();return;}
    if(this.latched||this.timer!==null)return;
    this.timer=this.setTimer(()=>{
      this.timer=null;
      this.clearVisual();this.hide();
      if(this.enabled()){this.latched=true;this.trigger();}
    },this.delay);
    this.visualTimer=this.setTimer(()=>{
      this.visualTimer=null;
      if(this.timer!==null&&this.enabled())this.show();
    },this.showDelay);
  }
  clearVisual(){if(this.visualTimer!==null)this.clearTimer(this.visualTimer);this.visualTimer=null;}
  cancel() {
    if(this.timer!==null)this.clearTimer(this.timer);
    this.timer=null;
    this.clearVisual();this.hide();
  }
}
