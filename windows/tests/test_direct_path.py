import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

import asyncio
import sys
from types import SimpleNamespace

from pre_vnc import direct
from pre_vnc.direct import write_caddy_config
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
    assert server["tls_connection_policies"] == [{}]
    assert server["routes"][0]["match"][0]["host"] == ["*.abcd2345.personal.serverregister.link"]
    assert server["routes"][0]["handle"][0]["upstreams"][0]["dial"] == "127.0.0.1:6080"
    files = config["apps"]["tls"]["certificates"]["load_files"][0]
    assert files["certificate"] == str(cert) and files["key"] == str(key)


@pytest.mark.parametrize("public_port", [80, 443])
async def test_portable_uses_selected_public_port_with_local_tls_listener(monkeypatch, tmp_path, public_port):
    from urllib.parse import urlsplit
    from pre_vnc.tunnelrunner import save_public_port

    if public_port == 443:
        save_public_port(tmp_path, public_port)
    settings = SimpleNamespace(project_root=tmp_path)
    calls = []
    ready = asyncio.Event()

    class Caddy:
        pid = 42
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

    process = Caddy()

    def spawn(command, **kwargs):
        config = json.loads(Path(command[-1]).read_text())
        assert config["apps"]["http"]["servers"]["direct"]["listen"] == [":8444"]
        return process

    async def verify(url, gateway_port, *, public_port, listener):
        calls.append((url, gateway_port, public_port, listener))

    monkeypatch.setattr(direct, "prepare_https", lambda *_: ("holder", tmp_path/"cert.pem", tmp_path/"key.pem", None))
    monkeypatch.setattr(direct, "find_caddy", lambda *_: "caddy.exe")
    monkeypatch.setattr(direct.subprocess, "Popen", spawn)
    monkeypatch.setattr(direct, "_verify", verify)
    monkeypatch.setattr(direct, "OwnedJob", lambda: SimpleNamespace(add=lambda _: None, close=process.terminate))
    task = asyncio.create_task(direct.run_direct(settings, 6080, lambda *_: ready.set()))
    try:
        await asyncio.wait_for(ready.wait(), 3)
        assert len(calls) == 1
        url, gateway, wan, listener = calls[0]
        assert gateway == 6080 and wan == public_port and listener == 8444
        assert (urlsplit(url).port or 443) == public_port
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert process.returncode == 0


class _Run:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def __call__(self, command, capture_output=True, text=True, timeout=0):
        self.calls.append(list(command))
        result = self.results.pop(0)
        return result if not callable(result) else result(command)


def _completed(code=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


def test_firewall_rule_name_is_stable_for_default_port():
    assert direct.firewall_rule_name(8444) == "Remote Desktop inbound 8444"
    assert direct.firewall_rule_name(8448) == "Remote Desktop inbound 8444 8448"


def test_elevate_command_uses_runas_and_waits(monkeypatch):
    command = direct.elevate_add_firewall_rule_command(8444)
    assert command[:5] == ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden"]
    script = command[-1]
    assert "-Verb RunAs" in script and "-Wait" in script
    assert "WindowStyle Hidden" in script
    assert "localport=8444" in script
    assert "Remote Desktop inbound 8444" in script


def test_ensure_firewall_skips_when_rule_exists(monkeypatch):
    monkeypatch.setattr(direct, "firewall_rule_exists", lambda port: True)
    runner = _Run([])
    assert direct.ensure_firewall(8444, runner=runner, admin=False) is None
    assert runner.calls == []


def test_ensure_firewall_adds_without_prompt_when_already_admin(monkeypatch):
    monkeypatch.setattr(direct, "firewall_rule_exists", lambda port: False)
    runner = _Run([_completed(0, stdout="Ok.\n")])
    messages = []
    assert direct.ensure_firewall(8444, runner=runner, admin=True, output=messages.append) is None
    assert runner.calls[0][0] == "netsh" and "add" in runner.calls[0]
    assert not any("-Verb" in " ".join(c) or "powershell" in c for c in runner.calls)
    assert messages == []


def test_ensure_firewall_elevates_when_rule_missing_and_not_admin(monkeypatch):
    runner = _Run([_completed(1, stderr="Access is denied."), _completed(0)])

    def exists(port):
        # Only becomes true after the UAC helper has run.
        return any(call and call[0] == "powershell" for call in runner.calls)

    monkeypatch.setattr(direct, "firewall_rule_exists", exists)
    messages = []
    assert direct.ensure_firewall(8444, runner=runner, admin=False, output=messages.append) is None
    assert runner.calls[0][0] == "netsh"
    assert runner.calls[1][0] == "powershell" and "-Verb RunAs" in runner.calls[1][-1]
    assert "Click Yes" in messages[0]


def test_ensure_firewall_explains_cancelled_uac(monkeypatch):
    monkeypatch.setattr(direct, "firewall_rule_exists", lambda port: False)
    runner = _Run([
        _completed(1, stderr="Access is denied."),
        _completed(1223, stderr="The operation was canceled by the user."),
    ])
    error = direct.ensure_firewall(8444, runner=runner, admin=False, output=lambda *_: None)
    assert error == direct.CANCELLED_FIREWALL
    assert "click Yes" in error
