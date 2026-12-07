# Nick's shared HTTPS setup

Run `remote --start` on either machine. The Mac prints
`https://<session>.personal.serverregister.link`. New Windows TunnelRunner
sessions use `https://r1-<session>.personal.serverregister.link` when the
launcher can verify its own login page through public TCP 443. Otherwise the
PC prints the verified fallback with `:8444`. `remote --status` shows the URL
for the current session.

The router forwards public TCP 443 to HAProxy on the Pi. It reads the TLS
server name from the ClientHello and passes the encrypted connection through
to Windows Caddy on TCP 8444 for the reserved `r1-` label range. Other names
and connections with no SNI go to Mac Caddy on TCP 8443. The marker carries no
identity or secret. The rest of the session label is cryptographically random.
Each Caddy presents its own certificate for `*.personal.serverregister.link`.
The router also keeps the separate TCP 8444 forward directly to the PC.

Use the current TunnelRunner checkout on the PC. The Windows launcher picks
up proof from TunnelRunner and independently checks that the selected URL
serves its login page before announcing it. Start a new session to select a
new URL after cutover. The launcher requires NAT loopback to verify its own
public URL from inside the home network.

TunnelRunner's `frontdoor/README.md` in Nick's local checkout contains the Pi
installer, verification command, router edits and rollback. The DNS-only
wildcard points to the existing home IPv4 address. The Pi can route each new
session from its name without a registration API.
