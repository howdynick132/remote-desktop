"""Console agent's native engine lifecycle and one-time localhost pairing."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import secrets as random_secrets
import os
import tempfile
from pathlib import Path

import aiohttp

from .processes import OwnedJob
from .video_status import VideoError, engine_install_issue, log_tail, native_issue


def configure_sunshine(path: Path) -> None:
    """Set the browser viewer's codec and controller policy on the local engine.

    Live-update startup must not require rerunning all provisioning (which can
    rewrite unrelated stream preferences). Pairing files are never touched.
    """
    values = {
        'controller': 'enabled', 'gamepad_driver': 'vigembus', 'gamepad': 'x360',
        # Mode 1 disables both advertisement and probing of these optional codecs.
        'hevc_mode': '1', 'av1_mode': '1',
    }
    source = path.read_bytes().decode('utf-8')
    newline = '\r\n' if '\r\n' in source else '\n'
    lines = [line for line in source.splitlines(keepends=True)
             if line.split('=', 1)[0].strip() not in values]
    text = ''.join(lines)
    if text and not text.endswith(('\r', '\n')):
        text += newline
    text += ''.join(f'{key} = {value}{newline}' for key, value in values.items())
    if text == source:
        return
    fd, temporary = tempfile.mkstemp(prefix='sunshine-config-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(text.encode('utf-8'))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Engines:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.runtime = root / "logs" / "runtime"
        self.sunshine = root / "vendor" / "sunshine" / "Sunshine" / "sunshine.exe"
        self.hidden_sunshine = self.sunshine.with_name("sunshine-cursor-excluded.exe")
        self.hidden_digest = None
        try:
            pin = json.loads((root / "vendor" / "streaming.lock.json").read_text())["sunshine"]
            digest = pin.get("cursor_excluded_sha256")
            if isinstance(digest, str) and len(bytes.fromhex(digest)) == 32:
                self.hidden_digest = digest.lower()
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.web_root = root / "vendor" / "moonlight-web" / "package"
        self.processes: list[subprocess.Popen] = []
        self.logs = []
        self.job: OwnedJob | None = None
        self.host_id: int | None = None
        self.app_id: int | None = None
        self.cursor_epoch = None
        self.cursor_hidden = False

    @property
    def supports_hidden_cursor(self) -> bool:
        return self.hidden_digest is not None and self.hidden_sunshine.is_file()

    def _sunshine_for(self, hidden: bool) -> Path:
        if not hidden:
            return self.sunshine
        if self.supports_hidden_cursor:
            with self.hidden_sunshine.open("rb") as binary:
                if hashlib.file_digest(binary, "sha256").hexdigest() == self.hidden_digest:
                    return self.hidden_sunshine
        raise VideoError("fast_cursor_mode")

    def _stream_info(self) -> dict:
        return {"host_id": self.host_id, "app_id": self.app_id, "cursor_epoch": self.cursor_epoch,
                "host_cursor_hidden": self.cursor_hidden}

    def alive(self) -> bool:
        return len(self.processes) == 2 and all(p.poll() is None for p in self.processes)

    def _spawn(self, command: list[str], cwd: Path, log: str) -> None:
        stream = (self.root / "logs" / log).open("ab", buffering=0)
        self.logs.append(stream)
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=stream,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.processes.append(process)
        assert self.job is not None
        self.job.add(process)

    async def start(self, *, cursor_hidden: bool = False) -> dict:
        if self.alive() and self.host_id is not None and self.cursor_hidden == cursor_hidden:
            return self._stream_info()
        executable = await asyncio.to_thread(self._sunshine_for, cursor_hidden)
        await self.stop()
        issue = engine_install_issue(self.root)
        if issue:
            raise VideoError(issue)
        secrets = json.loads((self.runtime / "engine-secrets.json").read_text(encoding="utf-8"))
        conf = self.runtime / "sunshine.conf"
        configure_sunshine(conf)
        if not (self.runtime / "sunshine-state.json").exists():
            result = await asyncio.to_thread(
                subprocess.run,
                [
                    str(self.sunshine),
                    str(conf),
                    "--creds",
                    secrets["sunshine_user"],
                    secrets["sunshine_password"],
                ],
                cwd=self.sunshine.parent,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if result.returncode:
                raise VideoError("stream_secrets")
        native_logs = {}
        for name in ("sunshine.log", "sunshine-process.log"):
            path = self.root / "logs" / name
            native_logs[path] = path.stat().st_size if path.is_file() else 0
        self.job = OwnedJob()
        try:
            try:
                self._spawn([str(executable), str(conf)], executable.parent, "sunshine-process.log")
            except OSError as exc:
                raise VideoError("sunshine_start") from exc
            self.cursor_epoch = random_secrets.token_hex(12)
            try:
                self._spawn(
                    [str(self.web_root / "web-server.exe"), "--config-path", str(self.runtime / "moonlight-config.json")],
                    self.web_root, "moonlight-process.log",
                )
            except OSError as exc:
                raise VideoError("moonlight_start") from exc
            timeout = aiohttp.ClientTimeout(total=30)
            async with aiohttp.ClientSession(timeout=timeout) as client:
                sunshine_ready, moonlight_ready = await asyncio.gather(
                    self._ready(client, "http://127.0.0.1:47989/serverinfo", self.processes[0]),
                    self._ready(client, "http://127.0.0.1:6083/stream/config.js", self.processes[1]),
                )
                issue = native_issue("\n".join(log_tail(path, start=offset) for path, offset in native_logs.items()))
                if not sunshine_ready or issue in {"display_inactive", "capture_or_encoder", "encoder"}:
                    raise VideoError(issue or "sunshine_start")
                if not moonlight_ready:
                    raise VideoError("moonlight_start")
                try:
                    await self._pair(client, secrets)
                except (aiohttp.ClientError, OSError, ValueError, KeyError, RuntimeError) as exc:
                    raise VideoError("pairing") from exc
            self.cursor_hidden = cursor_hidden
            return self._stream_info()
        except BaseException:
            await self.stop()
            raise

    @staticmethod
    async def _ready(client, url, process):
        deadline = asyncio.get_running_loop().time() + 20
        while process.poll() is None and asyncio.get_running_loop().time() < deadline:
            try:
                async with client.get(url, timeout=aiohttp.ClientTimeout(total=1)) as response:
                    response.raise_for_status()
                    return True
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
                await asyncio.sleep(0.25)
        return False

    async def _pair(self, client: aiohttp.ClientSession, secret: dict) -> None:
        base = "http://127.0.0.1:6083/stream/api"
        headers = {"X-PreVNC-User": "bridge-admin"}
        data_file = self.runtime / "moonlight-data.json"
        # Server owns this file while running; only read it for stable IDs.
        data = json.loads(data_file.read_text(encoding="utf-8"))
        if not data["hosts"]:
            async with client.post(
                base + "/host", json={"address": "127.0.0.1", "http_port": 47989}, headers=headers
            ) as response:
                response.raise_for_status()
                host = (await response.json())["host"]
                self.host_id = host["host_id"]
        else:
            self.host_id = int(next(iter(data["hosts"])))
        # Pair using the viewer's identity, not the provisioning admin's
        # distinct Moonlight client certificate/unique ID.
        if not data["hosts"] or data["hosts"][str(self.host_id)].get("owner") != 0:
            async with client.patch(
                base + "/host",
                headers=headers,
                json={"host_id": self.host_id, "change_owner": True, "owner": 0},
            ) as response:
                response.raise_for_status()
        headers = {"X-PreVNC-User": "bridge"}
        host = (await self._read_ready(client, base + '/host', self.host_id, headers))['host']
        if host.get("paired") != "Paired":
            async with client.post(
                base + "/pair", json={"host_id": self.host_id}, headers=headers
            ) as response:
                response.raise_for_status()
                # Upstream uses newline-delimited response streaming, not SSE.
                first = json.loads(await response.content.readline())
                pin = first.get("Pin")
                if not pin:
                    raise RuntimeError("Pairing did not return a PIN")
                auth = aiohttp.BasicAuth(secret["sunshine_user"], secret["sunshine_password"])
                pairing_id = None
                for _ in range(40):
                    async with client.get(
                        "https://127.0.0.1:47990/api/pin", auth=auth, ssl=False
                    ) as pending:
                        pending.raise_for_status()
                        pairings = (await pending.json()).get("pairings", [])
                    if len(pairings) == 1:
                        pairing_id = pairings[0]["id"]
                        break
                    await asyncio.sleep(0.1)
                if not pairing_id:
                    raise RuntimeError("Expected exactly one private loopback pairing request")
                # This exception is limited to the private loopback self-signed
                # Sunshine setup endpoint; never disable public TLS validation.
                async with client.post(
                    "https://127.0.0.1:47990/api/pin",
                    auth=auth,
                    json={"pairing_id": pairing_id, "pin": pin, "name": "PreVNC Browser"},
                    ssl=False,
                ) as accepted:
                    accepted.raise_for_status()
                    result = await accepted.json()
                    if not result.get("status"):
                        raise RuntimeError("Sunshine rejected local pairing")
                remaining = (await response.read()).decode()
                if '"Paired"' not in remaining:
                    raise RuntimeError("Moonlight pairing did not complete")
        apps = (await self._read_ready(client, base + '/apps', self.host_id,
                                      {'X-PreVNC-User': 'bridge'}))['apps']
        self.app_id = next((app['app_id'] for app in apps if app['title'] == 'Desktop'), None)
        if self.app_id is None:
            raise VideoError("pairing")

    @staticmethod
    async def _read_ready(client, url, host_id, headers):
        # Native host discovery may return 500 while Sunshine is warming up.
        # Retry only idempotent reads; never replay pairing/ownership mutations.
        for attempt in range(8):
            try:
                async with client.get(url, params={'host_id': host_id}, headers=headers) as response:
                    if response.status < 500 or attempt == 7:
                        response.raise_for_status()
                        return await response.json()
            except (aiohttp.ClientConnectionError, asyncio.TimeoutError):
                if attempt == 7:
                    raise
            await asyncio.sleep(.35)

    async def stop(self) -> None:
        if self.job:
            self.job.close()  # Also contains the web-server's streamer children.
            self.job = None
        for process in self.processes:
            if process.poll() is None:
                process.terminate()
            try:
                await asyncio.to_thread(process.wait, timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        self.processes.clear()
        for stream in self.logs:
            stream.close()
        self.logs.clear()
        self.host_id = self.app_id = None
