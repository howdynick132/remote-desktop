#!/usr/bin/env python3
"""Pi terminal launcher for Remote Desktop and Phone Bridge."""

import os
import shutil
import socket
import subprocess
import sys
import time
import argparse
import curses
import shlex
import ipaddress

MAC_HOST = "Nicks-MacBook-Air.local"
MAC_USER = "nickchaves"
MAC_DIR = "/Users/nickchaves/Projects/Remotedesktop"
IPHONE_DIR = "/Users/nickchaves/Projects/Chromebook Iphone mirroring"
MAC_KNOWN_HOSTS = os.path.expanduser("~/.local/share/remotedesktop/mac_known_hosts")


HOST = "192.168.1.154"
USER = "howdy"
MAC = "10:ff:e0:bd:66:df"
BROADCAST_IP = "255.255.255.255"
WOL_PORT = 9
WOL_PACKETS = 3
SSH_PORT = 22
WAIT_SECONDS = 60
REMOTE_DIR = r"C:\users\howdy\projects\remotedesktop"
REAL_SSH = "/usr/bin/ssh"


RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
GREEN = "\033[32m"
CYAN = "\033[36m"
YELLOW = "\033[33m"
RED = "\033[31m"


def supports_color():
    return sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb"


def color(text, code):
    if not supports_color():
        return text
    return f"{code}{text}{RESET}"


def clear_line():
    if sys.stdout.isatty():
        sys.stdout.write("\r\033[K")


def print_header():
    print()
    print(color("Remote Desktop Terminal", BOLD + CYAN))
    print(color(f"{USER}@{HOST}", DIM))
    print()


def print_help():
    print("Usage: remote [--check|--wake-only|--wait-only|--help]")
    print()
    print("Wakes the configured computer, waits up to 60 seconds for SSH,")
    print("then opens an interactive SSH session in the configured project folder.")
    print()
    print(f"Host: {USER}@{HOST}")
    print(f"Remote folder: {REMOTE_DIR}")


def check_config():
    errors = []
    warnings = []
    if not os.path.exists(REAL_SSH):
        errors.append(f"SSH binary not found at {REAL_SSH}")
    if not shutil.which("ping") and not os.path.exists("/usr/bin/ping"):
        warnings.append("ping command not found; SSH readiness checks will still work")
    try:
        bytes.fromhex(MAC.replace(":", "").replace("-", ""))
    except ValueError:
        errors.append(f"MAC address is invalid: {MAC}")

    print_header()
    print(f"Host: {USER}@{HOST}")
    print(f"MAC: {MAC}")
    print(f"Wake target: {BROADCAST_IP}:{WOL_PORT}")
    print(f"Ready check: TCP {HOST}:{SSH_PORT}")
    print(f"Remote folder: {REMOTE_DIR}")
    print(f"SSH binary: {REAL_SSH}")
    print()

    if errors:
        for error in errors:
            print(color(f"ERROR {error}", RED))
        return 1

    for warning in warnings:
        print(color(f"WARN {warning}", YELLOW))
    print(color("OK Configuration looks valid.", GREEN))
    return 0


def send_wol():
    mac_bytes = bytes.fromhex(MAC.replace(":", "").replace("-", ""))
    packet = b"\xff" * 6 + mac_bytes * 16

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for _ in range(WOL_PACKETS):
            sock.sendto(packet, (BROADCAST_IP, WOL_PORT))
            time.sleep(0.2)
    finally:
        sock.close()


def ssh_port_open():
    try:
        with socket.create_connection((HOST, SSH_PORT), timeout=1):
            return True
    except OSError:
        return False


def ping_once():
    ping = shutil.which("ping") or "/usr/bin/ping"
    if not os.path.exists(ping):
        return False
    try:
        result = subprocess.run(
            [ping, "-c", "1", "-W", "1", HOST],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0


def wait_for_host():
    spinner = ["|", "/", "-", "\\"]
    started = time.monotonic()
    tick = 0
    ping_seen = False

    while True:
        if ssh_port_open():
            clear_line()
            print(color("OK SSH is ready.", GREEN))
            return True

        if not ping_seen and ping_once():
            ping_seen = True
            clear_line()
            print(color("OK Computer answers ping. Waiting for SSH...", GREEN))

        elapsed = time.monotonic() - started
        if elapsed >= WAIT_SECONDS:
            clear_line()
            print(color(f"Timed out after {WAIT_SECONDS} seconds waiting for SSH on {HOST}.", RED))
            return False

        clear_line()
        remaining = max(0, WAIT_SECONDS - int(elapsed))
        sys.stdout.write(
            f"{color(spinner[tick % len(spinner)], CYAN)} "
            f"Waking computer and waiting for SSH "
            f"{color(f'({remaining}s left)', DIM)}"
        )
        sys.stdout.flush()
        tick += 1
        time.sleep(1)


def ssh_command():
    remote_command = (
        "powershell.exe -NoLogo -NoExit -Command "
        f"\"Set-Location -LiteralPath '{REMOTE_DIR}'; python .\\launch.py\""
    )
    return [REAL_SSH, "-t", f"{USER}@{HOST}", remote_command]


def choose_target():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Choose a target explicitly: remote pc, remote mac, or remote iphone")
    def menu(screen):
        curses.curs_set(0)
        screen.keypad(True)
        selected = 0
        choices = ["PC — wake and connect", "Mac — connect (no wake packet)", "iPhone — open Phone Bridge"]
        while True:
            screen.erase()
            height, width = screen.getmaxyx()
            lines = ["Remote Desktop", "Which would you like to connect to?", "", *choices, "", "Up/Down + Enter to select. Q/Esc to cancel."]
            for row, text in enumerate(lines):
                if row >= height - 1:
                    break
                attr = curses.A_REVERSE if row == selected + 3 else curses.A_NORMAL
                screen.addnstr(row, 2 if width > 4 else 0, text, max(1, width - 4), attr)
            screen.refresh()
            key = screen.getch()
            if key in (curses.KEY_UP, ord('k')): selected = (selected - 1) % len(choices)
            elif key in (curses.KEY_DOWN, ord('j')): selected = (selected + 1) % len(choices)
            elif key in (10, 13, curses.KEY_ENTER): return ('pc', 'mac', 'iphone')[selected]
            elif key in (27, ord('q'), ord('Q')): raise KeyboardInterrupt
    return curses.wrapper(menu)


def wait_for_mac(timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((MAC_HOST, SSH_PORT), timeout=min(1, max(.01, deadline - time.monotonic()))):
                print(color("OK Mac SSH is ready.", GREEN))
                return True
        except OSError:
            time.sleep(min(.25, max(0, deadline - time.monotonic())))
    print(color("Mac is not reachable (10 second timeout). No wake packet was sent.", RED))
    return False


def mac_ssh_command():
    command = (
        f"cd {shlex.quote(MAC_DIR)} && "
        "{ python=python3; "
        "if [ -f mac/.venv/bin/python ] && [ -x mac/.venv/bin/python ]; then "
        "python=mac/.venv/bin/python; fi; "
        '"$python" mac/launch.py; }; exec /bin/zsh -l'
    )
    return [REAL_SSH, "-t", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=yes",
        "-o", "UserKnownHostsFile=" + MAC_KNOWN_HOSTS, f"{MAC_USER}@{MAC_HOST}", command]


def iphone_ssh_command(address=None):
    command = "cd " + shlex.quote(IPHONE_DIR) + " && exec .venv-bridge313/bin/python tools/phonebridge_menu.py"
    if address:
        command += " --phone-ip " + shlex.quote(address)
    return [REAL_SSH, "-t", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=yes",
            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2",
            "-o", "UserKnownHostsFile=" + MAC_KNOWN_HOSTS, f"{MAC_USER}@{MAC_HOST}", command]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Select PC, Mac, or iPhone.")
    parser.add_argument('target', nargs='?', choices=['pc', 'mac', 'iphone', 'menu'])
    parser.add_argument('--phone-ip', type=ipaddress.IPv4Address, help='update the iPhone’s Wi-Fi address on the Mac')
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--check', action='store_true')
    options.add_argument('--wake-only', action='store_true')
    options.add_argument('--wait-only', action='store_true')
    args = parser.parse_args(argv)
    if args.phone_ip and (args.target != 'iphone' or args.check or args.wait_only or args.wake_only):
        parser.error('--phone-ip requires remote iphone and no other flags')
    if args.check and not args.target:
        return check_config()
    target = args.target or ('pc' if args.wake_only or args.wait_only else 'menu')
    if target == 'menu':
        target = choose_target()
    if target == 'iphone':
        if args.check:
            print("Project: " + IPHONE_DIR + "\nVia Mac SSH (no wake packet)")
            return 0
        if args.wake_only:
            print("iPhone menu uses the Mac. No wake packet was sent.")
            return 2
        if not wait_for_mac():
            return 1
        if args.wait_only:
            return 0
        print("Starting SSH. Enter your Mac password when prompted.\n", flush=True)
        os.execv(REAL_SSH, iphone_ssh_command(str(args.phone_ip) if args.phone_ip else None))
        return 1
    if target == 'mac':
        print("\nRemote Desktop — Mac\n" + MAC_USER + '@' + MAC_HOST + '\n')
        if args.wake_only:
            print("Mac Wake-on-LAN is disabled; no packet sent.")
            return 2
        if args.check:
            print("Project: " + MAC_DIR + "\nTimeout: 10 seconds\nWake-on-LAN: disabled")
            return 0
        if not wait_for_mac(): return 1
        if args.wait_only: return 0
        print("Starting SSH. Enter your Mac password when prompted.\n", flush=True)
        os.execv(REAL_SSH, mac_ssh_command())
        return 1
    if args.check: return check_config()
    if args.wake_only:
        print_header(); send_wol(); print("OK Wake-on-LAN packet sent."); return 0
    if args.wait_only: return 0 if wait_for_host() else 1

    if not os.path.exists(REAL_SSH):
        print(color(f"SSH binary not found at {REAL_SSH}.", RED), file=sys.stderr)
        return 1

    print_header()
    if ssh_port_open():
        print(color("OK PC SSH is already ready.", GREEN))
    else:
        print(color("Sending Wake-on-LAN packet...", YELLOW))
        try:
            send_wol()
        except Exception as exc:
            print(color(f"Wake-on-LAN failed: {exc}", RED), file=sys.stderr)
            return 1
        if not wait_for_host():
            print(color("SSH was not started because the computer did not accept connections.", YELLOW))
            return 1

    print()
    print(color("Starting SSH. Enter your password when prompted.", GREEN))
    print(color(f"Opening {REMOTE_DIR}", DIM))
    print()
    os.execv(REAL_SSH, ssh_command())
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        clear_line()
        print(color("Canceled.", YELLOW))
        raise SystemExit(130)
    except (ValueError, curses.error) as exc:
        print(str(exc) + ". Use 'remote pc', 'remote mac', or 'remote iphone'.", file=sys.stderr)
        raise SystemExit(2)
