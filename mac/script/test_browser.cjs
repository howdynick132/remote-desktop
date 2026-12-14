// Browser plugin not available. Direct Playwright QA against a synthetic-only local server.
const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const fs=require('fs');const path=require('path');
(async()=>{
  const output=process.argv[2];fs.mkdirSync(output,{recursive:true});
  const browser=await chromium.launch({channel:'chrome',headless:true});
  const errors=[],sent=[],streams=[],report={source:'SYNTHETIC hardware-encoded test pattern, NOT a live Mac screen',checks:{}};
  const page=await browser.newPage({viewport:{width:1440,height:900}});
  await page.addInitScript(storageUnavailable=>{
    if(storageUnavailable)Object.defineProperty(window,'sessionStorage',{get(){throw new DOMException('Storage unavailable','SecurityError');}});
    window.testDecodedFrames=0;const draw=CanvasRenderingContext2D.prototype.drawImage;
    CanvasRenderingContext2D.prototype.drawImage=function(...args){window.testDecodedFrames++;return draw.apply(this,args);};
  },process.env.RD_QA_DENY_STORAGE==='1');
  page.on('pageerror',error=>errors.push(error.message));
  page.on('websocket',socket=>{
    const url=new URL(socket.url());
    if(url.pathname!=='/stream')return;
    const capture={hidden:url.searchParams.get('cursor')==='hidden',ack:false,video:false,earlyVideo:false};
    streams.push(capture);
    socket.on('framesent',({payload})=>{try{sent.push(JSON.parse(payload));}catch{}});
    socket.on('framereceived',({payload})=>{
      if(!Buffer.isBuffer(payload))return;
      if(payload[0]===1){
        const message=JSON.parse(payload.subarray(1).toString());
        if(message.type==='cursor'&&message.initial===true&&message.ok===true&&message.hidden===capture.hidden)capture.ack=true;
      }else if(payload[0]===2){capture.video=true;capture.earlyVideo ||= !capture.ack;}
    });
  });
  await page.goto('http://127.0.0.1:16080');
  await page.locator('#password').fill('wrong');await page.getByRole('button',{name:'Connect',exact:true}).click();
  await page.locator('#login-error').filter({hasText:'2 attempts'}).waitFor();
  report.checks.retryFormVisible=await page.locator('#password').isVisible();
  await page.locator('#password').fill('test-only-password');await page.getByRole('button',{name:'Connect',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('#status')?.dataset.state==='connected');
  await page.evaluate(()=>document.querySelector('#connection-mode').textContent='Mac — SYNTHETIC TEST');
  const pixels=()=>page.evaluate(()=>Array.from(document.querySelector('canvas').getContext('2d').getImageData(50,50,1,1).data));
  const first=await pixels();await page.waitForTimeout(500);const second=await pixels();
  report.checks.advancingDecodedVideo=JSON.stringify(first)!==JSON.stringify(second);
  const count=await page.evaluate(()=>window.testDecodedFrames);await page.waitForTimeout(3000);
  report.syntheticDecodedFPS=Math.round((await page.evaluate(()=>window.testDecodedFrames)-count)/3*10)/10;
  await page.screenshot({path:path.join(output,'mac-desktop-synthetic.png')});
  await page.locator('#screen').click({position:{x:400,y:250}});
  await page.keyboard.press('Alt+ArrowRight');
  await page.getByRole('button',{name:'Previous Mac desktop',exact:true}).click();
  await page.waitForTimeout(200);
  report.checks.inputSent=sent.some(x=>x.type==='pointer' && x.action==='down');
  report.checks.nativeSpaceCommands=sent.some(x=>x.type==='space'&&x.direction==='right')&&sent.some(x=>x.type==='space'&&x.direction==='left');
  await page.getByRole('button',{name:'Fullscreen',exact:true}).click();
  await page.waitForFunction(()=>!!document.fullscreenElement);
  report.checks.fullscreenHidesToolbar=await page.locator('header').evaluate(e=>getComputedStyle(e).display==='none');
  await page.screenshot({path:path.join(output,'mac-fullscreen-synthetic.png')});
  await page.evaluate(()=>document.exitFullscreen());
  await page.getByRole('button',{name:'Reconnect',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('#status')?.dataset.state==='connected');
  report.checks.reconnect=true;
  await page.locator('#cursor-settings').click();
  await page.locator('#hide-host-cursor').click();
  await page.waitForFunction(()=>document.querySelector('#status')?.dataset.state==='connected'&&
    document.querySelector('#cursor-settings').dataset.cursorMode==='host');
  await page.reload();
  await page.waitForFunction(()=>document.querySelector('#status')?.dataset.state==='connected');
  report.checks.hostModeSurvivesReload=await page.locator('#cursor-settings').getAttribute('data-cursor-mode')==='host';
  const opened=streams.length;
  await page.request.post('http://127.0.0.1:16080/api/test/disconnect');
  for(let retry=0;retry<50&&streams.length===opened;retry++)await page.waitForTimeout(100);
  await page.waitForFunction(()=>document.querySelector('#status')?.dataset.state==='connected');
  report.checks.backendEOFAutoReconnect=streams.length>opened;
  const hiddenStreams=streams.filter(stream=>stream.hidden&&stream.video);
  report.checks.hiddenCaptureConfirmedBeforeVideo=hiddenStreams.length>=3&&hiddenStreams.every(stream=>stream.ack&&!stream.earlyVideo);
  await page.setViewportSize({width:390,height:844});
  report.checks.mobileNoOverflow=await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth && document.documentElement.scrollHeight<=innerHeight && document.querySelector('#screen').getBoundingClientRect().bottom<=innerHeight+1);
  await page.screenshot({path:path.join(output,'mac-mobile-synthetic.png')});
  report.errors=errors;report.checks.noPageErrors=errors.length===0;
  console.log(JSON.stringify(report,null,2));fs.writeFileSync(path.join(output,'browser-qa.json'),JSON.stringify(report,null,2));
  await browser.close();
  if(Object.values(report.checks).some(x=>!x))process.exitCode=1;
})().catch(error=>{console.error(error);process.exit(1);});
