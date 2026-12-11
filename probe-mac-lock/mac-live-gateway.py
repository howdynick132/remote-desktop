"""Disposable loopback browser gateway using the actual Mac native host and display."""
import os
from pathlib import Path
import stat
import sys

from aiohttp import web

source = Path(os.environ['RD_QA_SOURCE'])
runtime = Path(os.environ['RD_QA_RUNTIME'])
sys.path.insert(0, str(source))
from mac_remote import native
from mac_remote.gateway import create_app
from mac_remote.virtual_display import VirtualDisplay


guest_port = os.environ.get('RD_QA_GUEST_NATIVE_PORT')
guest_runtime = runtime
if guest_port is not None:
    guest_port = int(guest_port)
    guest_runtime = Path(os.environ['RD_QA_GUEST_NATIVE_RUNTIME']).resolve(strict=True)
    auth = (guest_runtime / 'config' / 'host-token').stat()
    if not 1024 <= guest_port <= 65535 or guest_port == native.PORT:
        raise ValueError('The guest native SSH forward must use its own loopback port')
    if guest_runtime == runtime.resolve() or guest_runtime == source.resolve():
        raise ValueError('A guest requires its own native authentication directory')
    if not stat.S_ISREG(auth.st_mode) or auth.st_uid != os.getuid() or auth.st_mode & 0o077:
        raise ValueError('The guest authentication file must be private')
    if os.environ.get('RD_QA_NATIVE_DISPLAY_ONLY') != '1':
        raise ValueError('The guest probe cannot lease a physical display on the host')
    # This process still uses the exact production native packet reader and
    # protocol. Its only transport change is the SSH-bound loopback port.
    native.PORT = guest_port


class ActualHost:
    @staticmethod
    async def status(_):
        if guest_port is not None:
            return await native.status(guest_runtime, require_cursor_protocol=True)
        return await native.status(runtime)

    @staticmethod
    async def connect(_, operation, **options):
        return await native.connect(guest_runtime, operation, **options)

    packet = staticmethod(native.packet)


backend = native if guest_port is None and source == runtime and hasattr(native, 'CURSOR_PROTOCOL') else ActualHost
# create_app supplies a production VirtualDisplay when native is selected and
# display is None. Explicit False disables only display leasing for this probe.
display = False if os.environ.get('RD_QA_NATIVE_DISPLAY_ONLY') == '1' else VirtualDisplay(runtime)
app = create_app(source, os.environ['RD_QA_PASSWORD'], backend=backend, display=display, tunnel='local')


async def disconnect(_):
    await app.shutdown()
    return web.json_response({'ok': True})


app.router.add_post('/__qa/disconnect', disconnect)
web.run_app(app, host='127.0.0.1', port=int(os.environ['RD_QA_PORT']), access_log=None,
            print=None, shutdown_timeout=4)
