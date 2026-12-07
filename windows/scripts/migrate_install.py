"""Overlay an original package into a detected legacy install, preserving state."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pre_vnc.package_recovery import recover
from pre_vnc.release_updates import (
    ACCESS, apply_files, installed_program_files, managed, safe_target, update_lock, version,
)
from pre_vnc.updater import assert_bridge_stopped, install_state, save_install_state


def migrate(source, target):
    source, target = source.resolve(), target.resolve()
    if (target / ".git").exists():
        raise RuntimeError(
            "This is a developer Git checkout; use its Update command, not a ZIP overlay."
        )
    has_settings = any((target / name).is_file() for name in (
        "config/private.txt", "config/access-key.txt",
    ))
    if not (target / "launch.py").is_file() or not has_settings:
        raise RuntimeError(
            "An existing bridge installation with local settings is required; nothing copied."
        )
    assert_bridge_stopped(target)
    source_manifest = (source / "package-manifest.json").read_bytes()
    manifest = json.loads(source_manifest)
    files = {}
    seen = set()
    for entry in manifest["files"]:
        name = entry["path"]
        if not managed(name, True) or name.casefold() in seen:
            raise RuntimeError("Invalid initial package path.")
        seen.add(name.casefold())
        file = safe_target(source, name, True)
        data = file.read_bytes()
        if (
            len(data) != entry["bytes"]
            or hashlib.sha256(data).hexdigest().upper() != entry["sha256"].upper()
        ):
            raise RuntimeError("Initial package hash mismatch; nothing copied.")
        files[name] = data
    incoming = version(json.loads(files["project.json"])["version"])
    try:
        installed = version(json.loads((target / "project.json").read_text())["version"])
    except (FileNotFoundError, ValueError, KeyError, RuntimeError):
        installed = (0, 0, 0)  # Very old installs may have no version metadata.
    if incoming < installed:
        raise RuntimeError("This installer is older than the installed version. Nothing replaced.")
    if ACCESS in files:
        access = json.loads(files[ACCESS])
        if access.get("schema") != 1 or len(base64.b64decode(access["key"], validate=True)) != 32:
            raise RuntimeError("Invalid initial update access data.")
        local_access = safe_target(target, ACCESS, True)
        if local_access.is_file():
            # Update access is durable per-install state. Never overwrite it
            # or leave the resulting installed manifest asserting a new hash.
            if local_access.read_bytes() != files[ACCESS]:
                manifest["files"] = [entry for entry in manifest["files"] if entry["path"] != ACCESS]
                source_manifest = json.dumps(manifest, indent=2).encode() + b"\n"
            del files[ACCESS]
    files["package-manifest.json"] = source_manifest
    with update_lock(target):
        recover(target, already_locked=True)
        stale = installed_program_files(target, clean=True) - files.keys()
        if source == target and not stale:
            return {"migrated": False, "preferences_kept": True}
        state = install_state(target)
        backup = apply_files(
            target,
            files,
            lambda: save_install_state(target, {**state, "pending": True}),
            initial_access=True,
            clean_program=True,
        )
    return {"migrated": True, "preferences_kept": True, "rollback_backup": backup.name}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(migrate(args.source, args.target)))
