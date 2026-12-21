"""Tests for theme workspace routing, shared KB capabilities, contribution metadata, and CT4 boundaries."""

from __future__ import annotations

import html as html_lib
import json
import os
import time
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api.v1.schemas import ThemeDocumentListResponse, ThemeGraphResponse
from claire.collaboration import contributions
from claire.core import ids
from claire.core.config import Settings
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import bearer_headers
from tests.kb_paths import seed


class _AppbarTabInspector(HTMLParser):
    """Parse center tabs and meta tags from rendered HTML pages."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self._in_title = False
        self.centertab_hrefs: dict[str, str] = {}
        self.centertab_current: dict[str, str | None] = {}
        self.centertab_hidden: dict[str, bool] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        amap = {k.lower(): ("" if v is None else v) for k, v in attrs}
        if t == "title":
            self._in_title = True
        elif t == "meta" and "name" in amap and "content" in amap:
            self.meta[amap["name"]] = amap["content"]
        elif amap.get("id", "").startswith("centertab-"):
            el_id = amap["id"]
            self.centertab_hrefs[el_id] = amap.get("href", "")
            self.centertab_current[el_id] = amap.get("aria-current")
            self.centertab_hidden[el_id] = "hidden" in amap

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data


def _inspect_html(text: str) -> _AppbarTabInspector:
    parser = _AppbarTabInspector()
    parser.feed(text)
    parser.close()
    return parser


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    yield
    reset_secret_service()


def _insert_doc_and_graph(conn, *, kb_id: int, doc_id: str, title: str, fetched_at: float, hidden: int = 0, extraction_status: str = "extracted", entity_pairs: list[tuple[str, str]] | None = None) -> None:
    doc = Document(
        id=doc_id,
        url=f"https://example.test/docs/{doc_id}",
        title=title,
        raw_text=f"{title}\nContent for {doc_id}.",
        source_type="web",
        fetched_at=fetched_at,
        content_hash=f"hash_{doc_id}_{kb_id}",
    )
    dbm.insert_document(conn, doc, kb_id=kb_id)
    conn.execute(
        "UPDATE documents SET detail=?, detail_format='adoc', hidden=?, extraction_status=? WHERE id=? AND kb_id=?",
        (f"= {title}\n\nBody text for {title}.", hidden, extraction_status, doc_id, kb_id),
    )
    for left, right in (entity_pairs or []):
        e1 = Entity(id=f"{kb_id}_{left.lower()}", type="place", name=left, observations=[f"Entity {left}"], sources=[doc_id])
        e2 = Entity(id=f"{kb_id}_{right.lower()}", type="place", name=right, observations=[f"Entity {right}"], sources=[doc_id])
        dbm.upsert_entity(conn, e1, kb_id=kb_id)
        dbm.upsert_entity(conn, e2, kb_id=kb_id)
        dbm.upsert_relation(conn, Relation(id=f"{kb_id}_{left}_{right}", source_id=e1.id, target_id=e2.id, type="located_near"), kb_id=kb_id)


@pytest.fixture
def workspace_env(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    salt = dbm.read_id_salt(conn)
    now = time.time()

    admin_pub = ids.timestamp_id("accounts", salt=salt, unix_ms=int(now * 1000) + 1)
    conn.execute("UPDATE accounts SET public_id=?, username='opadmin', role='admin', status='active', display_name='Op Admin', profile_public=1 WHERE id=1", (admin_pub,))
    accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=1)

    account_ids: dict[str, int] = {"admin": 1}
    account_pubs: dict[str, int] = {"admin": admin_pub}
    for idx, (uname, dname) in enumerate([("alice", "Alice"), ("bob", "Bob"), ("carol", "Carol"), ("dave", "Dave")], start=2):
        pub_id = ids.timestamp_id("accounts", salt=salt, unix_ms=int(now * 1000) + idx)
        conn.execute(
            "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 1, ?, ?, ?)",
            (idx, pub_id, uname, dname, now, now, now),
        )
        account_ids[uname] = idx
        account_pubs[uname] = pub_id
    conn.commit()
    conn.close()

    settings = Settings(CLAIRE_DB_PATH=str(db_file), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="127.0.0.1:8765")
    manager = KnowledgeBaseManager(settings)
    admin_personal = manager.personal_kb_for(1)
    manager.update_kb(admin_personal.id, is_public=False)
    alice_personal = manager.define_kb("Alice Personal", is_personal=True, is_public=False, account_id=account_ids["alice"])
    bob_personal = manager.define_kb("Bob Personal", is_personal=True, is_public=False, account_id=account_ids["bob"])

    kb1 = manager.define_kb("Harbor Atlas", description="Coastal logs", account_id=account_ids["alice"], knowledge_type="real")
    kb2 = manager.define_kb("Beacon Archive", description="Lighthouse notes", account_id=account_ids["bob"], knowledge_type="real")
    kb_excluded = manager.define_kb("Excluded Harbor", account_id=account_ids["alice"], knowledge_type="real")
    kb_archived = manager.define_kb("Archived Harbor", account_id=account_ids["alice"], knowledge_type="real")
    manager.update_kb(kb_archived.id, state="archived")

    conn = dbm.connect(db_file)
    kb_collab.add_membership(conn, kb_id=kb1.id, account_id=account_ids["bob"], role="collaborator", state="active")
    kb_collab.add_membership(conn, kb_id=kb1.id, account_id=account_ids["carol"], role="member", state="active")
    kb_collab.add_membership(conn, kb_id=kb_archived.id, account_id=account_ids["bob"], role="collaborator", state="active")

    theme = themes_store.create_theme(conn, label="Maritime History", description="Harbors and beacons", knowledge_type="real")
    themes_store.update_theme(conn, int(theme["id"]), state="active")
    empty_theme = themes_store.create_theme(conn, label="Empty Theme", description="No active members", knowledge_type="real")

    themes_store.set_admin_member(conn, theme_id=int(theme["id"]), kb_id=kb1.id, pinned=True, excluded=False)
    themes_store.set_admin_member(conn, theme_id=int(theme["id"]), kb_id=kb2.id, pinned=True, excluded=False)
    themes_store.set_admin_member(conn, theme_id=int(theme["id"]), kb_id=kb_excluded.id, pinned=False, excluded=True)
    themes_store.set_admin_member(conn, theme_id=int(theme["id"]), kb_id=kb_archived.id, pinned=True, excluded=False)
    themes_store.set_admin_member(conn, theme_id=int(theme["id"]), kb_id=alice_personal.id, pinned=True, excluded=False)

    _insert_doc_and_graph(conn, kb_id=kb1.id, doc_id="doc_k1_a", title="Alpha Pier", fetched_at=100.0, entity_pairs=[("Harbor", "Lighthouse"), ("Lighthouse", "Dock")])
    _insert_doc_and_graph(conn, kb_id=kb1.id, doc_id="doc_k1_b", title="Beta Breakwater", fetched_at=200.0, entity_pairs=[("Breakwater", "Buoy")])
    _insert_doc_and_graph(conn, kb_id=kb1.id, doc_id="doc_k1_hidden", title="Hidden Chart", fetched_at=300.0, hidden=1, entity_pairs=[("SecretReef", "Shoal")])
    _insert_doc_and_graph(conn, kb_id=kb1.id, doc_id="doc_k1_pending", title="Pending Chart", fetched_at=310.0, extraction_status="pending", entity_pairs=[("PendingBay", "Cove")])
    _insert_doc_and_graph(conn, kb_id=kb2.id, doc_id="doc_k2_a", title="Beacon Tower", fetched_at=250.0, entity_pairs=[("Beacon", "Pier")])
    _insert_doc_and_graph(conn, kb_id=kb_excluded.id, doc_id="doc_k_excl", title="Excluded Log", fetched_at=260.0, entity_pairs=[("ExcludedPoint", "Cliff")])
    _insert_doc_and_graph(conn, kb_id=kb_archived.id, doc_id="doc_k_arch", title="Archived Log", fetched_at=270.0, entity_pairs=[("ArchivedJetty", "Port")])
    _insert_doc_and_graph(conn, kb_id=alice_personal.id, doc_id="doc_personal", title="Alice Private Log", fetched_at=280.0, entity_pairs=[("PrivateCove", "Skiff")])

    conn.commit()
    conn.close()

    app = server.create_app(settings)
    client = TestClient(app, base_url=settings.public_url, follow_redirects=False)
    headers = {
        "admin": bearer_headers(settings, account_id=account_ids["admin"], scope="owner"),
        "alice": bearer_headers(settings, account_id=account_ids["alice"], scope="owner"),
        "alice_write": bearer_headers(settings, account_id=account_ids["alice"], scope="write"),
        "alice_readonly": bearer_headers(settings, account_id=account_ids["alice"], scope="readonly"),
        "bob": bearer_headers(settings, account_id=account_ids["bob"], scope="owner"),
        "carol": bearer_headers(settings, account_id=account_ids["carol"], scope="owner"),
        "dave": bearer_headers(settings, account_id=account_ids["dave"], scope="owner"),
    }
    assert kb1.number is not None and kb2.number is not None and kb_excluded.number is not None and kb_archived.number is not None
    assert alice_personal.number is not None and bob_personal.number is not None
    numbers = SimpleNamespace(
        theme=ids.format_public_id(int(theme["number"])),
        empty_theme=ids.format_public_id(int(empty_theme["number"])),
        kb1=ids.format_public_id(kb1.number),
        kb2=ids.format_public_id(kb2.number),
        kb_excluded=ids.format_public_id(kb_excluded.number),
        kb_archived=ids.format_public_id(kb_archived.number),
        alice_personal=ids.format_public_id(alice_personal.number),
        bob_personal=ids.format_public_id(bob_personal.number),
    )
    return SimpleNamespace(client=client, settings=settings, manager=manager, headers=headers, numbers=numbers, account_ids=account_ids, account_pubs=account_pubs, kb1=kb1, kb2=kb2, kb_archived=kb_archived, alice_personal=alice_personal)


def test_v1_theme_documents_and_graph_aggregation_filters_and_sealed_schemas(workspace_env) -> None:
    env = workspace_env
    client = env.client
    num = env.numbers

    # Multi-KB aggregation and strict sealed schema validation.
    docs_res = client.get(f"/api/v1/themes/{num.theme}/documents")
    assert docs_res.status_code == 200, docs_res.text
    docs_model = ThemeDocumentListResponse.model_validate(docs_res.json())
    assert docs_model.theme_number == num.theme
    assert docs_model.theme_label == "Maritime History"
    assert docs_model.knowledge_type == "real"
    assert [m.kb_number for m in docs_model.knowledge_bases] == [num.kb1, num.kb2]
    assert [d.id for d in docs_model.documents] == ["doc_k2_a", "doc_k1_b", "doc_k1_a"]
    assert docs_model.total == 3

    # Excluded, hidden, pending, archived, and personal docs must never leak.
    doc_ids = {d.id for d in docs_model.documents}
    assert doc_ids.isdisjoint({"doc_k1_hidden", "doc_k1_pending", "doc_k_excl", "doc_k_arch", "doc_personal"})

    # Filter by kb, search query q, and before cursor pagination.
    kb1_docs = client.get(f"/api/v1/themes/{num.theme}/documents?kb={num.kb1}").json()
    assert [d["id"] for d in kb1_docs["documents"]] == ["doc_k1_b", "doc_k1_a"]
    assert [m["kb_number"] for m in kb1_docs["knowledge_bases"]] == [num.kb1, num.kb2]

    q_docs = client.get(f"/api/v1/themes/{num.theme}/documents?q=Beacon").json()
    assert [d["id"] for d in q_docs["documents"]] == ["doc_k2_a"]

    page1 = client.get(f"/api/v1/themes/{num.theme}/documents?limit=1").json()
    assert [d["id"] for d in page1["documents"]] == ["doc_k2_a"]
    assert page1["next_before"] is not None
    page2 = client.get(f"/api/v1/themes/{num.theme}/documents?limit=2&before={page1['next_before']}").json()
    assert [d["id"] for d in page2["documents"]] == ["doc_k1_b", "doc_k1_a"]
    assert page2["next_before"] is None

    # Aggregated graph and max_nodes / kb filter + sealed schema validation.
    graph_res = client.get(f"/api/v1/themes/{num.theme}/graph")
    assert graph_res.status_code == 200, graph_res.text
    graph_model = ThemeGraphResponse.model_validate(graph_res.json())
    assert graph_model.stats.knowledge_bases == 2
    assert graph_model.stats.documents == 3
    node_labels = {n.label for n in graph_model.nodes}
    assert {"Harbor", "Lighthouse", "Dock", "Breakwater", "Buoy", "Beacon", "Pier"}.issubset(node_labels)
    assert node_labels.isdisjoint({"SecretReef", "PendingBay", "ExcludedPoint", "ArchivedJetty", "PrivateCove"})

    capped_graph = ThemeGraphResponse.model_validate(client.get(f"/api/v1/themes/{num.theme}/graph?max_nodes=2").json())
    assert len(capped_graph.nodes) == 2
    assert capped_graph.stats.nodes == 2
    assert len({n.kb_number for n in capped_graph.nodes}) == 2

    kb2_graph = ThemeGraphResponse.model_validate(client.get(f"/api/v1/themes/{num.theme}/graph?kb={num.kb2}").json())
    assert kb2_graph.stats.knowledge_bases == 1
    assert {n.kb_number for n in kb2_graph.nodes} == {num.kb2}

    # Unknown and empty themes return 404.
    for bad in ("999999", "not-a-number", num.empty_theme):
        assert client.get(f"/api/v1/themes/{bad}/documents").status_code == 404
        assert client.get(f"/api/v1/themes/{bad}/graph").status_code == 404


def test_theme_workspace_routes_and_documents_404(workspace_env) -> None:
    env = workspace_env
    client = env.client
    num = env.numbers
    html_hdr = {"Accept": "text/html"}
    json_hdr = {"Accept": "application/json"}

    # Bare /themes/{number}/ (even with retired ?view= query) renders theme_detail.
    for path in (f"/themes/{num.theme}/", f"/themes/{num.theme}/?view=reader", f"/themes/{num.theme}/?view=graph"):
        bare = client.get(path, headers=html_hdr)
        assert bare.status_code == 200, path
        assert 'data-public-view="theme_detail"' in bare.text, path

    # Retired /read, /graph, /read/{doc_id}, and /graph/{entity_id} paths return 404.
    for path in (
        f"/themes/{num.theme}/read",
        f"/themes/{num.theme}/graph",
        f"/themes/{num.theme}/read/doc_k1_a",
        f"/themes/{num.theme}/graph/{env.kb1.id}_harbor",
    ):
        assert client.get(path, headers=html_hdr).status_code == 404, path
        assert client.get(path, headers=json_hdr).status_code == 404, path
    # Fixed workspace section paths (/documents, /entities) enter theme workspace HTML on HTML requests and return 404 for JSON.
    for path in (
        f"/themes/{num.theme}/documents",
        f"/themes/{num.theme}/entities",
    ):
        anon_resp = client.get(path, headers=html_hdr)
        assert anon_resp.status_code == 200, path
        assert 'data-public-view' not in anon_resp.text, path
        insp = _inspect_html(anon_resp.text)
        assert insp.title.strip() == "Maritime History", path
        assert insp.meta["claire-api-base"] == f"/themes/{num.theme}/", path
        assert insp.meta["claire-root-base"] == "/", path
        assert insp.meta["claire-storage-key"] == "anon", path
        ws_meta = json.loads(html_lib.unescape(insp.meta["claire-theme-workspace"]))
        assert ws_meta == {
            "number": num.theme,
            "label": "Maritime History",
            "description": "Harbors and beacons",
            "knowledge_type": "real",
            "shared_knowledge_bases": 3,
            "is_authenticated": False,
            "is_admin": False,
            "scope": "anonymous",
            "home_href": "/",
        }
        assert "Alice Personal" not in anon_resp.text
        assert num.alice_personal not in anon_resp.text
        assert client.get(path, headers=json_hdr).status_code == 404, path

    # Authenticated viewer gets a<public_id> storage-key and private personal KB in selector.
    auth_resp = client.get(f"/themes/{num.theme}/documents", headers={**env.headers["alice"], **html_hdr})
    assert auth_resp.status_code == 200
    auth_insp = _inspect_html(auth_resp.text)
    assert auth_insp.meta["claire-storage-key"] == f"a{env.account_pubs['alice']}"
    auth_meta = json.loads(html_lib.unescape(auth_insp.meta["claire-theme-workspace"]))
    assert auth_meta["is_authenticated"] is True
    assert auth_meta["is_admin"] is False
    assert auth_meta["scope"] == "owner"
    assert auth_meta["home_href"] == "/@alice/"
    assert num.alice_personal in auth_resp.text
    assert num.bob_personal not in auth_resp.text


def test_shared_kb_workspace_routing_and_selector(workspace_env) -> None:
    env = workspace_env
    client = env.client
    num = env.numbers
    html_hdr = {"Accept": "text/html"}

    # Bare /kb/{number}/ HTML renders the Common Workspace Home (WORKSPACE_HTML); Accept: application/json returns {"knowledge_base": ...}.
    bare = client.get(f"/kb/{num.kb1}/", headers=html_hdr)
    assert bare.status_code == 200
    assert "data-public-view" not in bare.text
    for marker in ('id="homewrap"', 'id="home-shared-manage"', 'id="home-shared-members"', 'id="bar"'):
        assert marker in bare.text, marker
    bare_insp = _inspect_html(bare.text)
    assert bare_insp.meta["claire-api-base"] == f"/kb/{num.kb1}/"
    assert num.alice_personal not in bare.text
    kb_json = client.get(f"/kb/{num.kb1}/", headers={"Accept": "application/json"})
    assert kb_json.status_code == 200
    assert kb_json.json()["knowledge_base"]["number"] == num.kb1

    # ?view=reader|graph|presentation|home enter workspace_ui workspace.
    for mode in ("reader", "graph", "presentation", "home"):
        resp = client.get(f"/kb/{num.kb1}/?view={mode}", headers={**env.headers["alice"], **html_hdr})
        assert resp.status_code == 200, mode
        assert 'data-public-view' not in resp.text, mode
        insp = _inspect_html(resp.text)
        assert insp.meta["claire-api-base"] == f"/kb/{num.kb1}/"
        assert num.alice_personal in resp.text
        assert num.bob_personal not in resp.text

    # Anonymous viewer on /kb/{number}/?view=reader does not see Alice's private personal KB.
    anon_ws = client.get(f"/kb/{num.kb1}/?view=reader", headers=html_hdr)
    assert anon_ws.status_code == 200
    assert num.alice_personal not in anon_ws.text

    # Retired /read, /read/{doc_id}, and /graph/{entity_id} return 404; canonical section paths enter the workspace; /graph returns JSON; retired ?doc= and ?node= do not 308 redirect.
    for path in (f"/kb/{num.kb1}/read", f"/kb/{num.kb1}/read/doc_k1_a", f"/kb/{num.kb1}/graph/{env.kb1.id}_harbor"):
        assert client.get(path, headers=html_hdr).status_code == 404, path
    for path in (f"/kb/{num.kb1}/documents", f"/kb/{num.kb1}/entities"):
        resp = client.get(path, headers=html_hdr)
        assert resp.status_code == 200 and 'id="homewrap"' in resp.text, path
    kb_graph = client.get(f"/kb/{num.kb1}/graph", headers=html_hdr)
    assert kb_graph.status_code == 200 and kb_graph.headers["content-type"].startswith("application/json")
    assert client.get(f"/kb/{num.kb1}/?doc=doc_k1_a", headers=html_hdr).status_code == 200
    assert client.get(f"/kb/{num.kb1}/?node={env.kb1.id}_harbor", headers=html_hdr).status_code == 200


def test_whoami_shared_kb_capability_matrix_and_personal_kind(workspace_env) -> None:
    env = workspace_env
    client = env.client
    num = env.numbers

    # Personal KB preserves existing fields and reports kb_kind="personal".
    personal_who = client.get("/@alice/whoami", headers=env.headers["alice"])
    assert personal_who.status_code == 200
    p_data = personal_who.json()
    assert p_data["scope"] == "owner"
    assert p_data["relation"] == "owner"
    assert p_data["is_admin"] is False
    assert p_data["server"] == {"mode": "network"}
    assert p_data["kb_kind"] == "personal"

    # Shared KB capability matrix.
    expected = [
        (None, "anonymous", None, False, ["read"]),
        ("dave", "owner", None, False, ["read"]),
        ("carol", "owner", "member", False, ["contribute_direct", "read"]),
        ("bob", "owner", "collaborator", False, ["contribute_direct", "curate", "maintain", "read", "review"]),
        ("alice", "owner", "moderator", False, ["contribute_direct", "curate", "document_merge", "maintain", "people", "read", "remove", "review", "settings"]),
        ("admin", "owner", None, True, ["contribute_direct", "curate", "document_merge", "maintain", "people", "read", "remove", "review", "settings"]),
        ("alice_write", "write", "moderator", False, ["contribute_direct", "read"]),
        ("alice_readonly", "readonly", "moderator", False, ["read"]),
    ]
    for who_key, exp_scope, exp_role, exp_admin, exp_caps in expected:
        hdrs = {} if who_key is None else env.headers[who_key]
        res = client.get(f"/kb/{num.kb1}/whoami", headers=hdrs)
        assert res.status_code == 200, who_key
        data = res.json()
        assert data["scope"] == exp_scope, who_key
        assert data["is_admin"] is exp_admin, who_key
        assert data["kb_kind"] == "shared", who_key
        assert data["kb_number"] == num.kb1, who_key
        assert data["kb_archived"] is False, who_key
        assert data["kb_role"] == exp_role, who_key
        assert data["kb_capabilities"] == exp_caps, who_key

    # Archived shared KB drops ARCHIVED_BLOCKED capabilities.
    for who_key, exp_role in (("alice", "moderator"), ("bob", "collaborator"), ("admin", None)):
        res = client.get(f"/kb/{num.kb_archived}/whoami", headers=env.headers[who_key])
        assert res.status_code == 200
        data = res.json()
        assert data["kb_archived"] is True
        assert data["kb_role"] == exp_role
        expected_archived_caps = ["people", "read", "settings"] if who_key in ("alice", "admin") else ["read"]
        assert data["kb_capabilities"] == expected_archived_caps


def test_shared_kb_document_contributions_renditions_and_ct4(workspace_env) -> None:
    env = workspace_env
    client = env.client
    num = env.numbers

    # Seed an extracted document in KB 0 (mock provider) and copy it into Alice's personal KB, then contribute into shared kb1.
    report = seed(env.settings, 0, "Sea Anchor\nDetailed anchor notes for shared KB contribution test. " * 3)
    assert report.error is None, report.error
    conn = dbm.connect(env.settings.db_file)
    try:
        personal_doc_id = contributions.copy_document(conn, source_document_id=str(report.document_id), source_kb_id=0, target_kb_id=env.alice_personal.id, hidden=False).document_id
        conn.commit()
    finally:
        conn.close()

    contrib_res = client.post(f"/api/v1/kbs/{num.kb1}/contributions", json={"document_id": personal_doc_id}, headers=env.headers["alice"])
    assert contrib_res.status_code in (200, 201), contrib_res.text
    contrib_num = str(contrib_res.json()["contribution"]["number"])

    # Locate the copied document_id inside kb1.
    conn = dbm.connect_existing(env.settings.db_file, readonly=True)
    try:
        contrib_row = kb_collab.get_contribution(conn, int(contrib_num))
        assert contrib_row is not None
        shared_doc_id = str(contrib_row["document_id"])
    finally:
        conn.close()

    # documents_list_route attaches kb_number, contribution_number, contribution_state in batch.
    list_res = client.get(f"/kb/{num.kb1}/documents", headers=env.headers["alice"])
    assert list_res.status_code == 200, list_res.text
    listed_by_id = {d["id"]: d for d in list_res.json()["documents"]}
    assert listed_by_id[shared_doc_id]["kb_number"] == num.kb1
    assert listed_by_id[shared_doc_id]["contribution_number"] == contrib_num
    assert listed_by_id[shared_doc_id]["contribution_state"] == "visible"
    # Seeded doc without contribution row still gets kb_number.
    assert listed_by_id["doc_k1_a"]["kb_number"] == num.kb1
    assert "contribution_number" not in listed_by_id["doc_k1_a"]

    # document_detail_route attaches contribution metadata and curate-based can_add_renditions.
    for who_key, expected_can_add in (("alice", True), ("bob", True), ("admin", True), ("carol", False), ("alice_write", False), ("alice_readonly", False), (None, False)):
        hdrs = {} if who_key is None else env.headers[who_key]
        detail_res = client.get(f"/kb/{num.kb1}/document?id={shared_doc_id}", headers=hdrs)
        assert detail_res.status_code == 200, (who_key, detail_res.text)
        body = detail_res.json()
        assert body["kb_number"] == num.kb1
        assert body["contribution_number"] == contrib_num
        assert body["contribution_state"] == "visible"
        assert body["can_add_renditions"] is expected_can_add, who_key

    # Archived KB blocks curate, so can_add_renditions is False.
    arch_detail = client.get(f"/kb/{num.kb_archived}/document?id=doc_k_arch", headers=env.headers["alice"])
    assert arch_detail.status_code == 200
    assert arch_detail.json()["can_add_renditions"] is False

    # CT4 preservation: direct ingest and document/purge are blocked on shared KBs.
    ingest_shared = client.post(f"/kb/{num.kb1}/ingest", json={"payload": "Direct text"}, headers=env.headers["alice"])
    assert (ingest_shared.status_code, ingest_shared.json()["error"]) == (403, "kb_ingest_by_contribution")

    purge_shared = client.post(f"/kb/{num.kb1}/document/purge", json={"id": shared_doc_id}, headers=env.headers["alice"])
    assert (purge_shared.status_code, purge_shared.json()["error"]) == (403, "kb_remove_by_contribution")

    # Curation/maintenance actions and contribution removal work on shared KBs.
    assert client.post(f"/kb/{num.kb1}/document/pin", json={"id": shared_doc_id, "pinned": True}, headers=env.headers["bob"]).status_code == 200
    assert client.post(f"/kb/{num.kb1}/document/title", json={"id": shared_doc_id, "title": "Updated Sea Anchor"}, headers=env.headers["bob"]).status_code == 200
    assert client.post(f"/kb/{num.kb1}/document/hide", json={"id": shared_doc_id, "hidden": True}, headers=env.headers["bob"]).status_code == 200
    assert client.post(f"/kb/{num.kb1}/document/hide", json={"id": shared_doc_id, "hidden": False}, headers=env.headers["bob"]).status_code == 200
    regen_res = client.post(f"/kb/{num.kb1}/regenerate", json={"doc_id": shared_doc_id, "component": "summary", "dry_run": False}, headers=env.headers["admin"])
    assert regen_res.status_code == 200, regen_res.text

    remove_res = client.post(f"/kb/{num.kb1}/contributions/{contrib_num}/remove", json={"reason": "off_subject"}, headers=env.headers["alice"])
    assert remove_res.status_code == 200, remove_res.text
    assert client.get(f"/kb/{num.kb1}/document?id={shared_doc_id}", headers=env.headers["alice"]).status_code == 404


def test_appbar_center_tabs_scoping(workspace_env) -> None:
    env = workspace_env
    client = env.client
    num = env.numbers
    html_hdr = {"Accept": "text/html"}

    # Anonymous general public pages keep center tabs hidden.
    for path in ("/", "/themes", "/directory", "/about"):
        resp = client.get(path, headers=html_hdr)
        assert resp.status_code == 200, path
        insp = _inspect_html(resp.text)
        assert insp.centertab_hrefs == {}, path

    # Signed-in general public pages use caller's personal workspace href.
    signed_themes = client.get("/themes", headers={**env.headers["alice"], **html_hdr})
    assert signed_themes.status_code == 200
    signed_insp = _inspect_html(signed_themes.text)
    assert signed_insp.centertab_hrefs["centertab-home"] == "/@alice/"
    assert signed_insp.centertab_hrefs["centertab-documents"] == "/@alice/documents"
    assert signed_insp.centertab_hrefs["centertab-entities"] == "/@alice/entities"
    assert signed_insp.centertab_hidden["centertab-syndication"] is False

    # Theme detail (/themes/{number}/) scopes link center tabs to the theme fixed paths for both anonymous and signed-in viewers.
    theme_base = f"/themes/{num.theme}/"
    anon_insp = _inspect_html(client.get(theme_base, headers=html_hdr).text)
    assert anon_insp.centertab_hrefs["centertab-home"] == theme_base
    assert anon_insp.centertab_current["centertab-home"] == "page"
    assert anon_insp.centertab_hrefs["centertab-documents"] == f"{theme_base}documents"
    assert anon_insp.centertab_hrefs["centertab-entities"] == f"{theme_base}entities"
    assert anon_insp.centertab_hidden["centertab-syndication"] is True

    auth_insp = _inspect_html(client.get(theme_base, headers={**env.headers["alice"], **html_hdr}).text)
    assert auth_insp.centertab_hrefs["centertab-home"] == theme_base
    assert auth_insp.centertab_current["centertab-home"] == "page"
    assert auth_insp.centertab_hrefs["centertab-documents"] == f"{theme_base}documents"
    assert auth_insp.centertab_hrefs["centertab-entities"] == f"{theme_base}entities"
    assert auth_insp.centertab_hidden["centertab-syndication"] is False

    # Shared KB (/kb/{number}/) renders workspace center tabs with #centertab-home active.
    for hdrs in (html_hdr, {**env.headers["alice"], **html_hdr}):
        kb_insp = _inspect_html(client.get(f"/kb/{num.kb1}/", headers=hdrs).text)
        assert kb_insp.centertab_current["centertab-home"] == "page"
        assert {"centertab-home", "centertab-documents", "centertab-entities", "centertab-presentation", "centertab-syndication"}.issubset(kb_insp.centertab_current)
        assert kb_insp.centertab_hrefs["centertab-syndication"] == "/syndication"
