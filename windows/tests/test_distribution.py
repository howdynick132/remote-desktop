import importlib.util
import json
from pathlib import Path
import zipfile

import pytest

import launch


ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_distribution_round_trip_excludes_installed_state(tmp_path):
    builder = load_script("build_distribution")
    output = tmp_path / "portable.zip"
    report = builder.build(ROOT, output)
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
        assert "RemoteDesktop/launch.py" in names
        assert "RemoteDesktop/setup.cmd" in names
        assert "RemoteDesktop/vendor/installers/UltraVNC_1824_x64_Setup.exe" in names
        assert all(not any(part in {"logs", ".venv", ".git", "tests", "__pycache__"}
                           for part in Path(name).parts) for name in names)
        assert not any("private.txt" in name or "turn.private" in name for name in names)
        assert not any('session-landscape' in name or 'mac_remote' in name or name.endswith('.swift') for name in names)
        assert 'RemoteDesktop/config/update-access.json' not in names
        assert 'RemoteDesktop/config/publisher.private.json' not in names
        manifest = json.loads(archive.read("RemoteDesktop/package-manifest.json"))
        assert len(manifest["files"]) + 1 == len(names) == report["files"]
        for entry in manifest["files"]:
            assert builder.digest(archive.read("RemoteDesktop/" + entry["path"])) == entry["sha256"]
        assert b"adapter_name" not in archive.read("RemoteDesktop/config/streaming.example.json")
    assert output.with_suffix(".audit.json").is_file()


@pytest.mark.parametrize("data", [
    b"gateway_password=disposable-secret-for-package-test",
    b"C:\\Users\\private-owner\\Desktop",
    b"-----BEGIN RSA PRIVATE KEY-----",
    b"192.168.100.45",
])
def test_distribution_rejects_secret_and_personal_content(data):
    builder = load_script("build_distribution")
    with pytest.raises(ValueError):
        builder.scan_payload({"unexpected.py": data}, {b"disposable-secret-for-package-test"})


def test_cloudflared_uses_local_copy_before_path(tmp_path, monkeypatch):
    local = tmp_path / "vendor" / "tools" / "cloudflared.exe"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"not executed")
    monkeypatch.setattr(launch.shutil, "which", lambda _: str(tmp_path / "not-present.exe"))
    assert launch.find_cloudflared(tmp_path) == str(local)


def test_cloudflared_can_use_existing_path_install(tmp_path, monkeypatch):
    existing = tmp_path / "cloudflared.exe"
    existing.write_bytes(b"not executed")
    monkeypatch.setattr(launch.shutil, "which", lambda _: str(existing))
    assert launch.find_cloudflared(tmp_path) == str(existing)


def test_streaming_provisioning_generates_fresh_portable_state(tmp_path, monkeypatch):
    prepare = load_script("prepare_streaming")
    monkeypatch.setattr(prepare, "ROOT", tmp_path)
    (tmp_path / "config").mkdir()
    prepare.prepare()
    runtime = tmp_path / "logs" / "runtime"
    config = (runtime / "sunshine.conf").read_text()
    assert "adapter_name =" not in config and "encoder =" not in config
    assert "bind_address = 127.0.0.1" in config
    assert 'controller = enabled' in config
    assert 'gamepad_driver = vigembus' in config
    assert 'gamepad = x360' in config
    secrets = json.loads((runtime / "engine-secrets.json").read_text())
    assert len(secrets["agent_token"]) >= 48
    first_token = secrets["agent_token"]
    prepare.prepare()
    assert json.loads((runtime / "engine-secrets.json").read_text())["agent_token"] == first_token
    other = tmp_path / "other-pc"
    (other / "config").mkdir(parents=True)
    monkeypatch.setattr(prepare, "ROOT", other)
    prepare.prepare()
    assert json.loads((other / "logs/runtime/engine-secrets.json").read_text())["agent_token"] != first_token
