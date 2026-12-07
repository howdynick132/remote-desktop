# Nick's HTTPS setup

Run `remote --start` on either machine. The Mac prints
`https://<session>.personal.serverregister.link:8443`. New Windows TunnelRunner
sessions use `https://r1-<session>.personal.serverregister.link` when the
launcher verifies its login page through WAN TCP 443. If that check fails, it
verifies and prints the `:8444` backup URL. `remote --status` displays the
current session URL.

| WAN TCP | LAN destination | Purpose |
| --- | --- | --- |
| 443 | `192.168.1.154:8444` | PC standard HTTPS |
| 8443 | `192.168.1.239:8443` | Mac HTTPS |
| 8444 | `192.168.1.154:8444` | PC HTTPS backup |

Nick's Mac sets `"external_port": 8443` in the private
`~/Projects/TunnelRunner/config.json`. Mac Remote Desktop uses TunnelRunner's
advertised URL, including for an existing direct session. Set the value to
`443` if the Mac later serves WAN TCP 443. The Mac's Caddy listener stays on
TCP 8443 in either topology. The gateway checks the full HTTPS origin with its
port. Each Caddy presents its own certificate for
`*.personal.serverregister.link`, and the DNS-only wildcard points to the
existing home IPv4 address.

The Windows launcher verifies the selected public URL from inside the LAN,
which requires NAT loopback. Windows 0.5.19 already supports the 443 probe and
8444 fallback. A new Windows session reevaluates the public URL.

The Pi HAProxy front door is optional and currently disabled.
`frontdoor/README.md` in the TunnelRunner checkout documents its installer,
SNI routing, and cutover steps.
