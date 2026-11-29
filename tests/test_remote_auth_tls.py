from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from z1_monitor.app import create_app
from z1_monitor.core.auth import MonitorAuthManager
from z1_monitor.core.service import MonitorService


def _generate_client_ec_p256():
    priv = ec.generate_private_key(ec.SECP256R1())
    spki_der = priv.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    spki_b64 = base64.b64encode(spki_der).decode("ascii")
    key_id = hashlib.sha256(spki_der).hexdigest()[:16]
    return priv, spki_b64, key_id


def test_local_pair_remote_challenge_verify_and_revoke(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("Z1_MONITOR_PUBLIC_HOST", "198.51.100.42")
    svc = MonitorService(start_discovery=False, uploads_dir=tmp_path / "uploads")
    auth = MonitorAuthManager(cache_dir=tmp_path / "auth_cache", tls_port=8443)
    cert_path, key_path, tls_fp = auth.ensure_tls_identity(extra_san_ips=["127.0.0.1"])
    assert cert_path.is_file()
    assert key_path.is_file()
    assert len(tls_fp) == 64

    app = create_app(service=svc, enable_displays=False, auth_manager=auth)
    client = TestClient(app)

    priv, spki_b64, expected_kid = _generate_client_ec_p256()

    # 1. Non-local requests (simulated via X-Forwarded-For or public IP) are blocked without token
    unauth = client.get("/api/monitor/summary", headers={"X-Forwarded-For": "203.0.113.5"})
    assert unauth.status_code == 401
    assert unauth.json()["error"] == "auth_required"

    # Pairing and key management are strictly forbidden from non-local requests (401 unauthenticated, 403 even with token)
    nonlocal_pair = client.post(
        "/api/monitor/auth/pair",
        headers={"X-Forwarded-For": "203.0.113.5"},
        json={"public_key_spki_b64": spki_b64, "label": "Pixel 6 Pro"},
    )
    assert nonlocal_pair.status_code == 401

    nonlocal_keys = client.get(
        "/api/monitor/auth/keys",
        headers={"X-Forwarded-For": "203.0.113.5"},
    )
    assert nonlocal_keys.status_code == 401

    # 2. Local connection pairs seamlessly and receives pinned TLS fingerprint
    pair_res = client.post(
        "/api/monitor/auth/pair",
        json={"public_key_spki_b64": spki_b64, "label": "Pixel 6 Pro", "device_id": expected_kid},
    )
    assert pair_res.status_code == 200
    pair_doc = pair_res.json()
    assert pair_doc["ok"] is True
    assert pair_doc["key_id"] == expected_kid
    assert pair_doc["tls_fingerprint_sha256"] == tls_fp
    assert pair_doc["tls_port"] == 8443
    assert pair_doc["suggested_remote_url"] == "https://198.51.100.42:8443"

    # 3. Non-local challenge -> sign -> verify -> Bearer token
    ch_res = client.post(
        "/api/monitor/auth/challenge",
        headers={"X-Forwarded-For": "203.0.113.5"},
        json={"key_id": expected_kid},
    )
    assert ch_res.status_code == 200
    ch_doc = ch_res.json()
    cid = ch_doc["challenge_id"]
    nonce = ch_doc["nonce"]

    sig_der = priv.sign(f"{cid}:{nonce}".encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    sig_b64 = base64.b64encode(sig_der).decode("ascii")

    ver_res = client.post(
        "/api/monitor/auth/verify",
        headers={"X-Forwarded-For": "203.0.113.5"},
        json={"challenge_id": cid, "key_id": expected_kid, "signature_b64": sig_b64},
    )
    assert ver_res.status_code == 200
    token = ver_res.json()["token"]
    assert token

    # Replay of same single-use challenge must fail
    replay_res = client.post(
        "/api/monitor/auth/verify",
        headers={"X-Forwarded-For": "203.0.113.5"},
        json={"challenge_id": cid, "key_id": expected_kid, "signature_b64": sig_b64},
    )
    assert replay_res.status_code == 401

    # 4. Non-local summary succeeds with Bearer token
    authed = client.get(
        "/api/monitor/summary",
        headers={
            "X-Forwarded-For": "203.0.113.5",
            "Authorization": f"Bearer {token}",
        },
    )
    assert authed.status_code == 200
    assert "st" in authed.json()

    # Even with a valid Bearer token, non-local pairing & key management are 403 Forbidden
    authed_nonlocal_keys = client.get(
        "/api/monitor/auth/keys",
        headers={"X-Forwarded-For": "203.0.113.5", "Authorization": f"Bearer {token}"},
    )
    assert authed_nonlocal_keys.status_code == 403

    # 5. Local key management lists & revokes key, invalidating existing token immediately
    keys_res = client.get("/api/monitor/auth/keys")
    assert keys_res.status_code == 200
    assert len(keys_res.json()["keys"]) == 1

    del_res = client.delete(f"/api/monitor/auth/keys/{expected_kid}")
    assert del_res.status_code == 200
    assert del_res.json()["keys"] == []

    revoked_req = client.get(
        "/api/monitor/summary",
        headers={
            "X-Forwarded-For": "203.0.113.5",
            "Authorization": f"Bearer {token}",
        },
    )
    assert revoked_req.status_code == 401
