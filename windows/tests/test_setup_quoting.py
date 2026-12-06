import re
from pathlib import Path

SETUP = Path(__file__).resolve().parents[1] / "setup.ps1"


def test_inline_python_given_to_native_programs_has_no_double_quotes():
    """Windows PowerShell 5.1 strips embedded double quotes from native-program
    arguments, which broke `python -c` code and so every Update (0.5.12)."""
    pattern = re.compile(r"'((?:[^']|'')*(?:import |from pre_vnc)(?:[^']|'')*)'")
    code = [m.group(1) for m in pattern.finditer(SETUP.read_text(encoding="utf-8"))]
    assert code, "expected inline python snippets in setup.ps1"
    assert not [snippet for snippet in code if '"' in snippet]
