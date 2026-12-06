"""Strictly whitelisted client-reported metrics, not proof of WAN latency."""
import math

FIELDS = {
    'rttMs': 60000, 'videoJitterBufferMs': 60000, 'audioJitterBufferMs': 60000,
    'decodeMs': 60000, 'receiveMbps': 10000, 'lossPercent': 100,
    'receivedFps': 1000, 'presentedFps': 1000, 'freezeDelta': 100000,
    'hostProcessingMs': 60000, 'frameAgeMs': 3600000, 'timerLateMs': 3600000,
    'mediaDriftMs': 3600000,
    'videoPendingFrames': 1000000, 'videoDroppedOutputFrames': 2**53,
    'inputBufferedBytes': 64 * 1024 * 1024,
}
SIGNALS = {'input-backpressure', 'browser-scheduling', 'network-or-receiver',
           'decode-pressure', 'frame-stall', 'media-falling-behind', 'video-output-backpressure'}


def sanitize_health(value):
    if not isinstance(value, dict) or type(value.get('protocol')) is not int or value['protocol'] != 1:
        return {}
    result = {'protocol': 1}
    for key, maximum in FIELDS.items():
        number = value.get(key)
        result[key] = (round(number, 2) if type(number) in (int, float)
                       and 0 <= number <= maximum and math.isfinite(number) else None)
    for key, choices in (('transport', {'webrtc', 'web_socket'}),
                         ('route', {'direct', 'relay'}),
                         ('videoOutput', {'track-generator', 'canvas', 'video-element'})):
        result[key] = value.get(key) if isinstance(value.get(key), str) and value[key] in choices else 'unknown'
    result['visible'] = value.get('visible') is True
    signals = value.get('signals')
    result['signals'] = ([tag for tag in sorted(SIGNALS) if tag in signals]
                         if isinstance(signals, list) and len(signals) <= 10 else [])
    return result
