"""Replaceable gateway. Private supervisor IPC uses inherited pipes, never HTTP.

Only application source is copied into each build. Credentials stay in the
installed root; login state crosses a trusted pipe in memory, not a state file.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import deque
import hashlib
import hmac
import json
import logging
from pathlib import Path
import sys
from dataclasses import replace

from aiohttp import web

from .config import load_settings
from .gateway import create_app, SESSIONS_KEY, THROTTLE_KEY, STREAMING_KEY

MAX_IPC = 1024 * 1024


def export_sessions(app):
    store = app[SESSIONS_KEY]
    return {
        'password_hash': hashlib.sha256(store.settings.gateway_password.encode()).hexdigest(),
        'key': store.signing_key.hex(),
        'sessions': {key: value for key, value in store.sessions.items() if store.valid_id(key)},
        'failures': {key: list(value) for key, value in app[THROTTLE_KEY].failures.items()},
    }


def import_sessions(app, state):
    store = app[SESSIONS_KEY]
    current = hashlib.sha256(store.settings.gateway_password.encode()).hexdigest()
    if not hmac.compare_digest(current, state.get('password_hash', '')):
        return False  # A password change must invalidate previous cookies.
    key = bytes.fromhex(state['key'])
    if len(key) != 32:
        raise ValueError('Invalid session signing key')
    store.signing_key = key
    store.sessions = {key: {'created': float(value['created']), 'last_input': float(value['last_input'])}
                      for key, value in state['sessions'].items()}
    store.active_session = None
    for key in list(store.sessions):
        if not store.valid_id(key):
            store.sessions.pop(key, None)
    app[THROTTLE_KEY].failures.update({key: deque(value) for key, value in state.get('failures', {}).items()})
    return True


async def serve(root: Path, owner: int):
    settings = load_settings(root)
    settings = replace(settings, web_root=Path(__file__).resolve().parents[1] / 'web')
    app = create_app(settings)
    app[STREAMING_KEY].owner_pid = owner  # Retain the stable supervisor's safety lease.
    app[STREAMING_KEY].warmup_suspended = True  # Preflight must remain non-mutating.
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=3)

    def reply(value):
        sys.stdout.write(json.dumps(value, separators=(',', ':')) + '\n')
        sys.stdout.flush()

    try:
        await runner.setup()
        await web.TCPSite(runner, '127.0.0.1', 0).start()
        reply({'port': runner.addresses[0][1], 'prewarm_protocol': 1})
        while True:
            line = await asyncio.to_thread(sys.stdin.buffer.readline, MAX_IPC + 1)
            if not line:
                break  # Parent exit/kill closes its pipe: no orphan gateway.
            if len(line) > MAX_IPC:
                raise ValueError('Supervisor command too large')
            request = json.loads(line)
            try:
                operation = request['op']
                if operation == 'sessions':
                    reply({'state': export_sessions(app)})
                elif operation == 'import':
                    reply({'imported': import_sessions(app, request['state'])})
                elif operation == 'refresh_worker':
                    if app[STREAMING_KEY].enabled:
                        await app[STREAMING_KEY].ensure_console_agent(restart=True)
                    app[STREAMING_KEY].warmup_suspended = False
                    reply({'ok': True})
                elif operation == 'activate':
                    app[STREAMING_KEY].warmup_suspended = False
                    reply({'ok': True})
                elif operation == 'stop':
                    break
                else:
                    raise ValueError('Unknown supervisor command')
            except Exception:
                logging.exception('Gateway supervisor command failed')
                reply({'error': 'Gateway supervisor command failed'})
    finally:
        await runner.cleanup()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--owner', type=int, required=True)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(serve(args.root, args.owner))


if __name__ == '__main__':
    main()
