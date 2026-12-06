"""Exercise Cloudflare Host/Origin forwarding with a deliberately WRONG password only."""
import subprocess
import sys
from pathlib import Path
import urllib.request
import urllib.parse
import urllib.error
import asyncio
from aiohttp import ClientSession, ClientTimeout, TCPConnector
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from launch import ROOT
from mac_remote.background import control
from mac_remote.resolver import TunnelResolver
assert not control(ROOT), 'Stop existing test runtime first'
def cli(*args):
    result=subprocess.run([sys.executable,str(ROOT/'launch.py'),*args],capture_output=True,text=True,timeout=150)
    assert result.returncode==0,result.stdout+result.stderr
try:
    cli()
    url=control(ROOT)['url']
    async def probe():
        async with ClientSession(timeout=ClientTimeout(total=15),connector=TCPConnector(resolver=TunnelResolver())) as client:
            for expected in [401,401,429]:
                async with client.post(url+'/login',data={'password':'deliberately-wrong-qa-value'},headers={'Origin':url}) as response:
                    text=await response.text()
                    assert response.status==expected,(response.status,text)
                    assert '<form' in text
    asyncio.run(probe())
    print('Real Quick Tunnel: same-origin form reaches gateway, rejected-password retry form retained, third attempt rate-limited. No real password used.')
finally: cli('--stop')
