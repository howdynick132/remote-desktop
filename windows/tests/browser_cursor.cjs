// Actual browser Pointer Lock against a synthetic host-state source. No PC capture.
const {chromium}=require('playwright');
const http=require('node:http'),fs=require('node:fs'),path=require('node:path');
const assert=require('node:assert/strict');
const assets=path.join(__dirname,'../web/assets');
const server=http.createServer((req,res)=>{
  const name=req.url.slice(1);
  if(['auto-mouse.js','cursor-toggle.css','app.css'].includes(name)){
    res.setHeader('Content-Type',name.endsWith('.js')?'text/javascript':'text/css');
    res.end(fs.readFileSync(path.join(assets,name)));return;
  }
  res.setHeader('Content-Type','text/html');
  res.end(`<link rel="stylesheet" href="/app.css"><link rel="stylesheet" href="/cursor-toggle.css">
    <button id="engage">Synthetic game captures mouse</button>
    <div id="screen" style="height:600px"><div class="gaming-layer" tabindex="0">Synthetic game</div></div>
    <script type="module">
      import {AutoMouse} from '/auto-mouse.js';
      const layer=document.querySelector('.gaming-layer');window.mode='follow';
      window.mouse=new AutoMouse(layer,{setConfig(c){window.mode=c.mouseMode;}});
      document.querySelector('#engage').onclick=()=>{layer.focus();mouse.observe({available:true,relative:true,shape:'crosshair'});};
      window.ready=true;
    </script>`);
});
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await chromium.launch({headless:true,channel:process.env.PREVNC_BROWSER_CHANNEL||'chrome'});
  try{
    const page=await browser.newPage({viewport:{width:1366,height:768}}),errors=[];
    page.on('pageerror',e=>errors.push(String(e)));
    await page.goto(`http://127.0.0.1:${server.address().port}`);
    await page.waitForFunction(()=>window.ready);
    await page.locator('#engage').click();
    await page.waitForFunction(()=>!!document.pointerLockElement&&window.mode==='relative');
    // Cursor-status transport loss must not unlock a still-captured game.
    await page.evaluate(()=>mouse.observe({available:false}));
    await page.waitForTimeout(200);
    assert.equal(await page.evaluate(()=>!!document.pointerLockElement&&mouse.canSendPointer()),true);
    await page.evaluate(()=>{mouse.observe({available:true,relative:false});mouse.observe({available:true,relative:true});});
    await page.waitForTimeout(200);
    assert.equal(await page.evaluate(()=>!!document.pointerLockElement),true,'Brief host visibility flicker released client capture');
    await page.evaluate(()=>mouse.observe({available:true,relative:false,shape:'ew-resize'}));
    await page.waitForFunction(()=>!document.pointerLockElement&&window.mode==='follow');
    assert.equal(await page.locator('.gaming-layer').evaluate(e=>getComputedStyle(e).cursor),'ew-resize');
    await page.evaluate(()=>document.querySelector('#screen').classList.add('hide-local-cursor'));
    assert.equal(await page.locator('.gaming-layer').evaluate(e=>getComputedStyle(e).cursor),'none');
    await page.evaluate(()=>document.querySelector('#screen').classList.remove('hide-local-cursor'));
    await page.locator('#engage').click();
    await page.waitForFunction(()=>!!document.pointerLockElement);
    await page.evaluate(()=>document.exitPointerLock());
    await page.waitForFunction(()=>!document.pointerLockElement&&window.mode==='follow');
    assert.equal(await page.evaluate(()=>mouse.canSendPointer()),false,'Unlocked client forwarded movement to a captured game');
    await page.evaluate(()=>mouse.observe({available:true,relative:true,shape:'text'}));
    assert.equal(await page.evaluate(()=>!!document.pointerLockElement),false,'same host state must not recapture after user escape');
    assert.equal(await page.locator('.mouse-capture-hint').isVisible(),true);
    const hintBox=await page.locator('.mouse-capture-hint').boundingBox();
    assert(hintBox.height<100&&hintBox.width<1000,'Capture hint must not cover/dim the remote desktop');
    // Re-engagement click locks the browser again; it must not need a manual mode toggle.
    await page.locator('.gaming-layer').click({position:{x:50,y:50}});
    await page.waitForFunction(()=>!!document.pointerLockElement&&window.mode==='relative');
    await page.evaluate(()=>mouse.stop());
    await page.waitForFunction(()=>!document.pointerLockElement&&window.mode==='follow');
    assert.equal(await page.locator('.mouse-capture-hint').count(),0);
    assert.deepEqual(errors,[]);
    console.log('PASS real Chromium Pointer Lock: host capture, menu release, resize cursor, local hiding, browser escape, click recapture, teardown; no page errors');
  }finally{await browser.close();await new Promise(resolve=>server.close(resolve));}
})().catch(error=>{console.error(error);server.close();process.exitCode=1;});
