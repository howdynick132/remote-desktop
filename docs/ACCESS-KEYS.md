# Access keys

## What a key is

A key is one line that starts with `RDK1.`. It holds a key id, the friend's
name, when it was issued and an optional expiry, signed with Nick's Ed25519
issuer key. The issuer **private** key lives only on Nick's Mac in
`~/.remote-desktop-keys/` (owner-only); the repository holds only the public
key, which can't create keys.

Both apps check the key before starting (`--start`, `--restart`, the menu's
Start, `--foreground`). `--status`, `--stop`, `--set-key` and the update
commands still work without one, so a friend can always update or stop.

| Situation | Message |
| --- | --- |
| No key | Missing key. Ask Nick for an access key. |
| Not signed by Nick, edited, or garbled | That access key is not valid. Ask Nick for an access key. |
| Past its expiry | This access key has expired. Ask Nick for an access key. |
| Revoked | This access key was revoked. Ask Nick for an access key. |
| Copy without Nick's public key | This copy is not set up for access keys yet. Ask Nick for an access key. |

The key is read from `config/access-key.txt` inside the app folder (saved by
`--set-key`, owner-only, ignored by Git) or the `REMOTE_DESKTOP_KEY`
environment variable.

## Nick: one-time setup

```sh
cd <clone of this repo>
python3 tools/rdkeys.py init
git add tools/access_core.py mac/mac_remote/access.py windows/pre_vnc/access.py access/revocations.json
git commit -m "Set access-key issuer"
```

`init` creates the issuer key in `~/.remote-desktop-keys/` and stamps its public
half into both apps. Back that folder up privately (for example an encrypted
note or password manager attachment). If it's lost, you can't revoke old keys,
and a new issuer invalidates every key you've sent.

## Nick: give a friend a key

```sh
python3 tools/rdkeys.py issue "Alex"            # never expires
python3 tools/rdkeys.py issue "Alex" --days 90  # expires in 90 days
```

It prints the key. Send it to the friend directly (text or DM, not a public
place). They run `--set-key` and paste it (the prompt is visible), or pass the key on the same line (`--set-key RDK1....`). Also issue one for yourself and set
it on your own PC and Mac before merging the gate.

## Nick: revoke a key

```sh
python3 tools/rdkeys.py list
python3 tools/rdkeys.py revoke Alex        # or the 12-character key id
python3 tools/rdkeys.py publish --push     # from an up-to-date main checkout
```

`revoke` writes a new signed `access/revocations.json` with a higher sequence
number. Once it's on `main`, every copy refuses that key on its next start: the
apps fetch the newest list from GitHub (4-second timeout), cache it, and never
accept an older or unsigned list. Offline, the cached or bundled list applies.

## Direct access with an access key

Mac and Windows can use the existing key-gated name service for per-user
DNS and certificates. The service verifies the signature, expiry, and
revocation list, then manages DNS-only records for that holder. The private
TLS key stays on the host. The browser connects directly to the host.

A valid key is sufficient for the name service. The host also needs a public
port forwarded to its local HTTPS listener. The defaults are WAN TCP 443 to
Mac TCP 8443, and WAN TCP 80 to Windows TCP 8444. Direct Start verifies the
HTTPS connection from the host, which requires router NAT loopback. Serveo
is available as the explicit alternative. See the [name service](../workers/rd-names/README.md).
