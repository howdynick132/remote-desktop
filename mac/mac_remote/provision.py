"""Repair project-local runtime files using the documented Mac build tools."""
import fcntl
import os
import shutil
import subprocess
import sys
import time


def executable(name):
    return (shutil.which(name) or shutil.which('/opt/homebrew/bin/' + name)
            or shutil.which('/usr/local/bin/' + name))


def ensure_python(root):
    venv = root / '.venv'
    python = venv / 'bin/python'
    runtime = root / 'logs/runtime'
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with (runtime / 'python-install.lock').open('a') as lock:
            deadline = time.monotonic() + 90
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Another Python setup is still running. Try again shortly.') from None
                    time.sleep(.2)
            if not python.is_file():
                base = next((p for p in (executable('python3.12'), executable('python3.13'),
                            sys.executable if sys.version_info >= (3, 12) else None) if p), None)
                if base is None:
                    raise RuntimeError('Python 3.12 or newer is required. Install Python and try again.')
                subprocess.run([base, '-m', 'venv', str(venv)], timeout=45, check=True,
                               stdin=subprocess.DEVNULL, capture_output=True)
            probe = subprocess.run([str(python), '-c', 'import aiohttp, cryptography'],
                                   timeout=10, stdin=subprocess.DEVNULL, capture_output=True)
            if probe.returncode:
                print('Installing Remote Desktop’s Python dependencies…', file=sys.stderr, flush=True)
                subprocess.run([str(python), '-m', 'pip', 'install', '--no-input',
                               '--disable-pip-version-check', '--force-reinstall', '-r', str(root/'requirements.txt')],
                               timeout=130, check=True, stdin=subprocess.DEVNULL, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError('Could not repair the private Python environment. Check the installed Python and Internet access, then retry.') from None
    return python


def build_host(root):
    try:
        subprocess.run(['/bin/bash', 'script/build_and_run.sh', '--build-only'], cwd=root, timeout=210,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError('Could not build the Mac host. Check that the Xcode command-line tools are installed and retry.') from None



def ensure_caddy():
    if executable('caddy'):
        return
    brew = executable('brew')
    if not brew:
        raise RuntimeError('Caddy is required for direct HTTPS with an access key. Install Caddy and retry.')
    try:
        subprocess.run([brew, 'install', 'caddy'], timeout=180, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={**os.environ, 'HOMEBREW_NO_AUTO_UPDATE': '1'})
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError('Could not install Caddy. Check Homebrew and Internet access, then retry.') from None
