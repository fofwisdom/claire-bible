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


class _ConfigurableHintProvider(MockProvider):
    def __init__(self, hint: Literal["real", "fictional", "mixed"] | None = None) -> None:
        super().__init__()
        self.next_hint: Literal["real", "fictional", "mixed"] | None = hint

    def extract(self, doc: Document, ontology_block: str = "", *, worldview: str = "real", reference_lexicon: str = "") -> ExtractionResult:
        return ExtractionResult(
            summary=f"Summary of {doc.title or doc.id}",
            worldview_hint=self.next_hint,
            key_claims=[f"Key claim from {doc.title or doc.id}"],
            entities=[ExtractedEntity(name="Sachertorte", type="Concept", observations=["Viennese pastry note."])],
            relations=[],
            raw_response=json.dumps({"summary": f"Summary of {doc.title or doc.id}", "worldview_hint": self.next_hint}),
            model="mock",
            prompt_version="extract-v12",
        )


@pytest.fixture()
def med_world(tmp_path: Path) -> Iterator[tuple[_MediationWorld, _ConfigurableHintProvider]]:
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
    provider = _ConfigurableHintProvider("real")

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


def test_link_preview_ssrf_blocks_and_safe_plain_text_extraction(med_world: tuple[_MediationWorld, _ConfigurableHintProvider], monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_one_stop_ingest_ct4_auto_contribute_firewall_and_authz(med_world: tuple[_MediationWorld, _ConfigurableHintProvider], monkeypatch: pytest.MonkeyPatch) -> None:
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

    # 2. v1 One-stop ingest with provider worldview_hint='real' ingests into personal KB (CT4) AND auto-contributes to real shared KB.
    provider.next_hint = "real"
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

    # Verify personal KB holds the source doc (CT4) and shared KB received the contribution.
    conn = dbm.connect_existing(w.settings.db_file, readonly=True)
    try:
        assert dbm.get_document_row(conn, v1_body["document_id"], kb_id=w.alice_personal_id) is not None
        assert conn.execute("SELECT COUNT(*) FROM kb_contributions WHERE kb_id=? AND source_document_id=?", (w.shared_real_id, v1_body["document_id"])).fetchone()[0] == 1
    finally:
        conn.close()

    # 3. Flip Alice's personal KB to mixed (effective='fictional'), then ingest an unverified doc (worldview_hint=None) targeting real shared KB:
    #    personal doc is preserved (CT4), while contribution fails closed with worldview_firewall_blocked + unverified_personal_document!
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        dbm.insert_document(conn, Document(id="doc_alice_fic_seed", title="Fictional Seed", raw_text="Fictional lore", source_type="text", content_hash="h_fic_seed", fetched_at=100.0), kb_id=w.alice_personal_id)
        dbm.set_document_worldview_hint(conn, "doc_alice_fic_seed", "fictional", kb_id=w.alice_personal_id)
        assert worldview.effective_worldview(conn, w.alice_personal_id) == "fictional"
    finally:
        conn.close()

    provider.next_hint = None
    w.client.cookies.clear()
    r_blocked = w.client.post(
        "/api/v1/kbs/personal/ingest",
        json={"payload": "Ambiguous Vienna café notes without hint.", "extraction_mode": "provider", "renditions": [], "target_kb_number": w.shared_real_number},
        headers=alice_hdrs,
    )
    assert r_blocked.status_code == 200, r_blocked.text
    blk_body = r_blocked.json()
    assert blk_body["document_id"]
    assert blk_body["contribution_error"] == "worldview_firewall_blocked"
    assert blk_body["contribution_worldview_reason"] == "unverified_personal_document"
    conn = dbm.connect_existing(w.settings.db_file, readonly=True)
    try:
        assert dbm.get_document_row(conn, blk_body["document_id"], kb_id=w.alice_personal_id) is not None
    finally:
        conn.close()

    # 4. Legacy POST /ingest with target_kb also ingests into personal KB and auto-contributes when real.
    provider.next_hint = "real"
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


def test_mediation_hub_api_aggregates_and_enforces_owner_scoping(med_world: tuple[_MediationWorld, _ConfigurableHintProvider]) -> None:
    w, _ = med_world

    # Seed:
    # (a) Bob contributes a real doc to Alice's shared_real KB (pending -> Alice can review, Bob cannot).
    # (b) Direct-KB bridge suggestion from Alice's Reverse: 1999 (fictional) -> 제과 (real) (Alice can curate, Bob cannot).
    # (c) Unverified personal document in Alice's mixed personal KB (Alice sees it, Bob does not).
    # (d) Bob's own unverified personal document in Bob's mixed personal KB (Bob sees only his own, never Alice's).
    conn = dbm.connect_existing(w.settings.db_file)
    try:
        # Bob's real personal doc -> pending contribution into shared_real (which Alice moderates).
        dbm.insert_document(conn, Document(id="doc_bob_contrib", url="https://example.com/bob-contrib", canonical_url="https://example.com/bob-contrib", title="Bob Linzer Torte Note", raw_text="Linzer torte historical recipe.", source_type="web", content_hash="h_bob_c", fetched_at=100.0), kb_id=w.bob_personal_id)
        dbm.set_document_worldview_hint(conn, "doc_bob_contrib", "real", kb_id=w.bob_personal_id, commit=False)
        dbm.log_extraction(conn, document_id="doc_bob_contrib", provider="mock", model="mock", prompt_version="extract-v12", raw_response=json.dumps({"summary": "Linzer torte origin note."}), kb_id=w.bob_personal_id)
        dbm.upsert_entity(conn, Entity(id="ent_bob_linzer", type="Concept", name="Linzer Torte", observations=["Austrian torte"], sources=["doc_bob_contrib"]), kb_id=w.bob_personal_id, commit=False)
        contributions.contribute_direct(conn, kb_id=w.shared_real_id, source_kb_id=w.bob_personal_id, source_document_id="doc_bob_contrib", contributor_account_id=w.bob_id, approved=False, pending=True)

        # Direct-KB bridge suggestion on Reverse: 1999 -> 제과.
        dbm.insert_document(conn, Document(id="doc_rev_s", url="https://example.com/rev-s", title="Vienna 1913", raw_text="Sachertorte clue", source_type="web", content_hash="h_rev_s", fetched_at=100.0), kb_id=w.shared_fic_id)
        dbm.upsert_entity(conn, Entity(id="ent_rev_sacher", type="Concept", name="Sachertorte", observations=["Fictional scene clue"], sources=["doc_rev_s"]), kb_id=w.shared_fic_id, commit=False)
        dbm.insert_document(conn, Document(id="doc_pastry_s", url="https://example.com/pastry-s", title="Sachertorte Real", raw_text="Real 1832 cake", source_type="web", content_hash="h_pastry_s", fetched_at=100.0), kb_id=w.shared_real_id)
        dbm.upsert_entity(conn, Entity(id="ent_pastry_sacher", type="Concept", name="Sachertorte", observations=["Real 1832 chocolate cake"], sources=["doc_pastry_s"]), kb_id=w.shared_real_id, commit=False)
        layer_bridges.upsert_suggestion(conn, source_kb_id=w.shared_fic_id, source_entity_id="ent_rev_sacher", source_document_id="doc_rev_s", target_theme_id=None, target_kb_id=w.shared_real_id, target_entity_id="ent_pastry_sacher", target_norm_name="sachertorte", target_entity_type="Concept", proposed_bridge_kind="based_on_real", score=0.92)

        # Alice mixed personal KB with 1 fictional doc + 1 unverified doc.
        dbm.insert_document(conn, Document(id="doc_alice_fic", title="Alice Fic", raw_text="Fictional", source_type="text", content_hash="h_af", fetched_at=100.0), kb_id=w.alice_personal_id)
        dbm.set_document_worldview_hint(conn, "doc_alice_fic", "fictional", kb_id=w.alice_personal_id, commit=False)
        dbm.insert_document(conn, Document(id="doc_alice_unv", title="Alice Unverified Note", raw_text="Unclassified note", source_type="text", content_hash="h_au", fetched_at=101.0), kb_id=w.alice_personal_id)

        # Bob mixed personal KB with 1 fictional doc + 1 unverified doc.
        dbm.insert_document(conn, Document(id="doc_bob_fic", title="Bob Fic", raw_text="Fictional", source_type="text", content_hash="h_bf", fetched_at=100.0), kb_id=w.bob_personal_id)
        dbm.set_document_worldview_hint(conn, "doc_bob_fic", "fictional", kb_id=w.bob_personal_id, commit=False)
        dbm.insert_document(conn, Document(id="doc_bob_unv", title="Bob Unverified Note", raw_text="Bob unclassified", source_type="text", content_hash="h_bu", fetched_at=101.0), kb_id=w.bob_personal_id)
        conn.commit()
    finally:
        conn.close()

    # Alice's Mediation Hub sees all 3 queues + accurate counts, and never sees Bob's personal doc or Bob's private KB.
    w.client.cookies.clear()
    r_alice = w.client.get("/api/syndication/mediation", headers=_cookie(w.alice_session))
    assert r_alice.status_code == 200, r_alice.text
    a_body = r_alice.json()
    assert a_body["counts"] == {"total": 3, "contributions": 1, "bridges": 1, "worldview_unverified": 1}
    assert a_body["contributions"][0]["kb_number"] == w.shared_real_number
    assert a_body["contributions"][0]["title"] == "Bob Linzer Torte Note"
    assert a_body["bridges"][0]["target_kind"] == "kb"
    assert a_body["bridges"][0]["target_kb_number"] == w.shared_real_number
    assert a_body["bridges"][0]["proposed_bridge_kind"] == "based_on_real"
    assert [d["document_id"] for d in a_body["worldview_unverified"]] == ["doc_alice_unv"]
    routable_nums = {kb["number"] for kb in a_body["routable_kbs"]}
    assert w.shared_real_number in routable_nums and w.bob_shared_real_number not in routable_nums

    # Bob's Mediation Hub sees ONLY Bob's unverified personal doc (never Alice's pending contribution review or Alice's bridges or Alice's personal docs).
    w.client.cookies.clear()
    r_bob = w.client.get("/api/syndication/mediation", headers=_cookie(w.bob_session))
    assert r_bob.status_code == 200, r_bob.text
    b_body = r_bob.json()
    assert b_body["counts"] == {"total": 1, "contributions": 0, "bridges": 0, "worldview_unverified": 1}
    assert [d["document_id"] for d in b_body["worldview_unverified"]] == ["doc_bob_unv"]
