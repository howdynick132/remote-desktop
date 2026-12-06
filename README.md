# Remote Desktop

Browser remote desktop for Nick's computers, in two separate versions:

| Folder | Version | Start | Update |
| --- | --- | --- | --- |
| [`windows/`](windows/README.md) | Windows 11 PC (UltraVNC + hardware video) | `remote` | `remote --upgrade` (menu: Update) |
| [`mac/`](mac/README.md) | macOS (ScreenCaptureKit + VideoToolbox) | `python3 launch.py` | `python3 launch.py --upgrade` |

Each version's update command only follows changes in its own folder (plus the
shared revocation list in `access/`). A Mac-only change never prompts or changes
a Windows install, and the reverse.

Both versions use **TunnelRunner** (a direct-to-home `https://<random>.personal.serverregister.link`
URL, DNS-only, no Cloudflare proxy) by default and fall back to **Serveo** if
TunnelRunner can't start. Viewers only need a browser.

## Access key

Both versions refuse to start without an access key from Nick:

```
Missing key. Ask Nick for an access key. When you have one, run this app with --set-key and paste it.
```

Got a key? Run `remote --set-key` (Windows) or `python3 launch.py --set-key` (Mac)
and paste it. Keys are personal; don't share them. See
[docs/ACCESS-KEYS.md](docs/ACCESS-KEYS.md) for how keys work, how Nick issues and
revokes them, and the planned tunnel broker.

This repository is public and contains no keys, tokens, certificates or
passwords. Never commit `config/` secrets from either folder.
