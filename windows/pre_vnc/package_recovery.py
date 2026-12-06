"""Stdlib-only recovery, run before optional/native application imports."""

import json
import os
from pathlib import Path
import shutil


def write_journal(path, value):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def recover(root, *, already_locked=False):
    for directory in (root, root / "logs", root / "logs/runtime"):
        if directory.is_symlink() or (
            hasattr(directory, "is_junction") and directory.is_junction()
        ):
            raise RuntimeError("Linked interrupted-update directory refused.")
    path = root / "logs/runtime/package-update.json"
    if not path.is_file():
        return False
    state = json.loads(path.read_text())
    if state.get("phase") != "applying":
        return False
    from .release_updates import safe_target, update_lock

    if not already_locked:
        with update_lock(root):
            return recover(root, already_locked=True)

    runtime = (root / "logs/runtime").resolve()
    backup = Path(state["backup"])
    if (
        backup.parent.resolve() != runtime
        or not backup.name.startswith("package-backup-")
        or backup.is_symlink()
        or (hasattr(backup, "is_junction") and backup.is_junction())
    ):
        raise RuntimeError("Unsafe interrupted-update backup; refusing recovery.")
    names = state["files"]
    existed = set(state["existed"])
    if not isinstance(names, list) or len(names) > 4096:
        raise RuntimeError("Invalid interrupted-update journal.")
    for name in names:
        safe_target(root, name, state.get("initial_access", False))
        if name in existed:
            original = backup / name
            if not original.is_file() or original.is_symlink():
                raise RuntimeError("Incomplete interrupted-update backup.")
    for name in names:
        target = safe_target(root, name, state.get("initial_access", False))
        if name in existed:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".recovering")
            shutil.copy2(backup / name, temporary)
            os.replace(temporary, target)
        elif target.is_file():
            target.unlink()
    receipt = root / "config/update-state.json"
    if state.get("receipt_existed"):
        shutil.copy2(backup / "install-state.json", receipt)
    elif receipt.exists():
        receipt.unlink()
    write_journal(path, {**state, "phase": "rolled_back"})
    return True
