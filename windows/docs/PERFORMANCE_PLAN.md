# Remote Desktop performance and reliability plan

Date: 2026-11-13. Baseline: Windows 0.5.1 (`c7e1a88`). Continued build: 0.5.4.

## Goal and boundaries

Reduce tail latency and recovery time, not just improve an average FPS number.
Keep 1920x1080, 60 FPS target, the configured 20 Mbps video profile, audio,
controller, microphone, cursor controls, Task View, protected-desktop recovery,
fullscreen scaling, the same public URL and the 14:45 host-local cutoff.
No live network impairment, game-setting edits, user-app input, personal desktop
screenshots, blanket driver/network changes, or Mac helper replacement.

The user requested live PC deployment and GitHub publication after verification.
Source stays private; public downloads remain signed/encrypted update assets.

## Actual architecture

Browser input -> pinned Moonlight input serializer -> RTC data channels OR a
multiplexed WebSocket -> Moonlight native streamer -> Sunshine -> Windows input.
Sunshine capture/NVENC -> Moonlight native streamer -> WebRTC video/audio tracks
OR encoded WebSocket packets -> browser decoder -> video/canvas presentation.
The WebSocket path crosses the tunnel, stable Python supervisor and gateway;
direct WebRTC media does not cross those Python media relays. Separate cursor
telemetry is sampled in the Windows console worker and forwarded by WebSocket.
UltraVNC remains the separate protected-desktop/login recovery path.

The host remains prepared across viewer reconnects. That avoids repeated display
preparation, but does not eliminate ICE, encoder session or browser startup.

## Evidence, not assumptions

- Current six-sample host observation: CPU 5-17%, about 14 GB available RAM,
  GPU 5%, encoder 5%, GPU 35 C, adapter errors/discards zero. TCP retransmissions
  were 0-3/s among approximately 1,100-1,600 segments/s. This short observation
  is NOT a measurement during a school-side stall or proof the host is always idle.
- We cannot currently identify the affected school's AP, client thermal load,
  instantaneous path capacity, UDP availability or active transport from the
  host's coarse session status. The user's full WAN stall has not been reproduced.
- The Nov 3 investigation measured variable Mac/router ICMP delays and found
  capture/audio/input queue coupling in the then-installed Mac implementation.
  Those observations are historical, not a current diagnosis of school Wi-Fi.
  A fresh Nov 13 read-only SSH check confirms that the current Mac source still
  has a socket send timeout, blocking `Darwin.write` and `capture.queue.sync`
  input dispatch (lines 61, 72 and 271). No Mac process was restarted or changed.
- Current eight-packet host ICMP samples: router 0-11 ms, public DNS 4-9 ms,
  zero loss in both. These are not the school-to-host media path or a load test.
- Current source has per-stream lifetime-average RTC jitter/decode counters:
  a bad last second can disappear inside a long good session. WSS stats have no
  decoder-independent receive-side network queue-age measurement.
- `StreamInput.onMouseDown` in follow mode sends only the button, not a reliable
  position first. A dropped/coalesced move or different RTC channel ordering can
  make a click act on an old host position. Scaled relative deltas are truncated
  per event, losing subpixel motion instead of preserving its sum.
- Cursor capture currently treats a hidden cursor in any full-screen-sized
  foreground window as game intent. A normal maximized captioned application can
  therefore hide the client pointer when it merely hides its cursor for typing.
  Windows does not expose a universal raw-input intent signal, so this must remain
  an explicitly conservative heuristic, with a manual escape/capture path.
- The pinned stats listener uses a new `bind()` for removal and does not detach
  on disable. Repeat setup can retain callbacks. Reproduce before fixing; do not
  assert it caused the reported school stalls without correlated evidence.
- Existing fixes already bound decoder/audio backlog, discard stale pointer
  motion, coalesce frame bursts and remove hot-path keystroke logging. Re-test
  those rather than stacking duplicate workarounds.

## Prioritized implementation

Expected benefit below is conditional, not a measured WAN speedup.

| Priority | Work | Expected benefit | Complexity / drawback | Gate |
| --- | --- | --- | --- | --- |
| P0 | Recent-window, privacy-safe latency diagnostics | Identify path vs decode vs browser vs host spikes; stop lifetime averages concealing stalls | Low/medium; 1 Hz bounded sampling | Missing data stays unknown; no IP, SDP, key, text or pixels |
| P0 | Reliable click-position ordering and fractional relative movement | Correct clicks after lost motion; accurate small/diagonal movement | Low; one extra position packet on a click only | Actual pinned packet serializer tests, no absolute warps in captured mode |
| P0 | Conservative native cursor intent | Prevent false game capture in ordinary apps | Low; unusual captioned games may require manual capture | Known engine-class exception, explicit confinement retained, escape/blur tests |
| P0 | Stats listener lifecycle fix | Prevent repeated setup from increasing callback work/memory | Low | Fresh/aged/replaced-channel regression and idempotent vendor patch |
| P0 | Latest-position-only congestion recovery | Desktop pointer catches up after drain without replaying thousands of old moves | Low; at most one 9-byte absolute position | Clear on blur/click/teardown; never flush absolute motion into game capture |
| P0 | Bound decoded-video sink writes and retire VideoFrames | Prevent stale decoded output/retained GPU resources when the video sink backpressures | Low/medium; discard intermediate decoded frames only while blocked | One in-flight + one newest pending, native browser presentation and all frames closed |
| P1 | Bound and measure good -> congested -> recovered behavior | Keep stale work from replaying and keys/buttons from sticking | Medium; arbitrary compressed-frame drops corrupt interframes | Actual serializer, actual decoder/presentation and deterministic impairment tests |
| P1 | Protocol-level input generation/state reconciliation and release acknowledgement | Repair lost/very late releases without breaking legitimately held game keys | High; requires native protocol support, not a blanket key timeout | Acknowledged state/connection generation, reconnect tests and game-hold acceptance |
| P1 | Compare WebRTC direct, relayed UDP and WSS at affected locations | Potentially largest gain where WSS reliable-stream queues dominate | Medium/high; TURN hosting cost and access policy | Measure selected route, RTT/loss/jitter/receive rate; no firewall bypass |
| P1 | Quality-preserving transport/recovery selection | Recover from failed media without bouncing displays | Medium; avoid reconnect flapping or disrupting healthy idle desktop | Hysteresis, cooldown, bounded retries, proof from actual presented frames |
| P2 | Opt-in adaptive bitrate with fast reduction/slow recovery | Avoid sustained queue growth when path capacity falls below stream rate | Medium/high; lower bitrate can reduce visual quality | Separate user-selectable policy, quality floor, no silent reduction of current profile |
| P2 | Codec/pipeline experiments: H.264 vs HEVC/AV1; hardware vs software decode | Better compression or reduced decode cost on supported devices | Medium/high; hardware/browser support and startup vary | Same content/quality target, decode p95, text clarity, supported fallback |
| P2 | Encoder/capture pacing and power-state profiling under a game | Address real render/encode contention or bursty delivery | Medium; preset/power changes can affect quality/energy/game FPS | Measure host processing p50/p95, encoder load and frame pacing first |
| P2 | Loss repair, packet pacing/FEC and MTU experiments | Reduce burst loss without unnecessary retransmission delay | Medium/high; FEC/keyframes add bandwidth and may worsen an overloaded link | Trace loss, PLI/NACK and repair time; keep codec dependencies intact |
| P2 | Mac capture/audio/input queue isolation and bounded media freshness | Remove known blocking dependency if still present | High; native rebuild may require TCC reapproval | Inspect fresh version, stage separately; deploy only with Mac-specific approval |
| P3 | Native Moonlight client baseline; dedicated transport/service architecture | Establish best achievable input/media latency outside browser/tunnel overhead | High; friend setup, security and maintenance complexity | A/B evidence must justify a larger rewrite |
| P3 | WebTransport/QUIC or dedicated regional relay prototype | Bound reliable-stream queue coupling on compatible paths | High; browser, tunnel, hosting and network-policy compatibility | Isolated prototype; measure against RTC/TURN before changing architecture |

Initial implementation is the low-risk P0 items, followed by the P1
controlled verification. No transport, codec, resolution, bitrate, FPS or audio
quality change is justified by the current short host sample alone.

An arbitrarily weak/congested link cannot simultaneously guarantee unchanged
image quality, fixed 60 FPS, and low latency. Compare available path capacity to
actual video plus audio/repair/protocol traffic, not a nominal link speed. A relay
can improve reachability but can also add distance, cost and RTT. HTTP/3 on one
tunnel hop alone does not make an application's WebSocket an unreliable video
transport. Do not switch protocols or open ports based on marketing claims.

## Measured implementation results (local, Nov 13)

- Actual pinned input module: the old click had no ordered position; new click
  serializes position then button on the same reliable channel. Captured games
  retain button-only relative behavior; letterbox clicks do not hit old targets.
- 1,000 scaled half-pixel movements: old result `(0, 0)`; new result `(500, -500)`
  for the corresponding positive-X/negative-Y test. No input batching delay added.
- Actual pinned stats module, 40 enable cycles: old one-packet parse count 40,
  new count 1; after disable, retained listeners 40 -> 0. Async stats work is
  bounded to one in-flight update, including peer replacement/teardown failures.
- Live verification exposed a frozen upstream video clock, not proof of a huge
  video delay. The diagnostic now reports unknown for repeated/reset timestamps.
  Pinned Rust source has an inconsistent video header capacity/write layout;
  native packet-clock repair remains a separate compatibility investigation,
  not an unverified claim that it caused the school lag.
- Actual pinned video-generator class with a blocked synthetic writer: 1,000
  offered decoded frames previously caused 1,000 writes/retained frames. The
  fixed class admits one write and retains at most two frames, then emits only
  the newest pending frame. A real Web Streams slow-sink probe with 300 frames
  measured newest-frame waiting about 4,674 ms -> 30 ms. This is an isolated sink
  queue measurement including Windows timer behavior, not a WAN latency claim.
- Real Chrome/Edge generated-video output under a deliberate 500 ms writer
  pause stays at two pending frames, presents 1080p video after recovery, closes
  every offered frame, and retains no old-frame history. Writer rejection and
  repeated cleanup are separately covered.
- Remove synchronous cursor-state storage reads from every video frame; initial
  presentation and existing low-frequency reconciliation handle reconnects,
  while explicit cursor-setting clicks still apply immediately. Old HTML video
  callbacks are cancelled/ignored on replacement; retired canvas commits cannot
  masquerade as current presented frames.
- Congestion test: 10,000 offered absolute positions retain one 9-byte newest
  state, flush once after drain, and do not flush into relative capture or after
  blur/click cancellation. Relative stale motion still drops rather than replaying.
- A 300 ms last-interval receiver-buffer spike after a long good session was
  displayed as 20.28 ms by the old lifetime average; recent-window telemetry
  reports 300 ms. The ring stays at 120 samples after 10,000 simulated intervals.
- Encoded media/frame timestamps also track relative time drift from the best
  observed baseline, so steadily presented but increasingly old WSS video is
  not automatically called healthy. This is not absolute capture-to-photon
  latency; sender/client clock skew can influence long-session drift. Timestamp
  resets and pipeline changes reset the estimate instead of inventing a delay.
- Native cursor policy excludes hidden typing cursors in ordinary captioned
  Chrome/Notepad/app windows, keeps borderless/known-engine and explicit confinement
  support, and retains manual capture and Escape behavior.
- Cursor geometry is sampled under a temporary per-thread physical-DPI API
  context and restored even on failure; this does not change Windows scaling.
  Release stability is checked on the host before network delivery, preventing
  a brief host blip from becoming a client unlock solely because of WAN jitter.
  Host-confirmed release bypasses a second client-side debounce.

These results prove component correctness and bounded work, not a numeric
end-to-end WAN latency improvement. The full school-location fluctuation remains
unreproduced; the new diagnostics make the next episode attributable.

## Deeper continuation: bounded encoded-media recovery (0.5.4)

The previous output fix cannot remove video waiting BEFORE the decoder. The
old gateway awaits each downstream send before reading the native socket. A
slow consumer therefore pushes an ordered backlog into upstream/native/TCP
queues while the browser's decode queue can still look healthy. The official
[upstream report #181](https://github.com/MrCreativ3001/moonlight-web-stream/issues/181)
describes this same class of failure; that report is supporting research, not
proof of this user's school incident.

### Implemented and measured

1. `MediaRelay` reads native media independently from its single outgoing writer.
   It retains at most five compressed video frames / 8 MiB, with an 80 ms local
   queue-age budget; there is at most one additional in-flight write. On overflow
   or expiry it discards the dependency chain and waits for a keyframe, never
   decodes orphaned interframes. IDR requests have a 250 ms cooldown. Normal
   frames are forwarded byte-identically, without intentional pacing delay.
2. Audio has its own 100 ms / 64-packet bound and is not stuck behind queued
   video. Severe measured congestion pauses new audio rather than replaying a
   long old sequence. This can cause a short skip during an overload; neither
   Opus format nor normal PCM/bitrate is altered. Critical control messages and
   native RTT probes are retained. Independent partial stats are coalesced by
   kind, not all into one sample that erases the other fields.
3. Reserved type-1 application RTT echoes cross the actual browser and both
   proxies. Native type-0 RTT is unchanged. This matters because Python proxies
   answer WebSocket PINGs locally: using those PONGs would measure loopback,
   not school-side congestion. Probe overhead is approximately ten small
   request/echo pairs per second, with only one outstanding probe. A legacy
   client that does not echo it produces UNKNOWN, not fabricated good latency.
4. Delay above the best observed RTT by 100 ms suspends new video; recovery
   requires less than 50 ms excess, a fresh keyframe and a 300 ms resume grace.
   Multiple stable returned probes can rebase a genuinely changed route after
   one second. An unanswered probe can never rebase itself or trigger a fake
   recovery. Bytes already inside an OS/tunnel/network buffer cannot be recalled.
5. Actual pinned decoder regressions reproduced two independent bugs: translated
   avcC/hvcC reset did not reset the real `VideoDecoder`, and asynchronous setup
   buffered every decode unit. The new common keyframe gate resets both paths,
   admits at most roughly 80 ms before `decode()`, bounds setup bytes/units,
   drains setup immediately and ignores late setup/output after cleanup. Missing
   translated parameter sets request recovery instead of decoding unconfigured.

### Evidence levels and results

- Controlled executor using the actual pinned parser/decoder class: translated
  reset leaves 99 queued units before, zero after; 10,000 units offered during
  codec discovery retain at most five after. This is an executor model, not
  hardware decoder latency. Normal admitted units and cleanup are also tested.
- Actual H264 encoder -> separate Python process -> real WebSocket -> pinned
  decoder -> canvas, owned 1080p synthetic content only. Two seconds of 50 ms
  per-video-send restriction are followed by three seconds of 16 ms sends.
  The old FIFO still displays 1.30-1.51-second-old frames; the candidate's final
  frame age is 16-82 ms in the recorded runs. These are encode-to-canvas ages in
  the isolated harness, NOT physical input-to-photon or school-WAN measurements.
- Reverse test order / forced translated H264 in Edge confirms the improvement:
  old final age 1,510 ms vs candidate 37 ms; warm p95 6.9 vs 6.8 ms. This guards
  against claiming a codec warm-up advantage as a steady-state speedup.
- Combined real Opus/H264 test: old recovered audio packet-to-decode age 1,282 ms
  vs candidate 0.6 ms, using owned tones, 48 kHz stereo / 128 kbps test audio.
  No audio writer error; RMS approximately 0.141 on both paths. The video quality
  settings are identical (1920x1080 / 60 target / 20 Mbps). Congestion deliberately
  causes keyframe-safe skips instead of an accumulating stale-frame replay.
- Real two-proxy WebSocket integration checks the browser probe, native RTT
  preservation, exact payload identity, authentication/origin gate, teardown and
  non-negotiation of redundant media deflate in a newly started supervisor.
- Real browser output/RTC test: 1,800 offered generated frames are all closed,
  no more than two retained; 94 held H264 packets recover to 30 fresh draws in
  about 500 ms through the translated decoder. This is distinct from relay tests.

### Deployment scope and remaining priorities

P0: ship the verified relay/decoder changes via the same-URL PC update path.
The stable supervisor is immutable during a child-only push, so its new
`compress=False` setting takes effect at the next NORMAL launcher start. Do not
restart the tunnel just to make that small optimization live. The gateway
setting, decoder changes and application-level probes do take effect now.

P1: correlate a real school stall with the new relay/receiver metrics and compare
direct RTC vs WSS at the affected locations. The school AP/path and browser
scheduling/thermal conditions remain unmeasured; do not label a network theory
as the incident's proven cause. A healthy point-in-time GPU/CPU sample is not
proof that game render/encode contention never occurs.

P2: evaluate upstream v3.0.1 in a separate migration. It fixes native framing and
adds delay control, but also replaces the native transport library, removes the
separate streamer executable, bundles a new WASM/frontend, changes API/config
and certificate compatibility. A blind binary replacement would risk pairing,
input, capture and recovery. The release was inspected/hash-verified but is NOT
installed. Its native WS PING-based delay control would also need transparent
end-to-end handling through our two proxies. Current application-level echoes
avoid that compatibility trap without changing native pairing or transport.

P2/P3: TURN/UDP, codec and regional-relay comparisons remain gated on real-path
evidence and any required hosting/access choices. A sustainably sub-20-Mbps path
cannot guarantee unchanged image quality, every 60-Hz frame and low latency
simultaneously. No silent bitrate/resolution/FPS/audio reduction was introduced.
Mac remains separate and unchanged; no game settings, display rescue or cutoff
policy is part of this optimization.

## Measurement design

1. Sample current path at good and bad school locations: actual transport,
   recent RTT, packet loss, jitter-buffer residence, decode ms/frame, receive
   Mbps, delivered/presented frames, browser scheduling delay and input buffers.
   RTC cumulative counters must be differenced over the same report identity and
   time interval. A counter reset, new peer/SSRC or absent API yields unknown,
   not zero or a spike. Report audio and video separately.
2. Retain only a bounded in-memory numeric timeline. Forward a whitelisted coarse
   summary on the existing authenticated owner heartbeat so a later diagnosis
   can see a reported stall without opening another viewer. Reject stale viewers
   and clear the live summary when ownership ends. A bounded local numeric
   history is explicitly marked inactive after detach, so a stall can still be
   investigated without confusing it with current state. Do not log raw RTC
   reports or input.
3. Correlate a lag episode with host load/encoder time, presentation age and
   network counters. High RTT/loss suggests path trouble; high decode time with
   low RTT suggests client pressure; neither alone proves a root cause.
4. Do not label RTT/2, FPS, a PID or a healthy endpoint as glass-to-glass latency.
   True input-to-photon requires a controlled timestamped owned test surface and
   presentation observation; WAN acceptance ultimately needs the real client.

## Verification matrix and release gates

- Pure policy: clean, jittery, congested, stalled, recovered, background/focus,
  changed peer, counter reset, missing fields, 60-second and aged sessions.
- Input: actual pinned serializer; move absent/dropped before click; letterbox
  edges; negative/fractional relative motion; captured-mode no absolute warps;
  key/button releases and scroll retained during motion congestion.
- Lifecycle: repeated setup/disable/enable/channel replacement; no callback or
  renderer/audio-resource growth, no retired stream events, idempotent patches.
- Browser: owned synthetic desktop UI at desktop/mobile sizes; cursor options,
  capture refusal/Escape/blur/reconnect; console health; no user app interaction.
- Media: owned synthetic 1080p decoded/presented video with deliberate local
  delivery stall and recovery. Record p50/p95/gaps and distinguish this from
  installed-host capture or a school WAN test. Existing actual installed decoder
  and audio patch tests remain mandatory.
- Full Python/Node/setup suite and extracted signed/encrypted package checks;
  owner-only source and anonymous legacy-ZIP update preservation checks.
- Live PC push: same supervisor/tunnel URL and cutoff, independent display
  restoration intact, new revision served. Do not replace the active viewer to
  claim decoded-media verification. Roll back to immutable known-good gateway if
  deployment fails; retain original native recovery process until it restores.
- Publish only after local gates pass. Check CI and download/decrypt the actual
  published update using an owned older installation. Clearly state remaining
  real-client, game/anti-cheat, macOS and network-location test limits.

## Research references

- [W3C WebRTC statistics](https://www.w3.org/TR/webrtc-stats/): cumulative counter
  semantics, jitter-buffer/decode measurements, candidate-pair RTT and rates.
- [WebSocket bufferedAmount](https://developer.mozilla.org/en-US/docs/Web/API/WebSocket/bufferedAmount)
  and [RTC data channel buffering](https://developer.mozilla.org/en-US/docs/Web/API/RTCDataChannel/bufferedAmount):
  application-visible queued bytes, not an end-to-end latency measurement.
- [WebRTC data channel considerations](https://developer.mozilla.org/en-US/docs/Web/API/WebRTC_API/Using_data_channels):
  delivery ordering and head-of-line implications; reliable releases must remain reliable.
- [WebCodecs](https://www.w3.org/TR/webcodecs/): low-latency decode is a hint;
  hardware acceleration is not a universal latency guarantee.
- [Sunshine configuration](https://docs.lizardbyte.dev/projects/sunshine/latest/md_docs_2configuration.html):
  preset/latency/quality and frame-size/buffering tradeoffs. Match options to the
  pinned release before applying any configuration experiment.
- [Pinned Sunshine input implementation](https://raw.githubusercontent.com/LizardByte/Sunshine/v2026.914.233613/src/input.cpp):
  current host cursor shortcut is a toggle, not an acknowledged set-state API.
- [Pinned Moonlight WebSocket packet builder](https://raw.githubusercontent.com/MrCreativ3001/moonlight-web-stream/cd9d03cbf9a42b394f7b72a733a2f39cb5f0edd8/streamer/src/transport/web_socket/mod.rs)
  and [its bounded byte buffer](https://raw.githubusercontent.com/MrCreativ3001/moonlight-web-stream/cd9d03cbf9a42b394f7b72a733a2f39cb5f0edd8/streamer/src/buffer.rs):
  a frozen or unsupported timestamp must not become a fabricated end-to-end
  freshness number. Do not rewrite native packet framing without binary/protocol
  compatibility and real-client regression proof.
- [Windows GetWindowRect](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-getwindowrect)
  and [desktop duplication pointer composition](https://learn.microsoft.com/en-us/windows/win32/direct3ddxgi/desktop-dup-api):
  DPI virtualization must not mix geometry spaces. A cursor already drawn into
  application pixels cannot universally be removed by an OS-pointer composition
  toggle. Custom cursor shapes/acknowledged host-hide state need a separate
  protocol improvement; do not label an emitted shortcut as verified composition.
- [RFC 8290](https://www.rfc-editor.org/rfc/rfc8290.html): excessive network queues
  can hurt responsiveness even when a link has high nominal speed. Router queue
  management is a separate, permission-gated network project, not a hidden fix.
- [Upstream v3.0.1 delay controller](https://raw.githubusercontent.com/MrCreativ3001/moonlight-web-stream/v3.0.1/src/api/stream/web_socket/delay_controller.rs)
  and [release](https://github.com/MrCreativ3001/moonlight-web-stream/releases/tag/v3.0.1):
  congestion thresholds, keyframe recovery and migration differences inspected
  before choosing the narrower compatibility-preserving relay implementation.
- [aiohttp WebSocket reference](https://docs.aiohttp.org/en/stable/web_reference.html):
  compression negotiation, send backpressure and control-frame autoping behavior.
