from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import Request


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as fp:
            tmp_path = Path(fp.name)
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_path, target)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def compute_key_id(spki_der: bytes) -> str:
    return hashlib.sha256(spki_der).hexdigest()[:16]


_PUBLIC_IP_CACHE: Tuple[float, Optional[str]] = (0.0, None)
_PUBLIC_IP_LOCK = threading.Lock()


def detect_public_ip(timeout_sec: float = 1.5) -> Optional[str]:
    """
    Detect the network's public IPv4 address (respecting `Z1_MONITOR_PUBLIC_HOST`
    if set) with a short timeout and 10-minute in-memory cache.
    """
    global _PUBLIC_IP_CACHE
    override = (os.environ.get("Z1_MONITOR_PUBLIC_HOST") or "").strip()
    if override:
        return override

    now = time.monotonic()
    with _PUBLIC_IP_LOCK:
        cached_ts, cached_ip = _PUBLIC_IP_CACHE
        if cached_ip and (now - cached_ts) < 600.0:
            return cached_ip

    found: Optional[str] = None
    for url in ("https://api.ipify.org", "https://icanhazip.com"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "z1-monitor/1.0"})
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                candidate = resp.read().decode("utf-8", errors="ignore").strip()
                ip_obj = ipaddress.ip_address(candidate)
                if ip_obj.version == 4 and not (ip_obj.is_private or ip_obj.is_loopback):
                    found = str(ip_obj)
                    break
        except Exception:
            continue

    if found:
        with _PUBLIC_IP_LOCK:
            _PUBLIC_IP_CACHE = (time.monotonic(), found)
    return found


def load_ec_public_key_from_spki_b64(spki_b64: str) -> Tuple[ec.EllipticCurvePublicKey, bytes, str]:
    cleaned = (spki_b64 or "").strip()
    if not cleaned:
        raise ValueError("Missing public_key_spki_b64")
    try:
        der = base64.b64decode(cleaned, validate=True)
    except Exception as exc:
        raise ValueError(f"Invalid base64 SPKI public key: {exc}") from exc
    try:
        pub = serialization.load_der_public_key(der)
    except Exception as exc:
        raise ValueError(f"Invalid DER SPKI public key: {exc}") from exc
    if not isinstance(pub, ec.EllipticCurvePublicKey):
        raise ValueError("Public key must be an EC (P-256) key")
    canonical_der = pub.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return pub, canonical_der, compute_key_id(canonical_der)


def ensure_tls_cert_and_key(
    tls_dir: Path,
    extra_san_ips: Optional[List[str]] = None,
    extra_san_dns: Optional[List[str]] = None,
) -> Tuple[Path, Path, str]:
    """
    Ensure a persistent self-signed ECDSA P-256 TLS certificate and private key exist
    under `tls_dir`, returning `(cert_path, key_path, sha256_hex_fingerprint)`.
    """
    tls_dir.mkdir(parents=True, exist_ok=True)
    cert_path = tls_dir / "server_cert.pem"
    key_path = tls_dir / "server_key.pem"

    if cert_path.is_file() and key_path.is_file():
        cert_obj = x509.load_pem_x509_certificate(cert_path.read_bytes())
        fp = hashlib.sha256(cert_obj.public_bytes(serialization.Encoding.DER)).hexdigest()
        return cert_path, key_path, fp

    priv_key = ec.generate_private_key(ec.SECP256R1())
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "Makera Z1 Monitor"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "z1-monitor"),
        ]
    )

    san_entries: List[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
    ]
    for ip_str in extra_san_ips or []:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        except ValueError:
            pass
    for dns_str in extra_san_dns or []:
        if dns_str and dns_str.strip():
            san_entries.append(x509.DNSName(dns_str.strip()))

    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(priv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(priv_key, hashes.SHA256())
    )

    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = priv_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    _atomic_write_bytes(key_path, key_pem)
    _atomic_write_bytes(cert_path, cert_pem)
    fp = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    return cert_path, key_path, fp


def is_local_request(request: Request, tls_port: Optional[int] = None) -> bool:
    """
    Return True ONLY when the request arrived directly from a local/LAN socket
    without reverse-proxy forwarding headers (and not over the external TLS port
    from a non-private IP).
    """
    for hdr in ("x-forwarded-for", "forwarded", "cf-connecting-ip", "x-real-ip"):
        if request.headers.get(hdr):
            return False

    if tls_port is not None:
        server = request.scope.get("server")
        if isinstance(server, (tuple, list)) and len(server) >= 2 and server[1] == tls_port:
            # Requests on the port-forwarded TLS listener must authenticate unless
            # explicitly coming from a private LAN IP.
            client_host = (request.client.host if request.client else "") or ""
            try:
                ip_obj = ipaddress.ip_address(client_host.split("%")[0])
                if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
                    ip_obj = ip_obj.ipv4_mapped
                return ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local
            except ValueError:
                return False

    client_host = (request.client.host if request.client else "") or ""
    if client_host == "testclient":
        return True
    try:
        ip_obj = ipaddress.ip_address(client_host.split("%")[0])
        if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
            ip_obj = ip_obj.ipv4_mapped
    except ValueError:
        return False
    return ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local


@dataclass
class _PendingChallenge:
    challenge_id: str
    nonce: str
    key_id: str
    expires_at: float


class MonitorAuthManager:
    """
    Manages trusted device public keys, single-use SSH-style ECDSA challenges,
    HMAC-signed short-lived session Bearer tokens, and the pinned TLS cert.
    """

    CHALLENGE_TTL_SEC = 60.0
    TOKEN_TTL_SEC = 12 * 3600
    MAX_PENDING_CHALLENGES = 64

    def __init__(
        self,
        cache_dir: Optional[Path] = None,
        tls_port: int = 8443,
    ) -> None:
        self._lock = threading.RLock()
        self._cache_dir = Path(cache_dir) if cache_dir is not None else (
            Path(tempfile.gettempdir()) / "z1_monitor_auth"
        )
        self._tls_port = int(tls_port)
        self._keys_path = self._cache_dir / "trusted_keys.json"
        self._secret_path = self._cache_dir / "tls" / "token_secret.key"
        self._tls_dir = self._cache_dir / "tls"
        self._keys: Dict[str, Dict[str, Any]] = {}
        self._challenges: Dict[str, _PendingChallenge] = {}
        self._token_secret: Optional[bytes] = None
        self._tls_fingerprint_sha256: Optional[str] = None
        self._load_keys()

    @property
    def tls_port(self) -> int:
        return self._tls_port

    def configure_cache_dir(self, cache_dir: Path, tls_port: Optional[int] = None) -> None:
        with self._lock:
            self._cache_dir = Path(cache_dir)
            if tls_port is not None:
                self._tls_port = int(tls_port)
            self._keys_path = self._cache_dir / "trusted_keys.json"
            self._secret_path = self._cache_dir / "tls" / "token_secret.key"
            self._tls_dir = self._cache_dir / "tls"
            self._token_secret = None
            self._tls_fingerprint_sha256 = None
            self._keys = {}
            self._load_keys()

    def ensure_tls_identity(
        self,
        extra_san_ips: Optional[List[str]] = None,
        extra_san_dns: Optional[List[str]] = None,
    ) -> Tuple[Path, Path, str]:
        with self._lock:
            cert_path, key_path, fp = ensure_tls_cert_and_key(
                self._tls_dir,
                extra_san_ips=extra_san_ips,
                extra_san_dns=extra_san_dns,
            )
            self._tls_fingerprint_sha256 = fp
            return cert_path, key_path, fp

    def get_tls_fingerprint(self) -> str:
        with self._lock:
            if self._tls_fingerprint_sha256:
                return self._tls_fingerprint_sha256
            _, _, fp = self.ensure_tls_identity()
            return fp

    def _get_token_secret(self) -> bytes:
        if self._token_secret is not None:
            return self._token_secret
        if self._secret_path.is_file():
            raw = self._secret_path.read_bytes().strip()
            if len(raw) >= 32:
                self._token_secret = raw
                return raw
        secret = secrets.token_bytes(32)
        _atomic_write_bytes(self._secret_path, secret)
        self._token_secret = secret
        return secret

    def _load_keys(self) -> None:
        if not self._keys_path.is_file():
            self._keys = {}
            return
        try:
            doc = json.loads(self._keys_path.read_text(encoding="utf-8"))
            keys = doc.get("keys") if isinstance(doc, dict) else {}
            if isinstance(keys, dict):
                self._keys = {
                    str(k): dict(v)
                    for k, v in keys.items()
                    if isinstance(v, dict) and v.get("public_key_spki_b64")
                }
        except Exception:
            self._keys = {}

    def _save_keys(self) -> None:
        payload = json.dumps({"version": 1, "keys": self._keys}, indent=2) + "\n"
        _atomic_write_bytes(self._keys_path, payload.encode("utf-8"))

    def pair_device(
        self,
        public_key_spki_b64: str,
        label: str = "Android Device",
        device_id: str = "",
    ) -> Dict[str, Any]:
        _, canonical_der, key_id = load_ec_public_key_from_spki_b64(public_key_spki_b64)
        canonical_b64 = base64.b64encode(canonical_der).decode("ascii")
        clean_label = (label or "Android Device").strip()[:64] or "Android Device"
        clean_dev = (device_id or "").strip()[:64]
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()

        with self._lock:
            existing = self._keys.get(key_id)
            entry = {
                "key_id": key_id,
                "label": clean_label,
                "device_id": clean_dev,
                "public_key_spki_b64": canonical_b64,
                "paired_at": existing.get("paired_at", now_iso) if existing else now_iso,
                "last_used_at": existing.get("last_used_at") if existing else None,
            }
            self._keys[key_id] = entry
            self._save_keys()
            fp = self.get_tls_fingerprint()
            pub_ip = detect_public_ip()
            suggested_url = f"https://{pub_ip}:{self._tls_port}" if pub_ip else ""
            return {
                "ok": True,
                "key_id": key_id,
                "label": clean_label,
                "tls_fingerprint_sha256": fp,
                "tls_port": self._tls_port,
                "suggested_remote_url": suggested_url,
            }

    def list_keys(self) -> List[Dict[str, Any]]:
        with self._lock:
            out: List[Dict[str, Any]] = []
            for item in self._keys.values():
                out.append(
                    {
                        "key_id": item["key_id"],
                        "label": item.get("label", "Device"),
                        "device_id": item.get("device_id", ""),
                        "paired_at": item.get("paired_at"),
                        "last_used_at": item.get("last_used_at"),
                    }
                )
            return sorted(out, key=lambda x: str(x.get("paired_at") or ""), reverse=True)

    def revoke_key(self, key_id: str) -> bool:
        clean_id = (key_id or "").strip()
        with self._lock:
            if clean_id not in self._keys:
                return False
            del self._keys[clean_id]
            self._save_keys()
            for cid in [k for k, v in self._challenges.items() if v.key_id == clean_id]:
                del self._challenges[cid]
            return True

    def create_challenge(
        self,
        key_id: Optional[str] = None,
        public_key_spki_b64: Optional[str] = None,
    ) -> Dict[str, Any]:
        resolved_id = (key_id or "").strip()
        if not resolved_id and public_key_spki_b64:
            _, _, resolved_id = load_ec_public_key_from_spki_b64(public_key_spki_b64)
        if not resolved_id:
            raise ValueError("Missing key_id or public_key_spki_b64")

        with self._lock:
            if resolved_id not in self._keys:
                raise KeyError("Unknown or revoked device key")
            now = time.monotonic()
            expired = [k for k, v in self._challenges.items() if v.expires_at <= now]
            for k in expired:
                del self._challenges[k]
            while len(self._challenges) >= self.MAX_PENDING_CHALLENGES:
                oldest = min(self._challenges.items(), key=lambda kv: kv[1].expires_at)[0]
                del self._challenges[oldest]

            cid = secrets.token_urlsafe(16)
            nonce = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")
            self._challenges[cid] = _PendingChallenge(
                challenge_id=cid,
                nonce=nonce,
                key_id=resolved_id,
                expires_at=now + self.CHALLENGE_TTL_SEC,
            )
            return {
                "ok": True,
                "challenge_id": cid,
                "nonce": nonce,
                "key_id": resolved_id,
                "expires_in": int(self.CHALLENGE_TTL_SEC),
            }

    def verify_challenge(
        self,
        challenge_id: str,
        key_id: str,
        signature_b64: str,
    ) -> Dict[str, Any]:
        cid = (challenge_id or "").strip()
        kid = (key_id or "").strip()
        sig_str = (signature_b64 or "").strip()
        if not cid or not kid or not sig_str:
            raise ValueError("challenge_id, key_id, and signature_b64 are required")

        try:
            sig_bytes = base64.b64decode(sig_str, validate=True)
        except Exception as exc:
            raise ValueError(f"Invalid base64 signature: {exc}") from exc

        with self._lock:
            ch = self._challenges.pop(cid, None)
            if ch is None or ch.expires_at <= time.monotonic():
                raise PermissionError("Challenge expired or invalid")
            if ch.key_id != kid:
                raise PermissionError("Challenge key_id mismatch")
            key_entry = self._keys.get(kid)
            if key_entry is None:
                raise PermissionError("Device key revoked or unknown")

            pub, _, _ = load_ec_public_key_from_spki_b64(key_entry["public_key_spki_b64"])
            msg = f"{ch.challenge_id}:{ch.nonce}".encode("utf-8")
            try:
                pub.verify(sig_bytes, msg, ec.ECDSA(hashes.SHA256()))
            except InvalidSignature as exc:
                raise PermissionError("Invalid challenge signature") from exc

            key_entry["last_used_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            self._save_keys()
            token = self._mint_token_locked(kid)
            return {
                "ok": True,
                "token": token,
                "key_id": kid,
                "expires_in": self.TOKEN_TTL_SEC,
            }

    def _mint_token_locked(self, key_id: str) -> str:
        exp = int(time.time()) + self.TOKEN_TTL_SEC
        payload = json.dumps({"kid": key_id, "exp": exp}, separators=(",", ":")).encode("utf-8")
        p_b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        sig = hmac.new(self._get_token_secret(), p_b64.encode("ascii"), hashlib.sha256).digest()
        s_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
        return f"{p_b64}.{s_b64}"

    def validate_token(self, token: str) -> Optional[str]:
        raw = (token or "").strip()
        if "." not in raw:
            return None
        p_b64, s_b64 = raw.split(".", 1)
        with self._lock:
            expected_sig = hmac.new(
                self._get_token_secret(), p_b64.encode("ascii"), hashlib.sha256
            ).digest()
            try:
                padded_s = s_b64 + "=" * (-len(s_b64) % 4)
                provided_sig = base64.urlsafe_b64decode(padded_s.encode("ascii"))
            except Exception:
                return None
            if not hmac.compare_digest(expected_sig, provided_sig):
                return None
            try:
                padded_p = p_b64 + "=" * (-len(p_b64) % 4)
                payload = json.loads(base64.urlsafe_b64decode(padded_p.encode("ascii")).decode("utf-8"))
            except Exception:
                return None
            kid = str(payload.get("kid") or "")
            exp = int(payload.get("exp") or 0)
            if not kid or exp <= int(time.time()):
                return None
            if kid not in self._keys:
                return None
            return kid


AUTH_MANAGER = MonitorAuthManager(
    tls_port=int(os.environ.get("Z1_MONITOR_TLS_PORT") or "8443"),
)
