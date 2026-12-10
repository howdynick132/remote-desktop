"""Dependency-free, passive-by-default terminal controls for the detached bridge."""
from __future__ import annotations

import os
import re
import shutil
import sys
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from functools import partial
from urllib.parse import urlsplit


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


def menu_actions(status, with_update=False, with_settings=False):
    phase = (status or {}).get('phase', 'stopped')
    if phase == 'stopping':
        return ['close']
    primary = 'stop' if phase in {'running', 'starting', 'legacy'} else 'start'
    return ([primary, 'restart'] + (['update'] if with_update else [])
            + (['settings'] if with_settings else []) + ['close'])


def clean(value):
    return ''.join(character for character in ANSI.sub('', str(value)) if character.isprintable())


ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
SHARED_SCREEN = 'PREVNC_PARENT_TERMINAL_SCREEN'
PALETTE = {
    'title': '1;97', 'muted': '90', 'text': '97', 'link': '94',
    'action': '97;48;2;32;43;57',
    'focus': '1;38;2;13;32;48;48;2;117;226;197', 'key': '1;96', 'busy': '1;93',
    'success': '1;92', 'error': '1;91', 'track': '90', 'fill': '96',
}
PHASES = {
    'running': ('Active', 'success'), 'legacy': ('Active', 'success'),
    'stopped': ('Inactive', 'muted'), 'failed': ('Failed', 'error'),
    'starting': ('Starting', 'busy'), 'stopping': ('Stopping', 'busy'),
    'restarting': ('Restarting', 'busy'), 'updating': ('Updating', 'busy'),
    'installing': ('Installing', 'busy'),
}
BUSY_PHASE = {'start': 'starting', 'stop': 'stopping', 'restart': 'restarting', 'update': 'updating'}


def cell_width(value):
    return sum(0 if unicodedata.combining(char) else
               2 if unicodedata.east_asian_width(char) in {'F', 'W'} else 1
               for char in ANSI.sub('', value))


def wrap_cells(value, width):
    """Wrap text and URLs without replacing or losing characters."""
    if not value:
        return ['']
    rows, start, used = [], 0, 0
    for index, char in enumerate(value):
        cells = cell_width(char)
        if used + cells > width and index > start:
            rows.append(value[start:index])
            start, used = index, 0
        used += cells
    rows.append(value[start:])
    return rows


def short(value, width):
    if cell_width(value) <= width:
        return value
    if width <= 1:
        return '~'
    prefix = wrap_cells(value, width - 1)[0]
    return (prefix if cell_width(prefix) < width else '') + '~'


def paint(value, style, color):
    return f'\x1b[{PALETTE[style]}m{value}\x1b[0m' if color and value else value


def centered(value, width):
    return ' ' * max(0, (width - cell_width(value)) // 2) + value


def action_strip(actions, selected, width, *, color, glyphs, update_available, labels=None):
    names = labels or ['Exit' if action == 'close' else action.capitalize() for action in actions]
    roomy_width = sum(len(name) + 4 for name in names) + 2 * (len(names) - 1)
    pad, gap = ('  ', '  ') if roomy_width <= width else (' ', ' ')
    buttons = []
    for index, name in enumerate(names):
        if color:
            buttons.append(paint(f'{pad}{name}{pad}', 'focus' if index == selected else 'action', color))
        elif index == selected:
            buttons.append(f'{pad[:-1]}[{name}]{pad[:-1]}')
        else:
            buttons.append(f'{pad}{name}{pad}')
    row = gap.join(buttons)
    notice = ''
    if update_available and 'update' in actions:
        star = '★' if glyphs else '*'
        notice = f'{star} New update available'
        if cell_width(notice) > width:
            notice = short(f'{star} Update available', width)

    if cell_width(row) <= width:
        if notice:
            index = actions.index('update')
            strip_left = (width - cell_width(row)) // 2
            button_center = (strip_left + sum(cell_width(button) + len(gap) for button in buttons[:index])
                             + cell_width(buttons[index]) // 2)
            notice_width = cell_width(notice)
            left = max(0, min(width - notice_width, button_center - notice_width // 2))
            notice = ' ' * left + paint(notice, 'busy', color)
        return centered(row, width), notice

    name = short(names[selected], max(1, width - 6))
    if width < 3:
        return centered(name, width), ''
    chosen = paint(f' {name} ', 'focus', color) if color else f'[{name}]'
    left, right = ('←', '→') if glyphs else ('<', '>')
    row = f'{left} {chosen} {right}' if cell_width(chosen) + 4 <= width else chosen
    return centered(row, width), centered(paint(notice, 'busy', color), width) if notice else ''


def duration(seconds):
    seconds = max(0, int(seconds + .5))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}h {minutes:02}m' if hours else f'{minutes}:{seconds:02}' if minutes else f'{seconds}s'


@dataclass
class Progress:
    step: int
    label: str
    transfer: tuple | None = None
    unit: str = 'bytes'
    sampled_at: float | None = None
    rate: float | None = None

    def report(self, step, label, transfer, unit, now):
        if transfer and transfer[1] > 0:
            received, total = transfer
            previous = self.transfer if self.unit == unit else None
            if previous is None or self.sampled_at is None or total != previous[1] or received < previous[0]:
                self.sampled_at, self.rate = now, None
            else:
                elapsed = now - self.sampled_at
                if received > previous[0] and elapsed > 0:
                    rate = (received - previous[0]) / elapsed
                    self.rate = rate if self.rate is None else .25 * rate + .75 * self.rate
                    self.sampled_at = now
        else:
            transfer = None
        self.step, self.label, self.transfer, self.unit = step, clean(label), transfer, unit

    def rows(self, width, *, color, glyphs):
        width = max(1, width)
        solid, empty = ('█', '░') if glyphs else ('=', '-')
        styled = partial(paint, color=color)
        details = []
        if self.transfer:
            received, total = self.transfer
            fraction = max(0, min(1, received / total))
            facts = [f'{int(fraction * 100)}%']
            if self.unit == 'bytes':
                facts.append(f'{received / 2**20:.1f} / {total / 2**20:.1f} MiB')
                if self.rate and fraction < 1:
                    facts.append(f'{self.rate / 2**20:.1f} MiB/s')
            else:
                facts.append(f'{received:,} / {total:,} objects')
            if fraction < 1 and self.rate:
                remaining = duration(max(1, (total - received) / self.rate))
                facts.append(f'ETA {remaining}')
            details.extend(styled(row, 'muted') for row in wrap_cells('  |  '.join(facts), width))
        else:
            fraction = max(0, min(1, self.step / 4))
            details.append(styled(short(f'{self.step} / 4 stages complete', width), 'muted'))
        filled = int(fraction * width)
        return [styled(solid * filled, 'fill') + styled(empty * (width - filled), 'track'), *details]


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


def render_header(title, phase, panel, *, color, glyphs, busy=None, frame=0):
    styled = partial(paint, color=color)
    label, style = PHASES.get(busy or phase, PHASES['stopped'])
    if busy or style == 'busy':
        spinner = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏' if glyphs else '|/-\\'
        indicator = spinner[frame % len(spinner)] + ' '
    else:
        indicator = '● ' if glyphs and style in {'success', 'error'} else ''

    heading = clean(title)
    status_text = indicator + label
    spare = panel - cell_width(heading) - cell_width(status_text)
    if spare >= 3:
        header = [styled(heading, 'title') + ' ' * spare + styled(status_text, style)]
    else:
        header = [styled(short(heading, panel), 'title'), styled(short(status_text, panel), style)]
    return header


def render(title, status, selected, message='', with_update=False, *, with_settings=False, size=(84, 26),
           color=False, glyphs=True, busy=None, progress=None, note='', error=None,
           elapsed=0, frame=0, update_available=False):
    state = status or {}
    width, height = max(1, size[0] - 1), max(1, size[1])
    panel = min(68, width)
    styled = partial(paint, color=color)
    align = partial(centered, width=panel)
    header = render_header(title, state.get('phase'), panel, color=color,
                           glyphs=glyphs, busy=busy, frame=frame)

    url = clean(state.get('url') or ('Original terminal' if state.get('phase') == 'legacy'
                                     else ('—' if glyphs else '-')))
    url_style = 'link' if state.get('url') else 'muted'
    prefix = 'URL' + ' ' * (10 if panel >= 48 else 2)
    if cell_width(prefix + url) <= panel:
        address = [styled(prefix, 'muted') + styled(url, url_style)]
    else:
        address = [styled(short('URL', panel), 'muted'),
                   *[styled(row, url_style) for row in wrap_cells(url, panel)]]

    actions = []
    update_notice = ''
    if busy:
        activity = progress.label if progress else clean(message)
        notes = [align(styled(row, 'text')) for row in wrap_cells(activity, panel)[:2] if row]
        if progress:
            bar_width = min(panel, 54)
            notes.extend(align(row) for row in progress.rows(bar_width, color=color, glyphs=glyphs))
        if note and note != activity:
            notes.append(align(styled(short(note, panel), 'muted')))
        controls = [align(styled(short(f'Elapsed {duration(elapsed)}', panel), 'muted'))]
    else:
        issue = clean(error or state.get('error') or '')
        detail = issue or clean(message)
        notes = [align(styled(row, 'error' if issue else 'success'))
                 for row in wrap_cells(('Error  ' if issue else '') + detail, panel)[:3] if row]
        action_row, update_notice = action_strip(menu_actions(state, with_update, with_settings), selected, panel,
                                                 color=color, glyphs=glyphs,
                                                 update_available=update_available)
        actions = [action_row]
        directions = '← →' if glyphs else 'Left / Right'
        move = styled(directions, 'key') + ' Move'
        shortcuts = styled('Enter', 'key') + ' Select   ' + styled('Esc', 'key') + ' Close menu'
        hints = move + '     ' + shortcuts
        if cell_width(hints) <= panel:
            controls = [align(hints)]
        else:
            compact = directions + '  Enter  Esc'
            if cell_width(compact) > panel:
                compact = '←→ ↵ Esc' if glyphs else '< > Enter'
            controls = [align(styled(short(compact, panel), 'key'))]

    rows = [*header, '', *address, '', *notes, *actions, update_notice, *controls]
    if len(rows) > height:
        rows = [*header, *address, *notes, *actions, update_notice, *controls]
    if len(rows) > height:
        footer = actions + controls if height >= len(header) + len(actions) + 2 else []
        if actions and footer and height >= len(header) + len(actions) + 4:
            footer = [*actions, update_notice, *controls]
        rows = [*rows[:height - len(footer)], *footer]
    offset = ' ' * max(0, (width - panel) // 2)
    top = max(0, (height - len(rows)) // 2)
    return '\n'.join([''] * top + [offset + row for row in rows]) + '\n'


class Terminal:
    def __init__(self, *, owns_screen=None, input_enabled=True):
        self.saved = None
        self.win_mode = None
        self.input_mode = None
        self.owns_screen = (os.environ.get(SHARED_SCREEN) != '1' if owns_screen is None else owns_screen)
        self.input_enabled = input_enabled
        self.previous_lines = None
        self.previous_size = None
        self.color = 'NO_COLOR' not in os.environ
        try:
            '●←→↵█░—⠋★'.encode(sys.stdout.encoding or 'utf-8')
            self.glyphs = True
        except UnicodeEncodeError:
            self.glyphs = False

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
            if self.input_enabled:
                self.input_handle = self.kernel.GetStdHandle(-10)
                if self.kernel.GetConsoleMode(self.input_handle, ctypes.byref(mode)):
                    self.input_mode = mode.value
                    self.kernel.SetConsoleMode(self.input_handle, (mode.value & ~(2 | 4 | 0x40)) | 0x80)
        elif self.input_enabled:
            import termios
            import tty
            self.fd = sys.stdin.fileno()
            self.saved = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        if self.owns_screen:
            sys.stdout.write('\033[?1049h\033[?25l')
            sys.stdout.flush()
        return self

    def __exit__(self, *_):
        try:
            if self.owns_screen:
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

    def size(self):
        try:
            return os.get_terminal_size(sys.stdout.fileno())
        except (OSError, ValueError):
            return shutil.get_terminal_size((84, 26))

    def draw(self, content):
        size = self.size()
        width = max(1, size[0] - 1)
        lines = [row if cell_width(row) <= width else '' for row in content.splitlines()[:size[1]]]
        resized = self.previous_size != size
        old = [] if resized else (self.previous_lines or [])
        output = '\033[2J' if resized else ''
        output += ''.join(f'\033[{index+1};1H\033[2K' + row
                          for index, row in enumerate(lines + [''] * max(0, len(old) - len(lines)))
                          if index >= len(old) or row != old[index])
        self.previous_size = size
        self.previous_lines = lines
        if output:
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

    def password_prompt(self, change_password):
        self.discard_input()
        sys.stdout.write('\033[2J\033[H\033[?25hChange password\n\n')
        sys.stdout.flush()
        try:
            return change_password()
        except (KeyboardInterrupt, EOFError):
            raise RuntimeError('Password change cancelled.') from None
        finally:
            sys.stdout.write('\033[?25l\033[2J\033[H')
            sys.stdout.flush()
            self.previous_lines = None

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
            return {'K': 'left', 'M': 'right', 'H': 'up', 'P': 'down'}.get(self.scan_code(), 'other')
        if key == '\x1b':
            following = self.character(.06)
            if following in {'[', 'O'}:
                return {'D': 'left', 'C': 'right', 'A': 'up', 'B': 'down'}.get(self.character(.06), 'other')
            return 'close'
        if key in {'\r', '\n'}:
            return 'enter'
        if key in {'q', 'Q', '\x03', '\x04'}:
            return 'close'
        return {'k': 'up', 'j': 'down'}.get(key, 'other')


def interactive_terminal():
    return (sys.stdin.isatty() and sys.stdout.isatty()
            and os.environ.get('TERM', '').lower() != 'dumb')


def terminal_frame(terminal, title, status, selected, message='', with_update=False, **activity):
    size = getattr(terminal, 'size', lambda: (84, 24))()
    return render(title, status, selected, message, with_update, size=size,
                  color=getattr(terminal, 'color', False),
                  glyphs=getattr(terminal, 'glyphs', False), **activity)


class BusyScreen:
    """Keep animation separate from the blocking Windows start and updater calls."""
    def __init__(self, terminal, title, status, *, phase, label, step=None):
        self.terminal, self.title, self.status = terminal, title, status
        self.phase, self.label = phase, label
        self.progress = None if step is None else Progress(step, label)
        self.tail = deque(maxlen=5)
        self.started = time.monotonic()
        self.lock, self.done = threading.Lock(), threading.Event()
        self.thread = threading.Thread(target=self.animate, daemon=True)

    def __enter__(self):
        self.draw()
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join()
        if hasattr(self.terminal, 'discard_input'):
            self.terminal.discard_input()

    def animate(self):
        while not self.done.wait(.1):
            with self.lock:
                self.draw()

    def draw(self):
        elapsed = time.monotonic() - self.started
        note = self.tail[-1] if self.tail else ''
        self.terminal.draw(terminal_frame(
            self.terminal, self.title, self.status(), 0, self.label,
            busy=self.phase, progress=self.progress, elapsed=elapsed, note=note, frame=int(elapsed * 10)))

    def report(self, step, label, *, transfer=None, unit='bytes'):
        with self.lock:
            changed_stage = self.progress is None or (step, label) != (self.progress.step, self.progress.label)
            if self.progress is None:
                self.progress = Progress(step, label)
            self.progress.report(step, label, transfer, unit, time.monotonic())
            # Download chunks may arrive faster than the terminal can repaint.
            if changed_stage or (transfer and transfer[0] == transfer[1]):
                self.draw()

    def output(self, message):
        value = clean(message).strip()
        with self.lock:
            if value and (not self.tail or value != self.tail[-1]):
                self.tail.append(value[:240])


def dependency_update_screen(title, install, *, terminal_factory=Terminal, report_error=None):
    """Draw in the same SSH terminal without keeping application DLLs loaded."""
    screen = None
    try:
        with terminal_factory() as terminal:
            with BusyScreen(terminal, title, lambda: {}, phase='installing',
                            label='Preparing dependencies', step=3) as screen:
                install(progress=screen.report, output=screen.output)
                screen.report(4, 'Dependencies verified')
    except (RuntimeError, OSError):
        if screen:
            for value in screen.tail:
                if report_error is None:
                    print(value, file=sys.stderr, flush=True)
                else:
                    report_error(value)
        raise


def settings_info(version, status):
    rows = [f'Installed version  {version}']
    current = status or {}
    if current.get('phase') not in {'running', 'legacy'}:
        return rows + ['Current public port  No active session']
    try:
        url = urlsplit(current.get('url') or '')
        host, port = url.hostname, url.port
    except (AttributeError, TypeError, ValueError):
        return rows + ['Current public port  Unavailable']
    if (not host or not re.fullmatch(r'[a-z0-9.-]+', host) or port == 0
            or url.username is not None or url.password is not None):
        return rows + ['Current public port  Unavailable']
    if url.scheme == 'https':
        rows.append(f'Current public port  {port or 443}')
    elif url.scheme == 'http' and host in {'localhost', '127.0.0.1'}:
        rows.append('Current public port  Local session')
    else:
        return rows + ['Current public port  Unavailable']
    authority = f'{host}:{port}' if port else host
    return rows + [f'Link  {url.scheme}://{authority}']


def settings_version(read_version):
    try:
        version = read_version()
        if isinstance(version, str) and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
            return version
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return 'Unavailable'


def render_settings(title, status, version, port, selected, *, choosing_port=False, message='', error='',
                    size=(84, 26), color=False, glyphs=True):
    width, height = max(1, size[0] - 1), max(1, size[1])
    panel = min(68, width)
    styled = partial(paint, color=color)
    align = partial(centered, width=panel)
    page = 'Settings / Port' if choosing_port else 'Settings'
    header = render_header(f'{title} / {page}', (status or {}).get('phase'), panel,
                           color=color, glyphs=glyphs)

    if choosing_port:
        labels = [str(value) + (' (saved)' if value == port else '') for value in (443, 80)]
        details = [styled(short('Public HTTPS port', panel), 'muted')]
    else:
        labels = [f'Port  {port}', 'Change password']
        info = settings_info(version, status)
        if len(info) == 2:
            info.append('Link  ' + ('—' if glyphs else '-'))
        details = []
        for line in info:
            label, value = line.split('  ', 1)
            style = 'link' if label == 'Link' and '://' in value else 'text'
            if cell_width(line) <= panel:
                details.append(styled(label + '  ', 'muted') + styled(value, style))
            else:
                details.append(styled(short(label, panel), 'muted'))
                details.extend(styled(row, style) for row in wrap_cells(value, panel))

    actions, _ = action_strip(labels, selected, panel, color=color, glyphs=glyphs,
                              update_available=False, labels=labels)
    directions = '← →' if glyphs else 'Left / Right'
    hints = (styled(directions, 'key') + ' Move     ' + styled('Enter', 'key')
             + ' Select   ' + styled('Esc', 'key') + ' Back')
    if cell_width(hints) > panel:
        hints = styled(short(('←→' if glyphs else '< >') + '  Enter  Esc', panel), 'key')
    notes = [align(styled(row, 'error' if error else 'success'))
             for row in wrap_cells(clean(error or message), panel)[:3] if row]
    footer = [actions, '', *notes, align(hints)]
    rows = [*header, '', *details, '', *footer]
    if len(rows) > height:
        footer = [actions, *notes, align(hints)]
        rows = [*header, *details, *footer]
        if len(rows) > height:
            # Keep the selected action reachable even when there is no room for the details.
            footer = footer[:1] + footer[-1:] if height >= len(header) + 2 else footer[:1]
            rows = [*rows[:height - len(footer)], *footer]
    offset = ' ' * max(0, (width - panel) // 2)
    top = max(0, (height - len(rows)) // 2)
    return '\n'.join([''] * top + [offset + row for row in rows]) + '\n'


def run_settings(terminal, read_port, save_port, change_password, read_version, *, title, status):
    port = read_port()
    version = settings_version(read_version)
    ports = (443, 80)
    selection = 0
    choosing_port = False
    message = error = ''
    previous = None
    while True:
        size = terminal.size()
        frame = render_settings(title, status(), version, port, selection, choosing_port=choosing_port,
                                message=message, error=error, size=size, color=getattr(terminal, 'color', False),
                                glyphs=getattr(terminal, 'glyphs', False))
        if (frame, size) != previous:
            terminal.draw(frame)
            previous = (frame, size)

        key = terminal.read_key(.25)
        if key == 'close':
            if not choosing_port:
                return
            choosing_port, selection, message, error = False, 0, '', ''
        elif key in {'left', 'right', 'up', 'down'}:
            selection = 1 - selection
        elif key == 'enter':
            message = error = ''
            try:
                if choosing_port:
                    save_port(ports[selection])
                    port = ports[selection]
                    choosing_port, selection = False, 0
                    message = f'Port {port} saved. The next session will check HTTPS on this port.'
                elif selection == 0:
                    choosing_port, selection, message = True, ports.index(port), ''
                else:
                    message = terminal.password_prompt(change_password)
                    previous = None
            except (RuntimeError, OSError, EOFError) as exc:
                error = clean(str(exc)) or 'Password change cancelled.'
                previous = None


def run_menu(title, status, start, stop, *, update=None, settings=None, message='', initial_error=None, update_check=None,
             terminal_factory=Terminal, interactive=None):
    """Read-only until Enter selects Start/Stop/Restart; exit never stops a worker."""
    if interactive is None:
        interactive = interactive_terminal()
    if not interactive:
        state = status() or {}
        phase = PHASES.get(state.get('phase'), PHASES['stopped'])[0]
        print(f'{clean(title)}\nStatus: {phase.upper()}\nURL: {clean(state.get("url") or "-")}')
        if initial_error or state.get('error') or message:
            print(clean(initial_error or state.get('error') or message))
        print('For the arrow-key menu use an interactive terminal (SSH: ssh -t).')
        print('Commands: --start, --stop, --restart, --status, --upgrade. Nothing was started.')
        return
    selected_action = None
    last_frame = None
    error = initial_error
    monitor = StatusMonitor(status)
    update_available = threading.Event()
    update_finished = False
    if update is not None and update_check is not None:
        def check_once():
            try:
                if update_check():
                    update_available.set()
            except (OSError, RuntimeError, ValueError):
                pass  # Offline launches stay quiet, and manual Update can still be used.

        threading.Thread(target=check_once, name='remote-update-check', daemon=True).start()
    try:
        with terminal_factory() as terminal:
            while True:
                current = monitor.get()
                actions = menu_actions(current, update is not None, settings is not None)
                selected = actions.index(selected_action) if selected_action in actions else 0
                selected_action = actions[selected]
                frame = terminal_frame(terminal, title, current, selected, message, update is not None,
                                       with_settings=settings is not None,
                                       error=error, frame=int(time.monotonic() * 10),
                                       update_available=update_available.is_set() and not update_finished)
                if frame != last_frame:
                    terminal.draw(frame)
                    last_frame = frame
                key = terminal.read_key(.1 if (current or {}).get('phase') in {'starting', 'stopping'} else .25)
                if key == 'close':
                    return
                if key in {'left', 'right', 'up', 'down'}:
                    direction = -1 if key in {'left', 'up'} else 1
                    selected_action = actions[(selected + direction) % len(actions)]
                elif key == 'enter':
                    action = selected_action
                    if action == 'close':
                        return
                    if action == 'settings':
                        run_settings(terminal, *settings, title=title, status=monitor.get)
                        last_frame = None
                        continue
                    label = {'start': 'Preparing the bridge', 'stop': 'Restoring the host desktop',
                             'restart': 'Stopping the previous session', 'update': 'Checking for updates'}[action]
                    last_frame = None
                    error = None
                    message = ''
                    screen = BusyScreen(terminal, title, monitor.get, phase=BUSY_PHASE[action], label=label,
                                        step=0 if action == 'update' else None)
                    try:
                        with screen:
                            if action in {'stop', 'restart'}:
                                stop(output=screen.output)
                            if action in {'start', 'restart'}:
                                start(output=screen.output)
                            if action == 'update':
                                message = update(screen.report, output=screen.output)
                                update_finished = True
                    except (RuntimeError, OSError) as exc:
                        error = str(exc)
                        if screen.tail and screen.tail[-1] not in error:
                            error += '  ' + screen.tail[-1]
                    selected_action = None
                    monitor.refresh()
    except KeyboardInterrupt:
        pass
    finally:
        monitor.close()
