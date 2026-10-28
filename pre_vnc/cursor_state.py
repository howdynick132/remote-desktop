"""Read-only cursor telemetry, sampled only while an authenticated viewer uses it.

No hooks, screenshots, mouse coordinates, process names or system cursor changes.
"""
import ctypes
from ctypes import wintypes


class CursorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hCursor", wintypes.HANDLE), ("position", wintypes.POINT)]


def relative_hint(flags, confined, fullscreen):
    # Windows exposes visibility/confinement, not an application's raw-input intent.
    # Fullscreen+hidden covers games which ClipCursor to the entire single display.
    # CURSOR_SUPPRESSED (touch/pen) must never trigger mouse capture.
    return flags == 0 and (confined or fullscreen)


class CursorSampler:
    def __init__(self):
        self.api = ctypes.WinDLL("user32", use_last_error=True)
        self.api.GetCursorInfo.argtypes = [ctypes.POINTER(CursorInfo)]
        self.api.GetClipCursor.argtypes = [ctypes.POINTER(wintypes.RECT)]
        self.api.GetForegroundWindow.restype = wintypes.HWND
        self.api.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.api.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        self.api.LoadCursorW.restype = wintypes.HANDLE
        shapes = {32512: 'default', 32513: 'text', 32514: 'wait', 32515: 'crosshair',
                  32642: 'nwse-resize', 32643: 'nesw-resize', 32644: 'ew-resize',
                  32645: 'ns-resize', 32646: 'move', 32648: 'not-allowed',
                  32649: 'pointer', 32650: 'progress', 32651: 'help'}
        self.shapes = {self.api.LoadCursorW(None, key): value for key, value in shapes.items()}

    def sample(self):
        info = CursorInfo(); info.cbSize = ctypes.sizeof(info)
        clip, window = wintypes.RECT(), wintypes.RECT()
        if not self.api.GetCursorInfo(ctypes.byref(info)) or not self.api.GetClipCursor(ctypes.byref(clip)):
            return {'available': False, 'relative': False, 'shape': 'default'}
        left, top, width, height = (self.api.GetSystemMetrics(i) for i in (76, 77, 78, 79))
        confined = clip.left > left or clip.top > top or clip.right < left+width or clip.bottom < top+height
        foreground = self.api.GetForegroundWindow()
        fullscreen = bool(foreground and self.api.GetWindowRect(foreground, ctypes.byref(window))
                          and window.left <= left and window.top <= top
                          and window.right >= left+width and window.bottom >= top+height)
        return {'available': True, 'relative': relative_hint(info.flags, confined, fullscreen),
                'shape': self.shapes.get(info.hCursor, 'default')}
