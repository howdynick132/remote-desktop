"""Dependency-free, passive-by-default terminal controls for the detached bridge."""
from __future__ import annotations

import os
import shutil
import sys
import textwrap
import time
import threading
from collections import deque


class StatusMonitor:
    """Slow IPC/HTTP probes must never run between a keypress and its redraw."""
    def __init__(self, read, interval=1):
        self.read, self.interval = read, interval
        self.lock, self.done = threading.Lock(), threading.Event()
        self.state = read()
        self.thread = threading.Thread(target=self._poll, daemon=True)
        self.thread.start()

    def _poll(self):
        while not self.done.wait(self.interval):
            try:
                self.refresh()
            except (RuntimeError, OSError):
                pass  # Keep last observation; actions still perform their own checks.

    def refresh(self):
        value = self.read()
        with self.lock:
            self.state = value

    def get(self):
        with self.lock:
            return dict(self.state) if self.state else None

    def close(self):
        self.done.set()  # Do not join a thread blocked in a status probe on exit.


def menu_actions(status, with_update=False):
    phase = (status or {}).get('phase', 'stopped')
    if phase == 'stopping':
        return ['close']
    if phase in {'running', 'starting', 'legacy'}:
        return ['stop', 'restart'] + (['update'] if with_update else []) + ['close']
    return ['start', 'restart'] + (['update'] if with_update else []) + ['close']


def clean(value):
    return ''.join(character for character in str(value) if character.isprintable())


def update_bar(completed, label, *, transfer=None):
    """Four stage checkpoints; only package downloads have byte-level progress."""
    width = 24
    fraction = 0
    detail = ''
    if transfer is not None:
        received, total = transfer
        fraction = min(received / total, 1)
        detail = f' ({int(fraction * 100)}% downloaded)'
    filled = int((completed + fraction) * width / 4)
    bar = '#' * filled + '-' * (width - filled)
    return f'Update [{bar}] {clean(label)}{detail}'


def render(title, status, selected, message='', with_update=False, *, updating=False):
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
    for index, action in enumerate(menu_actions(state, with_update)):
        lines.append(('  > ' if index == selected else '    ') + action.capitalize())
    if updating:
        lines.extend(['', 'Menu controls resume when the update finishes.'])
    else:
        lines.extend(['', 'Up/Down + Enter to select. Esc / Q / Ctrl+C to close.',
                      'Close leaves the background bridge running.'])
    return '\n'.join(lines) + '\n'


class Terminal:
    def __init__(self):
        self.saved = None
        self.win_mode = None
        self.input_mode = None
        self.previous_lines = None

    def __enter__(self):
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            self.kernel = ctypes.windll.kernel32
            self.kernel.GetStdHandle.restype = wintypes.HANDLE
            self.kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            self.kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            self.kernel.FlushConsoleInputBuffer.argtypes = [wintypes.HANDLE]
            self.handle = self.kernel.GetStdHandle(-11)
            mode = wintypes.DWORD()
            if self.kernel.GetConsoleMode(self.handle, ctypes.byref(mode)):
                self.win_mode = mode.value
                self.kernel.SetConsoleMode(self.handle, mode.value | 4)
            self.input_handle = self.kernel.GetStdHandle(-10)
            if self.kernel.GetConsoleMode(self.input_handle, ctypes.byref(mode)):
                self.input_mode = mode.value
                self.kernel.SetConsoleMode(self.input_handle, (mode.value & ~(2 | 4 | 0x40)) | 0x80)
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
            if self.input_mode is not None:
                self.kernel.SetConsoleMode(self.input_handle, self.input_mode)

    def draw(self, content):
        # Keep the diff renderer's row numbers correct on narrow SSH terminals.
        width = max(1, shutil.get_terminal_size().columns - 1)
        lines = [row for line in content.splitlines()
                 for row in (textwrap.wrap(line, width) if len(line) > width else [line])]
        if self.previous_lines is None:
            output = '\033[H\033[2J' + '\n'.join(lines) + '\n'
        else:
            output = ''.join(f'\033[{i+1};1H\033[2K' + line
                for i, line in enumerate(lines + [''] * max(0, len(self.previous_lines)-len(lines)))
                if i >= len(self.previous_lines) or line != self.previous_lines[i])
        self.previous_lines = lines
        sys.stdout.write(output)
        sys.stdout.flush()

    def discard_input(self):
        # Keystrokes typed while the update screen is busy must not start,
        # stop, or close anything when the menu comes back.
        if self.input_mode is not None:
            self.kernel.FlushConsoleInputBuffer(self.input_handle)
        elif self.saved is not None:
            import termios
            termios.tcflush(self.fd, termios.TCIFLUSH)

    def character(self, timeout):
        if os.name == 'nt':
            import msvcrt
            deadline = time.monotonic() + timeout
            while True:
                if msvcrt.kbhit():
                    return msvcrt.getwch()
                if time.monotonic() >= deadline:
                    return None
                time.sleep(.005)
        import select
        if not select.select([self.fd], [], [], timeout)[0]:
            return None
        value = os.read(self.fd, 1)
        if not value:
            return '\x04'
        return value.decode('utf-8', errors='replace')

    def scan_code(self):
        if os.name == 'nt':
            import msvcrt
            # getwch stores the second part of a special key in CRT state;
            # kbhit may be false even though that scan code is already pending.
            return msvcrt.getwch()
        return self.character(.1)

    def read_key(self, timeout=1):
        key = self.character(timeout)
        if key in {'\x00', '\xe0'}:
            return {'H': 'up', 'P': 'down'}.get(self.scan_code(), 'other')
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


def dependency_update_screen(title, install, *, terminal_factory=Terminal):
    """Draw in the same SSH terminal without keeping application DLLs loaded."""
    tail = deque(maxlen=5)
    line = ''
    try:
        with terminal_factory() as terminal:
            def draw():
                terminal.draw('\n'.join([title, '', line, '', *tail]) + '\n')

            def progress(completed, label):
                nonlocal line
                line = update_bar(completed, label)
                draw()

            def output(value):
                value = clean(value).strip()
                if value:
                    tail.append(value[:240])
                    draw()

            try:
                install(progress=progress, output=output)
                progress(4, 'Dependencies verified. Reopening the menu...')
            finally:
                terminal.discard_input()
    except (RuntimeError, OSError):
        # The alternate screen is gone on failure; retain useful setup output.
        for value in tail:
            print(value, file=sys.stderr, flush=True)
        raise


def run_menu(title, status, start, stop, *, update=None, message='', terminal_factory=Terminal, interactive=None):
    """Read-only until Enter selects Start/Stop/Restart; exit never stops a worker."""
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not interactive:
        print(render(title, status(), 0, message, with_update=update is not None), end='')
        print('For the arrow-key menu use an interactive terminal (SSH: ssh -t).')
        print('Commands: --start, --stop, --restart, --status. Nothing was started.')
        return
    selected_action = None
    last_frame = None
    monitor = StatusMonitor(status)
    try:
        with terminal_factory() as terminal:
            while True:
                current = monitor.get()
                actions = menu_actions(current, update is not None)
                selected = actions.index(selected_action) if selected_action in actions else 0
                selected_action = actions[selected]
                frame = render(title, current, selected, message, update is not None)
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
                    progress_frame = None

                    def draw_progress(completed, label, *, transfer=None):
                        nonlocal progress_frame
                        frame = render(title, monitor.get(), selected,
                                       update_bar(completed, label, transfer=transfer), True, updating=True)
                        if frame != progress_frame:
                            terminal.draw(frame)
                            progress_frame = frame

                    if action == 'update':
                        draw_progress(0, 'Checking bridge and release')
                    else:
                        terminal.draw(render(title, current, selected, action.capitalize() + ' in progress...', update is not None))
                    last_frame = None
                    try:
                        if action in {'stop', 'restart'}:
                            stop()
                        if action in {'start', 'restart'}:
                            start()
                        if action == 'update':
                            message = update_bar(4, update(draw_progress))
                        else:
                            message = {'start': 'Started.', 'stop': 'Stopped.', 'restart': 'Restarted.'}[action]
                    except (RuntimeError, OSError) as exc:
                        message = 'Error: ' + str(exc)
                    finally:
                        if action == 'update':
                            terminal.discard_input()
                    selected_action = None
                    monitor.refresh()
    except KeyboardInterrupt:
        pass
    finally:
        monitor.close()
