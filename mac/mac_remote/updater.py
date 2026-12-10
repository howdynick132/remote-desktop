"""Update the Mac version from GitHub without touching the Windows version.

Both versions share one repository (mac/ and windows/). The Mac update command
only counts and applies commits that change mac/ (or the shared access list);
a Windows-only release never prompts or restarts anything here.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess

from .background import InstanceLock

PACKAGE = 'mac'
WATCHED = ('mac/', 'access/')
NEEDS_REBUILD = ('mac/Sources/', 'mac/native/', 'mac/Package.swift', 'mac/script/build')
NEEDS_SETUP = ('mac/requirements.txt',)


def git(top, *args, timeout=90):
    executable = shutil.which('git') or '/usr/bin/git'
    try:
        result = subprocess.run([executable, '-C', str(top), *args], text=True, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout,
                                env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'})
    except subprocess.TimeoutExpired:
        raise RuntimeError('Git update timed out. Check Internet access and retry.') from None
    if result.returncode:
        raise RuntimeError('Git update failed. Check network access; no local files were reset.')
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
               'git@github.com:' + expected.removeprefix('https://github.com/')}
    if remote not in allowed:
        raise RuntimeError('Origin does not match this software repository. Nothing was changed.')
    branch = config['branch']
    if git(top, 'branch', '--show-current') != branch:
        raise RuntimeError('Switch to the ' + branch + ' branch before updating.')
    reference = f'refs/remotes/origin/{branch}'
    git(top, 'fetch', '--quiet', '--no-write-fetch-head', 'origin', f'refs/heads/{branch}:{reference}')
    target = git(top, 'rev-parse', reference)
    ahead, behind = _counts(top, target)
    return {'ahead': ahead, 'behind': behind, 'target': target}


def update(root: Path, *, running=False, progress=None, output=None) -> str:
    report = progress or (lambda *_: None)
    report(0, 'Checking GitHub for Mac updates')
    info = check_updates(root)
    top = checkout_top(root)
    if info['ahead']:
        raise RuntimeError('This checkout has local commits. Push or remove them first; '
                           'the updater never rewrites history.')
    if not info['behind']:
        return 'Already up to date.'
    if running:
        raise RuntimeError('Stop the bridge first (remote --stop), then run remote --upgrade.')
    lock = InstanceLock(root)
    if not lock.acquire():
        raise RuntimeError('Stop the bridge first (remote --stop), then run remote --upgrade.')
    try:
        report(1, 'Checking the local checkout')
        if git(top, 'status', '--porcelain', '--untracked-files=normal'):
            raise RuntimeError('Local changes or untracked files were found. Commit or move them '
                               'first; nothing was overwritten.')
        changes = git(top, 'diff', '--name-only', 'HEAD', info['target']).splitlines()
        report(2, 'Fast-forwarding the Mac checkout')
        git(top, 'merge', '--ff-only', '--no-overwrite-ignore', info['target'])
    finally:
        lock.close()
    report(3, 'Preparing upgrade summary')
    notes = ['Updated the Mac version from GitHub.']
    if any(name.startswith(NEEDS_SETUP) for name in changes):
        project = shlex.quote(str(top / PACKAGE))
        notes.append(f'Python packages changed: run (cd {project} && .venv/bin/python -m pip install -r requirements.txt)')
    if any(name.startswith(NEEDS_REBUILD) for name in changes):
        notes.append('Native code changed: run script/build_and_run.sh --build-only')
    notes.append('Start it again to use the new version.')
    summary = ' '.join(notes)
    if output is not None:
        output(summary)
    return summary
