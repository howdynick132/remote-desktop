"""HTTPS client for the rd-names control-plane Worker. No tunnel traffic."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

DEFAULT_URL = "https://rd-names.howdyn132.workers.dev"


class NameServiceError(RuntimeError):
    """The name service refused or could not complete a request."""


class NameClient:
    def __init__(self, url: str, access_key: str, opener=None):
        self.url = url.rstrip("/")
        self.access_key = access_key
        self.opener = opener or urllib.request.build_opener()

    def _request(self, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body or {}).encode("utf-8")
        request = urllib.request.Request(
            self.url + path,
            data=data,
            method="POST",
            headers={
                "authorization": "Bearer " + self.access_key,
                "content-type": "application/json",
                "accept": "application/json",
                # Cloudflare's edge rejects the default Python-urllib agent with a 403.
                "user-agent": "remote-desktop-names/1",
            },
        )
        try:
            with self.opener.open(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8") or "{}")
            except Exception:
                payload = {}
            raise NameServiceError(payload.get("error") or f"Name service HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise NameServiceError(f"Name service is unreachable ({exc}).") from None
        return payload

    def register(self) -> dict:
        result = self._request("/v1/register")
        if not result.get("id"):
            raise NameServiceError("Name service did not assign a DNS zone.")
        return result

    def set_a(self, address: str) -> dict:
        return self._request("/v1/records", {"type": "A", "name": "*", "content": address})

    def set_txt(self, content: str | None) -> dict:
        return self._request("/v1/records", {"type": "TXT", "name": "_acme-challenge", "content": content})
