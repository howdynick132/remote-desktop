# Remote Desktop — macOS

Remote Desktop for a signed-in macOS host. Access starts from the CLI and
stops at the daily cutoff.

## Current status

Native app, hardware H.264 encoding, password-gated gateway, TunnelRunner and Serveo access, browser client, and Pi menu are built.
Screen Recording and Accessibility were approved for the signed `Mac Remote Desktop Next.app` bundle. Rebuilding or moving the app can require macOS to re-approve those permissions.
Actual Mac pixels, keyboard/mouse control, system audio, and Space switching still require live viewer verification.
Synthetic codec/browser tests are explicitly not evidence of live desktop control or WAN latency.

### Repository 0.5.21

- The checkout-root launcher, `mac/launch.py`, and the `remote` helper prefer `mac/.venv/bin/python`. They fall back to `python3` when the private Python is unavailable. The fallback still needs the packages in `mac/requirements.txt`.
- The [Pi CLI](#pi-cli) opens the Mac menu over SSH using the same interpreter paths.

## Fresh setup

Install the Xcode command-line tools and Python 3.12 or newer. Clone the full
repository with Git, then set up the Mac from its `mac` folder.

```sh
git clone https://github.com/howdynick132/remote-desktop.git
cd remote-desktop/mac
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python script/setup.py
./script/build_and_run.sh
```

In **System Settings → Privacy & Security**, give the built
`dist/Mac Remote Desktop Next.app` Screen & System Audio Recording and
Accessibility access. Use **Quit & Reopen** if macOS asks. Approval is per Mac
and may be required after a reinstall or a rebuilt bundle. Use
`python3 launch.py --check` to verify that both grants are active.

Install the command below, run `remote --set-key`, and paste your access key.
Use **Settings → Change password** or `remote --set-password` to set the
password you will enter in the browser. Start with `remote --start`.

## Install the `remote` command

After the [build and setup steps](#build-and-tests), link `mac/remote` into a writable directory on your PATH. From the repository root, for example:

```sh
mkdir -p "$HOME/bin"
ln -s "$PWD/mac/remote" "$HOME/bin/remote"
export PATH="$HOME/bin:$PATH"
```

If you use `~/bin`, add the `export` line to `~/.zprofile` for future login shells, including interactive SSH sessions. You can instead link into an existing writable PATH directory such as `/opt/homebrew/bin`. Recreate the link if you move the checkout.

## Daily use

Run these commands from any directory in your terminal, SSH, or ShellHub:

```sh
remote                   # Open the arrow-key menu or print status
remote --start           # Try TunnelRunner first, or show the current URL
remote --restart         # Stop cleanly, then try TunnelRunner for a fresh URL
remote --status
remote --diagnose        # Shareable capture and viewer diagnostics
remote --stop
remote --set-password    # Set the browser login password with a hidden prompt
remote --start --serveo  # Force Serveo for a new session
remote --restart --serveo # Switch a running bridge to Serveo
```

From the repository root, `python3 launch.py` and `python3 launch.py --start` also work.

The menu refreshes the current URL and bridge status. Use the arrow keys and Enter
to select Start or Stop, Restart, Update, Settings, or Exit. Esc, Q, and Ctrl+C close the
menu while the detached worker continues running. Stop ends
remote access; Restart waits for cleanup before getting a new URL. Noninteractive
invocations print status without starting anything; use `--start` for automation.
Public Start waits for this Mac’s login page over trusted HTTPS.

Stops automatically at the next 2:45 PM in the Mac's local timezone. There is no persistence across reboot/log out.
TunnelRunner keeps this installation’s hostname across restarts. Serveo can assign a different hostname to each session.
`--foreground` is a diagnostic mode stopped by Ctrl+C; normal background mode is stopped with `--stop`.

If the Mac is asleep/off/unreachable, the Pi cannot wake it over Wi-Fi. If locked/logged out, this version refuses capture/input and waits for a local sign-in. It is not a pre-login bridge and does not bypass FileVault or macOS privacy controls.

## Public access

Serveo uses macOS OpenSSH to forward HTTPS to the gateway at `127.0.0.1:6180`.
The launcher uses anonymous access and checks Serveo's published SSH host key.
On first visit, select **Continue** on Serveo's browser warning, then enter the
existing gateway password. [Serveo SSH and browser warning documentation](https://serveo.net/docs/)

The gateway issues a secure session cookie, checks the request origin, and
upgrades `/stream` on the same hostname. That WebSocket carries H.264 video and
audio to the browser and keyboard and mouse events back to the Mac. The password
gate allows up to three failed attempts per visitor IP in 30 seconds.

## Direct mode setup

A Mac with a configured TunnelRunner continues to use it. A fresh Mac can
use its access key with the same DNS-only service and certificate setup as
the Windows ZIP. This path uses a local Caddy TLS listener on TCP 8443.
Homebrew can install Caddy if it is missing. The owner supplies the app key.
DNS and certificate requests use the name service. Browser connections go
directly to the Mac.

For a fresh network, forward the selected WAN TCP port to this Mac’s local
TCP 8443 before starting. Start checks the public HTTPS login from the host,
so the router needs NAT loopback. On networks where you cannot arrange direct
reachability, use the explicit Serveo option.

Nick’s router sends WAN TCP 443 to the Mac listener on TCP 8443.
Settings shows the installed version and any active public port and link.
Choose **Port** to select 443 or 80 for the next session. The default is 443.
Port 80 requires a WAN TCP 80 forward to the Mac’s HTTPS listener. Use
**Restart** to apply a saved preference. On a router without NAT loopback,
the Mac may be unable to verify the selected public URL from inside the LAN.

### Route through a host PC

If your Windows PC receives your router's WAN TCP 443 forward, install the
[Windows HTTPS front door](../windows/README.md#share-wan-tcp-443-with-a-mac)
on that PC. On the Mac, open **Settings → Route through host PC**, enter the
PC's LAN IPv4 address, and enter its pairing code. Use **Start** to apply the
setting to the next HTTPS session. To turn the feature off, open the same
setting and leave the address blank.

The paired PC learns the Mac's LAN address and exact active HTTPS hostname.
The Mac renews that registration while the session runs. The Mac keeps its
own certificate and login. Your existing public-port setting is used for a
direct connection if the PC cannot be reached. Direct fallback requires a
router path that actually reaches the Mac.

`remote --start` shows the running session’s current link. Use `--restart`
for a new session and `--restart --serveo` to select Serveo explicitly.

## Browser controls

- Same dark UI and password gate as the PC; at most 3 failed logins per 30 seconds per source.
- **Cursor settings** offers neither, Hide local cursor, or Hide host cursor. Hide host cursor reconnects with the cursor excluded from capture and keeps that choice when the viewer tab reloads. Header controls and the physical Mac cursor are unaffected.
- On a viewer connection, a process-owned virtual Mac display becomes the main mirror source, matching the actual browser viewing area (up to 1920x1200, even H.264 dimensions). macOS reflows the desktop at that real aspect ratio; the browser always preserves proportions. There is no Fill toggle, stretching, or cropping.
- UI sizing uses 12.5% more logical workspace than the viewer (for example a 1366x768 fullscreen Chromebook gets a real 1536x864 desktop). This is a moderate midpoint between oversized 1:1 UI and the small original desktop. Only uniform proportional fitting is used; aspect-ratio error from even-pixel rounding is at most about one pixel per edge.
- Fullscreen mouse shortcut: dwell at either edge for one second to switch to the Mac desktop in that direction. A small circular progress indicator appears on that side after 0.2 seconds, then completes at one second total (not one second after appearing). The edge hit area is eight CSS pixels wide and includes fractional/boundary coordinates. It fires once per edge entry; move away before using it again. Moving directly to the opposite edge starts a fresh countdown. It is disabled while windowed, disconnected, unfocused, hidden, dragging or using touch. Leaving the edge, reconnecting or exiting fullscreen cancels the timer and indicator. This sends the existing desktop-left/right command, not a fabricated touchpad gesture. Native arrow events preserve macOS's secondary-Fn bit so Control+Arrow matches the system's Space shortcut binding.
- Window/fullscreen resizing reconnects capture at the new display shape after a 600ms debounce. Same-size reconnects reuse the display for a five-second grace period, avoiding needless desktop reflows during a brief network interruption. Closing/disconnecting the viewer restores the saved display modes, refresh settings, mirror relationships and positions after that grace period. Window placement is managed by macOS and may not return pixel-for-pixel.
- Build the separate helper with `bash script/build_display_helper.sh`. It uses the private CGVirtualDisplay API (runtime checked, not an App Store API), plus public CoreGraphics configuration. The approved capture app is not rebuilt or re-signed. The helper restores on stop/signals/pipe EOF and expires after 15 seconds without a gateway heartbeat. WindowServer's app-only configuration ownership also rolls back on helper termination; a private journal supports recovery on next use. The daily 2:45 PM bridge shutdown closes the display immediately, without the reconnect grace.
- The Mac browser client probes hardware, browser-selected, then software H.264 decoding. It never configures a mode the browser reports unsupported. Queue recovery reconfigures after a reset and waits for a fresh keyframe.
- Fullscreen hides the header. Chromium keyboard lock supports hold-Escape; other browsers keep their own Escape behavior. Keyboard lock cannot be forced on an unsupported browser.
- `← Desktop`, `Desktop →`, and `Mission Control` send native Control+Arrow commands. On the focused viewer, hold **Ctrl+Shift+Alt** and tap **Left/Right** to switch Spaces. Alt+Left/Right/Up still provides the original shortcuts. The Mac must have its standard Mission Control shortcuts enabled; a viewer OS can reserve some shortcuts.
- A browser cannot reliably intercept the laptop OS's reserved three-finger trackpad swipe. These buttons/shortcuts are the supported browser-only equivalent, not literal forwarding of that gesture.
- Two-finger wheel scrolling, pointer/drag/right-click, physical-key shortcuts and optional system audio are implemented. Local browser/OS-reserved shortcuts may remain reserved.
- H.264 WebCodecs is required (tested here in Chrome); audio starts only after clicking Enable audio. Safari/actual client hardware still needs acceptance testing.

## Pi CLI

Run `remote` and choose Mac, or use `remote mac`, to open the Mac Remote Desktop Next terminal menu over SSH. Use the arrow keys and Enter to start, stop, or restart the bridge. Exit returns to the Mac shell and leaves the bridge in its current state.

The canonical source is [`mac/script/pi_remote.py`](script/pi_remote.py). On the Pi, clone `https://github.com/howdynick132/remote-desktop.git` or fast-forward an existing checkout of `main` to 0.5.21 or later. From its repository root, run:

```sh
mkdir -p "$HOME/.local/bin"
if [ -f "$HOME/.local/bin/remote" ] && [ ! -e "$HOME/.local/bin/remote.before-0.5.21" ]; then
    cp -p "$HOME/.local/bin/remote" "$HOME/.local/bin/remote.before-0.5.21"
fi
install -m 755 mac/script/pi_remote.py "$HOME/.local/bin/remote.new" &&
    mv "$HOME/.local/bin/remote.new" "$HOME/.local/bin/remote"
export PATH="$HOME/.local/bin:$PATH"
```

The Pi's `remote mac` selects `mac/.venv/bin/python` from the Mac checkout and falls back to `python3`. The existing split Mac checkout already has the `mac/launch.py` entry point. A PC update is unnecessary for this fix.

```sh
remote pc                 # PC ready: immediate SSH; otherwise original WOL + 60-second SSH wait
remote mac                # No WOL; at most 10 seconds waiting for SSH, then your Mac password prompt
remote mac --wait-only    # Network reachability only; no SSH login or capture
remote iphone             # Open Phone Bridge on the Mac
remote pc --check
```

Mac SSH uses its verified public host key pinned in `~/.local/share/remotedesktop/mac_known_hosts`. No private SSH keys or Windows password were copied to the Pi.
The original Pi command is backed up as `~/.local/bin/remote.before-mac-menu-20261019`.

## Implementation

ScreenCaptureKit → hardware-only VideoToolbox H.264 (24 Mbps target, low-latency rate control, no B frames, forced IDR every 60 frames) → private-token loopback native helper → authenticated WebSocket → browser WebCodecs/canvas.
Stereo Float32 system audio is bounded to 100 ms of queued client audio. No microphone is captured.
Slow network writes are bounded and reconnect rather than accumulating an unbounded video backlog. Decoder overload drops until a new keyframe/config.
Native heartbeats keep a static, silent screen from causing repeated timeout reconnects.
Packet loss and round-trip time can add latency to the tunneled WebSocket.
An idle native capture app can remain after `--stop`; capture stops when its socket closes. The separate process-owned display helper exits and restores the normal display configuration. It does not record video in the background.

## Access key and updates

Starting needs a personal access key from Nick; without one it prints
`Missing key. Ask Nick for an access key.` Paste the key with
`remote --set-key`. See [../docs/ACCESS-KEYS.md](../docs/ACCESS-KEYS.md).

With the bridge stopped, use **Settings → Change password** for hidden entry
and confirmation. The new password applies when the next session starts. The
standalone `remote --set-password` command has the same behavior.

`remote --update` reloads the checkout's browser files in an active bridge,
keeping the same URL. Reload the viewer to use the new files. This command requires
a bridge started with live browser update support.

The menu’s Update action and `remote --upgrade` install code from GitHub. Run
`remote --check-updates` to check first. An upgrade fast-forwards `main` when
`mac/` or the shared `access/` list changed. It reports the installed version
and preserves local files. Source-only updates leave the running session
available and take effect when the bridge next starts. Updates that change
Python or native dependencies stop and resume an active bridge. The updater
runs the affected setup steps and retries incomplete steps on the next update.

```sh
git clone https://github.com/howdynick132/remote-desktop.git
cd remote-desktop/mac
```

## Build and tests

From the repository root, enter the Mac project before running setup and tests:

```sh
cd mac
/opt/homebrew/bin/brew install python@3.12
/opt/homebrew/bin/python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python script/setup.py
./script/build_and_run.sh --build-only
./script/build_and_run.sh --verify
.venv/bin/python -m unittest discover -s Tests -v
```


Run action: `./script/build_and_run.sh`. It opens the app through LaunchServices for a stable TCC identity; no raw GUI-binary launch.
Optional `--debug`, `--logs`, and `--telemetry` build/run modes provide attach/log/status instructions.
`CodecProbe` is a separate CLI target, which tests the hardware encoder without reading screen pixels or requesting privacy access.
Temporary synthetic-browser and lifecycle QA scripts/reports are kept outside the source repository. They are never used by the real launcher as a fallback desktop.

Primary API references: [ScreenCaptureKit](https://developer.apple.com/documentation/screencapturekit/capturing-screen-content-in-macos), [VideoToolbox low-latency mode](https://developer.apple.com/documentation/videotoolbox/kvtvideoencoderspecification_enablelowlatencyratecontrol).

## Required live acceptance after approval

- Start with Mac logged in; from the Pi launch the URL; visually confirm the actual desktop updates, type and drag in a harmless app.
- Verify audio and both Space directions/Mission Control on the real browser and laptop trackpad shortcuts.
- Repeat browser reload/reconnect, a helper crash/restart, an idle/silent screen, and a network dropout.
- Lock locally and verify capture/input cease; unlock locally and verify recovery. Repeat log out/in and sleep/wake.
- Verify the background process survives SSH termination and stops at 2:45 PM.
- Measure real frame cadence and input-to-photon latency on the intended remote network. Synthetic decode alone does not establish either.
