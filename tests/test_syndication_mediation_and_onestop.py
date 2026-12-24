"""Integration and boundary tests for One-Stop Ingest, Stage 1 Link Preview & Links, and Stage 3 Unified Mediation Hub API."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from starlette.testclient import TestClient

from claire.api import server, usercontent
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.collaboration import contributions, worldview
from claire.core import ids
from claire.core.config import Settings
from claire.extract.prompts import PROMPT_VERSION
from claire.extract.provider import ExtractedEntity, ExtractionResult, MockProvider
from claire.ontology.base import Document, Entity
from claire.store import accounts as accounts_store, db as dbm, kb_collab, layer_bridges
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.auth_helpers import issue_session_token

PUBLIC_URL = "http://127.0.0.1:8765"


@dataclass
class _MediationWorld:
    client: TestClient
    settings: Settings
    admin_id: int
    alice_id: int
    bob_id: int
    alice_session: str
    bob_session: str
    alice_personal_id: int
    alice_personal_number: str
    bob_personal_id: int
    bob_personal_number: str
    shared_real_id: int
    shared_real_number: str
    shared_fic_id: int
    shared_fic_number: str
    bob_shared_real_id: int
    bob_shared_real_number: str


def _cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"claire_session={token}", "Origin": PUBLIC_URL}


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_DATA_LIFECYCLE="purgeable",
        CLAIRE_PROVIDER="mock",
    )


class _ConfigurableWorldviewProvider(MockProvider):
    """A mock provider that judges its one entity with ``next_worldview`` (None: the entity is not judged). A fictional entity has its statement in ``fictional_observations``."""

    def __init__(self, worldview: Literal["real", "fictional"] | None = None) -> None:
        super().__init__()
        self.next_worldview: Literal["real", "fictional"] | None = worldview

    def extract(self, doc: Document, ontology_block: str = "", *, reference_lexicon: str = "") -> ExtractionResult:
        statements = ["Viennese pastry note."]
        if self.next_worldview == "fictional":
            entity = ExtractedEntity(name="Sachertorte", type="Concept", worldview="fictional", fictional_observations=statements)
        else:
            entity = ExtractedEntity(name="Sachertorte", type="Concept", worldview=self.next_worldview, observations=statements)
        summary = f"Summary of {doc.title or doc.id}"
        return ExtractionResult(
            summary=summary,
            key_claims=[f"Key claim from {doc.title or doc.id}"],
            entities=[entity],
            relations=[],
            raw_response=json.dumps({"summary": summary, "entities": [entity.model_dump(exclude_none=True)], "relations": []}),
            model="mock",
            prompt_version=PROMPT_VERSION,
        )


@pytest.fixture()
def med_world(tmp_path: Path) -> Iterator[tuple[_MediationWorld, _ConfigurableWorldviewProvider]]:
    s = _make_settings(tmp_path)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(s.data_dir)
    prepare_client_db(s.db_file)

    mgr = KnowledgeBaseManager(s)
    conn = dbm.connect_existing(s.db_file)
    try:
        acct = accounts_store.AccountStore(conn)
        acct.complete_setup(1, username="adminuser", display_name="Admin")
        admin = acct.admin()
        alice = acct.create_member(username="alice", display_name="Alice")
        bob = acct.create_member(username="bob", display_name="Bob")
        acct.set_setting("mode", "network", updated_by=admin.id)

        alice_kb = mgr.define_kb("Alice Personal", is_personal=True, is_public=False, account_id=alice.id)
        bob_kb = mgr.define_kb("Bob Personal", is_personal=True, is_public=False, account_id=bob.id)
        shared_real = mgr.define_kb("제과", description="Curated pastry KB", knowledge_type="real", is_public=True, account_id=alice.id)
        shared_fic = mgr.define_kb("Reverse: 1999", description="Fictional lore KB", knowledge_type="fictional", is_public=True, account_id=alice.id)
        bob_shared_real = mgr.define_kb("Bob Private Shared", description="Bob only KB", knowledge_type="real", is_public=True, account_id=bob.id)

        # Bob is a regular non-moderator member of shared_real so Bob can contribute pending docs for Alice to review.
        kb_collab.add_membership(conn, kb_id=shared_real.id, account_id=bob.id, role="member", state="active", decided_by_account_id=alice.id)
        conn.commit()
    finally:
        conn.close()

    alice_session = issue_session_token(s, account_id=alice.id, scope="owner", authenticated_ago=0.0)
    bob_session = issue_session_token(s, account_id=bob.id, scope="owner", authenticated_ago=0.0)
    provider = _ConfigurableWorldviewProvider("real")

    app = server.create_app(s, SimpleNamespace(provider=provider))
    with TestClient(app, base_url=PUBLIC_URL) as client:
        world = _MediationWorld(
            client=client,
            settings=s,
            admin_id=admin.id,
            alice_id=alice.id,
            bob_id=bob.id,
            alice_session=alice_session,
            bob_session=bob_session,
            alice_personal_id=alice_kb.id,
            alice_personal_number=ids.format_public_id(int(alice_kb.number or 0)),
            bob_personal_id=bob_kb.id,
            bob_personal_number=ids.format_public_id(int(bob_kb.number or 0)),
            shared_real_id=shared_real.id,
            shared_real_number=ids.format_public_id(int(shared_real.number or 0)),
            shared_fic_id=shared_fic.id,
            shared_fic_number=ids.format_public_id(int(shared_fic.number or 0)),
            bob_shared_real_id=bob_shared_real.id,
            bob_shared_real_number=ids.format_public_id(int(bob_shared_real.number or 0)),
        )
        yield world, provider


def test_extract_external_links_sanitizes_and_deduplicates() -> None:
    html = (
        '<p>Read <a href="https://example.com/a">Vienna Guide</a>, '
        '<a href="https://example.com/a">Duplicate</a>, '
        '<a href="javascript:alert(1)">Bad JS</a>, '
        '<a href="file:///etc/passwd">Bad File</a>, '
        '<a href="http://history.example/b"><b>1832</b> Chronicle</a></p>'
    )
    links = usercontent.extract_external_links(html)
    assert links == [
        {"url": "https://example.com/a", "label": "Vienna Guide"},
        {"url": "http://history.example/b", "label": "1832 Chronicle"},
    ]


def test_link_preview_ssrf_blocks_and_safe_plain_text_extraction(med_world: tuple[_MediationWorld, _ConfigurableWorldviewProvider], monkeypatch: pytest.MonkeyPatch) -> None:
    w, _ = med_world
    hdrs = _cookie(w.alice_session)

    # Unauthenticated request is hidden/rejected.
    w.client.cookies.clear()
    assert w.client.post("/api/syndication/link-preview", json={"url": "https://safe.example/a"}).status_code in (401, 404)

    # SSRF and unsafe scheme blocks.
    for blocked_url in ("http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data"):
        w.client.cookies.clear()
        r_blk = w.client.post("/api/syndication/link-preview", json={"url": blocked_url}, headers=hdrs)
        assert r_blk.status_code == 403, r_blk.text
        assert r_blk.json()["error"] == "url_blocked"

    for bad_url in ("file:///etc/passwd", "javascript:alert(1)", "not-a-url", ""):
        w.client.cookies.clear()
        r_bad = w.client.post("/api/syndication/link-preview", json={"url": bad_url}, headers=hdrs)
        assert r_bad.status_code == 400, r_bad.text
        assert r_bad.json()["error"] == "invalid_url"

    # Mocked safe HTTP response returns plain text paragraphs with zero raw script/HTML injection.
    import claire.ingest.fetchers.http as http_mod

    monkeypatch.setattr(http_mod, "check_url_safety", lambda _url, **kwargs: None)
    sample_html = (
        "<html><head><title>Vienna Pastry History</title></head>"
        "<body><script>window.__xss = 1;</script><style>body{display:none}</style>"
        "<article><h1>Vienna Pastry History</h1>"
        "<p>Franz Sacher created the Sachertorte in Vienna in 1832.</p>"
        "<p>The apricot jam glaze distinguishes the classic recipe.</p></article></body></html>"
    )
    monkeypatch.setattr(
        http_mod.SafeHttpClient,
        "get",
        lambda self, url: SimpleNamespace(status_code=200, url="https://safe.example/vienna", headers={"content-type": "text/html; charset=utf-8"}, text=sample_html),
    )

    w.client.cookies.clear()
    r_ok = w.client.post("/api/syndication/link-preview", json={"url": "https://safe.example/vienna"}, headers=hdrs)
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["ok"] is True
    assert body["final_url"] == "https://safe.example/vienna"
    assert body["title"] == "Vienna Pastry History"
    assert any("Franz Sacher created the Sachertorte" in p for p in body["paragraphs"])
    assert "<script>" not in body["text"] and "window.__xss" not in body["text"]
    assert all("<script>" not in p and "window.__xss" not in p for p in body["paragraphs"])


def test_link_preview_refuses_a_dns_rebinding_answer_at_connect_time(med_world: tuple[_MediationWorld, _ConfigurableWorldviewProvider], monkeypatch: pytest.MonkeyPatch) -> None:
    """SSRF-2 end to end: the checks before the request see a public address; the connection of the shared client (PinnedTransport) sees loopback and refuses it, so no request reaches the local server."""
    import socket
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    w, _ = med_world
    hdrs = _cookie(w.alice_session)
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            hits.append(self.path)
            body = b"<html><head><title>Internal</title></head><body><p>internal data</p></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    real = socket.getaddrinfo
    lookups: list[str] = []

    def rebinding(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host != "rebind.example":
            return real(host, port, *args, **kwargs)
        lookups.append(host)
        # Lookups 1 to 3 are the checks of the route, of SafeHttpClient, and of the request hook; lookup 4 is the connect of PinnedTransport.
        address = "93.184.216.34" if len(lookups) < 4 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port or 0))]

    monkeypatch.setattr(socket, "getaddrinfo", rebinding)
    try:
        w.client.cookies.clear()
        response = w.client.post("/api/syndication/link-preview", json={"url": f"http://rebind.example:{httpd.server_address[1]}/"}, headers=hdrs)
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert response.status_code == 403, response.text
    assert response.json()["error"] == "url_blocked"
    assert len(lookups) == 4 and hits == []


def test_one_stop_ingest_ct4_auto_contribute_firewall_and_authz(med_world: tuple[_MediationWorld, _ConfigurableWorldviewProvider], monkeypatch: pytest.MonkeyPatch) -> None:
    import claire.extract.provider as provider_mod

    w, provider = med_world
    alice_hdrs = _cookie(w.alice_session)
    monkeypatch.setattr(provider_mod, "_build_direct_provider", lambda *args, **kwargs: provider)
    monkeypatch.setattr(provider_mod, "get_provider", lambda *args, **kwargs: provider)

    # 1. Unauthorized target KB (Bob's shared KB where Alice is not a member) fails upfront BEFORE ingesting into Alice's personal KB.
    w.client.cookies.clear()
    r_unauth = w.client.post(
        "/api/v1/kbs/personal/ingest",
        json={"payload": "Unauthorized test document text.", "extraction_mode": "provider", "renditions": [], "target_kb_number": w.bob_shared_real_number},
        headers=alice_hdrs,
    )
    assert r_unauth.status_code == 403, r_unauth.text
    conn = dbm.connect_existing(w.settings.db_file, readonly=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE kb_id=?", (w.alice_personal_id,)).fetchone()[0] == 0
    finally:
        conn.close()

    # 2. v1 One-stop ingest with a real entity ingests into personal KB (CT4) AND auto-contributes to real shared KB.
    provider.next_worldview = "real"
    w.client.cookies.clear()
    r_v1_ok = w.client.post(
        "/api/v1/kbs/personal/ingest",
        json={"payload": "Franz Sacher created Sachertorte in Vienna in 1832.", "extraction_mode": "provider", "renditions": [], "target_kb_number": w.shared_real_number},
        headers=alice_hdrs,
    )
    assert r_v1_ok.status_code == 200, r_v1_ok.text
    v1_body = r_v1_ok.json()
    assert v1_body["document_id"]
    assert v1_body["contribution_kb_number"] == w.shared_real_number
    assert v1_body["contribution_number"] is not None
    assert v1_body["contribution_error"] is None
    # The counts of the firewall of the copy (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9): all statements are real, thus none stays out.
    assert v1_body["contribution_kept_statements"] > 0 and v1_body["contribution_dropped_statements"] == 0

    # Verify personal KB holds the source doc (CT4) and shared KB received the contribution.
    conn = dbm.connect_existing(w.settings.db_file, readonly=True)
    try:
        assert dbm.get_document_row(conn, v1_body["document_id"], kb_id=w.alice_personal_id) is not None
        assert conn.execute("SELECT COUNT(*) FROM kb_contributions WHERE kb_id=? AND source_document_id=?", (w.shared_real_id, v1_body["document_id"])).fetchone()[0] == 1
    finally:
        conn.close()

    # 3. Ingest a document whose entity is not judged, or is fictional, with a real shared KB as target: the personal doc is kept (CT4), while the contribution fails closed with the code of the projection (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9). The response has no worldview reason.
    for entity_worldview, payload_text, code in (
        (None, "Ambiguous Vienna café notes without a judgement.", worldview.REFUSAL_UNJUDGED),
        ("fictional", "A novel scene in a Vienna café.", worldview.REFUSAL_NO_REAL_STATEMENT),
    ):
        provider.next_worldview = entity_worldview
        w.client.cookies.clear()
        r_blocked = w.client.post(
            "/api/v1/kbs/personal/ingest",
            json={"payload": payload_text, "extraction_mode": "provider", "renditions": [], "target_kb_number": w.shared_real_number},
            headers=alice_hdrs,
        )
        assert r_blocked.status_code == 200, r_blocked.text
        blk_body = r_blocked.json()
        assert blk_body["document_id"]
        assert blk_body["contribution_error"] == code
        assert "contribution_worldview_reason" not in blk_body
        assert blk_body["contribution_kept_statements"] is None and blk_body["contribution_dropped_statements"] is None
        conn = dbm.connect_existing(w.settings.db_file, readonly=True)
        try:
            assert dbm.get_document_row(conn, blk_body["document_id"], kb_id=w.alice_personal_id) is not None
        finally:
            conn.close()

    # 4. Legacy POST /ingest with target_kb also ingests into personal KB and auto-contributes when real.
    provider.next_worldview = "real"
    w.client.cookies.clear()
    r_legacy = w.client.post(
        "/ingest",
        json={"payload": "Dobos torte was introduced in Budapest in 1885.", "extraction_mode": "provider", "renditions": [], "target_kb": w.shared_real_number},
        headers=alice_hdrs,
    )
    assert r_legacy.status_code == 200, r_legacy.text
    leg_body = r_legacy.json()
    assert leg_body["document_id"]
    assert leg_body["contribution_kb_number"] == w.shared_real_number
    assert leg_body["contribution_number"] is not None
    assert leg_body["contribution_error"] is None
    assert leg_body["contribution_kept_statements"] > 0 and leg_body["contribution_dropped_statements"] == 0


def test_one_stop_ingest_fictional_guardrail_and_explicit_reference_override(med_world: tuple[_MediationWorld, _ConfigurableWorldviewProvider], monkeypatch: pytest.MonkeyPatch) -> None:
    import claire.extract.provider as provider_mod

    w, provider = med_world
    alice_hdrs = _cookie(w.alice_session)
    monkeypatch.setattr(provider_mod, "_build_direct_provider", lambda *args, **kwargs: provider)
    monkeypatch.setattr(provider_mod, "get_provider", lambda *args, **kwargs: provider)

    # (a) Pure-real doc via one-stop ingest to fictional KB is skipped with worldview_no_fictional_statement; personal doc is kept.
    provider.next_worldview = "real"
    w.client.cookies.clear()
    r_real_to_fic = w.client.post(
        "/api/v1/kbs/personal/ingest",
        json={"payload": "Historical 1832 Sachertorte recipe notes.", "extraction_mode": "provider", "renditions": [], "target_kb_number": w.shared_fic_number},
        headers=alice_hdrs,
    )
    assert r_real_to_fic.status_code == 200, r_real_to_fic.text
    real_body = r_real_to_fic.json()
    real_doc_id = real_body["document_id"]
    assert real_doc_id
    assert real_body["contribution_error"] == contributions.REFUSAL_NO_FICTIONAL_STATEMENT
    assert real_body["contribution_number"] is None
    conn = dbm.connect_existing(w.settings.db_file, readonly=True)
    try:
        assert dbm.get_document_row(conn, real_doc_id, kb_id=w.alice_personal_id) is not None
        assert conn.execute("SELECT COUNT(*) FROM kb_contributions WHERE kb_id=? AND source_document_id=?", (w.shared_fic_id, real_doc_id)).fetchone()[0] == 0
    finally:
        conn.close()

    # (b) Unjudged doc via one-stop ingest to fictional KB fails closed with worldview_unjudged.
    provider.next_worldview = None
    w.client.cookies.clear()
    r_unjudged_to_fic = w.client.post(
        "/api/v1/kbs/personal/ingest",
        json={"payload": "Unjudged café scene notes.", "extraction_mode": "provider", "renditions": [], "target_kb_number": w.shared_fic_number},
        headers=alice_hdrs,
    )
    assert r_unjudged_to_fic.status_code == 200, r_unjudged_to_fic.text
    unjudged_body = r_unjudged_to_fic.json()
    assert unjudged_body["document_id"]
    assert unjudged_body["contribution_error"] == worldview.REFUSAL_UNJUDGED
    assert unjudged_body["contribution_number"] is None

    # (c) Fictional doc via one-stop ingest to fictional KB auto-contributes.
    provider.next_worldview = "fictional"
    w.client.cookies.clear()
    r_fic_ok = w.client.post(
        "/api/v1/kbs/personal/ingest",
        json={"payload": "An enchanted Sachertorte appears in 1913 Vienna.", "extraction_mode": "provider", "renditions": [], "target_kb_number": w.shared_fic_number},
        headers=alice_hdrs,
    )
    assert r_fic_ok.status_code == 200, r_fic_ok.text
    fic_body = r_fic_ok.json()
    assert fic_body["document_id"]
    assert fic_body["contribution_kb_number"] == w.shared_fic_number
    assert fic_body["contribution_number"] is not None
    assert fic_body["contribution_error"] is None

    # (d) Explicit POST /kb/{fic}/contributions with pure-real doc still succeeds (201).
    w.client.cookies.clear()
    r_explicit = w.client.post(
        f"/kb/{w.shared_fic_number}/contributions",
        json={"document": real_doc_id},
        headers=alice_hdrs,
    )
    assert r_explicit.status_code == 201, r_explicit.text
    conn = dbm.connect_existing(w.settings.db_file, readonly=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM kb_contributions WHERE kb_id=? AND source_document_id=?", (w.shared_fic_id, real_doc_id)).fetchone()[0] == 1
    finally:
        conn.close()


def test_mediation_hub_api_aggregates_and_enforces_owner_scoping(med_world: tuple[_MediationWorld, _ConfigurableWorldviewProvider]) -> None:
    w, _ = med_world

    # Seed:
    # (a) Bob contributes a real doc to Alice's shared_real KB (pending -> Alice can review, Bob cannot).
    # (b) Direct-KB bridge suggestion from Alice's Reverse: 1999 (fictional) -> 제과 (real) (Alice can curate, Bob cannot).
    # (c) Personal documents of Alice and Bob: the hub has no queue for them (the document worldview hint is removed, KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U1).
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        # Bob's real personal doc -> pending contribution into shared_real (which Alice moderates).
        dbm.insert_document(conn, Document(id="doc_bob_contrib", url="https://example.com/bob-contrib", canonical_url="https://example.com/bob-contrib", title="Bob Linzer Torte Note", raw_text="Linzer torte historical recipe.", source_type="web", content_hash="h_bob_c", fetched_at=100.0), kb_id=w.bob_personal_id)
        linzer = {"name": "Linzer Torte", "type": "Concept", "worldview": "real", "observations": ["Austrian torte"], "fictional_observations": []}
        dbm.log_extraction(conn, document_id="doc_bob_contrib", provider="mock", model="mock", prompt_version=PROMPT_VERSION, raw_response=json.dumps({"summary": "Linzer torte origin note.", "entities": [linzer], "relations": []}), kb_id=w.bob_personal_id)
        dbm.upsert_entity(conn, Entity(id="ent_bob_linzer", type="Concept", name="Linzer Torte", observations=["Austrian torte"], sources=["doc_bob_contrib"], worldview="real"), kb_id=w.bob_personal_id, commit=False)
        prop = dbm.upsert_proposition(conn, kb_id=w.bob_personal_id, subject_entity_id="ent_bob_linzer", predicate="observation", literal_text="Austrian torte", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=prop["id"], kb_id=w.bob_personal_id, document_id="doc_bob_contrib", worldview="real", commit=False)
        contributions.contribute_direct(conn, kb_id=w.shared_real_id, source_kb_id=w.bob_personal_id, source_document_id="doc_bob_contrib", contributor_account_id=w.bob_id, approved=False, pending=True)

        # Direct-KB bridge suggestion on Reverse: 1999 -> 제과.
        dbm.insert_document(conn, Document(id="doc_rev_s", url="https://example.com/rev-s", title="Vienna 1913", raw_text="Sachertorte clue", source_type="web", content_hash="h_rev_s", fetched_at=100.0), kb_id=w.shared_fic_id)
        dbm.upsert_entity(conn, Entity(id="ent_rev_sacher", type="Concept", name="Sachertorte", observations=["Fictional scene clue"], sources=["doc_rev_s"]), kb_id=w.shared_fic_id, commit=False)
        dbm.insert_document(conn, Document(id="doc_pastry_s", url="https://example.com/pastry-s", title="Sachertorte Real", raw_text="Real 1832 cake", source_type="web", content_hash="h_pastry_s", fetched_at=100.0), kb_id=w.shared_real_id)
        dbm.upsert_entity(conn, Entity(id="ent_pastry_sacher", type="Concept", name="Sachertorte", observations=["Real 1832 chocolate cake"], sources=["doc_pastry_s"]), kb_id=w.shared_real_id, commit=False)
        layer_bridges.upsert_suggestion(conn, source_kb_id=w.shared_fic_id, source_entity_id="ent_rev_sacher", source_document_id="doc_rev_s", target_theme_id=None, target_kb_id=w.shared_real_id, target_entity_id="ent_pastry_sacher", target_norm_name="sachertorte", target_entity_type="Concept", proposed_bridge_kind="based_on_real", score=0.92)

        # Personal documents without a contribution or a bridge.
        dbm.insert_document(conn, Document(id="doc_alice_note", title="Alice Note", raw_text="Unclassified note", source_type="text", content_hash="h_au", fetched_at=101.0), kb_id=w.alice_personal_id)
        dbm.insert_document(conn, Document(id="doc_alice_unjudged", title="Alice Unjudged", raw_text="Unjudged note", source_type="text", content_hash="h_au2", fetched_at=102.0), kb_id=w.alice_personal_id)
        dbm.upsert_entity(conn, Entity(id="ent_alice_unjudged", type="Concept", name="Stollen", observations=["Holiday bread"], sources=["doc_alice_unjudged"]), kb_id=w.alice_personal_id, commit=False)
        p_alice_u = dbm.upsert_proposition(conn, kb_id=w.alice_personal_id, subject_entity_id="ent_alice_unjudged", predicate="observation", literal_text="Holiday bread", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=p_alice_u["id"], kb_id=w.alice_personal_id, document_id="doc_alice_unjudged", worldview=None, commit=False)
        dbm.insert_document(conn, Document(id="doc_alice_hidden", title="Alice Hidden", raw_text="Hidden unjudged note", source_type="text", content_hash="h_au_hid", fetched_at=103.0), kb_id=w.alice_personal_id)
        conn.execute("UPDATE documents SET hidden=1 WHERE id='doc_alice_hidden'")
        p_alice_h = dbm.upsert_proposition(conn, kb_id=w.alice_personal_id, subject_entity_id="ent_alice_unjudged", predicate="observation", literal_text="Hidden claim", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=p_alice_h["id"], kb_id=w.alice_personal_id, document_id="doc_alice_hidden", worldview=None, commit=False)

        dbm.insert_document(conn, Document(id="doc_bob_note", title="Bob Note", raw_text="Bob unclassified", source_type="text", content_hash="h_bu", fetched_at=101.0), kb_id=w.bob_personal_id)
        dbm.insert_document(conn, Document(id="doc_bob_unjudged", title="Bob Unjudged", raw_text="Bob unjudged note", source_type="text", content_hash="h_bu2", fetched_at=102.0), kb_id=w.bob_personal_id)
        dbm.upsert_entity(conn, Entity(id="ent_bob_unjudged", type="Concept", name="Kouign-amann", observations=["Breton pastry"], sources=["doc_bob_unjudged"]), kb_id=w.bob_personal_id, commit=False)
        p_bob_u = dbm.upsert_proposition(conn, kb_id=w.bob_personal_id, subject_entity_id="ent_bob_unjudged", predicate="observation", literal_text="Breton pastry", commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=p_bob_u["id"], kb_id=w.bob_personal_id, document_id="doc_bob_unjudged", worldview=None, commit=False)
        conn.commit()
    finally:
        conn.close()

    # Alice's Mediation Hub sees the 2 queues + accurate counts, and never sees Bob's personal doc or Bob's private KB.
    w.client.cookies.clear()
    r_alice = w.client.get("/api/syndication/mediation", headers=_cookie(w.alice_session))
    assert r_alice.status_code == 200, r_alice.text
    a_body = r_alice.json()
    assert a_body["counts"] == {"total": 3, "contributions": 1, "bridges": 1, "unjudged_documents": 1}
    assert "worldview_unverified" not in a_body
    [contribution] = a_body["contributions"]
    assert contribution["kb_number"] == w.shared_real_number
    assert contribution["kb_knowledge_type"] == "real"
    assert contribution["title"] == "Bob Linzer Torte Note"
    # The statement counts of the source document in the personal knowledge base of Bob (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 16).
    assert contribution["source_statement_counts"] == {"real": 1, "fictional": 0, "unjudged": 0}
    assert "source_worldview" not in contribution
    [bridge] = a_body["bridges"]
    assert bridge["target_kind"] == "kb"
    assert bridge["target_kb_number"] == w.shared_real_number
    assert bridge["proposed_bridge_kind"] == "based_on_real"
    # The source entity is not judged: it has the knowledge type of its shared knowledge base (rule U9).
    assert (bridge["source_kb_worldview"], bridge["source_worldview"], bridge["target_worldview"]) == ("fictional", "fictional", "real")
    routable = {kb["number"]: kb for kb in a_body["routable_kbs"]}
    assert w.shared_real_number in routable and w.bob_shared_real_number not in routable
    assert routable[w.shared_real_number]["knowledge_type"] == "real"

    a_curatable = a_body["curatable_kbs"]
    assert a_curatable[0]["number"] == "personal" and a_curatable[0]["knowledge_type"] is None
    a_cur_map = {kb["number"]: kb for kb in a_curatable}
    assert w.shared_real_number in a_cur_map and a_cur_map[w.shared_real_number]["knowledge_type"] == "real"
    assert w.shared_fic_number in a_cur_map and a_cur_map[w.shared_fic_number]["knowledge_type"] == "fictional"
    assert w.bob_shared_real_number not in a_cur_map
    assert a_body["personal_worldview_summary"] == {
        "unjudged_documents": 1,
        "documents": [
            {
                "id": "doc_alice_unjudged",
                "title": "Alice Unjudged",
                "statement_counts": {"real": 0, "fictional": 0, "unjudged": 1},
            }
        ],
    }

    # Bob's Mediation Hub has no item (never Alice's pending contribution review or Alice's bridges or Alice's personal docs).
    w.client.cookies.clear()
    r_bob = w.client.get("/api/syndication/mediation", headers=_cookie(w.bob_session))
    assert r_bob.status_code == 200, r_bob.text
    b_body = r_bob.json()
    assert b_body["counts"] == {"total": 1, "contributions": 0, "bridges": 0, "unjudged_documents": 1}
    assert b_body["contributions"] == [] and b_body["bridges"] == []
    b_curatable = b_body["curatable_kbs"]
    assert b_curatable[0]["number"] == "personal" and b_curatable[0]["knowledge_type"] is None
    b_cur_map = {kb["number"]: kb for kb in b_curatable}
    assert w.bob_shared_real_number in b_cur_map and b_cur_map[w.bob_shared_real_number]["knowledge_type"] == "real"
    assert w.shared_real_number not in b_cur_map and w.shared_fic_number not in b_cur_map
    assert b_body["personal_worldview_summary"] == {
        "unjudged_documents": 1,
        "documents": [
            {
                "id": "doc_bob_unjudged",
                "title": "Bob Unjudged",
                "statement_counts": {"real": 0, "fictional": 0, "unjudged": 1},
            }
        ],
    }


def _extract_claire_kbs(html_text: str) -> tuple[int, list[dict[str, Any]]]:
    import re

    m_active = re.search(r"activeKbId:\s*(\d+),", html_text)
    m_kbs = re.search(r"kbs:\s*(\[.*?\])\s*\n", html_text)
    assert m_active is not None and m_kbs is not None
    return int(m_active.group(1)), json.loads(m_kbs.group(1))


def test_syndication_config_kbs_includes_personal_first_and_joined_shared_kbs(
    med_world: tuple[_MediationWorld, _ConfigurableWorldviewProvider],
) -> None:
    w, _ = med_world

    # Alice sees her personal KB first, then her joined shared KBs; Bob's shared KB and Bob's personal KB stay excluded.
    w.client.cookies.clear()
    alice_res = w.client.get("/syndication", headers=_cookie(w.alice_session))
    assert alice_res.status_code == 200
    alice_active, alice_kbs = _extract_claire_kbs(alice_res.text)
    assert alice_active == w.alice_personal_id
    assert [kb["id"] for kb in alice_kbs] == [w.alice_personal_id, w.shared_real_id, w.shared_fic_id]
    assert alice_kbs[0]["is_personal"] is True
    assert all(kb["id"] not in (w.bob_personal_id, w.bob_shared_real_id) for kb in alice_kbs)

    # Bob sees his personal KB first, then his joined shared KBs (shared_real + bob_shared_real); unjoined shared_fic stays excluded.
    w.client.cookies.clear()
    bob_res = w.client.get("/syndication", headers=_cookie(w.bob_session))
    assert bob_res.status_code == 200
    bob_active, bob_kbs = _extract_claire_kbs(bob_res.text)
    assert bob_active == w.bob_personal_id
    assert [kb["id"] for kb in bob_kbs] == [w.bob_personal_id, w.shared_real_id, w.bob_shared_real_id]
    assert [kb["number"] for kb in bob_kbs] == [w.bob_personal_number, w.shared_real_number, w.bob_shared_real_number]
    assert bob_kbs[0]["is_personal"] is True
    assert all(kb["id"] not in (w.alice_personal_id, w.shared_fic_id) for kb in bob_kbs)

    # Passing ?kb=<personal_number> keeps personal KB active and preserves ordering.
    bob_personal_res = w.client.get(f"/syndication?kb={w.bob_personal_number}", headers=_cookie(w.bob_session))
    assert bob_personal_res.status_code == 200
    bob_personal_active, bob_personal_kbs = _extract_claire_kbs(bob_personal_res.text)
    assert bob_personal_active == w.bob_personal_id
    assert [kb["id"] for kb in bob_personal_kbs] == [w.bob_personal_id, w.shared_real_id, w.bob_shared_real_id]
