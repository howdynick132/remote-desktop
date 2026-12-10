"""Bounded, keyframe-safe relay for the pinned encoded-WebSocket protocol.

This is not congestion control for the Internet. It prevents our relay from
turning a temporary slow consumer into a long stale-video/audio replay. Probe
echoes traverse the browser and both proxies (unlike locally answered WS PINGs).
No encoded payload or user input is retained in diagnostics.
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import json
import struct
import time


VIDEO, AUDIO, STATS, RTT = 2, 3, 1, 26
PROBE_TYPE = 1  # Upstream's type 0 / sequence is never changed or consumed.
PROBE_TIMEOUT = 1.0
MAX_VIDEO_FRAMES = 5
MAX_VIDEO_BYTES = 8 * 1024 * 1024
MAX_VIDEO_AGE = .080
MAX_AUDIO_AGE = .100


@dataclass(slots=True)
class Message:
    data: bytes | str
    at: float
    kind: str


class MediaRelay:
    def __init__(self, *, clock=time.perf_counter):
        self.clock = clock
        self.control = deque()
        self.video = deque()
        self.audio = deque()
        self.stats = {}
        self.control_bytes = self.video_bytes = 0
        self.ready = asyncio.Event()
        self.active = self.closed = self.writing = False
        self.wait_keyframe = self.congested = False
        self.video_dropped = self.audio_dropped = self.recoveries = 0
        self.peak_video_frames = self.peak_video_bytes = 0
        self.last_idr = self.last_probe = float('-inf')
        self.probe_sequence = 0
        self.probe_queued = False
        self.pending_probe = None
        self.first_unanswered_probe_at = None
        self.probe_supported = False
        self.base_rtt = self.rtt = None
        self.recent_rtt = deque(maxlen=4)
        self.paused_at = None
        self.resume_grace = 0.0

    def snapshot(self):
        return {
            'probeSupported': self.probe_supported,
            'rttMs': round(self.rtt * 1000, 2) if self.rtt is not None else None,
            'extraDelayMs': (round(self._extra_delay(self.clock()) * 1000, 2)
                             if self.probe_supported else None),
            'pendingProbeAgeMs': (round(max(0, self.clock() - self.pending_probe[1]) * 1000, 2)
                                  if self.pending_probe is not None else None),
            'congested': self.congested, 'waitingKeyframe': self.wait_keyframe,
            'videoQueued': len(self.video), 'audioQueued': len(self.audio),
            'videoDropped': self.video_dropped, 'audioDropped': self.audio_dropped,
            'recoveries': self.recoveries,
            'peakVideoQueued': self.peak_video_frames, 'peakVideoBytes': self.peak_video_bytes,
        }

    def _discard_video(self, extra=0):
        self.video_dropped += len(self.video) + extra
        self.video.clear()
        self.video_bytes = 0
        self.wait_keyframe = True

    def _queue_control(self, data, kind='control'):
        if len(self.control) >= 64 or self.control_bytes + len(data) > 1024 * 1024:
            raise BufferError('Streaming control consumer is stalled')
        self.control.append(Message(data, self.clock(), kind))
        self.control_bytes += len(data)

    def offer(self, data: bytes | str):
        if self.closed:
            return
        now = self.clock()
        if isinstance(data, str) or not data:
            self._queue_control(data)
        elif data[0] == VIDEO and len(data) >= 2 and data[1] in (0, 1):
            self.active = True
            key = data[1] == 1
            if self.congested or (self.wait_keyframe and not key):
                self.video_dropped += 1
                return
            if (len(self.video) >= MAX_VIDEO_FRAMES
                    or self.video_bytes + len(data) > MAX_VIDEO_BYTES
                    or (self.video and now - self.video[0].at > MAX_VIDEO_AGE)):
                self._discard_video()
                if not key:
                    self.video_dropped += 1
                    return
            if len(data) > MAX_VIDEO_BYTES:
                raise BufferError('Encoded video frame exceeds bounded relay capacity')
            if key and self.wait_keyframe:
                self.wait_keyframe = False
                self.recoveries += 1
            self.video.append(Message(data, now, 'video'))
            self.video_bytes += len(data)
            self.peak_video_frames = max(self.peak_video_frames, len(self.video))
            self.peak_video_bytes = max(self.peak_video_bytes, self.video_bytes)
        elif data[0] == AUDIO:
            if len(data) > 64 * 1024:
                raise BufferError('Encoded audio packet exceeds bounded relay capacity')
            # Pause new audio only for severe, measured congestion; normal
            # samples stay byte-identical. Already queued old audio is bounded.
            if self._extra_delay(now) > .500:
                self.audio_dropped += 1
                return
            while self.audio and (len(self.audio) >= 64 or now - self.audio[0].at > MAX_AUDIO_AGE):
                self.audio.popleft()
                self.audio_dropped += 1
            self.audio.append(Message(data, now, 'audio'))
        elif data[0] == STATS:
            # The native protocol sends independent partial updates. Coalescing
            # all of them together would erase Video or Rtt when BrowserRtt
            # arrived in the same burst. Preserve the latest of EACH kind.
            kind = None
            if 3 <= len(data) <= 65538 and int.from_bytes(data[1:3], 'big') == len(data) - 3:
                try:
                    value = json.loads(data[3:])
                    if isinstance(value, dict) and len(value) == 1:
                        kind = next(iter(value))
                except (ValueError, UnicodeError):
                    pass
            if kind in {'Rtt', 'Video', 'BrowserRtt'}:
                self.stats[kind] = Message(data, now, 'stats')
            else:
                self._queue_control(data)  # Unknown/future messages remain intact.
        else:
            self._queue_control(data)
        self.ready.set()

    def consume_echo(self, data: bytes) -> bool:
        if len(data) != 10 or data[:2] != bytes((RTT, PROBE_TYPE)):
            return False
        # Reserved extension messages never leak to the native RTT sequencer.
        if self.pending_probe is None or data != self.pending_probe[0]:
            return True
        now = self.clock()
        self.rtt = max(0.0, now - self.pending_probe[1])
        self.pending_probe = None
        self.first_unanswered_probe_at = None
        self.probe_supported = True
        self.base_rtt = min(self.base_rtt, self.rtt) if self.base_rtt is not None else self.rtt
        self.recent_rtt.append(self.rtt)
        # A genuinely changed route must not cause permanent video suspension.
        # Rebase only after multiple returned probes while video is paused,
        # with stable replies. A missing/stalled echo can never rebase itself.
        if (self.congested and self.paused_at is not None and now - self.paused_at >= 1
                and len(self.recent_rtt) == 4
                and max(self.recent_rtt) - min(self.recent_rtt) < .050):
            self.base_rtt = min(self.recent_rtt)
        self._update_pressure(now)
        self.ready.set()
        return True

    def _extra_delay(self, now):
        if not self.probe_supported or self.base_rtt is None:
            return 0.0
        since = self.first_unanswered_probe_at
        if since is None and self.pending_probe:
            since = self.pending_probe[1]
        elapsed = now - since if since is not None else 0
        return max(0.0, max(self.rtt or 0, elapsed) - self.base_rtt)

    def _update_pressure(self, now):
        extra = self._extra_delay(now)
        if not self.congested and now >= self.resume_grace and extra > .100:
            self.congested = True
            self.paused_at = now
            self.recent_rtt.clear()
            self._discard_video()
        elif (self.congested and self.pending_probe is None
                and self.first_unanswered_probe_at is None and extra < .050):
            self.congested = False
            self.paused_at = None
            self.resume_grace = now + .300

    def next_message(self):
        now = self.clock()
        self._update_pressure(now)
        if self.control:
            message = self.control.popleft()
            self.control_bytes -= len(message.data)
            return message
        if self.stats:
            return self.stats.pop(next(iter(self.stats)))
        while self.audio and now - self.audio[0].at > MAX_AUDIO_AGE:
            self.audio.popleft()
            self.audio_dropped += 1
        if self.audio:
            return self.audio.popleft()
        if self.video and now - self.video[0].at > MAX_VIDEO_AGE:
            self._discard_video()
        if self.video and not self.congested:
            message = self.video.popleft()
            self.video_bytes -= len(message.data)
            return message
        return None

    async def send(self, send_bytes, send_text):
        while not self.closed:
            message = self.next_message()
            if message is None:
                self.ready.clear()
                await self.ready.wait()
                continue
            if message.kind == 'probe':
                self.probe_queued = False
                self.last_probe = self.clock()
                self.pending_probe = (message.data, self.last_probe)
                if self.first_unanswered_probe_at is None:
                    self.first_unanswered_probe_at = self.last_probe
            self.writing = True
            try:
                if isinstance(message.data, str):
                    await send_text(message.data)
                else:
                    await send_bytes(message.data)
            finally:
                self.writing = False

    async def monitor(self, request_idr):
        while not self.closed:
            now = self.clock()
            self._update_pressure(now)
            if self.video and now - self.video[0].at > MAX_VIDEO_AGE:
                self._discard_video()
            if self.pending_probe and now - self.pending_probe[1] >= PROBE_TIMEOUT:
                # Retry with a new sequence. Keep the accumulated delay and wait
                # for a fresh reply before letting dependent video frames through.
                self.pending_probe = None
                self.recent_rtt.clear()
            if (self.active and self.pending_probe is None and not self.probe_queued
                    and now - self.last_probe >= .100):
                self.probe_sequence = (self.probe_sequence + 1) % (1 << 64)
                self._queue_control(struct.pack('>BBQ', RTT, PROBE_TYPE, self.probe_sequence), 'probe')
                self.probe_queued = True
                self.ready.set()
            if (self.active and self.wait_keyframe and not self.congested and not self.writing
                    and now - self.last_idr >= .250):
                await request_idr(bytes((VIDEO, 0)))
                self.last_idr = now
            await asyncio.sleep(.025)

    def close(self):
        self.closed = True
        self.video.clear()
        self.audio.clear()
        self.control.clear()
        self.stats.clear()
        self.pending_probe = None
        self.first_unanswered_probe_at = None
        self.video_bytes = self.control_bytes = 0
        self.ready.set()
