"""Test staged latency fixes without replacing live vendor files or host input."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess

import pytest


def test_transport_pressure_cleanup_and_frame_burst_recovery(tmp_path):
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('latency_patches', root/'scripts/patch_moonlight.py')
    patches = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(patches)
    original = patches.STATIC
    # api_bindings is one directory above stream, as in the pinned package.
    shutil.copytree(original, tmp_path/'stream')
    shutil.copyfile(original.parent/'api_bindings.js', tmp_path/'api_bindings.js')
    patches.STATIC = tmp_path/'stream'
    patches.main()
    patches.main()
    node = os.environ.get('NODE_BINARY') or shutil.which('node')
    if not node:
        pytest.skip('Node.js required for actual client-module regression tests')
    subprocess.run([node, str(root/'tests/latency_pressure.cjs')], check=True, timeout=30,
                   env={**os.environ, 'PREVNC_TEST_STATIC':str(patches.STATIC),
                        'PREVNC_ORIGINAL_STATIC':str(original)})
    source = (patches.STATIC/'input.js').read_text()
    assert 'console.debug("PASTE TEXT"' not in source
    assert 'console.debug(isDown ? "DOWN"' not in source
    rtc = (patches.STATIC/'transport/webrtc.js').read_text()
    assert 'console.debug(`Tried sending packet' not in rtc
