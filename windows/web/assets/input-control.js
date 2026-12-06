// Shortcuts must use a live, reliable channel. Never buffer a toggle for later
// replay into a different renderer/game, and never report a silent drop as success.
export function keyboardReady(input) {
  const channel=input?.keyboard;
  if(!input?.connected || !channel)return false;
  if(channel.channel)return channel.channel.readyState==='open' && channel.channel.ordered!==false &&
    channel.channel.maxRetransmits==null && channel.channel.maxPacketLifeTime==null;
  if(channel.ws)return channel.ws.readyState===1;
  return false;
}
export function shortcut(input, keys) {
  if(!keyboardReady(input))throw Error('Keyboard transport is reconnecting. Try again when connected.');
  input.raiseAllKeys();
  const pressed=[];
  try {
    for(const key of keys) {input.sendKey(true,key,0);pressed.push(key);}
  } finally {
    for(const key of pressed.reverse())input.sendKey(false,key,0);
  }
}
