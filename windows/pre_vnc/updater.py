"""Update source checkouts and hand off dependency installation."""
from __future__ import annotations

import json
import hashlib
from functools import partial
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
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


def run_setup(root, mode, *, timeout, output=None):
    system = Path(os.environ.get('SystemRoot', 'C:/Windows'))/'System32'
    powershell = system/'WindowsPowerShell/v1.0/powershell.exe'
    command = [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive',
               '-ExecutionPolicy', 'Bypass', '-File', str(root/'setup.ps1'), mode]
    if output is None:
        with subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL) as setup:
            try:
                return setup.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _terminate_setup(setup, system)
    else:
        # A file lets the menu show progress without waiting indefinitely for
        # EOF if a native child inherited PowerShell's output handle.
        with tempfile.TemporaryDirectory(prefix='remote-setup-') as directory:
            log = Path(directory)/'setup.log'
            with log.open('wb') as stdout, log.open(errors='replace') as reader:
                with subprocess.Popen(command, cwd=root, stdin=subprocess.DEVNULL,
                                      stdout=stdout, stderr=subprocess.STDOUT) as setup:
                    deadline = time.monotonic() + timeout
                    try:
                        while setup.poll() is None:
                            for line in reader.readlines(65536):
                                output(line)
                            if time.monotonic() >= deadline:
                                raise subprocess.TimeoutExpired(command, timeout)
                            time.sleep(0.1)
                        for line in reader:
                            output(line)
                        return setup.returncode
                    except BaseException as exc:
                        _terminate_setup(setup, system)
                        if not isinstance(exc, subprocess.TimeoutExpired):
                            raise
    raise RuntimeError('Installation check or repair timed out. Retry when Windows is ready.')


def _terminate_setup(setup, system):
    if setup.poll() is not None:
        return
    try:
        subprocess.run([str(system/'taskkill.exe'), '/PID', str(setup.pid), '/T', '/F'],
                       timeout=8, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        if setup.poll() is None:
            setup.kill()


def repair_installation(root, *, active=False, output=None):
    if os.name != 'nt' or not (root/'setup.ps1').is_file():
        return
    code = run_setup(root, '-CheckHealth' if active else '-HealthOnly',
                     timeout=30 if active else 450, **({'output': output} if output is not None else {}))
    if active and code == 3:
        raise RestartRequired('Stop the bridge before repairing missing components.')
    if code:
        raise RuntimeError('Installation health check failed. See the setup error and retry.')


def finish_pending_dependency_install(root, *, progress=None, output=None):
    if not install_state(root).get('pending'):
        raise RuntimeError('Dependency handoff did not have a pending update.')
    if progress:
        progress(3, 'Installing dependencies (no administrator prompt)')
    # UpdateOnly verifies and repairs install health before recording success.
    code = run_setup(root, '-UpdateOnly', timeout=450, output=output)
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
    """No Git executable was found."""


def git_binary():
    found = shutil.which('git')
    if found:
        return found
    for base in (os.environ.get('ProgramW6432'), os.environ.get('ProgramFiles'),
                 os.environ.get('ProgramFiles(x86)'), os.environ.get('LOCALAPPDATA')):
        if base:
            for relative in ('Git/cmd/git.exe', 'Programs/Git/cmd/git.exe'):
                candidate = Path(base) / relative
                if candidate.is_file():
                    return str(candidate)
    raise GitUnavailable('Git is missing.')


def _git_receiving(command, options, receive):
    """Use Git's own object counts without publishing its raw stderr."""
    receiving = re.compile(rb'^(?:Receiving|Unpacking) objects:\s*\d+%\s*\((\d+)/(\d+)\)')
    deadline = time.monotonic() + 90
    with tempfile.TemporaryDirectory(prefix='remote-fetch-') as directory:
        log = Path(directory) / 'fetch.log'
        with log.open('wb') as output, log.open('rb') as reader:
            with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=output, **options) as process:
                partial = b''
                last = None
                try:
                    while True:
                        code = process.poll()
                        partial += reader.read()
                        if code is None:
                            records = re.split(rb'[\r\n]', partial)
                            partial = records.pop()
                        else:
                            records = re.split(rb'[\r\n]', partial)
                        for record in records:
                            if match := receiving.match(record):
                                counts = int(match[1]), int(match[2])
                                if counts != last and 0 <= counts[0] <= counts[1] and counts[1] > 0:
                                    receive(counts)
                                    last = counts
                        if code is not None:
                            return subprocess.CompletedProcess(command, code, stdout='')
                        if time.monotonic() >= deadline:
                            raise subprocess.TimeoutExpired(command, 90)
                        time.sleep(.10)
                finally:
                    if process.poll() is None:
                        process.kill()


def git(root, *args, receive=None, timeout=90):
    command = [git_binary(), '-c', 'safe.directory=*', '-C', str(root), *args]
    options = {
        'env': {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GCM_INTERACTIVE': 'never'},
        'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    }
    try:
        if receive is None:
            result = subprocess.run(command, text=True, encoding='utf-8', errors='replace',
                                    capture_output=True, timeout=timeout, **options)
        else:
            options['env']['LC_ALL'] = 'C'
            result = _git_receiving(command, options, receive)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'Git {args[0]} timed out. Retry Update.') from None
    except OSError:
        raise RuntimeError('Git could not be started. Check your Git installation.') from None
    if result.returncode:
        # Do not echo stderr: it can contain credentials or remote URLs.
        raise RuntimeError(f'Git {args[0]} failed (exit {result.returncode}). Run the Windows repair command in README.md.')
    return result.stdout.strip()


PACKAGE = 'windows'
WATCHED = ('windows/', 'access/')


def checkout_top(root):
    """Find the .git directory or worktree marker for the Windows install."""
    root = Path(root)
    if (root/'.git').exists():
        return root
    if root.name.casefold() == PACKAGE and (root.parent/'.git').exists():
        return root.parent
    return None


def check_updates(root):
    top = checkout_top(root)
    if top is not None:
        try:
            return _check_git(root, top)
        except GitUnavailable:
            pass
    from .release_updates import latest
    return latest(root)


def _git_update_branch(root, top, run_git):
    resolved = run_git(top, 'rev-parse', '--show-toplevel')
    try:
        matches = top.samefile(resolved)
    except OSError:
        matches = False
    if not matches:
        raise RuntimeError('Git reported a different checkout root. Run the Windows repair command in README.md.')
    config = json.loads((root/'project.json').read_text())
    remote = run_git(top, 'remote', 'get-url', 'origin')
    expected = config['repository']
    if expected.startswith('https://github.com/'):
        name = expected.removeprefix('https://github.com/').removesuffix('.git')
        allowed = ('https://github.com/' + name, 'git@github.com:' + name,
                   'ssh://git@github.com/' + name)
        valid = remote.rstrip('/').removesuffix('.git').casefold() in {
            url.casefold() for url in allowed}
    else:
        valid = remote == expected
    if not valid:
        raise RuntimeError('Git origin does not match this software repository. Run the Windows repair command in README.md.')
    return config['branch']


def menu_update_available(root):
    """One bounded, read-only check from the menu. Never reset or refresh shared Git refs."""
    top = checkout_top(root)
    if top is not None:
        try:
            quick_git = partial(git, timeout=5)
            branch = _git_update_branch(root, top, quick_git)
            remote_ref = 'refs/heads/' + branch
            response = quick_git(top, 'ls-remote', '--exit-code', 'origin', remote_ref)
            target, _, name = response.partition('\t')
            if name != remote_ref or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', target):
                raise RuntimeError('GitHub did not return the update branch')
            installed = quick_git(top, 'rev-parse', 'HEAD')
            if installed == target:
                return False
            try:
                quick_git(top, 'cat-file', '-e', target + '^{commit}')
            except GitUnavailable:
                raise
            except RuntimeError:
                # A new tip may be needed to check Windows paths. Store only
                # its objects so this probe cannot race the manual updater's ref.
                quick_git(top, 'fetch', '--quiet', '--no-tags', '--no-write-fetch-head',
                          '--no-auto-maintenance', '--refmap=', 'origin', target)
            paths = () if top == root else ('--', *WATCHED)
            behind = int(quick_git(top, 'rev-list', '--count', installed + '..' + target, *paths))
            return behind > 0
        except GitUnavailable:
            pass
    from .release_updates import fetch, latest
    return bool(latest(root, get=partial(fetch, timeout=5))['behind'])


def _check_git(root, top, *, receive=None):
    branch = _git_update_branch(root, top, git)
    ref = 'refs/remotes/origin/' + branch
    refspec = f'+refs/heads/{branch}:{ref}'
    if receive is None:
        git(top, 'fetch', '--quiet', 'origin', refspec)
    else:
        git(top, 'fetch', '--progress', 'origin', refspec, receive=receive)
    target = git(top, 'rev-parse', ref)
    ahead = int(git(top, 'rev-list', '--count', target+'..HEAD'))
    paths = () if top == root else ('--', *WATCHED)
    behind = int(git(top, 'rev-list', '--count', 'HEAD..'+target, *paths))
    return {'ahead': ahead, 'behind': behind, 'target': target}


def update(root, *, active=False, apply_live=None, install_components=None, progress=None, output=None):
    top = checkout_top(root)
    if top is not None:
        try:
            return _update_git(root, top, active=active, install_components=install_components,
                               progress=progress, output=output)
        except GitUnavailable:
            pass
    from .release_updates import update_package
    return update_package(root, active=active, apply_live=apply_live,
                          install_components=install_components, progress=progress, output=output)


def _reset_checkout(root, top, target):
    config = root/'config'
    backup = Path(tempfile.mkdtemp(prefix='remote-desktop-config-'))
    try:
        if config.is_dir():
            shutil.copytree(config, backup/'config', symlinks=True)
        git(top, 'reset', '--hard', target)
        # Keep freshly checked-out defaults and restore missing local files.
        # reset leaves ignored state alone unless it obstructs a tracked path.
        saved = backup/'config'
        if saved.is_dir():
            for path in saved.rglob('*'):
                destination = config/path.relative_to(saved)
                if (path.is_file() and not path.is_symlink() and not destination.exists()
                        and not destination.is_symlink()):
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, destination)
    except Exception as exc:
        raise RuntimeError(f'{exc} Configuration backup directory: {backup}') from exc
    shutil.rmtree(backup)


def _update_git(root, top, *, active=False, install_components=None, progress=None, output=None):
    if progress:
        progress(0, 'Checking GitHub for updates')
    if progress and output is not None:
        def receive(counts):
            progress(1, 'Fetching source changes', transfer=counts, unit='objects')
        info = _check_git(root, top, receive=receive)
    else:
        info = _check_git(root, top)
    pending = install_state(root).get('pending') or install_state(root).get('digest') != dependency_digest(root)
    # A prior signed updater can leave a clone at the right commit with changed
    # tracked files. Repair those too, without cleaning ignored runtime files.
    dirty = bool(git(top, 'status', '--porcelain', '--untracked-files=no'))
    reset = info['behind'] or info['ahead'] or dirty
    if not reset and not pending:
        repair_installation(root, active=active, **({'output': output} if output is not None else {}))
        return 'Already up to date with GitHub.'
    if active:
        raise RestartRequired('Stop the bridge before installing the Git update.')
    if progress:
        progress(1, 'Preparing the local installation')
        progress(2, 'Installing source changes' if reset else 'Preparing dependency repair')
    if reset:
        _reset_checkout(root, top, info['target'])
    save_install_state(root, {**install_state(root), 'pending': True})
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
    repair_installation(root, **({'output': output} if output is not None else {}))
    return 'Updated from GitHub. Dependencies were installed and verified automatically.'


if __name__ == '__main__':
    import sys
    root = Path(__file__).resolve().parents[1]
    if sys.argv[1:] == ['--record-install']:
        record_dependency_install(root)
    elif sys.argv[1:] == ['--begin-install']:
        save_install_state(root, {**install_state(root), 'pending':True})
    else:
        raise SystemExit('This internal command only manages dependency installation receipts.')
