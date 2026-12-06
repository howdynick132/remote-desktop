// Synthetic login framebuffer -> REAL hardware video and monitor changes.
// Simulates console-state boundaries; does not log the Windows user out.
const {chromium}=require('playwright');
const {spawn,spawnSync}=require('node:child_process');
const path=require('node:path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),output=process.env.PREVNC_TEST_OUTPUT;
if(!output)throw Error('PREVNC_TEST_OUTPUT required');
const helper=path.join(root,'vendor/display-helper/DisplayBridge.exe');
const snapshot=()=>JSON.parse(spawnSync(helper,['snapshot'],{encoding:'utf8'}).stdout);
const signature=s=>JSON.stringify(s.displays.map(d=>[d.id,d.width,d.height,d.x,d.y,d.rotation,d.refreshNumerator/d.refreshDenominator]).sort());
const baseline=snapshot();
const fixture=spawn(path.join(root,'.venv/Scripts/python.exe'),[path.join(__dirname,'browser_fixture.py'),'--handoff'],{cwd:root});
fixture.stderr.on('data',data=>process.stderr.write(data));
(async()=>{
  let browser,page;
  const errors=[];
  try{
    const base=await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('Fixture timeout')),15000);
      fixture.stdout.on('data',data=>{const match=data.toString().match(/http:\/\/127\.0\.0\.1:\d+/);if(match){clearTimeout(timer);resolve(match[0]);}});
    });
    browser=await chromium.launch({headless:true,channel:'chrome'});
    page=await browser.newPage({viewport:{width:1366,height:768}});
    page.on('pageerror',error=>errors.push(String(error)));
    await page.goto(base+'/');
    await page.locator('input[name=password]').fill('fixture8');
    await page.locator('button[type=submit]').click();
    await page.waitForURL('**/desktop');
    const originalUrl=page.url();
    async function state(unlocked,available=true){
      await page.evaluate(async body=>{
        const result=await fetch('/__fixture/console',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
        if(!result.ok)throw Error('Fixture state change failed');
      },{unlocked,available});
    }
    async function recovery(label){
      await page.waitForFunction(()=>window.bridgeDiagnostics?.().rfbConnected && window.bridgeDiagnostics().mode==='recovery',{},{timeout:30000});
      assert.equal(signature(snapshot()),signature(baseline),label+': screens not restored');
      assert.equal(page.url(),originalUrl,'URL changed');
      await page.screenshot({path:path.join(output,'handoff-'+label+'.png')});
    }
    async function fast(label){
      await page.waitForFunction(()=>window.bridgeDiagnostics?.().mode==='fast' && window.bridgeDiagnostics().frames>30,{},{timeout:60000});
      const current=snapshot(),primary=current.displays[0],original=baseline.displays.find(d=>d.primary);
      assert.equal(current.displays.length,1);assert.equal(primary.width,1920);assert.equal(primary.height,1080);
      assert.equal(primary.refreshNumerator/primary.refreshDenominator,original.refreshNumerator/original.refreshDenominator);
      assert.equal(page.url(),originalUrl,'URL changed');
      assert.equal(await page.locator('#gaming').count(),0);
      await page.screenshot({path:path.join(output,'handoff-'+label+'.png')});
    }
    await recovery('login');
    for(let i=0;i<3;i++){
      await state(true);await fast('unlocked-'+i);console.log('PASS login/unlock -> native fast stream',i);
      await state(false);await recovery('locked-'+i);console.log('PASS lock/logout routing -> VNC and original screens',i);
    }
    await state(false,false);await recovery('agent-missing');
    await state(true,true);await fast('agent-returned');
    await page.reload();await fast('reload-unlocked');
    assert.deepEqual(errors,[]);console.log('PASS missing-agent recovery, unlocked reload, same URL, no page errors.');
  }finally{
    await browser?.close();fixture.kill();
    let restored=false;
    for(let i=0;i<90;i++){if(signature(snapshot())===signature(baseline)){restored=true;break;}await new Promise(r=>setTimeout(r,500));}
    assert(restored,'Final monitor restore failed');
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
