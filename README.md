# Remote Desktop

Browser remote desktop for Nick's computers, in two separate versions:

| Folder | Version | Start | Update |
| --- | --- | --- | --- |
| [`windows/`](windows/README.md) | Windows 11 PC (UltraVNC + hardware video) | `remote --start` | `remote --upgrade` (menu: Update) |
| [`mac/`](mac/README.md) | macOS (ScreenCaptureKit + VideoToolbox) | `remote --start` | `remote --upgrade` |

After [Windows setup](#windows-quick-start-friends) or [installing the Mac command](mac/README.md#install-the-remote-command), run `remote --start` from any directory, including in an SSH or ShellHub terminal. From the repository root, `python launch.py --start` (Windows), `launch.cmd --start` (Windows CMD), and `python3 launch.py --start` (Mac) also work. Run `remote` on its own to open the menu in an interactive terminal.

Each version's update command only follows changes in its own folder (plus the
shared revocation list in `access/`). A Mac-only change never prompts or changes
a Windows install, and the reverse.

Both versions try **TunnelRunner** first. Its HTTPS URL is direct-to-home and DNS-only.
On Windows, Serveo requires `--serveo`. On Mac, the launcher can try Serveo if TunnelRunner is unavailable. Viewers only need a browser.

## Windows quick start (friends)

You need [Git for Windows](https://git-scm.com/download/win) and a normal Command
Prompt (not "Run as administrator"; setup asks for the one administrator approval
it needs itself).

**New install**

```
git clone https://github.com/howdynick132/remote-desktop
cd remote-desktop
setup
```

Setup installs everything, creates the `remote` command, and ends with the next
steps: open a **new** Command Prompt, run `remote --set-key` and paste the key Nick sent (or pass it on the same line: `remote --set-key RDK1....`), then `remote --start`. Open the printed URL and sign in with your **VNC
password**. That password is kept by the VNC server in `C:\ProgramData\UltraVNC`,
outside the repo folder, and it is also the web login. Setup keeps it when it
already exists, otherwise it asks you to choose one (exactly 8 characters).
Change it any time from an administrator Command Prompt with `remote --set-password`.

**Already have an older install (ZIP or pre-split clone)**

Setup finds it, keeps your VNC settings (the UltraVNC settings file is merged,
never replaced), takes over the old console task, and repoints `remote` at the new
folder. To reuse the same folder name an old ZIP install used
(`%USERPROFILE%\remotedesktop`), paste these into a normal Command Prompt, one
block at a time:

```
:: 1. Stop the old remote desktop if it is running (safe)
remote --stop
schtasks /End /TN PreVNC-ConsoleAgent

:: 2. DESTRUCTIVE: deletes the old folder and everything in it (old logs, old private.txt).
::    Your VNC password and VNC settings live in C:\ProgramData\UltraVNC and are not touched.
cd /d "%USERPROFILE%"
rmdir /s /q "%USERPROFILE%\remotedesktop"

:: 3. Clone into that same folder, then install
git clone https://github.com/howdynick132/remote-desktop "%USERPROFILE%\remotedesktop"
cd /d "%USERPROFILE%\remotedesktop"
setup
```

Older installs derived the VNC password from the bridge password in
`config\private.txt`. If you do not know your VNC password, run
`remote --set-password` from an administrator Command Prompt after setup.
Then run `remote --set-key` and `remote --start` as above.
A friend PC gets a direct URL like `https://<name>.<id>.personal.serverregister.link:8444`.
On start it checks whether TCP 8444 is reachable from the internet (your own router
forward). If not, it prints `Port 8444 isn't forwarded, trying UPnP...` and tries UPnP. If
neither works it stops with the exact fix: forward TCP 8444 to your PC's LAN IP, reserve that
IP, or turn on UPnP. If Windows asks whether to allow the app to make changes when you click Start (or after Update), click Yes so the firewall can allow port 8444. You do not need to open an administrator Command Prompt. If you click No, run Start again and click Yes.
It never switches to Serveo by itself; run `remote --start --serveo` if
you want Serveo.

**Updating later:** choose Update in the `remote` menu or run `remote --upgrade`. A Git checkout follows GitHub main. Packaged installs and clones without Git use the signed release feed.

**Repairing a Windows install:** with Git for Windows installed, paste this command into Windows PowerShell or Command Prompt.

```
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; & ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing -TimeoutSec 30 https://raw.githubusercontent.com/howdynick132/remote-desktop/main/windows/scripts/update_now.ps1).Content))"
```

The repair stops the bridge, backs up configuration to your temporary folder, resets tracked files to GitHub main, finishes setup and starts the bridge. A folder without a usable clone is converted to a fresh Git checkout. The reset replaces changes to tracked source files. If you have more than one install, run the command from the intended folder or set `RD_ROOT` to that folder.

**0.5.21** fixes `remote mac` from the Pi after the repository split. See the [Pi CLI install instructions](mac/README.md#pi-cli) and the [Windows changelog](windows/README.md#0521).

**0.5.20** displays Nick's configured TunnelRunner port in Mac links, including for an existing direct session. The Mac uses TCP 8443. The PC uses TCP 443 with TCP 8444 as a backup. See [Nick's HTTPS setup](docs/SHARED-HTTPS.md) and the [Windows changelog](windows/README.md#0520).

## Access key

Both versions refuse to start without an access key from Nick:

```
Missing key. Ask Nick for an access key. When you have one, run this app with --set-key and paste it, or pass it on the same line.
```

Got a key? Run `remote --set-key` and paste it, or pass the key on the same line. Keys are personal; don't share them. See
[docs/ACCESS-KEYS.md](docs/ACCESS-KEYS.md) for how keys work, how Nick issues and
revokes them, and the planned tunnel broker.

This repository is public and contains no keys, tokens, certificates or
passwords. Never commit `config/` secrets from either folder.
