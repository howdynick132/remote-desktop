# Nick's HTTPS setup

Both hostnames resolve directly to the home public IP. The existing router
forwards traffic as follows.

| WAN TCP | LAN destination | Public URL |
| --- | --- | --- |
| 443 | `192.168.1.239:8443` | `https://<mac-name>.personal.serverregister.link` |
| 80 | `192.168.1.154:8444` | `https://<pc-name>.personal.serverregister.link:80` |

Windows defaults to public port 80 and macOS defaults to 443. Settings can
override either default for the next session. Start uses the selected port and
checks that the HTTPS login belongs to its own gateway before showing the URL.
This startup check requires the router to support NAT loopback.

Windows still listens on TCP 8444 inside the LAN. There is no WAN forward for
8444. Keep the `https://` scheme and the `:80` suffix when opening the PC URL.
