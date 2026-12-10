// Run with Playwright on NODE_PATH. Uses only a synthetic RFB server.
const { chromium } = require('playwright');
const { spawn } = require('node:child_process');
const path = require('node:path');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const {checkCursorToggle}=require('./cursor_toggle_checks.cjs');
const root = path.resolve(__dirname, '..');
const python = process.env.PREVNC_TEST_PYTHON || path.join(root, '.venv', 'Scripts', 'python.exe');
const output = process.env.PREVNC_TEST_OUTPUT;
if (!output) throw new Error('Set PREVNC_TEST_OUTPUT to a screenshot directory outside the project.');
fs.mkdirSync(output, { recursive: true });
const fixture = spawn(python, [path.join(__dirname, 'browser_fixture.py'), '--cursor-shapes'], { cwd: root });
fixture.stderr.on('data', data => process.stderr.write(data));

(async () => {
  let browser;
  try {
    const base = await new Promise((resolve, reject) => {
      let buffer = '';
      const timeout = setTimeout(() => reject(new Error('Fixture startup timed out')), 15000);
      fixture.once('exit', code => { clearTimeout(timeout); reject(new Error(`Fixture exited ${code}`)); });
      fixture.stdout.on('data', data => {
        buffer += data;
        const match = buffer.match(/http:\/\/127\.0\.0\.1:\d+/);
        if (match) { clearTimeout(timeout); resolve(match[0]); }
      });
    });
    console.log('Fixture URL:', base + '/desktop');
    browser = await chromium.launch({ headless: true, channel: process.env.PREVNC_BROWSER_CHANNEL || 'chrome' });
    const page = await browser.newPage({ viewport: { width: 1366, height: 768 } });
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    page.on('console', msg => { if (msg.type() === 'error' || msg.type() === 'warning') errors.push(msg.text()); });
    await page.goto(base + '/');
    await page.locator('input[name="password"]').fill('fixture8');
    await page.locator('button[type="submit"]').click();
    await page.waitForURL('**/desktop');
    await page.locator('#status[data-state="connected"]').waitFor();
    assert.equal(await page.title(), 'Remote Desktop');
    assert(await page.locator('header').innerText());
    await page.waitForFunction(() => {
      const canvas = document.querySelector('#screen canvas');
      if (canvas?.width !== 5120) return false;
      const probe = document.createElement('canvas');
      probe.width = probe.height = 1;
      const ctx = probe.getContext('2d', { willReadFrequently: true });
      ctx.drawImage(canvas, 0, 0, 1, 1, 0, 0, 1, 1);
      return ctx.getImageData(0, 0, 1, 1).data[0] === 255;
    });

    async function fits(name) {
      // Connected means handshake finished, not that the first frame has
      // arrived. Require rendered pixels after reconnect before screenshots.
      await page.waitForFunction(() => {
        const canvas = document.querySelector('#screen canvas');
        if (canvas?.width !== 5120) return false;
        const p = document.createElement('canvas');
        p.width = p.height = 1;
        const ctx = p.getContext('2d', { willReadFrequently: true });
        ctx.drawImage(canvas, 0, 0, 1, 1, 0, 0, 1, 1);
        return ctx.getImageData(0, 0, 1, 1).data[0] === 255;
      });
      await page.waitForFunction(() => {
        const c = document.querySelector('#screen canvas').getBoundingClientRect();
        const s = document.querySelector('#screen').getBoundingClientRect();
        const scale = Math.min(s.width / 5120, s.height / 1440);
        return Math.abs(c.width - 5120 * scale) < 1 && Math.abs(c.height - 1440 * scale) < 1;
      });
      // ResizeObserver/noVNC scaling is asynchronous. Allow its debounced
      // layout to settle and recheck after the screenshot, too.
      await page.evaluate(() => new Promise(resolve => {
        let frames = 0;
        function frame() { if (++frames >= 30) resolve(); else requestAnimationFrame(frame); }
        requestAnimationFrame(frame);
      }));
      const boxes = await page.evaluate(() => {
        const c = document.querySelector('#screen canvas').getBoundingClientRect();
        const s = document.querySelector('#screen').getBoundingClientRect();
        return { canvas: { x: c.x, y: c.y, width: c.width, height: c.height },
          screen: { x: s.x, y: s.y, width: s.width, height: s.height },
          viewport: { width: innerWidth, height: innerHeight }, scroll: document.documentElement.scrollHeight };
      });
      assert(boxes.canvas.x >= boxes.screen.x - 1);
      assert(boxes.canvas.y >= boxes.screen.y - 1);
      assert(boxes.canvas.x + boxes.canvas.width <= boxes.screen.x + boxes.screen.width + 1);
      assert(boxes.canvas.y + boxes.canvas.height <= boxes.screen.y + boxes.screen.height + 1);
      assert(Math.abs(boxes.canvas.width / boxes.canvas.height - 5120 / 1440) < 0.01, 'aspect ratio changed');
      assert(boxes.screen.y + boxes.screen.height <= boxes.viewport.height + 1);
      assert(Math.abs(boxes.screen.y + boxes.screen.height - boxes.viewport.height) < 1, 'screen must fill remaining viewport');
      assert(boxes.scroll <= boxes.viewport.height + 1, 'page overflow');
      await page.screenshot({ path: path.join(output, name + '.png') });
      const after = await page.locator('#screen canvas').boundingBox();
      assert(Math.abs(after.width - boxes.canvas.width) < 1 && Math.abs(after.height - boxes.canvas.height) < 1,
        'canvas changed size during screenshot');
      console.log(name, JSON.stringify(boxes));
    }
    await fits('desktop-fit');
    const hostCursor = page.locator('.recovery-host-cursor');
    const cursorButton = page.locator('#cursor-settings');
    const hideHost = page.locator('#hide-host-cursor');
    await hostCursor.waitFor({state: 'visible'});
    const firstShape = await hostCursor.getAttribute('src');
    await cursorButton.click();
    await hideHost.click();
    await hostCursor.waitFor({state: 'hidden'});
    assert((await page.request.post(base + '/__fixture/cursor')).ok());
    await page.reload();
    await page.locator('#status[data-state="connected"]').waitFor();
    assert.equal(await cursorButton.getAttribute('data-cursor-mode'), 'host');
    await hostCursor.waitFor({state: 'attached'});
    assert.equal(await hostCursor.isVisible(), false, 'new connection painted a host cursor');
    assert((await page.request.post(base + '/__fixture/cursor')).ok());
    await cursorButton.click();
    await hideHost.click();
    await hostCursor.waitFor({state: 'visible'});
    assert.notEqual(await hostCursor.getAttribute('src'), firstShape, 'latest host shape was not restored');
    assert((await (await page.request.get(base + '/__fixture/state')).json()).cursor_negotiations >= 2);
    await page.keyboard.press('Escape');
    console.log('PASS recovery cursor: RichCursor and PointerPos negotiated, shape hidden across updates and reload, latest shape restored');
    await checkCursorToggle(page,{screenshot:path.join(output,'cursor-toggle-on.png'),async whileHostHidden(){
      let fastStarts=0;
      const state='**/api/bridge/state', start='**/api/bridge/start';
      await page.route(start,route=>{fastStarts++;return route.fulfill({status:503,body:'Fixture has no fast engine'});});
      await page.route(state,route=>route.fulfill({json:{enabled:true,host_ready:true,phase:'ready',available:true,unlocked:true}}));
      try{
        await page.waitForFunction(()=>window.bridgeDiagnostics?.().state.host_ready && window.bridgeDiagnostics().rfbConnected);
        assert.equal(fastStarts,0,'Host-hidden mode selected unverified accelerated capture');
      }finally{
        await page.unroute(state);await page.unroute(start);
        await page.waitForFunction(()=>window.bridgeDiagnostics?.().state.enabled===false);
      }
    }});
    await page.locator('#status[data-state="connected"]').waitFor();
    await page.locator('#cad').click();
    await page.waitForFunction(async base => (await (await fetch(base + '/__fixture/state')).json()).inputs >= 6, base);
    await page.locator('#reconnect').click();
    await page.locator('#status[data-state="connected"]').waitFor();
    assert((await (await page.request.get(base + '/__fixture/state')).json()).connections >= 2);
    // Stub only Keyboard Lock permission, not Fullscreen or the actual noVNC
    // renderer. A physical hold-Escape escape hatch needs manual browser QA.
    await page.evaluate(() => {
      window.lockArguments = null;
      Object.defineProperty(navigator, 'keyboard', { configurable: true, value: {
        lock: async keys => { window.lockArguments = keys; }, unlock: () => {}
      } });
    });
    await page.locator('#fullscreen').click();
    await page.waitForFunction(() => document.fullscreenElement !== null);
    await page.locator('header').waitFor({ state: 'hidden' });
    await page.waitForFunction(() => document.querySelector('#fullscreen-hint').textContent.includes('Hold Escape'));
    assert.deepEqual(await page.evaluate(() => window.lockArguments), ['Escape']);
    await fits('fullscreen-fit');
    await page.evaluate(() => document.exitFullscreen());
    await page.locator('header').waitFor({ state: 'visible' });
    // Denied Keyboard Lock must still leave ordinary fullscreen functional.
    await page.evaluate(() => { navigator.keyboard.lock = async () => { throw new Error('denied'); }; });
    await page.locator('#fullscreen').click();
    await page.waitForFunction(() => !document.querySelector('#fullscreen-hint').hidden &&
      document.querySelector('#fullscreen-hint').textContent.startsWith('Press Escape'));
    await page.evaluate(() => document.exitFullscreen());
    await page.setViewportSize({ width: 390, height: 844 });
    await fits('mobile-fit');
    await page.locator('#cursor-settings').click();
    const menu=await page.locator('#cursor-settings-panel').boundingBox();
    assert(menu.x>=0&&menu.x+menu.width<=390,'mobile cursor popover is clipped');
    await page.screenshot({path:path.join(output,'cursor-menu-mobile.png')});
    await page.keyboard.press('Escape');
    await page.setViewportSize({ width: 844, height: 390 });
    await fits('landscape-fit');
    // The supervisor revision is intentionally non-secret. A push must reload
    // the actual viewer at the same URL without sending it back to login.
    let revision='fixture-before-update';
    await page.route('**/api/bridge/state',async route=>{
      const response=await route.fetch();
      await route.fulfill({response,headers:{...response.headers(),'x-bridge-revision':revision}});
    });
    await page.waitForFunction(()=>window.bridgeDiagnostics?.().revision==='fixture-before-update');
    const originalUrl=page.url();
    const navigation=page.waitForEvent('framenavigated',{predicate:frame=>frame===page.mainFrame()});
    revision='fixture-after-update';
    await navigation;
    await page.waitForFunction(()=>window.bridgeDiagnostics?.().revision==='fixture-after-update');
    await page.locator('#status[data-state="connected"]').waitFor();
    assert.equal(page.url(),originalUrl,'Update changed viewer URL or lost login');
    await fits('viewer-after-update');
    console.log('PASS viewer live update: revision change reloads and reconnects at the same URL without login');
    assert.deepEqual(errors, [], 'browser errors/warnings');
    console.log('PASS: real noVNC synthetic framebuffer, reconnect, CAD, fit, fullscreen, keyboard-lock paths; no console errors.');
  } finally {
    if (browser) await browser.close();
    fixture.kill();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
