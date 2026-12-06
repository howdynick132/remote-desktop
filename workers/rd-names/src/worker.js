/**
 * rd-names: control-plane DNS for friend remote-desktop tunnels.
 * Verifies a signed access key, then only upserts that holder's
 * DNS-only (gray-cloud) A record and ACME TXT record. No traffic proxy.
 */
const ISSUER_PUBLIC_KEY_HEX =
  "72e23662395d33d7f6a9818d6f1c026941d3570bf4bd4ff65aff377d4a6daa53";
const PARENT = "personal.serverregister.link";
const REVOCATION_URL =
  "https://raw.githubusercontent.com/howdynick132/remote-desktop/main/access/revocations.json";
const ID_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789";
const ID_LENGTH = 8;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return json({ ok: true, service: "rd-names" });
    }
    if (request.method !== "POST") {
      return json({ error: "Method not allowed" }, 405);
    }
    let claims;
    try {
      claims = await authorize(request, env);
    } catch (err) {
      return json({ error: err.message || "Unauthorized" }, 401);
    }
    const holder = await ensureHolder(env, claims);
    if (url.pathname === "/v1/register") {
      return json({ id: holder.id, zone: `*.${holder.id}.${PARENT}` });
    }
    if (url.pathname === "/v1/records") {
      let body;
      try {
        body = await request.json();
      } catch {
        return json({ error: "Invalid JSON" }, 400);
      }
      try {
        return json(await upsertRecord(env, holder, body));
      } catch (err) {
        return json({ error: err.message || "DNS update failed" }, err.status || 400);
      }
    }
    return json({ error: "Not found" }, 404);
  },
};

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

function fail(message, status) {
  const error = new Error(message);
  error.status = status;
  return error;
}

function b64url(text) {
  const padded = text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function hexToBytes(hex) {
  const bytes = new Uint8Array(hex.length / 2);
  for (let i = 0; i < bytes.length; i++) bytes[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return bytes;
}

export function normalizeKey(text) {
  return [...(text || "")].filter((ch) => ch >= " " && ch !== "\x7f").join("").replace(/\s+/g, "");
}

export async function parseKey(text, now = Date.now() / 1000) {
  const raw = normalizeKey(text);
  const parts = raw.split(".");
  if (parts.length !== 3 || parts[0] !== "RDK1") {
    throw new Error("That access key is not valid.");
  }
  const body = b64url(parts[1]);
  const signature = b64url(parts[2]);
  const key = await crypto.subtle.importKey("raw", hexToBytes(ISSUER_PUBLIC_KEY_HEX), "Ed25519", false, ["verify"]);
  const ok = await crypto.subtle.verify("Ed25519", key, signature, body);
  if (!ok) throw new Error("That access key is not valid.");
  let claims;
  try {
    claims = JSON.parse(new TextDecoder().decode(body));
  } catch {
    throw new Error("That access key is not valid.");
  }
  if (!claims || claims.v !== 1 || !claims.kid) throw new Error("That access key is not valid.");
  if (claims.exp != null && now > claims.exp) throw new Error("This access key has expired.");
  return claims;
}

async function newestRevocations(env) {
  const cached = await env.HOLDERS.get("revocations", { type: "json" });
  try {
    const response = await fetch(REVOCATION_URL, { cf: { cacheTtl: 60 } });
    if (!response.ok) throw new Error("revocation fetch failed");
    const online = await response.json();
    const seq = Number(online.seq) || 0;
    if (!cached || seq >= (Number(cached.seq) || 0)) {
      await env.HOLDERS.put("revocations", JSON.stringify(online));
      return new Set(online.revoked || []);
    }
  } catch {
    /* use cache */
  }
  return new Set((cached && cached.revoked) || []);
}

async function authorize(request, env) {
  const header = request.headers.get("authorization") || "";
  const prefix = "Bearer ";
  if (!header.startsWith(prefix)) throw new Error("Missing access key.");
  const claims = await parseKey(header.slice(prefix.length));
  const revoked = await newestRevocations(env);
  if (revoked.has(claims.kid)) throw new Error("This access key was revoked.");
  return claims;
}

function randomId() {
  const bytes = new Uint8Array(ID_LENGTH);
  crypto.getRandomValues(bytes);
  return [...bytes].map((b) => ID_ALPHABET[b % ID_ALPHABET.length]).join("");
}

async function ensureHolder(env, claims) {
  const existing = await env.HOLDERS.get(`kid:${claims.kid}`, { type: "json" });
  if (existing && existing.id) return existing;
  for (let attempt = 0; attempt < 8; attempt++) {
    const id = randomId();
    const taken = await env.HOLDERS.get(`id:${id}`);
    if (taken) continue;
    const holder = { id, kid: claims.kid, sub: claims.sub || "", created: Math.floor(Date.now() / 1000) };
    await env.HOLDERS.put(`id:${id}`, claims.kid);
    await env.HOLDERS.put(`kid:${claims.kid}`, JSON.stringify(holder));
    return holder;
  }
  throw fail("Could not allocate a DNS name.", 500);
}

function isPublicIPv4(value) {
  const parts = String(value).split(".");
  if (parts.length !== 4 || parts.some((p) => !/^\d{1,3}$/.test(p) || Number(p) > 255)) return false;
  const n = parts.map(Number);
  if (n[0] === 0 || n[0] === 10 || n[0] === 127 || n[0] >= 224) return false;
  if (n[0] === 169 && n[1] === 254) return false;
  if (n[0] === 172 && n[1] >= 16 && n[1] <= 31) return false;
  if (n[0] === 192 && n[1] === 168) return false;
  if (n[0] === 100 && n[1] >= 64 && n[1] <= 127) return false;
  return true;
}

function allowedRecord(holder, type, name) {
  const zoneA = `*.${holder.id}.${PARENT}`;
  const zoneTxt = `_acme-challenge.${holder.id}.${PARENT}`;
  if (type === "A" && (name === "*" || name === zoneA || name === `*.${holder.id}`)) return zoneA;
  if (type === "TXT" && (name === "_acme-challenge" || name === zoneTxt || name === `_acme-challenge.${holder.id}`)) {
    return zoneTxt;
  }
  return null;
}

async function cf(env, method, path, body) {
  const token = env.CF_DNS_TOKEN;
  if (!token) throw fail("Name service is not configured.", 500);
  const response = await fetch(`https://api.cloudflare.com/client/v4${path}`, {
    method,
    headers: {
      authorization: `Bearer ${token}`,
      "content-type": "application/json",
    },
    body: body == null ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.success === false) {
    const message = (data.errors && data.errors[0] && data.errors[0].message) || `Cloudflare DNS ${response.status}`;
    throw fail(message, 502);
  }
  return data.result;
}

async function upsertRecord(env, holder, body) {
  const type = String(body.type || "").toUpperCase();
  const fqdn = allowedRecord(holder, type, String(body.name || ""));
  if (!fqdn) throw fail("That record is not allowed for this access key.", 403);
  const zoneId = env.ZONE_ID;
  if (body.content == null || body.content === "") {
    if (type !== "TXT") throw fail("Only the ACME TXT record can be removed.", 403);
    const existing = await cf(env, "GET", `/zones/${zoneId}/dns_records?type=TXT&name=${encodeURIComponent(fqdn)}`);
    for (const record of existing || []) {
      await cf(env, "DELETE", `/zones/${zoneId}/dns_records/${record.id}`);
    }
    return { type, name: fqdn, deleted: true };
  }
  if (type === "A") {
    if (!isPublicIPv4(body.content)) throw fail("A records must be a public IPv4 address.", 400);
  } else if (type === "TXT") {
    const text = String(body.content);
    if (!text || text.length > 255 || /[\x00-\x1f\x7f]/.test(text)) throw fail("Invalid TXT value.", 400);
  } else {
    throw fail("Only A and TXT records are allowed.", 403);
  }
  const existing = await cf(
    env,
    "GET",
    `/zones/${zoneId}/dns_records?type=${type}&name=${encodeURIComponent(fqdn)}`,
  );
  const payload = { type, name: fqdn, content: String(body.content), ttl: 60, proxied: false };
  if (existing && existing.length) {
    const updated = await cf(env, "PATCH", `/zones/${zoneId}/dns_records/${existing[0].id}`, payload);
    if (updated.proxied) throw fail("Refusing to leave a proxied DNS record.", 500);
    return { type, name: fqdn, updated: true };
  }
  const created = await cf(env, "POST", `/zones/${zoneId}/dns_records`, payload);
  if (created.proxied) {
    try {
      await cf(env, "PATCH", `/zones/${zoneId}/dns_records/${created.id}`, { proxied: false });
    } catch {
      await cf(env, "DELETE", `/zones/${zoneId}/dns_records/${created.id}`);
      throw fail("Refusing to leave a proxied DNS record.", 500);
    }
  }
  return { type, name: fqdn, created: true };
}
