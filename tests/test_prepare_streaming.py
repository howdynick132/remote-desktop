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
