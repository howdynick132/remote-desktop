const assert = require('node:assert/strict');
const {chromium} = require('playwright');

const base = process.env.RD_PROBE_URL;
const test = process.env.RD_PROBE_SECURE_TEST;
const marker = [43, 104, 185];

(async () => {
  const browser = await chromium.launch({headless: true, channel: 'chrome', timeout: 20000});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(String(error)));
    await page.addInitScript(() => {
      if (location.pathname === '/desktop') sessionStorage.setItem('windows-remote-hide-host-cursor','true');
    });
    async function surface(mode) {
      const response = await page.request.post(base + '/__probe/surface', {data:{mode}});
      assert(response.ok(), `native fixture returned ${response.status()}`);
      return response.json();
    }
    async function state() {
      const response = await page.request.get(base + '/__probe/os', {timeout:5000});
      assert(response.ok(), `host state request returned ${response.status()}`);
      return response.json();
    }
    async function waitState(predicate, limit = 13000) {
      const deadline = Date.now() + limit;
      do {
        const snapshot = await state();
        if (predicate(snapshot)) return snapshot;
        await page.waitForTimeout(400);
      } while (Date.now() < deadline);
      return null;
    }
    async function image(markerExpected) {
      await page.waitForFunction(({point,marker,markerExpected}) => {
        const canvas = [...document.querySelectorAll('#screen canvas')]
          .find(candidate => getComputedStyle(candidate).visibility === 'visible');
        if (!(canvas?.width > point.x + 30 && canvas.height > point.y + 30)) return false;
        const pixels = canvas.getContext('2d').getImageData(point.x - 20, point.y - 20, 40, 40).data;
        let markerPixels = 0, litPixels = 0;
        for (let i = 0; i < pixels.length; i += 4) {
          if (Math.max(pixels[i],pixels[i+1],pixels[i+2]) > 16) litPixels++;
          if (marker.every((value, k) => Math.abs(pixels[i+k] - value) < 25)) markerPixels++;
        }
        return markerExpected ? markerPixels > 1590 : markerPixels < 100 && litPixels > 120;
      }, {point,marker,markerExpected}, {timeout:18000});
    }
    const point = await surface('fullscreen');
    assert.deepEqual(point.native,marker);
    await page.goto(base);
    await page.locator('input[name=password]').fill(process.env.RD_PROBE_PASSWORD);
    await page.locator('button[type=submit]').click();
    await page.waitForURL('**/desktop');
    const connected = page.locator('#status[data-state=connected]');
    const overlay = page.locator('.recovery-host-cursor');
    const canvas = page.locator('#screen canvas:visible');
    await connected.waitFor();
    assert.equal(await page.title(),'Remote Desktop');
    await image(true);
    const initial = await state();
    assert(initial.markers.unlocked > 0);
    assert.equal(await overlay.isVisible(),false);
    console.log('Released 0.5.34 cold hidden image and authenticated console marker passed.');
    if (test === 'uac') {
      assert((await page.request.post(base + '/__probe/uac')).ok());
      const consent = await waitState(value => value.console === 'unlocked' && value.consent.prompt, 16000);
      if (!consent) {
        const observed = await state();
        throw new Error(`Genuine UAC consent did not appear while the console was unlocked: ${JSON.stringify(observed.consent)}`);
      }
      assert.equal(consent.consent.elevated,false,'fixture did not invoke consent from a limited process');
      console.log('Windows consent.exe active in the unlocked console, with secure-desktop UAC policy enabled.');
      await connected.waitFor();
      await image(false);
      assert.equal(await overlay.isVisible(),false);
      console.log('Chrome rendered a changed UAC desktop image with host cursor mode still hidden.');
      await canvas.focus();
      await page.keyboard.press('Escape');
      assert(await waitState(value => value.console === 'unlocked' && !value.consent.prompt));
      await connected.waitFor();
      await image(true);
      console.log('Cancelling genuine UAC through Chrome restored newly rendered desktop video.');
    } else {
      assert.equal((await surface('lock')).locked,true);
      const locked = await waitState(value => value.console === 'locked' && value.markers.locked > 0, 20000);
      assert(locked,'No authenticated hidden renderer on the locked console');
      await connected.waitFor();
      await image(false);
      assert.equal(await overlay.isVisible(),false);
      console.log('Chrome rendered a changed locked-desktop image with a verified hidden marker.');
      let unlocked = null;
      for (let attempt = 0; attempt < 2 && !unlocked; attempt++) {
        await connected.waitFor();
        await canvas.focus();
        if (attempt) {
          await page.locator('#cad').click();
          await canvas.focus();
        }
        await page.keyboard.press('Space');
        await page.waitForTimeout(1000);
        assert.equal((await state()).console,'locked','Console must be locked before the fixture types.');
        await page.keyboard.press('Control+a');
        await page.keyboard.type(process.env.RD_PROBE_CONSOLE_PASSWORD,{delay:45});
        await page.keyboard.press('Enter');
        unlocked = await waitState(value => value.console === 'unlocked', 6500);
      }
      assert(unlocked,'Normal Winlogon authentication through the Chrome keyboard did not unlock the hosted console.');
      const resumed = await waitState(value => value.console === 'unlocked' &&
        value.markers.unlocked > initial.markers.unlocked, 20000);
      assert(resumed,'No new authenticated hidden connection after console unlock');
      await connected.waitFor();
      await image(true);
      console.log('Normal Winlogon sign-in through Chrome unlocked the same console and restored fresh hidden video.');
    }
    assert.equal(await page.locator('#cursor-settings').getAttribute('data-cursor-mode'),'host');
    assert.equal(await overlay.isVisible(),false);
    assert.equal(pageErrors.length,0,'Chrome reported a page error');
  } finally {
    await browser.close();
  }
})().catch(error => {
  let message = String(error.stack ?? error);
  for (const value of [process.env.RD_PROBE_PASSWORD,process.env.RD_PROBE_CONSOLE_PASSWORD]) {
    if (value) message = message.replaceAll(value,'[redacted]');
  }
  console.error(message);
  process.exitCode = 1;
});
