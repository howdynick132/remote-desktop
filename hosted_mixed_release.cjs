const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');
const {chromium} = require('playwright');

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const password = crypto.randomBytes(18).toString('hex');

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



async function fast(page, hidden) {
  await page.waitForFunction(wanted=>{
    const view=window.bridgeDiagnostics?.();
    return view?.mode==='fast' && view.frames>=6 &&
      view.state.host_cursor_hidden===wanted;
  },hidden,{timeout:80000});
}

async function newerAck(probe, previous, hidden) {
  const deadline=Date.now()+75000;
  while(Date.now()<deadline) {
    const latest=probe.acks.at(-1);
    if(latest?.generation>previous) {
      assert.equal(latest.hidden,hidden,'replacement acknowledged the wrong cursor policy');
      return latest.generation;
    }
    await sleep(100);
  }
  throw new Error('Replacement did not acknowledge a fresh renderer generation');
}

async function probeSurface(page, point, expectedHidden) {
  let samples=0, peakNeutral=0, peakOutside=0;
  const deadline=Date.now()+10000;
  while (samples<9 && Date.now()<deadline) {
    const pixels=await findPointerInDecodedFrame(page,point).catch(()=>null);
    if (pixels?.fixturePixels>=130 && (pixels.fixtureRed>42)===(point.sequence%2===1)) {
      samples++;
      peakNeutral=Math.max(peakNeutral,pixels.neutral);
      peakOutside=Math.max(peakOutside,46*46-pixels.colored);
    }
    await sleep(160);
  }
  assert(samples>=6,'foreground tab did not present enough usable Windows fixture frames');
  if (expectedHidden) assert(peakNeutral===0 && peakOutside<20,'host pointer in foreground hidden video');
  else assert(peakNeutral>=12 && peakOutside>=35,'visible foreground tab did not show its host cursor');
  return {samples,peakNeutral,peakOutside};
}

function observe(page) {
  const state={url:null,acks:[],errors:[],sockets:new Map()};
  page.on('websocket', socket=>{
    const url=new URL(socket.url());
    if(url.pathname!=='/stream/api/host/stream')return;
    const observed={received:0,closed:false};
    socket.on('framereceived',()=>observed.received++);
    socket.on('close',()=>{observed.closed=true;});
    state.url=url.toString();
    state.sockets.set(state.url,observed);
  });
  page.on('response', async response=>{
    const pathname=new URL(response.url()).pathname;
    if(pathname==='/api/bridge/start' && response.ok()) {
      const body=await response.json().catch(()=>null);
      if(body)state.acks.push({generation:body.renderer_generation,hidden:body.host_cursor_hidden});
    }
    if(response.status()>=400 && /\/api\/bridge|\/stream/.test(pathname)) {
      state.errors.push({path:pathname,status:response.status()});
    }
  });
  return state;
}

function rejectRetired(page, oldUrl) {
  return page.evaluate(url=>new Promise(resolve=>{
    const retired=new WebSocket(url);
    let opened=false,messages=0;
    const timer=setTimeout(()=>{retired.close();resolve({opened,messages,closed:false});},2200);
    retired.onopen=()=>{opened=true;};
    retired.onmessage=()=>messages++;
    retired.onclose=()=>{clearTimeout(timer);resolve({opened,messages,closed:true});};
  }),oldUrl);
}

(async()=>{
  const directory=await fs.mkdtemp(path.join(os.tmpdir(),'rd-mixed-release-'));
  const control=path.join(directory,'request');
  const statePath=path.join(directory,'state.json');
  const surface=spawn('powershell.exe',[
    '-NoProfile','-STA','-ExecutionPolicy','Bypass','-File',path.join(__dirname,'hosted_release_surface.ps1'),
    '-ControlPath',control,'-StatePath',statePath,
  ],{stdio:['ignore','ignore','pipe'],windowsHide:true});
  let surfaceErrors='';
  surface.stderr.on('data',chunk=>{surfaceErrors=(surfaceErrors+chunk.toString()).slice(-1250);});
  let gateway,browser,first,second,hiddenProbe,visibleProbe;
  try {
    const basePoint=await command(control,statePath,1,'fullscreen','arrow',surface);
    gateway=spawn(process.env.PREVNC_PROBE_PYTHON,[path.join(__dirname,'hosted_wgc_gateway.py')],{
      env:{...process.env,PREVNC_PROBE_PASSWORD:password,PREVNC_PROBE_INTEGRATION:'1'},
      stdio:['pipe','pipe','ignore'],windowsHide:true,
    });
    const base=await serverUrl(gateway);
    browser=await chromium.launch({
      channel:'chrome',headless:false,timeout:25000,
      ignoreDefaultArgs:['--disable-backgrounding-occluded-windows'],
      args:['--autoplay-policy=no-user-gesture-required'],
    });
    const context=await browser.newContext();
    first=await context.newPage();
    hiddenProbe=observe(first);
    first.setDefaultTimeout(15000);
    await first.addInitScript(()=>{
      const key='windows-remote-hide-host-cursor';
      if(sessionStorage.getItem(key)===null)sessionStorage.setItem(key,'true');
    });
    await first.goto(base);
    await first.locator('input[name=password]').fill(password);
    await first.locator('button[type=submit]').click();
    await first.goto(base+'/desktop?video-only&transport=websocket');
    await fast(first,true);
    const hiddenBefore=await probeSurface(first,basePoint,true);
    const storedUrl=hiddenProbe.url;
    const firstGeneration=await newerAck(hiddenProbe,0,true);
    assert(storedUrl && Number.isInteger(firstGeneration));
    const leasePath='logs/runtime/display-journal.json';
    const startLease=JSON.parse(await fs.readFile(leasePath,'utf8'));
    assert.equal(startLease.phase,'applied');
    console.log('Initial foreground hidden video',JSON.stringify({generation:firstGeneration,...hiddenBefore}));

    // Prevent the hosted runner's always-visible first page from stealing the
    // lease while its replacement decodes. Keep the original socket, document,
    // cookie, cursor preference and ordinary browser media path intact.
    const startRoute='**/api/bridge/start';
    let pausedStarts=0;
    await first.route(startRoute,route=>{pausedStarts++;return route.abort('blockedbyclient');});
    const retiredSocket=hiddenProbe.sockets.get(storedUrl);
    second=await context.newPage();
    visibleProbe=observe(second);
    second.setDefaultTimeout(15000);
    await second.addInitScript(()=>sessionStorage.setItem('windows-remote-hide-host-cursor','false'));
    console.log('Paused only first viewer reconnect requests before starting its replacement');
    await second.goto(base+'/desktop?video-only&transport=websocket');
    const visibleGeneration=await newerAck(visibleProbe,firstGeneration,false);
    await fast(second,false);
    assert(visibleGeneration>firstGeneration,'opposite cursor mode did not rotate the lease generation');
    assert.equal(visibleProbe.acks.at(-1)?.hidden,false);
    assert.equal(await first.locator('#hide-host-cursor').getAttribute('aria-checked'),'true');
    const visible=await probeSurface(second,basePoint,false);
    assert(retiredSocket?.closed,'original fast socket survived after the visible viewer decoded frames');
    assert(retiredSocket.received>0,'original fast socket did not receive actual traffic before replacement');
    const retiredMessages=retiredSocket.received;
    const stale=await rejectRetired(second,storedUrl);
    assert.deepEqual(stale,{opened:false,messages:0,closed:true});
    assert.equal(retiredSocket.received,retiredMessages,'retired fast socket received media after closure');
    assert(hiddenProbe.acks.every(reply=>reply.hidden===true),'retired hidden page admitted a visible policy');
    let retiredFrames=0;
    for(let sample=0;sample<8;sample++) {
      const remaining=await findPointerInDecodedFrame(first,basePoint).catch(()=>null);
      if(remaining?.fixturePixels>=130) {
        retiredFrames++;
        assert(remaining.neutral===0 && remaining.colored>=2096,'retired hidden tab exposed the visible host cursor');
      }
      await sleep(130);
    }
    console.log('Foreground visible video and retired hidden generation',
      JSON.stringify({generation:visibleGeneration,visible,stale,retiredFrames,closedOriginalSocket:retiredSocket.closed,
        originalSocketMessages:retiredMessages,pausedStarts}));

    await second.close();
    await first.unroute(startRoute);
    const finalGeneration=await newerAck(hiddenProbe,visibleGeneration,true);
    await fast(first,true);
    assert(finalGeneration>visibleGeneration,'restored hidden tab did not obtain its own new generation');
    assert.equal(await first.locator('#hide-host-cursor').getAttribute('aria-checked'),'true');
    assert(hiddenProbe.acks.every(reply=>reply.hidden===true),'restored tab accepted a visible policy');
    const newPoint=await command(control,statePath,2,'fullscreen','text',surface);
    const hiddenAfter=await probeSurface(first,newPoint,true);
    const endLease=JSON.parse(await fs.readFile(leasePath,'utf8'));
    assert.equal(endLease.id,startLease.id,'foreground alternation replaced the native display lease');
    console.log('PASS same first tab resumed hidden video without changing its cursor setting',
      JSON.stringify({generation:finalGeneration,sameLease:true,...hiddenAfter}));
  } catch (error) {
    if(surfaceErrors)console.error(surfaceErrors.replaceAll(directory,'[fixture directory]'));
    for(const [label,page,probe] of [['first',first,hiddenProbe],['second',second,visibleProbe]]) {
      if(!page || page.isClosed())continue;
      const observed=await page.evaluate(()=>{
        const current=window.bridgeDiagnostics?.();
        return {visible:document.visibilityState,mode:current?.mode,frames:current?.frames,
          cursorHidden:current?.state.host_cursor_hidden,retries:current?.failures};
      }).catch(()=>null);
      console.error(label+' browser evidence',JSON.stringify({observed,acks:probe.acks.slice(-8),errors:probe.errors.slice(-8)}));
    }
    throw error;
  } finally {
    if(browser)await Promise.race([browser.close(),sleep(5000)]);
    if(gateway?.exitCode===null) {
      const done=new Promise(resolve=>gateway.once('exit',resolve));
      gateway.stdin.end();
      await Promise.race([done,sleep(18000)]);
      if(gateway.exitCode===null)gateway.kill();
    }
    surface.kill();
    await fs.rm(directory,{recursive:true,force:true});
  }
})().catch(error=>{
  console.error(error.name+': '+String(error.message).replaceAll(password,'[redacted]'));
  process.exitCode=1;
});
