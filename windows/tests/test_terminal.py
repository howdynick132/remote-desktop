import contextlib
import io
import threading
import unittest
import time
from unittest.mock import patch

from pre_vnc.terminal import (ANSI, PALETTE, Progress, Terminal, cell_width, dependency_update_screen,
                              menu_actions, render, render_settings, run_menu, settings_info)


class MenuTests(unittest.TestCase):
    def exercise(self, keys, initial=None, fail_stop=False):
        state = dict(initial or {'phase': 'stopped'})
        calls, frames = [], []
        class FakeTerminal:
            def __enter__(self): return self
            def __exit__(self, *_): calls.append('terminal-restored')
            def draw(self, frame): frames.append(frame)
            def read_key(self, timeout): return next(events)
        events = iter(keys)
        def start(*, output):
            calls.append('start')
            state.update(phase='running', url='https://new.trycloudflare.com')
        def stop(*, output):
            calls.append('stop')
            if fail_stop:
                raise RuntimeError('cleanup failed')
            state.clear(); state['phase'] = 'stopped'
        run_menu('Remote Desktop', lambda: dict(state), start, stop,
                 terminal_factory=FakeTerminal, interactive=True)
        return state, calls, frames

    def test_open_inactive_and_close_does_not_start(self):
        state, calls, frames = self.exercise(['close'])
        self.assertEqual(calls, ['terminal-restored'])
        self.assertRegex(frames[0], r'Remote Desktop\s+Inactive')
        self.assertIn('[Start]', frames[0])

    def test_active_close_preserves_worker_and_url(self):
        state, calls, frames = self.exercise(['right', 'right', 'enter'],
            {'phase': 'running', 'url': 'https://existing.trycloudflare.com'})
        self.assertEqual(calls, ['terminal-restored'])
        self.assertEqual(state['phase'], 'running')
        self.assertRegex(frames[0], r'Remote Desktop\s+Active')
        self.assertIn('https://existing.trycloudflare.com', frames[0])

    def test_start_then_stop_then_close(self):
        state, calls, frames = self.exercise(['enter', 'enter', 'up', 'enter'])
        self.assertEqual(calls, ['start', 'stop', 'terminal-restored'])
        self.assertEqual(state['phase'], 'stopped')
        self.assertTrue(any('Active' in frame for frame in frames))
        self.assertFalse(any('Started.' in frame or 'Stopped.' in frame for frame in frames))

    def test_restart_waits_for_stop_before_start(self):
        state, calls, _ = self.exercise(['right', 'enter', 'close'], {'phase': 'running'})
        self.assertEqual(calls, ['stop', 'start', 'terminal-restored'])

    def test_cleanup_failure_does_not_start_replacement(self):
        _, calls, frames = self.exercise(['down', 'enter', 'close'],
                                        {'phase': 'running'}, fail_stop=True)
        self.assertEqual(calls, ['stop', 'terminal-restored'])
        self.assertRegex(frames[-1], r'Error\s+cleanup failed')

    def test_left_wraps_to_close(self):
        _, calls, _ = self.exercise(['left', 'enter'])
        self.assertEqual(calls, ['terminal-restored'])

    def test_keyboard_interrupt_restores_terminal_without_stopping(self):
        with patch('pre_vnc.terminal.Terminal.read_key', side_effect=KeyboardInterrupt):
            # The fake reader raises the same exception as terminal Ctrl+C.
            class Interrupted(Terminal):
                def __enter__(self): return self
                def __exit__(self, *_): restored.append(True)
                def draw(self, frame): pass
            restored = []
            run_menu('Remote', lambda: {'phase': 'running'},
                     lambda: self.fail('started'), lambda: self.fail('stopped'),
                     terminal_factory=Interrupted, interactive=True)
            self.assertEqual(restored, [True])

    def test_noninteractive_is_read_only(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            run_menu('Remote', lambda: None, lambda: self.fail('started'),
                     lambda: self.fail('stopped'), interactive=False)
        self.assertIn('Nothing was started', output.getvalue())

    def test_key_sequences(self):
        for sequence, expected in [(['\x1b', '[', 'A'], 'up'),
                (['\x1b', 'O', 'B'], 'down'), (['\xe0', 'H'], 'up'),
                (['\x00', 'P'], 'down'), (['\x1b', None], 'close'),
                (['\x1b', '[', 'D'], 'left'), (['\x1b', 'O', 'C'], 'right'),
                (['\xe0', 'K'], 'left'), (['\x00', 'M'], 'right'),
                (['\r'], 'enter'), (['\x04'], 'close')]:
            with self.subTest(sequence=sequence), patch.object(Terminal, 'character', side_effect=sequence), patch.object(Terminal, 'scan_code', return_value=sequence[-1]):
                self.assertEqual(Terminal().read_key(), expected)

    def test_stopping_and_failed_actions(self):
        self.assertEqual(menu_actions({'phase': 'stopping'}), ['close'])
        self.assertEqual(menu_actions({'phase': 'failed'}), ['start', 'restart', 'close'])

    def test_terminal_control_characters_are_not_rendered(self):
        frame = render('Remote', {'error': '\x1b[2Jbad\nline'}, 0)
        self.assertNotIn('\x1b', frame)
        self.assertNotIn('[2J', frame)

    def test_resizes_with_one_status_url_and_centered_navigation(self):
        url = 'https://r1-example.example.test:8444'
        state = {'phase': 'running', 'url': url, 'stop_at': '2026-12-10T14:45:00'}
        for cols, rows in [(120, 34), (80, 24), (48, 18), (34, 13), (20, 8), (10, 6)]:
            for glyphs in (True, False):
                with self.subTest(cols=cols, rows=rows, glyphs=glyphs):
                    frame = render('PC Remote Desktop', state, 0, with_update=True,
                                   size=(cols, rows), color=True, glyphs=glyphs)
                    self.assertIn('\x1b[', frame)
                    self.assertEqual(frame.count('Active'), 1)
                    self.assertEqual(frame.count('URL'), 1)
                    self.assertNotIn('Auto stop', frame)
                    self.assertNotIn('14:45', frame)
                    self.assertLessEqual(len(frame.splitlines()), rows)
                    self.assertTrue(all(cell_width(line) < cols for line in frame.splitlines()), frame)
                    plain = ANSI.sub('', frame)
                    if cols >= 48:
                        self.assertEqual(plain.count(url), 1)
                    if cols >= 60:
                        row = next(line for line in plain.splitlines() if 'Move' in line)
                        offset = len(row) - len(row.lstrip())
                        self.assertLessEqual(abs(offset * 2 + len(row.strip()) - (cols - 1)), 2)
                        self.assertIn('Enter', row)

    def test_actions_are_horizontal_and_compact_focus_is_visible_without_color(self):
        state = {'phase': 'running'}
        wide = render('PC Remote Desktop', state, 2, with_update=True, with_settings=True, size=(80, 24),
                      color=False, glyphs=False)
        self.assertRegex(wide, r'Stop +Restart +\[Update\] +Settings +Exit')
        self.assertNotIn('-' * 10, wide)
        narrow = render('PC Remote Desktop', state, 2, with_update=True, size=(20, 8),
                        color=False, glyphs=False)
        self.assertIn('< [Update] >', narrow)
        self.assertNotIn('Restart', narrow)

    def test_settings_changes_port_and_invokes_existing_password_prompt(self):
        events = iter(['left', 'left', 'enter', 'enter', 'right', 'enter', 'down', 'enter', 'close', 'close'])
        calls, frames = [], []

        class FakeTerminal:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def size(self): return (80, 24)
            def draw(self, frame): frames.append(frame)
            def read_key(self, timeout): return next(events)
            def password_prompt(self, change_password): return change_password()

        def password():
            calls.append('password')
            return 'Password saved.'

        state = {'phase': 'running', 'url': 'https://r1-fixture.example:8444'}
        run_menu('PC Remote Desktop', lambda: state, self.fail, self.fail, update=self.fail,
                 settings=(lambda: 443, calls.append, password, lambda: '0.5.24'),
                 terminal_factory=FakeTerminal, interactive=True)
        self.assertEqual(calls, [80, 'password'])
        self.assertTrue(any('Public HTTPS port' in frame and '443 (saved)' in frame for frame in frames))
        self.assertTrue(any('Port  80' in frame and 'Password saved.' in frame
                            and 'Installed version  0.5.24' in frame and 'Current public port  8444' in frame
                            and 'Link  https://r1-fixture.example:8444' in frame for frame in frames))

    def test_settings_excludes_query_tokens_and_stale_links(self):
        self.assertEqual(settings_info('0.5.24', {'phase': 'running',
                         'url': 'https://pc.example:80/login?token=private#fragment'}),
                         ['Installed version  0.5.24', 'Current public port  80', 'Link  https://pc.example:80'])
        self.assertEqual(settings_info('0.5.24', {'phase': 'stopped', 'url': 'https://old.example'}),
                         ['Installed version  0.5.24', 'Current public port  No active session'])

    def test_settings_uses_main_palette_and_keeps_focus_in_a_small_terminal(self):
        state = {'phase': 'running', 'url': 'https://existing.example:80'}
        frame = render_settings('PC Remote Desktop', state, '0.5.28', 80, 1, color=True)
        self.assertIn(f"\x1b[{PALETTE['title']}mPC Remote Desktop / Settings", frame)
        self.assertIn(f"\x1b[{PALETTE['focus']}m  Change password  ", frame)
        self.assertIn(f"\x1b[{PALETTE['muted']}mCurrent public port", frame)
        self.assertIn(f"\x1b[{PALETTE['link']}mhttps://existing.example:80", frame)
        narrow = render_settings('PC Remote Desktop', state, '0.5.28', 80, 0, choosing_port=True,
                                 size=(20, 4), glyphs=False)
        self.assertIn('[443]', narrow)
        self.assertTrue(all(cell_width(ANSI.sub('', row)) <= 19 for row in narrow.splitlines()))

    def test_update_notice_appears_under_update_without_moving_the_buttons(self):
        regular = render('Remote', {}, 0, with_update=True).splitlines()
        changed = render('Remote', {}, 0, with_update=True, update_available=True).splitlines()
        row = next(index for index, line in enumerate(regular) if 'Update' in line)
        self.assertEqual(regular[row], changed[row])
        self.assertIn('★ New update available', changed[row + 1])
        self.assertEqual([index for index, pair in enumerate(zip(regular, changed)) if pair[0] != pair[1]],
                         [row + 1])
        frame = render('Remote', {}, 0, with_update=True, update_available=True, busy='updating')
        self.assertNotIn('New update available', frame)

    def test_menu_can_close_while_the_automatic_check_is_blocked(self):
        checking, release = threading.Event(), threading.Event()
        frames = []

        class Fake:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read_key(self, timeout):
                assert checking.wait(1)
                assert not release.is_set()
                return 'close'
            def draw(self, frame): frames.append(frame)

        def check():
            checking.set()
            return release.wait(2)

        try:
            run_menu('Remote', lambda: {}, self.fail, self.fail, update=self.fail,
                     update_check=check, terminal_factory=Fake, interactive=True)
        finally:
            release.set()
        self.assertEqual(len(frames), 1)
        self.assertNotIn('New update available', frames[0])

    def test_download_progress_uses_real_samples_and_plain_fallback(self):
        progress = Progress(0, 'Checking')
        total = 16 * 2**20
        progress.report(1, 'Downloading update', (0, total), 'bytes', 1)
        self.assertNotIn('ETA', ''.join(progress.rows(54, color=False, glyphs=False)))
        progress.report(1, 'Downloading update', (4 * 2**20, total), 'bytes', 5)
        frame = render('Remote', {}, 0, size=(75, 20), busy='updating', progress=progress,
                       color=False, glyphs=False, elapsed=5)
        self.assertIn('25%', frame)
        self.assertIn('4.0 / 16.0 MiB', frame)
        self.assertIn('ETA 12s', frame)
        self.assertIn('=============---', frame)
        self.assertNotIn('\x1b', frame)
        progress.report(2, 'Installing verified program files', None, 'bytes', 5)
        self.assertNotIn('ETA', ''.join(progress.rows(54, color=False, glyphs=False)))

    def test_key_redraw_does_not_repeat_slow_status_probe(self):
        reads, frames = [], []
        events = iter(['down'] * 60 + ['close'])
        def slow_status():
            reads.append(True)
            time.sleep(.04)
            return {'phase':'stopped'}
        class Fake:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read_key(self, timeout): return next(events)
            def draw(self, frame): frames.append(frame)
        began = time.monotonic()
        run_menu('Remote', slow_status, lambda:None, lambda:None,
                 terminal_factory=Fake, interactive=True)
        self.assertEqual(len(reads), 1)
        self.assertEqual(len(frames), 61)
        self.assertLess(time.monotonic()-began, .5)

    def test_update_option_invoked_only_on_enter(self):
        actions, frames = [], []
        events = iter(['down','down','enter','close'])
        class Fake:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read_key(self, timeout): return next(events)
            def draw(self, frame): frames.append(frame)
            def discard_input(self): actions.append('discard-input')
        def update(progress, *, output):
            actions.append('update')
            progress(1, 'Downloading update', transfer=(5, 10))
            progress(2, 'Installing verified program files')
            return 'Updated.'
        run_menu('Remote', lambda:{'phase':'stopped'}, lambda:None, lambda:None,
                 update=update,
                 terminal_factory=Fake, interactive=True)
        self.assertEqual(actions, ['update', 'discard-input'])
        self.assertTrue(any('50%' in frame and 'Updating' in frame for frame in frames))
        self.assertTrue(any('Installing verified program files' in frame for frame in frames))
        self.assertIn('Updated.', frames[-1])
        self.assertIn('Left / Right', frames[-1])

    def test_update_error_returns_to_menu_without_showing_completion(self):
        frames = []
        events = iter(['down', 'down', 'enter', 'close'])
        class Fake:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read_key(self, timeout): return next(events)
            def draw(self, frame): frames.append(frame)
            def discard_input(self): pass
        def update(progress, *, output):
            progress(2, 'Verifying package')
            raise RuntimeError('Invalid package')
        run_menu('Remote', lambda: {'phase': 'stopped'}, lambda: None, lambda: None,
                 update=update, terminal_factory=Fake, interactive=True)
        self.assertRegex(frames[-1], r'Error\s+Invalid package')
        self.assertIn('Left / Right', frames[-1])
        self.assertFalse(any('=' * 54 in frame for frame in frames))

    def test_busy_spinner_redraws_a_blocking_start_and_discards_old_input(self):
        frames, calls = [], []
        events = iter(['enter', 'close'])
        state = {'phase': 'stopped'}

        class Fake:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read_key(self, timeout): return next(events)
            def draw(self, frame): frames.append(frame)
            def discard_input(self): calls.append('discard')

        def start(*, output):
            output('Waiting for the tunnel')
            deadline = time.monotonic() + 1
            while sum('Starting' in frame for frame in frames) < 2 and time.monotonic() < deadline:
                time.sleep(.02)
            state.update(phase='running', url='https://fixture.example.test')

        run_menu('Remote', lambda: dict(state), start, self.fail, terminal_factory=Fake, interactive=True)
        busy = [frame for frame in frames if 'Starting' in frame]
        self.assertGreaterEqual(len(set(busy)), 2)
        self.assertTrue(any('Waiting for the tunnel' in frame for frame in busy))
        self.assertEqual(calls, ['discard'])
        self.assertEqual(frames[-1].count('https://fixture.example.test'), 1)

    def test_dependency_screen_shows_installer_progress_and_retains_failure_output(self):
        frames, events = [], []
        class Fake:
            def __enter__(self): return self
            def __exit__(self, *_): events.append('restored')
            def draw(self, frame): frames.append(frame)
            def discard_input(self): events.append('discard-input')
        def install(*, progress, output):
            progress(3, 'Installing dependencies')
            output('\x1bsetup could not verify dependencies\n')
            raise RuntimeError('Setup failed')
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaisesRegex(RuntimeError, 'Setup failed'):
                dependency_update_screen('Remote', install, terminal_factory=Fake)
        self.assertEqual(events, ['discard-input', 'restored'])
        self.assertIn('Installing dependencies', frames[-1])
        self.assertIn('setup could not verify dependencies', stderr.getvalue())
        self.assertNotIn('\x1b', stderr.getvalue())
        self.assertNotIn('=' * 54, frames[-1])


if __name__ == '__main__':
    unittest.main()
