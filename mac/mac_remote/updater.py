"""Update the Mac version from GitHub without touching the Windows version.

Both versions share one repository (mac/ and windows/). The Mac update command
only counts and applies commits that change mac/ (or the shared access list);
a Windows-only release never prompts or restarts anything here.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

from .background import InstanceLock
from .display import atomic_json

PACKAGE = 'mac'
WATCHED = ('mac/', 'access/', 'windows/pre_vnc/acme_dns.py', 'windows/pre_vnc/name_service.py',
           'windows/pre_vnc/frontdoor.py')
NEEDS_REBUILD = ('mac/Sources/', 'mac/native/', 'mac/Package.swift', 'mac/script/build')
UPDATE_RECEIPT = 'logs/runtime/git-update.json'


class RestartRequired(RuntimeError):
    pass


def git(top, *args, timeout=90):
    executable = shutil.which('git') or '/usr/bin/git'
    try:
        result = subprocess.run([executable, '-C', str(top), *args], text=True, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout,
                                env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'})
    except subprocess.TimeoutExpired:
        raise RuntimeError('Git update timed out. Check Internet access and retry.') from None
    if result.returncode:
        if args[0] == 'merge':
            raise RuntimeError('Git could not fast-forward safely. Check for local edits, files in the way, or a concurrent Git operation.')
        raise RuntimeError(f'Git {args[0]} failed. Check the checkout and GitHub connection, then retry.')
    return result.stdout.strip()


def checkout_top(root: Path):
    """Repository root for a mac/ folder inside a clone, else None."""
    root = Path(root).resolve()
    if root.name == PACKAGE and (root.parent / '.git').exists():
        return root.parent
    return None


def _counts(top, target):
    ahead = int(git(top, 'rev-list', '--count', target + '..HEAD'))
    behind = int(git(top, 'rev-list', '--count', 'HEAD..' + target, '--', *WATCHED))
    return ahead, behind


def check_updates(root: Path) -> dict:
    top = checkout_top(root)
    if top is None:
        raise RuntimeError('Updates need a Git clone of the repository (the mac/ folder inside it).')
    config = json.loads((Path(root) / 'project.json').read_text())
    remote = git(top, 'remote', 'get-url', 'origin').rstrip('/')
    expected = config['repository']
    allowed = {expected, expected.removesuffix('.git'),
               'git@github.com:' + expected.removeprefix('https://github.com/'),
               'ssh://git@github.com/' + expected.removeprefix('https://github.com/')}
    if remote not in allowed:
        raise RuntimeError('Origin does not match this software repository. Nothing was changed.')
    branch = config['branch']
    if git(top, 'branch', '--show-current') != branch:
        raise RuntimeError('Switch to the ' + branch + ' branch before updating.')
    reference = f'refs/remotes/origin/{branch}'
    git(top, 'fetch', '--quiet', '--no-tags', '--no-write-fetch-head', 'origin', f'refs/heads/{branch}:{reference}')
    target = git(top, 'rev-parse', reference)
    ahead, behind = _counts(top, target)
    return {'ahead': ahead, 'behind': behind, 'target': target}


def install_pending(root, report):
    receipt = root / UPDATE_RECEIPT
    plan = json.loads(receipt.read_text())
    actions = plan['actions']
    commands = {
        'Python dependencies': [str(root / '.venv/bin/python'), '-m', 'pip', 'install', '-r', 'requirements.txt'],
        'Mac host': ['/bin/bash', 'script/build_and_run.sh', '--build-only'],
    }
    while actions:
        action = actions[0]
        report(3, f'Updating {action}')
        try:
            subprocess.run(commands[action], cwd=root, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=450, check=True)
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError(f'{action} could not be updated. Run Update again to retry.') from None
        actions.pop(0)
        atomic_json(receipt, plan)
    receipt.unlink(missing_ok=True)


def update(root: Path, *, running=False, progress=None, output=None) -> str:
    report = progress or (lambda *_: None)
    report(0, 'Fetching the GitHub update')
    info = check_updates(root)
    top = checkout_top(root)
    receipt = root / UPDATE_RECEIPT
    lock = InstanceLock(root, name='git-update.lock')
    try:
        if not lock.acquire():
            raise RuntimeError('Another update is already running.')
        try:
            pending = json.loads(receipt.read_text())
        except FileNotFoundError:
            pending = None
        head = git(top, 'rev-parse', 'HEAD')
        target = info['target'] if info['behind'] else head
        if info['ahead'] and info['behind']:
            raise RuntimeError('The checkout has diverged from GitHub. Update requires a fast-forward.')
        changes = git(top, 'diff', '--name-only', head, target).splitlines() if head != target else []
        actions = []
        if pending and pending.get('target') in {head, target}:
            actions.extend(pending['actions'])
        if 'mac/requirements.txt' in changes:
            actions.append('Python dependencies')
        if any(name.startswith(NEEDS_REBUILD) for name in changes):
            actions.append('Mac host')
        if actions and running:
            raise RestartRequired('A Mac dependency update needs a bridge restart.')
        if actions:
            atomic_json(receipt, {'target': target, 'actions': list(dict.fromkeys(actions))})
        if head != target:
            report(2, 'Fast-forwarding the checkout')
            git(top, 'merge', '--ff-only', '--no-overwrite-ignore', target)
        if actions:
            install_pending(root, report)
        installed = json.loads((root / 'project.json').read_text())['version']
    finally:
        lock.close()
    if head == target and not actions:
        return f'Mac {installed} is up to date.'
    suffix = ' The active session keeps its link. Start again after stopping to use the new code.' if running else ''
    return f'Installed Mac {installed}.' + suffix
