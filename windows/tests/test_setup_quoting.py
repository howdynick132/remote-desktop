import re
from pathlib import Path

SETUP = Path(__file__).resolve().parents[1] / "setup.ps1"


def test_inline_python_given_to_native_programs_has_no_double_quotes():
    """Windows PowerShell 5.1 strips embedded double quotes from native-program
    arguments, which broke `python -c` code and so every Update (0.5.12)."""
    pattern = re.compile(r"""'((?:[^'\n]|'')*)'|["]((?:[^"`\n]|`.)*)["]""")
    literals = (single or double for single, double in pattern.findall(SETUP.read_text(encoding="utf-8")))
    code = [literal for literal in literals if "import " in literal or "from pre_vnc" in literal]
    assert code, "expected inline python snippets in setup.ps1"
    assert not [snippet for snippet in code if '"' in snippet]
