"""Non-interactive dependency/password bootstrap. Never requests macOS privacy access."""
from pathlib import Path
import os
import secrets
root = Path(__file__).resolve().parents[1]
os.umask(0o077)
directory = root / 'config'
directory.mkdir(mode=0o700, exist_ok=True)
os.chmod(directory, 0o700)
password = directory / 'private.txt'
if not password.exists():
    password.write_text('gateway_password=' + secrets.token_urlsafe(24) + '\n')
os.chmod(password, 0o600)
print('Private password file ready: config/private.txt (value not printed).')
