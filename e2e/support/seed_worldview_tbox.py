"""Synthetic database seeder and opaque-box fixture helper for Phase 1 & Phase 2 E2E suites."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import time
from compression import zstd
from pathlib import Path

import claire_bible.bootstrap

claire_bible.bootstrap.configure()

from claire.core import ids
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager

ADMIN_PASS = "E2E-Worldview-Admin-Pass-2026!"
MOD_PASS = "E2E-Worldview-Mod-Pass-2026!"

ADMIN_COOKIE_TOKEN = "e2e-wt-admin-token-0123456789abcd"
STALE_ADMIN_COOKIE_TOKEN = "e2e-wt-stale-admin-0123456789abcd"
MOD_COOKIE_TOKEN = "e2e-wt-mod-token-0123456789abcdef"
MEMBER_COOKIE_TOKEN = "e2e-wt-member-token-0123456789abc"

ADMIN_OAUTH_WRITE = "e2e_wt_oauth_admin_write_0123456789"
ADMIN_OAUTH_READ = "e2e_wt_oauth_admin_read_0123456789"
MOD_OAUTH_WRITE = "e2e_wt_oauth_mod_write_0123456789"
MOD_OAUTH_READ = "e2e_wt_oauth_mod_read_0123456789"
MEMBER_OAUTH_WRITE = "e2e_wt_oauth_member_write_0123456789"
MEMBER_OAUTH_READ = "e2e_wt_oauth_member_read_0123456789"


def _settings_from_env() -> Settings:
    return Settings(_env_file=None)


def _insert_session(conn: sqlite3.Connection, *, nonce: str, token: str, account_id: int, authenticated_at: float) -> None:
    # The server keeps only the digest of a session token (claire.db v89) and refuses a session older than SESSION_ABSOLUTE_MAX_AGE.
    conn.execute("INSERT OR REPLACE INTO auth_sessions(nonce, session_token, approved, created_at, expires_at, scope, authenticated_at, account_id) VALUES (?, ?, 1, ?, ?, 'owner', ?, ?)", (dbm.hash_session_token(nonce), dbm.hash_session_token(token), time.time(), 2500000000.0, authenticated_at, int(account_id)))


def _insert_oauth_token(conn: sqlite3.Connection, *, account_id: int, scope: str, client_id: str, client_name: str, raw_token: str, resource: str) -> None:
    now = time.time()
    conn.execute("INSERT OR IGNORE INTO oauth_clients (client_id, client_name, redirect_uris, created_at) VALUES (?, ?, ?, ?)", (client_id, client_name, json.dumps(["http://127.0.0.1:9999/cb"]), now))
    refresh_raw = f"refresh_{raw_token}"
    conn.execute("INSERT OR REPLACE INTO oauth_tokens (token, refresh_token, client_id, client_name, scope, granted_scope, resource, token_family_id, account_id, created_at, expires_at, refresh_expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (dbm.hash_oauth_secret(raw_token), dbm.hash_oauth_secret(refresh_raw), client_id, client_name, scope, scope, resource, f"fam_{raw_token[:16]}", int(account_id), now, now + 86400.0, now + 172800.0))


def _ensure_account(conn: sqlite3.Connection, *, account_id: int, username: str, role: str, display_name: str) -> int:
    row = conn.execute("SELECT id, public_id FROM accounts WHERE id = ?", (int(account_id),)).fetchone()
    if row is not None:
        return int(row["public_id"])
    now = time.time()
    public_id = (1 << 57) + int(account_id)
    conn.execute("INSERT INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, 1, ?, ?, ?)", (int(account_id), public_id, username, role, display_name, now, now, now))
    return public_id


def _require_kb_number(kb: KnowledgeBaseInfo) -> str:
    if kb.number is None:
        raise RuntimeError(f"KB {kb.id} is missing external number")
    return ids.format_public_id(kb.number)


def cmd_seed_default(origin: str) -> None:
    s = _settings_from_env()
    db_path = Path(s.db_file)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        accounts_store.AccountStore(conn).complete_setup(accounts_store.ADMIN_ACCOUNT_ID, username="e2eadmin", display_name="E2E Admin")
        conn.execute("UPDATE accounts SET profile_public = 1 WHERE id = ?", (accounts_store.ADMIN_ACCOUNT_ID,))
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=accounts_store.ADMIN_ACCOUNT_ID)
        accounts_store.AccountStore(conn).set_setting("kb_auto_contribution", "on", updated_by=accounts_store.ADMIN_ACCOUNT_ID)
        admin_pub = int(conn.execute("SELECT public_id FROM accounts WHERE id = ?", (accounts_store.ADMIN_ACCOUNT_ID,)).fetchone()["public_id"])
        mod_pub = _ensure_account(conn, account_id=2, username="e2emod", role="member", display_name="E2E Moderator")
        member_pub = _ensure_account(conn, account_id=3, username="e2emember", role="member", display_name="E2E Member")
        now = time.time()
        _insert_session(conn, nonce="wt-admin-nonce", token=ADMIN_COOKIE_TOKEN, account_id=1, authenticated_at=now)
        _insert_session(conn, nonce="wt-stale-admin-nonce", token=STALE_ADMIN_COOKIE_TOKEN, account_id=1, authenticated_at=now - 3600.0)
        _insert_session(conn, nonce="wt-mod-nonce", token=MOD_COOKIE_TOKEN, account_id=2, authenticated_at=now)
        _insert_session(conn, nonce="wt-member-nonce", token=MEMBER_COOKIE_TOKEN, account_id=3, authenticated_at=now)
        mcp_resource = f"{origin.rstrip('/')}/mcp"
        _insert_oauth_token(conn, account_id=1, scope="write", client_id="https://e2e.example.com/oauth/admin-write.json", client_name="E2E Admin Write", raw_token=ADMIN_OAUTH_WRITE, resource=mcp_resource)
        _insert_oauth_token(conn, account_id=1, scope="readonly", client_id="https://e2e.example.com/oauth/admin-read.json", client_name="E2E Admin Read", raw_token=ADMIN_OAUTH_READ, resource=mcp_resource)
        _insert_oauth_token(conn, account_id=2, scope="write", client_id="https://e2e.example.com/oauth/mod-write.json", client_name="E2E Mod Write", raw_token=MOD_OAUTH_WRITE, resource=mcp_resource)
        _insert_oauth_token(conn, account_id=2, scope="readonly", client_id="https://e2e.example.com/oauth/mod-read.json", client_name="E2E Mod Read", raw_token=MOD_OAUTH_READ, resource=mcp_resource)
        _insert_oauth_token(conn, account_id=3, scope="write", client_id="https://e2e.example.com/oauth/member-write.json", client_name="E2E Member Write", raw_token=MEMBER_OAUTH_WRITE, resource=mcp_resource)
        _insert_oauth_token(conn, account_id=3, scope="readonly", client_id="https://e2e.example.com/oauth/member-read.json", client_name="E2E Member Read", raw_token=MEMBER_OAUTH_READ, resource=mcp_resource)
        conn.commit()
    finally:
        conn.close()

    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir))
    try:
        auth_db.set_password(auth_conn, 1, ADMIN_PASS, username="e2eadmin")
        auth_db.set_password(auth_conn, 2, MOD_PASS, username="e2emod")
    finally:
        auth_conn.close()

    mgr = KnowledgeBaseManager(s)
    admin_pkb = mgr.personal_kb_for(1)
    mod_pkb = mgr.define_kb("E2E Mod Personal", is_personal=True, is_public=True, account_id=2)
    member_pkb = mgr.define_kb("E2E Member Personal", is_personal=True, is_public=True, account_id=3)
    conn2 = dbm.connect_existing(db_path)
    try:
        conn2.execute("UPDATE knowledge_bases SET is_public = 1 WHERE id IN (?, ?, ?)", (admin_pkb.id, mod_pkb.id, member_pkb.id))
        conn2.commit()
    finally:
        conn2.close()

    manifest = {
        "accounts": {
            "admin": {"id": 1, "public_id": ids.format_public_id(admin_pub), "username": "e2eadmin", "password": ADMIN_PASS, "cookie_token": ADMIN_COOKIE_TOKEN, "stale_cookie_token": STALE_ADMIN_COOKIE_TOKEN, "oauth_write": ADMIN_OAUTH_WRITE, "oauth_readonly": ADMIN_OAUTH_READ, "personal_kb_number": _require_kb_number(admin_pkb)},
            "mod": {"id": 2, "public_id": ids.format_public_id(mod_pub), "username": "e2emod", "password": MOD_PASS, "cookie_token": MOD_COOKIE_TOKEN, "oauth_write": MOD_OAUTH_WRITE, "oauth_readonly": MOD_OAUTH_READ, "personal_kb_number": _require_kb_number(mod_pkb)},
            "member": {"id": 3, "public_id": ids.format_public_id(member_pub), "username": "e2emember", "cookie_token": MEMBER_COOKIE_TOKEN, "oauth_write": MEMBER_OAUTH_WRITE, "oauth_readonly": MEMBER_OAUTH_READ, "personal_kb_number": _require_kb_number(member_pkb)},
        }
    }
    print(json.dumps(manifest))


def cmd_stale_sessions() -> None:
    s = _settings_from_env()
    conn = dbm.connect_existing(s.db_file)
    try:
        conn.execute("UPDATE auth_sessions SET authenticated_at = ? WHERE approved = 1", (time.time() - 3600.0,))
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"ok": True}))


def cmd_fresh_sessions() -> None:
    s = _settings_from_env()
    conn = dbm.connect_existing(s.db_file)
    try:
        conn.execute("UPDATE auth_sessions SET authenticated_at = ? WHERE approved = 1 AND session_token != ?", (time.time(), dbm.hash_session_token(STALE_ADMIN_COOKIE_TOKEN)))
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"ok": True}))


def cmd_build_v65_fixture(origin: str, with_orphan: bool) -> None:
    s = _settings_from_env()
    db_path = Path(s.db_file)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        accounts_store.AccountStore(conn).complete_setup(accounts_store.ADMIN_ACCOUNT_ID, username="e2eadmin", display_name="E2E Admin")
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=accounts_store.ADMIN_ACCOUNT_ID)
        mcp_resource = f"{origin.rstrip('/')}/mcp"
        _insert_session(conn, nonce="wt-v65-admin-nonce", token=ADMIN_COOKIE_TOKEN, account_id=1, authenticated_at=time.time())
        _insert_oauth_token(conn, account_id=1, scope="write", client_id="https://e2e.example.com/oauth/v65-write.json", client_name="V65 Test Client", raw_token=ADMIN_OAUTH_WRITE, resource=mcp_resource)
        conn.commit()
    finally:
        conn.close()

    mgr = KnowledgeBaseManager(s)
    shared_kb = mgr.define_kb("V65 Legacy Shared", knowledge_type="real", account_id=1)

    raw_conn = sqlite3.connect(str(db_path))
    try:
        raw_conn.row_factory = sqlite3.Row
        raw_conn.execute("PRAGMA foreign_keys = OFF;")
        now = 1700000000.0
        raw_conn.execute("INSERT INTO documents (id, kb_id, url, title, raw_text, fetched_at, extraction_status) VALUES (?, ?, ?, ?, ?, ?, 'extracted')", ("doc-v65-1", shared_kb.id, "https://example.com/v65/doc1", "V65 Legacy Doc", "Alice created ToolAlpha in 2024.", now))
        raw_conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, 'Tool', 'ToolAlpha', 'toolalpha', '[]', '{}', ?, ?, 0, ?, ?)", ("ent-v65-tool", shared_kb.id, json.dumps(["ToolAlpha runs deterministically.", "ToolAlpha supports plugins."]), json.dumps(["doc-v65-1"]), now, now))
        raw_conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, 'Person', 'Alice', 'alice', '[]', '{}', ?, ?, 0, ?, ?)", ("ent-v65-alice", shared_kb.id, json.dumps(["Alice maintains ToolAlpha."]), json.dumps(["doc-v65-1"]), now, now))
        raw_conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'authored_by', 'ent-v65-tool', 'ent-v65-alice', 0.95, ?, ?, 0, ?)", ("rel-v65-1", shared_kb.id, json.dumps({"fact": "Alice authored ToolAlpha", "valid_at": "2024-01-01"}), json.dumps(["doc-v65-1"]), now))
        if with_orphan:
            raw_conn.execute("INSERT INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'uses', 'ent-v65-tool', 'ent-deleted-missing-999', 0.8, '{}', '[]', 0, ?)", ("rel-v65-orphan", shared_kb.id, now))
        # Downgrade schema artifacts back to v65 so serve-api executes _migrate_v66_tbox_propositions on boot.
        raw_conn.execute("DROP TRIGGER IF EXISTS proposition_evidence_before_delete_document")
        raw_conn.execute("DROP TRIGGER IF EXISTS proposition_evidence_before_delete_extraction")
        raw_conn.execute("DROP TABLE IF EXISTS proposition_evidence")
        raw_conn.execute("DROP TABLE IF EXISTS propositions")
        rel_cols = {str(r[1]) for r in raw_conn.execute("PRAGMA table_info(relations)").fetchall()}
        if rel_cols & {"origin", "rule_id", "valid_from", "valid_to", "recorded_at", "superseded_at"}:
            raw_conn.execute("CREATE TABLE relations_v65 (id TEXT PRIMARY KEY, kb_id INTEGER NOT NULL DEFAULT 0, type TEXT NOT NULL, source_id TEXT NOT NULL, target_id TEXT NOT NULL, confidence REAL NOT NULL DEFAULT 1.0, props TEXT NOT NULL DEFAULT '{}', sources TEXT NOT NULL DEFAULT '[]', provisional INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL DEFAULT 0, UNIQUE(kb_id, type, source_id, target_id))")
            raw_conn.execute("INSERT INTO relations_v65 (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) SELECT id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at FROM relations")
            raw_conn.execute("DROP TABLE relations")
            raw_conn.execute("ALTER TABLE relations_v65 RENAME TO relations")
        raw_conn.execute("UPDATE meta SET value = '65' WHERE key = 'schema_version'")
        raw_conn.commit()
    finally:
        raw_conn.close()
    print(json.dumps({"kb_number": _require_kb_number(shared_kb), "kb_id": shared_kb.id, "entity_tool_id": "ent-v65-tool", "entity_alice_id": "ent-v65-alice", "oauth_write": ADMIN_OAUTH_WRITE, "cookie_token": ADMIN_COOKIE_TOKEN}))


def _resolve_kb_id(conn: sqlite3.Connection, kb_ref: str) -> int:
    if kb_ref == "personal" or kb_ref.startswith("personal:"):
        target = kb_ref.split(":", 1)[1].strip() if ":" in kb_ref else "admin"
        account_map = {"admin": 1, "mod": 2, "member": 3}
        account_id = account_map.get(target)
        if account_id is None:
            acc = conn.execute("SELECT id FROM accounts WHERE username = ? LIMIT 1", (target,)).fetchone()
            account_id = int(acc["id"]) if acc is not None else 1
        kb_row = conn.execute("SELECT id FROM knowledge_bases WHERE is_personal = 1 AND account_id = ? LIMIT 1", (account_id,)).fetchone()
        if kb_row is None:
            kb_row = conn.execute("SELECT id FROM knowledge_bases WHERE is_personal = 1 ORDER BY id LIMIT 1").fetchone()
        if kb_row is None:
            raise SystemExit(f"Personal KB not found for {kb_ref}")
        return int(kb_row["id"])
    kb_num = ids.parse_public_id(kb_ref)
    kb_row = conn.execute("SELECT id FROM knowledge_bases WHERE number = ?", (kb_num,)).fetchone()
    if kb_row is None:
        raise SystemExit(f"KB {kb_ref} not found")
    return int(kb_row["id"])


def cmd_inspect_bundle(bundle_path_str: str) -> None:
    bundle_path = Path(bundle_path_str)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        with bundle_path.open("rb") as f_in:
            with zstd.ZstdFile(f_in, "rb") as zstd_reader:
                with tarfile.open(fileobj=zstd_reader, mode="r|") as tf:
                    tf.extractall(tmp_dir, filter="data")
        manifest_candidates = sorted(tmp_dir.rglob("manifest.json"))
        db_candidates = sorted(tmp_dir.rglob("graph_export.db"))
        if not manifest_candidates or not db_candidates:
            raise FileNotFoundError(f"Missing manifest.json or graph_export.db in {bundle_path}")
        manifest = json.loads(manifest_candidates[0].read_text(encoding="utf-8"))
        export_db = db_candidates[0]
        conn = sqlite3.connect(str(export_db))
        try:
            conn.row_factory = sqlite3.Row
            tables = sorted(str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall())
            kb_metadata = [dict(r) for r in conn.execute("SELECT * FROM kb_metadata").fetchall()] if "kb_metadata" in tables else []
            entities_count = int(conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]) if "entities" in tables else 0
            relations_count = int(conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0]) if "relations" in tables else 0
            all_text = json.dumps(manifest)
            has_secret_tables = bool(set(tables) & {"auth_sessions", "oauth_tokens", "account_passwords", "provider_keys"})
        finally:
            conn.close()
    print(json.dumps({"manifest": manifest, "tables": tables, "kb_metadata": kb_metadata, "entities_count": entities_count, "relations_count": relations_count, "has_secret_tables": has_secret_tables, "has_master_key_marker": "master.key" in all_text}))


def cmd_inspect_audit(kb_number_str: str) -> None:
    s = _settings_from_env()
    conn = sqlite3.connect(f"file:{Path(s.db_file)}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        kb_id = _resolve_kb_id(conn, kb_number_str)
        overrides = [dict(r) for r in conn.execute("SELECT * FROM kb_worldview_overrides WHERE kb_id = ? ORDER BY id", (kb_id,)).fetchall()] if "kb_worldview_overrides" in tables else []
        mod_logs = [dict(r) for r in conn.execute("SELECT * FROM kb_moderation_log WHERE kb_id = ? ORDER BY id", (kb_id,)).fetchall()] if "kb_moderation_log" in tables else []
        propositions = [dict(r) for r in conn.execute("SELECT * FROM propositions WHERE kb_id = ? ORDER BY id", (kb_id,)).fetchall()] if "propositions" in tables else []
        evidence = [dict(r) for r in conn.execute("SELECT * FROM proposition_evidence WHERE kb_id = ? ORDER BY id", (kb_id,)).fetchall()] if "proposition_evidence" in tables else []
        entities = []
        for r in conn.execute("SELECT id, name, type, aliases, props, observations, provisional, worldview FROM entities WHERE kb_id = ? ORDER BY id", (kb_id,)).fetchall():
            d = dict(r)
            d["props"] = json.loads(d["props"] or "{}")
            d["aliases"] = json.loads(d["aliases"] or "[]")
            d["observations"] = json.loads(d["observations"] or "[]")
            entities.append(d)
        relations = [dict(r) for r in conn.execute("SELECT * FROM relations WHERE kb_id = ? ORDER BY id", (kb_id,)).fetchall()]
        proposals = [dict(r) for r in conn.execute("SELECT kind, proposed, context, document_id FROM proposals WHERE kb_id = ? ORDER BY id", (kb_id,)).fetchall()] if "proposals" in tables else []
        remote_kbs = [dict(r) for r in conn.execute("SELECT * FROM kf_remote_knowledge_bases ORDER BY id").fetchall()] if "kf_remote_knowledge_bases" in tables else []
        theme_links = [dict(r) for r in conn.execute("SELECT * FROM theme_knowledge_bases ORDER BY theme_id").fetchall()] if "theme_knowledge_bases" in tables else []
        journal_rows = [dict(r) for r in conn.execute("SELECT id, activity_iri, activity_type, kind, status, error_code FROM kf_inbox_journal ORDER BY id").fetchall()] if "kf_inbox_journal" in tables else []
    finally:
        conn.close()

    auth_rows = []
    auth_file = auth_db.auth_db_path(s.data_dir)
    if auth_file.exists():
        aconn = sqlite3.connect(f"file:{auth_file}?mode=ro", uri=True)
        aconn.row_factory = sqlite3.Row
        try:
            for r in aconn.execute("SELECT id, at, actor_account_id, action, target_account_id, detail_json FROM admin_audit ORDER BY id").fetchall():
                d = dict(r)
                d["detail"] = json.loads(d["detail_json"] or "{}")
                d["created_at"] = d["at"]
                auth_rows.append(d)
        finally:
            aconn.close()

    print(json.dumps({"kb_id": kb_id, "kb_worldview_overrides": overrides, "kb_moderation_log": mod_logs, "admin_audit": auth_rows, "propositions": propositions, "proposition_evidence": evidence, "entities": entities, "relations": relations, "proposals": proposals, "remote_kbs": remote_kbs, "theme_links": theme_links, "journal_rows": journal_rows}))


def cmd_seed_legacy_contradiction(kb_number_str: str, mode: str) -> None:
    s = _settings_from_env()
    conn = dbm.connect_existing(s.db_file)
    try:
        kb_id = _resolve_kb_id(conn, kb_number_str)
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        now = time.time()
        doc_id = f"doc-legacy-contra-{kb_id}"
        sources_json = json.dumps([doc_id])
        conn.execute("INSERT OR IGNORE INTO documents (id, kb_id, url, title, raw_text, fetched_at, extraction_status) VALUES (?, ?, ?, 'Legacy Contra', 'ToolM and ToolN relation check', ?, 'extracted')", (doc_id, kb_id, f"https://example.com/legacy-contra/{kb_id}", now))
        entity_ids: dict[str, str] = {}
        relation_ids: list[str] = []
        proposition_ids: list[str] = []
        if mode == "disjoint_relations":
            ent_m = f"ent-contra-m-{kb_id}"
            ent_n = f"ent-contra-n-{kb_id}"
            rel_1 = f"rel-contra-1-{kb_id}"
            rel_2 = f"rel-contra-2-{kb_id}"
            conn.execute("INSERT OR IGNORE INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, 'Tool', 'ToolM', 'toolm', '[]', '{}', '[]', ?, 0, ?, ?)", (ent_m, kb_id, sources_json, now, now))
            conn.execute("INSERT OR IGNORE INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, 'Tool', 'ToolN', 'tooln', '[]', '{}', '[]', ?, 0, ?, ?)", (ent_n, kb_id, sources_json, now, now))
            conn.execute("INSERT OR IGNORE INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'part_of', ?, ?, 0.9, '{}', ?, 0, ?)", (rel_1, kb_id, ent_m, ent_n, sources_json, now))
            conn.execute("INSERT OR IGNORE INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'competes_with', ?, ?, 0.9, '{}', ?, 0, ?)", (rel_2, kb_id, ent_m, ent_n, sources_json, now))
            entity_ids = {"m": ent_m, "n": ent_n}
            relation_ids = [rel_1, rel_2]
        elif mode in ("asymmetric_reciprocal", "exclusive_temporal"):
            ent_recip_a = f"ent-recip-a-{kb_id}"
            ent_recip_b = f"ent-recip-b-{kb_id}"
            rel_recip_1 = f"rel-recip-1-{kb_id}"
            rel_recip_2 = f"rel-recip-2-{kb_id}"
            ent_ctrl_tool = f"ent-ctrl-tool-{kb_id}"
            ent_ctrl_p1 = f"ent-ctrl-p1-{kb_id}"
            ent_ctrl_p2 = f"ent-ctrl-p2-{kb_id}"
            rel_ctrl_1 = f"rel-ctrl-1-{kb_id}"
            rel_ctrl_2 = f"rel-ctrl-2-{kb_id}"
            conn.execute("INSERT OR IGNORE INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, 'Tool', 'ToolRecipA', 'toolrecipa', '[]', '{}', '[]', ?, 0, ?, ?)", (ent_recip_a, kb_id, sources_json, now, now))
            conn.execute("INSERT OR IGNORE INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, 'Tool', 'ToolRecipB', 'toolrecipb', '[]', '{}', '[]', ?, 0, ?, ?)", (ent_recip_b, kb_id, sources_json, now, now))
            conn.execute("INSERT OR IGNORE INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'part_of', ?, ?, 0.9, '{}', ?, 0, ?)", (rel_recip_1, kb_id, ent_recip_a, ent_recip_b, sources_json, now))
            conn.execute("INSERT OR IGNORE INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'part_of', ?, ?, 0.9, '{}', ?, 0, ?)", (rel_recip_2, kb_id, ent_recip_b, ent_recip_a, sources_json, now))
            conn.execute("INSERT OR IGNORE INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, 'Tool', 'ToolCtrl', 'toolctrl', '[]', '{}', '[]', ?, 0, ?, ?)", (ent_ctrl_tool, kb_id, sources_json, now, now))
            conn.execute("INSERT OR IGNORE INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, 'Person', 'AuthorAlpha', 'authoralpha', '[]', '{}', '[]', ?, 0, ?, ?)", (ent_ctrl_p1, kb_id, sources_json, now, now))
            conn.execute("INSERT OR IGNORE INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, 'Person', 'AuthorBeta', 'authorbeta', '[]', '{}', '[]', ?, 0, ?, ?)", (ent_ctrl_p2, kb_id, sources_json, now, now))
            conn.execute("INSERT OR IGNORE INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'authored_by', ?, ?, 0.9, '{}', ?, 0, ?)", (rel_ctrl_1, kb_id, ent_ctrl_tool, ent_ctrl_p1, sources_json, now))
            conn.execute("INSERT OR IGNORE INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'authored_by', ?, ?, 0.9, '{}', ?, 0, ?)", (rel_ctrl_2, kb_id, ent_ctrl_tool, ent_ctrl_p2, sources_json, now))
            entity_ids = {"recip_a": ent_recip_a, "recip_b": ent_recip_b, "ctrl_tool": ent_ctrl_tool, "ctrl_p1": ent_ctrl_p1, "ctrl_p2": ent_ctrl_p2}
            relation_ids = [rel_recip_1, rel_recip_2, rel_ctrl_1, rel_ctrl_2]
            if "propositions" in tables:
                prop_recip_1 = f"prop-recip-1-{kb_id}"
                prop_recip_2 = f"prop-recip-2-{kb_id}"
                prop_ctrl_1 = f"prop-ctrl-1-{kb_id}"
                prop_ctrl_2 = f"prop-ctrl-2-{kb_id}"
                conn.execute("INSERT OR IGNORE INTO propositions (id, kb_id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, recorded_at) VALUES (?, ?, ?, 'part_of', ?, 'Reciprocal part_of forward', 'asserted', NULL, 0, 0.9, NULL, NULL, ?)", (prop_recip_1, kb_id, ent_recip_a, ent_recip_b, now))
                conn.execute("INSERT OR IGNORE INTO propositions (id, kb_id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, recorded_at) VALUES (?, ?, ?, 'part_of', ?, 'Reciprocal part_of reverse', 'asserted', NULL, 0, 0.9, NULL, NULL, ?)", (prop_recip_2, kb_id, ent_recip_b, ent_recip_a, now))
                conn.execute("INSERT OR IGNORE INTO propositions (id, kb_id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, recorded_at) VALUES (?, ?, ?, 'authored_by', ?, 'Valid non-overlapping span 1', 'asserted', NULL, 0, 0.9, '2022-01-01T00:00:00Z', '2023-01-01T00:00:00Z', ?)", (prop_ctrl_1, kb_id, ent_ctrl_tool, ent_ctrl_p1, now))
                conn.execute("INSERT OR IGNORE INTO propositions (id, kb_id, subject_entity_id, predicate, object_entity_id, literal_text, origin, rule_id, provisional, confidence, valid_from, valid_to, recorded_at) VALUES (?, ?, ?, 'authored_by', ?, 'Valid non-overlapping span 2', 'asserted', NULL, 0, 0.9, '2023-01-01T00:00:00Z', '2024-01-01T00:00:00Z', ?)", (prop_ctrl_2, kb_id, ent_ctrl_tool, ent_ctrl_p2, now))
                proposition_ids = [prop_recip_1, prop_recip_2, prop_ctrl_1, prop_ctrl_2]
        elif mode == "transitive_chain":
            ent_x = f"ent-tr-x-{kb_id}"
            ent_y = f"ent-tr-y-{kb_id}"
            ent_z = f"ent-tr-z-{kb_id}"
            rel_1 = f"rel-tr-1-{kb_id}"
            rel_2 = f"rel-tr-2-{kb_id}"
            for eid, etype, ename in ((ent_x, "Repo", "RepoX"), (ent_y, "Framework", "FrameworkY"), (ent_z, "Tool", "ToolZ")):
                conn.execute("INSERT OR IGNORE INTO entities (id, kb_id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at) VALUES (?, ?, ?, ?, ?, '[]', '{}', '[]', ?, 0, ?, ?)", (eid, kb_id, etype, ename, ename.lower(), sources_json, now, now))
            conn.execute("INSERT OR IGNORE INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'part_of', ?, ?, 0.8, '{}', ?, 0, ?)", (rel_1, kb_id, ent_x, ent_y, sources_json, now))
            conn.execute("INSERT OR IGNORE INTO relations (id, kb_id, type, source_id, target_id, confidence, props, sources, provisional, created_at) VALUES (?, ?, 'part_of', ?, ?, 0.9, '{}', ?, 0, ?)", (rel_2, kb_id, ent_y, ent_z, sources_json, now))
            entity_ids = {"x": ent_x, "y": ent_y, "z": ent_z}
            relation_ids = [rel_1, rel_2]
        else:
            raise SystemExit(f"Unknown contradiction seed mode: {mode}")
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"ok": True, "kb_id": kb_id, "document_id": doc_id, "entity_ids": entity_ids, "relation_ids": relation_ids, "proposition_ids": proposition_ids}))


def cmd_seed_remote_peer(domain: str, kb_iri: str, kb_type: str, grant_actor: str | None, local_kb_number: str | None) -> None:
    s = _settings_from_env()
    conn = dbm.connect_existing(s.db_file)
    grant_iri: str | None = None
    try:
        now = time.time()
        conn.execute("INSERT OR IGNORE INTO federation_known_servers (domain, source, added_by, created_at, verified_at, last_contact_at, server_actor_iri, software_name, software_version) VALUES (?, 'admin', 1, ?, ?, ?, ?, 'claire', '0.9.9')", (domain, now, now, now, f"https://{domain}/ap/actors/server"))
        payload_obj = {
            "id": kb_iri,
            "type": ["Group", "claire:KnowledgeBase"],
            "name": f"Remote {kb_type} KB",
            "summary": "Synthetic remote KB",
            "url": f"{kb_iri}/",
            "inbox": f"{kb_iri}/inbox",
            "outbox": f"{kb_iri}/outbox",
            "followers": f"{kb_iri}/followers",
            "claire:documents": f"{kb_iri}/documents",
            "claire:knowledgeType": kb_type,
            "claire:documentCount": 1,
            "claire:entityCount": 1,
            "claire:relationCount": 0,
            "claire:acceptsAutomatic": True,
            "updated": "2026-12-01T00:00:00Z",
        }
        conn.execute("INSERT OR REPLACE INTO kf_remote_knowledge_bases (iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, signature, payload, first_seen_at, seen_at, changed_at, firewall_blocked) VALUES (?, ?, ?, ?, 'Synthetic remote KB', ?, 1, 1, 0, NULL, ?, ?, ?, ?, 0)", (kb_iri, domain, f"{kb_iri}/", f"Remote {kb_type} KB", kb_type, json.dumps(payload_obj), now - 100.0, now - 100.0, now - 100.0))
        remote_id = int(conn.execute("SELECT id FROM kf_remote_knowledge_bases WHERE iri = ?", (kb_iri,)).fetchone()[0])
        public_origin = os.environ.get("CLAIRE_PUBLIC_URL", "http://127.0.0.1:8765").rstrip("/")
        conn.execute("INSERT OR IGNORE INTO kf_follows (kb_iri, domain, follow_iri, state, created_at, accepted_at) VALUES (?, ?, ?, 'accepted', ?, ?)", (kb_iri, domain, f"{public_origin}/ap/actors/server#follows/{remote_id}", now - 100.0, now - 90.0))
        if grant_actor and local_kb_number:
            kb_num = ids.parse_public_id(local_kb_number)
            grant_iri = f"{public_origin}/ap/kb/{local_kb_number}#grants/{remote_id}"
            conn.execute("INSERT OR IGNORE INTO kf_grants (grant_iri, kb_number, actor_iri, domain, granted_by_account_id, published_at, end_time) VALUES (?, ?, ?, ?, 1, ?, ?)", (grant_iri, kb_num, grant_actor, domain, now - 60.0, now + 86400.0))
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"ok": True, "remote_id": remote_id, "grant_iri": grant_iri}))


def cmd_upsert_entity_and_restage(kb_number_str: str, entity_id: str, new_alias: str, document_id: str, raw_text: str) -> None:
    from claire.ontology.base import Document, Entity

    s = _settings_from_env()
    conn = dbm.connect_existing(s.db_file)
    try:
        kb_id = _resolve_kb_id(conn, kb_number_str)
        existing = dbm.get_entity(conn, entity_id, kb_id=kb_id)
        if existing is None:
            raise SystemExit(f"Entity {entity_id} not found")
        aliases = list(dict.fromkeys([*existing.aliases, new_alias]))
        dbm.upsert_entity(conn, Entity(id=existing.id, name=existing.name, type=existing.type, aliases=aliases, props=existing.props, observations=existing.observations, sources=existing.sources, provisional=existing.provisional, created_at=existing.created_at), kb_id=kb_id)
        dbm.insert_document(conn, Document(id=document_id, url=f"https://example.com/docs/{document_id}", title="Updated Doc Title", raw_text=raw_text, fetched_at=time.time(), content_hash=hashlib.sha256(raw_text.encode("utf-8")).hexdigest()), kb_id=kb_id)
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"ok": True}))


def cmd_unjudge_document(doc_id: str) -> None:
    """Make the units of one document not judged, as migration v85 leaves a document of an older server (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 15): the stored extractions of the document lose the worldview of each entity and relation (the fictional observations join the observations, as in an extraction before `extract-v15`), and the graph rows that the document states get a NULL worldview."""
    s = _settings_from_env()
    conn = dbm.connect_existing(s.db_file)
    try:
        marker = f'%"{doc_id}"%'
        for ext_id, raw in conn.execute("SELECT id, raw_response FROM extractions WHERE document_id = ?", (doc_id,)).fetchall():
            content = json.loads(raw or "{}")
            for entity in content.get("entities") or []:
                entity.pop("worldview", None)
                entity["observations"] = list(entity.get("observations") or []) + list(entity.pop("fictional_observations", None) or [])
            for relation in content.get("relations") or []:
                relation.pop("worldview", None)
            conn.execute("UPDATE extractions SET raw_response = ? WHERE id = ?", (json.dumps(content, ensure_ascii=False), ext_id))
        conn.execute("UPDATE proposition_evidence SET worldview = NULL WHERE document_id = ?", (doc_id,))
        conn.execute("UPDATE propositions SET worldview = NULL WHERE id IN (SELECT proposition_id FROM proposition_evidence WHERE document_id = ?) AND NOT EXISTS (SELECT 1 FROM proposition_evidence pe WHERE pe.proposition_id = propositions.id AND pe.worldview IS NOT NULL)", (doc_id,))
        conn.execute("UPDATE relations SET worldview = NULL WHERE sources LIKE ?", (marker,))
        conn.execute("UPDATE entities SET worldview = NULL WHERE sources LIKE ?", (marker,))
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"ok": True, "document_id": doc_id}))


def cmd_repack_v4_bundle(src_path_str: str, dst_path_str: str) -> None:
    src_path = Path(src_path_str)
    dst_path = Path(dst_path_str)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        extract_dir = tmp_dir / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with src_path.open("rb") as f_in:
            with zstd.ZstdFile(f_in, "rb") as zstd_reader:
                with tarfile.open(fileobj=zstd_reader, mode="r|") as tf:
                    tf.extractall(extract_dir, filter="data")
        manifest_candidates = sorted(extract_dir.rglob("manifest.json"))
        db_candidates = sorted(extract_dir.rglob("graph_export.db"))
        if not manifest_candidates or not db_candidates:
            raise FileNotFoundError(f"Missing manifest.json or graph_export.db in {src_path}")
        manifest_path = manifest_candidates[0]
        export_db = db_candidates[0]
        conn = sqlite3.connect(str(export_db))
        try:
            conn.execute("DROP TABLE IF EXISTS kb_metadata")
            conn.commit()
        finally:
            conn.close()
        hasher = hashlib.sha256()
        with export_db.open("rb") as f_chk:
            while chunk := f_chk.read(65536):
                hasher.update(chunk)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["bundle_version"] = 4
        manifest.pop("knowledge_type", None)
        manifest.pop("effective_knowledge_type", None)
        manifest["graph_export_sha256"] = hasher.hexdigest()
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        with dst_path.open("wb") as f_out:
            with zstd.ZstdFile(f_out, "wb", level=3) as zstd_writer:
                with tarfile.open(fileobj=zstd_writer, mode="w|") as tf:
                    for item in sorted(extract_dir.rglob("*")):
                        tf.add(item, arcname=str(item.relative_to(extract_dir)), recursive=False)
    print(json.dumps({"ok": True, "bundle_path": str(dst_path)}))


def cmd_seed_presentation_doc(kb_ref: str, doc_id: str) -> None:
    """A document with a compiled presentation in one knowledge base (e2e/presentation_isolation.spec.js): the document row, the deck row, and presentations/<kb_id>/<doc_id>.html with a script inside a slide."""
    s = _settings_from_env()
    conn = dbm.connect_existing(Path(s.db_file))
    try:
        kb_id = _resolve_kb_id(conn, kb_ref)
        conn.execute(
            "INSERT INTO documents (id, kb_id, title, url, raw_text, detail, detail_format, hidden, fetched_at) VALUES (?, ?, 'Owner deck document', ?, 'body', ?, 'adoc', 0, ?)",
            (doc_id, kb_id, f"https://example.com/{doc_id}", "= Owner deck document\n\n== Slide\nBody", time.time()),
        )
        html_file = Path(s.data_dir) / "presentations" / str(kb_id) / f"{doc_id}.html"
        html_file.parent.mkdir(parents=True, exist_ok=True)
        html_file.write_text(
            '<!DOCTYPE html><html><head><title>Owner deck</title></head><body><div class="reveal"><div class="slides">'
            '<section><h2>owner-slide-text</h2><script>window.deckBodyScriptRan = true;</script></section></div></div>'
            '<script>window.converterScriptRan = true;</script></body></html>',
            encoding="utf-8",
        )
        adoc = "= Owner deck\n\n== Owner slide\nowner-deck-source"
        dbm.save_document_presentation(conn, document_id=doc_id, kb_id=kb_id, content_hash="h", cache_key="k", file_path=str(html_file), file_size=html_file.stat().st_size, status="ready", presentation_adoc=adoc, adoc_hash="a", authoring_provider="manual", authoring_model="user-edit", prompt_version="pres-v2")
        conn.commit()
    finally:
        conn.close()
    print(json.dumps({"document_id": doc_id, "kb_id": kb_id, "html_path": str(html_file), "presentation_adoc": adoc}))


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "seed-default":
        cmd_seed_default(sys.argv[2])
    elif action == "stale-sessions":
        cmd_stale_sessions()
    elif action == "fresh-sessions":
        cmd_fresh_sessions()
    elif action == "build-v65-fixture":
        cmd_build_v65_fixture(sys.argv[2], "--with-orphan" in sys.argv[3:])
    elif action == "inspect-bundle":
        cmd_inspect_bundle(sys.argv[2])
    elif action == "inspect-audit":
        cmd_inspect_audit(sys.argv[2])
    elif action == "seed-legacy-contradiction":
        cmd_seed_legacy_contradiction(sys.argv[2], sys.argv[3])
    elif action == "seed-remote-peer":
        grant_actor = sys.argv[5] if len(sys.argv) > 5 and sys.argv[5] != "-" else None
        local_kb = sys.argv[6] if len(sys.argv) > 6 and sys.argv[6] != "-" else None
        cmd_seed_remote_peer(sys.argv[2], sys.argv[3], sys.argv[4], grant_actor, local_kb)
    elif action == "upsert-entity-and-restage":
        cmd_upsert_entity_and_restage(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6])
    elif action == "unjudge-document":
        cmd_unjudge_document(sys.argv[2])
    elif action == "repack-v4-bundle":
        cmd_repack_v4_bundle(sys.argv[2], sys.argv[3])
    elif action == "seed-presentation-doc":
        cmd_seed_presentation_doc(sys.argv[2], sys.argv[3])
    else:
        raise SystemExit(f"Unknown action: {action}")
