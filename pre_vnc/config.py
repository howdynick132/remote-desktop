from __future__ import annotations

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass
from pathlib import Path


class ConfigurationError(RuntimeError):
    """Raised when a required local bridge setting is unsafe or absent."""


def _read_key_value(path: Path, key: str) -> str:
    if not path.is_file():
        raise ConfigurationError(
            f"Missing {path}. Copy config/private.example.txt to config/private.txt first."
        )
    # PowerShell 5.1 writes UTF-8 with a BOM for `-Encoding utf8`.
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        found_key, value = line.split("=", 1)
        if found_key.strip() == key:
            return value.strip()
    raise ConfigurationError(f"{path} does not define {key}=...")


def derive_vnc_password(gateway_password: str) -> str:
    """Return a deterministic, ASCII-only 8 byte legacy VNC password."""
    digest = hmac.new(
        gateway_password.encode("utf-8"), b"pre-vnc/internal-vnc-password/v1", hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")[:8]


@dataclass(frozen=True)
class Settings:
    project_root: Path
    gateway_password: str
    vnc_password: str
    host: str = "127.0.0.1"
    port: int = 6080
    vnc_host: str = "127.0.0.1"
    vnc_port: int = 5901
    idle_seconds: int = 30 * 60
    absolute_seconds: int = 2 * 60 * 60
    web_root: Path | None = None

    @property
    def web_dir(self) -> Path:
        return self.web_root or self.project_root / 'web'

    @property
    def novnc_dir(self) -> Path:
        return self.project_root / "vendor" / "noVNC"

    @property
    def ultravnc_ini(self) -> Path:
        return Path(os.environ.get("ProgramData", r"C:\\ProgramData")) / "UltraVNC" / "ultravnc.ini"


def load_settings(project_root: Path) -> Settings:
    password = _read_key_value(project_root / "config" / "private.txt", "gateway_password")
    if len(password) < 8:
        raise ConfigurationError("gateway_password must be at least 8 characters long.")
    return Settings(
        project_root=project_root,
        gateway_password=password,
        vnc_password=derive_vnc_password(password),
    )
