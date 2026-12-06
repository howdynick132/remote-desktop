import importlib.util
import json
from pathlib import Path

import pytest


@pytest.mark.parametrize('host', [{}, {'host_width': 2560, 'host_height': 1440},
    {'host_width': 1920, 'host_height': 1080, 'game_width': 2560, 'game_height': 1440}])
def test_setup_preserves_separate_host_resolution(tmp_path, monkeypatch, host):
    source = Path(__file__).resolve().parents[1] / 'scripts/prepare_streaming.py'
    spec = importlib.util.spec_from_file_location('prepare_streaming_fixture', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    (tmp_path / 'config').mkdir()
    target = tmp_path / 'config/streaming.json'
    target.write_text(json.dumps({'enabled': True, **host}))
    module.prepare()
    actual = json.loads(target.read_text())
    assert actual['width'] == 1920 and actual['height'] == 1080
    assert {key: actual[key] for key in ('host_width', 'host_height', 'game_width', 'game_height') if key in actual} == host


@pytest.mark.parametrize('enabled', [True, False])
def test_legacy_setup_merges_new_defaults_without_resetting_any_preference(tmp_path, monkeypatch, enabled):
    source = Path(__file__).resolve().parents[1] / 'scripts/prepare_streaming.py'
    spec = importlib.util.spec_from_file_location('prepare_legacy_fixture', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    (tmp_path/'config').mkdir()
    target = tmp_path/'config/streaming.json'
    old = {'enabled':enabled, 'width':1280, 'height':720, 'fps':120,
           'bitrate_kbps':35000, 'preserve_refresh_rate':False,
           'host_width':2560, 'host_height':1440,
           'custom_preference':{'nested':'keep'}, 'identity':'custom-viewer'}
    target.write_bytes(b'\xef\xbb\xbf'+json.dumps(old).encode())
    module.prepare()
    actual = json.loads(target.read_text())
    assert all(actual[key] == value for key, value in old.items())
    assert actual['agent_port'] == 6082  # Missing defaults can be added safely.
    runtime = tmp_path/'logs/runtime'
    secrets = (runtime/'engine-secrets.json').read_bytes()
    pairing = (runtime/'moonlight-data.json').read_bytes()
    module.prepare()
    assert (runtime/'engine-secrets.json').read_bytes() == secrets
    assert (runtime/'moonlight-data.json').read_bytes() == pairing


def test_invalid_existing_preferences_are_never_replaced(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / 'scripts/prepare_streaming.py'
    spec = importlib.util.spec_from_file_location('prepare_invalid_fixture', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    (tmp_path/'config').mkdir()
    target = tmp_path/'config/streaming.json'
    target.write_text('["invalid-preference-object"]')
    with pytest.raises(ValueError, match='not replaced'):
        module.prepare()
    assert target.read_text() == '["invalid-preference-object"]'


def test_component_rebuild_keeps_runtime_preferences_and_reasserts_loopback(tmp_path, monkeypatch):
    from scripts import prepare_streaming

    monkeypatch.setattr(prepare_streaming, "ROOT", tmp_path)
    (tmp_path / "config").mkdir()
    prepare_streaming.prepare()
    runtime = tmp_path / "logs/runtime"
    sunshine = runtime / "sunshine.conf"
    sunshine.write_text("bind_address = 0.0.0.0\nadapter_name = Fixture GPU\nnvenc_preset = 3\n")
    apps = runtime / "sunshine-apps.json"
    old_apps = b'{"env":{},"apps":[{"name":"Desktop"},{"name":"Existing game"}]}'
    apps.write_bytes(old_apps)
    moonlight = runtime / "moonlight-config.json"
    moonlight.write_text('{"web_server":{"bind_address":"0.0.0.0:6083"},'
                         '"webrtc":{"port_range":{"min":9901,"max":9902}}}')
    prepare_streaming.prepare(preserve_local_state=True)
    assert "adapter_name = Fixture GPU" in sunshine.read_text()
    assert "nvenc_preset = 3" in sunshine.read_text()
    assert "bind_address = 127.0.0.1" in sunshine.read_text()
    assert apps.read_bytes() == old_apps
    result = json.loads(moonlight.read_text())
    assert result["web_server"]["bind_address"] == "127.0.0.1:6083"
    assert result["webrtc"]["port_range"] == {"min": 9901, "max": 9902}
