"""Dependency-free, passive-by-default terminal controls for the detached bridge."""
from __future__ import annotations

import os
import sys
import time


def menu_actions(status):
    phase = (status or {}).get('phase', 'stopped')
    if phase == 'stopping':
        return ['close']
    if phase in {'running', 'starting', 'legacy'}:
        return ['stop', 'restart', 'close']
    return ['start', 'restart', 'close']


def clean(value):
    return ''.join(character for character in str(value) if character.isprintable())


def render(title, status, selected, message=''):
    state = status or {}
    phase = state.get('phase', 'stopped')
    label = {'running': 'ACTIVE', 'legacy': 'ACTIVE', 'starting': 'STARTING',
             'stopping': 'STOPPING'}.get(phase, 'INACTIVE')
    lines = [clean(title), '', 'Status: ' + label,
             'Url: ' + clean(state.get('url') or '--')]
    if state.get('stop_at') and phase in {'running', 'starting'}:
        lines.append('Automatic stop: ' + clean(state['stop_at']).replace('T', ' '))
    if state.get('error'):
        lines.append('Error: ' + clean(state['error']))
    if message:
        lines.extend(['', clean(message)])
    lines.append('')
    for index, action in enumerate(menu_actions(state)):
        lines.append(('  > ' if index == selected else '    ') + action.capitalize())
    lines.extend(['', 'Up/Down + Enter to select. Esc / Q / Ctrl+C to close.',
                  'Close leaves the background bridge running.'])
    return '\n'.join(lines) + '\n'


class Terminal:
    def __init__(self):
        self.saved = None
        self.win_mode = None

    def __enter__(self):
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            self.kernel = ctypes.windll.kernel32
            self.kernel.GetStdHandle.restype = wintypes.HANDLE
            self.kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            self.kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            self.handle = self.kernel.GetStdHandle(-11)
            mode = wintypes.DWORD()
            if self.kernel.GetConsoleMode(self.handle, ctypes.byref(mode)):
                self.win_mode = mode.value
                self.kernel.SetConsoleMode(self.handle, mode.value | 4)
        else:
            import termios
            import tty
            self.fd = sys.stdin.fileno()
            self.saved = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        sys.stdout.write('\033[?1049h\033[?25l')
        sys.stdout.flush()
        return self

    def __exit__(self, *_):
        try:
            sys.stdout.write('\033[?25h\033[?1049l')
            sys.stdout.flush()
        finally:
            if self.saved is not None:
                import termios
                termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
            if self.win_mode is not None:
                self.kernel.SetConsoleMode(self.handle, self.win_mode)

    def draw(self, content):
        sys.stdout.write('\033[H\033[2J' + content)
        sys.stdout.flush()

    def character(self, timeout):
        if os.name == 'nt':
            import msvcrt
            deadline = time.monotonic() + timeout
            while True:
                if msvcrt.kbhit():
                    return msvcrt.getwch()
                if time.monotonic() >= deadline:
                    return None
                time.sleep(.02)
        import select
        if not select.select([self.fd], [], [], timeout)[0]:
            return None
        value = os.read(self.fd, 1)
        if not value:
            return '\x04'
        return value.decode('utf-8', errors='replace')

    def read_key(self, timeout=1):
        key = self.character(timeout)
        if key in {'\x00', '\xe0'}:
            return {'H': 'up', 'P': 'down'}.get(self.character(.1), 'other')
        if key == '\x1b':
            following = self.character(.06)
            if following in {'[', 'O'}:
                return {'A': 'up', 'B': 'down'}.get(self.character(.06), 'other')
            return 'close'
        if key in {'\r', '\n'}:
            return 'enter'
        if key in {'q', 'Q', '\x03', '\x04'}:
            return 'close'
        return {'k': 'up', 'j': 'down'}.get(key, 'other')


def run_menu(title, status, start, stop, *, terminal_factory=Terminal, interactive=None):
    """Read-only until Enter selects Start/Stop/Restart; exit never stops a worker."""
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not interactive:
        print(render(title, status(), 0), end='')
        print('For the arrow-key menu use an interactive terminal (SSH: ssh -t).')
        print('Commands: --start, --stop, --restart, --status. Nothing was started.')
        return
    selected_action = None
    message = ''
    last_frame = None
    try:
        with terminal_factory() as terminal:
            while True:
                current = status()
                actions = menu_actions(current)
                selected = actions.index(selected_action) if selected_action in actions else 0
                selected_action = actions[selected]
                frame = render(title, current, selected, message)
                if frame != last_frame:
                    terminal.draw(frame)
                    last_frame = frame
                key = terminal.read_key(1)
                if key == 'close':
                    return
                if key in {'up', 'down'}:
                    selected_action = actions[(selected + (-1 if key == 'up' else 1)) % len(actions)]
                elif key == 'enter':
                    action = selected_action
                    if action == 'close':
                        return
                    terminal.draw(render(title, current, selected, action.capitalize() + ' in progress...'))
                    last_frame = None
                    try:
                        if action in {'stop', 'restart'}:
                            stop()
                        if action in {'start', 'restart'}:
                            start()
                        message = {'start': 'Started.', 'stop': 'Stopped.', 'restart': 'Restarted.'}[action]
                    except (RuntimeError, OSError) as exc:
                        message = 'Error: ' + str(exc)
                    selected_action = None
    except KeyboardInterrupt:
        pass
