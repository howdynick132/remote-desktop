"""Verify the login over HTTPS and confirm it belongs to the local session."""
import asyncio
import socket
from aiohttp import (
    ClientConnectorCertificateError, ClientConnectorError, ClientError, ClientSession, ClientSSLError, ClientTimeout,
)


async def wait_for_login(url, *, connector, headers=None, expected_gateway=None, timeout=45):
    detail = 'connection timed out'
    try:
        async with ClientSession(timeout=ClientTimeout(total=5), trust_env=False,
                                 connector=connector) as client, asyncio.timeout(timeout):
            while True:
                try:
                    async with client.get(f"{url.rstrip('/')}/login", headers=headers,
                                          allow_redirects=False) as response:
                        if response.status != 200:
                            detail = f'HTTP {response.status} from the public login'
                        elif expected_gateway is not None and (
                                response.headers.get('X-Remote-Desktop-Gateway') != expected_gateway):
                            detail = 'the login answered from a different gateway'
                        elif response.content_type == 'text/html':
                            try:
                                body = await response.content.readexactly(32768)
                            except asyncio.IncompleteReadError as exc:
                                body = exc.partial
                            if b'Connect to your Mac' in body and b'<form method="post" action="/login">' in body:
                                return
                            detail = 'the expected Mac login form was missing'
                        else:
                            detail = 'the gateway did not return an HTML login page'
                except ClientConnectorCertificateError:
                    detail = 'the TLS certificate was not trusted'
                except ClientSSLError:
                    detail = 'the TLS handshake failed'
                except ClientConnectorError as error:
                    detail = 'DNS lookup failed' if isinstance(error.os_error, socket.gaierror) else 'connection failed'
                except (ClientError, TimeoutError):
                    detail = 'connection timed out or closed'
                await asyncio.sleep(1)
    except TimeoutError:
        raise TimeoutError(detail) from None
