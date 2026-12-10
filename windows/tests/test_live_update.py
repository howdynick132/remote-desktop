import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
from aiohttp import ClientSession, CookieJar

from pre_vnc.config import Settings, ConfigurationError
from pre_vnc.gateway import create_app, SESSIONS_KEY, THROTTLE_KEY
from pre_vnc.live_gateway import export_sessions, import_sessions
from pre_vnc.live_update import GatewayManager, snapshot_source

ROOT = Path(__file__).resolve().parents[1]

@pytest.fixture(autouse=True)
def _no_firewall_prompt(monkeypatch):
    import launch
    monkeypatch.setattr(launch, "ensure_firewall", lambda *args, **kwargs: None)




def fixture_root(tmp_path):
    shutil.copytree(ROOT / 'pre_vnc', tmp_path / 'pre_vnc', ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copytree(ROOT / 'web', tmp_path / 'web')
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config/private.txt').write_text('gateway_password=fixture8')
    (tmp_path / 'config/streaming.json').write_text('{"enabled":false}')
    return Settings(tmp_path, 'fixture8', '12345678', port=0)


def test_session_handoff_does_not_extend_expiry_or_cross_password_change(tmp_path):
    settings = Settings(tmp_path, 'fixture8', '12345678')
    first, second = create_app(settings), create_app(settings)
    token = first[SESSIONS_KEY].issue()
    first[THROTTLE_KEY].failed('test-client')
    state = export_sessions(first)
    assert import_sessions(second, state)
    assert second[SESSIONS_KEY].validate(token) == first[SESSIONS_KEY].validate(token)
    assert second[SESSIONS_KEY].sessions == first[SESSIONS_KEY].sessions
    assert list(second[THROTTLE_KEY].failures['test-client']) == list(first[THROTTLE_KEY].failures['test-client'])
    changed = create_app(Settings(tmp_path, 'different-password', '12345678'))
    assert not import_sessions(changed, state)
    assert changed[SESSIONS_KEY].validate(token) is None


async def test_real_child_preflight_defers_native_work_until_supervisor_activation(tmp_path):
    """Real child/IPC/lifetime with an owned inert native endpoint, no displays."""
    from pre_vnc.live_update import GatewayChild
    settings = fixture_root(tmp_path)
    (tmp_path/'config/streaming.json').write_text('{"enabled":true}')
    runtime = tmp_path/'logs/runtime'
    runtime.mkdir(parents=True)
    (runtime/'engine-secrets.json').write_text('{"agent_token":"fixture-only"}')
    source = tmp_path/'pre_vnc/streaming.py'
    source.write_text(source.read_text()+'''
# Isolated subprocess fixture: NEVER call the host console service/task.
async def fixture_agent(self, method, path, body=None):
    with (self.root/'fixture-native-calls.txt').open('a') as output:
        output.write(path+'\\n')
    if path == '/status':
        return {'session':{'unlocked':True},'active':bool(self.nonce),
                'engine_alive':bool(self.nonce),'cursor_protocol':1,'display_protocol':3}
    if path == '/prepare':
        return {'host_id':1,'app_id':2}
    return {}
async def fixture_task(self, **kwargs):
    raise RuntimeError('Native task access forbidden in owned fixture')
StreamingController.agent = fixture_agent
StreamingController.ensure_console_agent = fixture_task
engine_install_issue = lambda root: None
''')
    child = GatewayChild(tmp_path, snapshot_source(tmp_path))
    await child.start()
    probe = tmp_path/'fixture-native-calls.txt'
    try:
        await asyncio.sleep(1.1)
        assert not probe.exists(), 'Candidate preflight touched the native worker'
        await child.command('activate')
        for _ in range(150):
            if probe.exists() and '/prepare' in probe.read_text():
                break
            await asyncio.sleep(.01)
        assert probe.read_text().count('/prepare') == 1, 'No browser should be needed to prepare'
        await asyncio.sleep(1.1)
        assert probe.read_text().count('/prepare') == 1
        assert '/heartbeat' in probe.read_text()
    finally:
        await child.stop()
    assert probe.read_text().count('/restore') == 1, 'Stopping an idle warm bridge must restore'
    # A normal cold launcher start activates its child automatically too.
    manager = GatewayManager(settings)
    await manager.start()
    try:
        for _ in range(150):
            if probe.read_text().count('/prepare') == 2:
                break
            await asyncio.sleep(.01)
        assert probe.read_text().count('/prepare') == 2
    finally:
        await manager.close()
    assert probe.read_text().count('/restore') == 2


async def test_real_gateway_push_keeps_origin_cookie_and_old_build_on_bad_update(tmp_path):
    settings = fixture_root(tmp_path)
    manager = GatewayManager(settings)
    await manager.start()
    origin = f'http://127.0.0.1:{manager.port}'
    child = manager.active
    revision = manager.revision
    try:
        async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as client:
            response = await client.post(origin + '/login', data={'password': 'fixture8'}, allow_redirects=False)
            assert response.status == 302
            response = await client.get(origin + '/desktop', allow_redirects=False)
            assert response.status == 200
            assert response.headers['X-Bridge-Revision'] == revision
            original = await response.text()
            # Edit installed assets: running generation must remain immutable.
            (tmp_path / 'web/desktop.html').write_text(original.replace('Remote Desktop', 'Updated Desktop'))
            assert 'Updated Desktop' not in await (await client.get(origin + '/desktop')).text()
            await manager.update()
            assert manager.port == int(origin.rsplit(':', 1)[1])
            assert manager.active.process.pid != child.process.pid
            assert child.process.returncode is not None
            assert not child.build.exists()
            response = await client.get(origin + '/desktop', allow_redirects=False)
            assert response.status == 200, 'Login cookie did not survive update'
            assert 'Updated Desktop' in await response.text()
            assert response.headers['X-Bridge-Revision'] != revision
            good_child = manager.active
            good_revision = manager.revision
            (tmp_path / 'pre_vnc/gateway.py').write_text('def invalid syntax !')
            with pytest.raises(SyntaxError):
                await manager.update()
            assert manager.active is good_child and good_child.process.returncode is None
            assert manager.revision == good_revision
            assert (await client.get(origin + '/desktop', allow_redirects=False)).status == 200
            # A valid-syntax import failure is also rejected before old shutdown.
            (tmp_path / 'pre_vnc/gateway.py').write_text('raise RuntimeError("bad candidate")')
            with pytest.raises(RuntimeError, match='failed preflight'):
                await manager.update()
            assert manager.active is good_child and good_child.process.returncode is None
            assert list(good_child.build.parent.iterdir()) == [good_child.build]
    finally:
        await manager.close()
    assert manager.active.process.returncode is not None
    assert not manager.active.build.exists()


async def test_tunnelrunner_public_origin_keeps_port_at_gateway(tmp_path):
    from pre_vnc.gateway import COOKIE_NAME

    manager = GatewayManager(fixture_root(tmp_path))
    await manager.start()
    local = f"http://127.0.0.1:{manager.port}"
    host = "fixture.personal.serverregister.link"
    manager.public_authority = f"{host}:8444"
    try:
        async with ClientSession() as client:
            async with client.post(local + "/login", data={"password": "fixture8"},
                                   headers={"Host": host}, allow_redirects=False) as login:
                assert login.status == 302
                cookie = login.cookies[COOKIE_NAME]
                assert cookie["secure"]
            for origin, authenticated, expected in [
                (f"https://{host}:8444", True, 200),
                (f"https://{host}:8444", False, 302),
                (f"https://{host}", True, 403),
                (f"https://{host}:8445", True, 403),
                ("https://unrelated.example:8444", True, 403),
            ]:
                headers = {"Host": host, "Origin": origin}
                if authenticated:
                    headers["Cookie"] = f"{COOKIE_NAME}={cookie.value}"
                async with client.post(local + "/api/diagnostic", json={}, headers=headers,
                                       allow_redirects=False) as response:
                    assert response.status == expected
    finally:
        await manager.close()


def test_old_running_bridge_is_not_restarted_by_update_request(tmp_path, monkeypatch):
    import launch
    monkeypatch.setattr(launch, 'control', lambda *_: {'phase': 'running'})
    monkeypatch.setattr(launch, 'stop_background', lambda *_: pytest.fail('Existing tunnel stopped'))
    monkeypatch.setattr(launch, 'spawn_detached', lambda *_: pytest.fail('Existing tunnel replaced'))
    with pytest.raises(ConfigurationError, match='initial restart'):
        launch.update_background(tmp_path)


@pytest.mark.skipif(os.name != 'nt', reason='Windows fake tunnel fixture')
async def test_real_supervisor_keeps_same_tunnel_process_across_push(tmp_path, monkeypatch):
    import launch
    from pre_vnc.background import BridgeRuntime
    settings = fixture_root(tmp_path)
    source = tmp_path / 'FakeTunnel.cs'
    source.write_text('using System; using System.Threading; class FakeTunnel { static void Main() { '
                      'Console.WriteLine("https://fixture.trycloudflare.com"); '
                      'Console.WriteLine("Registered tunnel connection"); Console.Out.Flush(); '
                      'Thread.Sleep(Timeout.Infinite); } }')
    tunnel = tmp_path / 'FakeTunnel.exe'
    compiler = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    subprocess.run([str(compiler), '/nologo', '/target:exe', '/out:' + str(tunnel), str(source)], check=True, capture_output=True)
    monkeypatch.setattr(launch, 'find_cloudflared', lambda _: str(tunnel))
    real_spawn = asyncio.create_subprocess_exec
    tunnels = []

    async def spawn(*args, **kwargs):
        child = await real_spawn(*args, **kwargs)
        if str(args[0]) == str(tunnel):
            tunnels.append(child)
        return child

    monkeypatch.setattr(launch.asyncio, 'create_subprocess_exec', spawn)
    runtime = BridgeRuntime(tmp_path)
    assert await runtime.open()
    operation = asyncio.create_task(launch.run(settings, runtime, tunnel="cloudflare"))
    try:
        async with asyncio.timeout(15):
            while runtime.state['phase'] != 'running':
                if operation.done():
                    await operation
                await asyncio.sleep(.05)
        before = runtime.state['tunnel_pid']
        await runtime.update_handler()
        assert runtime.state['url'] == 'https://fixture.trycloudflare.com'
        assert len(tunnels) == 1 and tunnels[0].pid == before
        assert tunnels[0].returncode is None
        assert not operation.done()
    finally:
        operation.cancel()
        await asyncio.gather(operation, return_exceptions=True)
        await runtime.close()
    assert tunnels[0].returncode is not None


async def test_cancelled_push_does_not_leave_candidate_process(tmp_path, monkeypatch):
    from pre_vnc.live_update import GatewayChild
    settings = fixture_root(tmp_path)
    manager = GatewayManager(settings)
    await manager.start()
    entered = asyncio.Event()
    candidates = []
    real_command = GatewayChild.command

    async def command(self, operation, **kwargs):
        if operation == 'import':
            candidates.append(self)
            entered.set()
            await asyncio.Event().wait()
        return await real_command(self, operation, **kwargs)

    monkeypatch.setattr(GatewayChild, 'command', command)
    update = asyncio.create_task(manager.update())
    try:
        await asyncio.wait_for(entered.wait(), 10)
        update.cancel()
        await asyncio.gather(update, return_exceptions=True)
        assert candidates[0].process.returncode is not None
        assert not candidates[0].build.exists()
        assert manager.active.process.returncode is None
    finally:
        update.cancel()
        await asyncio.gather(update, return_exceptions=True)
        await manager.close()


async def test_failure_after_old_shutdown_revives_known_good_build(tmp_path, monkeypatch):
    from pre_vnc.live_update import GatewayChild
    settings = fixture_root(tmp_path)
    manager = GatewayManager(settings)
    await manager.start()
    good_build = manager.active.build
    real_command = GatewayChild.command

    async def command(self, operation, **kwargs):
        if operation == 'refresh_worker':
            raise RuntimeError('Synthetic post-shutdown failure')
        return await real_command(self, operation, **kwargs)

    monkeypatch.setattr(GatewayChild, 'command', command)
    try:
        with pytest.raises(RuntimeError, match='post-shutdown'):
            await manager.update()
        assert manager.active.build == good_build
        assert manager.active.process.returncode is None
        async with ClientSession() as client:
            response = await client.get(f'http://127.0.0.1:{manager.port}/login')
            assert response.status == 200
    finally:
        await manager.close()


async def test_push_cli_still_works_when_candidate_gateway_has_syntax_error(tmp_path):
    import sys
    from pre_vnc.background import BridgeRuntime
    settings = fixture_root(tmp_path)
    shutil.copy2(ROOT / 'launch.py', tmp_path / 'launch.py')
    runtime = BridgeRuntime(tmp_path)
    assert await runtime.open()
    manager = GatewayManager(settings, runtime)
    await manager.start()
    runtime.ready('https://fixture.trycloudflare.com')
    runtime.update_handler = manager.update
    old_pid = manager.active.process.pid
    (tmp_path / 'pre_vnc/gateway.py').write_text('def invalid syntax !')
    try:
        command = await asyncio.create_subprocess_exec(sys.executable, str(tmp_path / 'launch.py'), '--update',
            cwd=tmp_path, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await asyncio.wait_for(command.communicate(), 15)
        assert command.returncode != 0
        assert b'tunnel preserved' in stderr
        assert b'Traceback' not in stderr
        assert manager.active.process.pid == old_pid
        assert manager.active.process.returncode is None
        assert runtime.state['url'] == 'https://fixture.trycloudflare.com'
    finally:
        await runtime.close()
        await manager.close()
