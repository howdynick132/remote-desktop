const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');
const {chromium} = require('playwright');

const hidden = process.argv[2] === 'hidden';
const integration = process.env.PREVNC_PROBE_INTEGRATION === '1';
assert(hidden || process.argv[2] === 'visible');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const password = crypto.randomBytes(18).toString('hex');

function serverUrl(process) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('WGC fixture startup timed out')), 50000);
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

async function command(control, state, sequence, mode, shape) {
  const pending = control + '.pending';
  await fs.writeFile(pending, [sequence,mode,shape].join(','), 'ascii');
  for (let attempt=0; ; attempt++) {
    try { await fs.rename(pending, control); break; }
    catch (error) {
      if (attempt >= 8 || !['EPERM','EACCES','EBUSY'].includes(error.code)) throw error;
      await sleep(25);
    }
  }
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    try {
      const point = JSON.parse(await fs.readFile(state, 'ascii'));
      if (point.sequence === sequence) {
        assert.equal(point.fixtureSession, point.consoleSession, 'capture fixture is outside the active desktop');
        assert.equal(point.nativePointerVisible, true, 'Windows system pointer control failed ' + JSON.stringify({
          flags:point.pointerFlags, actual:point.pointerCoords, expected:point.expectedCoords,
          mouseMoveAccepted:point.acceptedMove, showCalls:point.showCalls,
        }));
        return point;
      }
    } catch (error) {
      if (error.code !== 'ENOENT' && !(error instanceof SyntaxError)) throw error;
    }
    await sleep(75);
  }
  throw new Error('Desktop fixture did not accept ' + mode + '/' + shape);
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
    const frame = context.getImageData(0, 0, width, height).data;
    const green = (r,g,b) => g > 130 && r < 107 && b < 150 && g > r + 55 && g > b + 40;
    let left = width, right = 0, top = height, bottom = 0;
    for (let y=0; y<height; y+=5) {
      for (let x=0; x<width; x+=5) {
        const i = 4 * (width * y + x);
        if (green(frame[i],frame[i+1],frame[i+2])) {
          left = Math.min(left,x); right = Math.max(right,x); top = Math.min(top,y); bottom = Math.max(bottom,y);
        }
      }
    }
    if (right-left < 170 || bottom-top < 110) return null;
    const px = Math.round(left + (state.x - state.left) / state.width * (right-left));
    const py = Math.round(top + (state.y - state.top) / state.height * (bottom-top));
    const sample = context.getImageData(px-23,py-23,46,46).data;
    let colored = 0, neutral = 0;
    for (let i=0; i<sample.length; i+=4) {
      if (green(sample[i],sample[i+1],sample[i+2])) colored++;
      if (Math.max(sample[i],sample[i+1],sample[i+2]) - Math.min(sample[i],sample[i+1],sample[i+2]) < 30) neutral++;
    }
    const drawnX = Math.round(left + 388 / state.width * (right-left));
    const drawnY = Math.round(top + 155 / state.height * (bottom-top));
    const appCursor = context.getImageData(drawnX-12,drawnY-12,24,24).data;
    let magenta = 0;
    for (let i=0; i<appCursor.length; i+=4)
      if (appCursor[i] > 139 && appCursor[i+1] < 100 && appCursor[i+2] > 127) magenta++;
    return {width,height,colored,neutral,px,py,magenta,bounds:[left,top,right,bottom]};
  }, point);
}

(async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'rd-wgc-fixture-'));
  const control = path.join(directory, 'pending-command');
  const state = path.join(directory, 'surface-state.json');
  const surface = spawn('powershell.exe',[
    '-NoProfile','-STA','-ExecutionPolicy','Bypass','-File',path.join(__dirname,'hosted_wgc_cursor_surface.ps1'),
    '-ControlPath',control,'-StatePath',state,
  ],{stdio:'ignore',windowsHide:true});
  let gateway, browser;
  try {
    const commands = [['fullscreen','cross'],['windowed','text'],['windowed','resize'],['fullscreen','busy'],['windowed','arrow'],['windowed','app-drawn']];
    const first = await command(control,state,1,...commands[0]);
    gateway = spawn(process.env.PREVNC_PROBE_PYTHON,[path.join(__dirname,'hosted_wgc_gateway.py')],{
      env:{...process.env,PREVNC_PROBE_PASSWORD:password},stdio:['pipe','pipe','ignore'],
    });
    const url = await serverUrl(gateway);
    browser = await chromium.launch({
      channel:'chrome',headless:true,timeout:25000,
      args:['--autoplay-policy=no-user-gesture-required'],
    });
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    if (integration && hidden) {
      await page.addInitScript(() => {
        const key = 'windows-remote-hide-host-cursor';
        if (sessionStorage.getItem(key) === null) sessionStorage.setItem(key,'true');
      });
    }
    await page.goto(url);
    await page.locator('input[name=password]').fill(password);
    await page.locator('button[type=submit]').click();
    await page.waitForURL('**/desktop');
    await page.goto(url+'/desktop?video-only&transport=websocket');
    await page.waitForFunction(()=>window.bridgeDiagnostics?.().frames>=3,{}, {timeout:90000});
    if (integration) {
      await page.waitForFunction(wanted=>{
        const diagnostics = window.bridgeDiagnostics?.();
        return diagnostics?.mode === 'fast' && (diagnostics.state.host_cursor_hidden === true) === wanted;
      }, hidden);
    }
    let positiveSamples = 0;
    for (let index=0; index<commands.length; index++) {
      const [mode,shape] = commands[index];
      const previousFrames = await page.evaluate(()=>window.bridgeDiagnostics().frames);
      const point = index ? await command(control,state,index+1,mode,shape) : first;
      if (index) await page.waitForFunction(count=>window.bridgeDiagnostics().frames>count, previousFrames, {timeout:6000});
      assert(point.native[1] > point.native[0] + 75, 'test window did not provide a green capture target');
      const samples = [];
      for (let sample=0; sample<9; sample++) {
        const pixels = await findPointerInDecodedFrame(page,point);
        if (pixels && pixels.colored > 1700) samples.push(pixels);
        await sleep(125);
      }
      assert(samples.length >= 4, 'browser did not decode the Windows fixture during '+mode+'/'+shape);
      const peak = Math.max(...samples.map(pixels=>pixels.neutral));
      if (peak >= 8) positiveSamples++;
      if (hidden) assert(peak < 8, 'system cursor pixels in hidden WGC capture '+mode+'/'+shape);
      const peakMagentaPixels = Math.max(...samples.map(pixels=>pixels.magenta));
      console.log(JSON.stringify({
        mode,shape,frames:samples.length,peakNeutralPixels:peak,peakMagentaPixels,
        sceneBounds:samples[samples.length-1].bounds,
        frame:[samples[0].width,samples[0].height],nativePointerFlags:point.pointerFlags,
      }));
      if (shape === 'app-drawn') assert(peakMagentaPixels > 8,'application-drawn content should remain part of the image');
    }
    if (!hidden) assert(positiveSamples >= 2, 'visible stock WGC control did not positively detect multiple system cursor shapes');
    if (integration && hidden) {
      const journal = async () => JSON.parse(await fs.readFile('logs/runtime/display-journal.json','utf8'));
      const start = await journal();
      assert.equal(start.phase,'applied');
      const settings = page.locator('#cursor-settings');
      const option = page.locator('#hide-host-cursor');
      if (!(await option.isVisible())) await settings.click();
      await option.click();
      await page.waitForFunction(()=>{
        const view = window.bridgeDiagnostics?.();
        return view?.mode === 'fast' && view.state.host_cursor_hidden === false && view.frames > 3;
      });
      const visible = await journal();
      assert.equal(visible.id,start.id,'visible policy switch replaced the display lease');
      if (!(await option.isVisible())) await settings.click();
      await option.click();
      await page.waitForFunction(()=>{
        const view = window.bridgeDiagnostics?.();
        return view?.mode === 'fast' && view.state.host_cursor_hidden === true && view.frames > 3;
      });
      const restored = await journal();
      assert.equal(restored.id,start.id,'hidden policy switch replaced the display lease');
      assert.equal(restored.phase,'applied');
      await page.reload();
      await page.waitForFunction(()=>{
        const view = window.bridgeDiagnostics?.();
        return view?.mode === 'fast' && view.state.host_cursor_hidden === true && view.frames > 3;
      });
      assert.equal((await journal()).id,start.id,'reload replaced the display lease');
      console.log('PASS real Windows gateway mode switches and reload retained the active display lease.');
    }
    const {frames,stats} = await page.evaluate(()=>window.bridgeDiagnostics());
    assert(frames > (integration && hidden ? 3 : 20));
    console.log(JSON.stringify({nativePatchedMode:hidden?'hidden':'visible',frames,codec:stats.videoCodec,pipeline:stats.videoPipeline}));
  } finally {
    if (browser) await Promise.race([browser.close(),sleep(5000)]);
    if (gateway?.exitCode === null) {
      const ended = new Promise(resolve=>gateway.once('exit',resolve));
      gateway.stdin.end();
      await Promise.race([ended,sleep(20000)]);
      if (gateway.exitCode === null) gateway.kill();
    }
    surface.kill();
    await fs.rm(directory,{recursive:true,force:true});
  }
})().catch(error=>{console.error(error.name+': '+String(error.message).replaceAll(password,'[redacted]'));process.exitCode=1;});
