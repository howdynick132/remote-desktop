"""Remote Desktop access keys: signed per-person keys that only Nick can issue.

This file is copied verbatim into mac/mac_remote/access.py and
windows/pre_vnc/access.py (tests check the copies stay identical). It uses only
the Python standard library so it works on the Mac's system Python and on
Windows without new dependencies.

Key format (one line, safe to paste into a chat):

    RDK1.<base64url(JSON claims)>.<base64url(Ed25519 signature)>

Claims: {"v": 1, "kid": "<12 hex>", "sub": "<friend name>", "iat": <unix>,
"exp": <unix or null>}. Only the holder of Nick's issuer private key (kept
outside this repository, see tools/rdkeys.py) can produce a valid signature.

Revocations are a signed list of key ids published at access/revocations.json
in the repository. The app checks the newest list it can get: the online copy,
its cached copy, or one bundled next to the checkout. A list with a lower
sequence number never replaces a newer one, so an old list cannot un-revoke.

Honest limit: this source is public. Anyone can delete this check from their
own copy. The check is the front door; the enforcement that a stripped copy
cannot bypass is the tunnel broker described in docs/ACCESS-KEYS.md, which will
only hand out serverregister.link names and certificates for valid keys.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import time
import urllib.request

# Nick's issuer public key (32 bytes, hex). Set by `python3 tools/rdkeys.py init`.
# Public keys are safe to publish; the matching private key never enters Git.
ISSUER_PUBLIC_KEY = '72e23662395d33d7f6a9818d6f1c026941d3570bf4bd4ff65aff377d4a6daa53'

KEY_PREFIX = 'RDK1'
KEY_ENV = 'REMOTE_DESKTOP_KEY'
KEY_FILE = 'config/access-key.txt'
REVOCATION_CACHE = 'config/access-revocations.json'
REVOCATION_URL = ('https://raw.githubusercontent.com/howdynick132/remote-desktop/'
                  'main/access/revocations.json')
ASK = 'Ask Nick for an access key.'
MISSING = 'Missing key. ' + ASK
SET_KEY_HINT = 'When you have one, run this app with --set-key and paste it, or pass it on the same line.'


class AccessError(RuntimeError):
    """The app must refuse to start. The message is safe to show the user."""


INVALID = 'That access key is not valid. Check you copied the whole RDK1. line. ' + ASK


# ---------------------------------------------------------------- Ed25519 ----
# Compact RFC 8032 implementation (sign + verify). Verified against the RFC's
# test vectors in the tests. Not constant time; signing only runs on Nick's Mac.
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _inv(x):
    return pow(x, _P - 2, _P)


def _recover_x(y, sign):
    if y >= _P:
        return None
    x2 = (y * y - 1) * _inv(_D * y * y + 1)
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _I % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * _inv(5) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)
_ZERO = (0, 1, 1, 0)


def _add(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    Dd = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, Dd - C, Dd + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _mul(s, point):
    q = _ZERO
    while s > 0:
        if s & 1:
            q = _add(q, point)
        point = _add(point, point)
        s >>= 1
    return q


def _equal(a, b):
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _compress(point):
    zinv = _inv(point[2])
    x, y = point[0] * zinv % _P, point[1] * zinv % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, 'little')


def _decompress(data):
    if len(data) != 32:
        return None
    y = int.from_bytes(data, 'little')
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


def _h(*parts):
    return int.from_bytes(hashlib.sha512(b''.join(parts)).digest(), 'little')


def _expand(seed):
    if len(seed) != 32:
        raise ValueError('Ed25519 seed must be 32 bytes')
    digest = hashlib.sha512(seed).digest()
    a = int.from_bytes(digest[:32], 'little')
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, digest[32:]


def public_key(seed: bytes) -> bytes:
    return _compress(_mul(_expand(seed)[0], _G))


def sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _expand(seed)
    pub = _compress(_mul(a, _G))
    r = _h(prefix, message) % _L
    R = _compress(_mul(r, _G))
    s = (r + _h(R, pub, message) * a) % _L
    return R + int.to_bytes(s, 32, 'little')


def verify(public: bytes, message: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    A = _decompress(public)
    R = _decompress(signature[:32])
    if A is None or R is None:
        return False
    s = int.from_bytes(signature[32:], 'little')
    if s >= _L:
        return False
    k = _h(signature[:32], public, message) % _L
    return _equal(_mul(s, _G), _add(R, _mul(k, A)))


# ------------------------------------------------------------ key format ----
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def issue_key(seed: bytes, claims: dict) -> str:
    body = json.dumps(claims, separators=(',', ':'), sort_keys=True).encode()
    return '.'.join((KEY_PREFIX, _b64(body), _b64(sign(seed, body))))


def _issuer(issuer):
    value = ISSUER_PUBLIC_KEY if issuer is None else issuer
    if not value:
        raise AccessError('This copy is not set up for access keys yet. ' + ASK)
    return bytes.fromhex(value) if isinstance(value, str) else value


def normalize_key(text: str) -> str:
    """Strip whitespace and control characters from a pasted or typed key.

    Hidden Windows console paste (Ctrl+V) can insert a SYN character (\\x16)
    or other controls; those must not be part of the key.
    """
    printable = ''.join(ch for ch in (text or '') if ch.isprintable())
    return ''.join(printable.split())


def parse_key(text: str, *, issuer=None, now=None) -> dict:
    """Return the verified claims of a key or raise AccessError."""
    public = _issuer(issuer)
    text = normalize_key(text)
    parts = text.split('.')
    if not text:
        raise AccessError(MISSING)
    if len(parts) != 3 or parts[0] != KEY_PREFIX:
        raise AccessError(INVALID)
    try:
        body, signature = _unb64(parts[1]), _unb64(parts[2])
    except (ValueError, TypeError):
        raise AccessError(INVALID) from None
    if not verify(public, body, signature):
        raise AccessError(INVALID)
    try:
        claims = json.loads(body)
    except ValueError:
        raise AccessError(INVALID) from None
    if not isinstance(claims, dict) or claims.get('v') != 1 or not claims.get('kid'):
        raise AccessError(INVALID)
    exp = claims.get('exp')
    if exp is not None and (now if now is not None else time.time()) > exp:
        raise AccessError('This access key has expired. ' + ASK)
    return claims


# ----------------------------------------------------------- revocations ----
def sign_revocations(seed: bytes, seq: int, revoked) -> dict:
    body = {'v': 1, 'seq': int(seq), 'revoked': sorted(set(revoked))}
    raw = json.dumps(body, separators=(',', ':'), sort_keys=True).encode()
    return {**body, 'sig': _b64(sign(seed, b'revocations\n' + raw))}


def check_revocations(document, public: bytes):
    """Return (seq, set(revoked ids)) for a correctly signed list, else None."""
    if not isinstance(document, dict) or document.get('v') != 1:
        return None
    body = {'v': 1, 'seq': document.get('seq'), 'revoked': document.get('revoked')}
    if not isinstance(body['seq'], int) or not isinstance(body['revoked'], list):
        return None
    raw = json.dumps(body, separators=(',', ':'), sort_keys=True).encode()
    try:
        signature = _unb64(str(document.get('sig', '')))
    except (ValueError, TypeError):
        return None
    if not verify(public, b'revocations\n' + raw, signature):
        return None
    return body['seq'], {str(item) for item in body['revoked']}


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _fetch(url, timeout):
    request = urllib.request.Request(url, headers={'Cache-Control': 'no-cache',
                                                   'User-Agent': 'remote-desktop-access'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(256 * 1024))


def newest_revocations(root: Path, public: bytes, *, fetch=None, url=REVOCATION_URL,
                       timeout=4.0):
    """Best signed list among online, cached and bundled copies.

    fetch=None uses the network; fetch=False stays offline."""
    if fetch is None:
        fetch = _fetch
    candidates = []
    cache = root / REVOCATION_CACHE
    for path in (cache, root.parent / 'access/revocations.json', root / 'access/revocations.json'):
        candidates.append(_read_json(path))
    online = None
    if fetch:
        try:
            online = fetch(url, timeout)
        except Exception:  # Offline or GitHub unavailable: use the newest local copy.
            online = None
        candidates.append(online)
    best = None
    for document in candidates:
        checked = check_revocations(document, public)
        if checked and (best is None or checked[0] > best[0][0]):
            best = (checked, document)
    if best and best[1] is online and online is not None:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(online), encoding='utf-8')
        except OSError:
            pass
    return best[0] if best else (0, set())


# --------------------------------------------------------------- the gate ----
def key_path(root: Path) -> Path:
    return root / KEY_FILE


def read_key(root: Path) -> str:
    value = normalize_key(os.environ.get(KEY_ENV, ''))
    if value:
        return value
    try:
        return normalize_key(key_path(root).read_text(encoding='utf-8-sig'))
    except OSError:
        return ''


def require_access(root: Path, *, issuer=None, fetch=None, now=None) -> dict:
    """Refuse to start without a valid, unrevoked key. Returns its claims."""
    public = _issuer(issuer)
    text = read_key(root)
    if not text:
        raise AccessError(MISSING + ' ' + SET_KEY_HINT)
    claims = parse_key(text, issuer=public, now=now)
    _, revoked = newest_revocations(root, public, fetch=fetch)
    if claims['kid'] in revoked:
        raise AccessError('This access key was revoked. ' + ASK)
    return claims


def save_key(root: Path, text: str, *, issuer=None) -> dict:
    """Validate and store a pasted key with owner-only permissions."""
    claims = parse_key(text, issuer=issuer)
    path = key_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = normalize_key(text)
    temporary = path.with_suffix('.tmp')
    descriptor = os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
        handle.write(clean + '\n')
    os.replace(temporary, path)
    if os.name != 'nt':
        os.chmod(path, 0o600)
    return claims


def prompt_and_save_key(root: Path, *, issuer=None, reader=None, text=None) -> str:
    """Save a key from the command line, or prompt for one (visible; it is not a password)."""
    import sys
    if not text:
        text = (reader or (lambda: input('Paste your access key: ')))()
        if not text and not sys.stdin.isatty():
            text = sys.stdin.readline()
    claims = save_key(root, text, issuer=issuer)
    return 'Access key saved for ' + str(claims.get('sub') or 'this computer') + '.'
