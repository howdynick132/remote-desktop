import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

import asyncio
import sys
from types import SimpleNamespace

from pre_vnc import direct
from pre_vnc.direct import DirectUnavailable, manual_forward_message, write_caddy_config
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


def test_manual_forward_message_includes_port():
    message = manual_forward_message(8445)
    assert "TCP 8445" in message and "reserve" in message.lower()


def test_manual_forward_message_names_lan_ip_reservation_upnp_and_serveo_opt_in():
    message = manual_forward_message(8444, "192.168.1.50")
    assert "TCP 8444 to 192.168.1.50:8444" in message
    assert "reserve 192.168.1.50" in message
    assert "UPnP" in message
    assert "remote --start --serveo" in message


class _Name:
    def __init__(self, *args, **kwargs):
        pass

    def register(self):
        return {"id": "abcd2345"}

    def set_a(self, address):
        return {}


def _prepare_direct(monkeypatch, tmp_path, reachable_after, mapping):
    """Wire run_direct to fakes. reachable_after: number of failed checks before success (None = never)."""
    checks = []
    maps = []
    monkeypatch.setattr(direct.access, "read_key", lambda root: "RDK1.a.b")
    monkeypatch.setattr(direct, "NameClient", _Name)
    monkeypatch.setattr(direct, "state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(direct, "public_ipv4", lambda: "203.0.113.9")
    monkeypatch.setattr(direct, "issue_or_reuse_cert", lambda *args: (tmp_path / "c", tmp_path / "k"))
    monkeypatch.setattr(direct, "ensure_firewall", lambda port: None)
    monkeypatch.setattr(direct, "find_caddy", lambda root: sys.executable)
    monkeypatch.setattr(direct, "write_caddy_config", lambda *a, **k: tmp_path / "caddy.json")
    monkeypatch.setattr(direct, "lan_ipv4", lambda: "192.168.1.50")

    real_exec = asyncio.create_subprocess_exec

    async def fake_exec(program, *args, **kwargs):
        return await real_exec(sys.executable, "-c", "import time; time.sleep(30)", **kwargs)

    monkeypatch.setattr(direct.asyncio, "create_subprocess_exec", fake_exec)

    def check(url, timeout=12):
        checks.append(url)
        if reachable_after is None or len(checks) <= reachable_after:
            raise DirectUnavailable("The public URL did not respond (timed out).")

    def add_mapping(port):
        maps.append(port)
        return mapping

    monkeypatch.setattr(direct, "_self_check", check)
    monkeypatch.setattr(direct.upnp_map, "add_mapping", add_mapping)

    async def no_wait(delay):
        return None

    monkeypatch.setattr(direct.asyncio, "sleep", no_wait)
    return checks, maps


async def _run(tmp_path, listen=8444):
    seen = []
    settings = SimpleNamespace(project_root=tmp_path)

    def ready(url, pid):
        seen.append(url)
        raise asyncio.CancelledError

    try:
        await direct.run_direct(settings, 6080, ready, listen=listen)
    except asyncio.CancelledError:
        pass
    return seen


async def test_manual_forward_is_used_without_trying_upnp(monkeypatch, tmp_path, capsys):
    checks, maps = _prepare_direct(monkeypatch, tmp_path, 0, {"ok": False})
    seen = await _run(tmp_path)
    assert maps == []
    assert "trying UPnP" not in capsys.readouterr().out
    assert seen and seen[0].endswith(".abcd2345.personal.serverregister.link:8444")


async def test_upnp_is_tried_with_message_when_port_is_not_forwarded(monkeypatch, tmp_path, capsys):
    # First phase (3 checks) fails, then UPnP succeeds and the next check passes.
    checks, maps = _prepare_direct(monkeypatch, tmp_path, 3, {"ok": True, "lan": "192.168.1.50"})
    seen = await _run(tmp_path)
    output = capsys.readouterr().out
    assert "Port 8444 isn't forwarded, trying UPnP..." in output
    assert maps == [8444]
    assert seen


async def test_error_names_port_lan_ip_and_never_uses_serveo_when_nothing_works(monkeypatch, tmp_path, capsys):
    checks, maps = _prepare_direct(monkeypatch, tmp_path, None, {"ok": False, "lan": "192.168.1.50", "reason": "No UPnP gateway was found."})
    with pytest.raises(DirectUnavailable) as caught:
        await _run(tmp_path)
    message = str(caught.value)
    assert "Port 8444 is not reachable" in message
    assert "TCP 8444 to 192.168.1.50:8444" in message
    assert "reserve 192.168.1.50" in message
    assert "enable UPnP" in message or "turn on UPnP" in message
    assert "No UPnP gateway was found." in message
    assert maps == [8444]
    assert "Port 8444 isn't forwarded, trying UPnP..." in capsys.readouterr().out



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
