"""Validate staged browser patches without modifying live vendor assets."""
from pathlib import Path
import importlib.util
import os
import shutil
import subprocess
import pytest


def test_staged_audio_backpressure_and_transport_memory(tmp_path):
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('staged_patches', root/'scripts/patch_moonlight.py')
    patches = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(patches)
    original = patches.STATIC
    shutil.copytree(original, tmp_path/'stream')
    patches.STATIC = tmp_path/'stream'
    patches.main()
    patches.main()  # All patches must remain idempotent.
    index = (patches.STATIC/'index.js').read_text()
    assert 'Math.max(1500, Math.min(WEBRTC_CONNECT_TIMEOUT_MS, requestedTimeout))' in index
    assert '}), connectTimeout);' in index
    node = shutil.which('node')
    node = os.environ.get('NODE_BINARY') or node
    if not node:
        pytest.skip('Node.js is required for the browser module regression test')
    subprocess.run([node, str(root/'tests/audio_latency.cjs')], check=True,
                   env={**os.environ, 'PREVNC_TEST_STATIC': str(patches.STATIC),
                        'PREVNC_ORIGINAL_STATIC': str(original)}, timeout=15)
    subprocess.run([node, str(root/'tests/connection_budget.cjs')], check=True,
                   env={**os.environ, 'PREVNC_TEST_STATIC': str(patches.STATIC)}, timeout=15)
