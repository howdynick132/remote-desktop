from pathlib import Path

import pytest

from pre_vnc.config import (
    ConfigurationError,
    derive_vnc_password,
    load_settings,
    legacy_service_password,
)


def test_custom_legacy_vnc_password_is_preserved_in_memory(tmp_path, monkeypatch):
    import json
    from Crypto.Cipher import DES

    plain = b"old-pass"
    cipher = DES.new(bytes((232, 74, 214, 96, 196, 114, 26, 224)), DES.MODE_ECB).encrypt(plain)
    encoded = (cipher + bytes((sum(cipher) & 255,))).hex()
    assert legacy_service_password(encoded) == "old-pass"
    config = tmp_path / "config"
    config.mkdir()
    (config / "private.txt").write_text("gateway_password=unchanged-bridge-password")
    (config / "vnc-compat.private.json").write_text(json.dumps({"read_service_password": True}))
    service = tmp_path / "program-data/UltraVNC"
    service.mkdir(parents=True)
    (service / "ultravnc.ini").write_text("[ultravnc]\npasswd=" + encoded)
    monkeypatch.setenv("ProgramData", str(service.parent))
    settings = load_settings(tmp_path)
    assert settings.vnc_password == "old-pass"
    assert settings.gateway_password == "unchanged-bridge-password"
    assert (config / "private.txt").read_text() == "gateway_password=unchanged-bridge-password"


def test_invalid_legacy_password_is_not_silently_replaced():
    with pytest.raises(ConfigurationError, match="invalid"):
        legacy_service_password("0000000000000000FF")


def test_vnc_password_is_deterministic_and_eight_ascii_bytes() -> None:
    value = derive_vnc_password("a long safe local bridge password")
    assert value == derive_vnc_password("a long safe local bridge password")
    assert len(value) == 8
    assert value.isascii()


def test_missing_password_file_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    with pytest.raises(ConfigurationError, match="Missing"):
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
