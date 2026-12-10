"""Signed release updates for every install type; no GitHub client token and no git."""

from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

FEED = "howdynick132/remote-desktop-updates"
PLAIN_ASSET = "RemoteDesktop-update.zip"
# Test hook: a base URL that serves update.json and the release assets. Every
# download is still verified against the signed manifest and the pinned key.
FEED_OVERRIDE_ENV = "REMOTE_DESKTOP_UPDATE_FEED"
MAGIC = b"RDU1"
MAX_ARCHIVE = 64 * 1024 * 1024
MAX_EXPANDED = 128 * 1024 * 1024
ACCESS = "config/update-access.json"
PUBLIC_KEY = "config/update-signing-public.pem"
FIXED = {
    "setup.cmd",
    "setup.ps1",
    "launch.cmd",
    "launch.py",
    "requirements.txt",
    "project.json",
    "vendor-lock.json",
    "package-manifest.json",
    "README.txt",
    "THIRD_PARTY_NOTICES.txt",
    "config/private.example.txt",
    "config/streaming.example.json",
    "config/ultravnc.ini.template",
    "config/setup.lock.json",
    PUBLIC_KEY,
    "vendor/streaming.lock.json",
    "vendor/installers/UltraVNC_1824_x64_Setup.exe",
    "vendor/noVNC/LICENSE.txt",
    "vendor/noVNC/AUTHORS",
    "vendor/noVNC/package.json",
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise RuntimeError("Invalid stable release version.")
    return tuple(map(int, value.split(".")))


def managed(name, initial_access=False):
    if (
        not isinstance(name, str)
        or "\\" in name
        or ":" in name
        or "\x00" in name
        or name.startswith("/")
        or "//" in name
    ):
        return False
    if re.search(r'[<>"|?*\x00-\x1f]', name) or PurePosixPath(name).as_posix() != name:
        return False
    parts = PurePosixPath(name).parts
    if not parts or any(
        p in {".", ".."}
        or p.rstrip(" .") != p
        or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", p)
        for p in parts
    ):
        return False
    if name in FIXED or (initial_access and name == ACCESS):
        return True
    allowed = {
        "pre_vnc": {".py"},
        "scripts": {".py", ".ps1"},
        "native": {".cs"},
        "web": {".js", ".css", ".html", ".svg"},
    }
    if parts[0] in allowed and len(parts) > 1:
        return PurePosixPath(name).suffix in allowed[parts[0]]
    return name.startswith(("vendor/noVNC/core/", "vendor/noVNC/vendor/pako/")) and (
        name.endswith(".js") or parts[-1].startswith(("LICENSE", "COPYING"))
    )


def verify_envelope(raw, public_key):
    from Crypto.Hash import SHA256
    from Crypto.PublicKey import RSA
    from Crypto.Signature import pss

    try:
        envelope = json.loads(raw)
        manifest = envelope["manifest"]
        pss.new(RSA.import_key(public_key)).verify(
            SHA256.new(canonical(manifest)), base64.b64decode(envelope["signature"], validate=True)
        )
        if manifest["schema"] != 1 or manifest["product"] != "remote-desktop-windows":
            raise ValueError()
        version(manifest["version"])
        for key in ("encrypted_sha256", "zip_sha256", "dependency_digest"):
            if not re.fullmatch("[0-9a-f]{64}", manifest[key]):
                raise ValueError()
        if not 0 < manifest["encrypted_bytes"] <= MAX_ARCHIVE:
            raise ValueError()
        return manifest
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "Update signature/manifest validation failed; nothing was installed."
        ) from exc


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or target.hostname not in {
            "github.com",
            "api.github.com",
            "release-assets.githubusercontent.com",
            "objects.githubusercontent.com",
        }:
            raise RuntimeError("Unexpected update download redirect.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def feed_override():
    value = os.environ.get(FEED_OVERRIDE_ENV, "").strip().rstrip("/")
    return value or None


def feed_url(name, tag=None):
    base = feed_override()
    if base:
        return f"{base}/{name}"
    if tag:
        return f"https://github.com/{FEED}/releases/download/{tag}/{name}"
    return f"https://github.com/{FEED}/releases/latest/download/{name}"


def fetch(url, limit, *, on_bytes=None, timeout=30):
    target = urllib.parse.urlsplit(url)
    override = feed_override()
    if override and url.startswith(override + "/") and target.scheme in {"http", "https"}:
        pass
    elif (
        target.scheme != "https"
        or target.hostname not in {"api.github.com", "github.com"}
        or target.username
    ):
        raise RuntimeError("Unexpected update download address.")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "RemoteDesktop-updater", "Accept": "application/vnd.github+json"},
    )
    try:
        opener = urllib.request.build_opener() if override else urllib.request.build_opener(SafeRedirect())
        with opener.open(request, timeout=timeout) as response:
            if on_bytes is None:
                data = response.read(limit + 1)
            else:
                buffer = io.BytesIO()
                while buffer.tell() <= limit:
                    chunk = response.read(min(256 * 1024, limit + 1 - buffer.tell()))
                    if not chunk:
                        break
                    buffer.write(chunk)
                    on_bytes(buffer.tell())
                data = buffer.getvalue()
        if len(data) > limit:
            raise RuntimeError("Update download exceeds its safe size limit.")
        return data
    except (OSError, urllib.error.URLError) as exc:
        raise RuntimeError(
            "Could not reach the update feed. Check Internet access and retry; your installation was kept."
        ) from exc


def latest(root, *, get=None):
    get = get or fetch
    try:
        # GitHub's stable asset link avoids API rate limits and account setup.
        raw = get(feed_url("update.json"), 64 * 1024)
        try:
            public_key = (root / PUBLIC_KEY).read_bytes()
        except OSError:
            raise RuntimeError("This install has no update signing key; reinstall with the one-time command.") from None
        manifest = verify_envelope(raw, public_key)
        try:
            current = json.loads((root / "project.json").read_text())["version"]
        except (OSError, ValueError, KeyError):
            current = "0.0.0"
        if version(manifest["version"]) < version(current):
            raise RuntimeError(
                "The update feed is older than this installation; downgrade refused."
            )
        return {
            "kind": "release",
            "version": manifest["version"],
            "installed": current,
            "behind": int(version(manifest["version"]) > version(current)),
            "ahead": 0,
            "manifest": manifest,
            "download": feed_url("RemoteDesktop-Windows11.enc", "v" + manifest["version"]),
            # Plain package: signed by the manifest's zip_sha256, needs no key,
            # so clones, copied folders and old installs can all update.
            "download_plain": feed_url(PLAIN_ASSET, "v" + manifest["version"])
            if manifest.get("plain_asset") == PLAIN_ASSET
            else None,
        }
    except (KeyError, ValueError, TypeError) as exc:
        raise RuntimeError("Update feed is incomplete or invalid; nothing was installed.") from exc


def decrypt(root, encrypted, manifest):
    from Crypto.Cipher import AES

    if (
        len(encrypted) != manifest["encrypted_bytes"]
        or hashlib.sha256(encrypted).hexdigest() != manifest["encrypted_sha256"]
        or not encrypted.startswith(MAGIC)
        or len(encrypted) < 32
    ):
        raise RuntimeError("Encrypted update was damaged; nothing was installed.")
    try:
        access = json.loads((root / ACCESS).read_text())
        key = base64.b64decode(access["key"], validate=True)
        if access.get("schema") != 1 or len(key) != 32:
            raise ValueError()
        cipher = AES.new(key, AES.MODE_GCM, nonce=encrypted[4:16])
        cipher.update(MAGIC)
        archive = cipher.decrypt_and_verify(encrypted[32:], encrypted[16:32])
    except (OSError, KeyError, ValueError, TypeError) as exc:
        raise RuntimeError(
            "The update access key is missing or invalid. Use the original ZIP supplied by the owner; local settings were kept."
        ) from exc
    if hashlib.sha256(archive).hexdigest() != manifest["zip_sha256"]:
        raise RuntimeError("Decrypted package digest mismatch; nothing was installed.")
    return archive


def inspect_archive(data):
    """Validate every entry before writing; local config and runtime are never managed."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files = {}
            total = 0
            seen = set()
            for entry in archive.infolist():
                if not entry.filename.startswith("RemoteDesktop/") or entry.is_dir():
                    raise ValueError()
                name = entry.filename[len("RemoteDesktop/") :]
                if (
                    not managed(name)
                    or name.casefold() in seen
                    or entry.external_attr >> 16 & 0o170000 == 0o120000
                ):
                    raise ValueError()
                seen.add(name.casefold())
                total += entry.file_size
                if total > MAX_EXPANDED or entry.file_size > MAX_ARCHIVE:
                    raise ValueError()
                files[name] = archive.read(entry)
            inventory = json.loads(files["package-manifest.json"])["files"]
            indexed = {entry["path"]: entry for entry in inventory}
            if len(indexed) != len(inventory) or set(indexed) != set(files) - {
                "package-manifest.json"
            }:
                raise ValueError()
            for name, entry in indexed.items():
                if (
                    hashlib.sha256(files[name]).hexdigest().upper() != entry["sha256"].upper()
                    or len(files[name]) != entry["bytes"]
                ):
                    raise ValueError()
            for required in (
                "project.json",
                "launch.py",
                "setup.ps1",
                "pre_vnc/updater.py",
                PUBLIC_KEY,
            ):
                if required not in files:
                    raise ValueError()
            lock = json.loads(files["config/setup.lock.json"])
            installer = "vendor/installers/UltraVNC_1824_x64_Setup.exe"
            if (
                hashlib.sha256(files[installer]).hexdigest().upper()
                != lock["ultravnc"]["sha256"].upper()
            ):
                raise ValueError()
            return files
    except (ValueError, KeyError, TypeError, zipfile.BadZipFile, RuntimeError) as exc:
        raise RuntimeError(
            "Update package validation failed; no installed files were changed."
        ) from exc


def safe_target(root, name, initial_access=False):
    if not managed(name, initial_access):
        raise RuntimeError("Unmanaged update target refused.")
    target = root / name
    for part in (root, *target.relative_to(root).parents):
        candidate = part if part == root else root / part
        if candidate.is_symlink() or (
            hasattr(candidate, "is_junction") and candidate.is_junction()
        ):
            raise RuntimeError("Linked update directory refused.")
    if target.is_symlink() or (hasattr(target, "is_junction") and target.is_junction()):
        raise RuntimeError("Linked update file refused.")
    if not target.resolve().is_relative_to(root.resolve()):
        raise RuntimeError("Update target escaped installation.")
    return target


def runtime_directory(root):
    runtime = root / "logs/runtime"
    for directory in (root, root / "logs", runtime):
        if directory.is_symlink() or (
            hasattr(directory, "is_junction") and directory.is_junction()
        ):
            raise RuntimeError("Linked runtime directory refused.")
    runtime.mkdir(parents=True, exist_ok=True)
    return runtime


@contextmanager
def update_lock(root):
    lock = runtime_directory(root) / "package-update.lock"
    if lock.is_symlink():
        raise RuntimeError("Linked update lock refused.")
    stream = lock.open("a+b")
    try:
        if not lock.stat().st_size:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("Another package update is already running.") from None
        yield
    finally:
        stream.close()


def installed_program_files(root, *, clean=False):
    """Inventory app-owned source, including leftovers from a mixed ZIP overlay."""
    previous = set()
    manifest = root / "package-manifest.json"
    if manifest.is_file() and not clean:
        try:
            return {
                entry["path"]
                for entry in json.loads(manifest.read_text())["files"]
                if managed(entry["path"])
            }
        except (ValueError, KeyError, TypeError):
            raise RuntimeError("Previous package inventory is damaged; no files replaced.") from None

    for family in ("pre_vnc", "web", "scripts", "native", "vendor/noVNC"):
        directory = root / family
        if family == "vendor/noVNC":
            safe_target(root, "vendor/noVNC/package.json")
        else:
            safe_target(root, family + ("/probe.js" if family == "web" else
                        "/probe.cs" if family == "native" else "/probe.py"))
        for parent, dirs, names in os.walk(directory, followlinks=False):
            for name in dirs[:]:
                child = Path(parent) / name
                if child.is_symlink() or (hasattr(child, "is_junction") and child.is_junction()):
                    raise RuntimeError("Linked legacy program directory refused.")
                if name == "__pycache__":
                    dirs.remove(name)
            for name in names:
                path = (Path(parent) / name).relative_to(root).as_posix()
                if managed(path):
                    previous.add(path)
    if manifest.is_file():
        # When replacing a mixed install, also retire old managed files that
        # are outside the scanned trees, if its previous inventory is readable.
        try:
            previous.update(entry["path"] for entry in json.loads(manifest.read_text())["files"]
                            if managed(entry["path"]))
        except (ValueError, KeyError, TypeError):
            pass
    return previous


def replace_file(source, target):
    """os.replace, retried briefly: antivirus or a closing process can hold a file."""
    for attempt in range(6):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.5)


def replace_program_file(source, target):
    # NTFS keeps a moved file's ACL. Create the replacement beside the target
    # so it inherits the installation directory's permissions, not staging's.
    replacement = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".incoming", delete=False) as stream:
            replacement = Path(stream.name)
            with source.open("rb") as contents:
                shutil.copyfileobj(contents, stream)
        replace_file(replacement, target)
    finally:
        if replacement is not None:
            replacement.unlink(missing_ok=True)


def apply_files(root, files, before_write=None, *, initial_access=False, clean_program=False, retire=True):
    """File transaction with a retained, local rollback copy; no config merging."""
    runtime = runtime_directory(root)
    previous = installed_program_files(root, clean=clean_program) if retire else set()
    targets = set(files) | previous
    for name in targets:
        safe_target(root, name, initial_access)
    backup = Path(tempfile.mkdtemp(prefix="package-backup-", dir=runtime))
    staged = Path(tempfile.mkdtemp(prefix="package-stage-", dir=runtime))
    existed = set()
    changed = []
    try:
        for name in targets:
            target = root / name
            if target.is_file():
                destination = backup / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, destination)
                existed.add(name)
        for name, data in files.items():
            target = staged / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        from .package_recovery import recover, write_journal

        receipt = root / "config/update-state.json"
        receipt_existed = receipt.is_file()
        if receipt_existed:
            shutil.copy2(receipt, backup / "install-state.json")
        journal = runtime / "package-update.json"
        state = {
            "phase": "applying",
            "backup": str(backup),
            "files": sorted(targets),
            "initial_access": initial_access,
            "existed": sorted(existed),
            "receipt_existed": receipt_existed,
        }
        write_journal(journal, state)
        if before_write:
            before_write()
        # Replace the inventory last, so an interrupted apply cannot pretend the
        # whole release is already installed. Full originals remain in backup.
        for name in sorted(targets - {"package-manifest.json"}) + ["package-manifest.json"]:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            changed.append(name)
            if name in files:
                if name == ACCESS:
                    replace_file(staged / name, target)
                else:
                    replace_program_file(staged / name, target)
            elif target.is_file():
                target.unlink()
        write_journal(journal, {**state, "phase": "complete"})
    except BaseException:
        if "journal" in locals() and journal.exists():
            recover(root, already_locked=True)
        raise
    finally:
        # Known generated directory, never the installation or a config folder.
        shutil.rmtree(staged)
    return backup


def update_package(root, *, active=False, apply_live=None, install_components=None, get=None, progress=None, output=None):
    with update_lock(root):
        return _update_package(
            root,
            active=active,
            apply_live=apply_live,
            install_components=install_components,
            get=get,
            progress=progress,
            output=output,
        )


def _update_package(root, *, active=False, apply_live=None, install_components=None, get=None, progress=None, output=None):
    from .package_recovery import recover

    recover(root, already_locked=True)
    from .updater import (
        DEPENDENCY_FILES,
        DependencyUpdateStarted,
        dependency_digest,
        install_dependencies,
        install_state, installed_version,
        save_install_state,
    )

    if progress:
        progress(0, 'Checking signed release feed')
    info = latest(root, get=get or fetch)
    state = install_state(root)
    pending = state.get("pending") or state.get("digest") != dependency_digest(root)
    if not info["behind"]:
        if pending:
            from .updater import RestartRequired
            if active:
                raise RestartRequired("The bridge must stop briefly to finish installing dependencies.")
            save_install_state(root, {**state, "pending": True})
            (install_components or install_dependencies)(root)
            receipt = install_state(root)
            if receipt.get("pending") or receipt.get("digest") != dependency_digest(root):
                raise RuntimeError("Dependency verification incomplete; retry Update.")
            return f"Installed Windows {installed_version(root)}. Dependencies verified."
        return f"Windows {installed_version(root)} is up to date."
    plain = info.get("download_plain")
    size = (info["manifest"].get("plain_bytes") if plain else None) or info["manifest"]["encrypted_bytes"]

    def report_download(received):
        progress(1, 'Downloading update', transfer=(received, size))

    if progress:
        report_download(0)
    target_url = plain or info["download"]
    if get is None:
        blob = fetch(target_url, MAX_ARCHIVE, on_bytes=report_download if progress else None)
    else:
        blob = get(target_url, MAX_ARCHIVE)
        if progress:
            report_download(len(blob))
    if progress:
        progress(2, 'Verifying downloaded package')
    if plain:
        # The signed manifest pins this exact package; no secret is involved.
        if hashlib.sha256(blob).hexdigest() != info["manifest"]["zip_sha256"]:
            raise RuntimeError("Downloaded package digest mismatch; nothing was installed.")
        archive_data = blob
    else:
        archive_data = decrypt(root, blob, info["manifest"])
    files = inspect_archive(archive_data)
    if json.loads(files["project.json"])["version"] != info["version"]:
        raise RuntimeError("Package version differs from its signed release.")
    from Crypto.PublicKey import RSA

    incoming_key = RSA.import_key(files[PUBLIC_KEY])
    current_key = RSA.import_key((root / PUBLIC_KEY).read_bytes())
    if (
        incoming_key.has_private()
        or incoming_key.export_key() != current_key.public_key().export_key()
    ):
        raise RuntimeError("Update signing-key replacement requires a new original installer.")
    from .updater import RestartRequired, checkout_top

    # A Git checkout is not a packaged install: keep its own inventory rules,
    # never write a package inventory into it and never retire repository files.
    checkout = checkout_top(root) is not None
    if checkout:
        files = {n: d for n, d in files.items() if n != "package-manifest.json"}
    dependency_names = set(DEPENDENCY_FILES) | {n for n in files if n.startswith("native/")}
    needs_setup = pending or any(
        (root / n).read_bytes() != files.get(n, b"") if (root / n).is_file() else n in files
        for n in dependency_names
    )
    if active and needs_setup:
        raise RestartRequired(
            "Stop the bridge before this dependency update. Nothing was replaced; choose Update again after stopping."
        )
    restart_names = {
        "launch.py",
        "pre_vnc/background.py",
        "pre_vnc/live_update.py",
        "pre_vnc/updater.py",
        "pre_vnc/release_updates.py",
        "pre_vnc/package_recovery.py",
    }
    restart = any(
        (root / n).read_bytes() != files.get(n, b"") if (root / n).is_file() else n in files
        for n in restart_names
    )
    if active and restart:
        raise RestartRequired(
            "Stop the bridge before this launcher/update-system change. Nothing was replaced."
        )
    if progress:
        progress(2, 'Installing verified program files')
    backup = apply_files(
        root,
        files,
        before_write=(lambda: save_install_state(root, {**state, "pending": True}))
        if needs_setup
        else None,
        retire=not checkout,
    )
    if needs_setup:
        save_install_state(root, {**state, "pending": True, "package_backup": str(backup)})
        try:
            if progress:
                progress(3, 'Preparing to install dependencies')
            (install_components or install_dependencies)(root)
        except DependencyUpdateStarted:
            raise
        except Exception as exc:
            raise RuntimeError(
                "Dependency update incomplete. Reopen remote to retry automatically; preferences were kept."
            ) from exc
        if install_state(root).get("pending") or install_state(root).get(
            "digest"
        ) != dependency_digest(root):
            raise RuntimeError("Dependency verification incomplete; retry Update.")
        return f"Release updated to {info['version']}. Dependencies verified automatically; preferences kept."
    if active and apply_live:
        if progress:
            progress(3, 'Applying update to the running bridge')
        apply_live()
        return f"Release updated to {info['version']} at the same URL; preferences kept."
    return f"Release updated to {info['version']}; preferences kept. Changes take effect on next launch."


def apply_downloaded(root, package, envelope, public_key=None):
    """Install an already-downloaded signed release over ``root`` (the one-time
    repair and first-install path). Same checks as Update; no git, no secrets."""
    root = Path(root)
    key_path = Path(public_key) if public_key else root / PUBLIC_KEY
    try:
        manifest = verify_envelope(Path(envelope).read_bytes(), key_path.read_bytes())
        data = Path(package).read_bytes()
    except OSError as exc:
        raise RuntimeError("Could not read the downloaded update files; nothing was installed.") from exc
    if hashlib.sha256(data).hexdigest() != manifest["zip_sha256"]:
        raise RuntimeError("Downloaded package digest mismatch; nothing was installed.")
    files = inspect_archive(data)
    if json.loads(files["project.json"])["version"] != manifest["version"]:
        raise RuntimeError("Package version differs from its signed release.")
    from Crypto.PublicKey import RSA

    installed_key = root / PUBLIC_KEY
    if installed_key.is_file() and (
        RSA.import_key(files[PUBLIC_KEY]).export_key()
        != RSA.import_key(installed_key.read_bytes()).public_key().export_key()
    ):
        raise RuntimeError("Update signing-key replacement requires a new original installer.")
    from .updater import checkout_top

    checkout = root.exists() and checkout_top(root) is not None
    if checkout:
        files = {n: d for n, d in files.items() if n != "package-manifest.json"}
    root.mkdir(parents=True, exist_ok=True)
    with update_lock(root):
        from .package_recovery import recover

        recover(root, already_locked=True)
        apply_files(root, files, retire=not checkout)
    return manifest["version"]


def cli(argv):
    import argparse

    parser = argparse.ArgumentParser(description="Verify and install a downloaded signed release.")
    parser.add_argument("--root", required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--envelope", required=True)
    parser.add_argument("--public-key")
    args = parser.parse_args(argv)
    try:
        print("Installed program files for version " + apply_downloaded(
            args.root, args.package, args.envelope, args.public_key), flush=True)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
