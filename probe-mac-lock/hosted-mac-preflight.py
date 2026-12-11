"""Disposable hosted macOS-only diagnostic. No TCC database writes or network exposure."""

import asyncio
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


PROBE = Path(__file__).resolve().parent
SOURCE = PROBE.parent / 'mac'


def checked(command, *, cwd=PROBE, timeout, env=None):
    return subprocess.run(command,cwd=cwd,env=env,timeout=timeout,check=True,
                          stdout=subprocess.PIPE,stderr=subprocess.STDOUT).stdout.decode()


async def read_native(runtime, process):
    sys.path.insert(0,str(SOURCE))
    from mac_remote import native

    for _ in range(20):
        if process.poll() is not None:
            raise RuntimeError('The signed capture helper exited before accepting status')
        try:
            status = await native.status(runtime,require_cursor_protocol=True)
        except (OSError,TimeoutError,asyncio.IncompleteReadError):
            await asyncio.sleep(.25)
            continue
        return {key:status.get(key) for key in ('ready','desktop','screenRecording','accessibility')}
    raise TimeoutError('No status from the exact native helper')


def main():
    os.umask(0o077)
    if (os.environ.get('RD_QA_DISPOSABLE')!='github-hosted' or os.environ.get('RUNNER_OS')!='macOS'
            or os.environ.get('GITHUB_ACTIONS')!='true'):
        raise RuntimeError('This preflight may only run on a disposable GitHub-hosted macOS runner')

    sip = checked(['/usr/bin/csrutil','status'],timeout=8).strip()
    console = checked(['/usr/bin/stat','-f','%Su','/dev/console'],timeout=8).strip()
    system = checked(['/usr/bin/sw_vers','-productVersion'],timeout=5).strip()
    print(json.dumps({'macOS':system,'sipEnabled':sip=='System Integrity Protection status: enabled.',
                      'consoleMatchesRunner':console==getpass.getuser()}),flush=True)
    if sip != 'System Integrity Protection status: enabled.':
        raise RuntimeError('Runner does not report standard enabled System Integrity Protection')
    if console != getpass.getuser():
        raise RuntimeError('No active Aqua console for the disposable runner account')

    with tempfile.TemporaryDirectory(prefix='rd-guest-preflight-',dir=os.environ['RUNNER_TEMP']) as scratch:
        private = Path(scratch)
        sys.path.insert(0,str(SOURCE))
        from mac_remote import native

        native.host_token(private)
        print('Building the exact release capture source and verifying its signature.',flush=True)
        checked(['/bin/bash','script/build_and_run.sh','--build-only'],cwd=SOURCE,timeout=305)
        bundle = SOURCE/'dist'/'Mac Remote Desktop Next.app'
        checked(['/usr/bin/codesign','--verify','--strict',str(bundle)],timeout=12)
        command = [str(bundle/'Contents'/'MacOS'/'MacRemoteHost')]
        process = subprocess.Popen(command,env=dict(os.environ,REMOTE_DESKTOP_ROOT=str(private)),
                                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            native_status = asyncio.run(read_native(private,process))
            print(json.dumps({'nativeCapture':native_status}),flush=True)
            if not all(value is True for value in native_status.values()):
                raise RuntimeError('Signed CI-child helper did not have all normal native grants')

            checked([sys.executable,'-m','venv',str(private/'.venv')],timeout=30)
            gateway_python = private/'.venv'/'bin'/'python'
            checked([str(gateway_python),'-m','pip','--disable-pip-version-check','install',
                     '-r',str(SOURCE/'requirements.txt')],timeout=70)
            playwright = private/'node'
            checked(['npm','--no-audit','--no-fund','--prefix',str(playwright),'install','playwright@1.62.1'],timeout=70)
            if not Path('/Applications/Google Chrome.app').is_dir():
                raise RuntimeError('Hosted image does not contain the actual Chrome browser')
            checked(['xcrun','swiftc','-O','-framework','AppKit',str(PROBE/'MacCursorFixture.swift'),
                     '-o',str(PROBE/'mac-cursor-fixture')],timeout=40)
            env = dict(os.environ,RD_QA_SOURCE=str(SOURCE),RD_QA_RUNTIME=str(private),
                       PLAYWRIGHT_MODULE=str(playwright/'node_modules'/'playwright'),
                       RD_QA_NATIVE_DISPLAY_ONLY='1',RD_QA_LOCK_ONLY='1',RD_QA_HOSTED_PREFLIGHT_ONLY='1')
            status = subprocess.run(['node','mac-live-cursor.cjs'],cwd=PROBE,env=env,timeout=85).returncode
            if status:
                raise RuntimeError(f'Chrome native pixel probe exited with {status}')
        finally:
            process.terminate()
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


if __name__ == '__main__':
    try:
        main()
    except (OSError,RuntimeError,subprocess.SubprocessError) as error:
        print(str(error) if type(error) is RuntimeError else type(error).__name__,file=sys.stderr)
        sys.exit(1)
