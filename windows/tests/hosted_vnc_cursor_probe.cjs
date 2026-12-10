const assert = require('node:assert/strict');
const {chromium} = require('playwright');

const base = process.env.RD_PROBE_URL;
const marker = [43, 104, 185];
const sample = async (page, point, duration) => page.evaluate(async ({point,duration,marker}) => {
  const started = performance.now();
  let frames = 0, dirty = 0, flat = 0, center, canvasSize;
  do {
    const canvas = document.querySelector('#screen canvas');
    if (canvas?.width > point.x + 24 && canvas.height > point.y + 24) {
      const pixels = canvas.getContext('2d').getImageData(point.x - 24, point.y - 24, 48, 48).data;
      const offset = (24 * 48 + 24) * 4;
      center = [...pixels.slice(offset, offset + 3)];
      canvasSize = [canvas.width, canvas.height];
      const outliers = pixels.reduce((count, value, index) =>
        index % 4 !== 3 && Math.abs(value - marker[index % 4]) > 40 ? count + 1 : count, 0);
      if (outliers < 1000) {
        frames++;
        if (outliers > 8) dirty++;
        else flat++;
      }
    }
    await new Promise(resolve => requestAnimationFrame(resolve));
  } while (performance.now() - started < duration);
  return {frames, dirty, flat, center, canvasSize};
}, {point,duration,marker});

(async () => {
  const browser = await chromium.launch({headless: true, channel: 'chrome', timeout: 20000});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(12000);
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    const command = async (mode, shape) => {
      const response = await page.request.post(base + '/__probe/surface', {data: {mode, shape}});
      assert(response.ok(), `interactive fixture returned ${response.status()}`);
      return response.json();
    };
    const firstPoint = await command('fullscreen','arrow');
    await page.goto(base);
    await page.locator('input[name=password]').fill(process.env.RD_PROBE_PASSWORD);
    await page.locator('button[type=submit]').click();
    const status = page.locator('#status[data-state=connected]');
    await status.waitFor();
    const initial = await sample(page, firstPoint, 3000);
    console.log('Fixture and initial captured region', JSON.stringify({firstPoint, initial}));
    assert(initial.frames > 0, 'no actual Windows fixture pixels');
    const overlay = page.locator('.recovery-host-cursor');
    await overlay.waitFor({state:'visible'});
    const cursorButton = page.locator('#cursor-settings');
    await cursorButton.click();
    await page.locator('#hide-host-cursor').click();
    await overlay.waitFor({state:'hidden'});
    const outcomes = [];
    for (const [mode, shape] of [
      ['fullscreen','cross'], ['windowed','text'], ['windowed','resize'],
      ['fullscreen','busy'], ['windowed','arrow'],
    ]) {
      const point = await command(mode, shape);
      const result = await sample(page, point, 500);
      assert(result.frames > 5, `missing Windows pixels in ${mode}/${shape}`);
      assert.equal(await overlay.isVisible(), false);
      outcomes.push({mode,shape,...result});
    }
    await page.reload();
    await status.waitFor();
    assert.equal(await cursorButton.getAttribute('data-cursor-mode'), 'host');
    assert.equal(await overlay.isVisible(), false);
    console.log('Real Windows cursor sample results', JSON.stringify(outcomes));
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
    console.log('Windows locked desktop produced a new image through the recovery viewer.');
    assert.deepEqual(errors, []);
    assert(outcomes.every(outcome => outcome.dirty === 0), 'UltraVNC composited cursor-correlated pixels into the framebuffer.');
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(String(error.stack ?? error).replaceAll(process.env.RD_PROBE_PASSWORD, '[redacted]'));
  process.exitCode = 1;
});
