"""The Mac update command only follows mac/ changes in the shared repository."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from mac_remote import updater


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True, timeout=15).strip()


class MacUpdaterTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.origin, self.publisher, self.client = base / 'origin.git', base / 'publisher', base / 'client'
        self.origin.mkdir()
        git(self.origin, 'init', '-q', '--bare', '--initial-branch=main')
        self.publisher.mkdir()
        git(self.publisher, 'init', '-q', '-b', 'main')
        git(self.publisher, 'config', 'user.name', 'Test')
        git(self.publisher, 'config', 'user.email', 'test@example.invalid')
        for package in ('mac', 'windows'):
            (self.publisher / package).mkdir()
            (self.publisher / package / 'app.py').write_text('version = 1\n')
        (self.publisher / 'mac/project.json').write_text(json.dumps(
            {'repository': str(self.origin), 'branch': 'main'}))
        (self.publisher / '.gitignore').write_text('mac/config/\nmac/logs/\n')
        git(self.publisher, 'add', '.')
        git(self.publisher, 'commit', '-q', '-m', 'initial')
        git(self.publisher, 'remote', 'add', 'origin', str(self.origin))
        git(self.publisher, 'push', '-q', 'origin', 'main')
        git(base, 'clone', '-q', str(self.origin), str(self.client))
        self.root = self.client / 'mac'

    def publish(self, name, text='version = 2\n'):
        path = self.publisher / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        git(self.publisher, 'add', name)
        git(self.publisher, 'commit', '-q', '-m', 'change ' + name)
        git(self.publisher, 'push', '-q', 'origin', 'main')

    def test_windows_only_change_is_not_a_mac_update(self):
        self.publish('windows/app.py')
        self.assertEqual(updater.check_updates(self.root)['behind'], 0)
        self.assertEqual(updater.update(self.root), 'Already up to date.')
        self.assertEqual((self.client / 'windows/app.py').read_text(), 'version = 1\n')

    def test_mac_change_updates_and_keeps_private_config(self):
        (self.root / 'config').mkdir()
        (self.root / 'config/access-key.txt').write_text('private')
        self.publish('mac/app.py')
        self.assertEqual(updater.check_updates(self.root)['behind'], 1)
        self.assertIn('Updated the Mac version', updater.update(self.root))
        self.assertEqual((self.root / 'app.py').read_text(), 'version = 2\n')
        self.assertEqual((self.root / 'config/access-key.txt').read_text(), 'private')

    def test_shared_revocation_list_counts_as_an_update(self):
        self.publish('access/revocations.json', '{}')
        self.assertEqual(updater.check_updates(self.root)['behind'], 1)

    def test_running_bridge_dirty_tree_and_local_commits_are_refused(self):
        self.publish('mac/app.py')
        with self.assertRaisesRegex(RuntimeError, 'Stop the bridge'):
            updater.update(self.root, running=True)
        (self.root / 'app.py').write_text('local edit\n')
        with self.assertRaisesRegex(RuntimeError, 'Local changes'):
            updater.update(self.root)
        self.assertEqual((self.root / 'app.py').read_text(), 'local edit\n')

    def test_native_change_mentions_rebuild(self):
        self.publish('mac/Sources/x.swift', '// x\n')
        self.assertIn('build_and_run.sh', updater.update(self.root))

    def test_upgrade_does_not_overwrite_an_ignored_private_file(self):
        path = self.root / 'config/private.txt'
        path.parent.mkdir()
        path.write_text('private')
        incoming = self.publisher / 'mac/config/private.txt'
        incoming.parent.mkdir()
        incoming.write_text('incoming')
        git(self.publisher, 'add', '-f', 'mac/config/private.txt')
        git(self.publisher, 'commit', '-qm', 'add conflicting file')
        git(self.publisher, 'push', '-q', 'origin', 'main')
        with self.assertRaisesRegex(RuntimeError, 'Git update failed'):
            updater.update(self.root)
        self.assertEqual(path.read_text(), 'private')

    def test_requires_clone_and_matching_origin(self):
        with self.assertRaisesRegex(RuntimeError, 'Git clone'):
            updater.check_updates(self.publisher / 'windows')
        git(self.client, 'remote', 'set-url', 'origin', 'https://example.invalid/other.git')
        with self.assertRaisesRegex(RuntimeError, 'Origin does not match'):
            updater.check_updates(self.root)


if __name__ == '__main__':
    unittest.main()
