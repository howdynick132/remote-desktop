"""Disposable hosted macOS-only diagnostic. No TCC database writes or network exposure."""

import asyncio
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile


PROBE = Path(__file__).resolve().parent
SOURCE = PROBE.parent / 'mac'


def checked(command, *, cwd=PROBE, timeout, env=None, stage=None):
    stage = stage or Path(command[0]).name
    try:
        return subprocess.run(command,cwd=cwd,env=env,timeout=timeout,check=True,
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT).stdout.decode()
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f'{stage} exited with status {error.returncode}') from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'{stage} timed out after {timeout}s') from None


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


def disposable_console_credential(private, account):
    keyboard = private / 'hosted-console-keys'
    checked(['xcrun','swiftc','-O',str(PROBE/'HostedConsoleKeys.swift'),'-o',str(keyboard)],
            timeout=40,stage='Compile the disposable keyboard fixture')
    checked([str(keyboard),'preflight'],timeout=6,stage='Check inherited keyboard event permission')
    if not re.fullmatch(r'runner[a-z0-9_-]*',account):
        raise RuntimeError('Refusing to configure a temporary login credential for a non-runner account')
    credential = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz23456789') for _ in range(20))
    secret_path = private / 'hosted-console-login'
    with os.fdopen(os.open(secret_path,os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600),'w') as secret_file:
        secret_file.write(credential)
    def private_directory_command(action, command):
        try:
            completed = subprocess.run(command,timeout=14,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f'{action} timed out') from None
        except OSError:
            raise RuntimeError(f'{action} could not start') from None
        if completed.returncode:
            raise RuntimeError(f'{action} returned status {completed.returncode}')

    try:
        command = ['/usr/bin/dscl','.']
        private_directory_command('Local disposable account password change',
                                  ['/usr/bin/sudo','-n',*command,'-passwd','/Users/'+account,credential])
        private_directory_command('Local disposable account credential verification',
                                  [*command,'-authonly',account,credential])
    except RuntimeError as error:
        print(f'{error}. Browser will check the real locked state only.',flush=True)
        secret_path.unlink()
        return keyboard, None
    print('Set and independently verified a private runner-only credential with dscl.',flush=True)
    return keyboard, secret_path


def main():
    os.umask(0o077)
    if (os.environ.get('RD_QA_DISPOSABLE')!='github-hosted' or os.environ.get('RUNNER_OS')!='macOS'
            or os.environ.get('GITHUB_ACTIONS')!='true'):
        raise RuntimeError('This preflight may only run on a disposable GitHub-hosted macOS runner')

    sip = checked(['/usr/bin/csrutil','status'],timeout=8).strip()
    console = checked(['/usr/bin/stat','-f','%Su','/dev/console'],timeout=8).strip()
    system = checked(['/usr/bin/sw_vers','-productVersion'],timeout=5).strip()
    sip_status = next((line.partition(':')[2].strip() for line in sip.splitlines()
                       if line.startswith('System Integrity Protection status:')), 'unreported')
    print(json.dumps({'macOS':system,'sipStatus':sip_status,
                      'consoleMatchesRunner':console==getpass.getuser()}),flush=True)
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

            checked([sys.executable,'-m','venv',str(private/'.venv')],timeout=30,
                    stage='Create disposable Python environment')
            gateway_python = private/'.venv'/'bin'/'python'
            checked([str(gateway_python),'-m','pip','--disable-pip-version-check','install',
                     '-r',str(SOURCE/'requirements.txt')],timeout=70,stage='Install Mac gateway dependencies')
            playwright = private/'node'
            checked(['npm','--no-audit','--no-fund','--prefix',str(playwright),'install','playwright@1.62.1'],
                    timeout=70,stage='Install Chrome test driver')
            if not Path('/Applications/Google Chrome.app').is_dir():
                raise RuntimeError('Hosted image does not contain the actual Chrome browser')
            checked(['xcrun','swiftc','-O','-framework','AppKit',str(PROBE/'MacCursorFixture.swift'),
                     '-o',str(PROBE/'mac-cursor-fixture')],timeout=40,stage='Compile cursor pixel fixture')
            env = dict(os.environ,RD_QA_SOURCE=str(SOURCE),RD_QA_RUNTIME=str(private),
                       PLAYWRIGHT_MODULE=str(playwright/'node_modules'/'playwright'),
                       RD_QA_NATIVE_DISPLAY_ONLY='1',RD_QA_LOCK_ONLY='1')
            if os.environ.get('RD_QA_RUN_HOSTED_LOCK')=='1':
                keyboard, credential = disposable_console_credential(private,console)
                env.update(RD_QA_HOSTED_CONSOLE=str(keyboard),RD_QA_LOCK_WAIT_SECONDS='22')
                if credential:
                    env['RD_QA_HOSTED_LOGIN_FILE'] = str(credential)
            else:
                env['RD_QA_HOSTED_PREFLIGHT_ONLY']='1'
            status = subprocess.run(['node','mac-live-cursor.cjs'],cwd=PROBE,env=env,timeout=145).returncode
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
