"""Reapply the small documented, idempotent bridge patches after extraction."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / 'vendor' / 'moonlight-web' / 'package' / 'static' / 'stream'


def replace(relative, old, new):
    path = STATIC / relative
    source = path.read_text(encoding='utf-8')
    if new in source:
        return
    if old not in source:
        raise RuntimeError('Pinned upstream content changed: ' + relative)
    path.write_text(source.replace(old,new,1),encoding='utf-8')


def main():
    replace('index.js', '''            // Wait for negotiation, but don't let a stuck ICE check block fallback forever.
            const result''', '''            // Bridge auto mode has a shorter bounded fallback budget; an
            // explicit WebRTC choice retains the upstream negotiation window.
            const requestedTimeout = this.settings.webrtcConnectTimeoutMs;
            const connectTimeout = Number.isFinite(requestedTimeout)
                ? Math.max(1500, Math.min(WEBRTC_CONNECT_TIMEOUT_MS, requestedTimeout))
                : WEBRTC_CONNECT_TIMEOUT_MS;
            // Wait for negotiation, but don't let a stuck ICE check block fallback forever.
            const result''')
    replace('index.js', '''WebRTC negotiation timed out after ${WEBRTC_CONNECT_TIMEOUT_MS}ms''',
        '''WebRTC negotiation timed out after ${connectTimeout}ms''')
    replace('index.js', '''                }), WEBRTC_CONNECT_TIMEOUT_MS);''',
        '''                }), connectTimeout);''')
    # The pinned parser increments its clock but sends zero timestamps/durations
    # for every Opus packet. Preserve the sample clock into WebCodecs output.
    replace('audio/depacketize_pipe.js', '''            timestampMicroseconds: 0,
            durationMicroseconds: 0,''', '''            timestampMicroseconds: this.timestampMicroseconds,
            durationMicroseconds: this.packetDurationMicroseconds,''')
    replace('audio/depacketize_pipe.js', '''        this.packetDurationMicroseconds = setup.samplesPerFrame''', '''        this.timestampMicroseconds = 0;
        this.packetDurationMicroseconds = setup.samplesPerFrame''')
    replace('audio/media_stream_track_generator_pipe.js', '''        this.isFirstSample = true;''', '''        this.isFirstSample = true;
        this.pendingSamples = [];
        this.pendingDuration = 0;
        this.writing = false;
        this.stopped = false;
        this.droppedSamples = 0;''')
    replace('audio/media_stream_track_generator_pipe.js', '''        this.writer.write(sample);
    }
    getBase()''', '''        if (this.stopped || this.writerError) { sample.close(); return; }
        const duration = Number.isFinite(sample.duration) ? Math.max(0, sample.duration) : 10000;
        this.pendingSamples.push({sample, duration});
        this.pendingDuration += duration;
        // Bound unplayed audio after a stalled output instead of feeding a
        // seconds-long backlog into the browser. Normal PCM is never altered.
        while (this.pendingSamples.length > 1 &&
               (this.pendingDuration > 100000 || this.pendingSamples.length > 64)) {
            const old = this.pendingSamples.shift();
            this.pendingDuration -= old.duration;
            old.sample.close();
            this.droppedSamples++;
        }
        this.drainSamples();
    }
    async drainSamples() {
        if (this.writing || this.stopped) return;
        this.writing = true;
        try {
            while (this.pendingSamples.length && !this.stopped) {
                const entry = this.pendingSamples.shift();
                this.pendingDuration -= entry.duration;
                try { await this.writer.write(entry.sample); }
                finally { entry.sample.close(); }
            }
        } catch (error) {
            this.writerError = String(error);
            this.clearPending();
        } finally { this.writing = false; }
    }
    clearPending() {
        for (const entry of this.pendingSamples) entry.sample.close();
        this.pendingSamples.length = 0;
        this.pendingDuration = 0;
    }
    cleanup() {
        this.stopped = true;
        this.clearPending();
        this.trackGenerator.stop();
        this.writer.abort().catch(() => {}).finally(() => this.writer.releaseLock()).catch(() => {});
        if (typeof this.base.cleanup === "function") this.base.cleanup();
    }
    getBase()''')
    replace('audio/media_stream_track_generator_pipe.js', '''    submitSample(sample) {
        if (this.isFirstSample)''', '''    submitSample(sample) {
        if (this.stopped || this.writerError) { sample.close(); return; }
        if (this.isFirstSample)''')
    replace('video/video_decoder_pipe.js','"H264": "avc3.42E01E"','"H264": "avc3.42E02A"')
    replace('video/openh264_decoder_pipe.js', '''            try {
                yield import("../../libopenh264/decoder.js");
                environmentSupported = true;
            }
            catch (e) { }''','''            // The pinned release omits the optional OpenH264 WASM decoder.''')
    replace('video/canvas_frame.js','''    cleanup() {
        if ("cleanup" in this.base''','''    cleanup() {
        if (this.animationFrameRequest !== null) {
            cancelAnimationFrame(this.animationFrameRequest);
            this.animationFrameRequest = null;
        }
        this.currentFrame?.close?.();
        this.currentFrame = null;
        if ("cleanup" in this.base''')
    replace('transport/web_socket.js','''    send(message) {
        this.buffer''','''    send(message) {
        if (this.ws.readyState !== WebSocket.OPEN) return;
        this.buffer''')
    replace('video/canvas.js', '''    setCanvasSize(width, height) {
        if (this.canvas''', '''    setCanvasSize(width, height) {
        this.videoSize = [width, height];
        if (this.canvas && this.canvas.width === width && this.canvas.height === height) return;
        if (this.canvas''')
    replace('video/canvas_frame.js', '''            if (this.animationFrameRequest == null) {''',
        '''            if (!this.drawOnSubmit && this.animationFrameRequest == null) {''')
    replace('video/video_decoder_pipe.js', '''estimatedQueueDelayMs > 200''', '''estimatedQueueDelayMs > 80''')
    # Upstream PR #163: u32 microsecond timestamps wrap or reset; WebCodecs
    # rejects a negative duration and otherwise kills the decode pipeline.
    replace('video/depackitize_pipe.js',
        'const duration = timestamp - this.lastTimestampMicroseconds;',
        'const duration = Math.max(0, timestamp - this.lastTimestampMicroseconds);')
    # A dead/disconnected channel must not queue stale clicks/keys indefinitely
    # and replay them into a later game. Relative motion is disposable; key
    # release is sent by the adapter on every blur/reconnect instead.
    replace('transport/webrtc.js', '''            this.sendQueue.push(message.slice(0));''',
        '''            if (this.channel?.readyState === "connecting" && this.sendQueue.length < 64)
                this.sendQueue.push(message.slice(0));''')
    replace('transport/web_socket.js', '''        this.buffer.reset();
        this.buffer.putU8Array(new Uint8Array(data));''', '''        if (data.byteLength === 0 || new Uint8Array(data, 0, 1)[0] !== this.id) return;
        this.buffer.reset();
        this.buffer.putU8Array(new Uint8Array(data));''')
    replace('transport/webrtc.js', '''        console.debug(this.label, message);''',
        '''        // Avoid per-input packet formatting/console retention in the hot path.''')
    replace('transport/webrtc.js', '''        this.boundTryDequeueSendQueue = this.tryDequeueSendQueue.bind(this);
        this.logger''', '''        this.boundTryDequeueSendQueue = this.tryDequeueSendQueue.bind(this);
        this.channel?.addEventListener("open", this.boundTryDequeueSendQueue);
        this.logger''')
    print('Pinned Moonlight browser patches applied.')


if __name__ == '__main__':
    main()
