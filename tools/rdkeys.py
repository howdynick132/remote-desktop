#!/usr/bin/env python3
"""Nick's access-key tool. Run on Nick's Mac only; no dependencies.

    python3 tools/rdkeys.py init                # once: create the issuer key
    python3 tools/rdkeys.py issue "Alex" [--days 365]
    python3 tools/rdkeys.py list
    python3 tools/rdkeys.py revoke Alex         # by name or key id
    python3 tools/rdkeys.py publish [--push]    # commit access/revocations.json to main

The issuer private key and the ledger of issued keys live in
~/.remote-desktop-keys (or $RDKEYS_HOME), never in this repository. Back that
folder up somewhere private: without it you can't issue or revoke keys, and a
new issuer key would invalidate every key you've sent.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tools'))
import access_core  # noqa: E402

CORE = REPO / 'tools/access_core.py'
COPIES = (REPO / 'mac/mac_remote/access.py', REPO / 'windows/pre_vnc/access.py')
REVOCATIONS = REPO / 'access/revocations.json'
PUBLIC_LINE = re.compile(r'^ISSUER_PUBLIC_KEY = .*$', re.MULTILINE)


def home() -> Path:
    return Path(os.environ.get('RDKEYS_HOME') or Path.home() / '.remote-desktop-keys')


def _private_write(path: Path, text: str):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    temporary = path.with_name(path.name + '.tmp')
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
        handle.write(text)
    os.replace(temporary, path)
    os.chmod(path, 0o600)


def seed() -> bytes:
    path = home() / 'issuer.seed'
    if not path.exists():
        raise SystemExit('No issuer key yet. Run: python3 tools/rdkeys.py init')
    return bytes.fromhex(path.read_text().strip())


def ledger() -> dict:
    path = home() / 'issued.json'
    return json.loads(path.read_text()) if path.exists() else {'keys': [], 'seq': 0}


def save_ledger(data: dict):
    _private_write(home() / 'issued.json', json.dumps(data, indent=2) + '\n')


def sync(public_hex: str | None = None):
    """Copy the shared module into both apps, stamping the issuer public key."""
    text = CORE.read_text()
    if public_hex:
        text = PUBLIC_LINE.sub(f"ISSUER_PUBLIC_KEY = '{public_hex}'", text, count=1)
        CORE.write_text(text)
    for copy in COPIES:
        copy.write_text(text)


def cmd_init(args):
    path = home() / 'issuer.seed'
    if path.exists():
        public = access_core.public_key(seed()).hex()
        print('Issuer key already exists; kept it. Public key stamped into both apps.')
    else:
        value = secrets.token_bytes(32)
        _private_write(path, value.hex() + '\n')
        public = access_core.public_key(value).hex()
        print(f'Created issuer key at {path} (owner-only). Back up {home()} privately.')
    sync(public)
    if not REVOCATIONS.exists():
        write_revocations(ledger())
    print('Commit tools/access_core.py, mac/mac_remote/access.py, windows/pre_vnc/access.py '
          'and access/revocations.json.')


def write_revocations(data: dict):
    data['seq'] = int(data.get('seq', 0)) + 1
    revoked = [key['kid'] for key in data['keys'] if key.get('revoked')]
    document = access_core.sign_revocations(seed(), data['seq'], revoked)
    REVOCATIONS.parent.mkdir(exist_ok=True)
    REVOCATIONS.write_text(json.dumps(document, indent=2) + '\n')
    save_ledger(data)


def cmd_issue(args):
    data = ledger()
    now = int(time.time())
    kid = secrets.token_hex(6)
    claims = {'v': 1, 'kid': kid, 'sub': args.name, 'iat': now,
              'exp': now + args.days * 86400 if args.days else None}
    key = access_core.issue_key(seed(), claims)
    access_core.parse_key(key, issuer=access_core.public_key(seed()))
    data['keys'].append({'kid': kid, 'name': args.name, 'issued': now,
                         'expires': claims['exp'], 'revoked': None})
    save_ledger(data)
    if args.out:
        _private_write(Path(args.out), key + '\n')
        print(f'Key {kid} for {args.name} written to {args.out}. Send it privately.')
    else:
        print(key)
        print(f'\n^ key {kid} for {args.name}. Send it privately (it works like a password).',
              file=sys.stderr)


def _when(value):
    return datetime.datetime.fromtimestamp(value).strftime('%Y-%m-%d') if value else '-'


def cmd_list(args):
    keys = ledger()['keys']
    if not keys:
        print('No keys issued yet.')
    for key in keys:
        state = 'REVOKED ' + _when(key['revoked']) if key.get('revoked') else 'active'
        print(f"{key['kid']}  {key['name']:<20} issued {_when(key['issued'])}  "
              f"expires {_when(key['expires'])}  {state}")


def cmd_revoke(args):
    data = ledger()
    matches = [k for k in data['keys'] if args.who in {k['kid'], k['name']} and not k.get('revoked')]
    if not matches:
        raise SystemExit('No active key matches ' + args.who + '. See: rdkeys.py list')
    for key in matches:
        key['revoked'] = int(time.time())
    write_revocations(data)
    print('Revoked ' + ', '.join(k['kid'] + ' (' + k['name'] + ')' for k in matches) + '.')
    print('It takes effect once access/revocations.json is on main: '
          'python3 tools/rdkeys.py publish --push')


def cmd_publish(args):
    def git(*command):
        return subprocess.run(['git', '-C', str(REPO), *command], check=True,
                              capture_output=True, text=True).stdout.strip()
    if git('branch', '--show-current') != 'main':
        raise SystemExit('Switch this checkout to main first (git switch main && git pull).')
    other = [line for line in git('status', '--porcelain').splitlines()
             if not line.endswith('access/revocations.json')]
    if other:
        raise SystemExit('Other local changes exist; commit or stash them first.')
    git('add', 'access/revocations.json')
    if not git('diff', '--cached', '--name-only'):
        print('Nothing new to publish.')
        return
    git('commit', '-m', 'Update access-key revocations')
    if args.push:
        git('push', 'origin', 'main')
        print('Published. Revoked keys stop working on their next start.')
    else:
        print('Committed. Push with: git push origin main')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('init').set_defaults(func=cmd_init)
    issue = sub.add_parser('issue')
    issue.add_argument('name')
    issue.add_argument('--days', type=int, default=0, help='expire after N days (default never)')
    issue.add_argument('--out', help='write the key to this file instead of printing it')
    issue.set_defaults(func=cmd_issue)
    sub.add_parser('list').set_defaults(func=cmd_list)
    revoke = sub.add_parser('revoke')
    revoke.add_argument('who', help='key id or name')
    revoke.set_defaults(func=cmd_revoke)
    publish = sub.add_parser('publish')
    publish.add_argument('--push', action='store_true')
    publish.set_defaults(func=cmd_publish)
    sub.add_parser('sync', help=argparse.SUPPRESS).set_defaults(func=lambda a: sync())
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == '__main__':
    main()
