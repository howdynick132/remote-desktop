"""Build a shareable zip from an allowlist; never copy the installed project tree.

Run using the project Python. Sensitive values are read only for comparison and
are never printed, written into the archive, or included in its audit report.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "RemoteDesktop/"
FIXED_FILES = (
    "setup.cmd", "setup.ps1", "launch.cmd", "launch.py", "requirements.txt", "project.json",
    "vendor-lock.json", "config/private.example.txt", "config/streaming.example.json", "config/update-signing-public.pem",
    "config/ultravnc.ini.template", "config/setup.lock.json", "vendor/streaming.lock.json",
    "pre_vnc/__init__.py", "pre_vnc/background.py", "pre_vnc/config.py",
    "pre_vnc/console_agent.py", "pre_vnc/display.py", "pre_vnc/engines.py",
    "pre_vnc/gateway.py", "pre_vnc/processes.py", "pre_vnc/rfb.py", "pre_vnc/video_status.py",
    "pre_vnc/live_gateway.py", "pre_vnc/live_update.py", "pre_vnc/updater.py",
    "pre_vnc/release_updates.py", "pre_vnc/package_recovery.py",
    "pre_vnc/microphone.py", "pre_vnc/microphone_channel.py",
    "pre_vnc/streaming.py", "pre_vnc/terminal.py", "pre_vnc/cursor_state.py", "pre_vnc/performance.py", "pre_vnc/media_relay.py", "pre_vnc/tunnelrunner.py", "pre_vnc/access.py",
    "pre_vnc/direct.py", "pre_vnc/frontdoor.py", "scripts/install_frontdoor.ps1", "pre_vnc/acme_dns.py", "pre_vnc/name_service.py", "pre_vnc/upnp_map.py", "native/DisplayBridge.cs",
    "native/TestPattern.cs", "scripts/bootstrap.ps1", "scripts/install_streaming.ps1",
    "scripts/build_display_helper.ps1", "scripts/install_console_agent.ps1",
    "scripts/prepare_streaming.py", "scripts/patch_moonlight.py", "scripts/install_novnc.ps1", "scripts/install_command.ps1",
    "scripts/remove_single_click_mode.ps1", "web/desktop.html", "web/login.html",
    "scripts/migrate_install.py", "scripts/install_gamepad.ps1", "scripts/remote_paths.ps1",
    "web/assets/app.css", "web/assets/desktop.js", "web/assets/gaming.js",
    "web/assets/microphone.js", "web/assets/microphone-worklet.js",
    "web/assets/input-control.js", "web/assets/input-pressure.js", "web/assets/top-edge.js", "web/assets/transport-memory.js", "web/assets/controller.js", "web/assets/performance.js",
    "web/assets/session-policy.js", "web/assets/cursor-toggle.js", "web/assets/recovery-rfb.js", "web/assets/auto-mouse.js",
    "web/assets/cursor-toggle.css", "web/public/login.css", "web/public/favicon.svg",
)
RENAMED_FILES = {
    "docs/PORTABLE_README.txt": "README.txt",
    "docs/PORTABLE_THIRD_PARTY_NOTICES.txt": "THIRD_PARTY_NOTICES.txt",
    "vendor/UltraVNC_1824_x64_Setup.exe": "vendor/installers/UltraVNC_1824_x64_Setup.exe",
}
# Only noVNC's unmodified runtime modules and license notices, not its docs/tests/config.
NOVNC_ROOT_FILES = ("LICENSE.txt", "AUTHORS", "package.json")
TEXT_EXTENSIONS = {".py", ".ps1", ".cmd", ".js", ".css", ".html", ".json", ".txt", ".cs", ".svg", ".pem"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def read_source(root: Path, relative: str) -> bytes:
    path = root / relative
    for part in (path, *path.parents):
        if part == root.parent:
            break
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise ValueError(f"Refusing linked source path: {relative}")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Source escapes project root")
    return path.read_bytes()


def private_values(root: Path) -> set[bytes]:
    """Local comparison needles only; return no local file content to the user."""
    values: set[str] = set()
    private = root / "config" / "private.txt"
    if private.exists():
        for line in private.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("gateway_password="):
                password = line.split("=", 1)[1].strip()
                values.add(password)
                derived = hmac.new(password.encode(), b"pre-vnc/internal-vnc-password/v1", hashlib.sha256)
                values.add(base64.urlsafe_b64encode(derived.digest()).decode()[:8])

    def collect(item):
        if isinstance(item, dict):
            for key, value in item.items():
                if re.search(r"password|secret|token|credential|private.key", key, re.I) and isinstance(value, str):
                    values.add(value)
                else:
                    collect(value)
        elif isinstance(item, list):
            for value in item:
                collect(value)

    for path in (root / "logs" / "runtime").glob("*.json"):
        collect(json.loads(path.read_text(encoding="utf-8-sig")))
    pairing = root / "config" / "host-pc-pairing.txt"
    if pairing.is_file():
        values.add(pairing.read_text(encoding="ascii").strip())
    publisher = root/'config/publisher.private.json'
    if publisher.exists():
        data=json.loads(publisher.read_text())
        values.update((data['update_key'],data['signing_private_key']))
    turn = root / "config" / "turn.private.json"
    if turn.exists():
        collect(json.loads(turn.read_text(encoding="utf-8-sig")))
    ini = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "UltraVNC" / "ultravnc.ini"
    if ini.exists():
        values.update(re.findall(r"(?mi)^passwd2?=(\S+)", ini.read_text(encoding="utf-8-sig")))
    encoded: set[bytes] = set()
    for value in values:
        if len(value) >= 8:
            encoded.update((value.encode("utf-8"), value.encode("utf-16-le")))
    return encoded


def scan_payload(files: dict[str, bytes], needles: set[bytes]) -> None:
    for name, data in files.items():
        if any(value in data for value in needles):
            raise ValueError(f"Local credential detected in approved file: {name}")
        # The only binary is the hash-verified public UltraVNC installer.
        if Path(name).suffix.lower() not in TEXT_EXTENSIONS:
            continue
        text = data.decode("utf-8-sig")
        patterns = (
            r"(?i)C:[\\/]+Users[\\/]+[^\\/\s\"']+",
            r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----",
            r"\bS-1-5-21-\d+-\d+-\d+(?:-\d+)?\b",
            r"(?i)\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3})\b",
        )
        if any(re.search(pattern, text) for pattern in patterns):
            raise ValueError(f"Personal or machine-specific content detected: {name}")


def build(root: Path, output: Path, *, update_access=None) -> dict:
    files = {relative: read_source(root, relative) for relative in FIXED_FILES}
    for source, target in RENAMED_FILES.items():
        files[target] = read_source(root, source)
    novnc = root / "vendor" / "noVNC"
    paths = [novnc / name for name in NOVNC_ROOT_FILES]
    for directory in ("core", "vendor/pako"):
        for path in (novnc / directory).rglob("*"):
            if path.is_file():
                relative = path.relative_to(novnc).as_posix()
                if path.suffix == ".js" or path.name.startswith(("LICENSE", "COPYING")):
                    paths.append(novnc / relative)
    for path in paths:
        relative = path.relative_to(root).as_posix()
        files[relative] = read_source(root, relative)
    lock = json.loads(files["config/setup.lock.json"])
    installer = "vendor/installers/UltraVNC_1824_x64_Setup.exe"
    if digest(files[installer]) != lock["ultravnc"]["sha256"]:
        raise ValueError("Bundled UltraVNC installer differs from the public pinned release")
    novnc_lock = json.loads(files["vendor-lock.json"])["noVNC"]
    if digest(files["vendor/noVNC/core/rfb.js"]) != novnc_lock["rfb_js_sha256"]:
        raise ValueError("noVNC runtime differs from the pinned upstream release")
    needles = private_values(root)
    scan_payload(files, needles)
    # Only an explicitly provisioned original installer gets this restricted
    # distribution key. Public encrypted update packages never contain it.
    access_name='config/update-access.json'
    if update_access is not None:
        key=base64.b64decode(update_access,validate=True)
        if len(key)!=32:
            raise ValueError('Invalid update-access key')
        files[access_name]=(json.dumps({'schema':1,'key':update_access})+'\n').encode()
    manifest = {
        "format": 1,
        "product": "Remote Desktop for Windows 11 x64",
        "files": [{"path": name, "sha256": digest(data), "bytes": len(data)}
                  for name, data in sorted(files.items())],
    }
    files["package-manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".zip.partial")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(files.items()):
            # Deterministic metadata contains no local username, paths, timestamps or ACLs.
            info = zipfile.ZipInfo(PREFIX + name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 0
            info.external_attr = 0x20
            archive.writestr(info, data)
    with zipfile.ZipFile(temporary) as archive:
        if archive.testzip():
            raise ValueError("ZIP integrity check failed")
        extracted = {entry.filename[len(PREFIX):]: archive.read(entry) for entry in archive.infolist()}
        if extracted != files:
            raise ValueError("ZIP round-trip content mismatch")
        scan_payload({n:d for n,d in extracted.items() if n!=access_name}, needles)
        if access_name in extracted:
            if json.loads(extracted[access_name])!={'schema':1,'key':update_access}:
                raise ValueError('Unexpected installer access data')
    temporary.replace(output)
    report = {
        "archive": output.name,
        "sha256": digest(output.read_bytes()),
        "bytes": output.stat().st_size,
        "files": len(files),
        "provisioned_update_access": update_access is not None,
        "checks": ["explicit source allowlist", "known local credential comparison",
                   "personal path / account / key / LAN address scan", "pinned upstream installer hash",
                   "noVNC rfb.js pin", "ZIP CRC and byte-for-byte extraction verification"],
        "excluded": ["config/private.txt", "config/turn.private.json", "config/streaming.json",
                     "logs and runtime state", "certificates and pairing keys", "screenshots",
                     ".venv and caches", ".git and agent metadata", "personal docs and device tests",
                     "installed Sunshine/Moonlight data"],
    }
    output.with_suffix(".audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "RemoteDesktop-Windows11.zip")
    args = parser.parse_args()
    print(json.dumps(build(ROOT, args.output.resolve()), indent=2))


if __name__ == "__main__":
    main()
