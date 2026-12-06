"""Authenticated Git fast-forward updates; never reset/stash local work or secrets."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request


class DependencyUpdateStarted(Exception):
    """Ask the lightweight launcher to finish setup after this CLI exits."""


DEPENDENCY_HANDOFF_EXIT = 75


DEPENDENCY_FILES = (
    'requirements.txt', 'setup.ps1', 'setup.cmd', 'vendor-lock.json',
    'config/setup.lock.json', 'vendor/streaming.lock.json',
    'scripts/bootstrap.ps1', 'scripts/install_novnc.ps1',
    'scripts/install_streaming.ps1', 'scripts/install_console_agent.ps1',
    'scripts/build_display_helper.ps1', 'scripts/patch_moonlight.py',
    'scripts/prepare_streaming.py', 'scripts/install_command.ps1',
    'scripts/install_gamepad.ps1', 'scripts/remote_paths.ps1',
)


def _file_digest(root, names):
    digest = hashlib.sha256()
    for name in sorted(set(names)):
        file = root/name
        digest.update(name.encode()+b'\0')
        # Git clones may use CRLF or LF; line endings are not dependency changes.
        digest.update(file.read_bytes().replace(b'\r\n', b'\n') if file.is_file() else b'<missing>')
        digest.update(b'\0')
    return digest.hexdigest()


def _native_sources(root):
    return {file.relative_to(root).as_posix() for file in (root / 'native').glob('*.cs')}


def dependency_digest(root):
    return _file_digest(root, set(DEPENDENCY_FILES) | _native_sources(root))


def streaming_dependency_digest(root):
    return _file_digest(root, _native_sources(root) | {
        'vendor/streaming.lock.json', 'scripts/install_streaming.ps1',
        'scripts/patch_moonlight.py', 'scripts/build_display_helper.ps1',
        'scripts/prepare_streaming.py',
    })


def install_state(root):
    try:
        state = json.loads((root/'config/update-state.json').read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_install_state(root, state):
    directory = root/'config'
    directory.mkdir(parents=True, exist_ok=True)
    temporary_dir = root/'logs/runtime'
    temporary_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='update-receipt-', dir=temporary_dir)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(state, stream)
        os.replace(name, directory/'update-state.json')
    finally:
        if os.path.exists(name):
            os.unlink(name)


def record_dependency_install(root):
    save_install_state(root, {
        'schema': 1, 'pending': False, 'digest': dependency_digest(root),
        'streaming_digest': streaming_dependency_digest(root),
    })


def require_dependencies_ready(root):
    if install_state(root).get('pending'):
        raise RuntimeError('Dependency update is incomplete. Choose Update again to finish automatically.')


def assert_bridge_stopped(root):
    """Installer preflight must work even after a partially failed pip update."""
    try:
        saved = json.loads((root/'logs/runtime/bridge-state.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    if not isinstance(saved, dict):
        return
    port, token = saved.get('control_port'), saved.get('control_token')
    if not isinstance(port, int) or not 1 <= port <= 65535 or not isinstance(token, str):
        return

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    request = urllib.request.Request(f'http://127.0.0.1:{port}/status',
                                     headers={'Authorization':'Bearer '+token})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=2) as response:
            current = json.loads(response.read(65536))
    except (OSError, ValueError, urllib.error.URLError):
        # Setup separately refuses all still-running project Python/engines,
        # even if a stopped/stale supervisor cannot answer its control socket.
        return
    if isinstance(current, dict) and current.get('instance') == saved.get('instance'):
        if current.get('phase') in {'running', 'starting', 'stopping'}:
            raise RuntimeError('Stop the bridge before installing dependency updates.')


def install_dependencies(root):
    # Keep this callable compatible with the Git and signed ZIP transactions.
    # The menu must unwind (including its alternate screen) without retaining
    # imported native DLLs while pip replaces the app's private environment.
    raise DependencyUpdateStarted()


def finish_pending_dependency_install(root, *, progress=None, output=None):
    powershell = Path(os.environ.get('SystemRoot', 'C:/Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
    if not install_state(root).get('pending'):
        raise RuntimeError('Dependency handoff did not have a pending update.')
    # Stay in the foreground, including on SSH. Do not create a Windows UI
    # session, request elevation, or report success before setup ends.
    command = [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive',
               '-ExecutionPolicy', 'Bypass', '-File', str(root/'setup.ps1'), '-UpdateOnly']
    if progress:
        progress(3, 'Installing dependencies (no administrator prompt)')
    if output is None:
        code = subprocess.run(command, cwd=root, stdin=subprocess.DEVNULL, check=False).returncode
    else:
        with subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, errors='replace') as setup:
            for line in setup.stdout:
                output(line)
            code = setup.wait()
    if code:
        raise RuntimeError('Dependency update failed. See the error above and retry Update.')
    if progress:
        progress(3, 'Verifying installed dependencies')
    state = install_state(root)
    if state.get('pending') or state.get('digest') != dependency_digest(root):
        raise RuntimeError('Dependency verification is incomplete. Retry Update.')


class RestartRequired(RuntimeError):
    """The update would change files a running bridge uses; nothing was replaced."""


class GitUnavailable(RuntimeError):
    """Git cannot be used for this install; the signed release feed still can."""


def git_binary():
    found = shutil.which('git')
    fallback = Path(os.environ.get('ProgramFiles', 'C:/Program Files'))/'Git/cmd/git.exe'
    if found:
        return found
    if fallback.is_file():
        return str(fallback)
    raise GitUnavailable('Git is missing.')


def git(root, *args):
    try:
        result = subprocess.run([git_binary(), '-C', str(root), *args], text=True,
            capture_output=True, timeout=90,
            env={**os.environ, 'GIT_TERMINAL_PROMPT':'0', 'GCM_INTERACTIVE':'never'},
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        raise GitUnavailable('Git update timed out.') from None
    except OSError:
        raise GitUnavailable('Git could not be started.') from None
    if result.returncode:
        # Avoid echoing credential-helper diagnostics or a credential-bearing URL.
        raise GitUnavailable('Git update failed.')
    return result.stdout.strip()


PACKAGE = 'windows'
# Paths (from the repository top) that count as a Windows update. Mac-only
# commits in the shared repository never prompt or change a Windows install.
WATCHED = ('windows/', 'access/')


def checkout_top(root):
    """Git checkout that owns this install: the folder itself or, in the shared
    mac/ + windows/ repository, its parent. None for ZIP installs."""
    root = Path(root)
    if (root/'.git').exists():
        return root
    if root.name.casefold() == PACKAGE and (root.parent/'.git').exists():
        return root.parent
    return None


def _package_changes(root, top, names):
    if Path(top).resolve() == Path(root).resolve():
        return names
    prefix = PACKAGE + '/'
    return [name[len(prefix):] for name in names if name.startswith(prefix)]


def check_updates(root):
    if checkout_top(root) is None:
        from .release_updates import latest
        return latest(root)
    try:
        return _check_git(root)
    except GitUnavailable:
        from .release_updates import latest
        return latest(root)


def _check_git(root):
    top_dir = checkout_top(root)
    config = json.loads((root/'project.json').read_text())
    try:
        top = git(top_dir, 'rev-parse', '--show-toplevel')
        if Path(top).resolve() != Path(top_dir).resolve():
            raise RuntimeError('This folder is not the repository root.')
    except RuntimeError as exc:
        raise GitUnavailable('This folder is not a usable Git clone.') from exc
    remote = git(root, 'remote', 'get-url', 'origin')
    expected = config['repository']
    ssh = 'git@github.com:' + expected.removeprefix('https://github.com/')
    if remote.rstrip('/') not in {expected, expected.removesuffix('.git'), ssh}:
        raise GitUnavailable('Origin does not match this software repository.')
    branch = config['branch']
    if git(root, 'branch', '--show-current') != branch:
        raise GitUnavailable('Not on the supported '+branch+' branch.')
    git(root, 'fetch', '--quiet', 'origin', branch)
    target = git(root, 'rev-parse', 'FETCH_HEAD')
    ahead = int(git(top_dir, 'rev-list', '--count', target+'..HEAD'))
    if Path(top_dir).resolve() == Path(root).resolve():
        behind = int(git(top_dir, 'rev-list', '--count', 'HEAD..'+target))
    else:
        behind = int(git(top_dir, 'rev-list', '--count', 'HEAD..'+target, '--', *WATCHED))
    return {'ahead':ahead, 'behind':behind, 'target':target}


def update(root, *, active=False, apply_live=None, install_components=None, progress=None):
    """Update any install. Git is optional: ZIP installs, copied folders and
    clones whose git is missing or broken all use the signed release feed."""
    def from_release():
        from .release_updates import update_package
        return update_package(root,active=active,apply_live=apply_live,
                              install_components=install_components,progress=progress)
    if checkout_top(root) is None:
        return from_release()
    try:
        return _update_git(root, active=active, apply_live=apply_live,
                           install_components=install_components, progress=progress)
    except GitUnavailable:
        return from_release()


def _update_git(root, *, active=False, apply_live=None, install_components=None, progress=None):
    top_dir = checkout_top(root)
    if progress:
        progress(0, 'Checking GitHub for updates')
    info = _check_git(root)
    if info['ahead']:
        raise RuntimeError('This checkout has local commits. Push/review them first; automatic update will not rewrite history.')
    pending = install_state(root).get('pending') or install_state(root).get('digest') != dependency_digest(root)
    if not info['behind'] and not pending:
        return 'Already up to date with GitHub.'
    if progress:
        progress(1, 'Checking local files and update requirements')
    if git(root, 'status', '--porcelain', '--untracked-files=no'):
        # Tracked files differ from HEAD (for example after a release update was
        # applied over this clone). The signed release path keeps a backup.
        raise GitUnavailable('Tracked files differ from the repository.')
    changes = _package_changes(root, top_dir, git(top_dir, 'diff', '--name-only', 'HEAD', info['target']).splitlines()) if info['behind'] else []
    needs_setup = pending or any(name.startswith(('native/', 'scripts/', 'vendor/', 'config/'))
                      or name in {'requirements.txt','setup.ps1','setup.cmd'} for name in changes)
    if active and needs_setup:
        raise RestartRequired('This update changes installed dependencies. Stop the bridge first, then choose Update. The current connection was left running.')
    if progress:
        progress(2, 'Installing source changes' if info['behind'] else 'Preparing dependency repair')
    if info['behind']:
        git(root, 'merge', '--ff-only', info['target'])
    if needs_setup:
        # Persist before handing off so cancellation/failure can be retried even
        # when the Git checkout is already at the newest commit.
        save_install_state(root, {**install_state(root), 'pending':True})
        try:
            if progress:
                progress(3, 'Preparing to install dependencies')
            (install_components or install_dependencies)(root)
        except DependencyUpdateStarted:
            raise
        except Exception as exc:
            raise RuntimeError('Dependency installation did not finish. Choose Update again to retry; local settings were kept.') from exc
        if install_state(root).get('pending') or install_state(root).get('digest') != dependency_digest(root):
            raise RuntimeError('Dependency verification is incomplete. Choose Update again to retry.')
        return 'Updated from GitHub. Dependencies were installed and verified automatically.'
    if active and apply_live:
        if progress:
            progress(3, 'Applying update to the running bridge')
        apply_live()
        return 'Updated from GitHub and applied. Your URL is unchanged.'
    return 'Updated from GitHub. Changes take effect on the next launch.'


if __name__ == '__main__':
    import sys
    root = Path(__file__).resolve().parents[1]
    if sys.argv[1:] == ['--record-install']:
        record_dependency_install(root)
    elif sys.argv[1:] == ['--begin-install']:
        save_install_state(root, {**install_state(root), 'pending':True})
    else:
        raise SystemExit('This internal command only manages dependency installation receipts.')
