import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

from pre_vnc.direct import manual_forward_message, write_caddy_config
from pre_vnc.name_service import NameClient, NameServiceError


class _Response:
    def __init__(self, payload, status=200):
        self.status = status
        self._payload = json.dumps(payload).encode()

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Opener:
    def __init__(self, handler):
        self.handler = handler
        self.requests = []

    def open(self, request, timeout=0):
        self.requests.append(request)
        return self.handler(request)


def test_name_client_register_and_records(tmp_path):
    def handle(request):
        auth = request.get_header("Authorization") or request.get_header("authorization")
        assert auth.startswith("Bearer RDK1.")
        path = request.full_url.split("example.com", 1)[1]
        if path == "/v1/register":
            return _Response({"id": "abcd2345", "zone": "*.abcd2345.personal.serverregister.link"})
        body = json.loads(request.data.decode())
        if body["type"] == "A":
            assert body["content"] == "203.0.113.9"
            return _Response({"updated": True})
        assert body["type"] == "TXT" and body["name"] == "_acme-challenge"
        return _Response({"updated": True})

    client = NameClient("https://example.com", "RDK1.aaa.bbb", opener=_Opener(handle))
    assert client.register()["id"] == "abcd2345"
    assert client.set_a("203.0.113.9")["updated"] is True
    assert client.set_txt("challenge")["updated"] is True


def test_name_client_surfaces_worker_errors():
    def handle(request):
        raise HTTPError("https://example.com/v1/register", 401, "auth", hdrs=None, fp=io.BytesIO(b'{"error":"This access key was revoked."}'))

    client = NameClient("https://example.com", "RDK1.aaa.bbb", opener=_Opener(handle))
    with pytest.raises(NameServiceError, match="revoked"):
        client.register()


def test_caddy_config_is_not_proxied_and_uses_file_certs(tmp_path):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert.write_text("CERT")
    key.write_text("KEY")
    path = write_caddy_config(tmp_path, "abcd2345", 8445, 6080, cert, key)
    config = json.loads(path.read_text())
    server = config["apps"]["http"]["servers"]["direct"]
    assert server["listen"] == [":8445"]
    assert server["automatic_https"]["disable"] is True
    assert server["routes"][0]["match"][0]["host"] == ["*.abcd2345.personal.serverregister.link"]
    assert server["routes"][0]["handle"][0]["upstreams"][0]["dial"] == "127.0.0.1:6080"
    files = config["apps"]["tls"]["certificates"]["load_files"][0]
    assert files["certificate"] == str(cert) and files["key"] == str(key)


def test_manual_forward_message_includes_port():
    message = manual_forward_message(8445)
    assert "TCP 8445" in message and "reserve" in message.lower()
