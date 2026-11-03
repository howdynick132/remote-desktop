# Remote Desktop

Private Windows 11 x64 remote desktop software: password-protected browser
access, hardware-encoded 1080p60 video, audio, optional microphone forwarding,
game mouse capture, Task View, and a protected-desktop login/recovery path.

## Install

The owner must invite each friend using GitHub **Settings -> Collaborators**.
Each person uses their own GitHub account; never share an owner's GitHub token.

With [Git for Windows](https://git-scm.com/download/win) installed, open PowerShell:

```powershell
git clone https://github.com/howdynick132/remote-desktop.git
cd remote-desktop
.\setup.cmd
```

Accept the administrator prompt and choose a new bridge password. Setup downloads
and verifies pinned Python, Git (if absent), Visual C++ runtime, UltraVNC Server,
noVNC, cloudflared and streaming dependencies. It explicitly installs the server
component and verifies `winvnc.exe` and its service. No mirror/virtual-display
driver is installed by this project. Keep the folder in a permanent location.

Open a **new terminal or SSH connection**, then run from any directory:

```powershell
remote
```

The menu offers Start, Restart, Update and Close (Stop when running). Opening or
closing it does not start/stop remote access. `remote` forwards options to
`launch.py` without requiring you to change folders or activate Python.

GitHub Download ZIP supports initial setup, but automatic updates require a Git
clone. Use the clone method above for an installation friends can update.

To upgrade an older installation with the new setup, stop the bridge and close
its menus, replace the program files **in the same installation folder**, then
run `.\setup.cmd`. Setup detects existing local state without needing an update
receipt. It keeps the password, streaming preferences (including disabled
streaming), pairing data and worker permissions while refreshing components.
Do not delete `config` or `logs`, or extract into a different empty folder:
those contain that PC's settings and pairing data. A new empty folder is a new
installation, not an automatic migration from an unrelated directory.

## Update

Choose **Update** in the menu, or run:

```powershell
remote --check-updates
remote --upgrade
```

Updates authenticate through Git and only fast-forward `main`. Local source
edits, untracked files, local commits, unexpected origins or other branches are
never reset/stashed/overwritten. Passwords, local settings, pairing keys and logs
remain ignored on each PC. If SSH cannot prompt for GitHub authentication, sign
into GitHub through Git locally first, then retry the update.

Code-only updates can apply to a running bridge at its unchanged URL. Updates
changing dependencies/native components ask you to stop first. Update then
automatically installs and verifies the required packages and pinned components;
there is no need to rerun setup manually. The menu closes first to release
Windows library locks, and an installer opens (accept UAC if prompted). Reopen
`remote` when it finishes. Passwords, streaming preferences, pairing data and
existing worker permissions are preserved. If installation is interrupted or
approval is cancelled, opening `remote` again retries the pending installation
instead of starting a partially updated bridge. The first Update on an older
installation also refreshes dependencies once to establish its verified state.

`remote --update` is a separate developer command: apply code already on disk to
the current gateway without fetching from GitHub or restarting its tunnel.

## Commands and behavior

```powershell
remote --start
remote --status
remote --stop
remote --restart
remote --check
```

Remote access automatically stops at **2:45 PM PC-local time**; Windows stays on
and development/testing can continue. Normal restart/next launch creates a new
temporary tunnel URL. Live code-only updates preserve the current URL.

The logon console worker remains idle until authenticated streaming is requested.
Temporary display changes preserve refresh rates and Windows DPI, with independent
native recovery. A game's 1440p image is scaled into the stream, not cropped;
saved game settings are untouched. Each PC/browser/network needs acceptance QA.

Cursor settings supports neither option, Hide local, or Hide host. Escape is the
safety exit and a click can recapture. Brief cursor-status disconnects do not
unlock a game; unsafe movement is blocked if client capture is lost while the
host remains captured. Task View is available from the toolbar or a three-second
visible, uncaptured mouse hold at the top edge.

## Privacy

UltraVNC and the gateway bind to loopback. A tunnel URL is not authentication;
retain the password gate. Secrets are generated locally and restricted with
Windows ACLs. Never ZIP/upload an installed folder.

This repository contains source and public dependency pins, not downloaded
executables, credentials, private settings, runtime snapshots or logs. Dependency
licenses remain with their runtimes; see
[third-party notices](docs/PORTABLE_THIRD_PARTY_NOTICES.txt).

## Development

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
The existing separate Mac bridge is not changed by this Windows repository.
