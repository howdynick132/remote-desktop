# Remote Desktop — macOS

Separate signed-in macOS host. This project lives at `~/Projects/Remotedesktop`.
The previous tree is kept as `~/Projects/Remotedesktop-old-20261204`. The Windows
project is not modified. No boot/login automation is installed.

## Current status

Native app, hardware H.264 encoding, password-gated gateway, TunnelRunner and Serveo access, browser client, and Pi menu are built.
Screen Recording and Accessibility were approved for the signed `Mac Remote Desktop Next.app` bundle. Rebuilding or moving the app can require macOS to re-approve those permissions.
Actual Mac pixels, keyboard/mouse control, system audio, and Space switching still require live viewer verification.
Synthetic codec/browser tests are explicitly not evidence of live desktop control or WAN latency.

### Repository 0.5.21

- The checkout-root launcher, `mac/launch.py`, and the `remote` helper prefer `mac/.venv/bin/python`. They fall back to `python3` when the private Python is unavailable. The fallback still needs the packages in `mac/requirements.txt`.
- The [Pi CLI](#pi-cli) opens the Mac menu over SSH using the same interpreter paths.

## Side-by-side setup and cutover

1. Keep the original bridge open as your fallback. In System Settings → Privacy & Security → Screen & System Audio Recording (or Screen Recording), add/enable `Mac Remote Desktop Next.app` from this project's `dist` folder.
2. Under Accessibility, add/enable the same **Next** app. Enter any system password yourself in the macOS dialog; do not send it to Codex. If macOS hides or blocks the dialog in the old viewer, leave the original in place and finish approval locally.
3. When prompted to quit the app for settings to take effect, quit only **Next**, never every process named `MacRemoteHost`. Next binds only its own loopback helper port (6191); its gateway uses 6180.
4. From the repository root, run `python3 launch.py --check`. This starts the candidate helper when needed. Wait for `desktop`, `screenRecording`, `accessibility`, and `ready` all to be true.
5. Preserve the existing bridge password locally: use `install -m 600 ~/Projects/Remotedesktop-old-20261204/config/private.txt config/private.txt` from this directory, without displaying its contents. Do not copy the old helper token.
6. After approval, start Next and check actual video/audio, input, cursor options, and both Space directions in its viewer before retiring the original. Close the old viewer during the test (only one viewer should own the display at a time), but leave its gateway running for rollback. Next opens a temporary public URL. Both launchers retain the 2:45 PM cutoff.

Rebuilding the ad-hoc-signed app can invalidate a privacy grant. Approve the final bundle at its fixed path, not the CLI codec probe or an arbitrary Python executable.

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
Serveo and Cloudflare wait for the gateway login form through the public HTTPS URL before reporting Running.
The Cloudflare fallback also supports a project-only encrypted DNS lookup if the Mac's resolver rejects a fresh Quick Tunnel name. [Cloudflare DNS over HTTPS](https://developers.cloudflare.com/1.1.1.1/encryption/dns-over-https/make-api-requests/dns-json/)

Stops automatically at the next 2:45 PM in the Mac's local timezone. There is no persistence across reboot/log out.
Tunnel URLs are temporary. After a tunnel restart, use the URL from `--status`. If a tunnel exits, run `--start` to open a new one.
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

If Serveo is unavailable, use the `--cloudflare` flag for a Cloudflare Quick Tunnel.
[Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

## Direct mode setup

Follow the one-time setup in `~/Projects/TunnelRunner/README.md`. The bridge
starts a loopback gateway, waits for TunnelRunner's TLS check, and prints
TunnelRunner's advertised URL. Stop removes that session's route.

In [Nick's HTTPS setup](../docs/SHARED-HTTPS.md), the router sends WAN TCP
8443 directly to Mac Caddy. Nick's private TunnelRunner `config.json` sets
`"external_port": 8443`, so `remote --start` and `remote --status` display
`https://<name>.personal.serverregister.link:8443`. The setting defaults to
443 on macOS. Start and status can look up the latest advertised URL for an
existing direct session.

Settings shows the installed version and the public port and link for a
running session. Choose **Port** to select 443
or 80 for the next direct session. The Settings default is 443. An explicit
selection is saved locally in `config/terminal-settings.json`. Port 80 still
requires HTTPS, and the public route must forward to the existing Mac listener.
The bridge publishes the selected port only after HTTPS reaches this session's
Mac login page. If that check fails, it checks TunnelRunner's configured URL
before trying Serveo. Use **Restart** to apply the saved preference.

If TunnelRunner is missing, its token or config is missing or invalid, DNS fails its direct-to-home check, or `tunnelrunner up` fails, the launcher prints the reason and automatically tries Serveo. The `--direct` flag is still accepted as an alias for the default.

An existing session keeps its current mode when you run `--start`. Use `--restart` to retry direct mode or `--restart` with an explicit tunnel flag to switch modes. The same password, three failed attempts per visitor IP in 30 seconds, and 2:45 PM local cutoff apply.

## Browser controls

- Same dark UI and password gate as the PC; at most 3 failed logins per 30 seconds per source.
- **Cursor settings** offers neither, Hide local cursor, or Hide host cursor. Hiding the host cursor changes only its appearance in capture. Header controls and the physical Mac cursor are unaffected.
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
`mac/` or the shared `access/` list changed. It requires a clean checkout and
a stopped bridge, and reports any native rebuild or dependency setup needed.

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

Install `cloudflared` with Homebrew if you use the Cloudflare fallback.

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
