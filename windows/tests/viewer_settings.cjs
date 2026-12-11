const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const web = path.join(__dirname, '../web');
const html = fs.readFileSync(path.join(web, 'desktop.html'), 'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));

function fakeBrowser(overrides = {}) {
  const document = Object.assign(new EventTarget(), {
    hidden: false, fullscreenEnabled: true, hasFocus: () => true,
  });
  const window = Object.assign(new EventTarget(), {innerWidth: 1280});
  class Element extends EventTarget {
    constructor() {
      super();
      this.attributes = new Map();
      this.classList = {add() {}, remove() {}, toggle() {}};
      this.style = {setProperty() {}};
      this.dataset = {};
      this.textContent = '';
      this.hidden = false;
    }
    set id(value) { elements.set(value, this); }
    getContext() { return null; }
    setAttribute(key, value) { this.attributes.set(key, value); }
    getAttribute(key) { return this.attributes.get(key); }
    focus() { document.activeElement = this; }
    showModal() {
      this.previousFocus = document.activeElement;
      this.open = true;
      document.getElementById('close-settings').focus();
    }
    close() {
      this.open = false;
      this.previousFocus?.focus();
      this.dispatchEvent(new Event('close'));
    }
    append() {}
    appendChild() {}
    before() {}
    after() {}
    remove() {}
    querySelector() { return null; }
    getBoundingClientRect() { return {left: 0, top: 0, width: 100, height: 100}; }
  }
  const elements = new Map([...html.matchAll(/id="([^"]+)"/g)].map(([, id]) => [id, new Element()]));
  for (const [, id] of html.matchAll(/id="([^"]+)"[^>]*\bhidden[> ]/g)) elements.get(id).hidden = true;
  document.getElementById = id => elements.get(id);
  document.createElement = () => new Element();
  document.documentElement = new Element();
  const timeouts = new Map();
  let nextId = 0, animation;
  const context = vm.createContext({
    AbortController, Event, URL, URLSearchParams, performance, document, window,
    navigator: {getGamepads: () => []},
    crypto: {randomUUID: () => 'test-player'},
    location: new URL('http://127.0.0.1/desktop'),
    sessionStorage: {getItem() { throw new Error('Storage blocked'); }},
    setTimeout(fn, delay) { const id = ++nextId; timeouts.set(id, {fn, delay}); return id; },
    clearTimeout(id) { timeouts.delete(id); },
    setInterval() {},
    clearInterval() {},
    requestAnimationFrame(fn) { animation = fn; return ++nextId; },
    cancelAnimationFrame() { animation = undefined; },
    ...overrides,
  });
  return {context, document, window, elements, timeouts, tick: () => animation?.()};
}

async function load(context, name, stubs = {}) {
  const cache = new Map();
  function resolve(specifier, referrer) {
    const id = new URL(specifier, referrer?.identifier ?? 'https://fixture/assets/').pathname;
    if (cache.has(id)) return cache.get(id);
    const source = stubs[id] ?? fs.readFileSync(path.join(web, id.slice(1)), 'utf8');
    const module = new vm.SourceTextModule(source, {
      context, identifier: 'https://fixture' + id,
      async importModuleDynamically(spec, owner) {
        const target = resolve(spec, owner);
        if (target.status === 'unlinked') await target.link(resolve);
        if (target.status === 'linked') await target.evaluate();
        return target;
      },
    });
    cache.set(id, module);
    return module;
  }
  const module = resolve(name);
  await module.link(resolve);
  await module.evaluate();
  return module.namespace;
}

function event(type, properties = {}) {
  return Object.assign(new Event(type, {cancelable: true}), properties);
}

async function desktopFixture() {
  const drawerAtRequest = [];
  const state = {enabled: true, host_ready: true, available: true, unlocked: true};
  const browser = fakeBrowser({
    async fetch(url) {
      drawerAtRequest.push([url, !!browser.elements.get('settings').open]);
      const value = url === '/api/bridge/start' ? {host_ready: true} : state;
      return {ok: true, headers: new Map(), json: async () => value};
    },
  });
  await load(browser.context, './desktop.js', {
    '/assets/gaming.js': `
      export async function preloadGaming() {}
      export async function createGaming(layer, ready, callbacks) {
        window.callbacks = callbacks;
        return {
          frames: 1, health: () => ({}), mouseState: () => ({captureRequired: false}),
          prepareTaskView() {}, suspendInput() { window.suspended = true; },
          stop: async () => {},
        };
      }`,
    '/assets/cursor-toggle.js': 'export const setupCursorSettings = () => ({mode:"none"});',
  });
  await settle();
  assert.ok(browser.window.callbacks, "fixture did not start its fake stream");
  browser.window.callbacks.frame();
  return {...browser, drawerAtRequest, click: id => browser.elements.get(id).dispatchEvent(event('click'))};
}

test('drawer pauses forwarding and edge actions, and dismisses for remote commands', async () => {
  const {document, window, elements, timeouts, drawerAtRequest, click} = await desktopFixture();
  const drawer = elements.get('settings');
  const edge = event('pointermove', {clientX: 20, clientY: 1, pointerType: 'mouse'});
  document.dispatchEvent(edge);
  const armed = [...timeouts.values()].find(({delay}) => delay === 3000);
  assert.ok(armed);
  click('settings-button');
  assert.equal(drawer.open, true);
  assert.equal(window.callbacks.canSendInput(), false);
  assert.equal(window.suspended, true);
  assert.equal([...timeouts.values()].some(({delay}) => delay === 3000), false);
  armed.fn();
  document.dispatchEvent(edge);
  assert.equal([...timeouts.values()].some(({delay}) => delay === 3000), false);
  assert.equal(drawerAtRequest.some(([url]) => url === '/api/bridge/task-view'), false);

  click('stats-toggle');
  assert.match(html, /<dialog\b[^>]*>[\s\S]*id="stream-stats"[\s\S]*<\/dialog>/);
  assert.equal(elements.get('stream-stats').hidden, false);
  assert.equal(elements.get('stats-toggle').getAttribute('aria-expanded'), 'true');

  click('task-view');
  assert.equal(drawer.open, false);
  assert.equal(window.callbacks.canSendInput(), true);
  assert.equal(elements.get('stream-stats').hidden, true);
  assert.deepEqual(drawerAtRequest.at(-1), ['/api/bridge/task-view', false]);
  await settle();
  click('settings-button');
  click('cad');
  assert.equal(drawer.open, false);
  await settle();
  assert.deepEqual(drawerAtRequest.find(([url]) => url === '/api/bridge/stop'), ['/api/bridge/stop', false]);
});

test('the stream adapter pauses controller, keyboard, pointer and touch traffic', async () => {
  const traffic = [];
  const buttons = Array.from({length: 17}, () => ({pressed: false, value: 0}));
  buttons[0].pressed = true;
  const browser = fakeBrowser({
    navigator: {getGamepads: () => [{index: 0, mapping: 'standard', axes: [0, 0, 0, 0], buttons}]},
  });
  browser.window.traffic = traffic;
  const {createGaming} = await load(browser.context, './gaming.js', {
    '/stream/default_settings.js': 'export default {};',
    '/stream/stream/index.js': `
      const traffic = window.traffic;
      const channel = {ws: {readyState: 1}};
      const input = {
        connected: true, controllers: channel, controllerInputs: [channel],
        sendControllerAdd() {}, sendControllerRemove() { traffic.push('controller release'); },
        sendController(slot, state) { if(state.buttonFlags) traffic.push('gamepad'); },
        getConfig() { return {mouseMode: 'follow'}; },
        onKeyDown() { traffic.push('key'); }, onKeyUp() {},
        onMouseUp() { traffic.push('mouseup'); },
        onTouchStart() { traffic.push('touch'); },
        onTouchUpdate() { traffic.push('touch tick'); },
        onTouchCancel({changedTouches}) { traffic.push([...changedTouches][0].identifier); },
        raiseAllKeys() {}, sendMouseButton() {},
      };
      export class Stream {
        divElement = document.createElement('div');
        mount() {}
        getInput() { return input; }
        addInfoListener() {}
        getStats() { return {setEnabled() {}}; }
        getAudioPlayer() {}
        getVideoRenderer() {}
      }`,
  });
  const surface = browser.document.createElement('div');
  let open = false;
  const player = await createGaming(surface, {profile: {fps: 60, bitrate: 8000}}, {canSendInput: () => !open});
  surface.dispatchEvent(event('keydown', {code: 'KeyF'}));
  surface.dispatchEvent(event('touchstart', {changedTouches: [{identifier: 42}]}));
  assert.deepEqual(traffic, ['touch tick', 'gamepad', 'key', 'touch']);

  open = true;
  player.suspendInput();
  surface.dispatchEvent(event('keydown', {code: 'KeyG'}));
  browser.window.dispatchEvent(event('mouseup'));
  surface.dispatchEvent(event('touchstart', {changedTouches: [{identifier: 43}]}));
  browser.window.dispatchEvent(event('focus'));
  browser.tick();
  assert.deepEqual(traffic, ['touch tick', 'gamepad', 'key', 'touch', 42, 'controller release']);

  open = false;
  browser.tick();
  assert.deepEqual(traffic.slice(-2), ['touch tick', 'gamepad']);
});

test('noVNC drops queued movement and releases a held button before pausing', async () => {
  const {context, timeouts} = fakeBrowser();
  const {default: RecoveryRFB} = await load(context, './recovery-rfb.js', {
    '/novnc/core/rfb.js': `export default class RFB {
      _handleMouseButton(x, y, mask) { this.forwarded.push([x, y, mask, this.viewOnly]); }
    }`,
    '/novnc/core/util/browser.js': 'export const supportsWebCodecsH264Decode = false;',
    '/novnc/core/encodings.js': 'export const encodings = {};',
  });
  const rfb = Object.assign(Object.create(RecoveryRFB.prototype), {
    viewOnly: false, forwarded: [], _mouseButtonMask: 1,
    blur() { this.blurred = true; },
  });
  rfb._handleMouseButton(23, 42, 1);
  rfb._mouseMoveTimer = context.setTimeout(() => assert.fail('queued mouse move'), 20);
  rfb.setInputPaused(true);
  assert.deepEqual(rfb.forwarded.map(entry => Array.from(entry)), [[23, 42, 1, false], [23, 42, 0, false]]);
  assert.equal(timeouts.size, 0);
  assert.equal(rfb.blurred, true);
  assert.equal(rfb.viewOnly, true);
  rfb.setInputPaused(false);
  assert.equal(rfb.viewOnly, false);
});

test('dismissal restores the opener and windowed shortcut presses reach the viewer', async () => {
  const {document, elements, click} = await desktopFixture();
  const drawer = elements.get('settings');
  const shortcut = {code: 'Space', ctrlKey: true, shiftKey: true};
  assert.equal(document.dispatchEvent(event('keydown', shortcut)), true);
  assert.equal(document.dispatchEvent(event('keyup', shortcut)), true);
  assert.equal(!!drawer.open, false);

  click('settings-button');
  assert.equal(document.activeElement, elements.get('close-settings'));
  click('close-settings');
  assert.equal(document.activeElement, elements.get('settings-button'));
  assert.equal(document.dispatchEvent(event('keydown', {code: 'Tab'})), true);
});

test('fullscreen shortcuts consume only their own key presses and restore fullscreen Settings', async () => {
  const {context, document, elements, click} = await desktopFixture();
  const drawer = elements.get('settings');
  const changeFullscreen = element => {
    document.fullscreenElement = element;
    document.dispatchEvent(new Event('fullscreenchange'));
  };
  document.documentElement.requestFullscreen = async () => changeFullscreen(document.documentElement);

  click('fullscreen');
  await settle();
  assert.equal(document.dispatchEvent(event('keydown', {code: 'Tab', ctrlKey: true})), true);
  const shortcut = {code: 'Space', ctrlKey: true, shiftKey: true};
  assert.equal(document.dispatchEvent(event('keydown', shortcut)), false);
  assert.equal(document.dispatchEvent(event('keydown', {...shortcut, repeat: true})), false);
  assert.equal(drawer.open, true);
  assert.equal(document.dispatchEvent(event('keyup', {code: 'Space'})), false);
  drawer.close();
  assert.equal(document.activeElement, elements.get('fullscreen-settings'));

  let lockedKeys;
  context.navigator.keyboard = {async lock(keys) { lockedKeys = [...keys]; }, unlock() {}};
  changeFullscreen(null);
  click('fullscreen');
  await settle();
  assert.deepEqual(lockedKeys, ['Escape', 'Tab']);
  assert.equal(document.dispatchEvent(event('keydown', {code: 'Tab', ctrlKey: true})), false);
  assert.equal(drawer.open, true);
  assert.equal(document.dispatchEvent(event('keyup', {code: 'Tab'})), false);
  click('close-settings');
  assert.equal(document.activeElement, elements.get('fullscreen-settings'));
});
