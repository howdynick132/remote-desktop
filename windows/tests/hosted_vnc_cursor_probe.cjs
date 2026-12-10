const assert = require('node:assert/strict');
const {chromium} = require('playwright');

const base = process.env.RD_PROBE_URL;
const marker = [43, 104, 185];
const sample = async (page, point, duration, color = marker) => page.evaluate(async ({point,duration,marker}) => {
  const started = performance.now();
  let frames = 0, dirty = 0, flat = 0, center, canvasSize, minOutliers = Infinity;
  window.rdProbeSampling = true;
  do {
    const canvas = [...document.querySelectorAll('#screen canvas')]
      .find(candidate => getComputedStyle(candidate).visibility === 'visible');
    if (canvas?.width > point.x + 24 && canvas.height > point.y + 24) {
      const pixels = canvas.getContext('2d').getImageData(point.x - 24, point.y - 24, 48, 48).data;
      const offset = (24 * 48 + 24) * 4;
      center = [...pixels.slice(offset, offset + 3)];
      canvasSize = [canvas.width, canvas.height];
      const outliers = pixels.reduce((count, value, index) =>
        index % 4 !== 3 && Math.abs(value - marker[index % 4]) > 40 ? count + 1 : count, 0);
      minOutliers = Math.min(minOutliers, outliers);
      if (outliers < 1000) {
        frames++;
        if (outliers > 8) dirty++;
        else flat++;
      }
    }
    await new Promise(resolve => requestAnimationFrame(resolve));
  } while (performance.now() - started < duration);
  window.rdProbeSampling = false;
  return {frames, dirty, flat, center, canvasSize, minOutliers};
}, {point,duration,marker:color});

(async () => {
  const browser = await chromium.launch({headless: true, channel: 'chrome', timeout: 20000});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(12000);
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    const alternateApp = Boolean(process.env.RD_PROBE_SECOND_APP);
    if (alternateApp) {
      await page.addInitScript(() => {
        window.rdProbeHiddenConnections = 0;
        window.WebSocket = new Proxy(window.WebSocket, {
          construct(native, arguments_) {
            const socket = Reflect.construct(native, arguments_);
            const url = new URL(socket.url);
            if (url.pathname === '/websockify' && url.searchParams.get('cursor') === 'hidden') {
              window.rdProbeHiddenSocket = socket;
              window.rdProbeHiddenConnections++;
            }
            return socket;
          },
        });
      });
    }
    const command = async (mode, shape) => {
      const response = await page.request.post(base + '/__probe/surface', {data: {mode, shape}});
      assert(response.ok(), `interactive fixture returned ${response.status()}`);
      return response.json();
    };
    async function verifyMarker(stage, minimum = 1) {
      const count = await page.waitForFunction(async ({base,stage,minimum}) => {
        const response = await fetch(`${base}/__probe/marker?stage=${stage}`);
        if (!response.ok) return false;
        const data = await response.json();
        return data.confirmed && data.count >= minimum && data.count;
      }, {base,stage,minimum}, {timeout:20000, polling:500});
      return count.jsonValue();
    }
    async function waitForMarkerPixels(point) {
      await page.waitForFunction(({point,marker}) => {
        const canvas = [...document.querySelectorAll('#screen canvas')]
          .find(candidate => getComputedStyle(candidate).visibility === 'visible');
        if (!(canvas?.width > point.x && canvas.height > point.y)) return false;
        const pixel = canvas.getContext('2d').getImageData(point.x, point.y, 1, 1).data;
        return marker.every((value, index) => Math.abs(pixel[index] - value) < 40);
      }, {point,marker}, {timeout:12000});
    }
    const firstPoint = await command('fullscreen','arrow');
    await page.addInitScript(() => {
      const key = 'windows-remote-hide-host-cursor';
      if (location.pathname === '/desktop' && sessionStorage.getItem(key) === null) {
        sessionStorage.setItem(key, 'true');
      }
    });
    await page.goto(base);
    await page.locator('input[name=password]').fill(process.env.RD_PROBE_PASSWORD);
    await page.locator('button[type=submit]').click();
    await page.waitForURL('**/desktop');
    const status = page.locator('#status[data-state=connected]');
    const initial = await sample(page, firstPoint, 8000);
    console.log('Fixture and cold-hidden capture', JSON.stringify({firstPoint, initial}));
    await status.waitFor();
    assert(initial.frames > 0, 'no actual Windows fixture pixels');
    const overlay = page.locator('.recovery-host-cursor');
    const cursorButton = page.locator('#cursor-settings');
    const hideHost = page.locator('#hide-host-cursor');
    async function toggleHost() {
      if ((await cursorButton.getAttribute('aria-expanded')) !== 'true') await cursorButton.click();
      await hideHost.click();
    }
    assert.equal(await cursorButton.getAttribute('data-cursor-mode'), 'host');
    await overlay.waitFor({state:'hidden'});
    await verifyMarker('unlocked');
    const outcomes = [];
    let sequence = firstPoint.sequence;
    let lastPoint = firstPoint;
    for (const [mode, shape] of [
      ['fullscreen','cross'], ['windowed','text'], ['windowed','resize'],
      ['fullscreen','busy'], ['windowed','arrow'],
    ]) {
      const expected = {x: 300 + ++sequence % 10 * 4, y: 200};
      const samples = sample(page, expected, 900);
      await page.waitForFunction(() => window.rdProbeSampling === true);
      const point = await command(mode, shape);
      assert.deepEqual([point.x, point.y], [expected.x, expected.y]);
      lastPoint = point;
      const result = await samples;
      assert(result.frames > 5, `missing Windows pixels in ${mode}/${shape}`);
      assert.equal(await overlay.isVisible(), false);
      outcomes.push({mode,shape,...result});
    }
    if (alternateApp) {
      const changeSecond = async action => {
        const response = await page.request.post(base + '/__probe/second', {data: {action}});
        assert(response.ok(), `second app returned ${response.status()}`);
        return response.json();
      };
      const primary = await command('fullscreen','cross');
      const beforeSwitch = await sample(page, primary, 500);
      assert(beforeSwitch.frames > 5 && beforeSwitch.dirty === 0);
      const green = [31,153,88];
      const secondSamples = sample(page, {x:320,y:200}, 2200, green);
      await page.waitForFunction(() => window.rdProbeSampling === true);
      const second = await changeSecond('start');
      assert.notEqual(second.pid, primary.fixturePid, 'both windows belong to the same process');
      assert.deepEqual(second.native, green, 'second process is not visible on the actual desktop');
      const onSecond = await secondSamples;
      assert(onSecond.frames > 5 && onSecond.dirty === 0, 'second app cursor pixels were visible or marker was missing');
      assert.equal(await overlay.isVisible(), false);
      assert.equal((await changeSecond('stop')).stopped, true);
      const returnPoint = await command('fullscreen','arrow');
      const returned = await sample(page, returnPoint, 650);
      assert(returned.frames > 5 && returned.dirty === 0, 'first app did not return cursor-free');
      console.log('Distinct process app switch results', JSON.stringify({
        first: 'PowerShell WinForms fullscreen',
        second: 'HostedCursorSecondApp.exe windowed',
        beforeSwitch, onSecond, returned,
      }));

      const oldMarkerCount = await verifyMarker('unlocked');
      const oldConnectionCount = await page.evaluate(() => {
        if (window.rdProbeHiddenSocket?.readyState !== WebSocket.OPEN) {
          throw new Error('Expected an open native hidden WebSocket');
        }
        window.rdProbeHiddenSocket.close(4001, 'isolated browser socket test');
        return window.rdProbeHiddenConnections;
      });
      await page.waitForFunction(count => window.rdProbeHiddenConnections > count, oldConnectionCount);
      await status.waitFor();
      await verifyMarker('unlocked', oldMarkerCount + 1);
      await waitForMarkerPixels(returnPoint);
      assert.equal(await cursorButton.getAttribute('data-cursor-mode'), 'host');
      assert.equal(await overlay.isVisible(), false);
      const afterDisconnect = await sample(page, returnPoint, 650);
      assert(afterDisconnect.frames > 5 && afterDisconnect.dirty === 0, 'reconnected image was missing or contained cursor pixels');
      console.log('Simulated socket disconnect passed', JSON.stringify(afterDisconnect));
      lastPoint = returnPoint;
    }
    console.log('Real Windows cursor sample results', JSON.stringify(outcomes));
    const beforeReselect = await verifyMarker('unlocked');
    await toggleHost();
    await overlay.waitFor({state:'visible'});
    await toggleHost();
    await overlay.waitFor({state:'hidden'});
    await verifyMarker('unlocked', beforeReselect + 1);
    await waitForMarkerPixels(lastPoint);
    await page.reload();
    await status.waitFor();
    assert.equal(await cursorButton.getAttribute('data-cursor-mode'), 'host');
    assert.equal(await overlay.isVisible(), false);
    const locked = await command('lock','arrow');
    assert.equal(locked.locked, true, 'runner has no lockable interactive desktop');
    await page.waitForFunction(() => {
      const canvas = document.querySelector('#screen canvas');
      if (!canvas || canvas.width <= 300 || canvas.height <= 200) return false;
      const pixels = canvas.getContext('2d').getImageData(300, 200, 1, 1).data;
      return Math.abs(pixels[0]-43) + Math.abs(pixels[1]-104) + Math.abs(pixels[2]-185) > 75;
    });
    await status.waitFor();
    assert.equal(await cursorButton.getAttribute('data-cursor-mode'), 'host');
    assert.equal(await overlay.isVisible(), false);
    await verifyMarker('locked');
    console.log('Windows locked desktop produced a new image through the recovery viewer.');
    assert.deepEqual(errors, []);
    assert.equal(initial.dirty, 0, 'UltraVNC composited cursor-correlated pixels during a cold hidden connection.');
    assert(outcomes.every(outcome => outcome.dirty === 0), 'UltraVNC composited cursor-correlated pixels into the framebuffer.');
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(String(error.stack ?? error).replaceAll(process.env.RD_PROBE_PASSWORD, '[redacted]'));
  process.exitCode = 1;
});
