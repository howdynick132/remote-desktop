"""Authenticated Git fast-forward updates; never reset/stash local work or secrets."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess


def git_binary():
    found = shutil.which('git')
    fallback = Path(os.environ.get('ProgramFiles', 'C:/Program Files'))/'Git/cmd/git.exe'
    if found:
        return found
    if fallback.is_file():
        return str(fallback)
    raise RuntimeError('Git is missing. Run setup.cmd to install it.')


def git(root, *args):
    result = subprocess.run([git_binary(), '-C', str(root), *args], text=True,
        capture_output=True, timeout=90,
        env={**os.environ, 'GIT_TERMINAL_PROMPT':'0', 'GCM_INTERACTIVE':'never'},
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        # Avoid echoing credential-helper diagnostics or a credential-bearing URL.
        raise RuntimeError('Git update failed. Check repository access/authentication and network connectivity; no local files were reset.')
    return result.stdout.strip()


def check_updates(root):
    config = json.loads((root/'project.json').read_text())
    try:
        top = git(root, 'rev-parse', '--show-toplevel')
        if Path(top).resolve() != root.resolve():
            raise RuntimeError('This folder is not the repository root.')
    except RuntimeError as exc:
        raise RuntimeError('Automatic updates require a Git clone. Clone the private repository shown in README.md, then run setup.cmd in that folder.') from exc
    remote = git(root, 'remote', 'get-url', 'origin')
    expected = config['repository']
    ssh = 'git@github.com:' + expected.removeprefix('https://github.com/')
    if remote.rstrip('/') not in {expected, expected.removesuffix('.git'), ssh}:
        raise RuntimeError('Origin does not match this software repository. It was not changed.')
    branch = config['branch']
    if git(root, 'branch', '--show-current') != branch:
        raise RuntimeError('Switch to the supported '+branch+' branch before updating.')
    git(root, 'fetch', '--quiet', 'origin', branch)
    ahead, behind = map(int, git(root, 'rev-list', '--left-right', '--count', 'HEAD...FETCH_HEAD').split())
    return {'ahead':ahead, 'behind':behind, 'target':git(root, 'rev-parse', 'FETCH_HEAD')}


def update(root, *, active=False, apply_live=None):
    info = check_updates(root)
    if info['ahead']:
        raise RuntimeError('This checkout has local commits. Push/review them first; automatic update will not rewrite history.')
    if not info['behind']:
        return 'Already up to date with GitHub.'
    if git(root, 'status', '--porcelain', '--untracked-files=normal'):
        raise RuntimeError('Local source changes/untracked files were found. Commit or preserve them first; nothing was overwritten.')
    changes = git(root, 'diff', '--name-only', 'HEAD', info['target']).splitlines()
    needs_setup = any(name.startswith(('native/', 'scripts/', 'vendor/', 'config/'))
                      or name in {'requirements.txt','setup.ps1','setup.cmd'} for name in changes)
    if active and needs_setup:
        raise RuntimeError('This update changes installed dependencies. Stop the bridge first, then choose Update. The current connection was left running.')
    git(root, 'merge', '--ff-only', info['target'])
    if active and apply_live:
        apply_live()
        return 'Updated from GitHub and applied. Your URL is unchanged.'
    if needs_setup:
        return 'Source updated. Run setup.cmd to refresh installed components before starting the bridge.'
    return 'Updated from GitHub. Changes take effect on the next launch.'
