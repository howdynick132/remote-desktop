"""Verify the production publisher and unpack the exact public artifact."""
import hashlib
import json
from pathlib import Path
import sys


archive, envelope, source, dest = map(Path, sys.argv[1:])
sys.path.insert(0, str(source.resolve()))
from pre_vnc.release_updates import inspect_archive, verify_envelope

manifest = verify_envelope(
    envelope.read_bytes(), (source / "config/update-signing-public.pem").read_bytes()
)
assert manifest["version"] == "0.5.36", "Wrong publisher-signed version"
data = archive.read_bytes()
assert hashlib.sha256(data).hexdigest() == manifest["zip_sha256"]
files = inspect_archive(data)
assert json.loads(files["project.json"])["version"] == manifest["version"]
dest.mkdir(parents=True, exist_ok=False)
for name, contents in files.items():
    target = dest / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(contents)
print(f"Verified publisher signature, archive digest and {len(files)} managed files for Windows {manifest['version']}.")
