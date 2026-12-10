// Keyboard input needs a live, reliable channel.
export function keyboardReady(input) {
  const channel=input?.keyboard;
  if(!input?.connected || !channel)return false;
  if(channel.channel)return channel.channel.readyState==='open' && channel.channel.ordered!==false &&
    channel.channel.maxRetransmits==null && channel.channel.maxPacketLifeTime==null;
  if(channel.ws)return channel.ws.readyState===1;
  return false;
}
