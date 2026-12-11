REMOTE DESKTOP - WINDOWS 11 SETUP

1. Extract the entire zip into a new local folder under Downloads.
   Do not extract on top of your old installation or run it from inside the zip.
2. Sign in locally with the administrator Windows account you will use for
   remote access. Double-click setup.cmd and accept the administrator prompt.
3. Choose and confirm a NEW bridge password when asked. Input is hidden.
   Setup downloads and installs the needed dependencies; Internet is required.
   If Windows requests a restart, restart before testing remote access.
4. Open a NEW terminal or SSH connection and run remote --start from any directory.
   Double-clicking launch.cmd or running python launch.py still works too.
   Open the printed HTTPS URL. Use remote --start --serveo to select Serveo.
   Enter your new bridge password. Windows sign-in uses this PC's own account.

Requires x64 Windows 11, administrator access, and Internet access for setup
and the temporary tunnel. A display or display emulator and a working graphics
driver are needed for desktop capture. Fast streaming uses Sunshine's automatic
GPU/encoder detection; performance depends on the receiving PC. The login/lock
screen uses PreVNC. Chrome or Edge is recommended for the viewer.

Setup installs Python 3.12 x64 if needed, a private .venv and Python packages,
Microsoft Visual C++ x64 runtime, a local Caddy HTTPS listener, UltraVNC as a
manual Windows service, Sunshine/Moonlight, and the display helper. Third-party
installers/releases are SHA-256 checked. UltraVNC and signed installers also
have publisher checks. Friend PCs need the selected WAN TCP port forwarded to PC TCP 8444.
Windows defaults to port 80. Settings can choose 443 or 80. The link uses HTTPS
on either port. Start checks that the link reaches this PC's login page.
Setup does not configure SSH or Wake-on-LAN.

The PreVNC-ConsoleAgent scheduled task runs idle at logon for the account that
runs setup. Starting the bridge prepares the unlocked fast desktop and keeps
its engines and guarded remote display layout ready even with no browser open.
Clients still need the bridge password. Locking Windows, stopping the bridge,
or the daily 2:45 cutoff releases the prepared desktop. New browser media
connections still require negotiation. Set keep_fast_desktop_ready to false in
config\streaming.json for the old browser-owned preparation behavior.
Setup installs to %USERPROFILE%\remotedesktop. Keep that installed folder
in place. The extracted copy in Downloads is not needed after successful setup.
Developer Git checkouts are not relocated or replaced by this installer.

UPGRADING OR REPAIRING AN OLDER VERSION
Stop the old bridge, then close its menus (Ctrl+C in its original terminal for
a very old foreground bridge). Extract this ZIP into a NEW folder, without
copying it over the old one. Run setup.cmd from the newly extracted folder.
Setup uses the old remote command or console task to locate the installation.
It also recognizes older Remote Desktop batch launchers on PATH. Setup puts
the repaired command first on your user PATH and backs up known superseded
launchers in its command directory. It does not delete unrelated commands.
In a new SSH session, run remote --version. This ZIP should report 0.5.26.
Plain remote opens the interactive menu; Start shows this run's tunnel URL.
For routine upgrades, choose Update in the menu. Update reports the installed
version and runs setup if dependencies changed or an install was interrupted. Missing
fast desktop settings default to 1080p60. Existing VNC-only settings are kept.
There is no permanent URL in the remote command.
If it cannot find the old copy, specify its folder in PowerShell:
  .\setup.cmd -InstallRoot "C:\RemoteDesktop"

Setup replaces obsolete program files and rebuilds the app's private Python,
tunnel and video components rather than mixing old and new files. It keeps the
existing bridge/VNC passwords, preferences, pairing data and worker account.
Do not delete config or logs. Recoverable copies of replaced program files and
components stay under logs\runtime on the installing PC, outside the active
program directories. If a rebuild fails, recoverable components are put back
and the install stays pending; rerun setup to finish before starting access.
After setup, open a new terminal and run remote, or open launch.cmd in the
new profile installation. If the old install was elsewhere, its folder remains
as a recovery copy; do not launch from it. The menu opens without starting a tunnel.

The bridge password is stored on THIS PC in config\private.txt with restricted
Windows permissions. Pairing keys/certificates are generated on THIS PC under
logs\runtime. Keep this installed folder private. To share with someone else,
send the ORIGINAL zip, not a zip of your installed folder.

Launcher commands (from %USERPROFILE%\remotedesktop):
  launch.cmd              Open the normal menu
  launch.cmd --start      Start the bridge and print its URL
  launch.cmd --status     Show status
  launch.cmd --stop       Stop remote access and restore the monitor layout
  launch.cmd --restart    Restart and get a new tunnel URL
  launch.cmd --update     Push application changes while keeping the same URL
  launch.cmd --check      Check PreVNC configuration without starting access

The remote command accepts the same options from any directory. Setup adds a
per-user command directory to PATH; reconnect SSH/open a new terminal afterward.
For future updates, choose Update in the CLI, or use remote --check-updates and
remote --upgrade. NO GitHub account, token, Git installation or repo access is
required. The original ZIP contains an update-access key. Updates are encrypted
for holders of that key and authenticated with a separate pinned signing key.
Unknown signatures, damaged downloads, unsafe paths and downgrades are rejected.
Passwords and preferences are preserved. Updates that change native
dependencies require stopping the bridge; Update installs/verifies those
automatically in the same terminal, including SSH. There is no new window,
administrator prompt or manual setup rerun. Initial Windows service/driver
installation is separate; routine updates use the existing installation.
Interrupted installs retry when remote opens again. Local streaming preferences,
passwords and pairing data are preserved. Live code-only updates can retain the
existing URL. Program-file replacement has local rollback copies; an interrupted
replacement is recovered before application imports on the next launch. Very old
installs need the new original ZIP/setup once to gain this Update feature.

The Windows source repo is public. A separate public feed hosts encrypted updates
and signed metadata only, not readable source or access keys. Anyone who copies
the original ZIP/key can decrypt future updates; this is possession-based access,
not identity-based licensing. Keep the ZIP and config\update-access.json private.

Closing the menu/terminal leaves a started bridge running. Stop it from the
menu or with --stop. Each bridge automatically stops at the next 2:45 PM in
this PC's local time. Start is manual; it does not start at boot.

LIVE UPDATES

Use --update after editing the viewer, gateway, streaming logic, configuration
or native helper code (compile native changes first). The stable supervisor
keeps the tunnel and public origin running. It first starts an isolated
candidate gateway from a source snapshot; syntax/import/startup failures leave
the previous gateway untouched. On success it transfers valid login sessions
through private inherited pipes, closes the old gateway, refreshes the console
worker and promotes the candidate. The viewer automatically reloads when its
revision changes. Expect a brief video/input reconnect; this is not zero-downtime
game streaming. Login expiry/idle timers are preserved; changing the bridge
password invalidates old logins. No update control endpoint is public.

The bridge must be started once with this version to enable --update. An older
running bridge cannot be retrofitted without one initial restart; --update
refuses to stop that old process. Changes to the supervisor itself (launch.py,
background.py, live_update.py), dependencies, services, or the tunnel still
need a full restart. Full stop, daily cutoff, reboot or tunnel failure can
change the public URL. --update only preserves a still-running tunnel.

The normal unlocked-desktop profile temporarily uses one display at 1080p60
video and restores the display layout when the session ends. Physical refresh
rate and Windows DPI are preserved. Test lock -> unlock and log off -> sign in
from another device before relying on remote recovery, including with the
physical monitor off if that is how the PC will be used.

Desktop, fullscreen-game and encoded video resolutions can be separate.
For an enlarged desktop plus 1440p games on a 1080p viewer, leave width/height
and host_width/host_height at 1920/1080, and set game_width/game_height to
2560/1440 in config/streaming.json. The native guard honors a fullscreen app's
1440p output/surface request; simply entering fullscreen at 1080p does not
change resolution. It retains the game mode through menus, Task View and
Alt-Tab, and returns to 1080p when the game process closes. Two consecutive
half-second samples debounce requests. No list of game process names is used.

Sunshine GPU-scales the full game image to the 1080p stream. The viewer fits
the image with its aspect ratio kept; it does not crop the top-left corner.
Host refresh rate, Windows DPI settings and video bitrate remain unchanged.
Restart after changing configuration; game settings do not need changing
each launch. Setup reruns preserve both host_* and game_* dimensions. Omit
game_width/game_height for a fixed host resolution instead of automatic mode.

While connected, the native recovery guard also maintains the verified remote
display mode. If a game switches back to the normal desktop resolution or
reenables another screen, the guard reapplies the remote mode (normally within
about a second). It does not change Windows DPI settings, save display modes
to the registry, or restart video. Normal layout restoration still happens
when the bridge session ends. A GPU mode change can briefly pause capture;
it does not revoke an otherwise healthy lease or reset the monitor layout.

CURSOR SETTINGS

Cursor settings opens below its toolbar button. Select Hide local cursor or
Hide host cursor, or click the selected option again for neither. The host
cursor choice survives reload and reconnect in that viewer tab. Fast desktop
uses Windows Graphics Capture to exclude the system cursor when the required
capture runtime is available. The recovery desktop uses a separate pointer
channel, including on the Windows lock screen. Pointers painted by an app as
part of its window remain in the picture. Standard Windows cursor shapes
mirror to the browser when the host cursor is visible.

Fast desktop automatically requests relative mouse capture when Windows
reports a hidden cursor in a confined or fullscreen application, and releases
it when the host restores its pointer. This is a lightweight heuristic, not a
guarantee for every game. Escape remains an escape hatch. Browser security
may require a click on the game to capture again, especially after Escape;
an on-screen hint explains when this is needed. Capture mouse also works
manually. Cursor telemetry is sampled locally at 25 Hz and only changes are
sent to the active authenticated viewer; it contains no cursor coordinates.

After upgrading source, restart the bridge to activate the new Python code
and reload the viewer. An older console worker is upgraded only while idle;
an active stream is never restarted for this upgrade.

If hardware streaming cannot run on the target PC, use:
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 -PreVncOnly
This keeps login and desktop access through PreVNC. Rerun setup.cmd to install
or restore the normal fast streaming mode. Existing bridge passwords are kept.

To check the original extracted package without installing anything:
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1 -CheckOnly

PRIVACY OF THIS DISTRIBUTION

This zip contains approved application source, public configuration templates,
the noVNC browser client, public dependency/version information, and the
unmodified verified UltraVNC installer. It excludes the sender's password,
Windows credentials, private configuration, certificates, pairing keys, logs,
screenshots, display snapshots, Python environment, downloaded runtime state,
repository history, personal documentation, and device-specific test scripts.
package-manifest.json lists the included files and SHA-256 hashes.

Third-party notices are in THIRD_PARTY_NOTICES.txt and the bundled noVNC
LICENSE.txt/AUTHORS. Setup downloads upstream streaming archives with their
license files. This package does not include an existing user's runtime state.
The original installer deliberately includes a distribution update-access key,
not the sender's passwords, GitHub credentials or publisher signing key.
Temporary landscape-rescue/session helpers and all Mac code are excluded.
MICROPHONE FORWARDING (WINDOWS)
Click Microphone: Off in an active unlocked fast desktop, then allow your
browser to use the microphone. Select CABLE Output (VB-Audio Virtual Cable)
as the input in your remote game, Discord, or other app. VB-CABLE must already
be installed on the host; the bridge never changes default audio devices.
Microphone capture is off by default and stops on disconnect, recovery,
page reload/navigation, hidden tab, or permission loss. Click again to stop.
No audio is recorded to disk. The encrypted same-origin connection carries
48kHz mono PCM16 (~768 kbit/s); bounded queues discard congestion, not build lag.
Enable needs HTTPS (or localhost), microphone permission and AudioWorklet.
After updating the bridge worker, re-enable the microphone explicitly.

DISPLAY, CURSOR AND WINDOW SWITCHING
Desktop mode is enlarged 1920x1080. Ordinary fullscreen windows do not force
a resolution change. A game requesting the configured 2560x1440 surface is
shown in full, GPU-scaled into the unchanged 1920x1080 video stream. Game mode
is retained while its process is alive, including Task View, menus and Alt-Tab;
closing the game returns to the enlarged desktop. The original display layout
and refresh rate are restored when the stream lease ends. No mode is persisted.
The guard verifies output scaling; on NVIDIA it also reads the driver's scaling
state (NVAPI), because Windows' scaling flag alone may not reflect GPU scaling.
It does not alter NVIDIA settings. Game anti-cheat/process protection can prevent
retaining a process handle; in that case tracking falls back to its window.

Task View in the top bar opens Windows' Win+Tab view. Holding a visible mouse
at the top edge for three seconds also opens it, once until you leave the edge.
The gesture is disabled during browser mouse capture, dragging, loss of focus,
hidden tabs and recovery/login state. Captured game input is released before
opening Task View. Native commands require the active unlocked stream owner.

Cursor settings are mutually exclusive: neither selected, Hide local, or Hide
host. Standard cursor shapes follow the host. Browser Pointer Lock necessarily
hides the local cursor while a game captures it; returning to a visible host
menu releases it. Escape remains the safety exit and a browser may require
one click to recapture. Cursor toggles require a live ordered keyboard transport,
and captured-cursor state is shared between replacement tabs for one engine.

Cursor-status reconnects preserve the last known host capture state. Brief
host-cursor visibility flickers are filtered; a stable menu release still
unlocks normally. If the browser loses capture while the host remains captured,
mouse movement/clicks are paused until re-engagement, preventing absolute mouse
warps from spinning an in-game camera. Escape, blur and Task View still release.

Automatic connection mode falls back to encoded WebSocket after a bounded
four-second WebRTC negotiation attempt. Explicit WebRTC keeps its fifteen-second
window. A successful fallback is remembered in that tab for five minutes; it
expires or clears on a failed connection. Media modules load during native
preparation. These changes do not lower resolution, bitrate or frame-rate targets.

Encoded audio carries the configured sample clock into the decoder. Generated
audio respects output backpressure and bounds queued unplayed sound to 100ms
after a stalled sink; consumed/dropped AudioData is released. Healthy playback
keeps every sample, its original channels and sample rate. This does not claim
a measured end-to-end speaker latency on every client or network.



Share your Windows PC's public port 443 with a Mac
-------------------------------------------------
In elevated PowerShell, run .\scripts\install_frontdoor.ps1. Forward WAN
TCP 443 to this PC's LAN address on TCP 9443. Leave TCP 9444 on the LAN for
pairing. In the Windows app, select public port 443. On the Mac, use Settings
> Route through host PC. Enter this PC's LAN IPv4 address and the pairing code
from config\host-pc-pairing.txt. Keep that file private.
