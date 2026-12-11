# Remote Desktop

Windows 11 x64 remote desktop software: password-protected browser
access, hardware-encoded 1080p60 video, audio, optional microphone forwarding,
game mouse capture, Task View, and a protected-desktop login/recovery path.

### 0.5.24

- Settings shows the installed version and the actual public port and link for a running session, including when the session uses the backup port.

### 0.5.23

- Settings lets you choose TunnelRunner's preferred public HTTPS port, 443 or 80, for the next session. The launcher keeps the verified HTTPS backup when the preferred path is unavailable.
- The Settings password action uses the same hidden prompt and UltraVNC storage as `remote --set-password`. Stop the bridge and open an administrator terminal to change the password.

### 0.5.22

- The terminal menu shows actions in one row, announces available updates, and keeps update progress on the same screen.
- Detached workers keep their consoles hidden. Startup can recover a stale TunnelRunner route owned by the installation.
- Diagnostics show the capture task's status when the system's default PowerShell policy blocks script files.

### 0.5.21

- The Pi CLI can open the Mac menu after the repository split. See the [Pi CLI install instructions](../mac/README.md#pi-cli).

### 0.5.20

- Mac Remote Desktop uses TunnelRunner's configured public HTTPS URL when displaying new and existing direct sessions.

### 0.5.19

- Nick's TunnelRunner sessions use standard HTTPS on TCP 443 after the launcher verifies the session's login page. The existing TCP 8444 listener stays available as a fallback.
- New session names use a reserved routing prefix and a cryptographically random suffix. The shared TCP proxy lets the PC and Mac keep their own TLS certificates.

### 0.5.18

- Restored `python launch.py` and `launch.cmd` at the Git checkout root. Both use the private Windows Python environment and forward arguments and exit codes.
- Documented `remote --start` from any directory in Command Prompt, PowerShell, SSH and ShellHub. TunnelRunner is the default, with Serveo available explicitly through `--serveo`.

### 0.5.17

- Update verifies and repairs the Windows installation for Git checkouts and signed releases. Start checks the installation and provisions missing components before opening the bridge.
- Fresh installations get fast desktop enabled with the 1080p60 profile. The viewer shows fast desktop preparation when the engine is available.
- Repairs keep explicit VNC-only settings, access keys, passwords and pairing. Update checks that the interactive console task belongs to the current Windows account and installation.

### 0.5.16

- The viewer waits for a visible VNC image before showing Connected. It displays capture, encoder, pairing, and UltraVNC errors or a first-frame timeout when video fails, and falls back to VNC when fast video fails.
- `remote --status` includes video errors. Run `remote --diagnose` in the Windows account that runs Remote Desktop for a shareable report with GPU, installed components, console task, UltraVNC service, and recognized video errors.
- The README repair command restores missing fast desktop components and tries to repair the console task for the current installation. An explicit `"enabled": false` remains a VNC-only preference.

### 0.5.15

- Setup and Git repair rebuild a missing or broken private Python environment using a verified Python 3.12 x64 installation.
- Repair keeps the existing access key. If the key is missing after an interrupted repair, it restores missing settings from the newest repair backup with a key.
- Moving an install carries its access key forward. Repair can use the current install folder instead of an old shortcut and reports bridge startup failures.

### 0.5.14

- Git installs update directly from GitHub main, including clones created by elevated setup and clones with tracked files changed by a previous updater. Update backs up configuration, resets tracked files, and finishes dependency setup before restarting a previously running bridge.
- The one-time repair command in the root README runs in Windows PowerShell 5.1 and preserves local settings and the access key.

### 0.5.13

- Update works on every install (ZIP, copied folder, old version, Git clone), with no git needed. It verifies the signed release, replaces program files, keeps `config\`, runs the dependency/Caddy/firewall step, and restarts the bridge if the release needs that. Releases are also published as a plain signed package (`RemoteDesktop-update.zip`).
- `windows/scripts/update_now.ps1` is the one-time repair command for installs whose own updater is too old.

### 0.5.12

- If the Windows Firewall rule for TCP 8444 is missing when you click Start, Windows asks once whether to allow the change. Click Yes; the helper adds the rule and closes. No admin Command Prompt is needed. If you click No, Start tells you to run it again and click Yes. There is no prompt when the rule already exists.
- The same prompt is used after Update, instead of asking you to rerun as administrator.

### 0.5.11

- Update (`remote --upgrade`) now installs Caddy, so existing installs can use the direct friend tunnel.

### 0.5.10

- Friend PCs use a direct `*.<id>.personal.serverregister.link:8444` URL with their own Let's Encrypt wildcard certificate.
- A name service (`rd-names`) sets only that holder's DNS-only A and ACME TXT records after a valid access key.
- If TCP 8444 is not reachable, the app tries UPnP, then stops with the port and LAN IP to forward. It never falls back to Serveo on its own; use `remote --start --serveo` to opt in.
- `--set-key` accepts the key on the same line, uses a visible prompt, and strips pasted control characters.

### 0.5.3

- Bound decoded-video output to one in-flight and one newest pending frame;
  close retired frames instead of accumulating writer promises/GPU resources.
- Treat frozen/reset upstream timestamps as unknown, never as proof of growing
  network/video latency. Includes all 0.5.2 input and diagnostic improvements.

### 0.5.2

- Reliable click positioning, precise small relative mouse movement and
  latest-position-only recovery after input congestion.
- Avoid false automatic mouse capture when a normal maximized app hides its
  typing cursor; keep explicit game confinement and manual capture available.
- Bound stats listener/polling work and show recent RTT, jitter-buffer, decode,
  loss, frame-age and scheduling signals in Stats. Diagnostics exclude content,
  addresses and raw input. A bounded coarse owner-only heartbeat summary is saved
  locally for later diagnosis; signals are not automatic root-cause verdicts.
- [Performance investigation, priorities and test gates](docs/PERFORMANCE_PLAN.md).

### 0.5.1

- Recognize oversized game startup windows even when taskbar/chrome makes them
  shorter than the native game mode (including Fortnite at 2560x1380).
  Ordinary 1080p fullscreen apps and normal captioned windows stay unchanged.
- Includes controller forwarding and the already-staged warm-host reconnect
  improvements; video quality and the 2:45 PM cutoff are unchanged.

## Install

**Friends: clone and run `setup`.** From the repository root, in a normal Command
Prompt: `git clone https://github.com/howdynick132/remote-desktop`, `cd remote-desktop`,
`setup`. Exact steps (including replacing an older install in its old folder) are
in the [repository README](../README.md#windows-quick-start-friends). The login
password is the VNC password, which UltraVNC stores in `C:\ProgramData\UltraVNC`
outside the folder; `remote --set-password` (administrator) changes it.
Older ZIP-based installation notes follow.

Friends install from the **original RemoteDesktop-Windows11.zip supplied by the
owner**. Extract it into a new local folder (Downloads is fine), run `setup.cmd`, accept UAC
and choose a bridge password. No GitHub account, Git installation, token or repo
access is required for ZIP installs or their updates. The installed app lives in
`%USERPROFILE%\remotedesktop`, not in Downloads. Developer checkouts stay in place.

Developer/source installations remain separate:

With [Git for Windows](https://git-scm.com/download/win) installed, open PowerShell:

```powershell
git clone https://github.com/howdynick132/remote-desktop.git
cd remote-desktop\windows
.\setup.cmd
```

Accept the administrator prompt and choose a new bridge password. Setup downloads
and verifies pinned Python, Visual C++ runtime, UltraVNC Server,
noVNC, Caddy, and streaming dependencies. It explicitly installs the server
component and verifies `winvnc.exe` and its service. No mirror/virtual-display
driver is installed by this project. Keep the folder in a permanent location.
Git is needed only for developer checkouts, not friends' ZIP installations.

Open a **new terminal or SSH connection**, then run from any directory:

```powershell
remote
```

The menu offers Start, Restart, Update, Settings and Exit (Stop when running). Opening or
closing it does not start/stop remote access. `remote` forwards options to
`launch.py` without requiring you to change folders or activate Python.

Use the owner's prepared installer, not GitHub's automatic "Source code ZIP":
only the original installer includes the update-access key. Never redistribute
an installed folder or the publisher's private key.

To upgrade an older installation, stop the bridge and close its menus, then run
the new original ZIP's `setup.cmd`. Setup detects the old folder through the
installed `remote` command or console task. If it was elsewhere, setup imports
its preferences into the profile installation and leaves the old folder as a backup.
Setup checks recognized batch launchers on PATH, repairs the per-user command,
and checks which executable will win in a fresh shell. Open a new SSH session
and use `remote --version` to verify which installation is running. The menu
reads the URL from the live supervisor; it never reuses a URL from a previous log.
For an undetectable legacy copy, extract into a new folder and pass
`setup.ps1 -InstallRoot "C:\RemoteDesktop"`. It detects local state without an update
receipt. It keeps the password, streaming preferences (including disabled
streaming), pairing data and worker permissions while refreshing components.
Do not delete `config` or `logs`: they contain that PC's settings and pairing
data. Arbitrary unrelated folders are never scanned, moved or deleted.

## Access key

The bridge won't start without a personal access key from Nick. It prints
`Missing key. Ask Nick for an access key.` Paste the key Nick sends (the prompt is visible), or pass it on the same line:

```powershell
remote --set-key
remote --set-key RDK1....
```

See [../docs/ACCESS-KEYS.md](../docs/ACCESS-KEYS.md).

## Update

Choose **Update** in the menu, or run:

```powershell
remote --check-updates
remote --upgrade
```

Git checkouts fetch GitHub main and fast-forward. Git keeps local files and
refuses conflicting changes. The updater reports the installed version and runs
dependency setup only when dependency inputs changed or a previous setup was
interrupted.

Packaged installs use the signed release feed. A pinned RSA-PSS signature
authenticates the manifest, which pins the package's SHA-256. Interrupted file
replacement rolls back on the next launch. Update retries incomplete dependency
setup. The app retains passwords, preferences and access keys. A release that
changes files in use stops and restarts the bridge during Update.

`remote --update` is a separate developer command: apply code already on disk to
the current gateway without fetching from GitHub or restarting its tunnel.

## Commands and behavior

After setup, open a new terminal or SSH/ShellHub session so it picks up the user
PATH. Run `remote --start` from any directory. `where.exe remote` should find
`%LOCALAPPDATA%\RemoteDesktop\bin\remote.cmd`. From the Git checkout root you
can also use `python launch.py --start` or `launch.cmd --start` in CMD
(`.\launch.cmd --start` in PowerShell). Run `remote` by itself for the menu.

```powershell
remote --start
remote --status
remote --stop
remote --restart
remote --start --direct
remote --start --serveo
remote --check
```

Windows uses a configured TunnelRunner checkout when present. Git and ZIP
installs can also use their per-key DNS registration and local Caddy listener. Both Windows paths default to HTTPS on public port 80. Settings lets you
select public port 443 or 80 and shows the installed version and current link.

Forward the selected WAN TCP port to this PC’s HTTPS listener on TCP 8444.
The bridge confirms that the selected public URL reaches its own password form.
If this fails, the error identifies the selected port and the failed check. A
router without NAT loopback can prevent the host from verifying a public link.
Use the full `https://…:80` address when port 80 is selected. Running Start again
shows the active URL.

Serveo is available explicitly with `remote --start --serveo` and needs the
Windows OpenSSH Client. A first visit may show Serveo’s Continue page.

Remote access automatically stops at **2:45 PM PC-local time**; Windows stays on
and development/testing can continue. Normal restart/next launch creates a new
temporary tunnel URL. Live code-only updates preserve the current URL.

The logon console worker remains idle until the bridge launcher is running.
While Windows is unlocked the launcher prepares the fast desktop once, even
before a browser connects, and keeps its engine processes and guarded display
layout ready across client disconnects. Only the authenticated current viewer
can open input/media/microphone channels. Expired viewers lose those channels,
not the bridge's preparation. Windows locking, a real engine/worker failure,
launcher exit and the 2:45 cutoff still release the display and engines. Unlock
or a recovered engine triggers background preparation again with bounded retries.
This means the remote single-screen layout stays active while the launcher runs,
including with no browser open. Set `keep_fast_desktop_ready` to `false` in
`config/streaming.json` for the old browser-owned lifetime instead.

Fresh browser media/ICE/decoder negotiation is still required; there is no dummy
viewer continuously encoding video in the background. Preparation is removed
from warm reconnects, not the network handshake. A working WebSocket fallback
hint survives established-session disconnects and is refreshed during actual
frame presentation; failed new attempts invalidate it so WebRTC can be retried.
Temporary display changes preserve refresh rates and Windows DPI, with independent
native recovery. A game's 1440p image is scaled into the stream, not cropped;
saved game settings are untouched. Each PC/browser/network needs acceptance QA.

Cursor settings supports neither option, Hide local, or Hide host. Escape is the
safety exit and a click can recapture. Brief cursor-status disconnects do not
unlock a game; unsafe movement is blocked if client capture is lost while the
host remains captured. Task View is available in browser Settings or from a
three-second uncaptured mouse hold at the top edge with Settings closed.

The Windows browser viewer stays in its authenticated tab. This preserves the
active renderer lease, the history-backed Hide host cursor choice, and
fullscreen Keyboard Lock where the browser supports it. Settings and
Reconnect are available from the same tab. In fullscreen, use the Settings
button or Ctrl+Shift+Space. Ctrl+Tab also opens Settings when Keyboard Lock
is granted. In windowed mode, use the Settings button.

### Controllers (PC host)

Connect an Xbox, PlayStation, or other browser-standard gamepad to the **client**
device. Open the fast desktop in an HTTPS browser tab and press a controller
button once so the browser exposes it. Browser Settings reports the connection.
Rocket League sees a virtual Xbox 360 controller with the normal ABXY layout,
both sticks and analog triggers. No game settings or keyboard bindings change.
Keep the tab focused; switching away releases/removes the virtual controller,
and returning reconnects it. A controller already connected before loading the
page is detected too. Up to four standard controllers are forwarded. Rumble,
gyro, touchpads and nonstandard/raw controller mappings are not forwarded.

Setup/Update installs the hash-pinned, publisher-signed ViGEmBus dependency with
administrator approval, unless PreVNC-only/provision-only mode was requested.
An existing healthy driver is reused. No automatic reboot occurs; setup reports
when Windows needs one. ViGEmBus is the free, end-of-life Xbox/DS4 backend still
supported by the pinned Sunshine release; a paid Virtual HID license is not
required or installed. The separate Mac host implementation is unchanged.

## Share WAN TCP 443 with a Mac

On the Windows PC, finish the normal Remote Desktop setup. From elevated
PowerShell in the Windows app folder, run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_frontdoor.ps1
```

The script installs a separate task that starts immediately and at Windows
startup. The task listens on TCP **9443** for HTTPS and TCP **9444** for LAN
pairing. The Windows HTTPS backend still listens on **8444** by default. Use
`-BackendPort` with the installer if you configured a different backend port.
For a PC using TunnelRunner outside the packaged app, pass the full Windows
Python executable path with `-PythonPath`.

Reserve both LAN addresses in the router. Forward **WAN TCP 443** to the
Windows PC's LAN address on TCP **9443**. Select **443** under the Windows
app's public-port setting. The pairing port is for the LAN only.

Open `config/host-pc-pairing.txt` privately on the Windows PC. On the Mac,
enter the PC's LAN IPv4 address and that pairing code in **Settings → Route
through host PC**. Save it and use **Start** for the next Mac session. The
Mac registers its active hostname and its local TLS port. The Windows task
forwards those connections to the Mac without decrypting them. Other HTTPS
connections in the Remote Desktop DNS namespace go to the Windows backend.
Install this opt-in component only on a PC that shares WAN 443 with a Mac.
A PC using its own direct WAN 443 forward needs no pairing or additional task.

Use `.\scripts\install_frontdoor.ps1 -Remove` to remove the task and its
firewall rules. For routine updates, rerun the installer to restart the task
and pick up updated code. Keep the pairing file private. To rotate its code,
remove the task, delete the file and reinstall, then pair the Mac again.

## Privacy

The Windows source repository is public and can be cloned over HTTPS without
GitHub sign-in, including from a Windows SSH session. The separate public
`remote-desktop-updates` repository contains only encrypted update payloads and
signed metadata, never a plaintext installer, source tree, update-access key,
publisher signing secret or GitHub token. Possession of the original ZIP/key is
the update entitlement; it is not identity-based licensing and recipients can
copy that key. Keep original installers and `config/update-access.json` private.
Software delivered to a recipient can be inspected; repository privacy is not
a guarantee of client-side code secrecy.

UltraVNC and the gateway bind to loopback. A tunnel URL is not authentication;
retain the password gate. Secrets are generated locally and restricted with
Windows ACLs. Never ZIP/upload an installed folder.

This repository contains source and public dependency pins, not downloaded
executables, credentials, private settings, runtime snapshots or logs. Dependency
licenses remain with their runtimes; see
[third-party notices](docs/PORTABLE_THIRD_PARTY_NOTICES.txt).

## Development

Owner release publishing: keep `config/publisher.private.json` backed up privately
and out of Git. It contains the signing secret and distribution access key.
`scripts/prepare_release.py` builds the original installer, encrypted update and
signed metadata under `dist/release`. Commit and push verified source; after CI
passes, use `scripts/publish_release.py` (first run: `--create-feed`). It uploads
only the `.enc` package and signed metadata to the public feed. The original
keyed ZIP is kept locally for private distribution; never publish it or the
plaintext `RemoteDesktop-update.zip`. Publishing a stable release, not each experimental commit,
makes an update available to friends.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\build_distribution.py
git add <changed-source-files>
git commit -m "Describe the change"
git push origin main
```

The distribution builder uses an explicit allowlist and checks archive hashes,
local secret exclusion and ZIP CRCs. `dist/` is ignored. GitHub CI checks Python,
setup syntax/orchestration and update behavior without enabling remote access or
changing its display. Real game, protected-desktop and speaker-level audio-sync
tests remain separate from these isolated checks.

Latency recovery keeps normal frame and audio quality settings unchanged. Stale
pointer motion is disposable during transport congestion; key/button releases,
scroll and controller input are not discarded by that pressure limiter. Decoder
bursts draw the newest frame instead of repainting every obsolete frame. Retired
WebSocket receivers are removed on transport teardown, and private key/clipboard
data is not logged. These safeguards cannot cancel bytes already in TCP or prove
that a particular network path is healthy. Latency regressions exercise controlled
stalls and reconnect cycles without injecting input into the host desktop.

Supported setup: **Windows 11 x64**, internet access and administrator approval.
Windows on ARM is explicitly refused rather than claimed supported. Antivirus,
UAC, GPU/driver support and third-party outages can still prevent setup; failures
stop with an actionable message and must not be represented as universal success.
The existing separate Mac bridge is not changed by this Windows repository.
