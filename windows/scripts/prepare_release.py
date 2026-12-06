"""Owner-only release preparation; private signing/access keys never go to Git."""

from __future__ import annotations
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Random import get_random_bytes
from Crypto.Signature import pss

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pre_vnc.release_updates import MAGIC, PLAIN_ASSET, PUBLIC_KEY, canonical, inspect_archive  # noqa: E402
from pre_vnc.updater import dependency_digest  # noqa: E402
from scripts.build_distribution import build  # noqa: E402


def owner_keys(root, *, bits=3072):
    private = root / "config/publisher.private.json"
    public = root / PUBLIC_KEY
    if private.exists():
        value = json.loads(private.read_text())
        key = RSA.import_key(value["signing_private_key"])
        verification = RSA.import_key(public.read_bytes())
        if (
            not key.has_private()
            or verification.has_private()
            or verification.export_key() != key.public_key().export_key()
        ):
            raise RuntimeError("Publisher key pair does not match; nothing rotated.")
        return value
    if public.exists():
        raise RuntimeError(
            "Signing secret is missing. Restore the owner backup; do not replace the trusted public key."
        )
    key = RSA.generate(bits)
    value = {
        "schema": 1,
        "update_key": base64.b64encode(get_random_bytes(32)).decode(),
        "signing_private_key": key.export_key().decode(),
    }
    private.parent.mkdir(parents=True, exist_ok=True)
    # Create restrictive ACL before writing any secret bytes.
    with private.open("x"):
        pass
    try:
        if os.name == "nt":
            account = subprocess.check_output(["whoami"], text=True).strip()
            result = subprocess.run(
                [
                    "icacls",
                    str(private),
                    "/inheritance:r",
                    "/grant:r",
                    account + ":F",
                    "*S-1-5-18:F",
                    "*S-1-5-32-544:F",
                ],
                capture_output=True,
            )
            if result.returncode:
                raise RuntimeError("Cannot restrict publisher-key permissions.")
        else:
            private.chmod(0o600)
        private.write_text(json.dumps(value) + "\n")
        public.write_bytes(key.public_key().export_key() + b"\n")
    except BaseException:
        private.unlink(missing_ok=True)
        raise
    return value


def prepare(root, output, *, keys=None):
    keys = keys or owner_keys(root)
    output.mkdir(parents=True, exist_ok=True)
    archive = output / PLAIN_ASSET
    build(root, archive)
    data = archive.read_bytes()
    files = inspect_archive(data)
    if "config/update-access.json" in files:
        raise RuntimeError("Access key in public update payload!")
    if any("session-landscape" in n or "mac_remote" in n or n.endswith(".swift") for n in files):
        raise RuntimeError("Temporary landscape/Mac source entered the Windows package.")
    nonce = get_random_bytes(12)
    cipher = AES.new(base64.b64decode(keys["update_key"]), AES.MODE_GCM, nonce=nonce)
    cipher.update(MAGIC)
    encrypted, tag = cipher.encrypt_and_digest(data)
    payload = MAGIC + nonce + tag + encrypted
    (output / "RemoteDesktop-Windows11.enc").write_bytes(payload)
    release_version = json.loads(files["project.json"])["version"]
    manifest = {
        "schema": 1,
        "product": "remote-desktop-windows",
        "version": release_version,
        "encrypted_bytes": len(payload),
        "encrypted_sha256": hashlib.sha256(payload).hexdigest(),
        "zip_sha256": hashlib.sha256(data).hexdigest(),
        # The same signed package, unencrypted and without any secret, so every
        # install type (including clones and copied folders) can update.
        "plain_asset": PLAIN_ASSET,
        "plain_bytes": len(data),
        "dependency_digest": dependency_digest(root),
    }
    signature = pss.new(RSA.import_key(keys["signing_private_key"])).sign(
        SHA256.new(canonical(manifest))
    )
    (output / "update.json").write_bytes(
        canonical({"manifest": manifest, "signature": base64.b64encode(signature).decode()}) + b"\n"
    )
    installer = output / "RemoteDesktop-Windows11.zip"
    audit = build(root, installer, update_access=keys["update_key"])
    report = {
        "version": release_version,
        "initial_installer": installer.name,
        "installer_sha256": audit["sha256"],
        "public_assets": ["RemoteDesktop-Windows11.enc", PLAIN_ASSET, "update.json"],
        "public_payload_has_access_key": False,
        "github_tokens_in_clients": False,
        "landscape_rescue_in_package": False,
        "mac_source_in_package": False,
    }
    (output / "release-report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/release")
    parser.add_argument("--init-keys", action="store_true")
    args = parser.parse_args()
    if args.init_keys:
        owner_keys(ROOT)
        print("Publisher keys ready; only the public verification key belongs in Git.")
    else:
        print(json.dumps(prepare(ROOT, args.output), indent=2))
