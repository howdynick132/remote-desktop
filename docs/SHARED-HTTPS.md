# Nick's HTTPS setup

The Mac uses WAN TCP 443 and the PC can use WAN TCP 80 over HTTPS. Both
hostnames use the same DNS-only home address. To enable the PC's port-80
link, add the following forward without moving either existing rule.

| WAN TCP | LAN destination | Purpose |
| --- | --- | --- |
| 443 | `192.168.1.239:8443` | Existing Mac HTTPS |
| 80 | `192.168.1.154:8444` | Additional PC HTTPS test |
| 8444 | `192.168.1.154:8444` | Existing PC HTTPS backup |

Open the PC's terminal menu, choose **Settings → Port → 80**, and start a
new session after adding the forward. Use the full `https://…:80` URL.
The launcher checks the route with a trusted HTTPS request from the PC,
which requires NAT loopback. It prints `:80` only once the public login
matches the local gateway. When that check fails, it checks the backup.
For the current session, the same hostname can be tested manually on port 80
as soon as the forward is active.

Each Caddy instance serves its own TLS certificate for
`*.personal.serverregister.link`. The Pi HAProxy service is unnecessary for
this topology. A router change to shift WAN TCP 443 to the Pi is only needed
for the separate topology in which both machines share public port 443.
