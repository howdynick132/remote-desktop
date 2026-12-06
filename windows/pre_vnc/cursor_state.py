"""Read-only cursor telemetry, sampled only while an authenticated viewer uses it.

No hooks, screenshots, mouse coordinates, process names or system cursor changes.
"""
import ctypes
import time
from ctypes import wintypes


class CursorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hCursor", wintypes.HANDLE), ("position", wintypes.POINT)]


def relative_hint(flags, confined, fullscreen):
    # Windows exposes visibility/confinement, not an application's raw-input intent.
    # Fullscreen+hidden covers games which ClipCursor to the entire single display.
    # CURSOR_SUPPRESSED (touch/pen) must never trigger mouse capture.
    return flags == 0 and (confined or fullscreen)


def game_like_window(window_class, style):
    """No process/title inspection. Hidden typing cursors aren't raw-input intent."""
    if not window_class or window_class in {'Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'}:
        return False
    return not (style & 0x00C00000) or window_class in {'UnrealWindow', 'UnityWndClass'}


class CaptureStability:
    """Debounce release at the source, before WAN jitter can stretch a blip."""
    def __init__(self, now=time.monotonic):
        self.now = now
        self.relative = False
        self.release_at = None

    def observe(self, relative):
        if relative:
            self.relative, self.release_at = True, None
        elif self.relative:
            if self.release_at is None:
                self.release_at = self.now()
            if self.now() - self.release_at >= .15:
                self.relative, self.release_at = False, None
        return self.relative


class CursorSampler:
    def __init__(self):
        self.api = ctypes.WinDLL("user32", use_last_error=True)
        self.api.GetCursorInfo.argtypes = [ctypes.POINTER(CursorInfo)]
        self.api.GetClipCursor.argtypes = [ctypes.POINTER(wintypes.RECT)]
        self.api.GetForegroundWindow.restype = wintypes.HWND
        self.api.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.api.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.api.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        self.set_dpi = getattr(self.api, 'SetThreadDpiAwarenessContext', None)
        if self.set_dpi:
            self.set_dpi.argtypes = [wintypes.HANDLE]
            self.set_dpi.restype = wintypes.HANDLE
        self.stability = CaptureStability()
        self.api.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        self.api.LoadCursorW.restype = wintypes.HANDLE
        shapes = {32512: 'default', 32513: 'text', 32514: 'wait', 32515: 'crosshair',
                  32642: 'nwse-resize', 32643: 'nesw-resize', 32644: 'ew-resize',
                  32645: 'ns-resize', 32646: 'move', 32648: 'not-allowed',
                  32649: 'pointer', 32650: 'progress', 32651: 'help'}
        self.shapes = {self.api.LoadCursorW(None, key): value for key, value in shapes.items()}

    def sample(self):
        # GetWindowRect is DPI-virtualized. Compare all geometry in the same
        # physical coordinate space, restoring ONLY this thread's API context.
        # This does not change Windows scaling, another process, or a display.
        previous = self.set_dpi(ctypes.c_void_p(-4)) if self.set_dpi else None
        try:
            return self._sample()
        finally:
            if previous:
                self.set_dpi(previous)

    def _sample(self):
        info = CursorInfo()
        info.cbSize = ctypes.sizeof(info)
        clip, window = wintypes.RECT(), wintypes.RECT()
        if not self.api.GetCursorInfo(ctypes.byref(info)) or not self.api.GetClipCursor(ctypes.byref(clip)):
            return {'available': False, 'relative': False, 'shape': 'default'}
        left, top, width, height = (self.api.GetSystemMetrics(i) for i in (76, 77, 78, 79))
        confined = clip.left > left or clip.top > top or clip.right < left+width or clip.bottom < top+height
        foreground = self.api.GetForegroundWindow()
        name = ctypes.create_unicode_buffer(128)
        if foreground:
            self.api.GetClassNameW(foreground, name, len(name))
        game_like = bool(foreground and game_like_window(name.value, self.api.GetWindowLongW(foreground, -16)))
        fullscreen = bool(foreground and self.api.GetWindowRect(foreground, ctypes.byref(window))
                          and window.left <= left and window.top <= top
                          and window.right >= left+width and window.bottom >= top+height)
        relative = self.stability.observe(relative_hint(info.flags, confined, fullscreen and game_like))
        return {'available': True, 'relative': relative, 'releaseStable': not relative,
                'shape': self.shapes.get(info.hCursor, 'default')}
