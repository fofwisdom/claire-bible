"""Syndication audience isolation, KB inbox/relay (Decision 2B), Mastodon visibility (Decision 3), and leakage guard tests."""

from __future__ import annotations

import hashlib
import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image
from starlette.testclient import TestClient

from claire.accounts import user_home
from claire.api import federation_collection_routes, federation_quote_routes, server
from claire.api.accounts_routes import federation as federation_account_routes
from claire.api.accounts_routes import federation_notes
from claire.api.mastodon_api import routes as mastodon_routes
from claire.federation import opinions as opinions_mod
from claire.federation import portable, portable_migration
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_blocks as blocks_store
from claire.store import federation_client as client_store
from claire.store import federation_fills as fills_store
from claire.store import federation_media_uploads as uploads_store
from claire.store import federation_notes as notes_store
from claire.store import federation_opinions as opinions_store
from claire.store import kb_collab
from claire.store import permalinks
from claire.store.media import get_media_store
from claire.store.secrets import get_secret_service
from tests.test_federation_routes import ALICE_PUBLIC_ID, INTERNAL_PREFIX, NOW, _isolate, _store_fixture_keys, internal  # noqa: F401
from tests.test_mastodon_api import PUBLIC_URL, _bearer, _sign_in

ORIGIN = "https://claire.example.com"


def _app(settings: Any) -> Any:
    return server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))


def _cookie_headers(conn: Any, account_id: int, *, origin: str = ORIGIN) -> dict[str, str]:
    token = accounts_store.create_account_session(conn, account_id=account_id, scope="owner", now=float(NOW))
    conn.commit()
    return {"Cookie": f"__Host-claire_session={token}", "Origin": origin}


def _taken_checker(conn: Any):
    def _taken(number: int) -> bool:
        return conn.execute("SELECT 1 FROM federation_objects WHERE public_id=? UNION ALL SELECT 1 FROM federation_rendition_objects WHERE public_id=? UNION ALL SELECT 1 FROM federation_tombstones WHERE public_id=?", (number, number, number)).fetchone() is not None

    return _taken


def test_authoring_kb_targets_visibility_ceilings_and_quotes_boosts(internal) -> None:  # noqa: F401
    """End-to-end authoring flow: /kb-targets, non-public note guards, reply ceiling, quote/boost blocks, and timeline filter."""
    kb_num = 616412345678901234
    conn = dbm.connect_existing(internal.settings.db_file)
    try:
        alice_headers = _cookie_headers(conn, internal.alice)
        bob_headers = _cookie_headers(conn, internal.bob)
        conn.execute("UPDATE accounts SET status='active', username='bob_member', display_name='Bob' WHERE id=?", (internal.bob,))
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, created_at, updated_at, account_id, number) VALUES (70, 70, 'Team Alpha', 0, 1, 'real', 1, 1, NULL, ?)", (kb_num,))
        kb_collab.add_membership(conn, kb_id=70, account_id=internal.alice, role="member", state="active", now=1.0)
        conn.execute("INSERT INTO kf_received_grants (grant_iri, kb_iri, domain, account_id, published_at, end_time, received_at) VALUES ('https://remote.example/kf/grants/7', 'https://remote.example/ap/kb/77', 'remote.example', ?, 1.0, 2_000_000_000.0, 1.0)", (internal.alice,))
        conn.execute("INSERT INTO kf_remote_knowledge_bases (iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, payload, first_seen_at, seen_at, changed_at) VALUES ('https://remote.example/ap/kb/77', 'remote.example', 'https://remote.example/kb/77', 'Remote Research KB', '', 'real', 0, 0, 0, '{\"inbox\":\"https://remote.example/ap/kb/77/inbox\"}', 1.0, 1.0, 1.0)")
        conn.commit()
    finally:
        conn.close()

    with TestClient(_app(internal.settings), base_url=ORIGIN, follow_redirects=False) as tc:
        # GET /api/federation/kb-targets lists active local shared KBs and remote received grants.
        targets_res = tc.get(federation_notes.FEDERATION_KB_TARGETS_API_PATH, headers=alice_headers)
        assert targets_res.status_code == 200
        targets = targets_res.json()["targets"]
        target_pairs = [(t["label"], t["is_local"]) for t in targets]
        assert ("Team Alpha", True) in target_pairs and ("Remote Research KB", False) in target_pairs

        # Bob is not a member of Team Alpha, so his target list is empty and posting to Team Alpha fails 403.
        assert tc.get(federation_notes.FEDERATION_KB_TARGETS_API_PATH, headers=bob_headers).json()["targets"] == []
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=bob_headers, json={"content": "Intrusion", "visibility": "kb", "target_kb_number": str(kb_num)}).status_code == 403

        # Invalid visibility, missing direct recipients, and non-member @mention on local KB are refused.
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Bad vis", "visibility": "bogus"}).status_code == 422
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "No recips", "visibility": "direct"}).status_code == 422
        non_member = tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "@bob_member@claire.example.com secret", "visibility": "kb", "target_kb_number": str(kb_num)})
        assert non_member.status_code == 422 and non_member.json()["error"] == "non_member_mention"

        # Unlisted note succeeds, can be quoted and boosted, cannot be replied to as public, and is excluded from /tags.
        unl = tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Unlisted #unlistedonly", "visibility": "unlisted"})
        assert unl.status_code == 201 and unl.json()["note"]["visibility"] == "unlisted"
        unl_item_id = unl.json()["item_id"]
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Widen unlisted", "in_reply_to": unl_item_id, "visibility": "public"}).status_code == 422
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Unlisted reply", "in_reply_to": unl_item_id, "visibility": "unlisted"}).status_code == 201
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Quoting unlisted", "quote_of": unl_item_id}).status_code == 201
        assert tc.post(f"{federation_account_routes.FEDERATION_TIMELINE_API_PATH}/{unl_item_id}/boost", headers=alice_headers).status_code == 200
        assert "Unlisted #unlistedonly" not in tc.get("/tags/unlistedonly").text

        # Create followers, direct, and KB notes cleanly.
        fol = tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Followers #hidden_tag", "visibility": "followers"})
        assert fol.status_code == 201
        fol_id = fol.json()["note"]["id"]
        fol_item_id = fol.json()["item_id"]

        dm = tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "@dan@remote.example DM #secret_dm", "visibility": "direct", "direct_recipients": ["https://remote.example/users/dan"]})
        assert dm.status_code == 201
        dm_id = dm.json()["note"]["id"]
        dm_item_id = dm.json()["item_id"]

        kb_note = tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "KB internal #kb_only", "visibility": "kb", "target_kb_number": str(kb_num)})
        assert kb_note.status_code == 201
        kb_item_id = kb_note.json()["item_id"]
        assert kb_note.json()["note"]["target_kb_label"] == "Team Alpha"

        remote_kb = tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "To remote KB", "visibility": "kb", "target_kb_iri": "https://remote.example/ap/kb/77"})
        assert remote_kb.status_code == 201
        remote_kb_id = remote_kb.json()["note"]["id"]

        # Visibility is immutable on PATCH.
        assert tc.patch(f"{federation_notes.FEDERATION_NOTES_API_PATH}/{fol_id}", headers=alice_headers, json={"visibility": "public"}).status_code == 400

        # Reply visibility ceiling: cannot widen a followers or direct or KB parent.
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Widen", "in_reply_to": fol_item_id, "visibility": "public"}).status_code == 422
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Widen DM", "in_reply_to": dm_item_id, "visibility": "followers"}).status_code == 422
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Cross KB", "in_reply_to": kb_item_id, "visibility": "kb", "target_kb_iri": "https://remote.example/ap/kb/77"}).status_code == 422
        narrow_ok = tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Narrow DM", "in_reply_to": fol_item_id, "visibility": "direct", "direct_recipients": ["https://remote.example/users/dan"]})
        assert narrow_ok.status_code == 201

        # Cannot boost (403) or quote (422) non-public items.
        assert tc.post(f"{federation_account_routes.FEDERATION_TIMELINE_API_PATH}/{fol_item_id}/boost", headers=alice_headers).status_code == 403
        assert tc.post(f"{federation_account_routes.FEDERATION_TIMELINE_API_PATH}/{kb_item_id}/boost", headers=alice_headers).status_code == 403
        assert tc.post(federation_notes.FEDERATION_NOTES_API_PATH, headers=alice_headers, json={"content": "Quoting non-public", "quote_of": fol_item_id}).status_code == 422

        # Timeline filter ?visibility=kb isolates KB items.
        kb_tl = tc.get(f"{federation_notes.FEDERATION_TIMELINE_API_PATH}?visibility=kb", headers=alice_headers)
        assert kb_tl.status_code == 200
        assert all(item["visibility"] == "kb" for item in kb_tl.json()["items"])
        assert len(kb_tl.json()["items"]) == 2

    # Internal /notes/{id} returns kb_relay_inbox for remote KB and no permalink URL for non-public notes.
    rec_dm = internal.get(f"/notes/{dm_id}").json()
    assert rec_dm["url"] is None and rec_dm["visibility"] == "direct"
    rec_remote_kb = internal.get(f"/notes/{remote_kb_id}").json()
    assert rec_remote_kb["url"] is None and rec_remote_kb["kb_relay_inbox"] == "https://remote.example/ap/kb/77/inbox"


def test_all_14_public_and_api_audience_leakage_guards(internal) -> None:  # noqa: F401
    """Verify non-public notes and timeline items never leak via User Home, tags, Silvercord, opinions, outbox, collections, quotes, forwards, fills, migration, hashlinks, or media."""
    upload_bytes = io.BytesIO()
    Image.new("RGB", (20, 20), (10, 20, 30)).save(upload_bytes, format="PNG")
    raw_png = upload_bytes.getvalue()
    png_digest = f"z{hashlib.sha256(raw_png).hexdigest()}"
    store_key = "uploads/test/secret_followers.png"

    conn = dbm.connect_existing(internal.settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        store = accounts_store.AccountStore(conn)
        alice_acc = store.get(internal.alice)
        bob_acc = store.get(internal.bob)
        conn.execute("UPDATE accounts SET status='active', username='bob_viewer' WHERE id=?", (internal.bob,))
        conn.execute("INSERT INTO permalinks (token, kind, account_id, target, link_access, created_at) VALUES ('secretfolnote1234', 'note', ?, '916412345678901240', 0, 1)", (internal.alice,))
        conn.commit()
        salt = store.id_salt()
        taken = _taken_checker(conn)

        fol_note = notes_store.add_note(client, account_id=internal.alice, salt=salt, taken=taken, in_reply_to_iri=None, audience_iri=None, content_text="Followers secret #secretfol", content_html="<p>Followers secret #secretfol</p>", mentions=[], summary=None, sensitive=False, language="en", tags=["secretfol"], now=float(NOW), visibility="followers")
        # Override public_id to match pre-seeded token test.
        client.execute("UPDATE federation_notes SET public_id=916412345678901240, portable_path='/ap/objects/916412345678901240' WHERE public_id=?", (fol_note.public_id,))
        fol_note = notes_store.get_note(client, 916412345678901240)
        assert fol_note is not None

        dm_note = notes_store.add_note(client, account_id=internal.alice, salt=salt, taken=taken, in_reply_to_iri=f"{ORIGIN}/ap/objects/816412345678901234", audience_iri=None, content_text="Private reply #secretdm", content_html="<p>Private reply #secretdm</p>", mentions=[], summary=None, sensitive=False, language="en", tags=["secretdm"], now=float(NOW), visibility="direct", direct_recipients=[f"{ORIGIN}/ap/actors/{bob_acc.public_id}"])
        client.execute(
            "INSERT INTO federation_media_uploads (public_id, account_id, note_public_id, kind, media_type, store_key, digest_multibase, byte_size, status, created_at, updated_at) VALUES ('medsecret1', ?, ?, 'image', 'image/png', ?, ?, ?, 'ready', ?, ?)",
            (internal.alice, fol_note.public_id, store_key, png_digest, len(raw_png), float(NOW), float(NOW)),
        )
        # Seed a non-public received timeline item and a public filled timeline item.
        client_store.upsert_timeline_item(client, account_id=internal.alice, item={"object_iri": "https://remote.example/notes/fol-9", "url": None, "type": "Note", "author": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example"}, "name": None, "summary": None, "sensitive": False, "content_html": "<p>Hidden parent</p>", "language": "en", "attachments": [], "context": None, "in_reply_to": None, "quote": None, "quote_authorized": None, "visibility": "followers", "target_kb_iri": None, "direct_recipients": [], "published_at": float(NOW), "updated_at": None}, announced_by=None, in_timeline=True, now=float(NOW))
        client.execute("UPDATE federation_timeline_items SET filled=1 WHERE account_id=? AND object_iri='https://remote.example/notes/fol-9'", (internal.alice,))
        client.commit()
    finally:
        client.close()
        conn.close()

    # Store actual bytes in media store for media endpoint tests.
    import asyncio
    asyncio.run(get_media_store(internal.settings).put(store_key, raw_png, content_type="image/png"))

    conn = dbm.connect_existing(internal.settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        alice_headers = _cookie_headers(conn, internal.alice)
        bob_headers = _cookie_headers(conn, internal.bob)
        # Vector 1: User Home filters out non-public notes and non-public timeline items.
        store = accounts_store.AccountStore(conn)
        alice_acc = store.get(internal.alice)
        assert user_home._resolve_own_post(conn, client, account=alice_acc, post_id=fol_note.public_id) is None
        total_notes, _last, _monthly = user_home._note_stats(client, internal.alice, start_ts=0.0, end_ts=float(NOW + 100))
        assert total_notes == 0
        assert user_home._local_reply_entries(client, conn, [f"{ORIGIN}/ap/objects/816412345678901234"], origin=ORIGIN, handle_host="claire.example.com", actor_ids={internal.alice, internal.bob}, owner_actor_iri=f"{ORIGIN}/ap/actors/{ALICE_PUBLIC_ID}", object_iri=f"{ORIGIN}/ap/objects/816412345678901234") == []
        parent_entry, _own, _nxt = user_home._resolve_parent_post(conn, client, iri="https://remote.example/notes/fol-9", account=alice_acc, ancestors_by_iri={}, origin=ORIGIN, handle_host="claire.example.com", claire_hosts=set(), frame_base=None, frame_url_fn=None)
        assert parent_entry is None
        tl = user_home.build_user_home_timeline(conn, client, account=alice_acc, origin=ORIGIN, handle_host="claire.example.com", reader_account_id=internal.alice)
        assert all(entry["id"] != str(fol_note.public_id) and entry["id"] != str(dm_note.public_id) for entry in tl["items"])

        # Vector 4: Opinions module & delivered opinions filter non-public.
        assert opinions_mod.own_post(conn, client, fol_note.public_id) is None
        assert opinions_mod._local_replies(client, conn, [f"{ORIGIN}/ap/objects/816412345678901234"], ORIGIN, {internal.alice}) == []
        assert opinions_store.store_objects(client, f"{ORIGIN}/ap/objects/816412345678901234", [{"object_iri": "https://remote.example/notes/fol-9", "type": "Note", "author": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example"}, "content_html": "<p>Hidden</p>", "visibility": "followers"}], quoting=set(), delivered=set(), now=float(NOW)) == 0

        # Vector 6 & 7: Collection & Quote guards refuse non-public notes.
        assert federation_quote_routes.quoted_object(conn, client, fol_note.public_id, actor_ids=[internal.alice, internal.bob]) is None
        own_r, other_r = federation_collection_routes.known_replies(conn, client, origin=ORIGIN, public_id=816412345678901234, author_account_id=internal.alice, actor_ids=[internal.alice, internal.bob])
        assert all(str(dm_note.public_id) not in iri for iri in [*own_r, *other_r])

        # Vector 9: Fills ignore non-public items.
        fill = fills_store.request_fill(client, internal.bob, "https://remote.example/users/dan", now=float(NOW))
        assert fill is not None
        assert client.execute("SELECT COUNT(*) FROM federation_timeline_items WHERE account_id=? AND object_iri='https://remote.example/notes/fol-9'", (internal.bob,)).fetchone()[0] == 0
        assert fills_store.store_objects(client, fill, [{"object_iri": "https://remote.example/notes/fol-10", "type": "Note", "author": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example"}, "content_html": "<p>Hidden fill</p>", "visibility": "followers"}], followed={"https://remote.example/users/dan"}, retention_days=30, now=float(NOW)) == 0

        # Vector 11: Portable migration preserves non-public visibility.
        _store_fixture_keys(internal, internal.alice, "actor_keys")
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(internal.settings.data_dir))
        try:
            bundle = portable_migration.export_portable_bundle(
                conn,
                auth_conn,
                client,
                account_id=internal.alice,
                origin=ORIGIN,
                data_dir=internal.settings.data_dir,
                secret_service=get_secret_service(internal.settings.data_dir / "auth" / "master.key"),
                passphrase="passphrase-12345",
                now=float(NOW),
            )
        finally:
            auth_conn.close()
        exported = {str(n["public_id"]): n["visibility"] for n in bundle["notes"]}
        assert exported[str(fol_note.public_id)] == "followers" and exported[str(dm_note.public_id)] == "direct"
    finally:
        client.close()
        conn.close()

    # Vector 5 & 6 & 12: Internal outbox, featured-tags, collections, and hashlink block non-public notes.
    assert internal.get(f"/actors/{ALICE_PUBLIC_ID}/outbox").json()["total"] == 2
    assert internal.get(f"/actors/{ALICE_PUBLIC_ID}/featured-tags").json()["items"] == []
    assert internal.get(f"/objects/{fol_note.public_id}/collections/replies").status_code == 404
    assert internal.get(f"/hashlink/{png_digest}").status_code == 404

    # Public routes: Vector 2 (/tags), Vector 3 (Silvercord permalink + AP 303), Vector 4 (opinions), Vector 13 (/media/federation).
    with TestClient(_app(internal.settings), base_url=ORIGIN, follow_redirects=False) as tc:
        assert "Followers secret" not in tc.get("/tags/secretfol").text
        assert tc.get("/silvercord/secretfolnote1234").status_code == 404
        assert tc.get("/silvercord/secretfolnote1234", headers={"Accept": "application/activity+json"}).status_code == 404
        assert tc.get("/silvercord/secretfolnote1234/opinions").status_code == 404
        assert tc.post("/api/federation/opinions/item", headers=alice_headers, json={"object": f"{ORIGIN}/ap/objects/{fol_note.public_id}", "opinion": f"{ORIGIN}/ap/objects/{fol_note.public_id}"}).status_code == 404
        assert tc.post("/api/federation/opinions/item", headers=alice_headers, json={"object": f"{ORIGIN}/ap/objects/816412345678901234", "opinion": f"{ORIGIN}/ap/objects/{dm_note.public_id}"}).status_code == 404
        assert tc.post("/api/federation/posts/item", headers=bob_headers, json={"object": f"{ORIGIN}/ap/objects/{fol_note.public_id}"}).status_code == 404

        # Vector 13: /media/federation denies unauthorized bob and anonymous, allows owner alice with Cache-Control: private, no-store, and allows bob only after follow.
        assert tc.get("/media/federation/medsecret1").status_code == 404
        assert tc.get("/media/federation/medsecret1", headers=bob_headers).status_code == 404
        owner_media = tc.get("/media/federation/medsecret1", headers=alice_headers)
        assert owner_media.status_code == 200 and owner_media.headers["cache-control"] == "private, no-store"

        # When Bob becomes a follower of Alice, Bob can fetch followers-only note media (still private, no-store!).
        conn = dbm.connect_existing(internal.settings.db_file)
        try:
            store = accounts_store.AccountStore(conn)
            bob_acc = store.get(internal.bob)
            federation_store.upsert_follower(conn, account_id=internal.alice, actor_iri=f"{ORIGIN}/ap/actors/{bob_acc.public_id}", inbox_iri=f"{ORIGIN}/ap/actors/{bob_acc.public_id}/inbox", shared_inbox_iri=None, salt=store.id_salt(), now=float(NOW))
            conn.commit()
        finally:
            conn.close()
        follower_media = tc.get("/media/federation/medsecret1", headers=bob_headers)
        assert follower_media.status_code == 200 and follower_media.headers["cache-control"] == "private, no-store"


def test_authorize_object_kb_inbox_and_timeline_kb_relay_guards(internal) -> None:  # noqa: F401
    """Verify canonical actor matching in /authorize-object, /kb-inbox-events, and forged relay rejection in /timeline-events."""
    kb_num = 616412345678901234
    conn = dbm.connect_existing(internal.settings.db_file)
    client = client_db.connect_client_existing(client_db.client_db_path(internal.settings.db_file))
    try:
        store = accounts_store.AccountStore(conn)
        alice_acc = portable.ensure_account_portable_identity(conn, store.get(internal.alice), origin=ORIGIN, now=float(NOW))
        salt = store.id_salt()
        taken = _taken_checker(conn)
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, knowledge_type, created_at, updated_at, account_id, number) VALUES (71, 71, 'Shared Guard KB', 0, 1, 'real', 1, 1, NULL, ?)", (kb_num,))
        kb_collab.add_membership(conn, kb_id=71, account_id=internal.alice, role="member", state="active", now=1.0)
        conn.execute("INSERT INTO kf_grants (grant_iri, kb_number, actor_iri, domain, published_at, end_time) VALUES ('https://claire.example.com/kf/grants/88', ?, 'https://remote.example/users/carol', 'remote.example', 1.0, 2_000_000_000.0)", (kb_num,))
        federation_store.upsert_follower(conn, account_id=internal.alice, actor_iri="https://remote.example/users/dan", inbox_iri="https://remote.example/users/dan/inbox", shared_inbox_iri=None, salt=salt, now=float(NOW))
        fol = notes_store.add_note(client, account_id=internal.alice, salt=salt, taken=taken, in_reply_to_iri=None, audience_iri=None, content_text="Fol", content_html="<p>Fol</p>", mentions=[], summary=None, sensitive=False, language="en", tags=[], now=float(NOW), visibility="followers")
        kb_n = notes_store.add_note(client, account_id=internal.alice, salt=salt, taken=taken, in_reply_to_iri=None, audience_iri=None, content_text="KB", content_html="<p>KB</p>", mentions=[], summary=None, sensitive=False, language="en", tags=[], now=float(NOW), visibility="kb", target_kb_id=71, target_kb_iri=f"{ORIGIN}/ap/kb/{kb_num}")
        conn.commit()
        client.commit()
    finally:
        client.close()
        conn.close()

    def _ipost(path: str, payload: dict[str, Any]):
        return internal.call({"method": "POST", "path": f"{INTERNAL_PREFIX}{path}", "body": payload})

    # Author canonical ap:// DID URI matches local author for authorize-object.
    assert _ipost("/authorize-object", {"object_public_id": str(fol.public_id), "signer_actor_iri": None}).json() == {"allowed": False, "public": False}
    assert _ipost("/authorize-object", {"object_public_id": str(fol.public_id), "signer_actor_iri": "https://remote.example/users/stranger"}).json() == {"allowed": False, "public": False}
    assert _ipost("/authorize-object", {"object_public_id": str(fol.public_id), "signer_actor_iri": "https://remote.example/users/dan"}).json() == {"allowed": True, "public": False}
    assert _ipost("/authorize-object", {"object_public_id": str(fol.public_id), "signer_actor_iri": f"ap://{alice_acc.portable_did}/ap/actors/{alice_acc.public_id}"}).json() == {"allowed": True, "public": False}
    assert _ipost("/authorize-object", {"object_public_id": str(kb_n.public_id), "signer_actor_iri": "https://remote.example/users/carol"}).json() == {"allowed": True, "public": False}
    assert _ipost("/authorize-object", {"object_public_id": str(kb_n.public_id), "signer_actor_iri": "https://remote.example/users/dan"}).json() == {"allowed": False, "public": False}

    # KB inbox refuses non-member.
    bad_kb = _ipost("/kb-inbox-events", {
        "kb_number": str(kb_num),
        "activity_type": "Create",
        "activity_id": "https://remote.example/activities/kb-bad",
        "signer_actor_iri": "https://remote.example/users/stranger",
        "object": {"object_iri": "https://remote.example/notes/kb-bad", "url": None, "type": "Note", "author": {"iri": "https://remote.example/users/stranger", "name": None, "handle": "@stranger@remote.example"}, "name": None, "summary": None, "sensitive": False, "content_html": "<p>Nope</p>", "language": "en", "published_at": NOW, "updated_at": None, "attachments": [], "context": None, "in_reply_to": None, "quote": None, "quote_authorized": None, "poll": None, "visibility": "kb", "target_kb_iri": f"{ORIGIN}/ap/kb/{kb_num}", "direct_recipients": [], "translations": []},
        "deleted_iri": None,
        "verified_oip": False,
    })
    assert bad_kb.json()["accepted"] is False and bad_kb.json()["reason"] == "not_member"

    # Timeline rejects forged KB relay where signer does not match target_kb_iri, and ignores Announce of non-public object.
    forged = _ipost("/timeline-events", {
        "event_id": "https://remote.example/activities/forged-kb",
        "type": "Create",
        "recipient_public_id": None,
        "actor": {"iri": "https://remote.example/users/stranger", "inbox": "https://remote.example/users/stranger/inbox", "shared_inbox": None},
        "announced_by": None,
        "object_iri": "https://remote.example/notes/forged",
        "public": False,
        "object": {"object_iri": "https://remote.example/notes/forged", "url": None, "type": "Note", "author": {"iri": "https://remote.example/users/erin", "name": None, "handle": "@erin@remote.example"}, "name": None, "summary": None, "sensitive": False, "content_html": "<p>Forged</p>", "language": "en", "published_at": NOW, "updated_at": None, "attachments": [], "context": None, "in_reply_to": None, "quote": None, "quote_authorized": None, "poll": None, "visibility": "kb", "target_kb_iri": "https://remote.example/ap/kb/1", "direct_recipients": [], "translations": []},
        "parents": [],
        "actor_type": "Person",
        "mentioned": [],
        "in_reply_to": None,
        "relayed_by_kb_iri": "https://remote.example/ap/kb/1",
        "verified_by": "http-signature",
    })
    assert forged.json()["decision"] == "rejected" and forged.json()["reason"] == "invalid_object"

    boost_priv = _ipost("/timeline-events", {
        "event_id": "https://remote.example/activities/boost-priv",
        "type": "Announce",
        "recipient_public_id": None,
        "actor": {"iri": "https://remote.example/users/dan", "inbox": "https://remote.example/users/dan/inbox", "shared_inbox": None},
        "announced_by": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example"},
        "object_iri": "https://remote.example/notes/priv-9",
        "public": False,
        "object": {"object_iri": "https://remote.example/notes/priv-9", "url": None, "type": "Note", "author": {"iri": "https://remote.example/users/dan", "name": "Dan", "handle": "@dan@remote.example"}, "name": None, "summary": None, "sensitive": False, "content_html": "<p>Priv</p>", "language": "en", "published_at": NOW, "updated_at": None, "attachments": [], "context": None, "in_reply_to": None, "quote": None, "quote_authorized": None, "poll": None, "visibility": "followers", "target_kb_iri": None, "direct_recipients": [], "translations": []},
        "parents": [],
        "actor_type": "Person",
        "mentioned": [],
        "in_reply_to": None,
        "relayed_by_kb_iri": None,
        "verified_by": "http-signature",
    })
    assert boost_priv.json() == {"decision": "ignored", "reason": "not_public", "items": 0, "notices": [], "forward_actor_public_ids": []}


def test_mastodon_flare_hides_kb_items_from_all_read_endpoints(tmp_path: Path) -> None:  # noqa: F401
    """Decision 3: KB items never appear in Mastodon/Flare timelines, favourites, bookmarks, notifications, account statuses, or status_get/context/poll."""
    from tests.test_mastodon_api import _prepare

    settings, member_id = _prepare(tmp_path)
    conn = client_db.connect_client_existing(client_db.client_db_path(settings.db_file))
    try:
        kb_item = {
            "object_iri": "https://remote.example/notes/kb-hidden",
            "url": None,
            "type": "Question",
            "author": {"iri": "https://remote.example/users/bob", "name": "Bob", "handle": "@bob@remote.example"},
            "name": None,
            "summary": None,
            "sensitive": False,
            "content_html": "<p>KB Poll</p>",
            "language": "en",
            "attachments": [],
            "context": None,
            "in_reply_to": None,
            "quote": None,
            "quote_authorized": None,
            "poll": {"multiple": False, "options": [{"title": "Yes", "votes_count": 1}, {"title": "No", "votes_count": 0}], "voters_count": 1, "closed_at": time.time() + 600, "closed": False},
            "visibility": "kb",
            "target_kb_iri": "https://remote.example/ap/kb/1",
            "direct_recipients": [],
            "published_at": time.time(),
            "updated_at": None,
        }
        client_store.upsert_timeline_item(conn, account_id=member_id, item=kb_item, announced_by=None, in_timeline=True, now=time.time(), mention=True)
        kb_id = int(conn.execute("SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (member_id, kb_item["object_iri"])).fetchone()[0])
        conn.execute("UPDATE federation_timeline_items SET starred=1, favourited=1 WHERE id=?", (kb_id,))
        conn.commit()
    finally:
        conn.close()

    with TestClient(_app(settings), base_url=PUBLIC_URL) as tc:
        token, _app_info = _sign_in(tc, settings, member_id)
        auth = _bearer(token)
        assert tc.get("/api/v1/timelines/home", headers=auth).json() == []
        assert tc.get("/api/v1/bookmarks", headers=auth).json() == []
        assert tc.get("/api/v1/favourites", headers=auth).json() == []
        assert tc.get("/api/v1/notifications", headers=auth).json() == []
        assert tc.get(f"/api/v1/statuses/{kb_id}", headers=auth).status_code == 404
        assert tc.get(f"/api/v1/statuses/{kb_id}/context", headers=auth).status_code == 404
        assert tc.get(f"/api/v1/polls/{kb_id}", headers=auth).status_code == 404
        # _prepare seeds 2 public published articles; non-public notes must not increase statuses_count.
        creds_before = tc.get("/api/v1/accounts/verify_credentials", headers=auth).json()
        assert creds_before["statuses_count"] == 2
        priv = tc.post("/api/v1/statuses", headers=auth, json={"status": "Private follower post", "visibility": "private"})
        assert priv.status_code == 200
        assert tc.get("/api/v1/accounts/verify_credentials", headers=auth).json()["statuses_count"] == 2
