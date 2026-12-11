"""Disposable hosted macOS-only diagnostic. No TCC database writes or network exposure."""

import asyncio
import getpass
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time


PROBE = Path(__file__).resolve().parent
SOURCE = PROBE.parent / 'mac'
TEST_ACCOUNT = 'rdcursorqa'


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


def hosted_keyboard(private):
    keyboard = private / 'hosted-console-keys'
    checked(['xcrun','swiftc','-Onone',str(PROBE/'HostedConsoleKeys.swift'),'-o',str(keyboard)],
            timeout=180,stage='Compile the disposable keyboard fixture including the cold Vision SDK')
    checked([str(keyboard),'preflight'],timeout=6,stage='Check inherited keyboard event permission')
    return keyboard


def private_directory_command(action, command):
    try:
        completed = subprocess.run(command,timeout=14,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'{action} timed out') from None
    except OSError:
        raise RuntimeError(f'{action} could not start') from None
    if completed.returncode:
        raise RuntimeError(f'{action} returned status {completed.returncode}')


def write_secret(path, credential):
    with os.fdopen(os.open(path,os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600),'w') as secret_file:
        secret_file.write(credential)


def console_owner():
    return checked(['/usr/bin/stat','-f','%Su','/dev/console'],timeout=6).strip()


def create_fresh_account(initial_console):
    if not re.fullmatch(r'runner[a-z0-9_-]*',initial_console):
        raise RuntimeError('Fresh account provisioning requires the original hosted console account')
    sudo = ['/usr/bin/sudo','-n']
    absent = subprocess.run(['/usr/bin/id','-u',TEST_ACCOUNT],capture_output=True,timeout=6).returncode
    if absent != 1:
        raise RuntimeError('The disposable test account was not available as a fresh account name')
    credential = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyz23456789') for _ in range(20))
    private_directory_command('Create independent standard test account',
                              [*sudo,'/usr/sbin/sysadminctl','-addUser',TEST_ACCOUNT,
                               '-fullName','Remote Desktop Cursor QA','-password',credential])
    uid = int(checked(['/usr/bin/id','-u',TEST_ACCOUNT],timeout=6,stage='Find new test account UID').strip())
    if uid < 501:
        raise RuntimeError('The named test account resolved to a non-user UID')
    private_directory_command('Verify the fresh account credential with dscl',
                              ['/usr/bin/dscl','.','-authonly',TEST_ACCOUNT,credential])
    print('Created a new standard test user and verified its fresh credential with dscl.',flush=True)
    return uid, credential


def fresh_account_driver(initial_console, select_account=None):
    uid, credential = create_fresh_account(initial_console)
    sudo = ['/usr/bin/sudo','-n']

    account_tools = {}
    for tool, options in {
        'python': [sys.executable,'/opt/homebrew/bin/python3.12','/opt/homebrew/bin/python3.13'],
        'node': [shutil.which('node'),'/opt/homebrew/bin/node'],
        'npm': [shutil.which('npm'),'/opt/homebrew/bin/npm'],
    }.items():
        for path in options:
            if path and Path(path).is_file():
                try:
                    checked([*sudo,'-H','-u',TEST_ACCOUNT,path,'--version'],timeout=8,stage=f'Check test-user {tool}')
                except RuntimeError:
                    continue
                account_tools[tool] = str(Path(path).resolve())
                break
        if tool not in account_tools:
            raise RuntimeError(f'No accessible {tool} for the standard test user')

    with tempfile.TemporaryDirectory(prefix='rd-login-control-',dir=os.environ['RUNNER_TEMP']) as scratch:
        scratch = Path(scratch)
        keyboard = hosted_keyboard(scratch)
        initial_secret = scratch/'initial-login'
        write_secret(initial_secret,credential)
        workspace = Path(tempfile.mkdtemp(prefix='rdcursorqa-',dir='/Users/Shared'))
        shutil.copytree(PROBE,workspace/'probe-mac-lock',
                        ignore=shutil.ignore_patterns('mac-cursor-fixture','mac-*-results.json','__pycache__','mac-fixture-*'))
        shutil.copytree(SOURCE,workspace/'mac',
                        ignore=shutil.ignore_patterns('dist','.build','__pycache__','.venv','*.zip'))
        runtime = workspace/'tmp'
        runtime.mkdir()
        secret_path = runtime/'hosted-console-login'
        write_secret(secret_path,credential)
        report, exit_file = workspace/'test-log', workspace/'test-exit'
        label = 'org.remote-desktop.disposable-cursor-check'
        service = workspace/f'{label}.plist'
        env = dict(GITHUB_ACTIONS='true',RUNNER_OS='macOS',RD_QA_DISPOSABLE='github-hosted',
                   RD_QA_FRESH_GUI_ACCOUNT='1',RD_QA_HOSTED_LOGIN_FILE=str(secret_path),
                   RUNNER_TEMP=str(runtime),USER=TEST_ACCOUNT,LOGNAME=TEST_ACCOUNT,
                   HOME=f'/Users/{TEST_ACCOUNT}',PATH=':'.join([
                       str(Path(account_tools['npm']).parent), str(Path(account_tools['node']).parent),
                       '/opt/homebrew/bin','/usr/local/bin','/usr/bin','/bin','/usr/sbin','/sbin']))
        if select_account is not None:
            env['RD_QA_VISUAL_LOGIN_REQUIRED']='1'
        # Preserve Bash as the job's responsible process and use the provider's existing authorizations.
        script = '"$1" -u "$2" >"$3" 2>&1; result=$?; /usr/bin/printf "%s\\n" "$result" >"$4"; exit "$result"'
        service.write_bytes(plistlib.dumps(dict(Label=label, RunAtLoad=True,
            ProgramArguments=['/bin/bash','-c',script,'rd-guest-probe',account_tools['python'],
                              str(workspace/'probe-mac-lock'/'hosted-mac-preflight.py'),str(report),str(exit_file)],
            WorkingDirectory=str(workspace), EnvironmentVariables=env)))
        checked([*sudo,'/usr/sbin/chown','-R',TEST_ACCOUNT+':staff',str(workspace)],timeout=20,
                stage='Assign private probe payload to the fresh test user')
        key_env = dict(os.environ,RD_QA_INITIAL_CONSOLE=initial_console,RD_QA_HOSTED_LOGIN_FILE=str(initial_secret))
        visual_prompt_verified = False
        if select_account is None:
            checked([str(keyboard),'switch-to-test-account'],timeout=45,env=key_env,
                    stage='Choose the named test account through unlocked macOS Fast User Switching')
        else:
            key_env['RD_QA_VISUAL_LOGIN_REQUIRED']='1'
            visual_prompt_verified = select_account(keyboard, key_env) is True
        print('Selected the visibly named test account from the unlocked Fast User Switching controls.',flush=True)
        if not visual_prompt_verified:
            checked([str(keyboard),'confirm-test-account-prompt'],timeout=12,env=key_env,
                    stage='Verify the named test account is shown with a focused secure login field')
        checked([str(keyboard),'unlock'],timeout=12,env=key_env,
                stage='Enter the verified test-account credential in the normal password field')
        expiration = time.monotonic()+30
        while console_owner()!=TEST_ACCOUNT:
            if time.monotonic()>=expiration:
                raise RuntimeError('The secure sign-in did not create a console session for the test account')
            time.sleep(1)
        print('Normal loginwindow sign-in made the test account the active console owner.',flush=True)

        domain = f'gui/{uid}'
        checked([*sudo,'/bin/launchctl','bootstrap',domain,str(service)],timeout=18,
                stage='Start the native readiness and Chrome probe in the new Aqua session')
        expiration = time.monotonic()+360
        while time.monotonic()<expiration:
            state = subprocess.run([*sudo,'/bin/cat',str(exit_file)],capture_output=True,text=True,timeout=5)
            if state.returncode==0:
                print(checked([*sudo,'/bin/cat',str(report)],timeout=12,stage='Read the filtered probe report'))
                if state.stdout.strip()!='0':
                    raise RuntimeError('The new Aqua session probe was incomplete')
                return
            time.sleep(3)
        raise RuntimeError('The new Aqua session probe exceeded its time budget')


def main():
    os.umask(0o077)
    if (os.environ.get('RD_QA_DISPOSABLE')!='github-hosted' or os.environ.get('RUNNER_OS')!='macOS'
            or os.environ.get('GITHUB_ACTIONS')!='true'):
        raise RuntimeError('This preflight may only run on a disposable GitHub-hosted macOS runner')

    sip = checked(['/usr/bin/csrutil','status'],timeout=8).strip()
    console = console_owner()
    system = checked(['/usr/bin/sw_vers','-productVersion'],timeout=5).strip()
    sip_status = next((line.partition(':')[2].strip() for line in sip.splitlines()
                       if line.startswith('System Integrity Protection status:')), 'unreported')
    print(json.dumps({'macOS':system,'sipStatus':sip_status,
                      'consoleMatchesRunner':console==getpass.getuser()}),flush=True)
    if console != getpass.getuser():
        raise RuntimeError('No active Aqua console for the disposable runner account')
    if os.environ.get('RD_QA_FRESH_ACCOUNT_DRIVER')=='1':
        fresh_account_driver(console)
        return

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
            if os.environ.get('RD_QA_FRESH_GUI_ACCOUNT')=='1' and console==TEST_ACCOUNT:
                keyboard = hosted_keyboard(private)
                env.update(RD_QA_HOSTED_CONSOLE=str(keyboard),RD_QA_LOCK_WAIT_SECONDS='22')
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
