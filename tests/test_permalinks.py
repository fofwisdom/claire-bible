"""The permalink registry and the permalink route (docs/design/PERMALINK_UNIFICATION_DESIGN.md).

Unit tests: the migration (I/O) and the lifecycle of the registry. End-to-end test: one document through the route ``/silvercord/{token}`` for an anonymous caller and for a member.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from claire.api.server import create_app
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import permalinks
from tests.test_public_directory import _setup_network_env


def _registry_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE documents (id TEXT PRIMARY KEY, kb_id INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE entities (id TEXT PRIMARY KEY, kb_id INTEGER NOT NULL DEFAULT 0, type TEXT NOT NULL, norm_name TEXT NOT NULL);
        CREATE TABLE doc_shares (token TEXT PRIMARY KEY, kb_id INTEGER NOT NULL DEFAULT 0, document_id TEXT NOT NULL, created_at REAL, expires_at REAL);
        """
    )
    return conn


def test_migration_keeps_each_valid_share_token_and_gives_each_item_one_token() -> None:
    conn = _registry_db()
    now = time.time()
    conn.executemany("INSERT INTO documents (id, kb_id) VALUES (?, ?)", [("doc-shared", 3), ("doc-plain", 3)])
    conn.execute("INSERT INTO entities (id, kb_id, type, norm_name) VALUES ('ent-1', 3, 'Concept', 'graph')")
    conn.executemany(
        "INSERT INTO doc_shares (token, kb_id, document_id, created_at, expires_at) VALUES (?, 3, 'doc-shared', ?, ?)",
        [("aaaaaaaaaaaaaaaa", now - 300, None), ("bbbbbbbbbbbbbbbb", now - 100, None), ("cccccccccccccccc", now - 50, now - 10)],
    )

    permalinks.migrate(conn)
    permalinks.migrate(conn)

    # The newest valid share token is the address token, with link access. The older valid one is an alias. The expired one is not in the registry.
    assert permalinks.token_of(conn, "document", "doc-shared") == "bbbbbbbbbbbbbbbb"
    assert permalinks.link_access(conn, "document", "doc-shared") is True
    alias = permalinks.resolve(conn, "aaaaaaaaaaaaaaaa")
    assert alias is not None and (alias.token, alias.alias, alias.target) == ("bbbbbbbbbbbbbbbb", "aaaaaaaaaaaaaaaa", "doc-shared")
    assert permalinks.resolve(conn, "cccccccccccccccc") is None
    # A document without a share and an entity get a new token, without link access.
    plain = permalinks.token_of(conn, "document", "doc-plain")
    entity = permalinks.token_of(conn, "entity", "ent-1")
    assert plain is not None and entity is not None and permalinks.plausible_token(plain) and permalinks.plausible_token(entity)
    assert permalinks.link_access(conn, "document", "doc-plain") is False
    # The second run made no second row.
    assert conn.execute("SELECT COUNT(*) FROM permalinks").fetchone()[0] == 4


def test_an_alias_from_the_retired_merge_still_resolves_to_the_keeper() -> None:
    # The retired near-duplicate merge (DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Section 12.1) wrote alias rows. Those rows stay, and their links still open the keeper.
    conn = _registry_db()
    conn.executemany("INSERT INTO documents (id, kb_id) VALUES (?, 1)", [("keeper",), ("loser",)])
    permalinks.migrate(conn)
    keeper_token = permalinks.token_of(conn, "document", "keeper")
    loser_token = permalinks.token_of(conn, "document", "loser")
    conn.execute("UPDATE permalinks SET alias_of=?, link_access=0 WHERE token=?", (keeper_token, loser_token))

    found = permalinks.resolve(conn, str(loser_token))
    assert found is not None and found.token == keeper_token and found.alias == loser_token


def test_an_entity_that_is_made_again_gets_its_token_again() -> None:
    conn = _registry_db()
    conn.execute("INSERT INTO entities (id, kb_id, type, norm_name) VALUES ('ent-old', 5, 'Person', 'ada')")
    permalinks.migrate(conn)
    token = permalinks.token_of(conn, "entity", "ent-old")

    # A second extraction deletes the entity and makes it again with a new ID.
    conn.execute("DELETE FROM entities WHERE id='ent-old'")
    conn.execute("INSERT INTO entities (id, kb_id, type, norm_name) VALUES ('ent-new', 5, 'Person', 'ada')")
    assert permalinks.ensure_entity(conn, "ent-new") == token
    found = permalinks.resolve(conn, str(token))
    assert found is not None and found.target == "ent-new" and found.gone_at is None
    # An entity with a different identity, or in a different knowledge base, gets a new token.
    conn.execute("INSERT INTO entities (id, kb_id, type, norm_name) VALUES ('ent-other', 6, 'Person', 'ada')")
    assert permalinks.ensure_entity(conn, "ent-other") != token
    assert permalinks.ensure_entity(conn, "ent-missing") is None


def test_e2e_one_permalink_for_an_anonymous_caller_and_a_member(tmp_path: Path) -> None:
    s, env = _setup_network_env(tmp_path)
    conn = dbm.connect_existing(env["db_file"])
    try:
        session_token = accounts_store.create_account_session(conn, account_id=env["alice_id"], scope="owner")
        token = permalinks.ensure_document(conn, "doc1", 10)
        hidden_token = permalinks.ensure_document(conn, "doc3", 10)
        conn.commit()
    finally:
        conn.close()
    test_client = TestClient(create_app(s), base_url=s.public_url, follow_redirects=False)
    address = f"/silvercord/{token}"
    origin = s.public_url.rstrip("/")

    class _Caller:
        """One caller: anonymous, or the member with the session cookie. The cookie store of the client is empty before and after each request."""

        def __init__(self, session: str | None) -> None:
            self.session = session

        def request(self, method: str, path: str, **kwargs):
            headers = {"Origin": origin} if method not in ("GET", "HEAD") else {}
            if self.session is not None:
                headers["Cookie"] = f"claire_session={self.session}"
            test_client.cookies.clear()
            response = test_client.request(method, path, headers=headers, **kwargs)
            test_client.cookies.clear()
            return response

        def get(self, path: str):
            return self.request("GET", path)

    client = _Caller(None)
    alice = _Caller(session_token)

    # A public knowledge base: an anonymous caller gets the item view, with the permalink as the canonical link.
    anon = client.get(address)
    assert anon.status_code == 200 and 'class="shared-page"' in anon.text
    assert f'<link rel="canonical" href="{s.public_url.rstrip("/")}/silvercord/{token}"/>' in anon.text
    assert "x-robots-tag" not in anon.headers
    assert client.get(f"/silvercord/{hidden_token}").status_code == 404
    assert client.get("/silvercord/2222222222222222").status_code == 404
    # Retired old links (/p?s= and /@alice/?doc=) no longer 308 redirect.
    assert client.get(f"/p?s={token}").status_code == 404
    assert client.get("/@alice/?doc=doc1").status_code == 200

    # A private knowledge base without link access: no item view for an anonymous caller.
    conn = dbm.connect_existing(env["db_file"])
    try:
        conn.execute("UPDATE knowledge_bases SET is_public=0 WHERE id=10")
        conn.commit()
    finally:
        conn.close()
    closed = client.get(address)
    assert 'class="shared-page"' not in closed.text and "Doc 1" not in closed.text

    # SQ1:B — The member gets the unified Silvercord view with the workspace link, and /workspace opens the workspace with the document open.
    member = alice.get(address)
    assert member.status_code == 200 and 'class="shared-page"' in member.text
    assert f'"workspace_url": "{address}/workspace"' in member.text
    ws = alice.get(f"{address}/workspace")
    assert ws.status_code == 200 and "Entities" in ws.text
    assert '<meta name="claire-open-item" content="document:doc1"/>' in ws.text

    # The share action sets link access: the anonymous caller gets the item view, and a search engine must not index it.
    shared = alice.request("POST", "/@alice/share", json={"doc_id": "doc1"})
    assert shared.status_code == 200 and shared.json() == {"token": token, "path": address, "link_access": True, "kb_id": 10}
    linked = client.get(address)
    assert linked.status_code == 200 and 'class="shared-page"' in linked.text
    assert linked.headers["x-robots-tag"] == "noindex, nofollow" and '<meta name="robots" content="noindex, nofollow"/>' in linked.text

    # The stop-sharing action keeps the address and ends the access.
    stopped = alice.request("DELETE", "/@alice/share", json={"doc_id": "doc1"})
    assert stopped.status_code == 200 and stopped.json()["link_access"] is False and stopped.json()["path"] == address
    assert 'class="shared-page"' not in client.get(address).text

    # A document that does not exist now: 410.
    conn = dbm.connect_existing(env["db_file"])
    try:
        conn.execute("DELETE FROM documents WHERE id='doc1'")
        conn.commit()
    finally:
        conn.close()
    assert client.get(address).status_code == 410


def test_e2e_the_entity_address_opens_the_graph_with_the_entity(tmp_path: Path) -> None:
    s, env = _setup_network_env(tmp_path)
    conn = dbm.connect_existing(env["db_file"])
    try:
        conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, sources) VALUES ('ent-vsan', 10, 'Tool', 'vSAN', 'vsan', '[\"doc1\"]')")
        token = permalinks.ensure_entity(conn, "ent-vsan")
        conn.commit()
    finally:
        conn.close()
    client = TestClient(create_app(s), base_url=s.public_url, follow_redirects=False)
    address = f"/entity/{token}"

    # A reader of the public knowledge base gets the workspace, and the page tells the client which entity to select in the graph.
    opened = client.get(address)
    assert opened.status_code == 200 and "Entities" in opened.text
    assert '<meta name="claire-open-item" content="entity:ent-vsan"/>' in opened.text
    assert f'<link rel="canonical" href="{address}"/>' in opened.text
    # Retired ?node= query no longer 308 redirects; Silvercord is only for documents and notes.
    assert client.get("/@alice/?node=ent-vsan").status_code == 200
    assert client.get("/@alice/?node=ent-missing").status_code == 200
    assert client.get(f"/silvercord/{token}").status_code == 404

    # A private knowledge base: a caller that is not a member does not get the graph.
    conn = dbm.connect_existing(env["db_file"])
    try:
        conn.execute("UPDATE knowledge_bases SET is_public=0 WHERE id=10")
        conn.commit()
    finally:
        conn.close()
    client.cookies.clear()
    assert "claire-open-item" not in client.get(address).text

    # An entity that does not exist now: 410.
    conn = dbm.connect_existing(env["db_file"])
    try:
        conn.execute("DELETE FROM entities WHERE id='ent-vsan'")
        conn.commit()
    finally:
        conn.close()
    client.cookies.clear()
    assert client.get(address).status_code == 410


def test_e2e_link_access_of_an_entity_gives_its_graph_to_a_caller_outside_the_knowledge_base(tmp_path: Path) -> None:
    s, env = _setup_network_env(tmp_path)
    conn = dbm.connect_existing(env["db_file"])
    try:
        session_token = accounts_store.create_account_session(conn, account_id=env["alice_id"], scope="owner")
        conn.execute("UPDATE knowledge_bases SET is_public=0 WHERE id=10")
        conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, observations, sources, worldview) VALUES ('ent-vsan', 10, 'Tool', 'vSAN', 'vsan', '[\"Virtual SAN\"]', '[\"A storage tool.\", \"A tool of the space fleet.\"]', '[\"doc1\", \"doc2\"]', 'real')")
        conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, sources) VALUES ('ent-esx', 10, 'Tool', 'ESX', 'esx', '[\"doc1\"]')")
        conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, sources, worldview) VALUES ('rel-1', 10, 'uses', 'ent-vsan', 'ent-esx', '[\"doc1\"]', 'fictional')")
        # A real entity with a fictional statement is mixed (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md rule U5).
        conn.execute("INSERT INTO propositions (id, kb_id, subject_entity_id, predicate, literal_text, origin, recorded_at, worldview) VALUES ('prop-1', 10, 'ent-vsan', 'observation', 'A storage tool.', 'asserted', 0, 'real'), ('prop-2', 10, 'ent-vsan', 'observation', 'A tool of the space fleet.', 'asserted', 0, 'fictional')")
        dbm.create_doc_share(conn, "doc1", kb_id=10)
        conn.commit()
    finally:
        conn.close()
    test_client = TestClient(create_app(s), base_url=s.public_url, follow_redirects=False)
    origin = s.public_url.rstrip("/")

    def call(method: str, path: str, *, member: bool):
        headers = {"Origin": origin} if method not in ("GET", "HEAD") else {}
        if member:
            headers["Cookie"] = f"claire_session={session_token}"
        test_client.cookies.clear()
        response = test_client.request(method, path, headers=headers, json={} if method != "GET" else None)
        test_client.cookies.clear()
        return response

    # The entity detail of the member has the address of the entity.
    detail = call("GET", "/@alice/node?id=ent-vsan", member=True).json()
    address = detail["address"]["path"]
    assert address.startswith("/entity/") and detail["address"] == {"path": address, "link_access": False, "kb_public": False}
    # Without link access, a caller outside the knowledge base does not get the entity.
    assert "vSAN" not in call("GET", address, member=False).text

    shared = call("POST", "/@alice/entities/ent-vsan/share", member=True)
    assert shared.status_code == 200 and shared.json()["path"] == address and shared.json()["link_access"] is True
    page = call("GET", address, member=False)
    assert page.status_code == 200 and 'class="entity-link-page"' in page.text
    assert page.headers["x-robots-tag"] == "noindex, nofollow"
    # The page has the entity, its direct relation, and the one source document that has link access. It has no internal ID and no worldview badges/marks.
    assert "<h1>vSAN<small>Tool</small></h1>" in page.text and "Virtual SAN" in page.text
    assert "<li>A storage tool.</li>" in page.text and "<li>A tool of the space fleet.</li>" in page.text
    assert '→ uses</span>ESX <span class="el-rel">Tool</span></li>' in page.text and '"label": "ESX"' in page.text
    assert "el-wv" not in page.text and "el-wv-mark" not in page.text
    assert 'href="/silvercord/' in page.text and "Doc 1" in page.text and "Doc 2" not in page.text
    assert "ent-vsan" not in page.text and "ent-esx" not in page.text and "doc1" not in page.text

    stopped = call("DELETE", "/@alice/entities/ent-vsan/share", member=True)
    assert stopped.status_code == 200 and stopped.json()["link_access"] is False
    assert "vSAN" not in call("GET", address, member=False).text
    assert call("POST", "/@alice/entities/ent-missing/share", member=True).status_code == 404


def test_e2e_a_note_has_a_silvercord_address_with_an_item_view(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from claire.store import client_db

    s, env = _setup_network_env(tmp_path)
    client_conn = client_db.connect_client_db(client_db.client_db_path(env["db_file"]))
    try:
        client_db.init_client_db(client_conn)
        client_conn.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, mentions_json, tags_json, published_at, updated_at) VALUES (?, ?, 'A world above.', '<p>A world above.</p><script>x</script>', '[]', '[]', 1800000000, 1800000000)",
            (900001, env["alice_id"]),
        )
        client_conn.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, mentions_json, tags_json, published_at, updated_at, deleted_at) VALUES (?, ?, '', '', '[]', '[]', 1800000000, 1800000000, 1800000100)",
            (900002, env["alice_id"]),
        )
        client_conn.commit()
    finally:
        client_conn.close()
    token = permalinks.ensure_note_token(env["db_file"], 900001, env["alice_id"])
    gone_token = permalinks.ensure_note_token(env["db_file"], 900002, env["alice_id"])
    assert token is not None and gone_token is not None
    client = TestClient(create_app(s), base_url=s.public_url, follow_redirects=False)
    origin = s.public_url.rstrip("/")

    page = client.get(f"/silvercord/{token}", headers={"Accept": "text/html"})
    assert page.status_code == 200 and 'class="note-item-page"' in page.text
    # HTML is a compressible type: the compression middleware adds ``Accept-Encoding`` at the end of ``Vary``.
    assert page.headers.get("vary") == "Accept, Accept-Encoding"
    assert "<p>A world above.</p>" in page.text and "<script>x" not in page.text
    assert 'href="/@alice/">@alice</a>' in page.text
    assert f'<link rel="canonical" href="{origin}/silvercord/{token}"/>' in page.text
    assert f'<link rel="alternate" type="application/activity+json" href="{origin}/ap/objects/900001"/>' in page.text
    # An ActivityPub client goes to the object ID. A deleted note is gone. A note is not at the entity path.
    activity = client.get(f"/silvercord/{token}", headers={"Accept": "application/activity+json"})
    assert activity.status_code == 303 and activity.headers["location"] == "/ap/objects/900001"
    # An exact ActivityPub type beats a */* wildcard on equal quality.
    assert client.get(f"/silvercord/{token}", headers={"Accept": "application/activity+json, */*"}).status_code == 303
    # A Mastodon search sends text/html at a low quality value: the quality values select ActivityPub. A browser gets the page.
    mastodon_accept = 'application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams", text/html;q=0.1'
    with caplog.at_level(logging.INFO, logger="claire.api.access"):
        searched = client.get(f"/silvercord/{token}", headers={"Accept": mastodon_accept, "User-Agent": "http.rb/5.3.1 (Mastodon/5.0.1; +https://mastodon.example/)"})
    assert searched.status_code == 303 and searched.headers["location"] == "/ap/objects/900001"
    # The access log tells that a fediverse server asked for ActivityPub, and which server.
    # The token is a secret of the link: the access log writes the route template (docs/implementation/TELEMETRY.md).
    assert any("path=/silvercord/{token} status=303" in r.getMessage() and r.getMessage().endswith("accept=activitypub-first agent_server=mastodon.example") for r in caplog.records)
    assert not any(token in r.getMessage() for r in caplog.records)
    browser_accept = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    assert client.get(f"/silvercord/{token}", headers={"Accept": browser_accept}).status_code == 200
    assert client.get(f"/silvercord/{token}", headers={"Accept": "application/activity+json, text/html"}).status_code == 200
    assert client.get(f"/silvercord/{gone_token}").status_code == 410
    assert client.get(f"/entity/{token}").status_code == 404
    # The timeline gives the same address for the note.
    timeline = client.get("/@alice/home-timeline").json()
    note_items = [item for item in timeline["items"] if item["kind"] == "Note"]
    assert [item["share_url"] for item in note_items] == [f"{origin}/silvercord/{token}"]


def test_prefers_activitypub_follows_rfc9110_specificity() -> None:
    from claire.api.activitypub_accept import prefers_activitypub

    assert prefers_activitypub('application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams", text/html;q=0.1') is True
    assert prefers_activitypub("application/activity+json, */*") is True
    assert prefers_activitypub("application/activity+json, text/*") is True
    assert prefers_activitypub("application/activity+json;q=0.9, text/html;q=0.1, */*") is True
    assert prefers_activitypub("application/activity+json;q=0.5, */*;q=0.8") is False
    assert prefers_activitypub("application/activity+json, text/html") is False
    assert prefers_activitypub("application/activity+json;q=0.5, text/html;q=0.5") is False
    assert prefers_activitypub("application/activity+json;q=0, */*") is False
    assert prefers_activitypub("text/html;q=0, application/activity+json;q=0.1") is True
    assert prefers_activitypub("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8") is False
    assert prefers_activitypub("") is False


def test_e2e_portable_actor_silvercord_and_profile_use_compatible_identifiers(tmp_path: Path) -> None:
    from claire.store import client_db

    s, env = _setup_network_env(tmp_path)
    alice_did = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV"
    conn = dbm.connect_existing(env["db_file"])
    try:
        alice = accounts_store.AccountStore(conn).set_portable_identity(env["alice_id"], portable_did=alice_did)
        conn.commit()
    finally:
        conn.close()
    client_conn = client_db.connect_client_db(client_db.client_db_path(env["db_file"]))
    try:
        client_db.init_client_db(client_conn)
        client_conn.execute(
            "INSERT INTO federation_notes (public_id, account_id, content_text, content_html, mentions_json, tags_json, published_at, updated_at) VALUES (?, ?, 'Portable note.', '<p>Portable note.</p>', '[]', '[]', 1800000000, 1800000000)",
            (900011, env["alice_id"]),
        )
        client_conn.commit()
    finally:
        client_conn.close()
    token = permalinks.ensure_note_token(env["db_file"], 900011, env["alice_id"])
    assert token is not None
    client = TestClient(create_app(s), base_url=s.public_url, follow_redirects=False)
    origin = s.public_url.rstrip("/")

    expected_note_path = f"/.well-known/apgateway/{alice_did}/ap/objects/900011"
    activity = client.get(f"/silvercord/{token}", headers={"Accept": "application/activity+json, */*"})
    assert activity.status_code == 303 and activity.headers["location"] == expected_note_path and activity.headers["vary"] == "Accept"
    page = client.get(f"/silvercord/{token}", headers={"Accept": "text/html"})
    # HTML is a compressible type: the compression middleware adds ``Accept-Encoding`` at the end of ``Vary``. The redirect above has no body type, thus its ``Vary`` has no change.
    assert page.status_code == 200 and page.headers.get("vary") == "Accept, Accept-Encoding"
    assert f'<link rel="alternate" type="application/activity+json" href="{origin}{expected_note_path}"/>' in page.text

    expected_actor_iri = f"{origin}/.well-known/apgateway/{alice_did}/ap/actors/{alice.public_id}"
    profile = client.get("/@alice/", headers={"Accept": "text/html"})
    assert profile.status_code == 200
    assert f'<link rel="alternate" type="application/activity+json" href="{expected_actor_iri}">' in profile.text
    assert profile.headers.get("link") == f'<{expected_actor_iri}>; rel="alternate"; type="application/activity+json"'


def test_eager_permalink_creation_and_readonly_document_address(tmp_path: Path) -> None:
    from claire.ontology.base import Document, Entity
    from tests.auth_helpers import bearer_headers

    s, env = _setup_network_env(tmp_path)
    conn = dbm.connect_existing(env["db_file"])
    try:
        dbm.insert_document(conn, Document(id="eager-doc", title="Eager", raw_text="Body text."), kb_id=10)
        dbm.upsert_entity(conn, Entity(id="eager-ent", type="Concept", name="Eager Entity"), kb_id=10)
        doc_token = permalinks.token_of(conn, "document", "eager-doc")
        ent_token = permalinks.token_of(conn, "entity", "eager-ent")
        assert doc_token is not None and permalinks.plausible_token(doc_token)
        assert ent_token is not None and permalinks.plausible_token(ent_token)
        conn.execute("UPDATE knowledge_bases SET is_public = 1 WHERE id = 10")
        conn.commit()
    finally:
        conn.close()

    readonly_hdr = bearer_headers(env["db_file"], account_id=env["alice_id"], scope="readonly")
    owner_hdr = bearer_headers(env["db_file"], account_id=env["alice_id"], scope="owner")
    client = TestClient(create_app(s), base_url=s.public_url, follow_redirects=False)
    # Insert after create_app startup migration so the row genuinely has no permalink yet.
    conn = dbm.connect_existing(env["db_file"])
    try:
        conn.execute("INSERT INTO documents (id, kb_id, title, raw_text, fetched_at, hidden) VALUES ('missing-tok', 10, 'Legacy', 'Text', 1800000000, 0)")
        conn.commit()
    finally:
        conn.close()
    res_doc = client.get("/@alice/document", params={"id": "eager-doc"})
    assert res_doc.status_code == 200
    assert res_doc.json()["address"] == {
        "token": doc_token,
        "path": f"/silvercord/{doc_token}",
        "raw_path": f"/silvercord/{doc_token}/raw",
        "export_markdown_path": f"/silvercord/{doc_token}/export/markdown",
        "link_access": False,
        "kb_public": True,
    }

    # Anonymous and readonly calls return address: None without inserting a row into permalinks.
    assert client.get("/@alice/document", params={"id": "missing-tok"}).json()["address"] is None
    assert client.get("/@alice/document", params={"id": "missing-tok"}, headers=readonly_hdr).json()["address"] is None
    conn = dbm.connect_existing(env["db_file"], readonly=True)
    try:
        assert permalinks.token_of(conn, "document", "missing-tok") is None
    finally:
        conn.close()

    # Owner call ensures the missing row and returns the complete address payload.
    owner_addr = client.get("/@alice/document", params={"id": "missing-tok"}, headers=owner_hdr).json()["address"]
    assert owner_addr is not None and permalinks.plausible_token(owner_addr["token"])
    assert owner_addr["raw_path"] == f"/silvercord/{owner_addr['token']}/raw"
    assert owner_addr["export_markdown_path"] == f"/silvercord/{owner_addr['token']}/export/markdown"


def test_note_item_unlisted_noindex_and_own_server_reply_resolution(tmp_path: Path) -> None:
    from claire.ontology.base import Document
    from claire.store import client_db, federation as federation_store

    s, env = _setup_network_env(tmp_path)
    origin = s.public_url.rstrip("/")
    conn = dbm.connect_existing(env["db_file"])
    try:
        conn.execute("UPDATE knowledge_bases SET is_public = 1 WHERE id = 10")
        dbm.insert_document(conn, Document(id="pub-doc", title="Public Doc", raw_text="Public body."), kb_id=10)
        dbm.insert_document(conn, Document(id="hid-doc", title="Hidden Doc", raw_text="Hidden body."), kb_id=10)
        conn.execute("UPDATE documents SET hidden = 1 WHERE id = 'hid-doc'")
        salt = accounts_store.AccountStore(conn).id_salt()
        pub_doc_obj, _t, _m = federation_store.publish_document(conn, account_id=env["alice_id"], kb_id=10, document_id="pub-doc", published_by_account_id=env["alice_id"], salt=salt, now=1800000200.0)
        hid_doc_obj, _t2, _m2 = federation_store.publish_document(conn, account_id=env["alice_id"], kb_id=10, document_id="hid-doc", published_by_account_id=env["alice_id"], salt=salt, now=1800000201.0)
        pub_doc_token = permalinks.token_of(conn, "document", "pub-doc")
        hid_doc_token = permalinks.token_of(conn, "document", "hid-doc")
        conn.commit()
    finally:
        conn.close()

    client_conn = client_db.connect_client_db(client_db.client_db_path(env["db_file"]))
    try:
        client_db.init_client_db(client_conn)
        rows = [
            (910001, "public", None),
            (910002, "unlisted", f"{origin}/ap/objects/910001"),
            (910003, "followers", None),
            (910004, "public", None),  # deleted
            (910005, "public", f"{origin}/ap/objects/910003"),  # reply to private note
            (910006, "public", f"{origin}/ap/objects/910004"),  # reply to deleted note
            (910007, "public", f"{origin}/ap/objects/{pub_doc_obj.public_id}"),  # reply to public doc
            (910008, "public", f"{origin}/ap/objects/{hid_doc_obj.public_id}"),  # reply to hidden doc
        ]
        for pid, vis, reply_iri in rows:
            deleted = 1800000100.0 if pid == 910004 else None
            client_conn.execute(
                "INSERT INTO federation_notes (public_id, account_id, visibility, in_reply_to_iri, content_text, content_html, mentions_json, tags_json, published_at, updated_at, deleted_at) "
                "VALUES (?, ?, ?, ?, 'Body', '<p>Body</p>', '[]', '[]', 1800000000, 1800000000, ?)",
                (pid, env["alice_id"], vis, reply_iri, deleted),
            )
        client_conn.commit()
    finally:
        client_conn.close()

    tokens = {pid: permalinks.ensure_note_token(env["db_file"], pid, env["alice_id"]) for pid in (910001, 910002, 910005, 910006, 910007, 910008)}
    assert all(tokens.values())
    client = TestClient(create_app(s), base_url=s.public_url, follow_redirects=False)

    pub_page = client.get(f"/silvercord/{tokens[910001]}", headers={"Accept": "text/html"})
    assert pub_page.status_code == 200
    assert pub_page.headers.get("x-robots-tag") == "index, follow"
    assert '<meta name="robots" content="index, follow"/>' in pub_page.text

    unlisted_page = client.get(f"/silvercord/{tokens[910002]}", headers={"Accept": "text/html"})
    assert unlisted_page.status_code == 200
    assert unlisted_page.headers.get("x-robots-tag") == "noindex, nofollow"
    assert '<meta name="robots" content="noindex, nofollow"/>' in unlisted_page.text
    assert f'<a href="/silvercord/{tokens[910001]}" rel="nofollow">' in unlisted_page.text
    assert "/ap/objects/910001" not in unlisted_page.text.split("ni-reply", 1)[1].split("</div>", 1)[0]

    for pid in (910005, 910006, 910008):
        p_resp = client.get(f"/silvercord/{tokens[pid]}", headers={"Accept": "text/html"})
        assert p_resp.status_code == 200
        reply_div = p_resp.text.split('class="ni-reply">', 1)[1].split("</div>", 1)[0]
        assert "<a " not in reply_div
        assert "/silvercord/" not in reply_div

    doc_reply_page = client.get(f"/silvercord/{tokens[910007]}", headers={"Accept": "text/html"})
    assert doc_reply_page.status_code == 200
    assert f'<a href="/silvercord/{pub_doc_token}" rel="nofollow">' in doc_reply_page.text
    assert hid_doc_token is not None
