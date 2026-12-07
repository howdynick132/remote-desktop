"""Access-key gate on Windows: no key, no start."""
from pathlib import Path

import pytest

import launch
from pre_vnc import access
from pre_vnc.config import ConfigurationError

from conftest import TEST_SEED

REPO = Path(__file__).resolve().parents[2]


def key(seed=TEST_SEED, **claims):
    return access.issue_key(seed, {'v': 1, 'kid': 'abc123abc123', 'sub': 'Alex', 'iat': 1,
                                   'exp': None, **claims})


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv(access.KEY_ENV, raising=False)
    (tmp_path / 'config').mkdir()
    return tmp_path


def test_missing_key_message(root):
    with pytest.raises(access.AccessError, match=r'^Missing key\. Ask Nick for an access key\.'):
        access.require_access(root)


def test_start_background_refuses_before_anything_starts(root, monkeypatch):
    spawned = []
    monkeypatch.setattr(launch, 'control', lambda *a, **k: None)
    monkeypatch.setattr(launch, 'legacy_status', lambda *a, **k: None)
    monkeypatch.setattr(launch, 'spawn_detached', lambda *a, **k: spawned.append(a))
    monkeypatch.setattr(launch, 'require_dependencies_ready',
                        lambda *a: pytest.fail('dependencies checked before the key'))
    with pytest.raises(ConfigurationError, match='Missing key'):
        launch.start_background(root)
    assert not spawned


def test_foreground_refuses_without_key(root, monkeypatch):
    monkeypatch.setattr(launch, 'PROJECT_ROOT', root)
    monkeypatch.setattr(launch, 'worker_main', lambda *a, **k: pytest.fail('worker started'))
    monkeypatch.setattr('sys.argv', ['launch.py', '--foreground'])
    with pytest.raises(SystemExit, match='Missing key'):
        launch.main()


def test_start_runs_health_repair_before_loading_the_worker(root, monkeypatch):
    events = []
    monkeypatch.setattr(launch, 'control', lambda *_: None)
    monkeypatch.setattr(launch, 'legacy_status', lambda *_: None)
    monkeypatch.setattr(launch, 'require_key', lambda _: None)
    monkeypatch.setattr(launch, 'repair_installation', lambda path: events.append(('repair', path)))
    monkeypatch.setattr(launch, 'spawn_detached', lambda _, path: events.append(('spawn', path)))
    monkeypatch.setattr(launch, 'wait_ready', lambda *args, **options: None)
    monkeypatch.setattr(launch, 'show_status', lambda _: None)
    launch.start_background(root)
    assert events == [('repair', root), ('spawn', root)]


def test_valid_key_file_and_revocation(root):
    (root / access.KEY_FILE).write_text(key())
    assert access.require_access(root)['sub'] == 'Alex'
    signed = access.sign_revocations(TEST_SEED, 2, ['abc123abc123'])
    with pytest.raises(access.AccessError, match='revoked'):
        access.require_access(root, fetch=lambda url, timeout: signed)
    # Cached: still revoked offline, and an older list can't undo it.
    older = access.sign_revocations(TEST_SEED, 1, [])
    with pytest.raises(access.AccessError, match='revoked'):
        access.require_access(root, fetch=lambda url, timeout: older)


def test_invalid_and_foreign_keys(root):
    for bad in ('nope', key(seed=bytes(range(1, 33))), key()[:-3]):
        (root / access.KEY_FILE).write_text(bad)
        with pytest.raises(access.AccessError, match='not valid'):
            access.require_access(root)


def test_set_key_command_saves_validated_key(root, monkeypatch):
    monkeypatch.setattr(launch, 'PROJECT_ROOT', root)
    monkeypatch.setattr('builtins.input', lambda prompt='': key())
    monkeypatch.setattr('sys.argv', ['launch.py', '--set-key'])
    launch.main()
    assert (root / access.KEY_FILE).read_text().strip() == key()


def test_set_key_accepts_the_key_on_the_same_line(root, monkeypatch):
    monkeypatch.setattr(launch, 'PROJECT_ROOT', root)
    prompted = []
    monkeypatch.setattr('builtins.input', lambda prompt='': prompted.append(prompt) or key())
    monkeypatch.setattr('sys.argv', ['launch.py', '--set-key', key()])
    launch.main()
    assert not prompted
    assert (root / access.KEY_FILE).read_text().strip() == key()


def test_set_key_strips_control_characters_and_whitespace(root, monkeypatch):
    dirty = '\x16  \n' + key()[:20] + ' ' + key()[20:] + '\t\r\n'
    monkeypatch.setattr(launch, 'PROJECT_ROOT', root)
    monkeypatch.setattr('builtins.input', lambda prompt='': dirty)
    monkeypatch.setattr('sys.argv', ['launch.py', '--set-key'])
    launch.main()
    assert (root / access.KEY_FILE).read_text().strip() == key()
    assert access.normalize_key('\x16RDK1.abc.def\n') == 'RDK1.abc.def'


def test_set_key_invalid_message_mentions_the_rdk1_line(root, monkeypatch):
    monkeypatch.setattr(launch, 'PROJECT_ROOT', root)
    monkeypatch.setattr('sys.argv', ['launch.py', '--set-key', 'not-a-key'])
    with pytest.raises(SystemExit, match='RDK1'):
        launch.main()


def test_access_module_matches_shared_copy():
    core = REPO / 'tools/access_core.py'
    if core.exists():
        assert (REPO / 'windows/pre_vnc/access.py').read_bytes() == core.read_bytes()


def test_distribution_ships_access_and_tunnelrunner():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'build_distribution', Path(__file__).resolve().parents[1] / 'scripts/build_distribution.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert {'pre_vnc/access.py', 'pre_vnc/tunnelrunner.py'} <= set(module.FIXED_FILES)
