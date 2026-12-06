from __future__ import annotations

import base64
import hashlib
import hmac
import os
import configparser
from dataclasses import dataclass
from pathlib import Path


class ConfigurationError(RuntimeError):
    """Raised when a required local bridge setting is unsafe or absent."""


def legacy_service_password(encoded: str) -> str:
    """Decode UltraVNC's local legacy value in memory, never log/store plaintext."""
    from Crypto.Cipher import DES

    try:
        value = bytes.fromhex(encoded.strip())
        if len(value) != 9 or sum(value[:8]) & 255 != value[8]:
            raise ValueError()
        plain = DES.new(bytes((232, 74, 214, 96, 196, 114, 26, 224)), DES.MODE_ECB).decrypt(
            value[:8]
        )
        result = plain.rstrip(b"\0").decode("ascii")
        if not result:
            raise ValueError()
        return result
    except (ValueError, UnicodeError) as exc:
        raise ConfigurationError(
            "Existing VNC password data is invalid; rerun setup without deleting local settings."
        ) from exc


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
    password_source: str = "file"

    @property
    def web_dir(self) -> Path:
        return self.web_root or self.project_root / "web"

    @property
    def novnc_dir(self) -> Path:
        return self.project_root / "vendor" / "noVNC"

    @property
    def ultravnc_ini(self) -> Path:
        return Path(os.environ.get("ProgramData", r"C:\\ProgramData")) / "UltraVNC" / "ultravnc.ini"


SERVICE_KEY = bytes((232, 74, 214, 96, 196, 114, 26, 224))


def ultravnc_ini_path() -> Path:
    return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "UltraVNC" / "ultravnc.ini"


def _ini_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeError:
        return data.decode("latin-1")


def read_service_password(ini: Path | None = None) -> str | None:
    """The VNC server's own password (UltraVNC keeps it outside the project folder).

    Returns None when UltraVNC has no password set or the data is unreadable, so
    callers can fall back. The plaintext only ever lives in memory."""
    ini = ini or ultravnc_ini_path()
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(_ini_text(ini.read_bytes()))
        section = next(name for name in parser.sections() if name.casefold() == "ultravnc")
        encoded = parser[section]["passwd"].strip()
        return legacy_service_password(encoded) if encoded else None
    except (OSError, KeyError, StopIteration, UnicodeError, configparser.Error, ConfigurationError):
        return None


def encode_service_password(password: str) -> str:
    """UltraVNC's passwd= value: first 8 bytes DES-encrypted, plus a byte-sum check."""
    from Crypto.Cipher import DES

    raw = password.encode("ascii")[:8].ljust(8, b"\0")
    cipher = DES.new(SERVICE_KEY, DES.MODE_ECB).encrypt(raw)
    return (cipher + bytes((sum(cipher) & 255,))).hex().upper()


def write_service_password(password: str, ini: Path | None = None) -> None:
    """Set the VNC password in UltraVNC's own settings (needs administrator rights)."""
    import re

    ini = ini or ultravnc_ini_path()
    encoded = encode_service_password(password)
    data = ini.read_bytes() if ini.exists() else b""
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "latin-1"
    text = _ini_text(data) if data else "[ultravnc]\r\n"
    section = re.search(r"(?mi)^\[ultravnc\][ \t]*\r?$", text)
    if not section:
        text = text.rstrip("\r\n") + "\r\n[ultravnc]\r\npasswd=" + encoded + "\r\n"
    else:
        end = re.search(r"(?m)^\[", text[section.end():])
        stop = section.end() + (end.start() if end else len(text) - section.end())
        body = text[section.end():stop]
        if re.search(r"(?mi)^passwd=.*$", body):
            body = re.sub(r"(?mi)^passwd=.*$", lambda _: "passwd=" + encoded, body, count=1)
        else:
            body = "\r\npasswd=" + encoded + body
        text = text[:section.end()] + body + text[stop:]
    payload = text.encode(encoding)
    if encoding == "utf-16" and not payload.startswith((b"\xff\xfe", b"\xfe\xff")):
        payload = b"\xff\xfe" + payload
    ini.parent.mkdir(parents=True, exist_ok=True)
    ini.write_bytes(payload)


def _optional_key_value(path: Path, key: str) -> str | None:
    try:
        return _read_key_value(path, key)
    except ConfigurationError:
        return None


def load_settings(project_root: Path) -> Settings:
    """Remote desktop login = the VNC password, which lives outside this folder.

    1. config/private.txt with a password whose derived VNC password matches the
       server's: that is a file-based install made by older setups; keep it.
    2. Otherwise the VNC server's own password is the login, so wiping and
       re-cloning this folder never loses it.
    3. With no VNC password at all, fall back to config/private.txt."""
    private = project_root / "config" / "private.txt"
    file_password = _optional_key_value(private, "gateway_password")
    service = read_service_password()
    if file_password is not None and len(file_password) < 8:
        if service is None:
            raise ConfigurationError("gateway_password must be at least 8 characters long.")
        file_password = None  # Too short to use; the VNC password takes over.
    if file_password is not None and (service is None or service == derive_vnc_password(file_password)):
        return Settings(project_root=project_root, gateway_password=file_password,
                        vnc_password=derive_vnc_password(file_password), password_source="file")
    if service:
        return Settings(project_root=project_root, gateway_password=service,
                        vnc_password=service, password_source="vnc")
    if not private.is_file():
        raise ConfigurationError(
            "Missing remote desktop password: no VNC password is set and config/private.txt "
            "does not exist. Run setup, or remote --set-password as administrator."
        )
    raise ConfigurationError(f"{private} does not define gateway_password=...")
