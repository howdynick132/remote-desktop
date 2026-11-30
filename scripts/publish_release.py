"""Owner publisher: private original installer, public encrypted updates only."""

from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pre_vnc.release_updates import FEED, MAGIC, PUBLIC_KEY, verify_envelope  # noqa: E402


class NoCredentialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or target.hostname not in {
            "api.github.com",
            "uploads.github.com",
            "release-assets.githubusercontent.com",
            "objects.githubusercontent.com",
        }:
            raise RuntimeError("Unexpected GitHub redirect; stopped.")
        result = super().redirect_request(req, fp, code, msg, headers, newurl)
        if result is not None and target.hostname not in {"api.github.com", "uploads.github.com"}:
            result.remove_header("Authorization")
        return result


def github_client():
    credential = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        timeout=20,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
    )
    values = dict(line.split("=", 1) for line in credential.stdout.splitlines() if "=" in line)
    if credential.returncode or not values.get("password"):
        raise RuntimeError("Owner GitHub authentication unavailable.")
    opener = urllib.request.build_opener(NoCredentialRedirect())

    def request(path, body=None, *, method=None, binary=None, download=False):
        url = path if path.startswith("https://") else "https://api.github.com" + path
        parsed = urllib.parse.urlsplit(url)
        if (
            parsed.hostname not in {"api.github.com", "uploads.github.com"}
            or parsed.scheme != "https"
        ):
            raise RuntimeError("Unexpected authenticated API address.")
        data = (
            binary
            if binary is not None
            else json.dumps(body).encode()
            if body is not None
            else None
        )
        headers = {
            "Authorization": "Bearer " + values["password"],
            "User-Agent": "RemoteDesktop-owner-release",
            "Accept": "application/octet-stream" if download else "application/vnd.github+json",
            "Content-Type": "application/octet-stream"
            if binary is not None
            else "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        with opener.open(req, timeout=60) as response:
            return response.read() if download else json.load(response)

    return request


def publish(directory, *, create_feed=False):
    report = json.loads((directory / "release-report.json").read_text())
    version = report["version"]
    tag = "v" + version
    envelope = (directory / "update.json").read_bytes()
    manifest = verify_envelope(envelope, (ROOT / PUBLIC_KEY).read_bytes())
    payload = (directory / "RemoteDesktop-Windows11.enc").read_bytes()
    if (
        manifest["version"] != version
        or not payload.startswith(MAGIC)
        or hashlib.sha256(payload).hexdigest() != manifest["encrypted_sha256"]
    ):
        raise RuntimeError("Prepared release files do not match the signed manifest.")
    installer = directory / "RemoteDesktop-Windows11.zip"
    if hashlib.sha256(installer.read_bytes()).hexdigest().upper() != report["installer_sha256"]:
        raise RuntimeError("Initial installer differs from verified preparation.")
    if subprocess.check_output(
        ["git", "-C", str(ROOT), "status", "--porcelain"], text=True
    ).strip():
        raise RuntimeError("Commit verified source before publishing a release.")
    commit = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    api = github_client()
    if api("/user")["login"] != "howdynick132":
        raise RuntimeError("Unexpected publishing account.")
    source = "howdynick132/remote-desktop"
    if not api("/repos/" + source)["private"]:
        raise RuntimeError("Source repository must remain private.")
    try:
        feed = api("/repos/" + FEED)
    except urllib.error.HTTPError as error:
        if error.code != 404 or not create_feed:
            raise
        feed = api(
            "/user/repos",
            {
                "name": FEED.split("/")[1],
                "private": False,
                "auto_init": True,
                "description": "Encrypted Windows Remote Desktop update artifacts; no source or access keys.",
            },
        )
    if feed["private"]:
        raise RuntimeError(
            "Feed must be public encrypted artifacts only; visibility was not changed."
        )
    notes = (
        f"Windows Remote Desktop {version}\n\n"
        "- Clean install/repair of legacy or mixed-version folders. Retires stale app files, rebuilds private dependencies and keeps local settings and rollback copies.\n"
        "- The CLI stays idle until Start. Quick Tunnel startup waits for registration, retries once on early failure, and explains a premature exit instead of showing exit 0 as success.\n"
        "- Keyframe-safe WebSocket backlog recovery with bounded video/audio queues and end-to-end browser probes.\n"
        "- Flush translated H264/HEVC decoders correctly, bound async setup/decode admission and rate-limit recovery requests.\n"
        "- Preserve 1080p, 60 FPS target, configured bitrate and audio quality; no silent quality reduction.\n"
        "- Bounded decoded-video output, retired-frame cleanup and validated timestamp diagnostics.\n"
        "- Reliable click placement, precise relative movement and bounded pointer congestion recovery.\n"
        "- Conservative game-cursor capture, stats lifecycle fixes and recent-window latency diagnostics.\n"
        "- Fix oversized Fortnite/game startup windows being cropped on the 1080p desktop.\n"
        "- Keep the host prepared across viewer reconnects; Xbox/PlayStation controller forwarding included.\n"
        "- Performance, audio recovery and reliable local/host cursor controls included.\n"
        "- Account-free signed/encrypted updates for original-ZIP installations.\n"
        "- Automatic dependency maintenance, interrupted-update recovery and legacy preference preservation.\n"
        "- 2:45 PM PC-local cutoff unchanged. No Mac code or temporary landscape rescue.\n\n"
        "Windows 11 x64, admin approval, Internet and supported capture/GPU drivers required. "
        "Use the prepared installer, not GitHub Source code ZIP. Keep the original installer private. "
        "Possession of its update key grants future update access; this is not identity-based licensing."
    )
    urls = {}
    for repo, assets in (
        (FEED, ["RemoteDesktop-Windows11.enc", "update.json"]),
        (
            source,
            [
                "RemoteDesktop-Windows11.zip",
                "RemoteDesktop-Windows11.audit.json",
                "release-report.json",
            ],
        ),
    ):
        try:
            release = api(f"/repos/{repo}/releases/tags/{tag}")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            release = api(
                f"/repos/{repo}/releases",
                {
                    "tag_name": tag,
                    "target_commitish": commit if repo == source else feed["default_branch"],
                    "name": "Remote Desktop " + version,
                    "body": notes,
                    "draft": True,
                    "prerelease": False,
                },
            )
        # Never attach an installer, key, source ZIP or publisher data publicly.
        if repo == FEED and set(assets) != {"RemoteDesktop-Windows11.enc", "update.json"}:
            raise RuntimeError("Invalid public asset allowlist.")
        existing = {
            item["name"]: item for item in api(f"/repos/{repo}/releases/{release['id']}/assets")
        }
        if repo == FEED and not set(existing) <= set(assets):
            raise RuntimeError("Unexpected public-feed asset; refusing publication.")
        for name in assets:
            if name in existing:
                uploaded = existing[name]
            else:
                if not release["draft"]:
                    raise RuntimeError("Stable release is incomplete; not modifying it.")
                url = release["upload_url"].split("{", 1)[0] + "?name=" + urllib.parse.quote(name)
                uploaded = api(url, binary=(directory / name).read_bytes())
            if uploaded["size"] != (directory / name).stat().st_size:
                raise RuntimeError("Upload size mismatch.")
            expected = hashlib.sha256((directory / name).read_bytes()).hexdigest()
            if uploaded.get("digest") and uploaded["digest"] != "sha256:" + expected:
                raise RuntimeError("GitHub asset digest mismatch.")
            if hashlib.sha256(api(uploaded["url"], download=True)).hexdigest() != expected:
                raise RuntimeError("Uploaded asset download verification failed.")
        stable = (
            api(
                f"/repos/{repo}/releases/{release['id']}",
                {"draft": False, "make_latest": "true"},
                method="PATCH",
            )
            if release["draft"]
            else release
        )
        urls["updates" if repo == FEED else "private_installer"] = stable["html_url"]
    return {
        "published": version,
        "source_private": True,
        "public_assets_encrypted_only": True,
        "urls": urls,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT / "dist/release")
    parser.add_argument(
        "--create-feed",
        action="store_true",
        help="explicitly permit creating the public encrypted-artifact repository",
    )
    args = parser.parse_args()
    try:
        print(json.dumps(publish(args.directory, create_feed=args.create_feed), indent=2))
    except urllib.error.HTTPError as exc:
        raise SystemExit(
            "GitHub API HTTP " + str(exc.code) + "; credentials were not printed."
        ) from None
