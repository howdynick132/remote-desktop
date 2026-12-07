import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest
from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pss

from pre_vnc import release_updates as releases
from pre_vnc.package_recovery import recover
from pre_vnc.updater import install_state, record_dependency_install


def archive_bytes(files):
    manifest = {
        "files": [
            {"path": n, "sha256": hashlib.sha256(d).hexdigest(), "bytes": len(d)}
            for n, d in files.items()
        ]
    }
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in {
            **files,
            "package-manifest.json": json.dumps(manifest).encode(),
        }.items():
            archive.writestr("RemoteDesktop/" + name, content)
    return data.getvalue()


@pytest.fixture(scope="module")
def signing_key():
    return RSA.generate(2048)


@pytest.fixture
def release(tmp_path, signing_key):
    root = tmp_path / "client"
    root.mkdir()
    key = b"fixture-access-key-not-owner-key"
    assert len(key) == 32
    installer = b"owned test installer never executed"
    files = {
        "project.json": b'{"version":"0.5.0"}',
        "launch.py": b"# owned fixture launcher",
        "setup.ps1": b"# owned fixture installer",
        "pre_vnc/updater.py": b"# updater fixture",
        "web/assets/app.js": b"new code",
        releases.PUBLIC_KEY: signing_key.public_key().export_key(),
        "config/setup.lock.json": json.dumps(
            {"ultravnc": {"sha256": hashlib.sha256(installer).hexdigest()}}
        ).encode(),
        "vendor/installers/UltraVNC_1824_x64_Setup.exe": installer,
    }
    for name, data in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (root / "project.json").write_text('{"version":"0.4.0"}')
    (root / "web/assets/app.js").write_bytes(b"old code")
    (root / releases.ACCESS).write_text(
        json.dumps({"schema": 1, "key": base64.b64encode(key).decode()})
    )
    private = root / "config/private.txt"
    private.write_bytes(b"disposable-old-bridge-password")
    (root / "config/streaming.json").write_bytes(b'{"enabled":false,"custom":"keep bytes"}')
    pairing = root / "logs/runtime/pairing.bin"
    pairing.parent.mkdir(parents=True)
    pairing.write_bytes(b"owned-pairing-fixture")
    record_dependency_install(root)
    zip_data = archive_bytes(files)
    nonce = b"fixtureNonce"
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    cipher.update(releases.MAGIC)
    encrypted, tag = cipher.encrypt_and_digest(zip_data)
    payload = releases.MAGIC + nonce + tag + encrypted
    manifest = {
        "schema": 1,
        "product": "remote-desktop-windows",
        "version": "0.5.0",
        "encrypted_bytes": len(payload),
        "encrypted_sha256": hashlib.sha256(payload).hexdigest(),
        "zip_sha256": hashlib.sha256(zip_data).hexdigest(),
        "dependency_digest": "a" * 64,
    }
    envelope = {
        "manifest": manifest,
        "signature": base64.b64encode(
            pss.new(signing_key).sign(SHA256.new(releases.canonical(manifest)))
        ).decode(),
    }
    prefix = f"https://github.com/{releases.FEED}/releases/download/v0.5.0/"
    metadata = {
        "tag_name": "v0.5.0",
        "assets": [
            {"name": n, "browser_download_url": prefix + n}
            for n in ("update.json", "RemoteDesktop-Windows11.enc")
        ],
    }

    def get(url, limit):
        if url.endswith("/latest"):
            return json.dumps(metadata).encode()
        if url.endswith("/update.json"):
            return json.dumps(envelope).encode()
        if url.endswith(".enc"):
            return payload
        raise AssertionError("Unexpected update request")

    return root, files, get, envelope, payload, key


def test_accountless_release_update_preserves_preferences_and_pairing(release, monkeypatch):
    root, files, get, *_ = release
    preserved = {
        n: (root / n).read_bytes()
        for n in (
            releases.ACCESS,
            "config/private.txt",
            "config/streaming.json",
            "logs/runtime/pairing.bin",
        )
    }
    applied, stages, checked = [], [], []
    monkeypatch.setattr('pre_vnc.updater.repair_installation',
                        lambda where, *, active=False: checked.append((where, active)))
    assert "same URL" in releases.update_package(
        root, active=True, apply_live=lambda: applied.append(True), get=get,
        progress=lambda step, label, **details: stages.append((step, details.get("transfer"))),
    )
    assert applied == [True]
    size = len(get("fixture.enc", releases.MAX_ARCHIVE))
    assert stages == [(0, None), (1, (0, size)), (1, (size, size)),
                      (2, None), (2, None), (3, None)]
    assert (root / "web/assets/app.js").read_bytes() == files["web/assets/app.js"]
    assert all((root / n).read_bytes() == data for n, data in preserved.items())
    assert "Already" in releases.update_package(root, get=get)
    assert checked == [(root, True), (root, True), (root, False)]


def test_release_download_reports_chunks_and_keeps_size_limit(monkeypatch):
    from io import BytesIO

    package = b"x" * (512 * 1024 + 7)
    class Opener:
        def open(self, request, timeout):
            return BytesIO(package)
    monkeypatch.setattr(releases.urllib.request, "build_opener", lambda *args: Opener())
    received = []
    url = "https://github.com/example/example/releases/download/test/package.enc"
    assert releases.fetch(url, len(package), on_bytes=received.append) == package
    assert received == [256 * 1024, 512 * 1024, len(package)]
    with pytest.raises(RuntimeError, match="size limit"):
        releases.fetch(url, 10, on_bytes=received.append)
    assert received[-1] == 11  # Reads one byte past the limit, not the whole asset.


def test_bad_signature_or_wrong_key_installs_nothing(release):
    root, _, get, envelope, payload, _ = release
    bad = {**envelope, "signature": base64.b64encode(b"bad").decode()}
    with pytest.raises(RuntimeError, match="signature"):
        releases.verify_envelope(
            json.dumps(bad).encode(), (root / releases.PUBLIC_KEY).read_bytes()
        )
    manifest = envelope["manifest"]
    (root / releases.ACCESS).write_text(
        json.dumps({"schema": 1, "key": base64.b64encode(b"x" * 32).decode()})
    )
    with pytest.raises(RuntimeError, match="access key"):
        releases.decrypt(root, payload, manifest)
    assert (root / "web/assets/app.js").read_bytes() == b"old code"


@pytest.mark.parametrize(
    "name",
    [
        "../launch.py",
        "/launch.py",
        "web/../launch.py",
        "web/x:ads.js",
        "web/CON.js",
        "web/COM1.js",
        "web//x.js",
        "config/private.txt",
        releases.ACCESS,
        "logs/runtime/key.py",
        ".git/config",
        "config/publisher.private.json",
        "web/x. /a.js",
    ],
)
def test_unmanaged_and_windows_dangerous_paths_rejected(name):
    assert not releases.managed(name)


def test_archive_rejects_private_state_and_tamper(release):
    _, files, *_ = release
    with pytest.raises(RuntimeError, match="validation"):
        releases.inspect_archive(archive_bytes({**files, "config/private.txt": b"forbidden"}))
    data = bytearray(archive_bytes(files))
    data[-10] ^= 1
    with pytest.raises(RuntimeError, match="validation"):
        releases.inspect_archive(bytes(data))


def test_installed_dependencies_refresh_automatically_after_change(release, monkeypatch):
    root, _, get, *_ = release
    (root / "setup.ps1").write_bytes(b"old installer")
    before = (root / "web/assets/app.js").read_bytes()
    with pytest.raises(RuntimeError, match="Stop the bridge"):
        releases.update_package(root, active=True, get=get)
    assert (root / "web/assets/app.js").read_bytes() == before
    called = []
    monkeypatch.setattr('pre_vnc.updater.repair_installation',
                        lambda where: called.append(('health', where)))

    def install(where):
        assert install_state(where)["pending"]
        called.append(('dependencies', where))
        record_dependency_install(where)

    assert "Dependencies verified" in releases.update_package(
        root, get=get, install_components=install
    )
    assert called == [('dependencies', root), ('health', root)]
    assert not install_state(root)["pending"]


def test_failed_dependency_install_stays_pending_and_retries(release):
    root, _, get, *_ = release
    (root / "setup.ps1").write_bytes(b"old installer")

    def fail(where):
        raise OSError("owned injected installer failure")

    with pytest.raises(RuntimeError, match="incomplete"):
        releases.update_package(root, get=get, install_components=fail)
    assert install_state(root)["pending"]
    assert "Dependencies verified" in releases.update_package(
        root, get=get, install_components=record_dependency_install
    )


def test_transaction_rollback_on_write_failure(release, monkeypatch):
    root, files, *_ = release
    old = (root / "web/assets/app.js").read_bytes()
    original = releases.os.replace
    failed = []

    def replace(source, target):
        if str(target).endswith("app.js") and not failed:
            failed.append(True)
            raise OSError("owned simulated disk failure")
        return original(source, target)

    monkeypatch.setattr(releases.os, "replace", replace)
    with pytest.raises(OSError):
        releases.apply_files(root, files)
    assert (root / "web/assets/app.js").read_bytes() == old
    assert json.loads((root / "project.json").read_text())["version"] == "0.4.0"


def test_signed_program_files_inherit_from_destination(release, monkeypatch):
    root, files, *_ = release
    replace = releases.replace_file
    replaced = []

    def verify_parent(source, target):
        assert source.parent == target.parent
        replaced.append(target.relative_to(root).as_posix())
        replace(source, target)

    monkeypatch.setattr(releases, "replace_file", verify_parent)
    releases.apply_files(root, files)
    assert set(replaced) == set(files)


def test_process_death_is_recovered_before_importing_application(release):
    root, *_ = release
    script = """import os,sys
from pathlib import Path
from pre_vnc.release_updates import apply_files
root=Path(sys.argv[1])
real=os.replace
def interrupted(source,target):
 if str(target).endswith('app.js'):os._exit(81)
 return real(source,target)
os.replace=interrupted
apply_files(root,{'project.json':b'{"version":"9.0.0"}','web/assets/app.js':b'interrupted code'})
"""
    result = subprocess.run([sys.executable, "-c", script, str(root)], timeout=20)
    assert result.returncode == 81
    assert recover(root)
    assert (root / "web/assets/app.js").read_bytes() == b"old code"
    assert json.loads((root / "project.json").read_text())["version"] == "0.4.0"
    assert not recover(root)


def test_replacement_inventory_removes_only_obsolete_program_files(release):
    root, files, *_ = release
    retired = root / "web/assets/retired.js"
    retired.write_bytes(b"old program")
    (root / "package-manifest.json").write_text(
        json.dumps({"files": [{"path": "web/assets/retired.js"}, {"path": "config/private.txt"}]})
    )
    backup = releases.apply_files(root, files)
    assert (
        not retired.exists() and (backup / "web/assets/retired.js").read_bytes() == b"old program"
    )
    assert (root / "config/private.txt").read_bytes() == b"disposable-old-bridge-password"


def test_legacy_migration_copies_initial_update_access_and_keeps_local_state(release, tmp_path):
    from scripts.migrate_install import migrate

    root, files, *_ = release
    source = tmp_path / "original-zip"
    source.mkdir()
    supplied = {**files, releases.ACCESS: (root / releases.ACCESS).read_bytes()}
    data = archive_bytes(supplied)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for item in archive.infolist():
            target = source / item.filename.removeprefix("RemoteDesktop/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(item))
    old = (root / "config/private.txt").read_bytes()
    stale = root / "pre_vnc/left_from_old_zip.py"
    stale.write_bytes(b"stale launcher module")
    (root / "package-manifest.json").write_text("{damaged previous inventory")
    local_access = b'{"schema":1,"key":"' + base64.b64encode(b"d" * 32) + b'"}'
    (root / releases.ACCESS).write_bytes(local_access)
    preference_paths = ["config/private.txt", "config/streaming.json", "logs/runtime/pairing.bin"]
    preferences = {name: (root / name).read_bytes() for name in preference_paths}
    assert migrate(source, root)["migrated"]
    assert (root / "config/private.txt").read_bytes() == old
    assert (root / releases.ACCESS).read_bytes() == local_access
    assert all((root / name).read_bytes() == content for name, content in preferences.items())
    assert not stale.exists()
    assert list((root / "logs/runtime").glob("package-backup-*/pre_vnc/left_from_old_zip.py"))
    inventory = json.loads((root / "package-manifest.json").read_text())["files"]
    assert all((root / item["path"]).stat().st_size == item["bytes"] for item in inventory)
    assert releases.ACCESS not in {item["path"] for item in inventory}
    assert install_state(root)["pending"]

    # Someone dragged the latest ZIP into the old folder: the current manifest
    # is valid but is not an inventory of every obsolete file still present.
    stale.write_bytes(b"stale module from a second mixed extraction")
    assert migrate(root, root)["migrated"]
    assert not stale.exists()
    assert not migrate(root, root)["migrated"]
    assert (root / releases.ACCESS).read_bytes() == local_access
    (root / "project.json").write_text('{"version":"99.0.0"}')
    with pytest.raises(RuntimeError, match="older"):
        migrate(source, root)


def test_downgrade_and_untrusted_feed_urls_are_refused(release):
    root, _, get, *_ = release
    (root / "project.json").write_text('{"version":"99.0.0"}')
    with pytest.raises(RuntimeError, match="downgrade"):
        releases.latest(root, get=get)
    with pytest.raises(RuntimeError, match="address"):
        releases.fetch("http://example.invalid/update", 10)


def test_concurrent_package_updates_refused(release):
    root, *_ = release
    with releases.update_lock(root):
        with pytest.raises(RuntimeError, match="already running"):
            with releases.update_lock(root):
                pytest.fail("Acquired a second update lock")


def test_linked_runtime_rejected_before_staging(release, monkeypatch):
    root, files, *_ = release
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == root / "logs" or original(p))
    with pytest.raises(RuntimeError, match="Linked runtime"):
        releases.apply_files(root, files)


def test_legacy_obsolete_program_is_backed_up_and_removed(release):
    root, files, *_ = release
    retired = root / "pre_vnc/retired_legacy.py"
    retired.write_bytes(b"old module")
    backup = releases.apply_files(root, files)
    assert not retired.exists()
    assert (backup / "pre_vnc/retired_legacy.py").read_bytes() == b"old module"


def test_same_signing_key_with_crlf_is_not_a_key_rotation(release):
    root, _, get, *_ = release
    key = root / releases.PUBLIC_KEY
    key.write_bytes(key.read_bytes().replace(b"\n", b"\r\n"))
    assert "updated" in releases.update_package(root, get=get)


def test_owner_credentials_are_not_forwarded_to_asset_storage():
    import urllib.request
    from scripts.publish_release import NoCredentialRedirect

    original = urllib.request.Request(
        "https://api.github.com/repos/owned/test/releases/assets/1",
        headers={"Authorization": "Bearer disposable-test-only"},
    )
    redirect = NoCredentialRedirect().redirect_request(
        original,
        None,
        302,
        "redirect",
        {},
        "https://release-assets.githubusercontent.com/owned-test",
    )
    assert not redirect.has_header("Authorization")
    with pytest.raises(RuntimeError, match="Unexpected"):
        NoCredentialRedirect().redirect_request(
            original, None, 302, "redirect", {}, "https://example.invalid/owned-test"
        )


@pytest.fixture
def plain_release(release, signing_key, monkeypatch):
    """The same release, also offered as an unencrypted package pinned by the
    signed manifest, on a client that has no update key at all."""
    root, files, _, envelope, payload, _ = release
    zip_data = releases.decrypt(root, payload, envelope["manifest"])
    manifest = {**envelope["manifest"], "plain_asset": releases.PLAIN_ASSET, "plain_bytes": len(zip_data)}
    signed = {
        "manifest": manifest,
        "signature": base64.b64encode(
            pss.new(signing_key).sign(SHA256.new(releases.canonical(manifest)))
        ).decode(),
    }
    served = {"zip": zip_data}
    requested = []

    def get(url, limit, **_):
        requested.append(url)
        if url.endswith("/update.json"):
            return json.dumps(signed).encode()
        if url.endswith(releases.PLAIN_ASSET):
            return served["zip"]
        raise AssertionError("A keyless client must never ask for " + url)

    (root / releases.ACCESS).unlink()
    return root, files, get, served, requested


def test_plain_release_updates_a_client_that_has_no_update_key(plain_release):
    root, files, get, _, requested = plain_release
    kept = {n: (root / n).read_bytes() for n in ("config/private.txt", "config/streaming.json")}
    message = releases.update_package(root, get=get)
    assert message.startswith("Release updated to 0.5.0")
    assert (root / "web/assets/app.js").read_bytes() == files["web/assets/app.js"]
    assert all((root / n).read_bytes() == d for n, d in kept.items())
    assert any(u.endswith(releases.PLAIN_ASSET) for u in requested)
    assert "Already" in releases.update_package(root, get=get)


def test_plain_release_with_tampered_bytes_installs_nothing(plain_release):
    root, files, get, served, _ = plain_release
    served["zip"] = served["zip"] + b"x"
    before = (root / "web/assets/app.js").read_bytes()
    with pytest.raises(RuntimeError, match="digest mismatch"):
        releases.update_package(root, get=get)
    assert (root / "web/assets/app.js").read_bytes() == before


def test_git_clone_uses_release_when_git_is_missing_and_keeps_repo_files(plain_release, monkeypatch):
    from pre_vnc import updater

    root, files, get, *_ = plain_release
    (root / ".git").mkdir()
    (root / "scripts").mkdir(exist_ok=True)
    (root / "scripts/dev_only.py").write_text("# a repository-only helper")
    monkeypatch.setattr(updater, "git_binary", lambda: (_ for _ in ()).throw(updater.GitUnavailable("x")))
    monkeypatch.setattr(releases, "fetch", lambda url, limit, on_bytes=None: get(url, limit))
    assert updater.update(root).startswith("Release updated to 0.5.0")
    assert (root / "web/assets/app.js").read_bytes() == files["web/assets/app.js"]
    assert (root / "scripts/dev_only.py").is_file()
    assert not (root / "package-manifest.json").exists()


def test_feed_override_is_only_honoured_when_set(monkeypatch):
    monkeypatch.delenv(releases.FEED_OVERRIDE_ENV, raising=False)
    with pytest.raises(RuntimeError, match="address"):
        releases.fetch("http://127.0.0.1:9/update.json", 10)
    monkeypatch.setenv(releases.FEED_OVERRIDE_ENV, "http://127.0.0.1:9/feed/")
    assert releases.feed_url("update.json") == "http://127.0.0.1:9/feed/update.json"
    assert releases.feed_url("x.zip", "v1.2.3") == "http://127.0.0.1:9/feed/x.zip"
    with pytest.raises(RuntimeError, match="Could not reach"):
        releases.fetch("http://127.0.0.1:9/feed/update.json", 10)
    with pytest.raises(RuntimeError, match="address"):
        releases.fetch("http://127.0.0.1:9/other/update.json", 10)


def test_restart_required_is_a_distinct_error_when_launcher_changes(release):
    from pre_vnc.updater import RestartRequired

    root, files, get, *_ = release
    (root / "launch.py").write_text("# old launcher")
    with pytest.raises(RestartRequired, match="Stop the bridge"):
        releases.update_package(root, active=True, get=get)
    assert (root / "launch.py").read_text() == "# old launcher"


def test_downloaded_release_installs_over_any_folder_and_keeps_local_state(plain_release, tmp_path, monkeypatch):
    root, files, get, *_ = plain_release
    package = tmp_path / "pkg.zip"
    envelope = tmp_path / "update.json"
    package.write_bytes(get("x/" + releases.PLAIN_ASSET, 1 << 30))
    envelope.write_bytes(get("x/update.json", 1 << 20))
    kept = {n: (root / n).read_bytes() for n in ("config/private.txt", "config/streaming.json")}
    assert releases.apply_downloaded(root, package, envelope) == "0.5.0"
    assert (root / "web/assets/app.js").read_bytes() == files["web/assets/app.js"]
    assert all((root / n).read_bytes() == d for n, d in kept.items())
    # Tampered package, or a signature from some other key, installs nothing.
    package.write_bytes(package.read_bytes() + b"x")
    with pytest.raises(RuntimeError, match="digest mismatch"):
        releases.apply_downloaded(root, package, envelope)
    other = tmp_path / "other.pem"
    other.write_bytes(RSA.generate(2048).public_key().export_key())
    with pytest.raises(RuntimeError, match="signature"):
        releases.apply_downloaded(root, package, envelope, other)
    # A brand-new empty folder works too (first install).
    package.write_bytes(get("x/" + releases.PLAIN_ASSET, 1 << 30))
    fresh = tmp_path / "fresh"
    assert releases.apply_downloaded(fresh, package, envelope, root / releases.PUBLIC_KEY) == "0.5.0"
    assert (fresh / "launch.py").is_file()
