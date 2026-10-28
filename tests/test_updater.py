import json
import subprocess

import pytest

from pre_vnc.updater import check_updates, git_binary, update


def command(root, *args):
    return subprocess.check_output([git_binary(), '-C', str(root), *args], text=True).strip()


@pytest.fixture
def repository(tmp_path):
    origin, publisher, client = (tmp_path/name for name in ('origin.git','publisher','client'))
    origin.mkdir()
    command(origin, 'init', '--bare', '--initial-branch=main')
    publisher.mkdir()
    command(publisher, 'init', '-b', 'main')
    command(publisher, 'config', 'user.name', 'Test')
    command(publisher, 'config', 'user.email', 'test@example.invalid')
    (publisher/'project.json').write_text(json.dumps({'repository':str(origin),'branch':'main'}))
    (publisher/'.gitignore').write_text('config/private.txt\nlogs/\n')
    (publisher/'app.py').write_text('version = 1\n')
    command(publisher, 'add', '.')
    command(publisher, 'commit', '-m', 'initial')
    command(publisher, 'remote', 'add', 'origin', str(origin))
    command(publisher, 'push', 'origin', 'main')
    command(tmp_path, 'clone', str(origin), str(client))
    return publisher, client


def publish(root, name='app.py'):
    (root/name).write_text('version = 2\n')
    command(root, 'add', name)
    command(root, 'commit', '-m', 'update')
    command(root, 'push', 'origin', 'main')


def test_update_preserves_private_state_and_checks_github(repository):
    publisher, client = repository
    (client/'config').mkdir()
    private = client/'config/private.txt'
    private.write_text('disposable-private-setting')
    publish(publisher)
    assert check_updates(client)['behind'] == 1
    assert (client/'app.py').read_text() == 'version = 1\n'
    assert 'Updated' in update(client)
    assert (client/'app.py').read_text() == 'version = 2\n'
    assert private.read_text() == 'disposable-private-setting'
    assert 'Already' in update(client)


def test_dirty_checkout_is_never_reset(repository):
    publisher, client = repository
    publish(publisher)
    (client/'app.py').write_text('my local edit\n')
    with pytest.raises(RuntimeError, match='Local source'):
        update(client)
    assert (client/'app.py').read_text() == 'my local edit\n'


def test_dependency_update_keeps_active_stream_untouched(repository):
    publisher, client = repository
    publish(publisher, 'requirements.txt')
    with pytest.raises(RuntimeError, match='Stop the bridge'):
        update(client, active=True)
    assert not (client/'requirements.txt').exists()


def test_code_update_applies_at_same_url(repository):
    publisher, client = repository
    publish(publisher)
    applied = []
    assert 'URL is unchanged' in update(client, active=True, apply_live=lambda:applied.append(True))
    assert applied == [True]


def test_origin_mismatch_rejected_before_fetch(repository):
    _, client = repository
    command(client, 'remote', 'set-url', 'origin', 'https://example.invalid/not-this-project')
    with pytest.raises(RuntimeError, match='Origin does not match'):
        check_updates(client)


@pytest.mark.parametrize('state', [{'phase':'stopping'}, {'phase':'legacy'}])
def test_launcher_does_not_update_during_cleanup_or_legacy_stream(tmp_path, monkeypatch, state):
    import launch
    monkeypatch.setattr(launch, 'control', lambda root:state)
    with pytest.raises(RuntimeError, match='cleanup|older bridge'):
        launch.repository_update(tmp_path)
