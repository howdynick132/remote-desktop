# rd-names

Cloudflare Worker that is the DNS control plane for friend remote-desktop
tunnels. It is not a traffic proxy. Remote desktop sessions never go through
Cloudflare.

Friends authenticate with a signed access key. The Worker then only upserts
that holder's DNS-only (gray-cloud) records:

- `*.<id>.personal.serverregister.link` A
- `_acme-challenge.<id>.personal.serverregister.link` TXT

It never orange-clouds a record and never edits any other name in the zone
(including `*.personal.serverregister.link`).

Public URL: `https://rd-names.howdyn132.workers.dev`

Secrets (not in git): `CF_DNS_TOKEN`, a token limited to DNS edit on the
`serverregister.link` zone. `HOLDERS` is the KV namespace for key-id to zone
assignments.
