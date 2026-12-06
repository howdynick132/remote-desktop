import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import publish_release as publisher


@pytest.mark.parametrize("unexpected_feed_asset", [False, True])
def test_public_source_never_receives_keyed_installer(tmp_path, monkeypatch, unexpected_feed_asset):
    installer = b"owned-fixture-original-installer-with-access-key"
    encrypted = publisher.MAGIC + b"owned-encrypted-release-fixture"
    envelope = b"owned-signed-metadata-fixture"
    plain = b"owned-plain-update-package-fixture"
    (tmp_path / "RemoteDesktop-update.zip").write_bytes(plain)
    (tmp_path / "RemoteDesktop-Windows11.zip").write_bytes(installer)
    (tmp_path / "RemoteDesktop-Windows11.enc").write_bytes(encrypted)
    (tmp_path / "update.json").write_bytes(envelope)
    (tmp_path / "release-report.json").write_text(json.dumps({
        "version": "0.5.5",
        "installer_sha256": hashlib.sha256(installer).hexdigest().upper(),
    }))
    public_key = tmp_path / publisher.PUBLIC_KEY
    public_key.parent.mkdir(parents=True)
    public_key.write_bytes(b"public-key-fixture")
    monkeypatch.setattr(publisher, "ROOT", tmp_path)
    monkeypatch.setattr(publisher, "verify_envelope", lambda *_: {
        "version": "0.5.5",
        "encrypted_sha256": hashlib.sha256(encrypted).hexdigest(),
        "zip_sha256": hashlib.sha256(plain).hexdigest(),
        "plain_asset": "RemoteDesktop-update.zip",
    })
    monkeypatch.setattr(publisher, "inspect_archive", lambda data: {"project.json": b"{}"})
    monkeypatch.setattr(publisher.subprocess, "check_output",
                        lambda args, **_: "abc123" if args[-1] == "HEAD" else "")
    feed = f"/repos/{publisher.FEED}"
    uploads = {}
    published = []

    def api(path, body=None, *, method=None, binary=None, download=False):
        if path == "/user":
            return {"login": "howdynick132"}
        if path == "/repos/howdynick132/remote-desktop":
            assert method is None and body is None and binary is None
            return {"private": False}
        if path == feed:
            return {"private": False, "default_branch": "main"}
        if path == f"{feed}/releases/tags/v0.5.5":
            return {"id": 3, "draft": True, "upload_url": "https://uploads.github.com/fixture{?name}"}
        if path == f"{feed}/releases/3/assets":
            return [{"name": "RemoteDesktop-Windows11.zip"}] if unexpected_feed_asset else []
        if path.startswith("https://uploads.github.com/fixture?"):
            name = parse_qs(urlsplit(path).query)["name"][0]
            uploads[name] = binary
            return {"size": len(binary), "url": f"{feed}/fixtures/{name}"}
        if download and path.startswith(f"{feed}/fixtures/"):
            return uploads[path.rsplit("/", 1)[1]]
        if path == f"{feed}/releases/3":
            assert method == "PATCH" and body == {"draft": False, "make_latest": "true"}
            published.append(path)
            return {"html_url": "https://github.com/owned-fixture/release"}
        pytest.fail("Unexpected write or destination in release publisher")

    monkeypatch.setattr(publisher, "github_client", lambda: api)
    if unexpected_feed_asset:
        with pytest.raises(RuntimeError, match="Unexpected public-feed asset"):
            publisher.publish(tmp_path)
        assert not uploads and not published
    else:
        result = publisher.publish(tmp_path)
        assert result["published"] == "0.5.5" and not result["source_private"]
        assert uploads == {"RemoteDesktop-Windows11.enc": encrypted,
                           "RemoteDesktop-update.zip": plain, "update.json": envelope}
        assert "RemoteDesktop-Windows11.zip" not in uploads
        assert len(published) == 1
