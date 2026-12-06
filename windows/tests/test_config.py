from pathlib import Path

import pytest

from pre_vnc.config import (
    ConfigurationError,
    derive_vnc_password,
    load_settings,
    legacy_service_password,
)


def _vnc_ini(tmp_path, monkeypatch, password, encoding="latin-1"):
    from pre_vnc.config import encode_service_password

    service = tmp_path / "program-data/UltraVNC"
    service.mkdir(parents=True, exist_ok=True)
    (service / "ultravnc.ini").write_text(
        "[admin]\nLoopbackOnly=1\n[ultravnc]\npasswd=" + encode_service_password(password) + "\npasswd2=\n",
        encoding=encoding,
    )
    monkeypatch.setenv("ProgramData", str(service.parent))
    return service / "ultravnc.ini"


def test_vnc_password_is_the_web_login_and_no_file_is_needed(tmp_path, monkeypatch):
    _vnc_ini(tmp_path, monkeypatch, "old-pass")
    (tmp_path / "config").mkdir()
    settings = load_settings(tmp_path)
    assert settings.gateway_password == "old-pass" == settings.vnc_password
    assert settings.password_source == "vnc"
    assert not (tmp_path / "config/private.txt").exists()


def test_vnc_password_wins_over_a_different_file_password(tmp_path, monkeypatch):
    _vnc_ini(tmp_path, monkeypatch, "old-pass")
    (tmp_path / "config").mkdir()
    (tmp_path / "config/private.txt").write_text("gateway_password=an-older-file-password")
    assert load_settings(tmp_path).gateway_password == "old-pass"


def test_file_install_whose_vnc_password_is_derived_keeps_its_file_password(tmp_path, monkeypatch):
    file_password = "an-existing-file-password"
    _vnc_ini(tmp_path, monkeypatch, derive_vnc_password(file_password))
    (tmp_path / "config").mkdir()
    (tmp_path / "config/private.txt").write_text(f"gateway_password={file_password}")
    settings = load_settings(tmp_path)
    assert settings.gateway_password == file_password
    assert settings.vnc_password == derive_vnc_password(file_password)
    assert settings.password_source == "file"


def test_file_password_is_only_a_fallback_without_a_vnc_password(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config/private.txt").write_text("gateway_password=fallback-file-password")
    settings = load_settings(tmp_path)
    assert (settings.gateway_password, settings.password_source) == ("fallback-file-password", "file")


def test_vnc_ini_in_utf16_is_read(tmp_path, monkeypatch):
    _vnc_ini(tmp_path, monkeypatch, "wide-pw!", encoding="utf-16")
    (tmp_path / "config").mkdir()
    assert load_settings(tmp_path).gateway_password == "wide-pw!"


def test_write_service_password_round_trips_and_keeps_other_settings(tmp_path, monkeypatch):
    from pre_vnc.config import read_service_password, write_service_password

    ini = _vnc_ini(tmp_path, monkeypatch, "firstpw1")
    ini.write_text(ini.read_text() + "[poll]\nTurboMode=1\n", encoding="latin-1")
    write_service_password("secondp2", ini)
    text = ini.read_text(encoding="latin-1")
    assert read_service_password(ini) == "secondp2"
    assert "LoopbackOnly=1" in text and "TurboMode=1" in text and "passwd2=" in text
    assert text.count("passwd=") == 1
    fresh = tmp_path / "fresh/ultravnc.ini"
    write_service_password("thirdpw3", fresh)
    assert read_service_password(fresh) == "thirdpw3"


def test_set_password_command_validates_and_writes(tmp_path, monkeypatch):
    import launch
    from pre_vnc.config import read_service_password

    ini = _vnc_ini(tmp_path, monkeypatch, "firstpw1")
    monkeypatch.setattr(launch, "control", lambda *a, **k: None)
    monkeypatch.setattr(launch, "legacy_status", lambda *a, **k: None)
    for bad in (("short", "short"), ("abcdefgh", "abcdefgX"), ("has space", "has space")):
        with pytest.raises(ConfigurationError):
            launch.set_password(tmp_path, reader=lambda b=bad: b)
        assert read_service_password(ini) == "firstpw1"
    message = launch.set_password(tmp_path, reader=lambda: ("n3wpass!", "n3wpass!"))
    assert "Saved" in message and read_service_password(ini) == "n3wpass!"


def test_set_password_refuses_while_the_bridge_runs(tmp_path, monkeypatch):
    import launch

    monkeypatch.setattr(launch, "control", lambda *a, **k: {"phase": "running"})
    with pytest.raises(ConfigurationError, match="Stop the bridge"):
        launch.set_password(tmp_path, reader=lambda: ("n3wpass!", "n3wpass!"))


def test_invalid_legacy_password_is_not_silently_replaced():
    with pytest.raises(ConfigurationError, match="invalid"):
        legacy_service_password("0000000000000000FF")


def test_vnc_password_is_deterministic_and_eight_ascii_bytes() -> None:
    value = derive_vnc_password("a long safe local bridge password")
    assert value == derive_vnc_password("a long safe local bridge password")
    assert len(value) == 8
    assert value.isascii()


def test_no_vnc_password_and_no_file_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    with pytest.raises(ConfigurationError, match="Missing remote desktop password"):
        load_settings(tmp_path)


def test_short_password_is_rejected(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "private.txt").write_text("gateway_password=short\n", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="at least 8"):
        load_settings(tmp_path)


def test_utf8_bom_password_file_is_accepted(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    password = "a sufficiently long gateway secret"
    (config / "private.txt").write_text(f"gateway_password={password}\n", encoding="utf-8-sig")
    assert load_settings(tmp_path).gateway_password == password


def test_eight_character_password_is_accepted(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / "private.txt").write_text("gateway_password=abcdefgh\n", encoding="utf-8")
    assert load_settings(tmp_path).gateway_password == "abcdefgh"
