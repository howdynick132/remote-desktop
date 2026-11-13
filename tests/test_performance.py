import asyncio
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from pre_vnc.cursor_state import CaptureStability, CursorSampler, game_like_window, relative_hint
from pre_vnc.performance import sanitize_health
from pre_vnc.streaming import StreamingController

ROOT = Path(__file__).resolve().parents[1]


def test_actual_pinned_input_and_stats_and_recent_metrics(tmp_path):
    spec = importlib.util.spec_from_file_location('performance_patches', ROOT/'scripts/patch_moonlight.py')
    patches = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(patches)
    original = patches.STATIC
    shutil.copytree(original, tmp_path/'stream')
    shutil.copyfile(original.parent/'api_bindings.js', tmp_path/'api_bindings.js')
    patches.STATIC = tmp_path/'stream'
    patches.main()
    patches.main()
    node = os.environ.get('NODE_BINARY') or shutil.which('node')
    if not node:
        pytest.skip('Node.js required for actual pinned-module regression')
    subprocess.run([node, str(ROOT/'tests/performance_regressions.cjs')], check=True, timeout=30,
                   env={**os.environ, 'PREVNC_TEST_STATIC': str(patches.STATIC),
                        'PREVNC_ORIGINAL_STATIC': str(original)})


@pytest.mark.parametrize('value', [None, [], 'text', {'protocol': True}, {'protocol': 999}])
def test_health_invalid_protocol_is_unknown(value):
    assert sanitize_health(value) == {}


def test_health_whitelist_rejects_private_data_and_invalid_numbers():
    value = sanitize_health({'protocol': 1, 'rttMs': float('nan'), 'decodeMs': -1,
        'receiveMbps': float('inf'), 'inputBufferedBytes': True, 'freezeDelta': 10**1000,
        'transport': {'unexpected': 'object'}, 'route': [], 'signals': ['frame-stall', 'private-text'],
        'cookie': 'not-exported', 'sdp': 'not-exported', 'key': 'not-exported', 'peerIp': 'not-exported'})
    assert value['rttMs'] is value['decodeMs'] is value['inputBufferedBytes'] is None
    assert value['transport'] == value['route'] == 'unknown'
    assert value['signals'] == ['frame-stall']
    assert not {'cookie', 'sdp', 'key', 'peerIp'} & value.keys()


def test_captioned_typing_cursor_does_not_claim_game_capture():
    caption = 0x00C00000
    for name in ['Chrome_WidgetWin_1', 'Notepad', 'ApplicationFrameWindow']:
        assert not relative_hint(0, False, game_like_window(name, caption))
    assert game_like_window('UnrealWindow', caption)
    assert game_like_window('UnityWndClass', caption)
    assert game_like_window('SDL_app', 0)
    assert not game_like_window('Progman', 0)
    assert not game_like_window('', 0)
    assert relative_hint(0, True, False), 'Explicit game confinement must still work'


def test_capture_release_is_confirmed_before_network_delivery():
    now = [0.0]
    stable = CaptureStability(lambda: now[0])
    assert stable.observe(True)
    now[0] = .04
    assert stable.observe(False), 'Transient host cursor must not emit an unlock'
    now[0] = .12
    assert stable.observe(True)
    now[0] = .3
    assert stable.observe(False)
    now[0] = .46
    assert not stable.observe(False), 'Stable menu release must unlock without client-side double debounce'


@pytest.mark.parametrize('failure', [False, True])
def test_cursor_dpi_api_context_restored_even_on_failure(failure):
    calls = []
    sampler = CursorSampler.__new__(CursorSampler)
    sampler.set_dpi = lambda context: calls.append(context) or 123
    def sample():
        if failure:
            raise RuntimeError('owned API failure')
        return {'available': True}
    sampler._sample = sample
    if failure:
        with pytest.raises(RuntimeError):
            sampler.sample()
    else:
        assert sampler.sample() == {'available': True}
    assert len(calls) == 2 and calls[1] == 123


async def test_only_current_owner_can_submit_metrics_and_detach_clears_them(tmp_path):
    (tmp_path/'logs/runtime').mkdir(parents=True)
    controller = StreamingController(tmp_path)
    controller.owner_session, controller.client_id = 'owner', 'current'
    with pytest.raises(RuntimeError):
        controller.ping('stranger', client_id='current', health={'protocol': 1, 'rttMs': 99})
    controller.ping('owner', client_id='old', health={'protocol': 1, 'rttMs': 99})
    assert not controller.client_health
    controller.ping('owner', client_id='current', health={'protocol': 1, 'rttMs': 42})
    if controller.health_task:
        await controller.health_task
    assert controller.public_state()['client_health']['rttMs'] == 42
    assert json.loads((tmp_path/'logs/runtime/client-health.json').read_text())['metrics']['rttMs'] == 42
    await controller._detach_viewer('test')
    await controller.health_task
    assert controller.public_state()['client_health'] is None
    saved = json.loads((tmp_path/'logs/runtime/client-health.json').read_text())
    assert saved['active'] is False and 'metrics' not in saved and len(saved['samples']) == 1


async def test_server_diagnostic_history_stays_bounded_without_raw_input(tmp_path):
    controller = StreamingController(tmp_path)
    controller.owner_session, controller.client_id = 'owner', 'current'
    for n in range(1000):
        controller.ping('owner', client_id='current', health={'protocol': 1, 'rttMs': n, 'key': 'private'})
    assert len(controller.health_history) == 120
    assert 'private' not in json.dumps(list(controller.health_history))
    if controller.health_task:
        await controller.health_task


async def test_telemetry_disk_stall_does_not_block_input_loop_or_grow_queue(tmp_path, monkeypatch):
    controller = StreamingController(tmp_path)
    writes = []
    def slow_write(path, value):
        time.sleep(.1)
        writes.append(value)
    monkeypatch.setattr('pre_vnc.streaming.atomic_json', slow_write)
    controller._save_health({'sample': 0})
    await asyncio.sleep(.02)
    for n in range(1, 1000):
        controller._save_health({'sample': n})
    await asyncio.sleep(.01)
    assert not writes, 'The gateway loop must progress while the disk worker blocks'
    await controller.health_task
    assert len(writes) <= 2 and writes[-1] == {'sample': 999}


async def test_idle_preflight_does_not_erase_live_diagnostic_file(tmp_path):
    runtime = tmp_path/'logs/runtime'
    runtime.mkdir(parents=True)
    original = b'{"active":true,"metrics":{"rttMs":50}}'
    (runtime/'client-health.json').write_bytes(original)
    candidate = StreamingController(tmp_path)
    candidate.warmup_suspended = True
    await candidate.close()
    assert (runtime/'client-health.json').read_bytes() == original
