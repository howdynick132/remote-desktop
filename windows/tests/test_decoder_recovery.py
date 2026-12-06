import importlib.util
import os
from pathlib import Path
import shutil
import subprocess

import pytest


def test_actual_decoder_reset_and_admission(tmp_path):
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('decoder_patches', root/'scripts/patch_moonlight.py')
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
        pytest.skip('Node.js required for actual pinned decoder regression')
    subprocess.run([node, str(root/'tests/decoder_recovery.cjs')], check=True, timeout=30,
                   env={**os.environ, 'PREVNC_TEST_STATIC': str(patches.STATIC),
                        'PREVNC_ORIGINAL_STATIC': str(original)})
