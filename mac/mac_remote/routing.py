"""Pair with an optional Windows HTTPS front door for this Mac's active route."""

import asyncio
from contextlib import asynccontextmanager
import getpass
from ipaddress import IPv4Address
import json
from pathlib import Path
import secrets
import sys

from aiohttp import TCPConnector
from aiohttp.abc import AbstractResolver

from .display import atomic_json
from .resolver import wait_for_login

REPOSITORY = Path(__file__).resolve().parents[2]
if str(REPOSITORY) not in sys.path:
    sys.path.insert(0, str(REPOSITORY))

from windows.pre_vnc.frontdoor import CODE, DOMAIN, PUBLIC_LISTENER, RENEW_SECONDS, lease

PAIRING_FILE = 'config/host-pc-routing.json'


def read_pair(root):
    try:
        pair = json.loads((root / PAIRING_FILE).read_text())
        address = IPv4Address(pair['address'])
        code = pair['pairing_code']
        if private_host(address) and CODE.fullmatch(code):
            return str(address), code
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def private_host(address):
    return (address.is_private and not address.is_loopback and not address.is_unspecified
            and not address.is_link_local)


def routing_status(root):
    return 'Paired' if read_pair(root) else 'Off'


def configure(root):
    print('Enter the Windows host’s LAN IPv4 address, or leave it blank to turn routing off.')
    value = input('Host PC address: ').strip()
    if not value:
        (root / PAIRING_FILE).unlink(missing_ok=True)
        return 'Host PC routing turned off for the next session.'
    try:
        address = IPv4Address(value)
        if not private_host(address):
            raise ValueError
    except ValueError:
        raise ValueError('Enter the host PC’s private LAN IPv4 address.') from None
    code = getpass.getpass('Host PC pairing code: ').strip().lower()
    if CODE.fullmatch(code) is None:
        raise ValueError('Enter the 32-character pairing code from the host PC.')
    if not asyncio.run(lease(str(address), code, ['pair'])):
        raise RuntimeError('Could not pair with the host PC. Check its address, pairing code and firewall.')
    atomic_json(root / PAIRING_FILE, {'address': str(address), 'pairing_code': code})
    return 'Host PC routing saved for the next session.'


class PCResolver(AbstractResolver):
    def __init__(self, address):
        self.address = address

    async def resolve(self, host, port=0, family=0):
        return [{'hostname': host, 'host': self.address, 'port': PUBLIC_LISTENER,
                 'family': family, 'proto': 0, 'flags': 0}]

    async def close(self):
        pass


@asynccontextmanager
async def registered(pair, name, listener, gateway_id):
    """Keep the lease alive until the local Caddy route is released."""
    if pair is None or type(listener) is not int or not 1 <= listener <= 65535:
        yield False
        return
    host = f'{name}.{DOMAIN}'
    owner = secrets.token_hex(16)
    command = [host, listener, owner]
    active = await lease(*pair, ['register', *command])
    if not active:
        yield False
        return

    async def renew():
        while True:
            await asyncio.sleep(RENEW_SECONDS)
            await lease(*pair, ['register', *command])

    refresh = asyncio.create_task(renew())
    try:
        try:
            await wait_for_login(f'https://{host}', connector=TCPConnector(resolver=PCResolver(pair[0])),
                                 expected_gateway=gateway_id, timeout=5)
        except TimeoutError:
            routed = False
        else:
            routed = True
        yield routed
    finally:
        refresh.cancel()
        await asyncio.gather(refresh, return_exceptions=True)
        await lease(*pair, ['remove', *command])
