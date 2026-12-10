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
    # Decoded video output needs the same ownership/backpressure discipline as
    # audio. Never queue unlimited writer.write promises or retain GPU frames.
    # Coalescing DECODED frames is safe; compressed interframes are not dropped.
    replace('video/media_stream_track_generator_pipe.js', '''        this.isFirstSample = true;''', '''        this.isFirstSample = true;
        this.pendingFrame = null;
        this.writing = false;
        this.stopped = false;
        this.writerError = false;
        this.droppedFrames = 0;''')
    replace('video/media_stream_track_generator_pipe.js', '''    submitFrame(frame) {
        if (this.isFirstSample)''', '''    submitFrame(frame) {
        if (this.stopped || this.writerError) { frame.close(); return; }
        if (this.isFirstSample)''')
    replace('video/media_stream_track_generator_pipe.js', '''        this.writer.write(frame);
    }
    getBase()''', '''        if (this.pendingFrame) { this.pendingFrame.close(); this.droppedFrames++; }
        this.pendingFrame = frame;
        void this.drainFrames();
    }
    async drainFrames() {
        if (this.writing || this.stopped || this.writerError) return;
        this.writing = true;
        try {
            while (this.pendingFrame && !this.stopped) {
                const frame = this.pendingFrame;
                this.pendingFrame = null;
                try { await this.writer.write(frame); }
                finally { frame.close(); }
            }
        } catch {
            this.writerError = true;
            this.pendingFrame?.close(); this.pendingFrame = null;
        } finally { this.writing = false; }
    }
    async cleanup() {
        this.stopped = true;
        this.pendingFrame?.close(); this.pendingFrame = null;
        this.trackGenerator.stop();
        try { await this.writer.abort(); } catch { /* already closed */ }
        try { this.writer.releaseLock(); } catch { /* write is retiring */ }
        if (typeof this.base.cleanup === "function") await this.base.cleanup();
    }
    reportStats(stats) {
        if (typeof this.base.reportStats === "function") this.base.reportStats(stats);
        stats.videoPendingFrames = (this.writing ? 1 : 0) + (this.pendingFrame ? 1 : 0);
        stats.videoDroppedOutputFrames = this.droppedFrames;
        stats.videoWriterError = this.writerError;
    }
    getBase()''')
    # Actual input packets: position and button must share the SAME reliable
    # channel. An earlier unreliable move may have been dropped or reordered.
    replace('input.js', '''        if (this.config.mouseMode == "relative" || this.config.mouseMode == "follow") {
            this.sendMouseButton(true, button);
        }''', '''        if (this.config.mouseMode == "relative") {
            this.sendMouseButton(true, button);
        }
        else if (this.config.mouseMode == "follow") {
            this.sendMousePositionClientCoordinates(event.clientX, event.clientY, rect, true, button);
        }''')
    replace('input.js', '''        const scaledMovementX = movementX / rect.width * this.streamerSize[0];
        const scaledMovementY = movementY / rect.height * this.streamerSize[1];
        this.sendMouseMove(scaledMovementX, scaledMovementY);''', '''        if (!(rect.width > 0 && rect.height > 0 && this.streamerSize[0] > 0 && this.streamerSize[1] > 0)
                || !Number.isFinite(movementX) || !Number.isFinite(movementY)) return;
        const x = movementX / rect.width * this.streamerSize[0] + (this.relativeRemainderX || 0);
        const y = movementY / rect.height * this.streamerSize[1] + (this.relativeRemainderY || 0);
        const wholeX = Math.trunc(x), wholeY = Math.trunc(y);
        this.relativeRemainderX = x - wholeX;
        this.relativeRemainderY = y - wholeY;
        // Preserve subpixel sums, but never wrap i16 or replay an unbounded
        // outlier over later events. No timer or extra frame of input delay.
        const dx = Math.max(-32768, Math.min(32767, wholeX));
        const dy = Math.max(-32768, Math.min(32767, wholeY));
        if (dx || dy) this.sendMouseMove(dx, dy);''')
    replace('input.js', '''    setConfig(config) {
        Object.assign(this.config, config);''', '''    setConfig(config) {
        this.relativeRemainderX = this.relativeRemainderY = 0;
        Object.assign(this.config, config);''')
    replace('input.js', '''        this.streamerSize = streamerSize;
        this.registerBufferedControllers();''', '''        this.streamerSize = streamerSize;
        this.relativeRemainderX = this.relativeRemainderY = 0;
        this.registerBufferedControllers();''')
    # Binding a new function for removal cannot remove the old listener. Also
    # detach when disabled and bound async getStats work to one pending sample.
    replace('stats.js', '''        this.statsChannel = null;
        this.updateIntervalId = null;''', '''        this.statsChannel = null;
        this.boundOnRawData = this.onRawData.bind(this);
        this.updating = false;
        this.updateIntervalId = null;''')
    replace('stats.js', '''        if (this.enabled) {
            if (this.statsChannel) {
                this.statsChannel.removeReceiveListener(this.onRawData.bind(this));
                this.statsChannel = null;
            }
            if (!this.statsChannel && this.transport) {''', '''        if (this.statsChannel) {
            this.statsChannel.removeReceiveListener(this.boundOnRawData);
            this.statsChannel = null;
        }
        if (this.enabled) {
            if (!this.statsChannel && this.transport) {''')
    replace('stats.js', 'channel.addReceiveListener(this.onRawData.bind(this));',
            'channel.addReceiveListener(this.boundOnRawData);')
    replace('stats.js', '''            Promise.all([
                this.updateTransportStats(),
                this.updateVideoStats(),
                this.updateAudioStats(),
            ]);''', '''            if (this.updating) return;
            this.updating = true;
            try {
                yield Promise.all([
                    this.updateTransportStats(), this.updateVideoStats(), this.updateAudioStats(),
                ]);
            } catch { /* A closing/replaced peer is not an unhandled failure. */ }
            finally { this.updating = false; }''')
    replace('stats.js', '''            const stats = yield ((_a = this.transport) === null || _a === void 0 ? void 0 : _a.getStats());
            for (const key in stats) {
                const value = stats[key];
                this.statsData.transport[key] = value;
            }''', '''            const transport = this.transport;
            const stats = yield transport.getStats();
            if (transport === this.transport) this.statsData.transport = stats;''')
    replace('index.js', 'new WebSocket(`${wsApiHost}/host/stream`)',
            'new WebSocket(this.api.control_url || `${wsApiHost}/host/stream`)')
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
    decoder_source = (STATIC / 'video/video_decoder_pipe.js').read_text(encoding='utf-8')
    if 'estimatedQueueDelayMs' in decoder_source:
        replace('video/video_decoder_pipe.js', 'estimatedQueueDelayMs > 200', 'estimatedQueueDelayMs > 80')
    # Bound admission BEFORE decode(), including asynchronous codec discovery.
    # Reset the real decoder in BOTH Annex-B and translated avcC/hvcC paths;
    # discard dependent interframes only as a chain and resume at a keyframe.
    replace('video/video_decoder_pipe.js', '''        this.bufferedUnits = [];''', '''        this.bufferedUnits = [];
        this.bufferedBytes = 0;
        this.stopped = false;
        this.recoveryNeeded = false;
        this.lastIdrRequest = -Infinity;
        this.droppedDecodeUnits = 0;
        this.decoderResets = 0;''')
    replace('video/video_decoder_pipe.js', '''    onOutput(frame) {
        this.base.submitFrame(frame);
    }''', '''    onOutput(frame) {
        if (this.stopped) { frame.close(); return; }
        this.base.submitFrame(frame);
    }''')
    replace('video/video_decoder_pipe.js', '''            this.reset();
            this.decoderSetupFinished = true;
            if ("setup" in this.base && typeof this.base.setup == "function") {
                return yield this.base.setup(...arguments_1);
            }''', '''            if (this.stopped) return;
            this.reset();
            if (typeof this.base.setup === "function") yield this.base.setup(...arguments_1);
            if (this.stopped) return;
            this.decoderSetupFinished = true;
            const pending = this.bufferedUnits.splice(0);
            this.bufferedBytes = 0;
            for (const unit of pending) this.submitDecodeUnit(unit);''')
    replace('video/video_decoder_pipe.js', '''        if (this.errored) {
            console.debug("Cannot submit video decode unit because the stream errored");
            return;
        }
        if (!this.decoderSetupFinished) {
            this.bufferedUnits.push(unit);
            return;
        }
        if (this.bufferedUnits.length > 0) {
            const bufferedUnits = this.bufferedUnits.splice(0);
            for (const bufferedUnit of bufferedUnits) {
                this.submitDecodeUnit(bufferedUnit);
            }
        }
        if (this.translator) {''', '''        if (this.stopped || this.errored) return;
        const queueLimit = Math.max(3, Math.ceil((this.fps || 60) * 0.080));
        if (!this.decoderSetupFinished) {
            if (unit.type === "key") {
                this.droppedDecodeUnits += this.bufferedUnits.length;
                this.bufferedUnits.length = 0; this.bufferedBytes = 0;
            }
            // Never cache deltas without their dependency chain. A slow async
            // codec probe must not retain seconds of compressed desktop data.
            if (unit.type !== "key" && !this.bufferedUnits.length) {
                this.droppedDecodeUnits++; this.recoveryNeeded = true; return;
            }
            this.bufferedUnits.push(unit);
            this.bufferedBytes += unit.data.byteLength;
            if (this.bufferedUnits.length > queueLimit || this.bufferedBytes > 8 * 1024 * 1024) {
                this.droppedDecodeUnits += this.bufferedUnits.length;
                this.bufferedUnits.length = 0; this.bufferedBytes = 0;
                this.recoveryNeeded = true;
            }
            return;
        }
        if (this.decoder.decodeQueueSize >= queueLimit) {
            this.reset(); this.recoveryNeeded = true;
        }
        if (this.needsKeyFrame && unit.type !== "key") {
            this.droppedDecodeUnits++; this.recoveryNeeded = true; return;
        }
        if (this.translator) {''')
    replace('video/video_decoder_pipe.js', '''            if (!chunk) {
                console.debug("No chunk received!");
                return;
            }''', '''            if (!chunk || !chunk.byteLength) return;''')
    replace('video/video_decoder_pipe.js', '''                console.debug("Resetting video decoder config with", configure);
                this.decoder.reset();
                this.decoder.configure(configure);
                // This likely is an idr
                this.requestedIdr = false;''', '''                this.decoder.reset();
                this.decoder.configure(configure);''')
    replace('video/video_decoder_pipe.js', '''            this.decoder.decode(encodedChunk);
        }
        else {''', '''            this.decoder.decode(encodedChunk);
            this.needsKeyFrame = false;
            this.recoveryNeeded = false;
            this.requestedIdr = false;
        }
        else {''')
    replace('video/video_decoder_pipe.js', '''            const encodedChunk = new EncodedVideoChunk({''', '''            if (this.decoder.state !== "configured") {
                this.droppedDecodeUnits++; this.recoveryNeeded = true; return;
            }
            const encodedChunk = new EncodedVideoChunk({''')
    replace('video/video_decoder_pipe.js', '''            this.needsKeyFrame = false;
            this.requestedIdr = false;
            const chunk''', '''            this.needsKeyFrame = false;
            this.recoveryNeeded = false;
            this.requestedIdr = false;
            const chunk''')
    replace('video/video_decoder_pipe.js', '''    reset() {
        var _a;
        if (!this.translator) {
            this.decoder.reset();
            this.needsKeyFrame = true;
            if (this.config) {
                this.decoder.configure(this.config);
            }
            else {
                (_a = this.logger) === null || _a === void 0 ? void 0 : _a.debug("Failed to configure VideoDecoder because of missing config", { type: "fatal" });
            }
        }
        else if (this.config) {
            this.translator.setBaseConfig(this.config);
        }
    }''', '''    reset() {
        if (this.stopped || this.decoder.state === "closed") return;
        this.decoder.reset();
        this.decoderResets++;
        this.needsKeyFrame = true;
        // Preserve the last parsed SPS/PPS/VPS description for translated
        // streams, but actually flush their VideoDecoder, not just the parser.
        const config = this.translator?.getCurrentConfig() || this.config;
        if (config && (!this.translator || this.translator.hasDescription))
            this.decoder.configure(config);
    }''')
    replace('video/video_decoder_pipe.js', '''        let requestIdr = false;
        const estimatedQueueDelayMs = this.decoder.decodeQueueSize * 1000 / this.fps;
        if (estimatedQueueDelayMs > 80 && this.decoder.decodeQueueSize > 2) {
            // We have more than 200ms second backlog in the decoder
            // -> This decoder is ass, request idr, flush that decoder
            if (!this.requestedIdr) {
                requestIdr = true;
                this.reset();
            }
            console.debug(`Requesting idr because of decode queue size(${this.decoder.decodeQueueSize}) and estimated delay of the queue: ${estimatedQueueDelayMs}`);
        }''', '''        if (this.stopped || this.errored) return false;
        let requestIdr = false;
        if (this.decoder.decodeQueueSize > Math.max(2, (this.fps || 60) * 0.080)) {
            this.reset(); this.recoveryNeeded = true;
        }
        const now = performance.now();
        if (this.recoveryNeeded && now - this.lastIdrRequest >= 250) requestIdr = true;''')
    replace('video/video_decoder_pipe.js', '''        if (requestIdr) {
            this.requestedIdr = true;
        }''', '''        if (requestIdr) {
            if (now - this.lastIdrRequest < 250) return false;
            this.lastIdrRequest = now;
            this.requestedIdr = true;
        }''')
    replace('video/video_decoder_pipe.js', '''    cleanup() {
        this.decoder.close();''', '''    reportStats(stats) {
        if (typeof this.base.reportStats === "function") this.base.reportStats(stats);
        stats.videoDecodeQueue = this.decoder.decodeQueueSize;
        stats.videoSetupQueue = this.bufferedUnits.length;
        stats.videoDroppedDecodeUnits = this.droppedDecodeUnits;
        stats.videoDecoderResets = this.decoderResets;
    }
    cleanup() {
        if (this.stopped) return;
        this.stopped = true;
        this.bufferedUnits.length = 0; this.bufferedBytes = 0;
        this.decoder.close();''')
    # An application-level probe survives both HTTP/WS proxies; control PINGs
    # are answered locally by those proxies and cannot measure browser delay.
    # Type 0 remains the unmodified upstream probe. Type 1 is our relay echo.
    replace('index.js', '''                if (ty == 0) {
                    rtt.send(data);
                }''', '''                if (ty == 0 || (ty === 1 && data.byteLength === 9)) {
                    rtt.send(data);
                }''')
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
    # Stable listener identities are required for removal. New bind() values
    # cannot remove old listeners and keep retired decoders/streams reachable.
    replace('transport/web_socket.js', '''        this.ws.addEventListener("close", this.onWsClose.bind(this));''', '''        this.boundOnWsClose = this.onWsClose.bind(this);
        this.ws.addEventListener("close", this.boundOnWsClose);''')
    replace('transport/web_socket.js', '''        this.ws.addEventListener("message", this.onMessage.bind(this));''', '''        this.boundOnMessage = this.onMessage.bind(this);
        this.ws.addEventListener("message", this.boundOnMessage);''')
    replace('transport/web_socket.js', '''        this.ws.removeEventListener("message", this.onMessage.bind(this));''', '''        this.ws.removeEventListener("message", this.boundOnMessage);
        this.receiveListeners.length = 0;''')
    replace('transport/web_socket.js', '''        return null;
    }
    close()''', '''        return this.ws.bufferedAmount;
    }
    close()''')
    replace('transport/web_socket.js', '''            // do nothing, we don't own this ws, the stream owns the ws''', '''            for (const channel of this.channels) channel?.close();
            this.ws.removeEventListener("close", this.boundOnWsClose);
            this.onclose = null;
            // We do not own this ws; the stream may reuse it for signaling.''')
    # Suppress hot-path/private keystroke and raw stats console retention. Keep
    # bounded counters/stats and actionable warnings/errors available.
    replace('input.js', '''        if ("debug" in console) {
            console.debug(isDown ? "DOWN" : "UP", event.code, convertToKey(event), convertToModifiers(event).toString(16));
        }''', '''        // Do not log physical key codes or retain per-key console records.''')
    replace('input.js', '''        console.debug("PASTE", data);''', '''        // Clipboard contents must not enter the debug console.''')
    replace('input.js', '''            console.debug("PASTE TEXT", text);''', '''            // Never log clipboard text.''')
    replace('transport/webrtc.js', '''            console.debug("----------------- raw video stats -----------------");''', '''            // Keep metrics, not a growing raw-console history.''')
    replace('transport/webrtc.js', '''                console.debug("raw video stats", key, value);''', '''                // Raw RTC reports can contain transport identifiers.''')
    replace('transport/webrtc.js', '''            console.debug(`Tried sending packet to ${this.label} with readyState ${(_a = this.channel) === null || _a === void 0 ? void 0 : _a.readyState}. Buffering it for the future.`);''', '''            // Disconnected input must not create a per-packet console backlog.''')
    # RTC jitter-buffer delays are cumulative seconds, not instantaneous ms.
    # Normalize by emitted frames so an old session does not look slower just
    # because its counter has been increasing for longer (WebRTC Stats spec).
    for metric, field in (
        ('jitterBufferDelay', 'webrtcJitterBufferDelayMs'),
        ('jitterBufferTargetDelay', 'webrtcJitterBufferTargetDelayMs'),
        ('jitterBufferMinimumDelay', 'webrtcJitterBufferMinimumDelayMs'),
    ):
        replace('transport/webrtc.js', f'statsData.{field} = value.{metric};',
                f'statsData.{field} = value.jitterBufferEmittedCount > 0\n'
                f'                        ? value.{metric} * 1000 / value.jitterBufferEmittedCount : null;')
    replace('transport/webrtc.js', 'statsData.webrtcJitterMs = value.jitter;',
            'statsData.webrtcJitterMs = value.jitter * 1000;')
    for metric, field in (
        ('totalDecodeTime', 'webrtcTotalDecodeTimeMs'),
        ('totalAssemblyTime', 'webrtcTotalAssemblyTimeMs'),
        ('totalProcessingDelay', 'webrtcTotalProcessingDelayMs'),
    ):
        replace('transport/webrtc.js', f'statsData.{field} = value.{metric};',
                f'statsData.{field} = value.{metric} * 1000;')
    # Immediate normal frames retain the low-latency path. A burst of decoded
    # stale frames is coalesced to the newest frame at the next paint, rather
    # than repeatedly drawing every old frame and starving input handling.
    replace('video/canvas_frame.js', '''        if (this.drawOnSubmit) {
            this.drawCurrentFrameIfReady();
        }
    }
    onAnimationFrame()''', '''        if (this.drawOnSubmit) {
            const now = performance.now();
            if (now - (this.lastImmediateDraw ?? -Infinity) >= 1000 / 120) {
                if (this.animationFrameRequest != null) cancelAnimationFrame(this.animationFrameRequest);
                this.animationFrameRequest = null;
                this.lastImmediateDraw = now;
                this.drawCurrentFrameIfReady();
            } else if (this.animationFrameRequest == null) {
                this.animationFrameRequest = requestAnimationFrame(() => {
                    this.animationFrameRequest = null;
                    this.lastImmediateDraw = performance.now();
                    this.drawCurrentFrameIfReady();
                });
            }
        }
    }
    onAnimationFrame()''')
    print('Pinned Moonlight browser patches applied.')


if __name__ == '__main__':
    main()
