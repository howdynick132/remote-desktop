export function setupMicrophone({button, clientId, notify = () => {}, canSendInput = () => true}) {
  let available = false, current = null;
  const render = () => {
    button.disabled = !available;
    button.textContent = current?.live ? 'Microphone: On' : current ? 'Cancel microphone' : 'Microphone: Off';
    button.setAttribute('aria-pressed', String(!!current?.live));
    button.title = available ? 'Send your microphone to CABLE Output on the PC' : 'Microphone requires an active, unlocked fast desktop';
  };
  function stop() {
    const old = current;
    current = null;
    if (old) {
      old.node?.disconnect();
      if (old.node) old.node.port.onmessage = null;
      old.source?.disconnect();
      old.stream?.getTracks().forEach(track => track.stop());
      old.socket?.close();
      void old.context?.close().catch(() => {});
      old.cancel?.();
    }
    render();
  }
  async function start() {
    if (!available || current) return;
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
      notify('Microphone needs HTTPS and a browser with audio capture support.'); return;
    }
    const state = {}; current = state; render();
    const cancelled = () => current !== state;
    try {
      // Resume within the button gesture; create no microphone stream yet.
      state.context = new AudioContext({sampleRate:48000, latencyHint:'interactive'});
      await state.context.resume();
      if (cancelled()) return;
      if (state.context.sampleRate !== 48000) throw new Error('This browser cannot capture 48kHz microphone audio.');
      state.socket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/api/bridge/microphone?client_id=${encodeURIComponent(clientId)}`);
      await new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('PC microphone connection timed out.')), 7000);
        const finish = fn => value => { clearTimeout(timer); fn(value); };
        state.cancel = finish(() => reject(new Error('Cancelled')));
        state.socket.onmessage = finish(event => {
          try { if (!JSON.parse(event.data).ready) throw new Error(); resolve(); }
          catch { reject(new Error('PC microphone is not ready.')); }
        });
        state.socket.onerror = finish(() => reject(new Error('PC microphone unavailable. A bridge worker update may be needed.')));
        state.socket.onclose = finish(() => reject(new Error('PC microphone connection closed.')));
      });
      if (cancelled()) return;
      state.socket.onclose = () => {
        if (!cancelled()) { stop(); notify('Microphone disconnected; click Microphone to enable it again.'); }
      };
      state.socket.onerror = () => { if (!cancelled()) stop(); };
      state.socket.onmessage = null;
      const stream = await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,
        sampleRate:48000, echoCancellation:true, noiseSuppression:true, autoGainControl:true},video:false});
      if (cancelled()) { stream.getTracks().forEach(track => track.stop()); return; }
      state.stream = stream;
      stream.getTracks().forEach(track => track.addEventListener('ended', () => {
        if (!cancelled()) { stop(); notify('Microphone access ended.'); }
      }, {once:true}));
      await state.context.audioWorklet.addModule('/assets/microphone-worklet.js');
      if (cancelled()) return;
      state.node = new AudioWorkletNode(state.context, 'bridge-microphone', {channelCount:1, channelCountMode:'explicit'});
      state.node.port.onmessage = event => {
        if (cancelled()) return;
        // Congestion drops current audio instead of accumulating seconds of lag.
        if (canSendInput() && state.socket.readyState === WebSocket.OPEN && state.socket.bufferedAmount < 7680)
          state.socket.send(event.data);
        state.node.port.postMessage('ready');
      };
      state.source = state.context.createMediaStreamSource(stream);
      state.source.connect(state.node);
      state.node.connect(state.context.destination);
      state.live = true; render();
      notify('Microphone on. Select CABLE Output as the microphone in the remote game or app.');
    } catch (error) {
      if (!cancelled()) {
        stop();
        notify(error.name === 'NotAllowedError' ? 'Microphone permission was denied. Allow microphone access in your browser and try again.' : error.message);
      }
    }
  }
  button.addEventListener('click', () => { if (current) stop(); else void start(); });
  document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); });
  window.addEventListener('pagehide', stop);
  render();
  return {stop, setAvailable(value) { available = !!value; if (!available) stop(); else render(); },
    get active() { return !!current?.live; }};
}
