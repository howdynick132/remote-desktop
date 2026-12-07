"""Run the launcher and private Python environment for this platform."""

import os
from pathlib import Path
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parent
    if sys.platform == "win32":
        project = root / "windows"
        python = project / ".venv" / "Scripts" / "python.exe"
        setup = "Run setup.cmd from the repository root."
    elif sys.platform == "darwin":
        project = root / "mac"
        python = project / ".venv" / "bin" / "python"
        setup = "Follow the setup steps in mac/README.md."
    else:
        print("Remote Desktop supports Windows and macOS.", file=sys.stderr)
        return 1

    launcher = project / "launch.py"
    if sys.platform == "darwin" and not (python.is_file() and os.access(python, os.X_OK)):
        python = "python3"
    elif not python.is_file():
        print(f"Remote Desktop's private Python is missing. {setup}", file=sys.stderr)
        return 1
    if not launcher.is_file():
        print(f"Remote Desktop's launcher is missing: {launcher}", file=sys.stderr)
        return 1

    command = [str(python), str(launcher), *sys.argv[1:]]
    try:
        if sys.platform == "win32":
            # Keep the foreground process alive until the Windows launcher exits.
            child = subprocess.Popen(command)
            while True:
                try:
                    return child.wait()
                except KeyboardInterrupt:
                    # The child received Ctrl+C from the same console.
                    continue
        os.execvp(command[0], command)
    except OSError as exc:
        print(f"Could not start Remote Desktop: {exc}. {setup}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
