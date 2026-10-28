from __future__ import annotations

import argparse
import json
import subprocess
import sys
import textwrap
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from pre_vnc.config import load_settings  # noqa: E402


REMOTE_PROBE = r'''
import base64
import hashlib
import http.client
import json
import os
import socket
import ssl
import struct
import sys
import time
import urllib.parse

settings = json.loads(__PRE_VNC_SETTINGS_JSON__)
parsed = urllib.parse.urlparse(settings["url"])
if parsed.scheme != "https" or not parsed.hostname:
    raise SystemExit("probe requires an https URL")

deadline = time.monotonic() + settings["timeout"]

def remaining():
    value = deadline - time.monotonic()
    if value <= 0:
        raise TimeoutError("remote bridge probe timed out")
    return value

form = urllib.parse.urlencode({"password": settings["password"]})
connection = http.client.HTTPSConnection(
    parsed.hostname,
    parsed.port or 443,
    timeout=remaining(),
    context=ssl.create_default_context(),
)
connection.request(
    "POST",
    "/login",
    body=form,
    headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Content-Length": str(len(form)),
    },
)
response = connection.getresponse()
response.read()
if response.status != 302:
    raise RuntimeError("login failed with HTTP %d" % response.status)
cookie_header = response.getheader("Set-Cookie") or ""
cookie = cookie_header.split(";", 1)[0]
if not cookie:
    raise RuntimeError("login did not return a session cookie")
connection.close()
print("PASS public password login")

raw = socket.create_connection((parsed.hostname, parsed.port or 443), timeout=remaining())
raw.settimeout(remaining())
sock = ssl.create_default_context().wrap_socket(raw, server_hostname=parsed.hostname)
key = base64.b64encode(os.urandom(16)).decode("ascii")
request = (
    "GET /websockify HTTP/1.1\r\n"
    "Host: %s\r\n"
    "Origin: %s://%s\r\n"
    "Upgrade: websocket\r\n"
    "Connection: Upgrade\r\n"
    "Sec-WebSocket-Key: %s\r\n"
    "Sec-WebSocket-Version: 13\r\n"
    "Cookie: %s\r\n"
    "\r\n"
) % (parsed.netloc, parsed.scheme, parsed.netloc, key, cookie)
sock.sendall(request.encode("ascii"))

http_buffer = b""
while b"\r\n\r\n" not in http_buffer:
    chunk = sock.recv(4096)
    if not chunk:
        raise ConnectionError("EOF during WebSocket upgrade")
    http_buffer += chunk
headers, frame_buffer = http_buffer.split(b"\r\n\r\n", 1)
status_line = headers.split(b"\r\n", 1)[0]
if b" 101 " not in status_line:
    raise RuntimeError("WebSocket upgrade failed: " + status_line.decode("ascii", "replace"))
expected_accept = base64.b64encode(
    hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
)
if expected_accept.lower() not in headers.lower():
    raise RuntimeError("WebSocket accept key was invalid")
print("PASS public WebSocket upgrade")

def recv_exact(size):
    global frame_buffer
    while len(frame_buffer) < size:
        sock.settimeout(remaining())
        chunk = sock.recv(max(4096, size - len(frame_buffer)))
        if not chunk:
            raise ConnectionError("EOF while reading WebSocket frame")
        frame_buffer += chunk
    value, frame_buffer = frame_buffer[:size], frame_buffer[size:]
    return value

def send_frame(payload, opcode=2):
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
    first, second = recv_exact(2)
    opcode = first & 0x0F
    length = second & 0x7F
    if length == 126:
        length = struct.unpack(">H", recv_exact(2))[0]
    elif length == 127:
        length = struct.unpack(">Q", recv_exact(8))[0]
    mask = recv_exact(4) if second & 0x80 else b""
    payload = recv_exact(length)
    if mask:
        payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    if opcode == 9:
        send_frame(payload, opcode=10)
        return recv_frame()
    if opcode == 8:
        raise ConnectionError("server closed WebSocket")
    if opcode != 2:
        return recv_frame()
    return payload

def expect(expected):
    actual = recv_frame()
    if actual != expected:
        raise RuntimeError("RFB negotiation mismatch: expected %r, got %r" % (expected, actual))

expect(b"RFB 003.008\n")
send_frame(b"RFB 003.008\n")
expect(b"\x01\x01")
send_frame(b"\x01")
expect(b"\x00\x00\x00\x00")
send_frame(b"\x01")

rfb_buffer = b""
def recv_rfb(size):
    global rfb_buffer
    while len(rfb_buffer) < size:
        rfb_buffer += recv_frame()
    value, rfb_buffer = rfb_buffer[:size], rfb_buffer[size:]
    return value

server_init = recv_rfb(24)
width, height = struct.unpack(">HH", server_init[:4])
name_length = struct.unpack(">I", server_init[20:24])[0]
name = recv_rfb(name_length).decode("utf-8", "replace")
if width < 1 or height < 1:
    raise RuntimeError("VNC server returned an empty framebuffer")
print("PASS RFB server init %dx%d %s" % (width, height, name))

if settings.get("click_x") is not None and settings.get("click_y") is not None:
    x = settings["click_x"]
    y = settings["click_y"]
    send_frame(b"\x05\x00" + struct.pack(">HH", x, y))
    for _ in range(settings.get("click_count", 1)):
        send_frame(b"\x05\x01" + struct.pack(">HH", x, y))
        send_frame(b"\x05\x00" + struct.pack(">HH", x, y))
        time.sleep(0.25)
if settings.get("key"):
    keysym = {"Escape": 0xFF1B, "Enter": 0xFF0D}[settings["key"]]
    send_frame(b"\x04\x01\x00\x00" + struct.pack(">I", keysym))
    send_frame(b"\x04\x00\x00\x00" + struct.pack(">I", keysym))
    time.sleep(1)

# Ask for a full raw framebuffer. Receiving a FramebufferUpdate proves that the
# public tunnel reaches a live capture backend instead of stopping at ServerInit.
send_frame(b"\x02\x00\x00\x01" + struct.pack(">i", 0))
send_frame(b"\x03\x00\x00\x00\x00" + struct.pack(">HH", width, height))
while True:
    message_type = recv_rfb(1)[0]
    if message_type == 0:
        update_header = recv_rfb(3)
        rectangles = struct.unpack(">H", update_header[1:3])[0]
        print("PASS framebuffer update rectangles=%d" % rectangles)
        break
    if message_type == 2:
        print("PASS framebuffer bell")
        continue
    if message_type == 3:
        length = struct.unpack(">I", recv_rfb(7)[3:7])[0]
        recv_rfb(length)
        continue
    raise RuntimeError("unexpected VNC server message type %d" % message_type)

send_frame(struct.pack(">H", 1000), opcode=8)
sock.close()
print("REMOTE BRIDGE VERIFIED")
''' 


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify the public Pre-VNC tunnel from the configured Raspberry Pi."
    )
    parser.add_argument("url")
    parser.add_argument("--host", default="pi")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--click-x", type=int)
    parser.add_argument("--click-y", type=int)
    parser.add_argument("--click-count", type=int, default=1)
    parser.add_argument("--key", choices=("Escape", "Enter"))
    args = parser.parse_args()

    settings = load_settings(PROJECT_ROOT)
    payload = json.dumps(
        {
            "url": args.url.rstrip("/"),
            "password": settings.gateway_password,
            "timeout": args.timeout,
            "click_x": args.click_x,
            "click_y": args.click_y,
            "click_count": args.click_count,
            "key": args.key,
        }
    )
    remote_source = textwrap.dedent(REMOTE_PROBE).replace(
        "__PRE_VNC_SETTINGS_JSON__",
        json.dumps(payload),
        1,
    )
    result = subprocess.run(
        ["ssh", args.host, "python3", "-"],
        input=remote_source,
        text=True,
        check=False,
    )
    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
