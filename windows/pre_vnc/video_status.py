"""Shareable video diagnostics. Raw logs and configuration values stay local."""

from datetime import datetime, timedelta
import json
import logging
import os
import re
import subprocess


LOG = logging.getLogger(__name__)
ASSETS = {
    "noVNC": ("vendor/noVNC/core/rfb.js",),
    "Sunshine": ("vendor/sunshine/Sunshine/sunshine.exe",),
    "Moonlight Web": ("vendor/moonlight-web/package/web-server.exe",
                      "vendor/moonlight-web/package/streamer.exe"),
    "Display helper": ("vendor/display-helper/DisplayBridge.exe", "vendor/display-helper/DisplayGuardV4.exe"),
}
ISSUES = {
    "stream_config": "Fast desktop settings are invalid",
    "stream_off": "Fast desktop is disabled in streaming settings",
    "stream_unconfigured": "Fast desktop has not been set up on this installation",
    "stream_runtime": "Video engine setup is incomplete",
    "stream_secrets": "Video engine setup is incomplete: console credentials are missing or invalid",
    "stream_prepare": "The capture agent could not prepare video",
    "sunshine_missing": "Video engine not installed: Sunshine is missing",
    "moonlight_missing": "Video engine not installed: Moonlight Web or its streamer is missing",
    "display_helper": "Capture setup is incomplete: display helper or guard is missing",
    "agent_unavailable": "Capture agent not running or unreachable",
    "agent_task_missing": "Capture agent not running: its scheduled task is missing",
    "agent_task_disabled": "Capture agent not running: its scheduled task is disabled",
    "agent_task_other": "Capture agent task belongs to a different Windows user or installation",
    "agent_auth": "Capture agent rejected this installation's credentials",
    "agent_session": "Capture agent is running outside the active Windows console session",
    "desktop_locked": "Windows is locked or the interactive desktop is unavailable",
    "display_inactive": "Capture failed: Windows has no active display",
    "display_mode": "Capture failed: Windows could not prepare or verify the display mode",
    "display_probe": "Capture agent could not inspect the Windows display or session",
    "encoder": "Encoder failed: Sunshine found no usable encoder",
    "capture_or_encoder": "Sunshine could not find a working display or encoder",
    "capture": "Capture failed: Sunshine could not capture the Windows display",
    "sunshine_start": "Sunshine failed to start or answer its local readiness check",
    "moonlight_start": "Moonlight Web failed to start or answer its local readiness check",
    "pairing": "Sunshine and Moonlight Web could not pair or find the Desktop app",
    "native_timeout": "Video engine startup timed out",
    "native_exit": "Native video engine exited",
    "fast_no_frame": "Fast desktop timed out waiting for its first video frame",
    "fast_stalled": "Fast desktop video stopped delivering frames",
    "fast_black": "Fast desktop is receiving only black frames",
    "fast_assets": "Fast desktop browser assets failed to load",
    "fast_signal": "Fast desktop signaling failed or disconnected",
    "fast_decode": "Fast desktop video transport or browser decoding failed",
    "vnc_assets": "VNC viewer failed to load: noVNC is missing or could not be loaded",
    "vnc_auth": "VNC authentication failed: UltraVNC rejected the configured password",
    "vnc_unavailable": "VNC capture unavailable: UltraVNC did not accept a connection",
    "vnc_timeout": "VNC capture timed out during connection setup",
    "vnc_protocol": "VNC connection failed during the RFB handshake or relay",
    "vnc_cursor_mode": "VNC did not confirm that it can exclude the host cursor",
    "fast_cursor_mode": "Fast desktop did not confirm that it can exclude the host cursor",
    "vnc_ended": "UltraVNC disconnected; reconnecting to the Windows desktop",
    "vnc_busy": "Another browser session is using the VNC desktop",
    "vnc_no_frame": "VNC connected but produced no visible desktop image. Check that the Windows display is awake",
    "vnc_socket": "VNC browser connection failed; retrying",
    "vnc_unchanged": "VNC image did not change within five seconds of browser input",
}
BROWSER_ISSUES = {
    "fast_no_frame", "fast_stalled", "fast_black", "fast_assets", "fast_signal", "fast_decode",
    "vnc_assets", "vnc_no_frame", "vnc_socket", "vnc_unchanged",
}


class VideoError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(ISSUES[code])


def record_issue(code):
    if code in ISSUES:
        LOG.warning("Video issue: %s", code)


def asset_present(root, name):
    return all((root / file).is_file() for file in ASSETS[name])


def streaming_settings(root):
    try:
        config = json.loads((root / "config/streaming.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}, "stream_unconfigured"
    except (OSError, ValueError):
        return {}, "stream_config"
    if not isinstance(config, dict) or type(config.get("enabled")) is not bool:
        return {}, "stream_config"
    if not config["enabled"]:
        return config, "stream_off"
    return config, None


def engine_install_issue(root):
    for name, code in (("Sunshine", "sunshine_missing"), ("Moonlight Web", "moonlight_missing"),
                       ("Display helper", "display_helper")):
        if not asset_present(root, name):
            return code
    for file in ("sunshine.conf", "moonlight-config.json", "moonlight-data.json", "sunshine-apps.json"):
        if not (root / "logs/runtime" / file).is_file():
            return "stream_runtime"
    return None


def installation_issue(root):
    _, issue = streaming_settings(root)
    if issue:
        return issue
    return engine_install_issue(root) or (
        None if (root / "logs/runtime/engine-secrets.json").is_file() else "stream_secrets"
    )


def log_tail(path, size=32768, start=0):
    try:
        with path.open("rb") as stream:
            length = os.fstat(stream.fileno()).st_size
            stream.seek(max(0 if length < start else start, length - size))
            return stream.read(size).decode("utf-8", errors="replace")
    except OSError:
        return ""


# Emit only fixed descriptions of recognizable errors. Even content from a
# malformed config file or a third-party process cannot appear in the report.
NATIVE_ERRORS = (
    (r"no display devices are active|no active (?:display|output)", "display_inactive"),
    (r"unable to find display or encoder", "capture_or_encoder"),
    (r"fatal[^\n]*failed to (?:initialize|create|start) (?:an? |the )?(?:video )?encoder", "encoder"),
    (r"failed to (?:capture|duplicate (?:the )?output)|DXGI_ERROR_(?:ACCESS_LOST|NOT_CURRENTLY_AVAILABLE)", "capture"),
)


def native_issue(log):
    for pattern, code in NATIVE_ERRORS:
        if re.search(pattern, log, re.IGNORECASE | re.MULTILINE):
            return code
    return None


def recent_issues(root, limit=5, *, since=None):
    cutoff = None
    if since is not None:
        try:
            cutoff = max(datetime.fromisoformat(since), datetime.now() - timedelta(minutes=5))
        except ValueError:
            pass
    entries = []
    for name in ("gateway-update.log", "console-agent.log", "launch.log", "sunshine.log",
                 "sunshine-process.log", "moonlight-process.log", "moonlight.log"):
        path = root / "logs" / name
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        for line in reversed(log_tail(path).splitlines()):
            marker = re.search(r"\bVideo issue: ([a-z_]+)$", line)
            code = marker[1] if marker else native_issue(line)
            if code in ISSUES:
                try:
                    timestamp = datetime.fromisoformat(line[:23].replace(',', '.'))
                except ValueError:
                    if cutoff is not None:
                        continue
                    timestamp = datetime.fromtimestamp(modified)
                if cutoff is None or timestamp >= cutoff:
                    entries.append((timestamp, code))
    return list(dict.fromkeys(ISSUES[code] for _, code in sorted(entries, key=lambda row: row[0], reverse=True)))[:limit]


_TASK_STATE = r"""
$ErrorActionPreference = 'Stop'
$taskState = 'Unavailable'
try {
    . (Join-Path $env:REMOTE_DIAG_ROOT 'scripts\remote_paths.ps1')
    $taskState = Get-ConsoleTaskState $env:REMOTE_DIAG_ROOT
} catch {}
"""
_WINDOWS_STATE = _TASK_STATE + r"""
$serviceState = 'Unavailable'
try { $serviceState = [string](Get-Service -Name uvnc_service).Status }
catch { if ($_.CategoryInfo.Category -eq 'ObjectNotFound') { $serviceState = 'Missing' } }
$gpu = @()
try {
    $gpu = @(Get-CimInstance Win32_VideoController -OperationTimeoutSec 4 | ForEach-Object {
        if ($_.PNPDeviceID -match 'VEN_([0-9A-F]{4})&DEV_([0-9A-F]{4})') {
            $Matches[1].ToUpperInvariant() + ':' + $Matches[2].ToUpperInvariant()
        }
    })
} catch {}
@{task=$taskState; service=$serviceState; gpu=$gpu} | ConvertTo-Json -Compress
"""


def windows_state(root, script=_WINDOWS_STATE):
    if os.name != "nt":
        return {}
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            env={**os.environ, "REMOTE_DIAG_ROOT": str(root)}, capture_output=True, text=True,
            timeout=12, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        value = json.loads(result.stdout)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def console_task_state(root):
    return windows_state(root, _TASK_STATE + "@{task=$taskState} | ConvertTo-Json -Compress").get("task")


def diagnose(root):
    try:
        version = json.loads((root / "project.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError, TypeError):
        version = None
    _, issue = streaming_settings(root)
    system = windows_state(root)
    vendors = {"10DE": "NVIDIA", "1002": "AMD", "8086": "Intel", "1414": "Microsoft"}
    gpu = [f"{vendors.get(device[:4], 'PCI')} {device}" for device in (system.get("gpu") or [])
           if isinstance(device, str) and re.fullmatch(r"[0-9A-F]{4}:[0-9A-F]{4}", device)]
    task = system.get("task")
    service = system.get("service")
    lines = [
        "Remote Desktop " + (version if isinstance(version, str) and re.fullmatch(r"\d+\.\d+\.\d+", version) else "unknown"),
        "GPU: " + (", ".join(dict.fromkeys(gpu)) or "unavailable"),
        "Fast desktop: " + (ISSUES[issue] if issue else "enabled"),
        "Components: " + ", ".join(f"{name} {'present' if asset_present(root, name) else 'missing'}" for name in ASSETS),
        "Engine setup files: " + ", ".join(
            f"{label} {'present' if (root / 'logs/runtime' / file).is_file() else 'missing'}"
            for label, file in (("credentials", "engine-secrets.json"), ("Moonlight data", "moonlight-data.json"),
                                ("Sunshine state", "sunshine-state.json"))),
        "Console agent task: " + (task if task in ("Running", "Ready", "Queued", "Disabled", "Missing",
                                                 "Needs repair", "Different installation or user") else "unavailable"),
        "UltraVNC service: " + (service if service in ("Running", "Stopped", "Paused", "StartPending",
                                                      "StopPending", "Missing") else "unavailable"),
        "Recent video errors (recognized):",
    ]
    lines.extend("  " + error for error in recent_issues(root) or ["none recorded"])
    return "\n".join(lines)
