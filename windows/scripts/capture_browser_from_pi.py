from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import textwrap
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from pre_vnc.config import load_settings  # noqa: E402


REMOTE_CAPTURE = r'''
import base64
import hashlib
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

settings = json.loads(__PRE_VNC_CAPTURE_SETTINGS__)
parsed = urllib.parse.urlparse(settings["url"])
deadline = time.monotonic() + settings["timeout"]

def remaining():
    value = deadline - time.monotonic()
    if value <= 0:
        raise TimeoutError("Pi browser capture timed out")
    return value

form = urllib.parse.urlencode({"password": settings["password"]})
while time.monotonic() < deadline:
    login = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=min(8,remaining()))
    try:
        login.request("POST", "/login", body=form, headers={
            "Content-Type":"application/x-www-form-urlencoded", "Content-Length":str(len(form))})
        response = login.getresponse()
        response.read()
        if response.status == 302:
            cookie_pair = (response.getheader("Set-Cookie") or "").split(";", 1)[0]
            break
        if response.status in (401,429):
            raise RuntimeError("login rejected with HTTP %d" % response.status)
    except (OSError, http.client.HTTPException):
        pass # Newly issued Quick Tunnel DNS/connector registration may lag.
    finally:
        login.close()
    time.sleep(1)
else:
    raise RuntimeError("Quick Tunnel never became reachable from the Pi")
cookie_name, cookie_value = cookie_pair.split("=", 1)

profile = tempfile.mkdtemp(prefix="pre-vnc-chromium-")
chromium = shutil.which("chromium") or shutil.which("chromium-browser")
if not chromium:
    raise RuntimeError("Chromium is not installed on the Pi")
browser = subprocess.Popen(
    [
        chromium,
        "--headless",
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--remote-allow-origins=*",
        "--remote-debugging-port=9223",
        "--window-size=1280,800",
        "--user-data-dir=" + profile,
        "about:blank",
    ],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)

sock = None
buffer = b""
next_id = 0

def read_exact(size):
    global buffer
    while len(buffer) < size:
        chunk = sock.recv(max(4096, size - len(buffer)))
        if not chunk:
            raise ConnectionError("Chrome DevTools WebSocket closed")
        buffer += chunk
    value, buffer = buffer[:size], buffer[size:]
    return value

def send_frame(payload, opcode=1):
    payload = payload if isinstance(payload, bytes) else payload.encode("utf-8")
    mask = os.urandom(4)
    length = len(payload)
    header = bytes([0x80 | opcode])
    if length < 126:
        header += bytes([0x80 | length])
    elif length <= 65535:
        header += bytes([0x80 | 126]) + struct.pack(">H", length)
    else:
        header += bytes([0x80 | 127]) + struct.pack(">Q", length)
    masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    sock.sendall(header + mask + masked)

def recv_frame():
    first, second = read_exact(2)
    opcode = first & 0x0F
    length = second & 0x7F
    if length == 126:
        length = struct.unpack(">H", read_exact(2))[0]
    elif length == 127:
        length = struct.unpack(">Q", read_exact(8))[0]
    mask = read_exact(4) if second & 0x80 else b""
    payload = read_exact(length)
    if mask:
        payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    if opcode == 9:
        send_frame(payload, opcode=10)
        return recv_frame()
    if opcode == 8:
        raise ConnectionError("Chrome DevTools WebSocket closed")
    if opcode != 1:
        return recv_frame()
    return json.loads(payload.decode("utf-8"))

def cdp(method, params=None):
    global next_id
    next_id += 1
    request_id = next_id
    send_frame(json.dumps({"id": request_id, "method": method, "params": params or {}}))
    while True:
        message = recv_frame()
        if message.get("id") != request_id:
            continue
        if "error" in message:
            raise RuntimeError("CDP %s failed: %s" % (method, message["error"]))
        return message.get("result", {})

try:
    version = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:9223/json/version", timeout=2) as page:
                version = json.load(page)
            break
        except Exception:
            time.sleep(0.2)
    if version is None:
        raise RuntimeError("Chromium DevTools did not start")

    request = urllib.request.Request(
        "http://127.0.0.1:9223/json/new?about%3Ablank",
        method="PUT",
    )
    with urllib.request.urlopen(request, timeout=remaining()) as page:
        target = json.load(page)
    ws_url = urllib.parse.urlparse(target["webSocketDebuggerUrl"])

    sock = socket.create_connection((ws_url.hostname, ws_url.port), timeout=remaining())
    sock.settimeout(remaining())
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    upgrade = (
        "GET %s HTTP/1.1\r\n"
        "Host: %s:%d\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "\r\n"
    ) % (ws_url.path, ws_url.hostname, ws_url.port, key)
    sock.sendall(upgrade.encode("ascii"))
    headers = b""
    while b"\r\n\r\n" not in headers:
        headers += sock.recv(4096)
    header_block, buffer = headers.split(b"\r\n\r\n", 1)
    if b" 101 " not in header_block.split(b"\r\n", 1)[0]:
        raise RuntimeError("Chrome DevTools WebSocket upgrade failed")

    cdp("Page.enable")
    cdp("Network.enable")
    cookie_result = cdp(
        "Network.setCookie",
        {
            "name": cookie_name,
            "value": cookie_value,
            "url": settings["url"] + "/",
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "sameSite": "Strict",
        },
    )
    if cookie_result.get("success") is False:
        raise RuntimeError("Chromium rejected the bridge session cookie")
    target = settings["url"] + "/desktop"
    if settings.get("gaming"):
        target += "?transport=" + settings.get("transport", "auto")
    cdp("Page.navigate", {"url": target})

    visual_state = None
    while time.monotonic() < deadline:
        expression = """(() => {
          const diagnostics = window.bridgeDiagnostics?.() || {};
          const video = document.querySelector('.gaming-layer video, .gaming-layer canvas');
          const probe = document.createElement('canvas'); probe.width=64; probe.height=36;
          const ctx=probe.getContext('2d');
          if(video && (video.videoWidth || video.width))ctx.drawImage(video,0,0,64,36);
          const pixels=ctx.getImageData(0,0,64,36).data, colors=new Set();
          for(let i=0;i<pixels.length;i+=4)colors.add(`${pixels[i]},${pixels[i+1]},${pixels[i+2]}`);
          return {...diagnostics,sampledColors:colors.size,status:document.querySelector('#status')?.textContent};
        })()""" if settings.get("gaming") else """(() => {
                    const status = document.querySelector('#status')?.textContent?.trim() || '';
                    const connected = window.bridgeDiagnostics?.().rfbConnected === true;
                    const canvas = document.querySelector('#screen canvas');
                    const context = canvas?.getContext('2d', {willReadFrequently: true});
                    if(!canvas || !context || !canvas.width)return {status};
                    const pixels=context.getImageData(0,0,canvas.width,canvas.height).data, colors=new Set();
                    for(let i=0;i<pixels.length;i+=Math.max(4,Math.floor(pixels.length/2304/4)*4))colors.add(`${pixels[i]},${pixels[i+1]},${pixels[i+2]}`);
                    return {status,connected,canvasWidth:canvas.width,canvasHeight:canvas.height,sampledColors:colors.size};
                })()"""
        result = cdp(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
            },
        )
        visual_state = result.get("result", {}).get("value", {})
        if settings.get("gaming"):
            if visual_state.get("frames", 0)>30 and visual_state.get("sampledColors", 0)>3:
                if settings.get("transport") == "websocket" and not visual_state.get("stats", {}).get("videoPipeline", "").startswith("data "):
                    raise RuntimeError("Forced WSS test did not use encoded tunnel media")
                break
            time.sleep(0.5)
            continue
        # Existing VNC acceptance criteria are unchanged.
        if (
            visual_state.get("connected") is True
            and visual_state.get("canvasWidth", 0) > 0
            and visual_state.get("canvasHeight", 0) > 0
            and visual_state.get("sampledColors", 0) > 1
        ):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("Remote browser never presented visible frames: %r" % visual_state)

    capture_expression = """(() => {
      const media=document.querySelector('.gaming-layer video, .gaming-layer canvas');
      const capture=document.createElement('canvas');
      capture.width=media.videoWidth || media.width; capture.height=media.videoHeight || media.height;
      capture.getContext('2d').drawImage(media,0,0); return capture.toDataURL('image/png');
    })()""" if settings.get("gaming") else "document.querySelector('#screen canvas').toDataURL('image/png')"
    initial_canvas_url = cdp(
        "Runtime.evaluate", {"expression":capture_expression, "returnByValue":True}
    )["result"]["value"]
    input_changed_frame = False
    if settings.get("click_x") is not None and settings.get("click_y") is not None:
        point = cdp(
            "Runtime.evaluate",
            {
                "expression": """(() => {
                    const canvas = document.querySelector('.gaming-layer video, .gaming-layer canvas, #screen canvas');
                    const rect = canvas.getBoundingClientRect();
                    const width=canvas.videoWidth || canvas.width;
                    const height=canvas.videoHeight || canvas.height;
                    const scale=Math.min(rect.width/width,rect.height/height);
                    return {
                        x: rect.left + (rect.width-width*scale)/2 + %d * scale,
                        y: rect.top + (rect.height-height*scale)/2 + %d * scale
                    };
                })()""" % (settings["click_x"], settings["click_y"]),
                "returnByValue": True,
            },
        )["result"]["value"]
        cdp("Input.dispatchMouseEvent", {
            "type": "mouseMoved", "x": point["x"], "y": point["y"],
        })
        for click_index in range(settings.get("click_count", 1)):
            cdp("Input.dispatchMouseEvent", {
                "type": "mousePressed", "x": point["x"], "y": point["y"],
                "button": "left", "buttons": 1, "clickCount": 1,
            })
            cdp("Input.dispatchMouseEvent", {
                "type": "mouseReleased", "x": point["x"], "y": point["y"],
                "button": "left", "buttons": 0, "clickCount": 1,
            })
            if click_index + 1 < settings.get("click_count", 1):
                time.sleep(0.5)
        if settings.get("key"):
            key = settings["key"]
            key_code = {"Escape": 27, "Enter": 13, "F8":119}[key]
            cdp("Input.dispatchKeyEvent", {
                "type": "keyDown",
                "key": key,
                "code": key,
                "windowsVirtualKeyCode": key_code,
                "nativeVirtualKeyCode": key_code,
            })
            cdp("Input.dispatchKeyEvent", {
                "type": "keyUp",
                "key": key,
                "code": key,
                "windowsVirtualKeyCode": key_code,
                "nativeVirtualKeyCode": key_code,
            })
        time.sleep(2)
        while time.monotonic() < deadline:
            current_canvas_url = cdp(
                "Runtime.evaluate",
                {
                    "expression": capture_expression,
                    "returnByValue": True,
                },
            )["result"]["value"]
            if current_canvas_url != initial_canvas_url:
                input_changed_frame = True
                break
            time.sleep(0.25)
        if not input_changed_frame:
            raise RuntimeError("remote mouse input produced no framebuffer change")

    if settings.get("gaming") and settings.get("linger_seconds", 0) > 0:
        # Require continuous rendered progress beyond the former idle-signaling
        # timeout, not just one successful frame before sleeping.
        end = time.monotonic() + settings["linger_seconds"]
        before = cdp("Runtime.evaluate", {"expression":"window.bridgeDiagnostics().frames", "returnByValue":True})["result"]["value"]
        initial_recoveries = cdp("Runtime.evaluate", {"expression":"window.bridgeDiagnostics().recoveries.length", "returnByValue":True})["result"]["value"]
        checks = 0
        while time.monotonic() < end:
            time.sleep(min(5, end-time.monotonic()))
            sample = cdp("Runtime.evaluate", {"expression":"window.bridgeDiagnostics()", "returnByValue":True})["result"]["value"]
            if sample["mode"] != "fast" or sample["frames"] <= before or len(sample["recoveries"]) != initial_recoveries:
                raise RuntimeError("Remote stream interrupted during sustained verification: %r" % sample)
            before = sample["frames"]
            checks += 1
        visual_state["sustainedSeconds"] = settings["linger_seconds"]
        visual_state["sustainedFrameChecks"] = checks
        visual_state["finalFrames"] = before

    screenshot = cdp(
        "Page.captureScreenshot",
        {"format": "png", "fromSurface": True, "captureBeyondViewport": False},
    )["data"]
    canvas_url = cdp(
        "Runtime.evaluate",
        {
            "expression": capture_expression,
            "returnByValue": True,
        },
    )["result"]["value"]
    visual_state["inputChangedFrame"] = input_changed_frame
    print("VISUAL_STATE:" + json.dumps(visual_state, sort_keys=True))
    print("SCREENSHOT:" + screenshot)
    print("CANVAS:" + canvas_url.split(",", 1)[1])
    if not settings.get("gaming") and settings.get("linger_seconds", 0) > 0:
        time.sleep(settings["linger_seconds"])
finally:
    if sock is not None:
        try:
            send_frame(struct.pack(">H", 1000), opcode=8)
            sock.close()
        except Exception:
            pass
    browser.terminate()
    try:
        browser.wait(timeout=5)
    except subprocess.TimeoutExpired:
        browser.kill()
    shutil.rmtree(profile, ignore_errors=True)
'''


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Capture a real noVNC browser screenshot from the Raspberry Pi."
    )
    parser.add_argument("url")
    parser.add_argument("--host", default="pi")
    parser.add_argument("--timeout", type=int, default=45)
    parser.add_argument("--gaming", action="store_true")
    parser.add_argument("--transport", choices=("auto", "websocket"), default="auto")
    parser.add_argument("--fixture", action="store_true", help="Use only the disposable fixture8 test password")
    parser.add_argument("--click-x", type=int)
    parser.add_argument("--click-y", type=int)
    parser.add_argument("--click-count", type=int, default=1)
    parser.add_argument("--key", choices=("Escape", "Enter", "F8"))
    parser.add_argument(
        "--linger",
        type=int,
        default=0,
        help="verify continued frame progress for this many seconds before gaming capture",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "logs" / "pi-novnc-screenshot.png",
    )
    args = parser.parse_args()

    settings = None if args.fixture else load_settings(PROJECT_ROOT)
    payload = json.dumps(
        {
            "url": args.url.rstrip("/"),
            "password": "fixture8" if args.fixture else settings.gateway_password,
            "gaming": args.gaming,
            "transport": args.transport,
            "timeout": args.timeout,
            "click_x": args.click_x,
            "click_y": args.click_y,
            "click_count": args.click_count,
            "key": args.key,
            "linger_seconds": args.linger,
        }
    )
    source = textwrap.dedent(REMOTE_CAPTURE).replace(
        "__PRE_VNC_CAPTURE_SETTINGS__",
        json.dumps(payload),
        1,
    )
    result = subprocess.run(
        ["ssh", args.host, "python3", "-"],
        input=source,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        sys.stderr.write(result.stderr)
        raise SystemExit(result.returncode)

    state_line = next(
        (line for line in result.stdout.splitlines() if line.startswith("VISUAL_STATE:")),
        None,
    )
    screenshot_line = next(
        (line for line in result.stdout.splitlines() if line.startswith("SCREENSHOT:")),
        None,
    )
    canvas_line = next(
        (line for line in result.stdout.splitlines() if line.startswith("CANVAS:")),
        None,
    )
    if state_line is None or screenshot_line is None or canvas_line is None:
        raise SystemExit("Pi browser capture did not return visual evidence")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(base64.b64decode(screenshot_line.removeprefix("SCREENSHOT:")))
    canvas_path = args.output.with_name(args.output.stem + "-canvas.png")
    canvas_path.write_bytes(base64.b64decode(canvas_line.removeprefix("CANVAS:")))
    print(state_line)
    print(f"SCREENSHOT_FILE:{args.output.resolve()}")
    print(f"CANVAS_FILE:{canvas_path.resolve()}")


if __name__ == "__main__":
    main()
