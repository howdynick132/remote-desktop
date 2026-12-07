"""Prepare private local runtime config; no services, displays or tunnel starts."""

from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pre_vnc.display import atomic_json  # noqa: E402


def prepare(*, preserve_local_state=False) -> None:
    streaming_path = ROOT / "config" / "streaming.json"
    existing = json.loads(streaming_path.read_text(encoding="utf-8-sig")) if streaming_path.exists() else {}
    if not isinstance(existing, dict):
        raise ValueError('Existing streaming preferences must be a JSON object; they were not replaced.')
    runtime = ROOT / "logs" / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    secret_path = runtime / "engine-secrets.json"
    if not secret_path.exists():
        atomic_json(
            secret_path,
            {
                "agent_token": secrets.token_urlsafe(48),
                "sunshine_user": "bridge-local",
                "sunshine_password": secrets.token_urlsafe(36),
            },
        )
    permissions = {
        "allow_add_hosts": False,
        "maximum_bitrate_kbps": 30000,
        "allow_codec_h264": True,
        "allow_codec_h265": False,
        "allow_codec_av1": False,
        "allow_hdr": False,
        "allow_transport_webrtc": True,
        "allow_transport_websockets": True,
    }
    settings = {
        "fps": 60,
        "bitrate": 20000,
        "videoSize": "1080p",
        "videoCodec": "h264",
        "videoFrameQueueSize": 1,
        "audioSampleQueueSize": 4,
        "dataTransport": "auto",
        "hdr": False,
        "playAudioLocal": False,
        "canvasVsync": False,
    }
    storage = runtime / "moonlight-data.json"
    if not storage.exists():
        # No first-login bootstrap or passwords on the public proxy. Only the
        # gateway injects the preprovisioned unprivileged user's identity.
        atomic_json(
            storage,
            {
                "version": "3",
                "users": {
                    "0": {
                        "name": "bridge",
                        "role_id": 1,
                        "password": None,
                        "client_unique_id": secrets.token_hex(8),
                    },
                    "1": {
                        "name": "bridge-admin",
                        "role_id": 0,
                        "password": None,
                        "client_unique_id": secrets.token_hex(8),
                    },
                },
                "hosts": {},
                "roles": {
                    "0": {
                        "name": "Local provisioning",
                        "ty": "Admin",
                        "default_settings": settings,
                        "permissions": {**permissions, "allow_add_hosts": True},
                    },
                    "1": {
                        "name": "Single desktop viewer",
                        "ty": "User",
                        "default_settings": settings,
                        "permissions": permissions,
                    },
                },
            },
        )
    config = {
        "data_storage": {
            "type": "json",
            "path": str(storage),
            "session_expiration_check_interval": {"secs": 60, "nanos": 0},
        },
        "web_server": {
            "bind_address": "127.0.0.1:6083",
            "url_path_prefix": "/stream",
            "certificate": None,
            "session_cookie_secure": True,
            "session_cookie_expiration": {"secs": 7200, "nanos": 0},
            "first_login_create_admin": False,
            "first_login_assign_global_hosts": False,
            "default_user_id": None,
            "default_role_id": None,
            "forwarded_header": {
                "username_header": "X-PreVNC-User",
                "auto_create_missing_user": False,
            },
        },
        "webrtc": {"port_range": {"min": 40000, "max": 40010}, "include_loopback_candidates": True},
        "streamer_path": str(ROOT / "vendor" / "moonlight-web" / "package" / "streamer.exe"),
        "log": {"level_filter": "Warn", "file_path": str(ROOT / "logs" / "moonlight.log")},
    }
    turn_path = ROOT / "config" / "turn.private.json"
    if turn_path.exists():
        config["webrtc"]["ice_servers"] = json.loads(turn_path.read_text(encoding="utf-8"))
    moonlight_config = runtime / "moonlight-config.json"
    if preserve_local_state and moonlight_config.is_file():
        previous = json.loads(moonlight_config.read_text(encoding="utf-8-sig"))
        # Keep prior network preferences, but do not inherit a public bind,
        # obsolete streamer path, storage path or public registration settings.
        prior_webrtc = previous.get("webrtc", {})
        config = {
            **previous, **config, "webrtc": {**prior_webrtc, **config["webrtc"]}
        }
        for name in ("port_range", "include_loopback_candidates"):
            if name in prior_webrtc:
                config["webrtc"][name] = prior_webrtc[name]
    atomic_json(moonlight_config, config)
    apps = runtime / "sunshine-apps.json"
    if not (preserve_local_state and apps.is_file()):
        atomic_json(apps, {"env": {}, "apps": [{"name": "Desktop", "image-path": "desktop.png"}]})
    values = {
        "sunshine_name": "PreVNC Gaming",
        "bind_address": "127.0.0.1",
        "upnp": "disabled",
        "origin_web_ui_allowed": "pc",
        "system_tray": "disabled",
        "controller": "enabled",
        "gamepad_driver": "vigembus",
        "gamepad": "x360",
        "install_steam_audio_drivers": "disabled",
        "dd_configuration_option": "disabled",
        # Leave adapter_name and encoder unset so Sunshine detects this PC's
        # GPU/encoder instead of requiring the development PC's NVIDIA card.
        "capture": "ddx",
        "nvenc_preset": "1",
        "nvenc_twopass": "quarter_res",
        "nvenc_latency_over_power": "enabled",
        "nvenc_opengl_vulkan_on_dxgi": "disabled",
        "min_log_level": "warning",
        "file_apps": str(apps),
        "file_state": str(runtime / "sunshine-state.json"),
        "credentials_file": str(runtime / "sunshine-state.json"),
        "pkey": str(runtime / "sunshine-key.pem"),
        "cert": str(runtime / "sunshine-cert.pem"),
        "log_path": str(ROOT / "logs" / "sunshine.log"),
        "global_prep_cmd": "[]",
    }
    sunshine_config = runtime / "sunshine.conf"
    if preserve_local_state and sunshine_config.is_file():
        owned = {
            "bind_address", "upnp", "origin_web_ui_allowed", "file_apps",
            "file_state", "credentials_file", "pkey", "cert", "log_path",
            "dd_configuration_option", "controller", "gamepad_driver", "gamepad",
        }
        for line in sunshine_config.read_text(encoding="utf-8-sig").splitlines():
            key, separator, value = line.partition("=")
            key = key.strip()
            if separator and key and key[0].isalnum() and key not in owned:
                values[key] = value.strip()
    sunshine_config.write_text(
        "\n".join(f"{key} = {value}" for key, value in values.items()) + "\n", encoding="utf-8"
    )
    if not (preserve_local_state and streaming_path.is_file()):
        atomic_json(streaming_path, {
            "enabled": True,
            "keep_fast_desktop_ready": True,
            "width": 1920,
            "height": 1080,
            "fps": 60,
            "bitrate_kbps": 20000,
            "preserve_refresh_rate": True,
            "agent_port": int(os.environ.get("PREVNC_AGENT_PORT", "6082")),
            "backend": "http://127.0.0.1:6083",
            "identity": "bridge",
            # Fill new defaults without resetting any older/custom preference.
            **existing,
        })
    print("Prepared local streaming config. No display or service changes.")


if __name__ == "__main__":
    prepare(preserve_local_state="--preserve-local-state" in sys.argv[1:])
