"""Tests for Wave 9 (FNU3c) portable identity export, import, Fedify Collective import, and Move migration."""

from __future__ import annotations

import asyncio
import base64
import copy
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
from claire.store import federation_media_uploads as uploads_store
from claire.store import federation_notes as notes_store
from claire.store import federation_profile_media as profile_media_store
from claire.store import actor_keys
from claire.store.media import LocalMediaStore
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


def test_portable_bundle_media_binary_bundling_and_validation(tmp_path: Any, _isolate) -> None:  # noqa: F811
    """Verify media_blobs export/import, 10 MiB / 25 MiB caps, SHA-256 verification, and relinking."""
    data_dir = tmp_path / "source"
    data_dir.mkdir(parents=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    client = client_db.connect_client_db(client_db.client_db_path(db_file))
    svc = get_secret_service(data_dir / "auth" / "master.key")
    store = accounts_store.AccountStore(conn)
    alice_id = store.create_member(username="alice_bundle", display_name="Alice", now=NOW).id
    store_target = LocalMediaStore(data_dir / "media", secret_service=svc)

    avatar_bytes = b"\x89PNG\r\n\x1a\navatar-bytes"
    header_bytes = b"\x89PNG\r\n\x1a\nheader-bytes"
    att_bytes = b"\x89PNG\r\n\x1a\nattachment-bytes"
    poster_bytes = b"\xff\xd8\xff\xe0poster-bytes"
    avatar_digest = portable.sha256_multibase(avatar_bytes)
    header_digest = portable.sha256_multibase(header_bytes)
    att_digest = portable.sha256_multibase(att_bytes)
    poster_digest = portable.sha256_multibase(poster_bytes)

    asyncio.run(store_target.put("federation/profile/av.png", avatar_bytes, "image/png"))
    asyncio.run(store_target.put("federation/profile/hd.png", header_bytes, "image/png"))
    profile_media_store.set_profile_media(
        conn, account_id=alice_id, slot="avatar", media_id="pm_av", store_key="federation/profile/av.png",
        media_type="image/png", byte_size=len(avatar_bytes), width=64, height=64, blurhash="L000", digest_multibase=avatar_digest, now=NOW,
    )
    profile_media_store.set_profile_media(
        conn, account_id=alice_id, slot="header", media_id="pm_hd", store_key="federation/profile/hd.png",
        media_type="image/png", byte_size=len(header_bytes), width=300, height=100, blurhash="L111", digest_multibase=header_digest, now=NOW,
    )

    asyncio.run(store_target.put("federation/uploads/att.mp4", att_bytes, "video/mp4"))
    asyncio.run(store_target.put("federation/uploads/att.poster.jpg", poster_bytes, "image/jpeg"))
    asyncio.run(store_target.put("federation/uploads/missing_type.svg", b"<svg/>", "image/svg+xml"))
    salt = store.id_salt()
    note = notes_store.add_note(
        client,
        account_id=alice_id,
        salt=salt,
        taken=lambda _: False,
        in_reply_to_iri=None,
        audience_iri=None,
        content_text="Video note",
        content_html="<p>Video note</p>",
        mentions=[],
        summary=None,
        sensitive=False,
        language="en",
        tags=[],
        attachments=[
            {
                "id": "fm_orig",
                "kind": "video",
                "url": "https://source.example/media/federation/fm_orig",
                "poster_url": "https://source.example/media/federation/fm_orig/poster",
                "media_type": "video/mp4",
                "digest_multibase": att_digest,
                "poster_digest_multibase": poster_digest,
            }
        ],
        now=NOW,
    )
    client.execute(
        "INSERT INTO federation_media_uploads (public_id, account_id, kind, status, store_key, poster_key, media_type, byte_size, width, height, blurhash, alt_text, note_public_id, created_at, updated_at, digest_multibase, poster_digest_multibase) "
        "VALUES ('fm_orig', ?, 'video', 'ready', 'federation/uploads/att.mp4', 'federation/uploads/att.poster.jpg', 'video/mp4', ?, 320, 240, 'L222', 'clip', ?, ?, ?, ?, ?)",
        (alice_id, len(att_bytes), note.public_id, NOW, NOW, att_digest, poster_digest),
    )
    # Oversized (> 10 MiB) attachment should be omitted without failing export.
    oversized = b"x" * (portable_migration.MAX_BUNDLE_MEDIA_BLOB_BYTES + 1)
    asyncio.run(store_target.put("federation/uploads/big.png", oversized, "image/png"))
    big_note = notes_store.add_note(
        client,
        account_id=alice_id,
        salt=salt,
        taken=lambda _: False,
        in_reply_to_iri=None,
        audience_iri=None,
        content_text="Big note",
        content_html="<p>Big note</p>",
        mentions=[],
        summary=None,
        sensitive=False,
        language="en",
        tags=[],
        attachments=[{"id": "fm_big", "kind": "image", "url": "https://source.example/media/federation/fm_big", "media_type": "image/png"}],
        now=NOW + 1,
    )
    client.execute(
        "INSERT INTO federation_media_uploads (public_id, account_id, kind, status, store_key, media_type, byte_size, alt_text, note_public_id, created_at, updated_at) "
        "VALUES ('fm_big', ?, 'image', 'ready', 'federation/uploads/big.png', 'image/png', ?, 'big', ?, ?, ?)",
        (alice_id, len(oversized), big_note.public_id, NOW + 1, NOW + 1),
    )
    conn.commit()
    client.commit()

    bundle_no_media = portable_migration.export_portable_bundle(
        conn, auth, client, account_id=alice_id, origin="https://source.example", data_dir=data_dir, secret_service=svc, passphrase="strong-migration-pass", include_media=False, now=NOW,
    )
    assert bundle_no_media["media_blobs"] == {} and bundle_no_media["media_total_bytes"] == 0 and bundle_no_media["media_omitted_count"] == 0

    bundle = portable_migration.export_portable_bundle(
        conn, auth, client, account_id=alice_id, origin="https://source.example", data_dir=data_dir, secret_service=svc, passphrase="strong-migration-pass", include_media=True, now=NOW,
    )
    assert bundle["profile"]["avatar_digest"] == avatar_digest
    assert bundle["profile"]["header_digest"] == header_digest
    assert set(bundle["media_blobs"]) == {avatar_digest, header_digest, att_digest, poster_digest}
    assert bundle["media_omitted_count"] == 1
    assert bundle["media_total_bytes"] == len(avatar_bytes) + len(header_bytes) + len(att_bytes) + len(poster_bytes)
    conn.close()
    auth.close()
    client.close()

    # Import into fresh destination server.
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir(parents=True)
    d_db = dest_dir / "claire.db"
    d_conn = dbm.connect(d_db)
    dbm.init_db(d_conn)
    d_auth = auth_db.connect_auth_db(auth_db.auth_db_path(dest_dir))
    d_client = client_db.connect_client_db(client_db.client_db_path(d_db))
    d_svc = get_secret_service(dest_dir / "auth" / "master.key")
    bob_id = accounts_store.AccountStore(d_conn).create_member(username="bob_dest", display_name="Bob", now=NOW).id

    # Tampered media digest is rejected before any DB writes.
    bad_digest = copy.deepcopy(bundle)
    bad_digest["media_blobs"][avatar_digest]["data_b64"] = base64.b64encode(b"tampered").decode("ascii")
    with pytest.raises(portable_migration.PortableMigrationError) as exc_info:
        portable_migration.import_portable_bundle(
            d_conn, d_auth, d_client, account_id=bob_id, origin="https://dest.example", data_dir=dest_dir, secret_service=d_svc, bundle=bad_digest, passphrase="strong-migration-pass", now=NOW,
        )
    assert exc_info.value.code == "invalid_media_digest"
    assert accounts_store.AccountStore(d_conn).get(bob_id).portable_did is None

    # Disallowed media type (SVG) is rejected before writes.
    bad_svg = copy.deepcopy(bundle)
    svg_raw = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    svg_dig = portable.sha256_multibase(svg_raw)
    bad_svg["media_blobs"][svg_dig] = {"media_type": "image/svg+xml", "kind": "image", "width": None, "height": None, "blurhash": None, "data_b64": base64.b64encode(svg_raw).decode("ascii")}
    with pytest.raises(portable_migration.PortableMigrationError) as svg_exc:
        portable_migration.import_portable_bundle(
            d_conn, d_auth, d_client, account_id=bob_id, origin="https://dest.example", data_dir=dest_dir, secret_service=d_svc, bundle=bad_svg, passphrase="strong-migration-pass", now=NOW,
        )
    assert svg_exc.value.code == "unsupported_media_type"

    # Total > 25 MiB media_blobs is rejected before writes.
    too_big = copy.deepcopy(bundle)
    chunk_9m = b"z" * (9 * 1024 * 1024)
    for idx in range(3):
        blob_bytes = bytes([65 + idx]) + chunk_9m
        dig = portable.sha256_multibase(blob_bytes)
        too_big["media_blobs"][dig] = {"media_type": "image/png", "kind": "image", "width": 10, "height": 10, "blurhash": None, "data_b64": base64.b64encode(blob_bytes).decode("ascii")}
    with pytest.raises(portable_migration.PortableMigrationError) as total_exc:
        portable_migration.import_portable_bundle(
            d_conn, d_auth, d_client, account_id=bob_id, origin="https://dest.example", data_dir=dest_dir, secret_service=d_svc, bundle=too_big, passphrase="strong-migration-pass", now=NOW,
        )
    assert total_exc.value.code == "file_too_large"

    updated, counts = portable_migration.import_portable_bundle(
        d_conn, d_auth, d_client, account_id=bob_id, origin="https://dest.example", data_dir=dest_dir, secret_service=d_svc, bundle=bundle, passphrase="strong-migration-pass", now=NOW,
    )
    assert counts["notes"] == 2
    assert updated.avatar_media_key is not None and updated.header_media_key is not None
    pm_map = profile_media_store.list_account_profile_media(d_conn, bob_id)
    assert pm_map["avatar"].digest_multibase == avatar_digest and pm_map["header"].digest_multibase == header_digest
    dest_store = LocalMediaStore(dest_dir / "media", secret_service=d_svc)
    avatar_obj = asyncio.run(dest_store.get(pm_map["avatar"].store_key))
    header_obj = asyncio.run(dest_store.get(pm_map["header"].store_key))
    assert avatar_obj is not None and avatar_obj.body == avatar_bytes
    assert header_obj is not None and header_obj.body == header_bytes

    restored_notes = notes_store.list_notes(d_client, bob_id, limit=10)
    video_note = next(n for n in restored_notes if n.content_text == "Video note")
    relinked_att = video_note.attachments[0]
    assert relinked_att["id"] != "fm_orig"
    assert relinked_att["url"] == f"https://dest.example/media/federation/{relinked_att['id']}"
    assert relinked_att["poster_url"] == f"https://dest.example/media/federation/{relinked_att['id']}/poster"
    assert relinked_att["digest_multibase"] == att_digest
    upload_row = uploads_store.get_upload_by_public_id(d_client, relinked_att["id"])
    assert upload_row is not None and upload_row.note_public_id == video_note.public_id and upload_row.digest_multibase == att_digest
    assert upload_row.store_key is not None
    att_obj = asyncio.run(dest_store.get(upload_row.store_key))
    assert att_obj is not None and att_obj.body == att_bytes
    assert upload_row.poster_key is not None
    poster_obj = asyncio.run(dest_store.get(upload_row.poster_key))
    assert poster_obj is not None and poster_obj.body == poster_bytes
    d_conn.close()
    d_auth.close()
    d_client.close()


def test_portable_move_lock_and_unlock_route(env: Any) -> None:
    """Verify move lock_after_move flag, moved_locked state, and step-up authenticated /unlock route."""
    c = env.client
    _refresh_step_up(env.settings, env.alpha_session)

    # Export route accepts include_media flag.
    exp_no_media = c.request("POST", f"{PORTABLE_API}/export", session=env.alpha_session, json={"passphrase": "strong-migration-pass", "include_media": False})
    assert exp_no_media.status_code == 200 and exp_no_media.json()["media_blobs"] == {}

    # Move with lock_after_move=True (default) locks the account.
    moved = c.request("POST", f"{PORTABLE_API}/move", session=env.alpha_session, json={"target_actor_iri": "https://moved.example/users/alpha"})
    assert moved.status_code == 200
    assert moved.json()["portable"]["moved_to"] == "https://moved.example/users/alpha"
    assert moved.json()["portable"]["moved_locked"] is True

    state = c.request("GET", PORTABLE_API, session=env.alpha_session)
    assert state.status_code == 200 and state.json()["moved_locked"] is True

    # Unlock requires step-up authentication.
    _db(
        env.settings,
        lambda conn: (
            conn.execute("UPDATE auth_sessions SET authenticated_at=?", (time.time() - 3600,)),
            conn.commit(),
        ),
    )
    reauth = c.request("POST", f"{PORTABLE_API}/unlock", session=env.alpha_session)
    assert reauth.status_code == 401 and reauth.json()["error"] == "reauth_required"

    _refresh_step_up(env.settings, env.alpha_session)
    unlocked = c.request("POST", f"{PORTABLE_API}/unlock", session=env.alpha_session)
    assert unlocked.status_code == 200 and unlocked.json()["unlocked"] is True
    assert unlocked.json()["portable"]["moved_to"] is None and unlocked.json()["portable"]["moved_locked"] is False

    # Move with lock_after_move=False keeps moved_locked=False.
    moved_unlocked = c.request("POST", f"{PORTABLE_API}/move", session=env.alpha_session, json={"target_actor_iri": "https://moved2.example/users/alpha", "lock_after_move": False})
    assert moved_unlocked.status_code == 200
    assert moved_unlocked.json()["portable"]["moved_to"] == "https://moved2.example/users/alpha"
    assert moved_unlocked.json()["portable"]["moved_locked"] is False
