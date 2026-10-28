const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
(async()=>{
  const source=fs.readFileSync(path.join(__dirname,'../web/assets/session-policy.js'),'utf8');
  const {SessionPolicy}=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
  const locked={enabled:true,available:true,unlocked:false},unlocked={...locked,unlocked:true};
  for(const initial of ['locked','logged-out','agent-missing','unlocked']){
    const p=new SessionPolicy();
    const state=initial==='unlocked'?unlocked:initial==='agent-missing'?{...locked,available:false}:locked;
    p.observe(state,0);
    assert.equal(p.canStart(state,true,0),initial==='unlocked');
    p.observe(unlocked,1000);
    assert(p.canStart(unlocked,true,1000),initial+' did not switch after login');
    assert(!p.canStart(unlocked,false,1000),'Hidden page may not acquire monitors');
    for(let i=0;i<30;i++){
      const now=2000+i*20000;p.failed(now);
      assert(!p.canStart(unlocked,true,now));
      assert(p.canStart(unlocked,true,now+15001),'Retries permanently stopped after failure '+i);
    }
    p.observe(locked,999999);assert(!p.canStart(locked,true,999999));
    p.observe(unlocked,1000000);assert(p.canStart(unlocked,true,1000000));
  }
  console.log('PASS: automatic routing for locked/logged-out/missing-agent/unlocked, unlock/relock/reunlock, hidden tab, 30 failures, bounded retries.');
})().catch(e=>{console.error(e);process.exitCode=1;});
