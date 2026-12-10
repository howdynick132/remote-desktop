import contextlib
import io
import unittest
from unittest.mock import patch

from mac_remote.terminal import ANSI, PALETTE, Terminal, cell_width, menu_actions, render, render_settings, run_menu, settings_info


class MenuTests(unittest.TestCase):
    def exercise(self, keys, initial=None, fail_stop=False, settings=None, update=None):
        state = dict(initial or {'phase': 'stopped'})
        calls, frames = [], []
        class FakeTerminal:
            color = False
            def __enter__(self): return self
            def __exit__(self, *_): calls.append('terminal-restored')
            def draw(self, frame): frames.append(frame)
            def read_key(self, timeout): return next(events)
            def size(self): return (84, 24)
            def prompt(self, action): return action()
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
                 terminal_factory=FakeTerminal, interactive=True, settings=settings, update=update)
        return state, calls, frames

    def test_open_inactive_and_close_does_not_start(self):
        state, calls, frames = self.exercise(['close'])
        self.assertEqual(calls, ['terminal-restored'])
        self.assertIn('Inactive', frames[0])
        self.assertIn('[Start]', frames[0])

    def test_active_close_preserves_worker_and_url(self):
        state, calls, frames = self.exercise(['down', 'down', 'enter'],
            {'phase': 'running', 'url': 'https://existing.trycloudflare.com'})
        self.assertEqual(calls, ['terminal-restored'])
        self.assertEqual(state['phase'], 'running')
        self.assertIn('Active', frames[0])
        self.assertIn('https://existing.trycloudflare.com', frames[0])

    def test_start_then_stop_then_close(self):
        state, calls, frames = self.exercise(['enter', 'enter', 'up', 'enter'])
        self.assertEqual(calls, ['start', 'stop', 'terminal-restored'])
        self.assertEqual(state['phase'], 'stopped')
        self.assertTrue(any('Active' in frame for frame in frames))

    def test_restart_waits_for_stop_before_start(self):
        state, calls, _ = self.exercise(['down', 'enter', 'close'], {'phase': 'running'})
        self.assertEqual(calls, ['stop', 'start', 'terminal-restored'])

    def test_cleanup_failure_does_not_start_replacement(self):
        _, calls, frames = self.exercise(['down', 'enter', 'close'],
                                        {'phase': 'running'}, fail_stop=True)
        self.assertEqual(calls, ['stop', 'terminal-restored'])
        self.assertIn('cleanup failed', frames[-1])

    def test_up_wraps_to_close(self):
        _, calls, _ = self.exercise(['up', 'enter'])
        self.assertEqual(calls, ['terminal-restored'])

    def test_settings_saves_port_and_password_without_touching_active_worker(self):
        saved = [443]

        def save_port(value):
            saved.append(value)
            return f'Port {value} saved.'

        state, actions, frames = self.exercise(
            ['left', 'left', 'enter', 'enter', 'down', 'enter', 'down', 'enter', 'close', 'close'],
            {'phase': 'running', 'url': 'https://existing.example'},
            settings=(lambda: saved[-1], save_port, lambda: 'Password saved.', lambda: '0.1.3'),
            update=lambda *_: self.fail('Updated'),
        )
        self.assertEqual(actions, ['terminal-restored'])
        self.assertEqual(state['url'], 'https://existing.example')
        self.assertEqual(saved, [443, 80])
        self.assertRegex(frames[0], r'Update\s+Settings\s+Exit')
        self.assertTrue(any('Settings / Port' in frame and '443 (saved)' in frame for frame in frames))
        self.assertTrue(any('Password saved.' in frame and 'Installed version  0.1.3' in frame
                            and 'Current public port  443' in frame and 'Link  https://existing.example' in frame
                            for frame in frames))

    def test_settings_only_shows_the_current_session_origin(self):
        self.assertEqual(settings_info('0.1.3', {'phase': 'stopped', 'url': 'https://old.example'}),
                         ['Installed version  0.1.3', 'Current public port  No active session'])
        self.assertEqual(settings_info('0.1.3', {'phase': 'running', 'url': 'http://127.0.0.1:6180'}),
                         ['Installed version  0.1.3', 'Current public port  Local session',
                          'Link  http://127.0.0.1:6180'])
        self.assertEqual(settings_info('0.1.3', {'phase': 'running', 'url': 'https://user:secret@pc.example:80'}),
                         ['Installed version  0.1.3', 'Current public port  Unavailable'])

    def test_settings_uses_main_palette_and_keeps_focus_in_a_small_terminal(self):
        state = {'phase': 'running', 'url': 'https://existing.example'}
        frame = render_settings('Mac Remote Desktop', state, '0.1.6', 443, 1, color=True)
        self.assertIn(f"\x1b[{PALETTE['title']}mMac Remote Desktop / Settings", frame)
        self.assertIn(f"\x1b[{PALETTE['focus']}m  Change password  ", frame)
        self.assertIn(f"\x1b[{PALETTE['muted']}mCurrent public port", frame)
        self.assertIn(f"\x1b[{PALETTE['link']}mhttps://existing.example", frame)
        narrow = render_settings('Mac Remote Desktop', state, '0.1.6', 443, 1, choosing_port=True,
                                 size=(20, 4), glyphs=False)
        self.assertIn('[80]', narrow)
        self.assertTrue(all(cell_width(ANSI.sub('', row)) <= 19 for row in narrow.splitlines()))

    def test_keyboard_interrupt_restores_terminal_without_stopping(self):
        with patch('mac_remote.terminal.Terminal.read_key', side_effect=KeyboardInterrupt):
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
                (['\x1b', 'O', 'B'], 'down'), (['\x1b', 'O', 'D'], 'left'),
                (['\x1b', '[', 'C'], 'right'), (['\x1b', None], 'close'),
                (['\r'], 'enter'), (['\x04'], 'close')]:
            with self.subTest(sequence=sequence), patch.object(Terminal, 'character', side_effect=sequence):
                self.assertEqual(Terminal().read_key(), expected)

    def test_stopping_and_failed_actions(self):
        self.assertEqual(menu_actions({'phase': 'stopping'}), ['close'])
        self.assertEqual(menu_actions({'phase': 'failed'}), ['start', 'restart', 'close'])

    def test_terminal_control_characters_are_not_rendered(self):
        frame = render('Remote', {'error': '\x1b[2Jbad\nline'}, 0)
        self.assertNotIn('\x1b', frame)


if __name__ == '__main__':
    unittest.main()
