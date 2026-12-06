"""Let's Encrypt DNS-01 wildcard certificates. Private keys stay on this PC."""
from __future__ import annotations

import binascii
import hashlib
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

PRODUCTION = "https://acme-v02.api.letsencrypt.org/directory"
STAGING = "https://acme-staging-v02.api.letsencrypt.org/directory"
PARENT = "personal.serverregister.link"


class AcmeError(RuntimeError):
    pass


def _b64(data: bytes) -> str:
    return binascii.b2a_base64(data, newline=False).decode("ascii").rstrip("=").replace("+", "-").replace("/", "_")


def _request(url: str, data: bytes | None = None, headers: dict | None = None, method=None):
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


class AcmeClient:
    def __init__(self, directory_url: str = PRODUCTION, opener=None):
        self.directory_url = directory_url
        self.directory = None
        self.account_url = None
        self.key = None

    def load_or_create_account(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            self.key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        else:
            self.key = ec.generate_private_key(ec.SECP256R1())
            path.write_bytes(
                self.key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            try:
                path.chmod(0o600)
            except OSError:
                pass
        self.directory = json.loads(_request(self.directory_url)[2])
        body = {"termsOfServiceAgreed": True}
        location, raw, headers = self._signed(self.directory["newAccount"], body, jws_url=self.directory["newAccount"], kid=None)
        self.account_url = location or headers.get("Location")
        if not self.account_url:
            # Replay of an existing account returns 200 with Location.
            raise AcmeError("Let's Encrypt did not create an ACME account.")
        return self

    def _jwk(self) -> dict:
        public = self.key.public_key().public_numbers()
        return {
            "kty": "EC",
            "crv": "P-256",
            "x": _b64(public.x.to_bytes(32, "big")),
            "y": _b64(public.y.to_bytes(32, "big")),
        }

    def thumbprint(self) -> str:
        canonical = json.dumps(self._jwk(), separators=(",", ":"), sort_keys=True).encode("ascii")
        return _b64(hashlib.sha256(canonical).digest())

    def _nonce(self) -> str:
        status, headers, _ = _request(self.directory["newNonce"], method="HEAD")
        nonce = headers.get("Replay-Nonce") or headers.get("replay-nonce")
        if not nonce:
            raise AcmeError(f"ACME nonce failed (HTTP {status}).")
        return nonce

    def _sign(self, payload: bytes, header: dict) -> dict:
        protected = _b64(json.dumps(header, separators=(",", ":")).encode("ascii"))
        payload_b64 = _b64(payload)
        message = f"{protected}.{payload_b64}".encode("ascii")
        signature = self.key.sign(message, ec.ECDSA(hashes.SHA256()))
        # Convert DER signature to raw R||S for JWS.
        from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
        r, s = decode_dss_signature(signature)
        return {"protected": protected, "payload": payload_b64, "signature": _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))}

    def _signed(self, url: str, payload, *, jws_url=None, kid="account", accept=None):
        header = {"alg": "ES256", "nonce": self._nonce(), "url": jws_url or url}
        if kid is None:
            header["jwk"] = self._jwk()
        else:
            header["kid"] = self.account_url
        body = b"" if payload == "" else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        jws = self._sign(body, header)
        headers = {"content-type": "application/jose+json"}
        if accept:
            headers["accept"] = accept
        status, headers, raw = _request(
            url,
            data=json.dumps(jws).encode("utf-8"),
            headers=headers,
        )
        if status not in {200, 201, 204}:
            detail = raw.decode("utf-8", "replace")[:400]
            raise AcmeError(f"ACME request failed (HTTP {status}): {detail}")
        return headers.get("Location") or headers.get("location"), raw, headers

    def _order(self, url: str) -> dict:
        _, raw, _ = self._signed(url, "")
        return json.loads(raw.decode("utf-8") or "{}")

    def _wait_dns(self, digest: str, holder_id: str, timeout=60) -> None:
        name = f"_acme-challenge.{holder_id}.{PARENT}"
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                    "https://dns.google/resolve?name=" + name + "&type=TXT", timeout=8
                ) as response:
                    data = json.loads(response.read().decode("utf-8"))
                texts = [
                    answer.get("data", "").strip().strip('"')
                    for answer in data.get("Answer") or []
                    if answer.get("type") == 16
                ]
                if digest in texts:
                    return
            except Exception:
                pass
            time.sleep(3)
        # Continue even if public DNS is slow; Let's Encrypt also retries.

    def issue_wildcard(self, holder_id: str, names_client, cert_key_path: Path, cert_path: Path, timeout=180) -> None:
        name = f"*.{holder_id}.{PARENT}"
        order_url, raw, _ = self._signed(self.directory["newOrder"], {"identifiers": [{"type": "dns", "value": name}]})
        order = json.loads(raw.decode("utf-8") or "{}")
        if not order_url:
            raise AcmeError("Let's Encrypt did not return an order URL.")
        auths = order.get("authorizations") or []
        finalize = order.get("finalize")
        if not auths or not finalize:
            raise AcmeError("Let's Encrypt did not return a DNS authorization.")
        authz = self._order(auths[0])
        challenge = next((c for c in authz.get("challenges", []) if c.get("type") == "dns-01"), None)
        if not challenge:
            raise AcmeError("Let's Encrypt did not offer a DNS-01 challenge.")
        digest = _b64(hashlib.sha256(f"{challenge['token']}.{self.thumbprint()}".encode("ascii")).digest())
        try:
            names_client.set_txt(digest)
            self._wait_dns(digest, holder_id)
            self._signed(challenge["url"], {})
            deadline = time.time() + timeout
            while True:
                authz = self._order(auths[0])
                if authz.get("status") == "invalid":
                    raise AcmeError("Let's Encrypt rejected the DNS challenge.")
                if authz.get("status") == "valid":
                    break
                if time.time() >= deadline:
                    raise AcmeError("Timed out waiting for the DNS challenge.")
                time.sleep(3)
            key = ec.generate_private_key(ec.SECP256R1())
            csr = (
                x509.CertificateSigningRequestBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
                .sign(key, hashes.SHA256())
            )
            self._signed(finalize, {"csr": _b64(csr.public_bytes(serialization.Encoding.DER))})
            cert_url = None
            while True:
                order = self._order(order_url)
                if order.get("status") == "invalid":
                    raise AcmeError("Let's Encrypt did not issue a certificate.")
                if order.get("status") == "valid" and order.get("certificate"):
                    cert_url = order["certificate"]
                    break
                if time.time() >= deadline:
                    raise AcmeError("Timed out waiting for the certificate.")
                time.sleep(3)
            _, pem, _ = self._signed(cert_url, "", accept="application/pem-certificate-chain")
            if b"BEGIN CERTIFICATE" not in pem:
                raise AcmeError("Let's Encrypt did not return a PEM certificate.")
            cert_path.parent.mkdir(parents=True, exist_ok=True)
            cert_key_path.write_bytes(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            cert_path.write_bytes(pem)
            for path in (cert_path, cert_key_path):
                try:
                    path.chmod(0o600)
                except OSError:
                    pass
        finally:
            try:
                names_client.set_txt(None)
            except Exception:
                pass



def cert_is_fresh(cert_path: Path, days=30) -> bool:
    if not cert_path.exists():
        return False
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except ValueError:
        return False
    remaining = cert.not_valid_after_utc.timestamp() - time.time()
    return remaining > days * 86400
