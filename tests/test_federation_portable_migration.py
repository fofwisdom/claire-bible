"""Tests for Wave 9 (FNU3c) portable identity export, import, Fedify Collective import, and Move migration."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from starlette.testclient import TestClient

from claire.api import federation_routes, server
from claire.federation import portable, portable_migration
from claire.store import accounts as accounts_store
from claire.store import auth_db, client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_blocks as blocks_store
from claire.store import federation_client as client_store
from claire.store import federation_notes as notes_store
from claire.store import actor_keys
from claire.store.secrets import SecretService, get_secret_service
from tests.test_federation_console import ALPHA_PUBLIC_ID, BETA_PUBLIC_ID, PUBLIC_URL, _Client, _db, _isolate, _prepare, _session  # noqa: F401
from tests.test_federation_media import _Sidecar

PORTABLE_API = "/api/account/federation/portable"
NOW = 1800003000.0


def _refresh_step_up(settings: Any, token: str) -> None:
    """Refresh session recent-auth timestamp so step-up routes succeed."""
    _db(
        settings,
        lambda conn: (
            conn.execute("UPDATE auth_sessions SET authenticated_at=?", (time.time(),)),
            conn.commit(),
        ),
    )


@pytest.fixture
def env(tmp_path: Any, monkeypatch: pytest.MonkeyPatch):
    settings, alpha, beta = _prepare(tmp_path)
    _db(settings, lambda conn: conn.execute("UPDATE accounts SET profile_public=1 WHERE id IN (?, ?)", (alpha, beta)))
    monkeypatch.setenv("CLAIRE_FEDIFY_URL", "http://sidecar.local")
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield SimpleNamespace(
            client=_Client(tc),
            raw=tc,
            sidecar=_Sidecar(settings),
            settings=settings,
            alpha=alpha,
            beta=beta,
            alpha_session=_session(settings, alpha),
            beta_session=_session(settings, beta),
        )


def test_v81_outbox_move_migration_and_crypto_roundtrip(tmp_path, _isolate):  # noqa: F811
    """Verify claire.db v81 adds 'move' to federation_outbox CHECK and PBKDF2/AES-GCM key encryption + multibase parsing match DIDs."""
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    conn.execute("DROP TABLE federation_outbox")
    conn.execute(
        """CREATE TABLE federation_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('create', 'update', 'delete', 'update_actor', 'delete_actor')),
            object_public_id INTEGER,
            status TEXT NOT NULL CHECK (status IN ('pending', 'handed_off', 'rejected')),
            lease_until REAL,
            error_code TEXT,
            created_at REAL NOT NULL,
            handed_off_at REAL
        )"""
    )
    conn.execute("INSERT INTO federation_outbox (account_id, kind, object_public_id, status, created_at) VALUES (2, 'update_actor', NULL, 'pending', 1.0)")
    conn.execute("UPDATE meta SET value='80' WHERE key='schema_version'")
    conn.commit()
    dbm.init_db(conn)
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 81
    task = federation_store.add_outbox_task(conn, account_id=2, kind="move", object_public_id=None, now=NOW)
    assert task.kind == "move"
    conn.close()

    # Raw private key parsing supports JWK and base58-btc multibase with 0x80 0x26 multicodec prefix.
    priv = ed25519.Ed25519PrivateKey.generate()
    seed = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    expected_did = f"did:key:z{actor_keys.encode_base58btc(b'\xed\x01' + pub)}"
    mb_priv = f"z{actor_keys.encode_base58btc(b'\x80\x26' + seed)}"
    parsed = portable_migration.parse_raw_private_key(mb_priv, expected_did=expected_did)
    assert actor_keys.portable_did_from_public_jwk(parsed) == expected_did

    encrypted = portable_migration.encrypt_portable_key(parsed, portable_did=expected_did, passphrase="correct horse battery staple")
    assert encrypted["iterations"] == portable_migration.PBKDF2_ITERATIONS
    assert portable_migration.decrypt_portable_key(encrypted, portable_did=expected_did, passphrase="correct horse battery staple") == parsed
    with pytest.raises(portable_migration.PortableMigrationError) as bad_pw:
        portable_migration.decrypt_portable_key(encrypted, portable_did=expected_did, passphrase="wrong passphrase here")
    assert bad_pw.value.code == "invalid_passphrase"


def test_e2e_portable_export_claire_import_raw_import_and_move(env: Any, tmp_path: Any) -> None:
    """Verify /api/account/federation/portable* export, Claire-to-Claire import, Fedify Collective import, outbound Move, and inbound Move."""
    c, sc = env.client, env.sidecar

    # Seed blocked domain to verify gateway/alias/move domain block guards.
    _db(
        env.settings,
        lambda conn: (
            federation_store.set_moderation_rule(conn, "blocked.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=NOW),
            conn.commit(),
        ),
    )

    # 1. GET & PATCH portable identity settings (gateways + aliases).
    state = c.request("GET", PORTABLE_API, session=env.alpha_session)
    assert state.status_code == 200
    alpha_did = state.json()["portable_did"]
    assert alpha_did.startswith("did:key:z6Mk") and state.json()["compatible_id"].startswith(f"{PUBLIC_URL}/.well-known/apgateway/{alpha_did}")

    blocked_gw = c.request("PATCH", PORTABLE_API, session=env.alpha_session, json={"gateways": ["https://blocked.example"]})
    assert blocked_gw.status_code == 400 and blocked_gw.json()["error"] == "blocked_domain"

    patched = c.request(
        "PATCH",
        PORTABLE_API,
        session=env.alpha_session,
        json={"gateways": ["https://mirror.example"], "aliases": ["https://old.example/users/alice"]},
    )
    assert patched.status_code == 200
    assert patched.json()["gateways"] == [PUBLIC_URL, "https://mirror.example"]
    assert patched.json()["aliases"] == ["https://old.example/users/alice"]

    # Seed a follower, a following, and a note with attachments on alpha before export.
    def _seed_alpha_graph() -> None:
        conn = dbm.connect_existing(env.settings.db_file)
        client = client_db.connect_client_existing(client_db.client_db_path(env.settings.db_file))
        try:
            salt = accounts_store.AccountStore(conn).id_salt()
            federation_store.upsert_follower(conn, account_id=env.alpha, actor_iri="https://remote.example/users/f1", inbox_iri="https://remote.example/users/f1/inbox", shared_inbox_iri=None, salt=salt, now=NOW)
            conn.commit()
            f_row, _ = client_store.add_following(client, account_id=env.alpha, request="https://remote.example/users/carol", now=NOW)
            client_store.resolve_following(client, f_row.id, actor_iri="https://remote.example/users/carol", actor_type="Person", inbox_iri="https://remote.example/users/carol/inbox", shared_inbox_iri=None, display_name="Carol", now=NOW)
            client_store.set_following_state(client, f_row.id, "accepted", now=NOW)
            notes_store.add_note(
                client,
                account_id=env.alpha,
                salt=salt,
                taken=lambda _: False,
                in_reply_to_iri=None,
                audience_iri=None,
                content_text="Exported portable note",
                content_html="<p>Exported portable note</p>",
                mentions=[],
                summary=None,
                sensitive=False,
                language="en",
                tags=[],
                attachments=[{"id": "fm_1", "kind": "image", "url": f"{PUBLIC_URL}/media/federation/fm_1", "media_type": "image/png", "digest_multibase": portable.sha256_multibase(b"img")}],
                portable_path="/notes/exported-1",
                now=NOW,
            )
            client.commit()
        finally:
            client.close()
            conn.close()

    _seed_alpha_graph()

    # 2. Export requires step-up auth and passphrase >= 12 chars.
    _db(
        env.settings,
        lambda conn: (
            conn.execute("UPDATE auth_sessions SET authenticated_at=?", (time.time() - 3600,)),
            conn.commit(),
        ),
    )
    reauth_needed = c.request("POST", f"{PORTABLE_API}/export", session=env.alpha_session, json={"passphrase": "long passphrase 123"})
    assert reauth_needed.status_code == 401 and reauth_needed.json()["error"] == "reauth_required"

    _refresh_step_up(env.settings, env.alpha_session)
    weak = c.request("POST", f"{PORTABLE_API}/export", session=env.alpha_session, json={"passphrase": "short"})
    assert weak.status_code == 400 and weak.json()["error"] == "weak_passphrase"

    exported = c.request("POST", f"{PORTABLE_API}/export", session=env.alpha_session, json={"passphrase": "strong-migration-pass"})
    assert exported.status_code == 200
    bundle = exported.json()
    assert bundle["format"] == "claire-portable-v1" and bundle["portable_did"] == alpha_did
    assert len(bundle["followers"]) == 1 and len(bundle["following"]) == 1 and len(bundle["notes"]) == 1
    assert bundle["notes"][0]["portable_path"] == "/notes/exported-1"

    # 3. Duplicate DID import onto beta is refused with 409 did_already_registered while alpha holds alpha_did.
    dup = c.request("POST", f"{PORTABLE_API}/import", session=env.beta_session, json={"mode": "bundle", "bundle": bundle, "passphrase": "strong-migration-pass"})
    assert dup.status_code == 409 and dup.json()["error"] == "did_already_registered"

    # Simulate another server (clear alpha's portable_did on source or import into a fresh account once released).
    _db(
        env.settings,
        lambda conn: (
            conn.execute("UPDATE accounts SET portable_did=NULL WHERE id=?", (env.alpha,)),
            conn.commit(),
        ),
    )
    bad_pw = c.request("POST", f"{PORTABLE_API}/import", session=env.beta_session, json={"mode": "bundle", "bundle": bundle, "passphrase": "wrong-passphrase-xyz"})
    assert bad_pw.status_code == 400 and bad_pw.json()["error"] == "invalid_passphrase"

    imported = c.request("POST", f"{PORTABLE_API}/import", session=env.beta_session, json={"mode": "bundle", "bundle": bundle, "passphrase": "strong-migration-pass"})
    assert imported.status_code == 200
    imp_data = imported.json()
    assert imp_data["portable"]["portable_did"] == alpha_did
    assert imp_data["imported"] == {"notes": 1, "followers": 1, "following": 1}

    # Imported custom portable note path resolves through /internal/federation/v1/portable.
    resolved_note = sc.call("GET", f"/portable?did={alpha_did}&path=/notes/exported-1")
    assert resolved_note.status_code == 200 and resolved_note.json()["kind"] == "note"

    # 4. Raw Fedify Collective import onto beta with custom actor_path and previous_actor_iri.
    priv2 = ed25519.Ed25519PrivateKey.generate()
    seed2 = priv2.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub2 = priv2.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    collective_did = f"did:key:z{actor_keys.encode_base58btc(b'\xed\x01' + pub2)}"
    mb_priv2 = f"z{actor_keys.encode_base58btc(b'\x80\x26' + seed2)}"
    raw_imp = c.request(
        "POST",
        f"{PORTABLE_API}/import",
        session=env.beta_session,
        json={
            "mode": "raw",
            "portable_did": collective_did,
            "private_key": mb_priv2,
            "actor_path": "/users/collective_beta",
            "previous_gateways": ["https://collective.example"],
            "previous_actor_iri": "https://old-instance.example/users/beta",
        },
    )
    assert raw_imp.status_code == 200
    raw_state = raw_imp.json()["portable"]
    assert raw_state["portable_did"] == collective_did
    assert raw_state["actor_path"] == "/users/collective_beta"
    assert raw_state["gateways"] == [PUBLIC_URL, "https://collective.example"]
    assert "https://old-instance.example/users/beta" in raw_state["aliases"]
    assert sc.call("GET", f"/portable?did={collective_did}&path=/users/collective_beta").json()["public_id"] == str(BETA_PUBLIC_ID)

    # 5. Outbound Move queues "move" + "update_actor" and blocks conflicting second Move.
    self_move = c.request("POST", f"{PORTABLE_API}/move", session=env.beta_session, json={"target_actor_iri": raw_state["compatible_id"]})
    assert self_move.status_code == 400 and self_move.json()["error"] == "self_move"

    moved = c.request("POST", f"{PORTABLE_API}/move", session=env.beta_session, json={"target_actor_iri": "https://new-home.example/users/beta"})
    assert moved.status_code == 200 and moved.json()["queued"] is True
    assert moved.json()["portable"]["moved_to"] == "https://new-home.example/users/beta"
    assert sc.call("GET", f"/actors/{BETA_PUBLIC_ID}").json()["moved_to"] == "https://new-home.example/users/beta"

    different_move = c.request("POST", f"{PORTABLE_API}/move", session=env.beta_session, json={"target_actor_iri": "https://other-home.example/users/beta"})
    assert different_move.status_code == 409 and different_move.json()["error"] == "already_moved"

    outbox = sc.call("GET", "/outbox-tasks?limit=10").json()["tasks"]
    assert any(t["kind"] == "move" and t["actor_public_id"] == str(BETA_PUBLIC_ID) and t["object_public_id"] is None for t in outbox)

    # 6. Inbound Move migrates followers and replaces accepted followings with pending follow to new target.
    move_res = sc.call(
        "POST",
        "/inbox-events",
        {
            "event_id": "https://remote.example/activities/move-carol",
            "type": "Move",
            "object_type": None,
            "recipient_public_id": None,
            "actor": {"iri": "https://remote.example/users/carol", "inbox": "https://remote.example/users/carol/inbox", "shared_inbox": None},
            "object_iri": "https://remote.example/users/carol",
            "target_iri": "https://moved.example/users/carol",
            "object_iris": [],
            "report_content": None,
            "vote_option": None,
            "verified_by": "http-signature",
        },
    )
    assert move_res.status_code == 200 and move_res.json()["decision"] == "accepted"

    client = client_db.connect_client_existing(client_db.client_db_path(env.settings.db_file), readonly=True)
    try:
        pending_follows = client.execute("SELECT request, state FROM federation_following WHERE account_id=?", (env.beta,)).fetchall()
        assert ("https://moved.example/users/carol", "pending") in [tuple(r) for r in pending_follows]
        tasks = [tuple(r) for r in client.execute("SELECT kind, target_iri FROM federation_client_outbox WHERE account_id=? AND status='pending'", (env.beta,))]
        assert ("follow", "https://moved.example/users/carol") in tasks
    finally:
        client.close()
