"""Inspect the disposable guest's stock Screen Sharing path without starting it."""

import getpass
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import time


PROBE = Path(__file__).resolve().parent


def inspect(arguments, timeout=5):
    return subprocess.run(arguments, timeout=timeout, capture_output=True, text=True)


def main():
    os.umask(0o077)
    if (os.environ.get('RD_QA_DISPOSABLE') != 'github-hosted' or os.environ.get('RUNNER_OS') != 'macOS'
            or os.environ.get('GITHUB_ACTIONS') != 'true'
            or Path('/dev/console').owner() != getpass.getuser()):
        raise RuntimeError('A fresh, active GitHub-hosted macOS console is required')

    descriptor = Path('/System/Library/LaunchDaemons/com.apple.screensharing.plist')
    service = plistlib.loads(descriptor.read_bytes())
    listener = service.get('Sockets', {}).get('Listener', {})
    disabled = inspect(['/bin/launchctl', 'print-disabled', 'system']).stdout
    listener_listing = inspect(['/usr/sbin/lsof', '-nP', '-iTCP:5900', '-sTCP:LISTEN'])
    rules = inspect(['/usr/bin/sudo', '-n', '/sbin/pfctl', '-sr'])
    information = inspect(['/usr/bin/sudo', '-n', '/sbin/pfctl', '-si'])
    print(json.dumps({
        'osVersion': inspect(['/usr/bin/sw_vers', '-productVersion']).stdout.strip(),
        'stockServiceDisabledByDefault': service.get('Disabled') is True,
        'stockServiceSocketHasExplicitAddress': 'SockNodeName' in listener,
        'stockServiceAdvertisesBonjour': bool(listener.get('Bonjour')),
        'stockServiceDisabledInLaunchd': '"com.apple.screensharing" => disabled' in disabled,
        'visiblePort5900Listener': listener_listing.returncode == 0,
        'filterStatusAvailable': information.returncode == 0,
        'filterEnabled': 'Status: Enabled' in information.stdout,
        'stockFilterAnchorAvailable': rules.returncode == 0 and 'anchor "com.apple/*"' in rules.stdout,
    }), flush=True)

    loader = SourceFileLoader('rd_visual', str(PROBE/'hosted-mac-visual.py'))
    spec = spec_from_loader(loader.name, loader)
    visual = module_from_spec(spec)
    loader.exec_module(visual)
    artifact = Path(os.environ['RUNNER_TEMP'])/'rd-sharing-artifact'
    artifact.mkdir()
    settings = inspect(['/usr/bin/open', 'x-apple.systempreferences:com.apple.Sharing-Settings.extension'])
    print('Opened the stock Sharing Settings extension' if settings.returncode == 0
          else 'Stock Sharing Settings launch failed', flush=True)
    with tempfile.TemporaryDirectory(prefix='rd-sharing-', dir=os.environ['RUNNER_TEMP']) as directory:
        scratch = Path(directory)
        for attempt in (1, 2):
            time.sleep(5)
            visual.encrypted_snapshot(f'sharing-settings-{attempt}', scratch, artifact)


if __name__ == '__main__':
    main()
