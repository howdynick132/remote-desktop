"""Per-key direct HTTPS using the Windows client's existing DNS and ACME service."""
import asyncio
import contextlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import signal
import ssl
import subprocess
import sys
import tempfile
import urllib.request

from . import access
from .display import atomic_json
from .provision import executable

# Use the same audited DNS-only client and ACME implementation as the Windows ZIP.
# This module is shipped in the split source checkout, including those files.
REPOSITORY = Path(__file__).resolve().parents[2]
if str(REPOSITORY) not in sys.path:
    sys.path.insert(0, str(REPOSITORY))

from windows.pre_vnc.acme_dns import AcmeClient, PARENT, cert_is_fresh
from windows.pre_vnc.name_service import DEFAULT_URL, NameClient

LISTENER = 8443
HOLDER = re.compile(r'[a-z0-9]{8}')
HOST_LABEL = re.compile(r'rd-[0-9a-f]{16}')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def prepare(root):
    stage = 'DNS registration'
    try:
        names = NameClient(DEFAULT_URL, access.read_key(root), opener=urllib.request.build_opener(NoRedirect()))
        holder = names.register()['id']
        if not isinstance(holder, str) or not HOLDER.fullmatch(holder):
            raise ValueError('Invalid DNS holder id')
        with urllib.request.urlopen('https://api.ipify.org', timeout=8) as response:
            public_ip = ipaddress.IPv4Address(response.read(64).decode().strip())
        if not public_ip.is_global:
            raise ValueError('Public IPv4 is unavailable')
        names.set_a(str(public_ip))

        stage = 'HTTPS certificate'
        folder = root / 'config/direct-caddy' / holder
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        cert, key = folder/'cert.pem', folder/'key.pem'
        try:
            if not cert_is_fresh(cert):
                raise ValueError('Certificate needs renewal')
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, key)
        except (OSError, ValueError):
            with tempfile.TemporaryDirectory(dir=folder) as temporary:
                pending = Path(temporary)
                client = AcmeClient().load_or_create_account(folder/'account.pem')
                client.issue_wildcard(holder, names, pending/'key.pem', pending/'cert.pem', timeout=85)
                ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(pending/'cert.pem', pending/'key.pem')
                os.replace(pending/'key.pem', key)
                os.replace(pending/'cert.pem', cert)
        return {'holder': holder}
    except Exception:
        # The request or CA error can contain credential and challenge fields.
        return {'error': f'{stage} failed. Check the access key, Internet connection, and DNS service.'}


async def provision(root):
    child = await asyncio.create_subprocess_exec(
        sys.executable, '-m', 'mac_remote.public_https',
        cwd=root, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        result, _ = await asyncio.wait_for(child.communicate(), 240)
    except TimeoutError:
        raise RuntimeError('DNS or certificate setup timed out. Try Start again.') from None
    finally:
        if child.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                child.kill()
            await asyncio.wait_for(child.communicate(), 5)
    try:
        status = json.loads(result)
        holder = status.get('holder')
        if isinstance(holder, str) and HOLDER.fullmatch(holder):
            return holder
        if status.get('error') in {
            'DNS registration failed. Check the access key, Internet connection, and DNS service.',
            'HTTPS certificate failed. Check the access key, Internet connection, and DNS service.',
        }:
            raise RuntimeError(status['error'])
    except (ValueError, AttributeError):
        pass
    raise RuntimeError('The DNS and certificate helper did not finish.')


def portable_config(host, upstream, cert, key):
    return {
        'admin': {'disabled': True},
        'apps': {
            'http': {'servers': {'direct': {
                'listen': [f':{LISTENER}'],
                'automatic_https': {'disable': True},
                'tls_connection_policies': [{}],
                'strict_sni_host': True,
                'routes': [
                    {'match': [{'host': [host], 'not': [{'header': {'Cf-Ray': ['*']}}]}],
                     'handle': [{'handler': 'reverse_proxy', 'upstreams': [{'dial': f'127.0.0.1:{upstream}'}],
                                 'flush_interval': -1}],
                     'terminal': True},
                    {'handle': [{'handler': 'static_response', 'status_code': 404}]},
                ],
            }}},
            'tls': {'certificates': {'load_files': [{'certificate': str(cert), 'key': str(key)}]}},
        },
    }


def process_owns_config(pid, config):
    command = subprocess.run(['/bin/ps', '-ww', '-p', str(pid), '-o', 'command='], timeout=3,
                             text=True, capture_output=True).stdout.strip()
    executable_path, separator, config_path = command.rpartition(' run --config ')
    return bool(separator and Path(executable_path).name == 'caddy' and config_path == str(config))


async def recover_listener(config, receipt):
    # Check the process's exact configuration path, including after PID reuse.
    try:
        pid = json.loads(receipt.read_text())
    except (OSError, ValueError):
        pid = None
    if type(pid) is int and pid > 1 and process_owns_config(pid, config):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
        async with asyncio.timeout(5):
            while process_owns_config(pid, config):
                await asyncio.sleep(.2)
    receipt.unlink(missing_ok=True)


async def serve(root, upstream, preferred_port, gateway_id, ready, verify):
    caddy = executable('caddy')
    if caddy is None:
        raise RuntimeError('Caddy is required for direct HTTPS with an access key. Install it with brew install caddy.')
    runtime = root / 'logs/runtime'
    config, receipt = runtime/'portable-caddy.json', runtime/'portable-caddy.pid.json'
    try:
        await recover_listener(config, receipt)
    except TimeoutError:
        raise RuntimeError('The previous Remote Desktop HTTPS listener did not stop.') from None
    holder = await provision(root)
    folder = root/'config/direct-caddy'/holder
    label_file = folder/'host.json'
    try:
        label = json.loads(label_file.read_text())
    except (OSError, ValueError):
        label = None
    if not isinstance(label, str) or not HOST_LABEL.fullmatch(label):
        label = 'rd-' + secrets.token_hex(8)
        atomic_json(label_file, label)
    name = f'{label}.{holder}'
    atomic_json(config, portable_config(f'{name}.{PARENT}', upstream, folder/'cert.pem', folder/'key.pem'))
    process = await asyncio.create_subprocess_exec(caddy, 'run', '--config', str(config),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        atomic_json(receipt, process.pid)
        await asyncio.sleep(.3)
        if process.returncode is not None:
            raise RuntimeError(f'Could not start the HTTPS listener on TCP {LISTENER}. Check that the port is free.')
        from .routing import read_pair, registered
        from .direct import verify_route
        async with registered(read_pair(root), name, LISTENER, gateway_id) as routed:
            ready(await verify_route(verify, name, preferred_port, gateway_id, routed))
            code = await process.wait()
            raise RuntimeError(f'The local HTTPS listener stopped (exit {code}).')
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await asyncio.wait_for(process.wait(), 5)
        receipt.unlink(missing_ok=True)


if __name__ == '__main__':
    os.umask(0o077)
    print(json.dumps(prepare(Path.cwd())))
