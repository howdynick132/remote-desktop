import asyncio
import json
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from aiohttp import ClientSession, web

import launch
from pre_vnc import background, tunnelrunner
from pre_vnc.direct import DirectUnavailable
from pre_vnc.config import ConfigurationError, Settings

@pytest.fixture(autouse=True)
def _no_firewall_prompt(monkeypatch):
    monkeypatch.setattr(launch, "ensure_firewall", lambda *args, **kwargs: None)




def fake_gateway(root):
    app = web.Application()
    async def login(request):
        return web.Response(text="Fixture login", content_type="text/html", headers={"X-Remote-Desktop-Gateway": "fixture"})

    app.router.add_get("/login", login)
    return Settings(root, "fixture", "fixture", port=0), app


@pytest.mark.parametrize("failure", ["missing", "cli", "verification"])
async def test_default_never_falls_back_to_serveo(monkeypatch, tmp_path, capsys, failure):
    settings, app = fake_gateway(tmp_path / "Remotedesktop")
    monkeypatch.setattr(launch, "create_app", lambda settings: app)
    commands = []

    async def command(script, operation, *args):
        commands.append(operation)
        if operation == "up":
            if failure == "cli":
                raise tunnelrunner.TunnelRunnerUnavailable("synthetic CLI error")
            port, _, name = args
            return {"port": int(port), "name": name, "url": f"https://{name}.personal.serverregister.link:8444"}
        return {}

    async def verify(url, port, **kwargs):
        raise tunnelrunner.TunnelRunnerUnavailable("synthetic HTTPS error")

    async def serveo(port, ready):
        pytest.fail("Serveo was selected without --serveo")

    if failure != "missing":
        script = tmp_path / "TunnelRunner" / "tunnelrunner.py"
        script.parent.mkdir()
        script.touch()
    monkeypatch.setattr(tunnelrunner, "_command", command)
    monkeypatch.setattr(tunnelrunner, "_verify", verify)

    async def direct(settings_obj, port, ready):
        raise DirectUnavailable("synthetic direct failure")

    monkeypatch.setattr(launch, "run_serveo", serveo)
    monkeypatch.setattr(launch, "run_direct", direct)
    with pytest.raises(ConfigurationError) as caught:
        await launch.run(settings)
    message = str(caught.value)
    if failure == "missing":
        assert "synthetic direct failure" in message
    else:
        assert message == ("synthetic CLI error" if failure == "cli" else "synthetic HTTPS error")
    assert "Falling back to Serveo" not in capsys.readouterr().out
    assert commands == ([] if failure == "missing" else ["up", "down"])


async def test_git_install_uses_direct_when_tunnelrunner_is_not_installed(monkeypatch, tmp_path, capsys):
    settings, app = fake_gateway(tmp_path / "Remotedesktop")
    settings.project_root.mkdir()
    (settings.project_root / ".git").mkdir()
    monkeypatch.setattr(launch, "create_app", lambda settings: app)

    async def direct(settings_obj, port, ready):
        ready("https://ab12cd34ef56.holderid.personal.serverregister.link:80", 9)

    async def serveo(*args):
        pytest.fail("Serveo was selected")

    monkeypatch.setattr(launch, "run_direct", direct)
    monkeypatch.setattr(launch, "run_serveo", serveo)
    await launch.run(settings)
    output = capsys.readouterr().out
    assert "https://ab12cd34ef56.holderid.personal.serverregister.link:80" in output
    assert "Falling back to Serveo" not in output


@pytest.mark.parametrize("public_port", [80, 443])
@pytest.mark.parametrize("works", [True, False])
async def test_tunnelrunner_selects_verified_url_and_removes_owned_route_on_stop(
        monkeypatch, tmp_path, public_port, works):
    settings, app = fake_gateway(tmp_path / "Remotedesktop")
    monkeypatch.setattr(launch, "run_serveo", lambda *args: pytest.fail("Serveo was selected"))
    script = tmp_path / "TunnelRunner" / "tunnelrunner.py"
    script.parent.mkdir()
    assert tunnelrunner.preferred_port(settings.project_root) == 80
    if public_port == 443:
        tunnelrunner.save_public_port(settings.project_root, public_port)
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with Path(__file__).with_suffix('.calls').open('a') as calls:\n"
        "    calls.write(json.dumps(args) + '\\n')\n"
        "if args[0] == 'up':\n"
        "    name = args[3]\n"
        "    host = f'https://{name}.personal.serverregister.link'\n"
        "    route = dict(name=name, port=int(args[1]), url=host + ':8444', created=True)\n"
        "    print(json.dumps(route))\n"
        "else:\n"
        "    print('{}')\n",
        encoding="utf-8",
    )
    marker = settings.project_root / "logs" / "runtime" / "tunnelrunner-route.json"
    marker.parent.mkdir(parents=True)
    previous_name = "r1-0000000000000000"
    marker.write_text(json.dumps(previous_name), encoding="utf-8")
    calls = script.with_suffix(".calls")
    previous_down = ["down", previous_name, "--json"]

    def create_app(*args):
        assert list(map(json.loads, calls.read_text().splitlines())) == [previous_down]
        assert not marker.exists()
        return app

    published = asyncio.Future()
    probes = []

    async def verify(url, port, *, public_port, listener):
        assert port > 0 and listener == 8444
        assert json.loads(marker.read_text(encoding="utf-8")) == urlsplit(url).hostname.split(".")[0]
        assert (urlsplit(url).port or 443) == public_port
        probes.append(public_port)
        if not works:
            raise tunnelrunner.TunnelRunnerUnavailable("synthetic wrong login page")

    monkeypatch.setattr(launch, "create_app", create_app)
    monkeypatch.setattr(tunnelrunner, "_verify", verify)
    runtime = SimpleNamespace(ready=published.set_result, publish=lambda **fields: None, update_task=None)
    task = asyncio.create_task(launch.run(settings, runtime=runtime, controller=object()))
    if works:
        try:
            url = await asyncio.wait_for(published, 8)
            assert (urlsplit(url).port or 443) == public_port
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    else:
        with pytest.raises(tunnelrunner.TunnelRunnerUnavailable, match="wrong login"):
            await asyncio.wait_for(task, 8)
        assert not published.done()
    _, up, down = map(json.loads, calls.read_text().splitlines())
    assert up[2] == "--name" and up[-1] == "--json"
    assert up[3].startswith("r1-") and len(up[3]) == 19 and "." not in up[3]
    assert down == ["down", up[3], "--json"]
    assert not marker.exists()
    assert probes == [public_port]


async def test_running_tunnel_repairs_one_confirmed_public_route_loss(monkeypatch, tmp_path):
    settings, app = fake_gateway(tmp_path / "Remotedesktop")
    commands, announced, losses = [], [], []
    public_results = iter((200, 404, 200, 404, 404, 404, 200, 404, 404, 404))
    active = set()
    monkeypatch.setattr(tunnelrunner, "find_tunnelrunner", lambda root: tmp_path / "tunnelrunner.py")
    monkeypatch.setattr(tunnelrunner, "HEALTH_CHECK_INTERVAL", 0)

    async def command(script, operation, *args):
        name = args[-1]
        commands.append((operation, name))
        if operation == "up":
            active.add(name)
            return {"created": True, "name": name, "port": int(args[0]),
                    "url": f"https://{name}.personal.serverregister.link:8444"}
        active.remove(name)
        return {}

    async def public_login(request):
        assert request.match_info["name"] in active
        status = next(public_results)
        return web.Response(status=status, text="Fixture login", content_type="text/html",
                            headers={"X-Remote-Desktop-Gateway": "fixture"})

    app.router.add_get("/public/{name}/login", public_login)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]

    class LoopbackClient:
        def __init__(self, **kwargs):
            self.client = ClientSession(**kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *error):
            await self.client.close()

        def get(self, url, **kwargs):
            parsed = urlsplit(url)
            if parsed.scheme == "https":
                name = parsed.hostname.split(".")[0]
                url = f"http://127.0.0.1:{port}/public/{name}/login"
            return self.client.get(url, **kwargs)

    monkeypatch.setattr(tunnelrunner, "ClientSession", LoopbackClient)
    monkeypatch.setattr(tunnelrunner, "_command", command)
    try:
        with pytest.raises(tunnelrunner.TunnelRunnerUnavailable, match="running TunnelRunner route stopped responding"):
            await tunnelrunner.run_tunnelrunner(settings, port, announced.append, on_lost=losses.append)
    finally:
        await runner.cleanup()

    first, second = [urlsplit(url).hostname.split(".")[0] for url in announced]
    assert first != second
    assert commands == [("up", first), ("down", first), ("up", second), ("down", second)]
    assert len(losses) == 2 and "HTTP 404" in str(losses[0])
    assert not tunnelrunner._route_marker(settings.project_root).exists()


async def test_tunnelrunner_preserves_recovery_marker_if_cleanup_fails(monkeypatch, tmp_path):
    settings, _ = fake_gateway(tmp_path)
    marker = settings.project_root / "logs" / "runtime" / "tunnelrunner-route.json"
    script = tmp_path / "tunnelrunner.py"
    name = "r1-0000000000000000"
    monkeypatch.setattr(tunnelrunner, "find_tunnelrunner", lambda root: script)
    monkeypatch.setattr(tunnelrunner.secrets, "token_hex", lambda size: "00" * size)

    async def command(path, operation, *args):
        assert path == script
        assert json.loads(marker.read_text(encoding="utf-8")) == name
        if operation == "up":
            assert args == ("6080", "--name", name)
            raise tunnelrunner.TunnelRunnerUnavailable("registration interrupted")
        assert (operation, args) == ("down", (name,))
        raise tunnelrunner.TunnelRunnerUnavailable("cleanup interrupted")

    monkeypatch.setattr(tunnelrunner, "_command", command)
    with pytest.raises(tunnelrunner.TunnelRunnerUnavailable, match="registration interrupted"):
        await tunnelrunner.run_tunnelrunner(settings, 6080, lambda url: pytest.fail("Route was announced"))
    with pytest.raises(tunnelrunner.TunnelRunnerUnavailable, match="cleanup interrupted"):
        await tunnelrunner.recover_tunnelrunner_route(settings.project_root)
    assert json.loads(marker.read_text(encoding="utf-8")) == name


async def test_tunnelrunner_reports_conflicting_port_without_route_name(monkeypatch, tmp_path):
    async def communicate():
        return b'{"error": "Port 6080 is already registered as fixture."}', None

    async def spawn(*args, **kwargs):
        return SimpleNamespace(returncode=1, communicate=communicate)

    monkeypatch.setattr(tunnelrunner.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(tunnelrunner.TunnelRunnerUnavailable) as error:
        await tunnelrunner._command(tmp_path / "tunnelrunner.py", "up", "6080")
    assert str(error.value) == "TunnelRunner already has a route registered for gateway port 6080"


@pytest.mark.parametrize("bad_url", [
    "https://test.personal.serverregister.link:0",
    "https://test.personal.serverregister.link:70000",
    "https://test.personal.serverregister.link:8444/login",
    "https://test.personal.serverregister.link:8444@other.example",
    "http://test.personal.serverregister.link:8444",
])
def test_tunnelrunner_rejects_invalid_public_origin(bad_url):
    with pytest.raises(tunnelrunner.TunnelRunnerUnavailable, match="invalid public URL"):
        tunnelrunner._public_url({"name": "test", "port": 6080, "url": bad_url}, "test", 6080)


async def test_tunnelrunner_verifies_login_page_through_public_url(monkeypatch, tmp_path):
    _, app = fake_gateway(tmp_path)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    public = "https://test.personal.serverregister.link:8444"
    requests = []

    class LoopbackClient:
        def __init__(self, **kwargs):
            self.client = ClientSession(**kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *error):
            await self.client.close()

        def get(self, url, **kwargs):
            requests.append((url, kwargs["allow_redirects"]))
            return self.client.get(url.replace(public, f"http://127.0.0.1:{port}"), **kwargs)

    monkeypatch.setattr(tunnelrunner, "ClientSession", LoopbackClient)
    try:
        await tunnelrunner._verify(public, port)
        assert requests == [(f"http://127.0.0.1:{port}/login", False), (f"{public}/login", False)]
    finally:
        await runner.cleanup()


@pytest.mark.parametrize(("flag", "expected"), [
    ([], "tunnelrunner"), (["--direct"], "tunnelrunner"),
    (["--serveo"], "serveo"),
])
@pytest.mark.parametrize("mode", ["--start", "--restart"])
def test_cli_passes_selected_provider_to_detached_worker(monkeypatch, tmp_path, flag, expected, mode):
    worker = []
    stopped = []
    monkeypatch.setattr(sys, "argv", ["launch.py", mode, *flag])
    monkeypatch.setattr(launch, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(launch, "stop_background", stopped.append)
    monkeypatch.setattr(launch, "control", lambda root: None)
    monkeypatch.setattr(launch, "require_dependencies_ready", lambda root: None)
    monkeypatch.setattr(launch, "spawn_detached", lambda command, root: worker.extend(command[3:]))
    monkeypatch.setattr(launch, "wait_ready", lambda *args, **kwargs: {"phase": "running", "url": "https://fixture.example.test"})
    launch.main()
    assert worker == ([] if expected == "tunnelrunner" else [f"--{expected}"])
    assert stopped == ([tmp_path] if mode == "--restart" else [])


async def test_forced_serveo_skips_tunnelrunner_and_cloudflare(monkeypatch, tmp_path):
    settings, app = fake_gateway(tmp_path)
    monkeypatch.setattr(launch, "create_app", lambda settings: app)
    monkeypatch.setattr(launch, "run_tunnelrunner", lambda *args: pytest.fail("TunnelRunner was selected"))
    calls = []

    async def serveo(port, ready):
        calls.append(port)
        ready("https://fixture.serveousercontent.com")

    monkeypatch.setattr(launch, "run_serveo", serveo)
    await launch.run(settings, tunnel="serveo")
    assert len(calls) == 1 and calls[0] > 0


async def test_serveo_parses_url_and_stops_owned_ssh_on_cancel(monkeypatch):
    output = asyncio.StreamReader()
    output.feed_data(b"\x1b[32mForwarding HTTP traffic from https://test.serveousercontent.com\x1b[0m\n")
    stopped = asyncio.Event()

    class Process:
        returncode = None
        pid = 42
        stdout = output

        def terminate(self):
            self.returncode = -1
            stopped.set()

        async def wait(self):
            await stopped.wait()
            return self.returncode

    async def host_key(tool, ssh_port):
        assert tool == "ssh-keyscan"
        if ssh_port == 22:
            raise ConfigurationError("fixture port 22 unavailable")
        assert ssh_port == 443
        return b"[serveo.net]:443 ssh-ed25519 fixture\n"

    async def spawn(*args, **kwargs):
        assert args[0] == "ssh"
        assert args[args.index("-p") + 1] == "443"
        assert args[-4:] == ("80:127.0.0.1:6080", "--", "serveo.net", "--https-only")
        assert "-oStrictHostKeyChecking=yes" in args
        return Process()

    monkeypatch.setattr(launch.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(launch, "_serveo_host_key", host_key)
    monkeypatch.setattr(launch.asyncio, "create_subprocess_exec", spawn)
    async def verified(*args, **kwargs):
        assert args == ("https://test.serveousercontent.com", 6080)
    monkeypatch.setattr(launch, "_verify", verified)
    ready = asyncio.Future()
    task = asyncio.create_task(launch.run_serveo(6080, lambda *details: ready.set_result(details)))
    try:
        assert await asyncio.wait_for(ready, 2) == ("https://test.serveousercontent.com", 42)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert stopped.is_set()


def test_pinned_serveo_key_accepts_only_the_pinned_fingerprint():
    import base64
    import hashlib

    good = base64.b64encode(b"fixture-key").decode()
    original = launch.SERVEO_HOST_FINGERPRINT
    launch.SERVEO_HOST_FINGERPRINT = base64.b64encode(hashlib.sha256(b"fixture-key").digest()).decode().rstrip("=")
    try:
        line = f"serveo.net ssh-ed25519 {good}\n".encode()
        assert launch._pinned_serveo_key(line, b"serveo.net") == line
        other = f"serveo.net ssh-ed25519 {base64.b64encode(b'other').decode()}\n".encode()
        assert launch._pinned_serveo_key(other, b"serveo.net") is None
        assert launch._pinned_serveo_key(line, b"[serveo.net]:443") is None
    finally:
        launch.SERVEO_HOST_FINGERPRINT = original


async def test_serveo_host_key_falls_back_to_ssh_probe_when_keyscan_is_refused(monkeypatch):
    key = b"serveo.net ssh-ed25519 fixture\n"
    seen = []

    async def spawn(*args, **kwargs):
        seen.append(args[0])

        class Process:
            returncode = 0
            stdout = None

            async def communicate(self):
                return b"", b""

            async def wait(self):
                return 255

            def terminate(self):
                pass

        return Process()

    async def probe(ssh_port, host):
        seen.append("probe")
        return key

    monkeypatch.setattr(launch.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(launch, "_serveo_host_key_via_ssh", probe)
    assert await launch._serveo_host_key("ssh-keyscan", 22) == key
    assert seen == ["ssh-keyscan", "probe"]




def test_find_tunnelrunner_in_split_layout_and_override(monkeypatch, tmp_path):
    monkeypatch.delenv("TUNNELRUNNER_HOME", raising=False)
    app = tmp_path / "Remotedesktop" / "windows"
    app.mkdir(parents=True)
    assert tunnelrunner.find_tunnelrunner(app) is None
    script = tmp_path / "TunnelRunner" / "tunnelrunner.py"
    script.parent.mkdir()
    script.touch()
    assert tunnelrunner.find_tunnelrunner(app) == script
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "tunnelrunner.py").touch()
    monkeypatch.setenv("TUNNELRUNNER_HOME", str(other))
    assert tunnelrunner.find_tunnelrunner(app) == other / "tunnelrunner.py"
    monkeypatch.setenv("TUNNELRUNNER_HOME", str(tmp_path / "absent"))
    assert tunnelrunner.find_tunnelrunner(app) is None
