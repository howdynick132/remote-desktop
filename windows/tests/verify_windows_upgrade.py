"""Exercise the actual distributed ZIPs and Windows shells without installing services."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zipfile import ZipFile


def verify(old_zip, new_zip):
    powershell = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
    ps = [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
    with tempfile.TemporaryDirectory(prefix="remote upgrade test ") as temp:
        base = Path(temp)
        target, new = (base / n / "RemoteDesktop" for n in ("installed", "fresh"))
        for archive, destination in ((old_zip, target), (new_zip, new)):
            with ZipFile(archive) as z:
                assert z.testzip() is None
                z.extractall(destination.parent)
        cfg = target / "config"
        assert json.loads((target / "project.json").read_text())["version"] == "0.5.4"
        (cfg / "private.txt").write_text("gateway_password=synthetic-test-value")
        (cfg / "streaming.json").write_text('{"enabled":false,"custom":"keep"}')
        (target / "logs/runtime").mkdir(parents=True)
        (target / "logs/launch.log").write_text("https://stale-fixture.trycloudflare.com")
        (target / "logs/runtime/pairing.bin").write_bytes(b"test-only pairing data")
        preserved = [cfg / "private.txt", cfg / "streaming.json", cfg / "update-access.json",
                     target / "logs/runtime/pairing.bin"]
        before = [hashlib.sha256(p.read_bytes()).digest() for p in preserved]
        stale = target / "pre_vnc/removed_test_module.py"
        stale.write_text("obsolete=True")
        # The friend ZIP must move the application out of Downloads, not just
        # patch whichever folder contained the old command. Use real package
        # hashes, NTFS ACLs and directory moves, never the host profile/task.
        legacy = target
        profile = base / "fixture account"
        profile.mkdir()
        target = profile / "remotedesktop"
        fresh_profile = base / "clean account"
        fresh_profile.mkdir()
        def init(profile_dir, old=None):
            return subprocess.run(ps + ["-Command", """
                . (Join-Path $env:TEST_PACKAGE 'setup.ps1')
                function Get-ScheduledTask { param($TaskName,$TaskPath,$ErrorAction) }
                function Prepare-DependencyUpdate {}
                function Find-LegacyInstall { return $env:TEST_PREVIOUS }
                $plan=Get-ProfileInstallPlan $env:TEST_PROFILE
                Initialize-ProfileHome $plan.Destination $plan.Legacy
            """], env={**os.environ, "TEST_PACKAGE": str(new), "TEST_PROFILE": str(profile_dir),
                       "TEST_PREVIOUS": str(old or "")}, capture_output=True, text=True)
        result = init(fresh_profile)
        assert result.returncode == 0, result.stderr
        assert (fresh_profile / "remotedesktop/launch.py").is_file()
        assert not (fresh_profile / "remotedesktop/config/private.txt").exists()
        conflict = base / "conflict"
        (conflict / "remotedesktop").mkdir(parents=True)
        keep = conflict / "remotedesktop/personal.txt"
        keep.write_bytes(b"untouched")
        assert init(conflict).returncode != 0 and keep.read_bytes() == b"untouched"
        (legacy / ".git").mkdir()
        assert init(profile, legacy).returncode != 0 and not target.exists()
        (legacy / ".git").rmdir()
        result = init(profile, legacy)
        assert result.returncode == 0, result.stderr
        assert stale.exists() and not (target / stale.relative_to(legacy)).exists()
        assert not (target / "logs/launch.log").exists()
        assert before == [hashlib.sha256((target / p.relative_to(legacy)).read_bytes()).digest() for p in preserved]
        assert before == [hashlib.sha256(p.read_bytes()).digest() for p in preserved]
        # Exercise repair/overlay of an already-canonical profile install too.
        result = init(profile, legacy)
        assert result.returncode == 0, result.stderr
        stale = target / stale.relative_to(legacy)
        stale.write_text("obsolete=True")
        subprocess.run([sys.executable, "-I", str(new / "scripts/migrate_install.py"),
                        "--source", str(new), "--target", str(target)], check=True, capture_output=True)
        assert not stale.exists() and list((target / "logs/runtime").glob(
            "package-backup-*/pre_vnc/removed_test_module.py"))
        assert before == [hashlib.sha256((target / p.relative_to(legacy)).read_bytes()).digest() for p in preserved]
        # Isolated project interpreter; use the test runner's installed packages
        # rather than install drivers, services or download packages in this test.
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(target / ".venv")], check=True)
        bin_dir = base / "private bin"
        bin_dir.mkdir()
        (target / "remote.bat").write_text('@echo off\ncall "%~dp0launch.cmd" --start\n')
        (legacy / "remote.cmd").write_text('@echo off\ncall "%~dp0launch.cmd" --status\n')
        (profile / "remote.bat").write_text(f'@echo off\ncall "{legacy}\\launch.cmd" --start\n')
        for ext, flag in (("bat", "--start"), ("cmd", "--status")):
            (bin_dir / ("remote." + ext)).write_text(f'@echo off\ncall "{target}\\launch.cmd" {flag}\n')
        subprocess.run(ps + ["-File", str(target / "scripts/install_command.ps1"),
                             "-CommandDirectory", str(bin_dir), "-PreviousRoot", str(legacy), "-LoginDirectory",
                             str(profile), "-NoPathChange"], check=True)
        assert not (legacy / "remote.cmd").exists() and len(list(legacy.glob("remote.cmd.before-setup-*.bak"))) == 1
        assert len(list(bin_dir.glob("remote.*.before-setup-*.bak"))) == 2
        assert not (target / "remote.bat").exists() and len(list(target.glob("remote.bat.before-setup-*.bak"))) == 1
        env = {**os.environ, "PATH": str(bin_dir) + ";" + os.environ["PATH"],
               "PYTHONPATH": os.pathsep.join(p for p in sys.path if p.endswith("site-packages"))}
        def run(args):
            return subprocess.check_output(args, cwd=base, env=env, text=True, timeout=30)
        # Perform setup's final receipt step only after confirming the fixture
        # interpreter can load the required modules. OS installs are not tested here.
        subprocess.run([str(target / ".venv/Scripts/python.exe"), "-c",
                        "import aiohttp; from Crypto.Cipher import DES"], cwd=target, env=env, check=True)
        subprocess.run([str(target / ".venv/Scripts/python.exe"), "-m", "pre_vnc.updater",
                        "--record-install"], cwd=target, env=env, check=True)
        cmd = [os.environ["ComSpec"], "/d", "/c"]
        assert Path(run(cmd + ["where remote"]).splitlines()[0]) == bin_dir / "remote.cmd"
        expected = "Remote Desktop " + json.loads((new / "project.json").read_bytes())["version"]
        assert run(cmd + ["remote --version"]).strip() == expected
        assert run(ps + ["-Command", "remote --version"]).strip() == expected
        assert subprocess.check_output(cmd + ["remote --version"], env=env, cwd=legacy, text=True).strip() == expected
        assert subprocess.check_output(cmd + ["remote --version"], env=env, cwd=profile, text=True).strip() == expected
        class Status(BaseHTTPRequestHandler):
            def do_GET(self):
                assert self.path == "/status" and self.headers["Authorization"] == "Bearer fixture"
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"phase":"running","instance":"fixture","url":"https://current.example.invalid"}')
            def log_message(self, *args):
                pass
        with ThreadingHTTPServer(("127.0.0.1", 0), Status) as server:
            (target / "logs/runtime/bridge-state.json").write_text(json.dumps({
                "control_port": server.server_port, "control_token": "fixture", "instance": "fixture",
                "url": "https://stale-fixture.trycloudflare.com"}))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                menu = run(cmd + ["remote"])
                assert "ssh -t" in menu and "--upgrade" in menu and "Status: ACTIVE" in menu
                assert menu.count("URL:") == 1
                for view in (menu, run(ps + ["-Command", "remote --status"])):
                    assert "https://current.example.invalid" in view and "stale-fixture" not in view
            finally:
                server.shutdown()
                thread.join()
    print("PASS: real ZIP migration, preserved preferences/access/pairing, obsolete-file backup, "
          "CMD and PowerShell command resolution, menu dispatch, and live URL selection.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_zip", type=Path)
    parser.add_argument("new_zip", type=Path)
    verify(**vars(parser.parse_args()))
