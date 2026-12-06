const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');

const source = readFileSync(join(__dirname, '../web/assets/space-shortcut.js'));
const moduleReady = import('data:text/javascript;base64,' + source.toString('base64'));

function input(code, modifiers = {}) {
  const event = {code, altKey:false, ctrlKey:false, shiftKey:false, metaKey:false,
    repeat:false, prevented:false, ...modifiers};
  event.preventDefault = () => { event.prevented = true; };
  return event;
}

test('Ctrl+Shift+Alt switches once per arrow press and consumes key-up', async () => {
  const {makeSpaceShortcut} = await moduleReady;
  const messages = [];
  const shortcut = makeSpaceShortcut(direction => messages.push(direction));
  const modifiers = {ctrlKey:true, shiftKey:true, altKey:true};
  for (const code of ['ArrowLeft', 'ArrowRight']) {
    const down = input(code, modifiers);
    assert.equal(shortcut.handle(down, true), true);
    assert.equal(down.prevented, true);
    assert.equal(shortcut.handle(input(code, {...modifiers, repeat:true}), true), true);
    const up = input(code); // Modifier keys may be released first.
    assert.equal(shortcut.handle(up, false), true);
    assert.equal(up.prevented, true);
  }
  assert.deepEqual(messages, ['left', 'right']);
});

test('legacy Alt shortcuts and ordinary or already-held arrows are preserved', async () => {
  const {makeSpaceShortcut} = await moduleReady;
  const messages = [];
  const shortcut = makeSpaceShortcut(direction => messages.push(direction));
  assert.equal(shortcut.handle(input('ArrowUp', {altKey:true}), true), true);
  assert.equal(shortcut.handle(input('ArrowUp'), false), true);
  assert.equal(shortcut.handle(input('ArrowRight'), true), false);
  assert.equal(shortcut.handle(input('ArrowRight',
    {ctrlKey:true, shiftKey:true, altKey:true, repeat:true}), true), false);
  assert.equal(shortcut.handle(input('ArrowRight'), false), false);
  assert.equal(shortcut.handle(input('ArrowLeft', {ctrlKey:true, shiftKey:true, altKey:true, metaKey:true}), true), false);
  assert.deepEqual(messages, ['mission']);
  assert.equal(shortcut.handle(input('ArrowLeft', {altKey:true}), true), true);
  shortcut.reset();
  assert.equal(shortcut.handle(input('ArrowLeft'), false), false);
  assert.deepEqual(messages, ['mission', 'left']);
});
