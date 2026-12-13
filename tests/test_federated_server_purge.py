"""The purge of a federated server (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 9; unit FS6).

One Claire server (B) is a real app with real ``claire.db`` and ``client.db`` files and the local media store. The data of four other hosts goes into each store of Section 9 through the store functions, and an ``Offer`` of each host goes through the internal route of the sidecar and the inbox journal: thus each host has a pending copy of its document in a knowledge base of B. The hosts are the purged domain, a subdomain of it, a domain whose name ends with the same text, and another domain. The test then reads each text cell of the two databases: after the purge no cell names the purged domain, and each cell of the other hosts stays.
"""

from __future__ import annotations

import asyncio
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from claire.federation import known_servers, server_purge
from claire.federation.knowledge import actors, grants, handlers, journal, outbox, remote_documents, remote_kbs, vocabulary
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_client as client_store
from claire.store import federation_fills as fills_store
from claire.store import federation_media as media_store
from claire.store import federation_opinions as opinions_store
from claire.store import federation_quotes as quotes_store
from claire.store import notifications as notifications_store
from claire.store import plus_ones
from claire.store import themes as themes_store
from claire.store.media import get_media_store
from claire.store.secrets import reset_secret_service
from tests.knowledge_federation_servers import KfWorld, fixture
from tests.test_contributions import no_llm  # noqa: F401 (fixture)

PURGED = "purged.example"
SUBDOMAIN = "sub.purged.example"
LOOK_ALIKE = "notpurged.example"
OTHER = "other.example"
HOSTS = (PURGED, SUBDOMAIN, LOOK_ALIKE, OTHER)
# The tables that keep the purged domain on purpose: the moderation rule stays (rule 1), and the record of the purge is for the sidecar.
KEPT_TABLES = {"federation_domain_moderation", "federation_server_purges"}
_HASHES = iter(f"{n:064x}" for n in range(1, 10_000))


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "66" * 32)
    monkeypatch.setattr(journal, "HANDLERS", {})
    handlers.install()
    reset_secret_service()
    yield
    reset_secret_service()


@pytest.fixture
def b(tmp_path: Path):
    world = KfWorld(tmp_path, "https://b.example")
    yield world
    world.close()


def _actor(host: str, name: str = "fan") -> str:
    return f"https://{host}/users/{name}"


def _offer(kb_actor: str, host: str, *, capability: str | None = None) -> dict[str, Any]:
    """An ``Offer`` of an account of ``host`` with a document of its own (as the tests of unit KF4 make it)."""
    actor = f"https://{host}/ap/actors/1846000000000000001"
    extraction = vocabulary.build_extraction({"summary": "A city.", "key_claims": [], "entities": [{"name": "Korea", "type": "Concept", "aliases": [], "observations": [], "proposed_type": None}], "relations": []}, {})
    iri = f"{actor}/documents/doc_1"
    document = vocabulary.build_document({"title": f"Title of {host}", "content_html": f"<p>{host}</p>", "canonical_url": f"https://{host}/notes/1", "content_hash": next(_HASHES), "published": 1_700_000_000.0, "updated": None}, {"id": iri, "attributed_to": actor, "origin": None, "root": iri}, extraction)
    contribution = vocabulary.build_contribution(document=document, attributed_to=actor, knowledge_base=kb_actor, contribution_id=None, automatic=False, knowledge_type="real")
    return vocabulary.build_offer(activity_id=f"{actor}#offers/1", contribution=contribution, capability=capability)


def _client(world: KfWorld) -> sqlite3.Connection:
    return client_db.connect_client_db(client_db.client_db_path(world.settings.db_file))


def _put_file(world: KfWorld, key: str) -> None:
    asyncio.run(get_media_store(world.settings).put(key, b"\x89PNG data", "image/png"))


def _file_exists(world: KfWorld, key: str) -> bool:
    return asyncio.run(get_media_store(world.settings).head(key)) is not None


def _fill_claire_db(world: KfWorld, kb: dict[str, Any], theme_id: int, host: str) -> None:
    now = world.now
    number = int(kb["number"])
    kb_actor = f"{world.origin}/ap/kb/{number}"
    server_actor = f"https://{host}/ap/actors/server"
    remote_kb = f"https://{host}/ap/kb/7"

    def _fill(conn: sqlite3.Connection) -> None:
        known_servers.note_contact(conn, host, source="admin", added_by=1, now=now)
        federation_store.upsert_follower(conn, account_id=2, actor_iri=_actor(host), inbox_iri=f"{_actor(host)}/inbox", shared_inbox_iri=f"https://{host}/inbox", salt=accounts_store.AccountStore(conn).id_salt(), now=now)
        actors.add_follower(conn, number, actor_iri=server_actor, domain=host, follow_iri=f"{server_actor}#follows/1", now=now)
        item = {k: v for k, v in fixture("objects", "knowledge_base").items() if k != "@context"}
        remote_kbs._store(conn, {**item, "id": remote_kb, "url": f"https://{host}/kb/7/", "inbox": f"{remote_kb}/inbox", "outbox": f"{remote_kb}/outbox", "followers": f"{remote_kb}/followers", vocabulary.DOCUMENTS: f"{remote_kb}/documents"}, host, None, now=now)
        record = remote_kbs.get_by_iri(conn, remote_kb)
        assert record is not None
        themes_store.set_admin_remote_member(conn, theme_id=theme_id, remote_kb_id=record.id, pinned=True, excluded=False)
        remote_documents.request_listing(conn, record, now=now)
        conn.execute("INSERT INTO kf_remote_documents (kb_iri, iri, title, url, content_hash, published, seen_at) VALUES (?, ?, 'Listed', ?, ?, '2026-11-16T12:00:00Z', ?)", (remote_kb, f"{remote_kb}/documents/1", f"https://{host}/notes/listed", next(_HASHES), now))
        conn.execute("INSERT INTO kf_remote_kb_reads (domain, last_read_at, stored_count) VALUES (?, ?, 1)", (host, now))
        conn.execute("INSERT INTO kf_follows (kb_iri, domain, follow_iri, state, created_at) VALUES (?, ?, ?, 'accepted', ?)", (remote_kb, host, f"{world.origin}/ap/actors/server#follows/{host}", now))
        conn.execute("INSERT INTO kf_outbound_offers (offer_iri, account_id, kb_iri, domain, source_document_id, state, created_at) VALUES (?, 2, ?, ?, 'doc_x', 'pending', ?)", (f"{world.origin}/ap/actors/2#offers/{host}", remote_kb, host, now))
        grants.give(conn, kb_number=number, iri=grants.grant_iri(kb_actor), actor_iri=f"https://{host}/ap/actors/1846000000000000001", domain=host, account_id=2, now=now)
        assert grants.receive(conn, iri=f"{remote_kb}#grants/1", kb_iri=remote_kb, domain=host, account_id=2, published_at=now, end_time=now + 86400, now=now) == "stored"
        conn.execute("INSERT INTO remote_renditions (iri, domain, source_key, template, account_iri, name, body_iri, body_hash, fetched_at, expires_at) VALUES (?, ?, 'key1', 'summary', ?, 'Rendition', ?, ?, ?, ?)", (f"https://{host}/ap/objects/9", host, _actor(host), f"https://{host}/ap/objects/9/body", next(_HASHES), now, now + 86400))
        conn.execute("INSERT INTO remote_rendition_indexes (domain, source_key, asked_at, status) VALUES (?, 'key1', ?, 'done')", (host, now))
        federation_store.record_body_reader(conn, 1846000000000000300, server_actor, now=now)
        plus_ones.add(conn, 1846000000000000300, actor_iri=_actor(host), actor_host=host, activity_iri=f"{_actor(host)}#plus/1", now=now)
        conn.execute("INSERT INTO account_plus_ones (account_id, rendition_iri, author_iri, activity_iri, created_at) VALUES (2, ?, ?, ?, ?)", (f"https://{host}/ap/objects/9", _actor(host), f"{world.origin}/ap/actors/2#plus/{host}", now))

    world.db(_fill)


def _fill_client_db(world: KfWorld, host: str) -> dict[str, str]:
    """The data of ``host`` in ``client.db``. Return the store keys of its media files: ``own`` (a file on the host), ``cdn`` (a file on another host that only the items of ``host`` use)."""
    now = world.now
    own_url = f"https://{host}/media/a.png"
    cdn_url = f"https://cdn.files.test/{host}/b.png"
    client = _client(world)
    try:
        following, _new = client_store.add_following(client, account_id=2, request=f"@fan@{host}", now=now)
        client_store.resolve_following(client, following.id, actor_iri=_actor(host), actor_type="Person", inbox_iri=f"{_actor(host)}/inbox", shared_inbox_iri=None, display_name=f"Fan of {host}", now=now)
        client_store.add_following(client, account_id=2, request=f"@waiting@{host}", now=now)
        author = {"iri": _actor(host), "name": "Fan", "handle": f"@fan@{host}"}
        client_store.upsert_timeline_item(client, account_id=2, item={"object_iri": f"https://{host}/notes/1", "type": "Note", "author": author, "content_html": f'<p>Post <img src="{cdn_url}"></p>', "attachments": [{"url": own_url, "media_type": "image/png"}]}, announced_by=None, in_timeline=True, now=now)
        # A boost by an actor of the host of a post of another server.
        client_store.upsert_timeline_item(client, account_id=2, item={"object_iri": f"https://elsewhere.test/notes/{host}", "type": "Note", "author": {"iri": "https://elsewhere.test/users/x", "name": "X"}, "content_html": "<p>Boosted</p>"}, announced_by=author, in_timeline=True, now=now)
        own_object = f"{world.origin}/ap/objects/1846000000000000300"
        opinions_store.store_objects(client, own_object, [{"object_iri": f"https://{host}/notes/reply", "in_reply_to": own_object, "author": author, "content_html": "<p>Reply</p>"}], quoting=set(), delivered=set(), now=now)
        # An object of the host with an opinion of another server: it is data of the host too.
        remote_object = f"https://{host}/ap/objects/9"
        opinions_store.store_objects(client, remote_object, [{"object_iri": "https://elsewhere.test/notes/opinion", "in_reply_to": remote_object, "author": {"iri": "https://elsewhere.test/users/x"}, "content_html": "<p>Opinion</p>"}], quoting=set(), delivered=set(), now=now)
        client_store.add_object_reaction(client, object_public_id=1846000000000000300, account_id=2, kind="like", actor_iri=_actor(host), activity_iri=f"{_actor(host)}#likes/1", now=now)
        quotes_store.add_authorization(client, account_id=2, object_public_id=1846000000000000300, quoting_object_iri=f"https://{host}/notes/quote", quoting_actor_iri=_actor(host), request_iri=f"{_actor(host)}#quote/1", state="pending", now=now)
        notifications_store.add_notification(client, account_id=2, kind="ap_follower", params={"actor": f"fan@{host}"}, target_path="/account/federation", now=now)
        notifications_store.add_notification(client, account_id=2, kind="kf_grant", params={"kb": host, "variant": "given"}, target_path="/settings/kb", now=now)
        client_store.add_client_task(client, account_id=2, kind="like", target_iri=f"https://{host}/notes/1", ref_id=None, now=now)
        assert fills_store.request_fill(client, 2, _actor(host), now=now) is not None
        client_store.record_private_message(client, account_id=2, sender_iri=_actor(host), now=now, window_seconds=3600)
        keys = {}
        for name, url in (("own", own_url), ("cdn", cdn_url)):
            hash_value = media_store.register_urls(client, [url], now=now)[url].url_hash
            media_store.set_result(client, hash_value, state="stored", media_type="image/png", byte_size=9, now=now)
            keys[name] = media_store.store_key(hash_value)
        client.commit()
    finally:
        client.close()
    for key in keys.values():
        _put_file(world, key)
    return keys


def _text_cells(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """``(table, text)`` of each text cell of each table."""
    cells = []
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND sql NOT LIKE 'CREATE VIRTUAL%' ORDER BY name").fetchall():
        try:
            rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
        except sqlite3.OperationalError:
            continue
        for row in rows:
            cells += [(table, value) for value in tuple(row) if isinstance(value, str)]
    return cells


def _mentions(world: KfWorld, host: str) -> dict[str, int]:
    """The number of text cells of each table of the two databases that name ``host`` as a whole host name (not a part of a longer name)."""
    pattern = re.compile(rf"(?<![\w.-]){re.escape(host)}(?![\w-]|\.\w)")
    found: dict[str, int] = {}
    conn = sqlite3.connect(world.settings.db_file)
    client = _client(world)
    try:
        for table, text in _text_cells(conn) + [(f"client.{t}", v) for t, v in _text_cells(client)]:
            if table not in KEPT_TABLES and pattern.search(text):
                found[table] = found.get(table, 0) + 1
    finally:
        conn.close()
        client.close()
    return found


def _counts(world: KfWorld) -> dict[str, int]:
    conn = dbm.connect_existing(world.settings.db_file)
    client = _client(world)
    try:
        return server_purge.server_counts(conn, client, PURGED)
    finally:
        conn.close()
        client.close()


def _purge(world: KfWorld) -> server_purge.PurgeResult:
    conn = dbm.connect_existing(world.settings.db_file)
    client = _client(world)
    try:
        result = server_purge.purge_server(conn, client, PURGED, now=world.now)
        client.commit()
        conn.commit()
    finally:
        conn.close()
        client.close()
    return result


def test_the_purge_deletes_each_row_and_file_of_the_exact_domain_and_keeps_the_other_hosts(b: KfWorld, no_llm) -> None:  # noqa: F811
    kb = b.client.post("/kb", json={"label": "Cities", "knowledge_type": "real"}, headers=b.headers("ann")).json()["knowledge_base"]
    kb_actor = f"{b.origin}/ap/kb/{kb['number']}"
    theme_id = b.db(lambda conn: int(themes_store.create_theme(conn, label="Places", knowledge_type="real")["id"]))
    media: dict[str, dict[str, str]] = {}
    copies: dict[str, str] = {}
    for host in HOSTS:
        _fill_claire_db(b, kb, theme_id, host)
        media[host] = _fill_client_db(b, host)
        # The offer goes through the internal route and the inbox journal: a pending contribution with a hidden copy, the inbound offer, and the journal row.
        answer = b.deliver(_offer(kb_actor, host), signer=f"https://{host}/ap/actors/1846000000000000001", recipient=kb_actor).json()
        assert answer["decision"] == "processed", answer
        copies[host] = b.db(lambda conn, h=host: str(conn.execute("SELECT document_id FROM kb_contributions WHERE remote_source_iri LIKE ?", (f"https://{h}/%",)).fetchone()[0]))
        image = Path(b.settings.data_dir) / "images" / f"{copies[host]}_1.png"
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(b"png")
    b.db(lambda conn: conn.execute("INSERT INTO kf_inbox_journal (activity_iri, activity_type, actor, actor_domain, verified_by, payload, status, received_at) VALUES (?, 'Follow', ?, ?, 'http-signature', '{}', 'processed', ?)", (f"https://{PURGED}/ap/actors/server#follows/9", f"https://{PURGED}/ap/actors/server", PURGED, b.now)))
    b.db(lambda conn: outbox.enqueue(conn, fixture("activities", "follow") | {"id": f"{b.origin}/ap/actors/server#follows/x", "actor": f"{b.origin}/ap/actors/server", "object": f"https://{OTHER}/ap/kb/7", "to": [f"https://{OTHER}/ap/kb/7"]}, signer="server", recipients=[f"https://{h}/ap/actors/server" for h in HOSTS], origin=b.origin, now=b.now))
    b.db(lambda conn: federation_store.set_moderation_rule(conn, PURGED, severity="limit", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=b.now))
    before = {host: _mentions(b, host) for host in HOSTS}
    assert before[PURGED], "the test data must name the purged domain"

    counts = _counts(b)
    assert set(counts) == (set(server_purge.DELETED_KEYS) - {"server"}) | {"media_bytes"}
    expected = {
        "followers": 1, "following": 2, "timeline_items": 2, "opinions": 2, "reactions": 3, "quote_authorizations": 1, "notifications": 2, "media_entries": 2, "client_tasks": 1,
        "knowledge_bases": 1, "listed_documents": 1, "kb_followers": 1, "kb_follows": 1, "offers": 2, "grants": 2, "outbox_tasks": 1, "journal_rows": 2, "renditions": 2, "document_copies": 1, "media_bytes": 18,
    }
    assert counts == expected
    assert _mentions(b, PURGED) == before[PURGED], "server_counts changes no row"

    result = _purge(b)
    assert result.deleted == {**{key: value for key, value in expected.items() if key != "media_bytes"}, "server": 1}
    assert sorted(result.media_store_keys) == sorted(media[PURGED].values())
    assert server_purge.delete_media_files(b.settings, result.media_store_keys) == 2

    # No row and no file of the purged domain stays; each row and file of the other hosts stays.
    assert _mentions(b, PURGED) == {}
    for host in (SUBDOMAIN, LOOK_ALIKE, OTHER):
        assert _mentions(b, host) == before[host], host
        assert all(_file_exists(b, key) for key in media[host].values()), host
        assert b.db(lambda conn, h=host: conn.execute("SELECT 1 FROM documents WHERE id=?", (copies[h],)).fetchone()) is not None
        assert (Path(b.settings.data_dir) / "images" / f"{copies[host]}_1.png").exists()
    assert not any(_file_exists(b, key) for key in media[PURGED].values())
    assert b.db(lambda conn: conn.execute("SELECT 1 FROM documents WHERE id=?", (copies[PURGED],)).fetchone()) is None
    assert not (Path(b.settings.data_dir) / "images" / f"{copies[PURGED]}_1.png").exists()
    # The activity that the other hosts still wait for stays; the rule stays; the purge is recorded for the sidecar.
    assert b.db(lambda conn: conn.execute("SELECT COUNT(*) FROM kf_outbox_activities").fetchone()[0]) == 1
    rule = b.db(lambda conn: federation_store.get_moderation_rule(conn, PURGED))
    assert rule is not None and rule.severity == "limit"
    assert [host for host, _at in b.db(lambda conn: federation_store.recent_server_purges(conn, now=b.now))] == [PURGED]
    assert b.db(lambda conn: known_servers.get_server(conn, PURGED)) is None

    # A second run deletes nothing.
    assert _counts(b) == dict.fromkeys(expected, 0)
    again = _purge(b)
    assert again.deleted == dict.fromkeys(server_purge.DELETED_KEYS, 0) and again.media_store_keys == []
    # The server becomes known again at its next contact, with a new row and no old data.
    later = b.now + 10
    b.db(lambda conn: known_servers.note_contact(conn, PURGED, source="remote_activity", now=later, inbound=True))
    server = b.db(lambda conn: known_servers.get_server(conn, PURGED))
    assert server is not None and server.created_at == later and server.source == "remote_activity"


def test_a_purge_that_stopped_after_the_copies_completes_when_it_starts_again(b: KfWorld, no_llm, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    kb = b.client.post("/kb", json={"label": "Cities", "knowledge_type": "real"}, headers=b.headers("ann")).json()["knowledge_base"]
    kb_actor = f"{b.origin}/ap/kb/{kb['number']}"
    theme_id = b.db(lambda conn: int(themes_store.create_theme(conn, label="Places", knowledge_type="real")["id"]))
    _fill_claire_db(b, kb, theme_id, PURGED)
    _fill_client_db(b, PURGED)
    assert b.deliver(_offer(kb_actor, PURGED), signer=f"https://{PURGED}/ap/actors/1846000000000000001", recipient=kb_actor).json()["decision"] == "processed"

    def _stop(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("stop")

    # The copies are deleted and committed; then the purge stops before the other rows.
    with monkeypatch.context() as patch:
        patch.setattr(server_purge, "_client_account_federation", _stop)
        with pytest.raises(RuntimeError):
            _purge(b)
    assert b.db(lambda conn: conn.execute("SELECT COUNT(*) FROM kb_contributions").fetchone()[0]) == 0
    assert _counts(b)["followers"] == 1
    result = _purge(b)
    assert result.deleted["document_copies"] == 0 and result.deleted["followers"] == 1 and result.deleted["server"] == 1
    assert _mentions(b, PURGED) == {}
    assert set(_counts(b).values()) == {0}


def test_a_purge_that_stopped_before_the_copy_document_went_deletes_the_copy_when_it_starts_again(b: KfWorld, no_llm, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from claire.collaboration import contributions

    kb = b.client.post("/kb", json={"label": "Cities", "knowledge_type": "real"}, headers=b.headers("ann")).json()["knowledge_base"]
    kb_actor = f"{b.origin}/ap/kb/{kb['number']}"
    assert b.deliver(_offer(kb_actor, PURGED), signer=f"https://{PURGED}/ap/actors/1846000000000000001", recipient=kb_actor).json()["decision"] == "processed"
    copy = b.db(lambda conn: str(conn.execute("SELECT document_id FROM kb_contributions WHERE remote_source_iri LIKE ?", (f"https://{PURGED}/%",)).fetchone()[0]))

    def _stop(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("stop")

    # The process stops before the deletion of the copy document.
    with monkeypatch.context() as patch:
        patch.setattr(contributions, "_purge_copy", _stop)
        with pytest.raises(RuntimeError):
            _purge(b)
    # A second purge finds the copy again and deletes the copy document and the contribution row.
    assert _purge(b).deleted["document_copies"] == 1
    assert b.db(lambda conn: conn.execute("SELECT 1 FROM documents WHERE id=?", (copy,)).fetchone()) is None
    assert b.db(lambda conn: conn.execute("SELECT COUNT(*) FROM kb_contributions").fetchone()[0]) == 0
    assert _purge(b).deleted["document_copies"] == 0


def test_the_purge_of_a_host_keeps_a_follow_whose_handle_has_that_host_and_whose_actor_is_on_another_host(b: KfWorld) -> None:
    # The handle ``@alice@example.org`` (the WebFinger domain) resolves to an actor on ``social.example.org``.
    client = _client(b)
    try:
        following, _new = client_store.add_following(client, account_id=2, request="@alice@example.org", now=b.now)
        client_store.resolve_following(client, following.id, actor_iri="https://social.example.org/users/alice", actor_type="Person", inbox_iri="https://social.example.org/users/alice/inbox", shared_inbox_iri=None, display_name="Alice", now=b.now)
        # A follow that the sidecar did not resolve: its request gives the host.
        client_store.add_following(client, account_id=2, request="@bob@example.org", now=b.now)
        client.commit()
    finally:
        client.close()

    def _requests() -> list[str]:
        reader = _client(b)
        try:
            return [str(row[0]) for row in reader.execute("SELECT request FROM federation_following ORDER BY id").fetchall()]
        finally:
            reader.close()

    conn = dbm.connect_existing(b.settings.db_file)
    client = _client(b)
    try:
        assert server_purge.server_counts(conn, client, "example.org")["following"] == 1
        assert server_purge.server_counts(conn, client, "social.example.org")["following"] == 1
        # The scope of ``suspend`` has the subdomains: the two follows.
        assert server_purge.suspend_counts(conn, client, "example.org")["following"] == 2
        assert server_purge.purge_server(conn, client, "example.org", now=b.now).deleted["following"] == 1
        client.commit()
        conn.commit()
    finally:
        conn.close()
        client.close()
    assert _requests() == ["@alice@example.org"]
    conn = dbm.connect_existing(b.settings.db_file)
    client = _client(b)
    try:
        assert server_purge.purge_server(conn, client, "social.example.org", now=b.now).deleted["following"] == 1
        client.commit()
        conn.commit()
    finally:
        conn.close()
        client.close()
    assert _requests() == []


@pytest.mark.parametrize("run", ["suspend_cleanup", "purge_server"])
def test_another_connection_can_write_to_claire_db_during_the_client_scan_of_a_purge_and_of_a_suspend_cleanup(b: KfWorld, monkeypatch: pytest.MonkeyPatch, run: str) -> None:
    kb = b.client.post("/kb", json={"label": "Cities", "knowledge_type": "real"}, headers=b.headers("ann")).json()["knowledge_base"]
    theme_id = b.db(lambda conn: int(themes_store.create_theme(conn, label="Places", knowledge_type="real")["id"]))
    writes: list[str] = []
    scan = server_purge._timeline_items

    def _scan_and_write(client: sqlite3.Connection, match: Any, *, apply: bool) -> Any:
        # Another writer of claire.db (for example the inbox) writes during the scan of client.db, with a short busy timeout.
        other = sqlite3.connect(b.settings.db_file, timeout=0.2)
        try:
            other.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('purge_probe', ?)", (str(len(writes)),))
            other.commit()
            writes.append("written")
        except sqlite3.OperationalError as exc:
            writes.append(str(exc))
        finally:
            other.close()
        return scan(client, match, apply=apply)

    # The data of both databases: a follower of an account in claire.db is the first deletion of claire.db.
    _fill_claire_db(b, kb, theme_id, PURGED)
    _fill_client_db(b, PURGED)
    monkeypatch.setattr(server_purge, "_timeline_items", _scan_and_write)
    conn = dbm.connect_existing(b.settings.db_file)
    client = _client(b)
    try:
        result = getattr(server_purge, run)(conn, client, PURGED, now=b.now)
        client.commit()
        conn.commit()
    finally:
        conn.close()
        client.close()
    assert result.deleted["followers"] == 1 and result.deleted["timeline_items"] == 2
    assert writes == ["written"]
