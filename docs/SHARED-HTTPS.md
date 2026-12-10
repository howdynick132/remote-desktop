# Nick's HTTPS setup

`remote --status` displays the current session URL. On Nick's network, the
router currently sends WAN TCP 443 to Mac Caddy at `192.168.1.239:8443` and
WAN TCP 8444 to PC Caddy at `192.168.1.154:8444`. Both hostnames use the
same DNS-only home IPv4 address. The Mac has portless HTTPS. The PC uses
its `:8444` backup because requests to its hostname on 443 reach Mac Caddy.

To give both machines portless HTTPS, use the Pi's TunnelRunner HAProxy
configuration. It reads the TLS server name and passes the TCP connection
to the appropriate Caddy instance. Start and verify the Pi service before
changing the router, then use these forwards.

| WAN TCP | LAN destination | Purpose |
| --- | --- | --- |
| 443 | `192.168.1.237:443` | Shared HTTPS through the Pi |
| 8444 | `192.168.1.154:8444` | PC HTTPS backup |

The Mac keeps advertising public port 443 and listens locally on TCP 8443.
Existing Mac session URLs continue to use port 443 through the Pi. Windows
`r1-` hostnames go to the PC's TCP 8444 listener. Each Caddy instance serves
its own TLS certificate for `*.personal.serverregister.link`.

The Windows launcher verifies the selected public URL from inside the LAN,
which requires NAT loopback. Windows 0.5.19 already supports the 443 probe and
8444 fallback. A new Windows session reevaluates the public URL.

`frontdoor/README.md` in the TunnelRunner checkout documents the Pi service
installer and routing. On December 10, both login pages passed through the
Pi's active service over the LAN. After editing the router, restart the Windows
bridge to register a new route and verify both public login pages. For a direct
PC-only cutover, WAN TCP 443 would go to `192.168.1.154:8444` and the Mac would
need a separate forward and a URL with its public port.
