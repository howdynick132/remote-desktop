"""Overlay an original package into a detected legacy install, preserving state."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pre_vnc.release_updates import ACCESS, apply_files, managed, safe_target, update_lock
from pre_vnc.updater import assert_bridge_stopped, install_state, save_install_state


def migrate(source, target):
    source, target = source.resolve(), target.resolve()
    if source == target:
        raise RuntimeError("Migration source and target must differ.")
    if (target / ".git").exists():
        raise RuntimeError(
            "This is a developer Git checkout; use its Update command, not a ZIP overlay."
        )
    if not (target / "launch.py").is_file() or not (target / "config/private.txt").is_file():
        raise RuntimeError(
            "An existing bridge installation and password are required; nothing copied."
        )
    assert_bridge_stopped(target)
    manifest = json.loads((source / "package-manifest.json").read_text())
    files = {}
    for entry in manifest["files"]:
        name = entry["path"]
        if not managed(name, True) or name in files:
            raise RuntimeError("Invalid initial package path.")
        file = safe_target(source, name, True)
        data = file.read_bytes()
        if (
            len(data) != entry["bytes"]
            or hashlib.sha256(data).hexdigest().upper() != entry["sha256"].upper()
        ):
            raise RuntimeError("Initial package hash mismatch; nothing copied.")
        files[name] = data
    if ACCESS in files:
        import base64

        access = json.loads(files[ACCESS])
        if access.get("schema") != 1 or len(base64.b64decode(access["key"], validate=True)) != 32:
            raise RuntimeError("Invalid initial update access data.")
    files["package-manifest.json"] = (source / "package-manifest.json").read_bytes()
    state = install_state(target)
    with update_lock(target):
        backup = apply_files(
            target,
            files,
            lambda: save_install_state(target, {**state, "pending": True}),
            initial_access=True,
        )
    return {"migrated": True, "preferences_kept": True, "rollback_backup": backup.name}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(migrate(args.source, args.target)))
