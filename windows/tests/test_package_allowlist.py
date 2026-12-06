import re
from pathlib import Path

from scripts.build_distribution import FIXED_FILES

ROOT = Path(__file__).resolve().parents[1]
IMPORT = re.compile(r"^\s*(?:from pre_vnc(?:\.(\w+))? import ([\w, ]+)|import pre_vnc\.(\w+))", re.M)


def _imported_modules():
    names = set()
    for source in [ROOT / "launch.py", *sorted((ROOT / "pre_vnc").glob("*.py"))]:
        text = source.read_text(encoding="utf-8")
        for module, imported, direct in IMPORT.findall(text):
            if direct:
                names.add(direct)
            elif module:
                names.add(module)
            else:
                names.update(n.strip() for n in imported.split(",") if n.strip())
    return names


def test_every_pre_vnc_module_the_launcher_needs_ships_in_the_package():
    available = {p.stem for p in (ROOT / "pre_vnc").glob("*.py")}
    needed = {n for n in _imported_modules() if n in available and n != "__init__"}
    shipped = {Path(f).stem for f in FIXED_FILES if f.startswith("pre_vnc/")}
    missing = sorted(needed - shipped)
    assert not missing, f"build_distribution.FIXED_FILES is missing: {missing}"
