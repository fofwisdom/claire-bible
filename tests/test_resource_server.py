"""Unit and full-stack E2E tests for OAuth 2.1 Resource Server (RC1) and Issue #1738 mitigation."""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, utils
from starlette.testclient import TestClient

from claire.api import server
from claire.api.resource_server import ResourceServerVerifier, ResourceTokenError
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import auth_db, authorized_mcp_clients
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service

PUBLIC_URL = "http://127.0.0.1:8765"
ISSUER = "https://id.claire.test/auth/v1"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for name in list(os.environ):
        if name.startswith("CLAIRE_"):
            monkeypatch.delenv(name, raising=False)
    yield
    reset_secret_service()


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _ed25519_keypair() -> tuple[ed25519.Ed25519PrivateKey, dict[str, str]]:
    priv = ed25519.Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    return priv, {"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "kid": "ed-1", "x": _b64u(pub_raw)}


def _rsa_keypair() -> tuple[rsa.RSAPrivateKey, dict[str, str]]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nums = priv.public_key().public_numbers()
    n_bytes = nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")
    e_bytes = nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big")
    return priv, {"kty": "RSA", "alg": "RS256", "kid": "rsa-1", "n": _b64u(n_bytes), "e": _b64u(e_bytes)}


def _es256_keypair() -> tuple[ec.EllipticCurvePrivateKey, dict[str, str]]:
    priv = ec.generate_private_key(ec.SECP256R1())
    nums = priv.public_key().public_numbers()
    return priv, {
        "kty": "EC",
        "crv": "P-256",
        "alg": "ES256",
        "kid": "ec-1",
        "x": _b64u(nums.x.to_bytes(32, "big")),
        "y": _b64u(nums.y.to_bytes(32, "big")),
    }


def _sign_jwt(
    private_key: ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey,
    *,
    header: dict[str, object],
    claims: dict[str, object],
) -> str:
    signing_input = f"{_b64u(json.dumps(header).encode('utf-8'))}.{_b64u(json.dumps(claims).encode('utf-8'))}".encode("ascii")
    if isinstance(private_key, ed25519.Ed25519PrivateKey):
        sig = private_key.sign(signing_input)
    elif isinstance(private_key, rsa.RSAPrivateKey):
        sig = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    else:
        der_sig = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
        r, s = utils.decode_dss_signature(der_sig)
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{signing_input.decode('ascii')}.{_b64u(sig)}"


def test_authorized_mcp_clients_store_issue_1738_lifecycle(tmp_path: Path) -> None:
    """Verify authorized_mcp_clients enforces first-seen write approval and irreversible revocation across accounts."""
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="boss", display_name="Boss")
        alice = store.create_member(username="alice", display_name="Alice")

        ro_first = authorized_mcp_clients.record_or_check_client(
            conn,
            account_id=alice.id,
            client_id="https://reader.example/cimd.json",
            display_name="Reader App",
            requested_write=False,
            now=100.0,
        )
        assert ro_first.allowed and ro_first.effective_scope == "readonly" and not ro_first.write_approval_pending
        assert ro_first.record.status == "active"

        cimd_write = authorized_mcp_clients.record_or_check_client(
            conn,
            account_id=alice.id,
            client_id="https://claude.ai/oauth/cimd.json",
            display_name="Claude",
            requested_write=True,
            trusted_write=False,
            now=101.0,
        )
        assert cimd_write.allowed and cimd_write.effective_scope == "readonly"
        assert cimd_write.write_approval_pending is True
        assert cimd_write.record.status == "pending_write"
        assert cimd_write.record.approved_max_scope == "readonly"

        # Account 1 does not inherit Alice's client approval or pending record.
        assert authorized_mcp_clients.list_clients(conn, 1) == []
        assert not authorized_mcp_clients.has_approved_write_client(conn, alice.id)

        approved = authorized_mcp_clients.approve_client_write(conn, alice.id, "https://claude.ai/oauth/cimd.json", now=102.0)
        assert approved is not None and approved.status == "active" and approved.approved_max_scope == "write"
        assert authorized_mcp_clients.has_approved_write_client(conn, alice.id)

        write_after = authorized_mcp_clients.record_or_check_client(
            conn,
            account_id=alice.id,
            client_id="https://claude.ai/oauth/cimd.json",
            requested_write=True,
            now=103.0,
        )
        assert write_after.allowed and write_after.effective_scope == "write" and not write_after.write_approval_pending

        trusted = authorized_mcp_clients.record_or_check_client(
            conn,
            account_id=1,
            client_id="claire-first-party",
            requested_write=True,
            trusted_write=True,
            now=104.0,
        )
        assert trusted.allowed and trusted.effective_scope == "write" and trusted.record.status == "active"

        assert authorized_mcp_clients.revoke_client(conn, alice.id, "https://claude.ai/oauth/cimd.json", now=105.0)
        blocked = authorized_mcp_clients.record_or_check_client(
            conn,
            account_id=alice.id,
            client_id="https://claude.ai/oauth/cimd.json",
            requested_write=False,
            now=106.0,
        )
        assert not blocked.allowed and blocked.revoked and blocked.record.status == "revoked"
        assert authorized_mcp_clients.revoke_all_clients(conn, alice.id, now=107.0) == 1
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_resource_server_verifier_algorithms_claims_and_jwks_rotation() -> None:
    """Verify EdDSA, RS256, ES256 signature verification, RFC 9068/8707/8693 claims, and throttled JWKS refresh."""
    ed_priv, ed_jwk = _ed25519_keypair()
    rsa_priv, rsa_jwk = _rsa_keypair()
    ec_priv, ec_jwk = _es256_keypair()
    jwks_keys: list[dict[str, str]] = [ed_jwk, rsa_jwk, ec_jwk]
    jwks_calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal jwks_calls
        if request.url.path == "/auth/v1/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": ISSUER, "jwks_uri": f"{ISSUER}/oidc/certs"})
        if request.url.path == "/auth/v1/oidc/certs":
            jwks_calls += 1
            return httpx.Response(200, json={"keys": list(jwks_keys)})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        verifier = ResourceServerVerifier(
            issuer=ISSUER,
            expected_audiences={f"{PUBLIC_URL}/mcp", PUBLIC_URL},
            environment="production",
            http_client=http_client,
        )
        now = time.time()
        base_claims: dict[str, object] = {
            "iss": f"{ISSUER}/",
            "aud": f"{PUBLIC_URL}/mcp",
            "sub": "user-123",
            "azp": "https://claude.ai/cimd.json",
            "scope": "openid readonly write",
            "act": {"sub": "agent-helper"},
            "exp": now + 300,
            "iat": now,
        }

        for priv, kid, alg in ((ed_priv, "ed-1", "EdDSA"), (rsa_priv, "rsa-1", "RS256"), (ec_priv, "ec-1", "ES256")):
            tok = _sign_jwt(priv, header={"alg": alg, "typ": "at+jwt", "kid": kid}, claims=base_claims)
            verified = await verifier.verify_access_token(tok, now=now)
            assert verified.sub == "user-123"
            assert verified.client_id == "https://claude.ai/cimd.json"
            assert verified.requested_scope == "write"
            assert verified.actor_id == "agent-helper"

        # Missing `typ: at+jwt` fails in strict RFC 9068 mode.
        id_like = _sign_jwt(ed_priv, header={"alg": "EdDSA", "typ": "JWT", "kid": "ed-1"}, claims=base_claims)
        with pytest.raises(ResourceTokenError) as exc_typ:
            await verifier.verify_access_token(id_like, now=now)
        assert exc_typ.value.status_code == 401

        # Wrong aud or expired token fails with 401.
        bad_aud = _sign_jwt(ed_priv, header={"alg": "EdDSA", "typ": "at+jwt", "kid": "ed-1"}, claims={**base_claims, "aud": "https://other.example/mcp"})
        with pytest.raises(ResourceTokenError) as exc_aud:
            await verifier.verify_access_token(bad_aud, now=now)
        assert exc_aud.value.status_code == 401

        expired = _sign_jwt(ed_priv, header={"alg": "EdDSA", "typ": "at+jwt", "kid": "ed-1"}, claims={**base_claims, "exp": now - 120})
        with pytest.raises(ResourceTokenError) as exc_exp:
            await verifier.verify_access_token(expired, now=now)
        assert exc_exp.value.status_code == 401

        # Missing both readonly and write scopes fails with 403 insufficient_scope.
        no_scope = _sign_jwt(ed_priv, header={"alg": "EdDSA", "typ": "at+jwt", "kid": "ed-1"}, claims={**base_claims, "scope": "openid profile"})
        with pytest.raises(ResourceTokenError) as exc_scope:
            await verifier.verify_access_token(no_scope, now=now)
        assert exc_scope.value.status_code == 403 and exc_scope.value.error == "insufficient_scope"

        # Rotating key triggers a forced JWKS refresh once; subsequent unknown kids hit cooldown.
        new_priv, new_jwk = _ed25519_keypair()
        new_jwk["kid"] = "ed-rotated"
        jwks_keys.append(new_jwk)
        calls_before = jwks_calls
        rotated_tok = _sign_jwt(new_priv, header={"alg": "EdDSA", "typ": "at+jwt", "kid": "ed-rotated"}, claims=base_claims)
        assert (await verifier.verify_access_token(rotated_tok, now=now)).sub == "user-123"
        assert jwks_calls == calls_before + 1

        bogus_tok = _sign_jwt(new_priv, header={"alg": "EdDSA", "typ": "at+jwt", "kid": "missing-kid"}, claims=base_claims)
        with pytest.raises(ResourceTokenError):
            await verifier.verify_access_token(bogus_tok, now=now)
        assert jwks_calls == calls_before + 1


def test_resource_server_e2e_prm_issue_1738_guard_revocation_and_m2m(tmp_path: Path) -> None:
    """E2E test with create_app: PRM discovery, CIMD write-scope guard, step-up approval, instant revocation, and M2M binding."""
    ed_priv, ed_jwk = _ed25519_keypair()

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/v1/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": ISSUER, "jwks_uri": f"{ISSUER}/oidc/certs"})
        if request.url.path == "/auth/v1/oidc/certs":
            return httpx.Response(200, json={"keys": [ed_jwk]})
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    service_map = json.dumps({"svc-m2m-worker": {"account_id": 2, "max_scope": "readonly"}})
    s = Settings(
        CLAIRE_DB_PATH=str(tmp_path / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
        CLAIRE_OAUTH_ISSUER=ISSUER,
        CLAIRE_OAUTH_SERVICE_ACCOUNTS=service_map,
    )
    verifier = ResourceServerVerifier(
        issuer=ISSUER,
        expected_audiences={f"{PUBLIC_URL}/mcp", PUBLIC_URL},
        environment="development",
        http_client=httpx.AsyncClient(transport=transport),
    )

    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    store = accounts_store.AccountStore(conn)
    store.complete_setup(1, username="adminuser", display_name="Admin")
    alice = store.create_member(username="alice", display_name="Alice")
    stale_cookie = accounts_store.create_account_session(conn, account_id=alice.id, scope="owner", now=time.time() - 3600)
    fresh_cookie = accounts_store.create_account_session(conn, account_id=alice.id, scope="owner", now=time.time())
    conn.close()

    KnowledgeBaseManager(s).define_kb("Alice KB", is_personal=True, is_public=False, account_id=alice.id)
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
    auth_db.link_account_identity(auth_conn, iss=ISSUER, sub="alice-idp-sub", account_id=alice.id, provider_id="rauthy", created_account=False)
    auth_conn.close()

    now = time.time()
    cimd_client_id = "https://claude.ai/oauth/client.json"
    alice_jwt = _sign_jwt(
        ed_priv,
        header={"alg": "EdDSA", "typ": "at+jwt", "kid": "ed-1"},
        claims={
            "iss": ISSUER,
            "aud": f"{PUBLIC_URL}/mcp",
            "sub": "alice-idp-sub",
            "azp": cimd_client_id,
            "client_name": "Claude Web",
            "scope": "openid readonly write",
            "exp": now + 600,
        },
    )
    m2m_jwt = _sign_jwt(
        ed_priv,
        header={"alg": "EdDSA", "typ": "at+jwt", "kid": "ed-1"},
        claims={
            "iss": ISSUER,
            "aud": f"{PUBLIC_URL}/mcp",
            "azp": "svc-m2m-worker",
            "scope": "readonly write",
            "act": {"sub": "claire-batch"},
            "exp": now + 600,
        },
    )

    app = server.create_app(s, SimpleNamespace(provider=SimpleNamespace(name="mock")), resource_verifier=verifier)
    with TestClient(app, base_url=PUBLIC_URL) as client:
        # 1. PRM advertises the configured external issuer.
        prm = client.get("/.well-known/oauth-protected-resource")
        assert prm.status_code == 200
        assert prm.json()["authorization_servers"] == [ISSUER]

        # 2. Invalid Bearer on /mcp returns 401 + RFC 9728 WWW-Authenticate.
        bad_mcp = client.post(
            "/mcp",
            headers={"Authorization": "Bearer not.a.jwt"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "kb_list", "arguments": {}}},
        )
        assert bad_mcp.status_code == 401
        assert 'resource_metadata="http://127.0.0.1:8765/.well-known/oauth-protected-resource"' in bad_mcp.headers["www-authenticate"]

        # 3. Third-party CIMD token carrying `write` silently: reads succeed, writes block with client_write_approval_required.
        read_ok = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {alice_jwt}"},
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "kb_list", "arguments": {}}},
        )
        assert read_ok.status_code == 200
        assert "isError" not in read_ok.json()["result"] or not read_ok.json()["result"]["isError"]

        write_blocked_mcp = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {alice_jwt}"},
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "extract_read", "arguments": {"document_id": "doc_missing"}}},
        )
        assert write_blocked_mcp.status_code == 200
        blocked_payload = json.loads(write_blocked_mcp.json()["result"]["content"][0]["text"])
        assert blocked_payload["error"] == "client_write_approval_required"
        assert blocked_payload["approve_url"] == "/account/mcp"

        write_blocked_rest = client.post(
            "/api/client-extraction/stage",
            headers={"Authorization": f"Bearer {alice_jwt}"},
            json={"text": "hello"},
        )
        assert write_blocked_rest.status_code == 403
        assert write_blocked_rest.json()["error"] == "client_write_approval_required"
        assert 'scope="write"' in write_blocked_rest.headers["www-authenticate"]

        # 4. /account/mcp renders the pending_write client card; approve requires step-up auth.
        client.cookies.set("claire_session", stale_cookie, domain="127.0.0.1")
        page = client.get("/account/mcp")
        assert page.status_code == 200 and 'id="pref-mcp-rs-clients-card"' in page.text and cimd_client_id in page.text
        stale_approve = client.post(
            "/api/me/mcp/clients/approve",
            json={"client_id": cimd_client_id},
            headers={"Origin": PUBLIC_URL},
        )
        assert stale_approve.status_code == 401 and stale_approve.json()["error"] == "reauth_required"

        client.cookies.set("claire_session", fresh_cookie, domain="127.0.0.1")
        fresh_approve = client.post(
            "/api/me/mcp/clients/approve",
            json={"client_id": cimd_client_id},
            headers={"Origin": PUBLIC_URL},
        )
        assert fresh_approve.status_code == 200 and fresh_approve.json()["client"]["approved_max_scope"] == "write"

        # 5. Now the exact same token passes the write-scope guard.
        client.cookies.clear()
        write_allowed_mcp = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {alice_jwt}"},
            json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "extract_read", "arguments": {"document_id": "doc_missing"}}},
        )
        assert write_allowed_mcp.status_code == 200
        allowed_payload = json.loads(write_allowed_mcp.json()["result"]["content"][0]["text"])
        assert allowed_payload["error"] not in {"client_write_approval_required", "scope_insufficient"}

        # 6. Instant revocation rejects the exact same unexpired JWT with 401.
        client.cookies.set("claire_session", stale_cookie, domain="127.0.0.1")
        revoked = client.delete(f"/api/me/mcp/clients?client_id={cimd_client_id}", headers={"Origin": PUBLIC_URL})
        assert revoked.status_code == 200 and revoked.json()["revoked"] == 1

        client.cookies.clear()
        after_revoke = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {alice_jwt}"},
            json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "kb_list", "arguments": {}}},
        )
        assert after_revoke.status_code == 401

        # 7. RD8 M2M service account resolves to mapped account_id and caps max_scope to readonly.
        m2m_read = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {m2m_jwt}"},
            json={"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "kb_list", "arguments": {}}},
        )
        assert m2m_read.status_code == 200
        m2m_write = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {m2m_jwt}"},
            json={"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "extract_read", "arguments": {"document_id": "doc_missing"}}},
        )
        assert json.loads(m2m_write.json()["result"]["content"][0]["text"]) == {"error": "scope_insufficient", "required_scope": "write"}

        # 8. Suspended account fails closed on next Bearer request.
        conn = dbm.connect(s.db_file)
        conn.execute("UPDATE accounts SET status = 'suspended' WHERE id = ?", (alice.id,))
        conn.commit()
        conn.close()
        client.cookies.set("claire_session", fresh_cookie, domain="127.0.0.1")
        assert client.get("/api/me/mcp/clients").status_code == 404
        client.cookies.clear()
        assert client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {m2m_jwt}"},
            json={"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "kb_list", "arguments": {}}},
        ).status_code == 401
