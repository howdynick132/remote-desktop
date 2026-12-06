from pathlib import Path
import shutil
import subprocess

import pytest

from pre_vnc.release_updates import FEED, PLAIN_ASSET

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "update_now.ps1"


def test_one_time_command_downloads_the_published_assets():
    text = SCRIPT.read_text(encoding="utf-8")
    assert f"github.com/{FEED}/releases/latest/download" in text
    assert PLAIN_ASSET in text and "update.json" in text
    # Never prints the access key or tokens.
    assert "access-key" not in text.lower()


@pytest.mark.skipif(shutil.which("powershell") is None, reason="Windows PowerShell only")
def test_one_time_command_parses_in_windows_powershell():
    command = ("$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
               f"'{SCRIPT}',[ref]$null,[ref]$e); if($e){{$e|Out-String; exit 1}}")
    assert subprocess.run(["powershell", "-NoProfile", "-Command", command]).returncode == 0
