"""Live mono PCM into an explicitly identified virtual cable, never speakers.

No recording, files, default-device changes, dependencies or audio hooks.
Browser format: signed little-endian PCM16, 48kHz, 20ms (1920 bytes).
"""
from __future__ import annotations

import ctypes as c
import os

FRAME_BYTES = 1920
MAX_PENDING = 5


class WaveFormat(c.Structure):
    _pack_ = 2
    _fields_ = [('tag', c.c_uint16), ('channels', c.c_uint16),
                ('rate', c.c_uint32), ('bytes_sec', c.c_uint32),
                ('align', c.c_uint16), ('bits', c.c_uint16), ('extra', c.c_uint16)]


class WaveHeader(c.Structure):
    _fields_ = [('data', c.c_void_p), ('length', c.c_uint32), ('recorded', c.c_uint32),
                ('user', c.c_size_t), ('flags', c.c_uint32), ('loops', c.c_uint32),
                ('next', c.c_void_p), ('reserved', c.c_size_t)]


class WaveCaps(c.Structure):
    _fields_ = [('manufacturer', c.c_uint16), ('product', c.c_uint16),
                ('version', c.c_uint32), ('name', c.c_wchar * 32),
                ('formats', c.c_uint32), ('channels', c.c_uint16),
                ('reserved', c.c_uint16), ('support', c.c_uint32)]


def cable_device(names):
    # Never fall back to WAVE_MAPPER/default speakers, or select an unrelated
    # mixer/monitor. Truncated legacy WinMM names still include this prefix.
    matches = [index for index, name in names if name.startswith('CABLE Input (VB-Audio')]
    if len(matches) != 1:
        raise RuntimeError('One active VB-CABLE Input is required; select CABLE Output in the remote app')
    return matches[0]


class CableOutput:
    def __init__(self):
        if os.name != 'nt':
            raise RuntimeError('Microphone forwarding requires Windows and VB-CABLE')
        self.api = c.WinDLL('winmm')
        self.handle = c.c_void_p()
        self.pending = []
        self.api.waveOutGetDevCapsW.argtypes = [c.c_size_t, c.POINTER(WaveCaps), c.c_uint]
        self.api.waveOutOpen.argtypes = [c.POINTER(c.c_void_p), c.c_uint,
                                       c.POINTER(WaveFormat), c.c_size_t, c.c_size_t, c.c_uint]
        for name in ('waveOutPrepareHeader', 'waveOutWrite', 'waveOutUnprepareHeader'):
            getattr(self.api, name).argtypes = [c.c_void_p, c.POINTER(WaveHeader), c.c_uint]
        self.api.waveOutReset.argtypes = [c.c_void_p]
        self.api.waveOutClose.argtypes = [c.c_void_p]
        devices = []
        for index in range(self.api.waveOutGetNumDevs()):
            caps = WaveCaps()
            if not self.api.waveOutGetDevCapsW(index, c.byref(caps), c.sizeof(caps)):
                devices.append((index, caps.name))
        device = cable_device(devices)
        fmt = WaveFormat(1, 1, 48000, 96000, 2, 16, 0)
        self.check(self.api.waveOutOpen(c.byref(self.handle), device, c.byref(fmt), 0, 0, 0))

    @staticmethod
    def check(result):
        if result:
            raise RuntimeError(f'Virtual microphone audio device error ({result})')

    def write(self, pcm):
        if len(pcm) != FRAME_BYTES:
            raise ValueError('Expected one 20ms PCM16 frame')
        keep = []
        for header, buffer in self.pending:
            if header.flags & 1:  # WHDR_DONE: driver no longer uses this memory.
                self.check(self.api.waveOutUnprepareHeader(self.handle, c.byref(header), c.sizeof(header)))
            else:
                keep.append((header, buffer))
        self.pending = keep
        if len(keep) >= MAX_PENDING:
            return False  # Bound latency/memory; never build an audio backlog.
        buffer = c.create_string_buffer(pcm)
        header = WaveHeader(c.cast(buffer, c.c_void_p), len(pcm), 0, 0, 0, 0, None, 0)
        self.check(self.api.waveOutPrepareHeader(self.handle, c.byref(header), c.sizeof(header)))
        self.pending.append((header, buffer))
        self.check(self.api.waveOutWrite(self.handle, c.byref(header), c.sizeof(header)))
        return True

    def close(self):
        if self.handle:
            self.api.waveOutReset(self.handle)
            for header, _ in self.pending:
                self.api.waveOutUnprepareHeader(self.handle, c.byref(header), c.sizeof(header))
            self.pending.clear()
            self.api.waveOutClose(self.handle)
            self.handle = c.c_void_p()
