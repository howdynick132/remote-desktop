from pathlib import Path

import pytest

from pre_vnc.config import ConfigurationError, derive_vnc_password, load_settings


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
