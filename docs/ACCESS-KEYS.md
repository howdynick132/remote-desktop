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

## What this does and doesn't stop

The code is public, so anyone can delete the check from their own copy. The
check stops honest misuse and makes a key the normal way in. What a stripped
copy **can't** use is anything Nick controls:

- **TunnelRunner on serverregister.link.** It needs Nick's Cloudflare DNS token
  and his router, so a downloaded copy can't get a `serverregister.link` URL
  today. Friends without the broker below fall back to Serveo, which is a
  public service and doesn't depend on Nick.
- **Windows ZIP updates.** The encrypted update feed still needs the
  update-access key from Nick's original installer.

## Planned: tunnel broker (needs Nick; not built or deployed)

To give friends direct TunnelRunner URLs that only work with a valid key:

1. A small broker service, run by Nick at home (Mac or Pi), reachable at a fixed
   name such as `keys.personal.serverregister.link` through TunnelRunner.
2. A friend's app sends its key and a fresh signed challenge. The broker checks
   the signature, expiry and the same revocation list.
3. For a valid key the broker creates a DNS-only A record
   `*.<kid>.friends.serverregister.link` pointing at the friend's public IP and
   obtains a wildcard certificate for that name with DNS-01 (one CT log entry
   per friend, showing only the key id; random tunnel names stay private). It
   returns the certificate and private key over TLS.
4. The friend's TunnelRunner serves `https://<random>.<kid>.friends.serverregister.link`
   directly from their own router, never through Cloudflare's proxy.
5. Revoking deletes the DNS record, revokes the certificate with Let's Encrypt
   and refuses renewals, so a revoked or stripped copy loses the URL even
   though it can skip the local check.

What Nick would need to do: create a **second** Cloudflare API token limited to
`Zone / DNS / Edit` on serverregister.link for the broker (kept on the broker
host only, never in Git), decide where the broker runs, and approve the DNS
names. Nothing on serverregister.link, Cloudflare or the router has been
changed for this.
