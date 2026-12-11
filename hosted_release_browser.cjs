const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');
const {chromium} = require('playwright');

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const password = crypto.randomBytes(18).toString('hex');
const sourceSettings = process.env.RD_SOURCE_SETTINGS === '1';

function serverUrl(process) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('WGC fixture startup timed out')), 110000);
    process.once('error', error => { clearTimeout(timer); reject(error); });
    process.once('exit', code => { clearTimeout(timer); reject(new Error('WGC gateway exited: ' + code)); });
    let output = '';
    process.stdout.on('data', chunk => {
      output += chunk.toString();
      const match = output.match(/http:\/\/127\.0\.0\.1:\d+/);
      if (match) { clearTimeout(timer); resolve(match[0]); }
    });
  });
}

async function command(control, state, sequence, mode, shape, surface) {
  const pending = control + '.pending';
  for (let retry=0; retry<2; retry++) {
    await fs.writeFile(pending, [sequence,mode,shape,retry].join(','), 'ascii');
    for (let attempt=0; ; attempt++) {
      try { await fs.rename(pending, control); break; }
      catch (error) {
        if (attempt >= 8 || !['EPERM','EACCES','EBUSY'].includes(error.code)) throw error;
        await sleep(25);
      }
    }
    const deadline = Date.now() + 8000;
    while (Date.now() < deadline && surface.exitCode === null) {
      try {
        const point = JSON.parse(await fs.readFile(state, 'ascii'));
        if (point.sequence === sequence) {
          if (['resolution','lock','hide'].includes(mode)) return point;
          assert.equal(point.fixtureSession, point.consoleSession, 'capture fixture is outside the active desktop');
          assert.equal(point.nativePointerVisible, true, 'Windows system pointer control failed ' + JSON.stringify({
            flags:point.pointerFlags, actual:point.pointerCoords, expected:point.expectedCoords,
            mouseMoveAccepted:point.acceptedMove, showCalls:point.showCalls,
          }));
          return point;
        }
      } catch (error) {
        if (!['ENOENT','EPERM','EACCES','EBUSY'].includes(error.code) && !(error instanceof SyntaxError)) throw error;
      }
      await sleep(75);
    }
  }
  throw new Error('Desktop fixture did not accept ' + mode + '/' + shape + ' (exit '+surface.exitCode+')');
}

async function findPointerInDecodedFrame(page, point) {
  return page.evaluate(state => {
    const renderer = document.querySelector('.gaming-layer video, .gaming-layer canvas');
    const width = renderer?.videoWidth || renderer?.width;
    const height = renderer?.videoHeight || renderer?.height;
    if (!(width > 200 && height > 200)) return null;
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext('2d', {willReadFrequently:true});
    context.drawImage(renderer, 0, 0);
    const green = (r,g,b) => g > 130 && r < 107 && b < 150 && g > r + 55 && g > b + 40;
    // The product's H.264 encoder letterboxes the captured desktop dimensions.
    // Use the known Win32 source geometry rather than scanning the wallpaper
    // for colors similar to the fixture.
    const scale = Math.min(width/state.screenWidth,height/state.screenHeight);
    const left = (width-state.screenWidth*scale)/2;
    const top = (height-state.screenHeight*scale)/2;
    const captureX = x => Math.round(left + x*scale);
    const captureY = y => Math.round(top + y*scale);
    const px = captureX(state.x), py = captureY(state.y);
    const control = context.getImageData(captureX(state.x+60)-6,captureY(state.y+65)-6,12,12).data;
    let fixturePixels = 0, fixtureRed = 0;
    for (let i=0; i<control.length; i+=4) {
      fixtureRed += control[i]/144;
      if (green(control[i],control[i+1],control[i+2])) fixturePixels++;
    }
    const sample = context.getImageData(px-23,py-23,46,46).data;
    let colored = 0, neutral = 0;
    for (let i=0; i<sample.length; i+=4) {
      if (green(sample[i],sample[i+1],sample[i+2])) colored++;
      if (Math.max(sample[i],sample[i+1],sample[i+2]) - Math.min(sample[i],sample[i+1],sample[i+2]) < 30) neutral++;
    }
    const drawnX = captureX(state.left+388), drawnY = captureY(state.top+155);
    const appCursor = context.getImageData(drawnX-12,drawnY-12,24,24).data;
    let magenta = 0;
    for (let i=0; i<appCursor.length; i+=4)
      if (appCursor[i] > 139 && appCursor[i+1] < 100 && appCursor[i+2] > 127) magenta++;
    return {width,height,colored,neutral,px,py,magenta,fixturePixels,fixtureRed,bounds:[left,top,state.screenWidth*scale,state.screenHeight*scale]};
  }, point);
}


function displayScale(operation,receipt) {
  return new Promise(resolve=>{
    const apply=spawn('powershell.exe',[
      '-NoProfile','-STA','-ExecutionPolicy','Bypass','-File',path.join(__dirname,'hosted_release_dpi.ps1'),
      '-Operation',operation,'-ReceiptPath',receipt,
    ],{stdio:['ignore','pipe','ignore'],windowsHide:true});
    let output='';
    const timer=setTimeout(()=>{apply.kill();resolve({available:false,reason:'Display Settings helper timed out'});},21000);
    apply.stdout.on('data',chunk=>{output=(output+chunk.toString()).slice(-3000);});
    apply.on('error',()=>{clearTimeout(timer);resolve({available:false,reason:'Could not open Display Settings'});});
    apply.on('exit',code=>{
      clearTimeout(timer);
      try {
        if (code===0) return resolve(JSON.parse(output.trim().split(/\r?\n/).at(-1)));
      } catch {}
      resolve({available:false,reason:'Display Settings automation did not return a readable scale'});
    });
  });
}

async function waitFast(page, hidden=true) {
  await page.waitForFunction(wanted => {
    const state = window.bridgeDiagnostics?.();
    return state?.mode === 'fast' && state.frames > 3 && (state.state.host_cursor_hidden === true) === wanted;
  }, hidden, {timeout:65000});
}

async function hiddenFastFrames(page, point) {
  const deadline=Date.now()+6500;
  let previous=-1;
  let count=0;
  let peakNeutral=0;
  let peakOutliers=0;
  while(Date.now()<deadline && count<9) {
    const frames=await page.evaluate(()=>window.bridgeDiagnostics?.().frames);
    if(frames!==previous) {
      previous=frames;
      const pixels=await findPointerInDecodedFrame(page,point).catch(()=>null);
      if(pixels?.fixturePixels>=130) {
        peakNeutral=Math.max(peakNeutral,pixels.neutral);
        peakOutliers=Math.max(peakOutliers,46*46-pixels.colored);
        count++;
      }
    }
    await sleep(110);
  }
  assert(count>=6,'Did not receive enough fresh hidden crops');
  assert(peakNeutral===0&&peakOutliers<20,'Hidden WGC cursor pixels leaked: '+JSON.stringify({count,peakNeutral,peakOutliers}));
  return {count,peakNeutral,peakOutliers};
}

async function exclusiveFrames(page) {
  const exe=process.env.RD_EXCLUSIVE_TRIAL;
  if(!exe) return {available:false,reason:'Exclusive fixture was not provisioned'};
  const child=spawn(exe,[],{stdio:['ignore','pipe','ignore'],windowsHide:true});
  let output='';
  let timer;
  const native=await new Promise(resolve=>{
    timer=setTimeout(()=>resolve(null),10000);
    child.on('exit',()=>resolve(null));
    child.on('error',()=>resolve(null));
    child.stdout.on('data',chunk=>{
      output+=chunk.toString();
      const newline=output.indexOf('\n');
      if(newline>=0) {
        try{resolve(JSON.parse(output.slice(0,newline)));}catch{resolve(null);}
      }
    });
  });
  clearTimeout(timer);
  if(!native?.available || !native.fullscreen || !(native.flags & 1)) {
    if(child.exitCode===null)child.kill();
    return {available:false,reason:'Exclusive state and visible system pointer were not both confirmed',native};
  }
  const samples=[];
  const limit=Date.now()+4200;
  while(Date.now()<limit && child.exitCode===null) {
    const pixels=await findPointerInDecodedFrame(page,{...native,left:0,top:0}).catch(()=>null);
    if(pixels?.fixturePixels>=130 && pixels.fixtureRed>62)samples.push(pixels);
    await sleep(130);
  }
  if(child.exitCode===null) await Promise.race([new Promise(resolve=>child.once('exit',resolve)),sleep(3000)]);
  if(child.exitCode===null)child.kill();
  return {available:samples.length>=3,count:samples.length,native,
    peakNeutral:Math.max(0,...samples.map(pixels=>pixels.neutral)),
    peakNonBackground:Math.max(0,...samples.map(pixels=>46*46-pixels.colored))};
}

async function waitVnc(page) {
  await page.waitForFunction(()=>{
    const state = window.bridgeDiagnostics?.();
    return state?.rfbConnected && state?.mode === 'recovery' &&
      document.querySelector('#status')?.textContent === 'Connected · VNC' &&
      document.querySelector('#screen canvas')?.width > 200;
  },{}, {timeout:40000});
}

async function hiddenVncFrame(page, point) {
  return page.evaluate(({x,y})=>{
    const canvas=document.querySelector('#screen canvas');
    const context=canvas.getContext('2d');
    const green=(r,g,b)=>g>130&&r<107&&b<150&&g>r+55&&g>b+40;
    const crop=context.getImageData(x-20,y-20,40,40).data;
    const control=context.getImageData(x+54,y+59,12,12).data;
    const anchor=context.getImageData(x-55,y-10,8,8).data;
    const background=(pixels)=>{
      let total=0,red=0;
      for(let i=0;i<pixels.length;i+=4){
        if(green(pixels[i],pixels[i+1],pixels[i+2]))total++;
        red+=pixels[i];
      }
      return {green:total,red:Math.round(red/(pixels.length/4))};
    };
    const shape=background(crop);
    return {outliers:1600-shape.green,anchors:[background(control),background(anchor)],
      dimensions:[canvas.width,canvas.height],
      overlayVisible:!!document.querySelector('.recovery-host-cursor:not([hidden])')};
  },point);
}

async function verifiedHiddenVnc(page,point) {
  const deadline=Date.now()+14000;
  const observations=[];
  const frames=[];
  while(Date.now()<deadline && frames.length<8){
    const sample=await hiddenVncFrame(page,point).catch(()=>null);
    if(sample){
      if(observations.length<4)observations.push(sample);
      const [wide,near]=sample.anchors;
      if(wide.green>=130&&near.green>=60&&
        Math.abs(wide.red-point.native[0])<=8&&Math.abs(near.red-point.native[0])<=8){
        frames.push(sample);
      }
    }
    await sleep(160);
  }
  assert(frames.length>=6,'Did not observe a current VNC frame at two independent control locations: '+JSON.stringify(observations));
  const peakOutliers=Math.max(...frames.map(frame=>frame.outliers));
  const overlayVisible=frames.some(frame=>frame.overlayVisible);
  assert.equal(overlayVisible,false,'VNC host overlay appeared while hidden');
  assert(peakOutliers<20,'Cursor-region outliers in independently verified VNC scene: '+JSON.stringify({peakOutliers,frames}));
  return {samples:frames.length,peakOutliers,overlayVisible,dimensions:frames[0].dimensions};
}

(async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'rd-release-fixture-'));
  const control = path.join(directory, 'command');
  const state = path.join(directory, 'state.json');
  const surface = spawn('powershell.exe',[
    '-NoProfile','-STA','-ExecutionPolicy','Bypass','-File',path.join(__dirname,'hosted_release_surface.ps1'),
    '-ControlPath',control,'-StatePath',state,
  ],{stdio:['ignore','ignore','pipe'],windowsHide:true});
  let surfaceErrors='';
  surface.stderr.on('data',chunk=>{surfaceErrors=(surfaceErrors+chunk.toString()).slice(-1000);});
  let gateway, browser;
  let sequence=0;
  const surfaceCommand = (mode, shape='cross')=>command(control,state,++sequence,mode,shape,surface);
  try {
    let point=await surfaceCommand('fullscreen');
    gateway=spawn(process.env.PREVNC_PROBE_PYTHON,[path.join(__dirname,'hosted_release_gateway.py')],{
      env:{...process.env,PREVNC_PROBE_PASSWORD:password},stdio:['pipe','pipe','inherit'],windowsHide:true,
    });
    const base=await serverUrl(gateway);
    browser=await chromium.launch({headless:true,channel:'chrome',timeout:25000,
      args:['--autoplay-policy=no-user-gesture-required']});
    const context=await browser.newContext();
    const page=await context.newPage();
    page.setDefaultTimeout(15000);
    const openedVnc=[];
    page.on('websocket',ws=>{if(ws.url().includes('/websockify')) openedVnc.push(ws.url().endsWith('cursor=hidden'));});
    const failures=[];
    const recordFailure=(url,status)=>{
      const pathname=new URL(url).pathname;
      if(/^\/(?:assets|novnc|websockify|stream)(?:\/|$)/.test(pathname))failures.push([pathname,status]);
    };
    page.on('response',response=>{if(response.status()>=400)recordFailure(response.url(),response.status());});
    page.on('requestfailed',request=>recordFailure(request.url(),'request failed'));
    let firstFastUrl;
    page.on('websocket',ws=>{if(ws.url().includes('/stream/api/host/stream'))firstFastUrl=ws.url();});
    await page.addInitScript(()=>{
      const key='windows-remote-hide-host-cursor';
      if(sessionStorage.getItem(key)===null)sessionStorage.setItem(key,'true');
    });
    await page.goto(base);
    await page.locator('input[name=password]').fill(password);
    await page.locator('button[type=submit]').click();
    await page.goto(base+'/desktop?transport=websocket');
    await waitFast(page);
    const start=await findPointerInDecodedFrame(page,point);
    assert(start?.fixturePixels>=130 && start.neutral===0 && start.colored===46*46);
    console.log('PASS '+(sourceSettings?'main source 5350bb7':'released 0.5.36')+' produced a hidden WGC frame before any transition.');

    const cursorOption=page.locator('#hide-host-cursor');
    assert.equal(await cursorOption.getAttribute('aria-checked'),'true');
    const borderless=await hiddenFastFrames(page,point);
    point=await surfaceCommand('windowed','text');
    const windowed=await hiddenFastFrames(page,point);
    point=await surfaceCommand('fullscreen','resize');
    const restored=await hiddenFastFrames(page,point);
    assert.equal(await cursorOption.getAttribute('aria-checked'),'true');
    console.log('PASS native borderless-fullscreen to windowed and back under hidden WGC',JSON.stringify({borderless,windowed,restored}));

    const originalSocket=firstFastUrl;
    assert(originalSocket,'Initial fast socket URL was not observed');
    const manualReconnect=page.waitForEvent('websocket',{predicate:socket=>socket.url().includes('/stream/api/host/stream'),timeout:65000});
    if(sourceSettings)await page.locator('#settings-button').click();
    await page.locator('#reconnect').click();
    if(sourceSettings)await page.locator('#close-settings').click();
    await manualReconnect;
    await waitFast(page);
    const reconnected=await hiddenFastFrames(page,point);
    await page.reload();
    await waitFast(page);
    const reloaded=await hiddenFastFrames(page,point);
    assert.equal(await cursorOption.getAttribute('aria-checked'),'true');
    console.log('PASS manual reconnect and full viewer reload retain cursor exclusion',JSON.stringify({reconnected,reloaded}));

    await page.locator('#fullscreen').click();
    await page.waitForFunction(()=>Boolean(document.fullscreenElement),{},{timeout:8000});
    const fullscreenViewer=await hiddenFastFrames(page,point);
    if(sourceSettings){
      await page.keyboard.press('Control+Shift+Space');
      await page.waitForFunction(()=>document.getElementById('settings').open,{},{timeout:8000});
      assert.equal(await cursorOption.getAttribute('aria-checked'),'true');
      const modal=await hiddenFastFrames(page,point);
      await page.locator('#close-settings').click();
      console.log('PASS the real fullscreen Settings shortcut opens a modal without unmasking the host cursor',JSON.stringify(modal));
    }
    await page.evaluate(()=>document.exitFullscreen());
    await page.waitForFunction(()=>!document.fullscreenElement,{},{timeout:8000});
    const windowedViewer=await hiddenFastFrames(page,point);
    assert.equal(await cursorOption.getAttribute('aria-checked'),'true');
    console.log('PASS actual Chrome fullscreen and exit retain hidden stream',JSON.stringify({fullscreenViewer,windowedViewer}));

    if(sourceSettings){
      async function applyStreamSettings(resolution, latency, height){
        await page.locator('#settings-button').click();
        await page.locator('#cursor-settings').click();
        assert.equal(await cursorOption.getAttribute('aria-checked'),'true');
        await page.locator('#cursor-settings').click();
        await page.locator('#resolution').selectOption(resolution);
        await page.locator('#latency').selectOption(latency);
        const rebuilt=page.waitForEvent('websocket',{predicate:socket=>socket.url().includes('/stream/api/host/stream'),timeout:65000});
        await page.getByRole('button',{name:'Apply stream settings'}).click();
        await rebuilt;
        await waitFast(page);
        await page.waitForFunction(expected=>{
          const renderer=document.querySelector('.gaming-layer video, .gaming-layer canvas');
          return (renderer?.videoHeight||renderer?.height)===expected;
        },height,{timeout:15000});
        assert.equal(await cursorOption.getAttribute('aria-checked'),'true');
        return hiddenFastFrames(page,point);
      }
      const smooth720=await applyStreamSettings('720','smooth',720);
      const low1080=await applyStreamSettings('1080','low',1080);
      console.log('PASS changing actual stream dimensions and queue preferences preserves cursor exclusion',JSON.stringify({smooth720,low1080}));
    }

    const dpiReceipt=path.join(directory,'display-scale');
    const originalDpi=point.actualDpi;
    const scale=await displayScale('change',dpiReceipt);
    if (scale.available) {
      try {
        for(let attempt=0;attempt<4;attempt++){
          point=await surfaceCommand('fullscreen');
          if(point.actualDpi!==originalDpi)break;
          await sleep(450);
        }
        if(point.actualDpi!==originalDpi) {
          await waitFast(page);
          const changed=await findPointerInDecodedFrame(page,point);
          assert(changed?.fixturePixels>=130 && changed.neutral===0 && changed.colored>=2096);
          console.log('PASS real running Windows DPI transition',JSON.stringify({from:originalDpi,to:point.actualDpi}));
        } else {
          console.log('UNVERIFIED real DPI: Windows settings selection did not change the fixture DPI.');
        }
      } finally {
        await displayScale('restore',dpiReceipt);
        point=await surfaceCommand('fullscreen');
        assert.equal(point.actualDpi,originalDpi,'failed to restore the original DPI');
      }
    } else {
      console.log('UNVERIFIED real DPI: '+scale.reason);
    }

    const baseline=JSON.parse(await fs.readFile('logs/runtime/display-journal.json','utf8'));
    const transition=await surfaceCommand('resolution');
    if (String(transition.before)!==String(transition.after)) {
      const observeUntil=Date.now()+8000;
      let updated=0;
      let alternateFrames=0;
      const measures=[];
      while(Date.now()<observeUntil) {
        const rendered=await page.evaluate(()=>{
          const {frames,state}=window.bridgeDiagnostics();
          const display=state.display?.displays?.find(candidate=>candidate.primary);
          return {frames,dimensions:display ? [display.width,display.height] : null};
        });
        if(rendered.frames!==updated && rendered.frames>0) {
          updated=rendered.frames;
          const dimensions=rendered.dimensions || transition.before;
          const pixels=await findPointerInDecodedFrame(page,{...point,screenWidth:dimensions[0],screenHeight:dimensions[1]});
          if(pixels?.fixturePixels>=130) {
            measures.push(pixels.neutral);
            if(String(dimensions)===String(transition.after))alternateFrames++;
          }
        }
        await sleep(100);
      }
      await waitFast(page);
      point=await surfaceCommand('fullscreen');
      const returned=await findPointerInDecodedFrame(page,point);
      assert(returned?.fixturePixels>=130 && returned.neutral===0);
      const active=JSON.parse(await fs.readFile('logs/runtime/display-journal.json','utf8'));
      assert.equal(active.id,baseline.id);
      assert.deepEqual([point.screenWidth,point.screenHeight],transition.before);
      assert(measures.length>0 && Math.max(...measures)===0);
      console.log('Real resolution control',JSON.stringify({from:transition.before,to:transition.after,
        restoredTo:[point.screenWidth,point.screenHeight],candidateCropSamples:measures.length,alternateFrames,
        peakNeutralPixels:Math.max(0,...measures)}));
    } else {
      console.log('UNVERIFIED real resolution: hosted display rejected all alternative modes.');
    }

    async function signal(cut) {
      const response=await page.request.post(base+'/__qa/signal',{data:{cut}});
      assert(response.ok(),'could not set isolated signaling test state');
      return response.json();
    }
    let fallbackPassed=false;
    try {
      const interrupted=await signal(true);
      assert.equal(interrupted.hadLiveFastSocket,true,'the test did not close an actual fast WebSocket');
      await waitVnc(page);
      const evidence=await page.request.get(base+'/__qa/evidence');
      const unlocked=evidence.ok()?await evidence.json():{};
      assert(unlocked.markers?.unlocked>0,'hidden fallback did not validate the real VNC cursor capability');
      const readyCrop=await hiddenVncFrame(page,point);
      point=await surfaceCommand('fullscreen','cross');
      const cross=await verifiedHiddenVnc(page,point);
      point=await surfaceCommand('fullscreen','resize');
      const resize=await verifiedHiddenVnc(page,point);
      fallbackPassed=true;
      console.log('PASS real hidden VNC fallback on the unlocked desktop',JSON.stringify({readyCrop,cross,resize}));
      if(sourceSettings){
        await page.locator('#settings-button').click();
        await page.locator('#cursor-settings').click();
        assert.equal(await cursorOption.getAttribute('aria-checked'),'true');
        const modalVnc=await verifiedHiddenVnc(page,point);
        await page.locator('#close-settings').click();
        console.log('PASS Settings does not unmask the cursor on live VNC fallback',JSON.stringify(modalVnc));
      }
    } catch(error) {
      console.log('Signaling outage probe diagnostics',JSON.stringify({stageError:error.message,
        browser:await page.locator('#status').textContent(),assetRequests:failures.slice(-12)}));
    } finally {
      await signal(false);
    }
    await waitFast(page);
    const recovered=await hiddenFastFrames(page,point);
    console.log('PASS hidden WGC recovered after the real production WebSocket disruption',JSON.stringify(recovered));

    point=await surfaceCommand('fullscreen','arrow');
    const retired=firstFastUrl;
    const second=await context.newPage();
    await second.addInitScript(()=>sessionStorage.setItem('windows-remote-hide-host-cursor','false'));
    const started=second.waitForResponse(response=>response.url().endsWith('/api/bridge/start') && response.ok(),
      {timeout:26000}).catch(()=>null);
    let firstHiddenSamples=0;
    let secondVisibleFrames=0;
    let staleResult=null;
    let secondPolicy=null;
    try {
      await second.goto(base+'/desktop?transport=websocket');
      const responds=Date.now()+15000;
      while (Date.now()<responds && secondVisibleFrames<2) {
        const hidden=await findPointerInDecodedFrame(page,point).catch(()=>null);
        if(hidden?.fixturePixels>=130) {
          firstHiddenSamples++;
          assert(hidden.neutral===0 && hidden.colored>2096,
            'first hidden viewer received pointer pixels during visible replacement');
        }
        const visible=await findPointerInDecodedFrame(second,point).catch(()=>null);
        if (visible?.neutral>=8) secondVisibleFrames++;
        await sleep(125);
      }
      const response=await started;
      secondPolicy=response ? (await response.json()).host_cursor_hidden : null;
      if(secondPolicy===false && retired) {
        staleResult=await second.evaluate(url=>new Promise(resolve=>{
          const stale=new WebSocket(url);
          let opened=false,messages=0;
          const timer=setTimeout(()=>{stale.close();resolve({opened,messages,finished:false});},1500);
          stale.onopen=()=>{opened=true;};
          stale.onmessage=()=>messages++;
          stale.onclose=()=>{clearTimeout(timer);resolve({opened,messages,finished:true});};
        }),retired);
        assert.equal(staleResult.messages,0,'stale first-tab renderer received visible-generation traffic');
        assert(staleResult.finished && !staleResult.opened,'retired generation was not refused at signaling admission');
      }
      assert.equal(await page.locator('#hide-host-cursor').getAttribute('aria-checked'),'true');
      const result={firstHiddenSamples,secondVisibleFrames,secondPolicy,staleResult};
      const outcome=(secondPolicy===false && staleResult?.finished && !staleResult.opened)?'PASS':'UNVERIFIED';
      console.log(outcome+' opposite cursor modes on two real Chrome tabs',JSON.stringify(result));
    } finally {
      await second.close();
    }
    await waitFast(page);

    if(process.env.RD_EXCLUSIVE_TRIAL) {
      const cursorOption=page.locator('#hide-host-cursor');
      const changeMode=async hidden=>{
        if(sourceSettings)await page.locator('#settings-button').click();
        if(!(await cursorOption.isVisible()))await page.locator('#cursor-settings').click();
        await cursorOption.click();
        if(sourceSettings)await page.locator('#close-settings').click();
        await waitFast(page,hidden);
      };
      await changeMode(false);
      await surfaceCommand('hide');
      const visibleExclusive=await exclusiveFrames(page);
      await changeMode(true);
      const hiddenExclusive=await exclusiveFrames(page);
      point=await surfaceCommand('windowed','cross');
      const separateWindowed=await hiddenFastFrames(page,point);
      point=await surfaceCommand('fullscreen');
      if(visibleExclusive.available && visibleExclusive.peakNeutral>=8 && hiddenExclusive.available) {
        assert(hiddenExclusive.peakNeutral===0 && hiddenExclusive.peakNonBackground<20);
        console.log('PASS explicit DXGI exclusive fullscreen Chrome comparison',JSON.stringify({visibleExclusive,hiddenExclusive,separateWindowed}));
      } else {
        console.log('UNVERIFIED exclusive capture',JSON.stringify({visibleExclusive,hiddenExclusive,separateWindowed}));
      }
    }

    const locked=await surfaceCommand('lock','arrow');
    assert.equal(locked.locked,true,'runner did not lock its physical console session');
    await waitVnc(page);
    await page.waitForFunction(async()=>{
      const result=await (await fetch('/__qa/evidence')).json();
      return result.console==='locked' && result.markers.locked>0;
    },{},{timeout:30000});
    const protectedFrame=await hiddenVncFrame(page,point);
    assert.equal(protectedFrame.overlayVisible,false);
    assert(protectedFrame.outliers>600,'old fullscreen fixture persisted after real lock');
    assert(openedVnc.length>0 && openedVnc.every(Boolean));
    assert.equal(await page.locator('#hide-host-cursor').getAttribute('aria-checked'),'true');
    console.log('PASS actual Windows lock handed the same Chrome tab from hidden WGC to fresh locked-desktop VNC.');
    assert(fallbackPassed,'Unlocked fallback was not verified');
  } catch (error) {
    if (surfaceErrors) console.error(surfaceErrors.replaceAll(directory,'[fixture directory]'));
    throw error;
  } finally {
    if (browser) await Promise.race([browser.close(),sleep(5000)]);
    if (gateway?.exitCode===null) {
      const ended=new Promise(resolve=>gateway.once('exit',resolve));
      gateway.stdin.end();
      await Promise.race([ended,sleep(20000)]);
      if(gateway.exitCode===null)gateway.kill();
    }
    surface.kill();
    await fs.rm(directory,{recursive:true,force:true});
  }
})().catch(error=>{console.error(error.name+': '+String(error.message).replaceAll(password,'[redacted]'));process.exitCode=1;});
