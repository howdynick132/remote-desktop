"""Test the installed command paths without starting a bridge."""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"
PACKAGE = "windows" if WINDOWS else "mac"
ARGS = ["--start", "--serveo", "two words", ""]


@unittest.skipUnless(sys.platform in {"darwin", "win32"}, "requires Windows or macOS")
class RootLaunchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.outside = Path(temporary.name).resolve()
        cls.checkout = cls.outside / "relocated checkout"
        cls.project = cls.checkout / PACKAGE
        cls.project.mkdir(parents=True)
        shutil.copy2(ROOT / "launch.py", cls.checkout)
        (cls.project / "launch.py").write_text(
            "import json, sys\n"
            "print(json.dumps([sys.prefix, sys.argv[1:]]))\n"
            "raise SystemExit(37)\n",
            encoding="utf-8",
        )
        cls.private_env = cls.project / ".venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(cls.private_env)],
                       check=True, timeout=30)
        if WINDOWS:
            shutil.copy2(ROOT / "launch.cmd", cls.checkout)
            cls.helper = [os.environ["ComSpec"], "/d", "/c", "call", str(cls.checkout / "launch.cmd")]
        else:
            shutil.copy2(ROOT / "mac" / "remote", cls.project)
            path_dir = cls.outside / "path bin"
            path_dir.mkdir()
            (path_dir / "remote").symlink_to(cls.project / "remote")
            cls.helper = ["remote"]
            cls.env = {**os.environ, "PATH": str(path_dir) + os.pathsep + os.environ["PATH"]}
            cls.fallback_env = cls.outside / "fallback python"
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(cls.fallback_env)],
                           check=True, timeout=30)
            fallback = path_dir / "python3"
            fallback.write_text(f'#!/bin/sh\nexec {shlex.quote(str(cls.fallback_env / "bin/python3"))} "$@"\n',
                                encoding="utf-8")
            fallback.chmod(0o755)

    def invoke(self, command, cwd, args=ARGS):
        return subprocess.run([*command, *args], cwd=cwd, env=getattr(self, "env", None),
                              text=True, capture_output=True, timeout=15)

    def assert_forwarded(self, result, environment=None):
        self.assertEqual(result.returncode, 37, result.stderr)
        prefix, arguments = json.loads(result.stdout)
        self.assertEqual(Path(prefix).resolve(), environment or self.private_env)
        self.assertEqual(arguments, ARGS)

    def test_root_python_shim(self):
        for cwd, launcher in ((self.checkout, "launch.py"),
                              (self.project, "../launch.py"),
                              (self.outside, str(self.checkout / "launch.py"))):
            with self.subTest(cwd=cwd):
                self.assert_forwarded(self.invoke([sys.executable, launcher], cwd))

    def test_platform_helper_from_another_directory(self):
        self.assert_forwarded(self.invoke(self.helper, self.outside))

    def test_missing_private_python(self):
        moved = self.private_env.with_name(".venv-disabled")
        self.private_env.rename(moved)
        self.addCleanup(moved.rename, self.private_env)
        for command in ([sys.executable, str(self.checkout / "launch.py")], self.helper):
            with self.subTest(command=command):
                result = self.invoke(command, self.outside)
                if WINDOWS:
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("Run setup.cmd", result.stderr)
                else:
                    self.assert_forwarded(result, self.fallback_env)
