"""Tests for multi-account isolation across MCP tools and bearer token scoping (P3 L3-e)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.testclient import TestClient

from tests.auth_helpers import issue_oauth_token
from tests.kb_paths import kb_number

from claire.api.mcp_tools import build_mcp_app, current_principal
from claire.api.principal import PRINCIPAL_STATE_KEY, Principal
from claire.api.security import CORSPolicyMiddleware, WebRuntimeConfig
from claire.core.config import Settings
from claire.ontology.base import Document
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager


def _add_member_account(conn: sqlite3.Connection, account_id: int, username: str, status: str = "active") -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) "
        "VALUES (?, ?, ?, 'member', ?, ?, 0, ?, ?)",
        (account_id, (1 << 57) + account_id, username, status, username.capitalize(), now, now),
    )
    conn.commit()



def _create_test_theme(
    tm: KnowledgeBaseManager,
    settings: Settings,
    label: str,
    *,
    account_id: int,
    is_personal: bool = False,
    is_public: bool = True,
) -> KnowledgeBaseInfo:
    """``is_personal=True``: the personal knowledge base of the account (public or private). Else a shared knowledge base that the account made: no owner and always public (CT5), so ``is_public`` has no effect on it."""
    if is_personal:
        return tm.define_kb(label, is_personal=True, is_public=is_public, account_id=account_id)
    return tm.define_kb(label, account_id=account_id, knowledge_type="real")


# --- 3. MCP Tools Isolation & Readonly Tests -----------------------------------


def test_mcp_tools_account_theme_isolation_and_write_scope(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)

    # 1. Accounts setup
    accounts_store.AccountStore(conn).complete_setup(1, username="adminuser", display_name="Admin")
    _add_member_account(conn, account_id=2, username="memberbob", status="active")

    # 2. Themes setup
    # Theme 0 (Admin default)
    dbm.insert_document(
        conn,
        Document(id="doc_admin_0", url="https://ex.com/a0", title="Admin Default Doc", raw_text="Admin default content", source_type="web", content_hash="h_a0"),
        kb_id=0,
    )
    conn.close()

    settings = Settings(
        CLAIRE_DB_PATH=str(db_file),
    )
    tm = KnowledgeBaseManager(settings)

    # Theme 1: Admin private theme
    t1 = _create_test_theme(tm, settings, "Admin Private Theme", account_id=1, is_public=False)
    t1_s = tm.get_settings_for_kb(t1.id, settings)
    c1 = dbm.connect(t1_s.db_file)
    dbm.init_db(c1)
    dbm.insert_document(c1, Document(id="doc_admin_1", url="https://ex.com/a1", title="Admin Priv Doc", raw_text="Admin private content", source_type="web", content_hash="h_a1"), kb_id=t1.id)
    c1.close()

    # Theme 2: Member default theme (account_id = 2, is_personal = True, is_public = False)
    t2 = _create_test_theme(tm, settings, "Bob Default Theme", account_id=2, is_personal=True, is_public=False)
    t2_s = tm.get_settings_for_kb(t2.id, settings)
    c2 = dbm.connect(t2_s.db_file)
    dbm.init_db(c2)
    dbm.insert_document(c2, Document(id="doc_bob_default", url="https://ex.com/b0", title="Bob Default Doc", raw_text="Bob default content", source_type="web", content_hash="h_b0"), kb_id=t2.id)
    c2.close()

    # Theme 3: Member collab-accessible theme (account_id = 2, is_collaborator_accessible = True, is_public = False)
    t3 = _create_test_theme(tm, settings, "Bob Collab Theme", account_id=2, is_personal=False, is_public=False)
    t3_s = tm.get_settings_for_kb(t3.id, settings)
    c3 = dbm.connect(t3_s.db_file)
    dbm.init_db(c3)
    dbm.insert_document(c3, Document(id="doc_bob_collab", url="https://ex.com/b1", title="Bob Collab Doc", raw_text="Bob collab content", source_type="web", content_hash="h_b1"), kb_id=t3.id)
    c3.close()

    # Theme 4: Member public theme (account_id = 2, is_public = True)
    t4 = _create_test_theme(tm, settings, "Bob Public Theme", account_id=2, is_personal=False, is_public=True)
    t4_s = tm.get_settings_for_kb(t4.id, settings)
    c4 = dbm.connect(t4_s.db_file)
    dbm.init_db(c4)
    dbm.insert_document(c4, Document(id="doc_bob_public", url="https://ex.com/b2", title="Bob Public Doc", raw_text="Bob public content", source_type="web", content_hash="h_b2"), kb_id=t4.id)
    c4.close()

    mcp_app = build_mcp_app(settings, theme_mgr=tm)

    with TestClient(mcp_app, base_url="http://localhost:8765") as client:
        # A. Account 1 Principal (Admin owner)
        p_admin = Principal(account_id=1, server_role="admin", scope="owner", channel="bearer", credential_id="cred1")
        tok = current_principal.set(p_admin)
        try:
            # Can read own Theme 0
            r0 = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_admin_0", "kb": kb_number(settings, 0)}}})
            assert r0.status_code == 200
            data0 = json.loads(r0.json()["result"]["content"][0]["text"])
            assert data0["id"] == "doc_admin_0"

            # Cannot read Member's Theme 2 (returns kb_not_found)
            r_cross = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_bob_default", "kb": kb_number(settings, t2.id)}}})
            assert r_cross.status_code == 200
            data_cross = json.loads(r_cross.json()["result"]["content"][0]["text"])
            assert data_cross == {"error": "kb_not_found"}
        finally:
            current_principal.reset(tok)

        # B. Account 2 Principal (Member readonly)
        p_member = Principal(account_id=2, server_role="member", scope="readonly", channel="bearer", credential_id="cred2")
        tok = current_principal.set(p_member)
        try:
            # Default theme (theme=None) resolves to Bob's default theme (Theme 2)
            r_def = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_bob_default", "kb": kb_number(settings, t2.id)}}})
            assert r_def.status_code == 200
            data_def = json.loads(r_def.json()["result"]["content"][0]["text"])
            assert data_def["id"] == "doc_bob_default"

            # Cannot read Admin's Theme 0 (returns kb_not_found)
            r_admin_0 = client.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_admin_0", "kb": kb_number(settings, 0)}}})
            assert r_admin_0.status_code == 200
            assert json.loads(r_admin_0.json()["result"]["content"][0]["text"]) == {"error": "kb_not_found"}

            # No search in other knowledge bases (CT23): the document of the admin is not in the knowledge base of Bob
            r_leak = client.post("/mcp", json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_admin_1", "kb": kb_number(settings, t2.id)}}})
            assert r_leak.status_code == 200
            assert json.loads(r_leak.json()["result"]["content"][0]["text"]) == {"error": "not_found"}
        finally:
            current_principal.reset(tok)

        # C. Write-scope Principal (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.6: it reads as its account)
        p_collab = Principal(account_id=2, server_role="member", scope="write", channel="bearer", credential_id="cred3")
        tok = current_principal.set(p_collab)
        try:
            # Theme 2 is the private personal knowledge base of the account -> allowed
            r_t2 = client.post("/mcp", json={"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_bob_default", "kb": kb_number(settings, t2.id)}}})
            assert r_t2.status_code == 200
            assert json.loads(r_t2.json()["result"]["content"][0]["text"])["id"] == "doc_bob_default"

            # Theme 3 is a shared knowledge base -> allowed
            r_t3 = client.post("/mcp", json={"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_bob_collab", "kb": kb_number(settings, t3.id)}}})
            assert r_t3.status_code == 200
            data_t3 = json.loads(r_t3.json()["result"]["content"][0]["text"])
            assert data_t3["id"] == "doc_bob_collab"

            # Theme 4 is public -> allowed!
            r_t4 = client.post("/mcp", json={"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_bob_public", "kb": kb_number(settings, t4.id)}}})
            assert r_t4.status_code == 200
            data_t4 = json.loads(r_t4.json()["result"]["content"][0]["text"])
            assert data_t4["id"] == "doc_bob_public"
        finally:
            current_principal.reset(tok)


def test_mcp_tools_readonly_connection_and_allowed_hosts_port(tmp_path: Path) -> None:
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    settings = Settings(
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_FQDN="bible.example.com:8766",
        CLAIRE_INJECT_PORT=8766,
    )

    # 1. Test allowed_hosts preservation in TransportSecuritySettings
    mcp_app = build_mcp_app(settings)

    # Allowed hosts should contain port-preserved host "bible.example.com:8766"
    with TestClient(mcp_app, base_url="http://bible.example.com:8766") as client:
        resp = client.post(
            "/mcp",
            headers={"Host": "bible.example.com:8766"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert resp.status_code == 200
        assert "tools" in resp.json()["result"]

    # 2. Verify readonly connection: MCP connection cannot perform writes
    # Connect existing with readonly=True
    ro_conn = dbm.connect_existing(db_file, readonly=True)
    try:
        # PRAGMA query_only must be 1
        query_only = ro_conn.execute("PRAGMA query_only").fetchone()[0]
        assert query_only == 1

        # Attempting write operation raises OperationalError
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            ro_conn.execute("INSERT INTO knowledge_bases (id, seq, label, account_id) VALUES (999, 999, 'Write Test', 1)")
    finally:
        ro_conn.close()


# --- 4. End-to-End (E2E) Multi-Account OAuth to MCP Test -----------------------


def test_e2e_multi_account_oauth_to_mcp_flow(tmp_path: Path) -> None:
    """Full E2E test: Account creation -> OAuth authorization -> Token issuance -> Isolated MCP tool execution."""
    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)

    # Complete admin setup and create member
    accounts_store.AccountStore(conn).complete_setup(1, username="adminalice", display_name="Alice Admin")
    _add_member_account(conn, account_id=2, username="membercharlie", status="active")

    # Seed Admin theme and document
    dbm.insert_document(
        conn,
        Document(id="doc_top_secret_admin", url="https://admin.internal/doc", title="Admin Classified", raw_text="Secret Admin Document", source_type="web", content_hash="hash_adm"),
        kb_id=0,
    )
    conn.close()

    settings = Settings(
        CLAIRE_DB_PATH=str(db_file),
        CLAIRE_FQDN="127.0.0.1:8765",
    )
    tm = KnowledgeBaseManager(settings)

    # Member's private default theme
    t_charlie = _create_test_theme(tm, settings, "Charlie Knowledge", account_id=2, is_personal=True, is_public=False)
    t_charlie_settings = tm.get_settings_for_kb(t_charlie.id, settings)
    c_charlie = dbm.connect(t_charlie_settings.db_file)
    dbm.init_db(c_charlie)
    dbm.insert_document(
        c_charlie,
        Document(id="doc_charlie_notes", url="https://charlie.org/notes", title="Charlie Research Notes", raw_text="Charlie Quantum Computing Notes", source_type="notes", content_hash="hash_cha"),
        kb_id=t_charlie.id,
    )
    c_charlie.close()

    config = WebRuntimeConfig(
        environment="development",
        public_origin="http://127.0.0.1:8765",
        expected_authority="127.0.0.1:8765",
        cors_allowed_origins=frozenset(),
        secure_cookie=False,
        db_file=db_file,
        data_dir=tmp_path,
        trusted_proxies=(),
    )

    mcp_subapp = build_mcp_app(settings, theme_mgr=tm)

    async def mcp_handler(request: Request) -> Response:
        # Simulate AuthenticationMiddleware placing Principal from oauth token in request.state
        auth_header = request.headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
            c = dbm.connect_existing(db_file, readonly=True)
            try:
                binding = accounts_store.validate_oauth_binding(c, token)
                if binding is not None:
                    request.state.claire_principal = Principal(
                        account_id=binding.account_id,
                        server_role="member" if binding.account_id > 1 else "admin",
                        scope=binding.scope,  # type: ignore
                        channel="bearer",
                        credential_id=binding.credential_id,
                    )
            finally:
                c.close()

        res_meta: dict = {}
        chunks: list[bytes] = []

        async def send(message: dict) -> None:
            if message["type"] == "http.response.start":
                res_meta["status"] = message["status"]
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        await mcp_subapp(request.scope, request.receive, send)
        return Response(content=b"".join(chunks), status_code=res_meta.get("status", 200))

    routes = [
        Route("/mcp", mcp_handler, methods=["GET", "POST"]),
    ]
    app = Starlette(routes=routes)
    app.state.runtime_config = config
    app.state.settings = settings
    app = CORSPolicyMiddleware(app, config)

    access_token = issue_oauth_token(db_file, account_id=2, scope="readonly", client_id="claude-desktop-integration", client_name="Claude Desktop Integration")

    with TestClient(mcp_subapp), TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # Access MCP tool with the member's OAuth token
        # A. Query Charlie's document (theme=None resolves to Charlie's default theme) -> Found!
        mcp_res = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"jsonrpc": "2.0", "id": 100, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_charlie_notes", "kb": kb_number(settings, t_charlie.id)}}},
        )
        assert mcp_res.status_code == 200
        doc_data = json.loads(mcp_res.json()["result"]["content"][0]["text"])
        assert doc_data["id"] == "doc_charlie_notes"
        assert doc_data["title"] == "Charlie Research Notes"

        # B. Attempt to access Admin's classified document (doc_top_secret_admin) -> Blocked!
        mcp_admin_res = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"jsonrpc": "2.0", "id": 101, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_top_secret_admin", "kb": kb_number(settings, t_charlie.id)}}},
        )
        assert mcp_admin_res.status_code == 200
        admin_doc_data = json.loads(mcp_admin_res.json()["result"]["content"][0]["text"])
        assert admin_doc_data == {"error": "not_found"}

        # C. Attempt to explicitly query Admin's Theme 0 -> KB Not Found!
        mcp_theme0_res = client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"jsonrpc": "2.0", "id": 102, "method": "tools/call", "params": {"name": "doc_get", "arguments": {"document_id": "doc_top_secret_admin", "kb": kb_number(settings, 0)}}},
        )
        assert mcp_theme0_res.status_code == 200
        theme0_data = json.loads(mcp_theme0_res.json()["result"]["content"][0]["text"])
        assert theme0_data == {"error": "kb_not_found"}
