const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../web/assets/edge-dwell.js'),'utf8');
const imported=import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
test('detects both edge bands including fractional and exact boundaries',async()=>{
  const {edgeDirection}=await imported;
  for(const x of [-1,0,.5,8])assert.equal(edgeDirection(x,1366),'left');
  for(const x of [1358,1365,1366,1367])assert.equal(edgeDirection(x,1366),'right');
  for(const x of [-2,9,683,1357,1368,NaN])assert.equal(edgeDirection(x,1366),null);
  assert.equal(edgeDirection(0,0),null);
});
async function fixture(){
  const {EdgeDwell}=await imported;
  let now=0,enabled=true,count=0,id=0,visible=false;const timers=new Map();
  const edge=new EdgeDwell({enabled:()=>enabled,trigger:()=>count++,show:()=>visible=true,hide:()=>visible=false,
    setTimer:(fn,ms)=>{timers.set(++id,{fn,at:now+ms});return id;},clearTimer:id=>timers.delete(id)});
  return {edge,get count(){return count;},get visible(){return visible;},disable(){enabled=false;},enable(){enabled=true;},
    tick(ms){now+=ms;for(const [id,timer] of timers)if(timer.at<=now){timers.delete(id);timer.fn();}}};
}
test('fires at 1000ms, not 999ms',async()=>{const f=await fixture();f.edge.update(true);f.tick(999);assert.equal(f.count,0);f.tick(1);assert.equal(f.count,1);});
test('visual remains hidden until 200ms, then shows remaining progress',async()=>{const f=await fixture();f.edge.update(true);f.tick(199);assert.equal(f.visible,false);f.tick(1);assert.equal(f.visible,true);f.tick(799);assert.equal(f.count,0);f.tick(1);assert.equal(f.count,1);});
test('leaving before 200ms never flashes the indicator',async()=>{const f=await fixture();f.edge.update(true);f.tick(150);f.edge.update(false);f.tick(150);assert.equal(f.visible,false);assert.equal(f.count,0);});
test('movement along edge does not restart the countdown',async()=>{const f=await fixture();f.edge.update(true);f.tick(500);f.edge.update(true);f.tick(500);assert.equal(f.count,1);});
test('staying at edge does not repeatedly switch',async()=>{const f=await fixture();f.edge.update(true);f.tick(1500);for(let i=0;i<10;i++){f.edge.update(true);f.tick(1500);}assert.equal(f.count,1);});
test('leaving and reentering rearms a full dwell',async()=>{const f=await fixture();f.edge.update(true);f.tick(1000);f.edge.update(false);f.edge.update(true);f.tick(999);assert.equal(f.count,1);f.tick(1);assert.equal(f.count,2);});
test('leaving early cancels and hides the visual',async()=>{const f=await fixture();f.edge.update(true);f.tick(500);f.edge.update(false);f.tick(1000);assert.equal(f.count,0);assert.equal(f.visible,false);});
test('disabled/fullscreen-off cannot arm',async()=>{const f=await fixture();f.disable();f.edge.update(true);f.tick(2000);assert.equal(f.count,0);});
test('loss of eligibility at deadline cannot trigger',async()=>{const f=await fixture();f.edge.update(true);f.disable();f.tick(1000);assert.equal(f.count,0);});
test('disconnect/blur cancellation cannot fire later',async()=>{const f=await fixture();f.edge.update(true);f.tick(500);f.edge.cancel();f.tick(1000);assert.equal(f.count,0);assert.equal(f.visible,false);});
