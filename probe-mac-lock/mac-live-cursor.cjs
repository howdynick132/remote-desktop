const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const assert = require('node:assert/strict');
const {execFile, spawn} = require('node:child_process');
const {randomBytes} = require('node:crypto');
const {promisify} = require('node:util');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const dir = __dirname;
const runtime = process.env.RD_QA_RUNTIME;
const baseline = process.env.RD_QA_BASELINE === '1';
const permissionOnly = process.env.RD_QA_PERMISSION_ONLY === '1';
const checkLock = process.env.RD_QA_CHECK_LOCK === '1';
const lockOnly = process.env.RD_QA_LOCK_ONLY === '1';
const nativeDisplayOnly = process.env.RD_QA_NATIVE_DISPLAY_ONLY === '1';
const testLockPixels = process.env.RD_QA_LOCK_NO_FIXTURE !== '1';
const guestForward = process.env.RD_QA_GUEST_NATIVE_PORT;
const guestConsole = process.env.RD_QA_GUEST_CONSOLE_PYTHON;
const hostedConsole = process.env.RD_QA_HOSTED_CONSOLE;
if(guestForward && (!lockOnly || !nativeDisplayOnly || baseline || permissionOnly || (testLockPixels && !process.env.RD_QA_GUEST_FIXTURE_BIN))){
  throw Error('Use the separate guest lock-only probe without a host-side fixture or display lease.');
}
if(guestConsole && !guestForward){
  throw Error('Automated locking is only available against the disposable guest.');
}
if(hostedConsole && (guestForward || !lockOnly || !nativeDisplayOnly || process.env.GITHUB_ACTIONS!=='true' ||
  process.env.RUNNER_OS!=='macOS' || process.env.RD_QA_DISPOSABLE!=='github-hosted')){
  throw Error('Hosted lock verification requires a disposable GitHub runner without a display lease.');
}
const port = Number(process.env.RD_QA_PORT ?? 16281);
const origin = `http://127.0.0.1:${port}`;
const password = randomBytes(36).toString('hex');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const report = {source: hostedConsole ? 'disposable hosted macOS native ScreenCaptureKit, real Chrome viewer' : guestForward ? 'disposable macOS guest native ScreenCaptureKit over SSH loopback, real Chrome viewer' : permissionOnly ? 'real Mac host readiness, headless Chrome viewer' : nativeDisplayOnly ?
  'real Mac native capture of the physical desktop, headless Chrome viewer' :
  'real Mac native capture and temporary display, headless Chrome viewer', baseline, checks: []};
let stage = 'starting';
let viewer, hostBrowser, hostPage, patternServer, fixture, guestFixtureStarted;
const gateway = spawn(path.join(runtime, '.venv/bin/python'), [path.join(dir,'mac-live-gateway.py')], {
  env: {...process.env, RD_QA_PASSWORD:password, RD_QA_PORT:String(port)}, stdio:'ignore'
});

const rectCommand=command=>fs.writeFileSync(path.join(dir,'mac-fixture-command'),command);
const statePath=path.join(dir,'mac-fixture-state.json');
const guestFixture=async (action, timeout=45000)=>{
  try {
    return (await promisify(execFile)(path.join(runtime,'.venv/bin/python'),
      [path.join(dir,'mac-guest-ssh.py'),action],{timeout,maxBuffer:16384})).stdout;
  }catch {throw Error(`Disposable guest fixture did not complete ${action}`);}
};
async function until(test, seconds=12) {
  const deadline=Date.now()+seconds*1000;
  while(Date.now()<deadline){const value=await test();if(value)return value;await sleep(100);}
  throw Error('Timed out');
}
async function fixtureState(fullscreen) {
  return until(async()=>{
    let state;
    if(guestForward){
      try {state=JSON.parse(await guestFixture('fixture-status',10000));} catch {return false;}
    }else{
      if(!fs.existsSync(statePath))return false;
      state=JSON.parse(fs.readFileSync(statePath));
    }
    return state.fullscreen===fullscreen && state;
  });
}
async function capturePoint(page, state) {
  const canvas=page.locator('#video');
  const box=await until(()=>canvas.boundingBox(),20);
  const x=state.midX/state.hostWidth, y=state.midY/state.hostHeight;
  const size=await canvas.evaluate(element=>({width:element.width,height:element.height}));
  const scale=Math.min(box.width/size.width,box.height/size.height);
  const mappedX=box.x+(box.width-size.width*scale)/2+x*size.width*scale;
  const mappedY=box.y+(box.height-size.height*scale)/2+y*size.height*scale;
  await page.mouse.move(Math.floor(mappedX)-12,Math.floor(mappedY)-12);
  await page.mouse.move(Math.floor(mappedX),Math.floor(mappedY));
  await page.evaluate(({x,y})=>{window.cursorProbe={x,y,frames:0,maxMagenta:0,maxTeal:0};},{x,y});
}
async function probe(page, label, state, visible, shape='custom') {
  stage=label;
  await capturePoint(page,state);
  await page.waitForFunction(()=>window.cursorProbe?.frames>=25,null,{timeout:9000});
  const value=await page.evaluate(()=>window.cursorProbe);
  report.checks.push({label,visibleExpected:visible,frames:value.frames,magenta:value.maxMagenta,
    teal:value.maxTeal,otherPixels:value.maxOther});
  assert(value.maxTeal>100, 'Controlled app background was not present in the captured pixels');
  if(shape==='custom')assert(visible ? value.maxMagenta>80 : value.maxMagenta===0,
    'Decoded custom cursor pixel count disagreed with the setting');
  else assert(visible ? value.maxOther>36 : value.maxOther<=8,
    'Decoded system cursor pixel count disagreed with the setting');
}
async function probeTransition(page,label,state,transition){
  stage=label;
  await capturePoint(page,state);
  await page.waitForFunction(()=>window.cursorProbe?.frames>=3,null,{timeout:9000});
  const before=await page.evaluate(()=>window.cursorProbe.frames);
  await transition();
  await page.waitForFunction(count=>window.cursorProbe?.frames>=count+20,before,{timeout:9000});
  const result=await page.evaluate(()=>window.cursorProbe);
  report.checks.push({label,visibleExpected:false,framesDuringOrAfter:result.frames-before,
    magenta:result.maxMagenta,teal:result.maxTeal});
  assert(result.maxTeal>100,'Controlled app background was absent during transition probe');
  assert.equal(result.maxMagenta,0,'Host cursor pixels appeared during a hidden transition');
}
async function setHost(page,hidden) {
  const button=page.locator('#cursor-settings');
  if((await button.getAttribute('data-cursor-mode')==='host')===hidden)return;
  if(await button.getAttribute('aria-expanded')==='false')await button.click();
  await page.locator('#hide-host-cursor').click();
  await page.waitForFunction(hidden=>document.querySelector('#cursor-settings').dataset.cursorMode===(hidden?'host':'none'),hidden);
  // Close settings without moving the physical cursor of the tested host.
  await page.keyboard.press('Escape');
}
async function connected(page) {
  await page.waitForFunction(()=>document.querySelector('#status')?.dataset.state==='connected',null,{timeout:20000});
}

function launchFixture() {
  fs.rmSync(statePath,{force:true});rectCommand('windowed-start');
  fixture=spawn(path.join(dir,'mac-cursor-fixture'),[dir],{stdio:'ignore'});
}
async function appKit(page) {
  launchFixture();
  await fixtureState(false);await sleep(1500);
  await probe(page,'AppKit windowed visible positive control',await fixtureState(false),true);
  await setHost(page,true);await connected(page);await sleep(350);
  await probe(page,'AppKit windowed hidden',await fixtureState(false),false);
  if(baseline){
    await page.reload();await connected(page);
    const persisted=await page.locator('#cursor-settings').getAttribute('data-cursor-mode');
    assert.equal(persisted,'none');
    await probe(page,'baseline reload re-exposes the cursor',await fixtureState(false),true);
    return;
  }
  await probeTransition(page,'AppKit windowed-to-fullscreen transition hidden',await fixtureState(false),async()=>{
    rectCommand('fullscreen-first');await fixtureState(true);await sleep(1200);
  });
  await probe(page,'AppKit fullscreen hidden',await fixtureState(true),false);
  await page.locator('#video').screenshot({path:path.join(dir,'mac-live-appkit-fullscreen.png')});
  await probeTransition(page,'AppKit fullscreen-to-windowed transition hidden',await fixtureState(true),async()=>{
    rectCommand('windowed-first');await fixtureState(false);await sleep(1200);
  });
  await probe(page,'AppKit fullscreen to windowed hidden',await fixtureState(false),false);
  await page.locator('#reconnect').click();await connected(page);
  await probe(page,'explicit reconnect hidden',await fixtureState(false),false);
  await page.reload();await connected(page);
  assert.equal(await page.locator('#cursor-settings').getAttribute('data-cursor-mode'),'host');
  await probe(page,'page reload hidden',await fixtureState(false),false);
  const competing=await page.context().newPage();
  let refusal=false;
  competing.on('console',message=>{if(message.text().includes('Unexpected response code: 409'))refusal=true;});
  try{
    await competing.goto(origin+'/desktop');
    await until(()=>refusal);
    assert.equal(await competing.locator('#video').isVisible(),false);
  } finally {await competing.close();}
  await probe(page,'second same-login viewer is refused and cannot change hidden capture',await fixtureState(false),false);
  await page.request.post(origin+'/__qa/disconnect');await connected(page);
  await probe(page,'unexpected socket close and automatic reconnect hidden',await fixtureState(false),false);
  if(!nativeDisplayOnly){
    stage='viewer resize and native display recreation';
    const oldWidth=await page.locator('#video').evaluate(canvas=>canvas.width);
    await page.setViewportSize({width:1180,height:820});
    await page.waitForFunction(async oldWidth=>{
      const canvas=document.querySelector('#video'), screen=document.querySelector('#screen');
      const {viewerSize}=await import('/assets/viewer-layout.js');
      const expected=viewerSize(screen.clientWidth,screen.clientHeight);
      return !canvas.hidden && canvas.width!==oldWidth && canvas.width===expected.width && canvas.height===expected.height;
    },oldWidth,{timeout:20000});
    await connected(page);
    await probe(page,'viewer resize recreates the Mac virtual display hidden',await fixtureState(false),false);
  }
  for(const shape of ['arrow','text','resize']){
    rectCommand('shape-'+shape);
    await until(async ()=>(await fixtureState(false)).shape===shape);
    await probe(page,`system ${shape} shape hidden`,await fixtureState(false),false,shape);
    await setHost(page,false);await connected(page);
    await probe(page,`system ${shape} shape visible positive control`,await fixtureState(false),true,shape);
    await setHost(page,true);await connected(page);
  }
  rectCommand('shape-software');
  await until(async ()=>(await fixtureState(false)).shape==='software');
  await probe(page,'AppKit pointer drawn into app pixels remains app content in hidden mode',await fixtureState(false),true);
}

async function chromeHost(page) {
  // The URL serves only a pattern for the Mac host app. It has no bridge access.
  const svg='<svg xmlns="http://www.w3.org/2000/svg" width="28" height="28"><path fill="magenta" fill-rule="evenodd" d="M0 0h28v28H0z M8 8h12v12H8z"/></svg>';
  patternServer=http.createServer((req,res)=>{
    if(req.url==='/pointer.svg') {res.setHeader('Content-Type','image/svg+xml');res.end(svg);return;}
    res.setHeader('Content-Type','text/html');
    res.end(`<body style="margin:0;height:100vh;background:#10705c;cursor:url('/pointer.svg') 1 1, auto"><button onclick="document.documentElement.requestFullscreen()">Fullscreen</button><div style="width:24px;height:24px;background:#269475;animation:move 1s infinite alternate"><style>@keyframes move{to{transform:translateX(80px)}}</style></div></body>`);
  });
  await new Promise(resolve=>patternServer.listen(0,'127.0.0.1',resolve));
  hostBrowser=await chromium.launch({channel:'chrome',headless:false,args:['--window-size=760,600','--window-position=0,50']});
  hostPage=await hostBrowser.newPage({viewport:null});
  await hostPage.goto(`http://127.0.0.1:${patternServer.address().port}`);
  await hostPage.bringToFront();
  const point=()=>hostPage.evaluate(()=>({midX:screenX+outerWidth/2,midY:screenY+outerHeight/2,
    hostWidth:screen.width,hostHeight:screen.height}));
  await sleep(1200);
  await probe(page,'switch from AppKit to windowed Chrome hidden',await point(),false);
  await probeTransition(page,'Chrome windowed-to-fullscreen transition hidden',await point(),async()=>{
    await hostPage.getByRole('button',{name:'Fullscreen'}).click();
    await hostPage.waitForFunction(()=>!!document.fullscreenElement);
    await sleep(1200);
  });
  await probe(page,'Chrome app fullscreen hidden',await point(),false);
  if(nativeDisplayOnly)return;
  await probeTransition(page,'Chrome fullscreen-to-windowed transition hidden',await point(),async()=>{
    await hostPage.evaluate(()=>document.exitFullscreen());await sleep(1200);
  });
  await probe(page,'Chrome fullscreen to windowed hidden',await point(),false);
  await setHost(page,false);await connected(page);await sleep(350);
  await probe(page,'Chrome cursor visible again positive control',await point(),true);
  await setHost(page,true);await connected(page);
  await probe(page,'Chrome cursor hidden again',await point(),false);
  await hostPage.evaluate(()=>document.body.style.cursor='wait');
  await probe(page,'Chrome wait cursor hidden',await point(),false,'wait');
  await setHost(page,false);await connected(page);
  await probe(page,'Chrome wait cursor visible positive control',await point(),true,'wait');
  await setHost(page,true);await connected(page);
}

async function checkDesktopLock(page,streams) {
  stage='waiting for manual Mac lock and unlock';
  const status=async()=>{
    try {return await (await page.request.get(origin+'/api/status',{timeout:2500})).json();}
    catch {return null;}
  };
  const lockWait=Number(process.env.RD_QA_LOCK_WAIT_SECONDS ?? 75);
  const sendTestConsole=async action=>{
    try {
      const args=hostedConsole?[action]:[path.join(dir,'mac-guest-console.py'),action];
      await promisify(execFile)(hostedConsole||guestConsole,args,{timeout:16000,maxBuffer:16384});
    } catch {throw Error(`Disposable test console did not complete ${action}`);}
  };
  const automaticConsole=Boolean(hostedConsole||guestConsole);
  let framesWhileLocked;
  const countVideoPackets=()=>streams.reduce((total,stream)=>total+stream.videoPackets,0);
  try{
    if(automaticConsole){
      stage='locking the disposable macOS console through normal keyboard input';
      await sendTestConsole('lock');
    }else if(guestForward){
      console.log('Guest lock test is ready. Lock and unlock only the disposable VM console.');
    }else{
      console.log('Mac lock test is ready. Lock the Mac, leave it locked for five seconds, then unlock it locally.');
    }
    await until(async()=>(await status())?.desktop===false,lockWait);
    stage='Mac lock event detected and checking that the canvas is hidden';
    await page.waitForFunction(()=>document.querySelector('#video').hidden,null,{timeout:5000});
    framesWhileLocked=await page.evaluate(()=>window.cursorProbeDrawCount ?? 0);
    if(automaticConsole){
      const videoPacketsWhileLocked=countVideoPackets();
      await sleep(5000);
      assert.equal((await status())?.desktop,false);
      assert.deepEqual(await page.evaluate(()=>({hidden:document.querySelector('#video').hidden,
        draws:window.cursorProbeDrawCount ?? 0})),{hidden:true,draws:framesWhileLocked});
      assert.equal(countVideoPackets(),videoPacketsWhileLocked,'Video packets reached Chrome after the locked canvas was hidden');
      report.checks.push({label:'Real guest desktop stayed locked and no additional frames reached Chrome',
        lockedIntervalMs:5000,additionalFrames:0,additionalVideoPackets:0});
    }
  }finally{
    if(automaticConsole && (await status())?.desktop===false){
      if(hostedConsole){
        stage='confirming that the hosted login window remains locked after wake';
        await sendTestConsole('wake');
        await sleep(900);
        assert.equal((await status())?.desktop,false,'Hosted console stopped being locked before entering the test credential');
        report.checks.push({label:'Normal hosted login window remained locked after a wake key'});
        stage='checking whether normal hosted sign-in can continue';
        assert(process.env.RD_QA_HOSTED_LOGIN_FILE,'The hosted account could not prepare a verified temporary login credential');
        await sendTestConsole('confirm-test-account-prompt');
      }
      stage='entering the disposable credential into the locked console';
      await sendTestConsole('unlock');
    }
  }
  stage='waiting for local Mac unlock';
  await until(async()=>(await status())?.desktop===true,75);
  await connected(page);
  assert.equal(await page.locator('#cursor-settings').getAttribute('data-cursor-mode'),'host');
  if(testLockPixels){
    await probe(page,'Mac locked desktop withheld stream and recovered hidden after unlock',await fixtureState(false),false);
  }else{
    const framesAfterUnlock=await page.evaluate(()=>window.cursorProbeDrawCount ?? 0);
    assert(framesAfterUnlock>framesWhileLocked,'No fresh decoded image was presented after Mac unlock');
    report.checks.push({label:'Mac withheld video during OS lock and presented new video with the hidden policy after unlock',
      canvasHiddenWhileLocked:true,framesPresentedAfterUnlock:framesAfterUnlock-framesWhileLocked});
  }
}

(async()=>{
  await until(()=>fetch(origin).then(r=>r.ok).catch(()=>false));
  viewer=await chromium.launch({channel:'chrome',headless:true});
  const context=await viewer.newContext({viewport:{width:1100,height:800}}), page=await context.newPage();
  page.setDefaultTimeout(10000);
  const pageErrors=[];
  page.on('pageerror',error=>pageErrors.push(error.name));
  const streams=[];
  page.on('websocket',ws=>{
    const url=new URL(ws.url());if(url.pathname!=='/stream')return;
    const state={mode:url.searchParams.get('cursor'),ack:false,earlyVideo:false,video:false,videoPackets:0};streams.push(state);
    ws.on('framereceived',({payload})=>{
      if(!Buffer.isBuffer(payload))return;
      if(payload[0]===1){
        const value=JSON.parse(payload.subarray(1).toString());
        if(value.type==='cursor'&&value.hidden===true&&value.ok===true&&value.id===0)state.ack=true;
      }
      if(payload[0]===2){if(!state.ack&&!state.video)state.earlyVideo=true;state.video=true;state.videoPackets++;}
    });
  });
  await page.addInitScript(()=>{
    const original=CanvasRenderingContext2D.prototype.drawImage;
    CanvasRenderingContext2D.prototype.drawImage=function(...args){
      const result=original.apply(this,args), p=window.cursorProbe;
      if(this.canvas.id!=='video')return result;
      window.cursorProbeDrawCount=(window.cursorProbeDrawCount ?? 0)+1;
      if(!p)return result;
      const {width,height}=this.canvas;
      const x=Math.min(width-72,Math.max(0,Math.round(p.x*width)-14));
      const y=Math.min(height-72,Math.max(0,Math.round(p.y*height)-14));
      const pixels=this.getImageData(x,y,72,72).data;
      let magenta=0,teal=0;
      for(let i=0;i<pixels.length;i+=4){
        if(pixels[i]>155&&pixels[i+1]<95&&pixels[i+2]>145)magenta++;
        if(pixels[i]<70&&pixels[i+1]>65&&pixels[i+1]<145&&pixels[i+2]>55&&pixels[i+2]<125)teal++;
      }
      p.frames++;p.maxMagenta=Math.max(p.maxMagenta,magenta);p.maxTeal=Math.max(p.maxTeal,teal);
      p.maxOther=Math.max(p.maxOther??0,72*72-teal);
      return result;
    };
  });
  stage='Mac browser login and first capture';
  await page.goto(origin);await page.locator('#password').fill(password);
  await page.getByRole('button',{name:'Connect',exact:true}).click();
  if(permissionOnly){
    await page.waitForFunction(()=>document.querySelector('#status')?.textContent==='Mac not ready');
    assert.equal(await page.locator('#video').isVisible(),false);
    assert.deepEqual(streams,[]);
    assert.deepEqual(pageErrors,[]);
    report.checks.push({label:'actual Mac privacy denial',canvasHidden:true,startedCapture:false});
    return;
  }
  await connected(page);
  assert.equal(await page.title(),'Remote Desktop — Mac');
  if(lockOnly){
    if(testLockPixels){
      if(guestForward){await guestFixture('fixture-start');guestFixtureStarted=true;}
      else launchFixture();
      await fixtureState(false);await sleep(1000);
      await probe(page,'Mac lock test visible positive control',await fixtureState(false),true);
    }
    await setHost(page,true);await connected(page);
    if(testLockPixels){
      await probe(page,'Mac lock test hidden before lock',await fixtureState(false),false);
    }else{
      report.checks.push({label:'Mac presented real video with Hide host cursor on before lock',canvasVisible:true});
    }
    if(process.env.RD_QA_HOSTED_PREFLIGHT_ONLY==='1'){
      const hidden=streams.filter(stream=>stream.mode==='hidden'&&stream.video);
      assert(hidden.length>=1 && hidden.every(stream=>stream.ack&&!stream.earlyVideo));
      report.hiddenStreams=hidden.length;report.streams=streams;
      assert.deepEqual(pageErrors,[]);
      return;
    }
    await checkDesktopLock(page,streams);
    const hidden=streams.filter(stream=>stream.mode==='hidden'&&stream.video);
    assert(hidden.length>=2 && hidden.every(stream=>stream.ack&&!stream.earlyVideo));
    report.hiddenStreams=hidden.length;report.streams=streams;
    assert.deepEqual(pageErrors,[]);
    return;
  }
  await appKit(page);
  if(!baseline){
    // Return to the physical desktop before activating a different host app.
    rectCommand('quit-second');await chromeHost(page);
    if(!nativeDisplayOnly){
      await hostPage.evaluate(()=>document.body.style.cursor="url('/pointer.svg') 1 1, auto");
      await hostPage.getByRole('button',{name:'Fullscreen'}).click();
      await hostPage.waitForFunction(()=>!!document.fullscreenElement);
      await sleep(1200);
    }
    const chromeFullscreen=await hostPage.evaluate(()=>({midX:screenX+outerWidth/2,midY:screenY+outerHeight/2,
      hostWidth:screen.width,hostHeight:screen.height}));
    await probeTransition(page,'fullscreen Chrome to windowed AppKit hidden',chromeFullscreen,async()=>{
      await hostBrowser.close();hostBrowser=null;
      launchFixture();await fixtureState(false);await sleep(1000);
    });
    await probe(page,'windowed AppKit after leaving fullscreen Chrome hidden',await fixtureState(false),false);
    if(checkLock)await checkDesktopLock(page,streams);
    const hidden=streams.filter(stream=>stream.mode==='hidden'&&stream.video);
    assert(hidden.length>=5 && hidden.every(stream=>stream.ack&&!stream.earlyVideo));
    report.hiddenStreams=hidden.length;
  }
  assert.deepEqual(pageErrors,[]);
  report.browserTitle=await page.title();
  report.streams=streams;
})().catch(error=>{
  report.error=`${stage}: ${error.message.split('\n')[0]}`;process.exitCode=1;
}).finally(async()=>{
  console.log(JSON.stringify(report,null,2));
  const resultFile=guestForward?'mac-guest-lock-results.json':permissionOnly?'mac-permission-denied-results.json':baseline?'mac-baseline-results.json':
    lockOnly?'mac-lock-results.json':nativeDisplayOnly?'mac-physical-results.json':'mac-live-results.json';
  fs.writeFileSync(path.join(dir,resultFile),JSON.stringify(report,null,2));
  if(viewer)await viewer.close();if(hostBrowser)await hostBrowser.close();if(patternServer)patternServer.close();
  if(guestFixtureStarted){try {await guestFixture('fixture-stop',10000);}catch {}}
  if(fixture?.exitCode===null){rectCommand('quit-final');await sleep(300);if(fixture.exitCode===null)fixture.kill();}
  gateway.kill();
});
