// Consume both halves of a Space shortcut. Never send a naked arrow release
// or move through multiple Spaces because the browser auto-repeated a key.
export function makeSpaceShortcut(switchSpace) {
  const consumed = new Set();
  return {
    handle(event, down) {
      const {code, altKey, ctrlKey, shiftKey, metaKey} = event;
      if (consumed.has(code)) {
        event.preventDefault();
        if (!down) consumed.delete(code);
        return true;
      }
      if (!down || !altKey || metaKey || ctrlKey !== shiftKey) return false;
      const direction = code === 'ArrowLeft' ? 'left' : code === 'ArrowRight' ? 'right' :
        code === 'ArrowUp' && !ctrlKey ? 'mission' : null;
      if (!direction) return false;
      // A held arrow that began as regular input still needs its regular key-up.
      if (event.repeat) return false;
      event.preventDefault();
      consumed.add(code);
      switchSpace(direction);
      return true;
    },
    reset() { consumed.clear(); },
  };
}
