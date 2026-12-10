"""App-local readiness lookup fallback. Never changes OS DNS; TLS verification stays on."""
import asyncio
import ipaddress
import socket
from aiohttp import ClientError, ClientSession, ClientTimeout
from aiohttp.abc import AbstractResolver
from aiohttp.resolver import DefaultResolver


async def wait_for_login(url, *, connector, headers=None, expected_gateway=None, timeout=45):
    async with ClientSession(timeout=ClientTimeout(total=6), trust_env=False,
                             connector=connector) as client, asyncio.timeout(timeout):
        while True:
            try:
                async with client.get(url, headers=headers, allow_redirects=False) as response:
                    if response.status == 200 and (expected_gateway is None or
                            response.headers.get('X-Remote-Desktop-Gateway') == expected_gateway):
                        try:
                            body = await response.content.readexactly(32768)
                        except asyncio.IncompleteReadError as exc:
                            body = exc.partial
                        if b'Connect to your Mac' in body and b'<form method="post" action="/login">' in body:
                            return
            except (ClientError, asyncio.TimeoutError):
                pass
            await asyncio.sleep(1)


class TunnelResolver(AbstractResolver):
    def __init__(self):
        self.default = DefaultResolver()
    async def resolve(self, host, port=0, family=socket.AF_INET):
        try:
            return await self.default.resolve(host, port, family)
        except OSError:
            if not host.endswith('.trycloudflare.com'):
                raise
        async with ClientSession(timeout=ClientTimeout(total=4), trust_env=False) as client:
            async with client.get('https://cloudflare-dns.com/dns-query', params={'name':host,'type':'A'},
                headers={'Accept':'application/dns-json'}) as response:
                response.raise_for_status()
                answer=await response.json(content_type=None)
        results=[]
        if answer.get('Status')==0:
            for item in answer.get('Answer',[]):
                if item.get('type')!=1:
                    continue
                ip=ipaddress.ip_address(item['data'])
                if not ip.is_global or ip.version!=4:
                    continue
                results.append({'hostname':host,'host':str(ip),'port':port,'family':socket.AF_INET,'proto':0,'flags':0})
        if not results:
            raise OSError('No public tunnel DNS address')
        return results
    async def close(self):
        await self.default.close()
