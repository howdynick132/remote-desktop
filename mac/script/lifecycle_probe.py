"""Mac-only real process lifecycle test. Never requests capture/input permissions."""
import asyncio
import json
from pathlib import Path
import socket
import subprocess
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mac_remote.background import control
from launch import ROOT, password
from aiohttp import ClientSession, CookieJar

assert sys.platform == 'darwin', 'Only run on the separate Mac project'
assert ROOT == Path(__file__).resolve().parents[1]
assert not control(ROOT), 'Stop an existing test gateway first'
report = {'cycles': [], 'liveCaptureTested': False}
def cli(*args):
    result = subprocess.run([sys.executable, str(ROOT/'launch.py'), *args], cwd=ROOT,
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout
async def test_host_recovery():
    async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as client:
        async with client.post('http://127.0.0.1:6080/login', headers={'Origin':'http://127.0.0.1:6080'},
            data={'password':password()}, allow_redirects=False) as response:
            assert response.status==302
        async with client.get('http://127.0.0.1:6080/api/status') as response:
            before=await response.json()
        assert before['desktop'] is True
        assert before['screenRecording'] is False and before['accessibility'] is False, 'Do not run this pre-permission probe after approval'
        # This exact helper was created by the test deployment. No other app is stopped.
        subprocess.run(['/usr/bin/pkill','-x','MacRemoteHost'],check=True)
        async with client.get('http://127.0.0.1:6080/api/status') as response:
            after=await response.json()
        assert after['desktop'] is True and not after['ready']
        report['helperCrashRecoveryWithoutPrompt']=True
for index in range(3):
    first=cli('--local')
    state=control(ROOT); assert state and state['phase']=='running'
    assert 'Url: http://127.0.0.1:6080' in first
    second=cli('--local')
    again=control(ROOT)
    assert state['pid']==again['pid'] and state['instance']==again['instance']
    assert 'Url: http://127.0.0.1:6080' in second
    assert state['pid'] != subprocess.os.getpid()
    if index==0: asyncio.run(test_host_recovery())
    cli('--stop'); assert control(ROOT) is None
    with socket.socket() as check:
        assert check.connect_ex(('127.0.0.1',6080)) != 0, 'Gateway port remained open'
    report['cycles'].append({'start':True,'sameUrlOnRerun':True,'stopClosedPort':True})
print(json.dumps(report,indent=2))
