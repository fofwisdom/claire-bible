"""Unit tests for Schema v65 worldview isolation, firewall, personal effective worldview, and theme judgement (M2.1)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

from claire.collaboration import theme_judgement as tj
from claire.collaboration import worldview
from claire.core.config import Settings
from claire.federation.knowledge import remote_kbs
from claire.ontology.base import normalize_name
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager


def _make_settings(tmp_path: Path) -> Settings:
    (tmp_path / "data").mkdir(exist_ok=True)
    return Settings(
        CLAIRE_DB_PATH=str(tmp_path / "data" / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
    )


def _insert_account(conn: sqlite3.Connection, account_id: int, username: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 1, 1, 1)",
        (account_id, 900 + account_id, username, username.title()),
    )


def _insert_doc(conn: sqlite3.Connection, doc_id: str, kb_id: int, *, hidden: int = 0, worldview_hint: str | None = None) -> None:
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, title, raw_text, hidden, worldview_hint) VALUES (?, ?, ?, ?, 'sample text', ?, ?)",
        (doc_id, kb_id, f"https://example.com/{kb_id}/{doc_id}", doc_id, hidden, worldview_hint),
    )


def test_v65_schema_and_idempotent_v64_migration_preserves_remote_kbs(tmp_path: Path) -> None:
    assert dbm.SCHEMA_VERSION >= 65
    assert "firewall_blocked" not in remote_kbs.TABLES["kf_remote_knowledge_bases"]

    db_path = tmp_path / "claire.db"
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 65
        assert {"effective_knowledge_type", "worldview_updated_at"} <= dbm._column_names(conn, "knowledge_bases")
        assert "worldview_hint" in dbm._column_names(conn, "documents")
        assert "firewall_blocked" in dbm._column_names(conn, "kf_remote_knowledge_bases")
        assert dbm._table_exists(conn, "kb_worldview_overrides")
        # PRINCIPLES.md A4: no telemetry tables in claire.db.
        assert not dbm._table_exists(conn, "ingest_attempts")
        assert not dbm._table_exists(conn, "fetch_attempts")

        # Simulate a live v64 database before v65 migration.
        _insert_account(conn, 2, "alice")
        _insert_account(conn, 3, "bob")
        _insert_account(conn, 4, "carol")
        _insert_account(conn, 5, "dave")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, state, created_at, updated_at) VALUES (10, 10, 'Shared Real', 0, 1, NULL, 'real', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, state, created_at, updated_at) VALUES (11, 11, 'Shared Fic', 0, 1, NULL, 'fictional', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, state, created_at, updated_at) VALUES (12, 12, 'Personal Clean', 1, 1, 2, 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, state, created_at, updated_at) VALUES (13, 13, 'Personal Matched', 1, 1, 3, 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, state, created_at, updated_at) VALUES (14, 14, 'Personal HiddenOnly', 1, 1, 4, 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, state, created_at, updated_at) VALUES (15, 15, 'Personal PurgedOnly', 1, 1, 5, 'active', 1, 1)")

        _insert_doc(conn, "d12", 12, worldview_hint="real")
        _insert_doc(conn, "d13", 13)
        themes_store.save_document_match(conn, document_id="d13", kb_id=13, theme_id=99, knowledge_type="fictional", score=0.8, now=1.0)
        _insert_doc(conn, "d14", 14, hidden=1, worldview_hint="fictional")
        themes_store.save_document_match(conn, document_id="d14", kb_id=14, theme_id=99, knowledge_type="fictional", score=0.9, now=1.0)
        # Orphan match from a purged document without a documents row must not mark kb 15 fictional.
        themes_store.save_document_match(conn, document_id="d15_purged", kb_id=15, theme_id=99, knowledge_type="fictional", score=0.9, now=1.0)

        conn.execute(
            "INSERT INTO kf_remote_knowledge_bases (iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, signature, payload, first_seen_at, seen_at, changed_at) "
            "VALUES ('https://peer.example/kb/1', 'peer.example', 'https://peer.example/kb/1', 'Remote Real', 'desc', 'real', 1, 2, 1, NULL, '{}', 1.0, 1.0, 1.0)"
        )
        conn.execute("DROP INDEX IF EXISTS idx_kb_worldview_overrides_kb")
        conn.execute("DROP TABLE kb_worldview_overrides")
        conn.execute("ALTER TABLE kf_remote_knowledge_bases DROP COLUMN firewall_blocked")
        conn.execute("ALTER TABLE documents DROP COLUMN worldview_hint")
        conn.execute("ALTER TABLE knowledge_bases DROP COLUMN worldview_updated_at")
        conn.execute("ALTER TABLE knowledge_bases DROP COLUMN effective_knowledge_type")
        conn.execute("UPDATE meta SET value='64' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()

    # Run init_db twice to verify A3 idempotency and preservation of remote KBs.
    for _ in range(2):
        upgraded = dbm.connect(db_path)
        try:
            dbm.init_db(upgraded)
            assert dbm.stored_schema_version(upgraded) == dbm.SCHEMA_VERSION >= 65
        finally:
            upgraded.close()

    verify = dbm.connect(db_path)
    try:
        assert not dbm._table_exists(verify, "kf_remote_knowledge_bases_retired_v30")
        remote = remote_kbs.get_by_iri(verify, "https://peer.example/kb/1")
        assert remote is not None
        assert remote.label == "Remote Real"
        assert remote.firewall_blocked is False

        remote_kbs.ensure_schema(verify)
        assert "firewall_blocked" in dbm._column_names(verify, "kf_remote_knowledge_bases")

        rows = {int(r["id"]): (r["effective_knowledge_type"], r["worldview_updated_at"]) for r in verify.execute("SELECT id, effective_knowledge_type, worldview_updated_at FROM knowledge_bases").fetchall()}
        assert rows[10][0] == "real"
        assert rows[11][0] == "fictional"
        assert rows[12][0] == "real"
        assert rows[13][0] == "fictional"
        assert rows[14][0] == "real"
        assert rows[15][0] == "real"
        assert all(ts is not None for _, ts in rows.values())

        # CHECK constraints enforced on worldview_hint, effective_knowledge_type, and kb_worldview_overrides.
        with pytest.raises(sqlite3.IntegrityError):
            verify.execute("INSERT INTO documents (id, kb_id, worldview_hint) VALUES ('bad_doc', 10, 'invalid')")
        with pytest.raises(sqlite3.IntegrityError):
            verify.execute("UPDATE knowledge_bases SET effective_knowledge_type='mixed' WHERE id=10")
        with pytest.raises(sqlite3.IntegrityError):
            verify.execute("INSERT INTO kb_worldview_overrides (kb_id, actor_account_id, operation, from_worldview, to_worldview, reason, created_at) VALUES (11, 1, 'update_kb', 'fictional', 'real', '   ', 1.0)")
    finally:
        verify.close()


def test_check_worldview_firewall_matrix_and_fail_closed() -> None:
    # Allowed transitions without override.
    worldview.check_worldview_firewall("real", "real", operation="contribute")
    worldview.check_worldview_firewall("fictional", "fictional", operation="contribute")
    worldview.check_worldview_firewall("real", "fictional", operation="contribute")
    worldview.check_worldview_firewall("mixed", "fictional", operation="contribute")

    # Blocked transitions without override.
    for src in ("fictional", "mixed"):
        with pytest.raises(worldview.WorldviewFirewallError) as exc_info:
            worldview.check_worldview_firewall(src, "real", operation="curate")
        err = exc_info.value
        assert err.code == "worldview_firewall_blocked"
        assert err.status_code == 403
        assert err.to_details() == {"source_worldview": src, "target_worldview": "real", "operation": "curate"}

    # Explicit override unblocks valid fictional/mixed -> real transitions only.
    worldview.check_worldview_firewall("fictional", "real", operation="update_kb", allow_override=True)
    worldview.check_worldview_firewall("mixed", "real", operation="update_kb", allow_override=True)

    # Invalid values always fail closed even when allow_override=True (PRINCIPLES.md C1).
    for bad_src, bad_tgt in (("", "real"), ("unknown", "real"), ("real", "mixed"), ("real", ""), ("fictional", "invalid")):
        with pytest.raises(worldview.WorldviewFirewallError) as exc_info:
            worldview.check_worldview_firewall(bad_src, bad_tgt, operation="fork", allow_override=True)
        assert exc_info.value.code == "worldview_firewall_blocked"
        assert exc_info.value.status_code == 403


def test_effective_and_document_worldview_resolution(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _insert_account(conn, 2, "alice")
        _insert_account(conn, 3, "bob")
        _insert_account(conn, 4, "carol")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, effective_knowledge_type, state, created_at, updated_at) VALUES (10, 10, 'Shared Real', 0, 1, NULL, 'real', 'real', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, effective_knowledge_type, state, created_at, updated_at) VALUES (11, 11, 'Shared Fic', 0, 1, NULL, 'fictional', 'fictional', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, state, created_at, updated_at) VALUES (12, 12, 'Personal Real', 1, 1, 2, 'real', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, state, created_at, updated_at) VALUES (13, 13, 'Personal Fic', 1, 1, 3, 'fictional', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, state, created_at, updated_at) VALUES (14, 14, 'Legacy Personal', 1, 1, 4, NULL, 'active', 1, 1)")

        _insert_doc(conn, "s_real_doc", 10, worldview_hint=None)
        _insert_doc(conn, "s_fic_doc", 11, worldview_hint="real")
        _insert_doc(conn, "p_real_doc", 12, worldview_hint="real")
        _insert_doc(conn, "p_below_thresh", 12, worldview_hint=None)
        themes_store.save_document_match(conn, document_id="p_below_thresh", kb_id=12, theme_id=88, knowledge_type="fictional", score=0.49, now=1.0)
        _insert_doc(conn, "p_above_thresh", 12, worldview_hint="real")
        themes_store.save_document_match(conn, document_id="p_above_thresh", kb_id=12, theme_id=88, knowledge_type="fictional", score=0.5, now=1.0)
        _insert_doc(conn, "p_fic_unhinted", 13, worldview_hint=None)
        _insert_doc(conn, "p_fic_real_hint", 13, worldview_hint="real")
        _insert_doc(conn, "p_fic_mixed_hint", 13, worldview_hint="mixed")
        _insert_doc(conn, "legacy_fic", 14, worldview_hint="fictional")
        conn.commit()

        assert worldview.effective_worldview(conn, 10) == "real"
        assert worldview.effective_worldview(conn, 11) == "fictional"
        assert worldview.effective_worldview(conn, 12) == "real"
        assert worldview.effective_worldview(conn, 13) == "fictional"
        assert worldview.effective_worldview(conn, 14) == "fictional"

        assert worldview.document_worldview(conn, 10, "s_real_doc") == "real"
        assert worldview.document_worldview(conn, 11, "s_fic_doc") == "fictional"
        assert worldview.document_worldview(conn, 12, "p_real_doc") == "real"
        assert worldview.document_worldview(conn, 12, "p_below_thresh") == "real"
        assert worldview.document_worldview(conn, 12, "p_above_thresh") == "fictional"
        # Personal KB effective_knowledge_type == 'fictional' fails closed when worldview_hint is NULL.
        assert worldview.document_worldview(conn, 13, "p_fic_unhinted") == "fictional"
        assert worldview.document_worldview(conn, 13, "p_fic_real_hint") == "real"
        assert worldview.document_worldview(conn, 13, "p_fic_mixed_hint") == "mixed"

        with pytest.raises(KeyError):
            worldview.effective_worldview(conn, 9999)
        with pytest.raises(KeyError):
            worldview.document_worldview(conn, 12, "missing_doc")
    finally:
        conn.close()


def test_recompute_personal_worldview_monotonic_w1_and_threshold(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _insert_account(conn, 2, "alice")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, worldview_updated_at, state, created_at, updated_at) VALUES (10, 10, 'Shared', 0, 1, NULL, 'real', 1.0, 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, worldview_updated_at, state, created_at, updated_at) VALUES (12, 12, 'Personal', 1, 1, 2, 'real', 1.0, 'active', 1, 1)")
        conn.execute("INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES ('document_match_threshold', '0.7', 1.0, NULL)")

        _insert_doc(conn, "d_real", 12, worldview_hint="real")
        _insert_doc(conn, "d_below", 12, worldview_hint=None)
        themes_store.save_document_match(conn, document_id="d_below", kb_id=12, theme_id=1, knowledge_type="fictional", score=0.65, now=1.0)
        _insert_doc(conn, "d_hidden", 12, hidden=1, worldview_hint="fictional")
        assert worldview.recompute_personal_worldview(conn, 12, now=10.0) == "real"

        # Crossing document_match_threshold flips real -> fictional.
        _insert_doc(conn, "d_match", 12, worldview_hint=None)
        themes_store.save_document_match(conn, document_id="d_match", kb_id=12, theme_id=1, knowledge_type="fictional", score=0.75, now=2.0)
        assert worldview.recompute_personal_worldview(conn, 12, now=20.0) == "fictional"
        row = conn.execute("SELECT effective_knowledge_type, worldview_updated_at FROM knowledge_bases WHERE id=12").fetchone()
        assert (row["effective_knowledge_type"], row["worldview_updated_at"]) == ("fictional", 20.0)

        # Invariant W1: hiding/purging fictional doc and adding real doc does NOT downgrade without explicit allow_downgrade_to_real=True.
        conn.execute("DELETE FROM documents WHERE id='d_match'")
        _insert_doc(conn, "d_real_2", 12, worldview_hint="real")
        assert worldview.recompute_personal_worldview(conn, 12, now=30.0) == "fictional"
        assert worldview.recompute_personal_worldview(conn, 12, now=40.0, allow_downgrade_to_real=True) == "real"
        row = conn.execute("SELECT effective_knowledge_type, worldview_updated_at FROM knowledge_bases WHERE id=12").fetchone()
        assert (row["effective_knowledge_type"], row["worldview_updated_at"]) == ("real", 40.0)

        with pytest.raises(ValueError, match="kb_personal_only"):
            worldview.recompute_personal_worldview(conn, 10)
        with pytest.raises(KeyError):
            worldview.recompute_personal_worldview(conn, 9999)
    finally:
        conn.close()


def test_knowledge_base_manager_define_and_update_firewall_and_overrides(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    manager = KnowledgeBaseManager(settings)
    conn = dbm.connect(settings.db_file)
    try:
        _insert_account(conn, 2, "alice")
        conn.commit()
    finally:
        conn.close()

    personal = manager.define_kb("Alice Home", is_personal=True, is_public=True, account_id=2)
    assert personal.knowledge_type is None
    assert personal.effective_knowledge_type == "real"
    assert personal.worldview_updated_at is not None

    shared = manager.define_kb("Lore Real", knowledge_type="real", account_id=1)
    assert shared.knowledge_type == "real"
    assert shared.effective_knowledge_type == "real"
    assert shared.worldview_updated_at is not None

    # Create a real theme and attach shared KB so we verify real -> fictional clears theme rows.
    conn = dbm.connect(settings.db_file)
    try:
        theme = themes_store.create_theme(conn, label="Real Theme", knowledge_type="real")
        themes_store.add_theme_member(conn, theme_id=theme["id"], kb_id=shared.id, source="computed")
        conn.commit()
    finally:
        conn.close()

    # real -> fictional is allowed and removes old theme rows.
    flipped = manager.update_kb(shared.id, knowledge_type="fictional")
    assert flipped.knowledge_type == "fictional"
    assert flipped.effective_knowledge_type == "fictional"
    conn = dbm.connect(settings.db_file)
    try:
        assert themes_store.themes_of_kb(conn, shared.id) == []
    finally:
        conn.close()

    # fictional -> real without override is blocked (403) and leaves stored state unchanged.
    with pytest.raises(worldview.WorldviewFirewallError) as exc_info:
        manager.update_kb(shared.id, knowledge_type="real")
    assert exc_info.value.code == "worldview_firewall_blocked"
    assert exc_info.value.status_code == 403
    assert manager.get_kb(shared.id).effective_knowledge_type == "fictional"

    # Override without actor or valid reason is rejected cleanly without mutating DB or cache.
    with pytest.raises(worldview.WorldviewFirewallError) as admin_exc:
        manager.update_kb(shared.id, knowledge_type="real", allow_worldview_override=True, reason="valid reason")
    assert admin_exc.value.code == "worldview_firewall_admin_only"

    for bad_reason in (None, "   ", "x" * 501):
        with pytest.raises(worldview.WorldviewFirewallError) as reason_exc:
            manager.update_kb(shared.id, knowledge_type="real", allow_worldview_override=True, actor_account_id=1, reason=bad_reason)
        assert reason_exc.value.code == "reason_required"
        assert reason_exc.value.status_code == 422
    assert manager.get_kb(shared.id).effective_knowledge_type == "fictional"

    # Valid admin override updates effective_knowledge_type and records an immutable audit row.
    rescued = manager.update_kb(
        shared.id,
        knowledge_type="real",
        allow_worldview_override=True,
        actor_account_id=1,
        reason="  Misclassified historical archive  ",
        operation="admin_override",
    )
    assert rescued.knowledge_type == "real"
    assert rescued.effective_knowledge_type == "real"
    conn = dbm.connect(settings.db_file)
    try:
        overrides = kb_collab.list_worldview_overrides(conn, shared.id)
        assert len(overrides) == 1
        assert overrides[0]["actor_account_id"] == 1
        assert overrides[0]["operation"] == "admin_override"
        assert (overrides[0]["from_worldview"], overrides[0]["to_worldview"]) == ("fictional", "real")
        assert overrides[0]["reason"] == "Misclassified historical archive"
    finally:
        conn.close()


def test_themes_and_theme_judgement_respect_effective_worldview(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    manager = KnowledgeBaseManager(settings)
    conn = dbm.connect(settings.db_file)
    try:
        _insert_account(conn, 2, "alice")
        _insert_account(conn, 3, "bob")
        _insert_account(conn, 4, "carol")
        conn.commit()
    finally:
        conn.close()

    real_a = manager.define_kb("Real Alpha", knowledge_type="real", account_id=1).id
    real_b = manager.define_kb("Real Beta", knowledge_type="real", account_id=1).id
    fic_a = manager.define_kb("Fic Alpha", knowledge_type="fictional", account_id=1).id
    fic_b = manager.define_kb("Fic Beta", knowledge_type="fictional", account_id=1).id
    personal_fic = manager.define_kb("Alice Home", is_personal=True, is_public=True, account_id=2).id
    personal_real = manager.define_kb("Bob Home", is_personal=True, is_public=True, account_id=3).id

    shared_entities = ["Astra", "Beacon", "Citadel", "Draco", "Eclipse", "Frontier"]

    def _seed_kb(kb_id: int, *, docs: int = 6, hint: str | None = None, prefix: str = "") -> list[str]:
        c = dbm.connect(settings.db_file)
        try:
            doc_ids = [f"doc_{prefix or kb_id}_{i}" for i in range(docs)]
            for did in doc_ids:
                _insert_doc(c, did, kb_id, worldview_hint=hint)
            for rank, name in enumerate(shared_entities):
                sources = doc_ids[: max(1, docs - rank)]
                c.execute(
                    "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', ?, 1, 1)",
                    (f"ent_{prefix or kb_id}_{rank}", kb_id, name, normalize_name(name), json.dumps(sources)),
                )
            c.commit()
            return doc_ids
        finally:
            c.close()

    _seed_kb(real_a)
    _seed_kb(real_b)
    _seed_kb(fic_a)
    _seed_kb(fic_b)
    personal_fic_docs = _seed_kb(personal_fic, hint=None)
    # Recompute personal_fic to fictional (1 fictional-hinted doc out of 6 keeps reputation above 'low') before judgement run.
    conn = dbm.connect(settings.db_file)
    try:
        conn.execute("UPDATE documents SET worldview_hint='fictional' WHERE kb_id=? AND id=?", (personal_fic, personal_fic_docs[0]))
        assert worldview.recompute_personal_worldview(conn, personal_fic, now=5.0) == "fictional"
        conn.commit()
        assert themes_store.knowledge_type_for_themes(conn, personal_fic) == "fictional"
        assert themes_store.knowledge_type_for_themes(conn, personal_real) == "real"

        real_theme = themes_store.create_theme(conn, label="Real Precheck", knowledge_type="real")
        with pytest.raises(ValueError, match="knowledge_type_mismatch"):
            themes_store.add_theme_member(conn, theme_id=real_theme["id"], kb_id=personal_fic, source="admin")
        conn.execute("DELETE FROM themes WHERE id=?", (real_theme["id"],))
        conn.commit()
    finally:
        conn.close()

    # Personal real KB has 5 real docs + 1 fictional-hinted doc.
    # Verify real-signature exclusion of _fictional_hint_documents independently before run_judgement flips personal_real to fictional.
    _seed_kb(personal_real, docs=5, hint="real", prefix="bob_real")
    c = dbm.connect(settings.db_file)
    try:
        _insert_doc(c, "bob_fic_hint", personal_real, worldview_hint="fictional")
        c.execute(
            "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, created_at, updated_at) VALUES ('ent_bob_fic_only', ?, 'Concept', 'Dragonkin', 'dragonkin', '[]', ?, 1, 1)",
            (personal_real, json.dumps(["bob_fic_hint"])),
        )
        c.commit()
        pre_flip_sig = tj.compute_signature(c, kb_id=personal_real, knowledge_type="real", is_shared=False, exclude_documents=tj._fictional_hint_documents(c, personal_real))
        assert pre_flip_sig is not None
        assert pre_flip_sig.visible_documents == 5
        assert ("Concept", "dragonkin") not in pre_flip_sig.weights
    finally:
        c.close()

    conn = dbm.connect(settings.db_file)
    try:
        tj.run_judgement(conn, now=100.0)
        themes_by_type = {t["knowledge_type"]: t for t in themes_store.list_themes(conn) if t["state"] == "active"}
        assert set(themes_by_type) == {"real", "fictional"}
        real_members = {m["kb_id"] for m in themes_store.theme_members(conn, themes_by_type["real"]["id"])}
        fic_members = {m["kb_id"] for m in themes_store.theme_members(conn, themes_by_type["fictional"]["id"])}
        # Fictional personal KB attaches ONLY to the fictional theme, never the real theme despite identical entity overlap.
        assert personal_fic in fic_members
        assert personal_fic not in real_members
        # personal_real contains bob_fic_hint so run_judgement syncs it to fictional BEFORE _plan: it attaches ONLY to the fictional theme and never to the real theme.
        assert worldview.effective_worldview(conn, personal_real) == "fictional"
        assert personal_real not in real_members
        assert personal_real in fic_members
        sig_bob = next(s for s in themes_store.load_signatures(conn) if s["kb_id"] == personal_real)
        assert sig_bob["knowledge_type"] == "fictional"
        assert tj.run_is_due(conn, now=100.0) is False
    finally:
        conn.close()

    # Verify match_document also triggers monotonic recompute_personal_worldview and detaches stale real theme memberships & signatures.
    carol_kb = manager.define_kb("Carol Home", is_personal=True, is_public=True, account_id=4).id
    conn = dbm.connect(settings.db_file)
    try:
        r_theme = themes_store.create_theme(conn, label="Real Preexisting", knowledge_type="real")
        themes_store.add_theme_member(conn, theme_id=r_theme["id"], kb_id=real_a, source="computed")
        themes_store.add_theme_member(conn, theme_id=r_theme["id"], kb_id=carol_kb, source="computed", score=0.9)
        themes_store.save_signature(conn, kb_id=carol_kb, knowledge_type="real", embed_model="", entities=json.dumps([["Concept", "astra", 5.0]]), centroid=None, visible_documents=5, now=10.0)

        c_theme = themes_store.create_theme(conn, label="Fic Lore", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=c_theme["id"], kb_id=fic_a, source="computed")
        themes_store.save_signature(conn, kb_id=fic_a, knowledge_type="fictional", embed_model="", entities=json.dumps([["Concept", "shadowfang", 6.0], ["Concept", "starspire", 5.0], ["Concept", "aethergate", 4.0]]), centroid=None, visible_documents=6, now=10.0)
        themes_store.update_theme(conn, c_theme["id"], state="active", signature=json.dumps([["Concept", "shadowfang"], ["Concept", "starspire"], ["Concept", "aethergate"]]))
        _insert_doc(conn, "doc_trigger", carol_kb, worldview_hint=None)
        for idx, name in enumerate(["Shadowfang", "Starspire", "Aethergate"]):
            conn.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', ?, 1, 1)",
                (f"ent_trig_{idx}", carol_kb, name, normalize_name(name), json.dumps(["doc_trigger"])),
            )
        match = tj.match_document(conn, kb_id=carol_kb, document_id="doc_trigger", now=200.0)
        conn.commit()
        assert match.knowledge_type == "fictional"
        assert worldview.effective_worldview(conn, carol_kb) == "fictional"
        assert r_theme["id"] not in themes_store.themes_of_kb(conn, carol_kb)
        assert not any(s["kb_id"] == carol_kb and s["knowledge_type"] == "real" for s in themes_store.load_signatures(conn))
    finally:
        conn.close()


def test_run_judgement_mixed_hint_step6_docmatch_flip_and_small_kb_cleanup(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    manager = KnowledgeBaseManager(settings)
    conn = dbm.connect(settings.db_file)
    try:
        _insert_account(conn, 2, "mixed_user")
        _insert_account(conn, 3, "step6_user")
        _insert_account(conn, 4, "small_user")
        conn.commit()
    finally:
        conn.close()

    real_a = manager.define_kb("Real Alpha", knowledge_type="real", account_id=1).id
    real_b = manager.define_kb("Real Beta", knowledge_type="real", account_id=1).id
    fic_a = manager.define_kb("Fic Alpha", knowledge_type="fictional", account_id=1).id
    fic_b = manager.define_kb("Fic Beta", knowledge_type="fictional", account_id=1).id

    real_names = ["Astra", "Beacon", "Citadel", "Draco", "Eclipse", "Frontier"]
    fic_names = ["Shadowfang", "Starspire", "Aethergate", "Moonrune", "Voidhelm", "Crystalwake"]

    def _seed_entities(kb_id: int, names: list[str], *, docs: int, hint: str | None = None, prefix: str = "") -> list[str]:
        c = dbm.connect(settings.db_file)
        try:
            doc_ids = [f"doc_{prefix or kb_id}_{i}" for i in range(docs)]
            for did in doc_ids:
                _insert_doc(c, did, kb_id, worldview_hint=hint)
            for rank, name in enumerate(names):
                sources = doc_ids[: max(1, docs - rank)]
                c.execute(
                    "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', ?, 1, 1)",
                    (f"ent_{prefix or kb_id}_{rank}", kb_id, name, normalize_name(name), json.dumps(sources)),
                )
            c.commit()
            return doc_ids
        finally:
            c.close()

    _seed_entities(real_a, real_names, docs=6)
    _seed_entities(real_b, real_names, docs=6)
    _seed_entities(fic_a, fic_names, docs=6)
    _seed_entities(fic_b, fic_names, docs=6)

    # Scenario B: real personal KB with 5 real docs + 1 worldview_hint='mixed' doc.
    p_mixed = manager.define_kb("Mixed Home", is_personal=True, is_public=True, account_id=2).id
    _seed_entities(p_mixed, real_names, docs=5, hint="real", prefix="pmix")
    # Scenario C: real personal KB with 5 unhinted docs matching real theme + 1 unhinted doc matching fictional theme in Step 6.
    p_step6 = manager.define_kb("Step6 Home", is_personal=True, is_public=True, account_id=3).id
    _seed_entities(p_step6, real_names, docs=5, hint=None, prefix="p6real")
    # Scenario D: <5 docs personal KB previously attached (pinned) to real theme flips to fictional.
    p_small = manager.define_kb("Small Home", is_personal=True, is_public=True, account_id=4).id
    _seed_entities(p_small, real_names, docs=2, hint=None, prefix="psmall")

    c = dbm.connect(settings.db_file)
    try:
        _insert_doc(c, "doc_pmix_mixed", p_mixed, worldview_hint="mixed")
        _insert_doc(c, "doc_p6_fic", p_step6, worldview_hint=None)
        for idx, name in enumerate(fic_names[:4]):
            c.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', ?, 1, 1)",
                (f"ent_p6_fic_{idx}", p_step6, name, normalize_name(name), json.dumps(["doc_p6_fic"])),
            )
        c.commit()
    finally:
        c.close()

    # Initial run establishes real & fictional themes and pins p_small to real theme before p_small flips.
    conn = dbm.connect(settings.db_file)
    try:
        tj.run_judgement(conn, now=100.0)
        themes_by_type = {t["knowledge_type"]: t["id"] for t in themes_store.list_themes(conn) if t["state"] == "active"}
        real_tid, fic_tid = themes_by_type["real"], themes_by_type["fictional"]

        # Scenario B assertions: p_mixed must never attach to real_tid.
        assert worldview.effective_worldview(conn, p_mixed) == "fictional"
        assert real_tid not in themes_store.themes_of_kb(conn, p_mixed)

        # Scenario C assertions: Step 6 matched doc_p6_fic -> fic_tid, flipped p_step6 to fictional, detached real_tid, cleared real signature, preserved matches & judged count.
        assert worldview.effective_worldview(conn, p_step6) == "fictional"
        assert real_tid not in themes_store.themes_of_kb(conn, p_step6)
        assert not any(s["kb_id"] == p_step6 and s["knowledge_type"] == "real" for s in themes_store.load_signatures(conn))
        match_row = themes_store.get_document_match(conn, "doc_p6_fic")
        assert match_row is not None and match_row["theme_id"] == fic_tid and match_row["knowledge_type"] == "fictional"
        assert themes_store.load_judged_counts(conn)[p_step6] == 6
        assert tj.run_is_due(conn, now=100.0) is False

        # Scenario D setup: attach p_small (pinned) to real_tid while still real (< 5 docs), then add a fictional-hinted doc and run_judgement again.
        themes_store.set_admin_member(conn, theme_id=real_tid, kb_id=p_small, pinned=True, excluded=False)
        assert real_tid in themes_store.themes_of_kb(conn, p_small)
        _insert_doc(conn, "doc_psmall_fic", p_small, worldview_hint="fictional")
        conn.commit()

        tj.run_judgement(conn, now=200.0)
        assert worldview.effective_worldview(conn, p_small) == "fictional"
        assert real_tid not in themes_store.themes_of_kb(conn, p_small)
    finally:
        conn.close()


def test_themes_knowledge_type_for_themes_null_fallback_matches_worldview_rules(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        conn.execute("INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES ('document_match_threshold', '0.6', 1.0, NULL)")
        for acc_id, name in ((2, "a"), (3, "b"), (4, "c"), (5, "d")):
            _insert_account(conn, acc_id, name)
            kb_id = 10 + acc_id
            conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, state, created_at, updated_at) VALUES (?, ?, ?, 1, 1, ?, NULL, 'active', 1, 1)", (kb_id, kb_id, f"P{acc_id}", acc_id))

        # KB 12: tombstoned worldview_hint='fictional' doc must return 'real'.
        _insert_doc(conn, "d_tomb_hint", 12, worldview_hint="fictional")
        conn.execute("INSERT INTO purged_tombstones (id, kb_id, reason, purged_at) VALUES ('d_tomb_hint', 12, 'test_purge', 1.0)")

        # KB 13: tombstoned fictional match must return 'real'.
        _insert_doc(conn, "d_tomb_match", 13, worldview_hint=None)
        conn.execute("INSERT INTO purged_tombstones (id, kb_id, reason, purged_at) VALUES ('d_tomb_match', 13, 'test_purge', 1.0)")
        themes_store.save_document_match(conn, document_id="d_tomb_match", kb_id=13, theme_id=1, knowledge_type="fictional", score=0.95, now=1.0)

        # KB 14: below-threshold match (0.59 < 0.6) must return 'real'.
        _insert_doc(conn, "d_below", 14, worldview_hint=None)
        themes_store.save_document_match(conn, document_id="d_below", kb_id=14, theme_id=1, knowledge_type="fictional", score=0.59, now=1.0)

        # KB 15: visible non-purged match at threshold (0.6 >= 0.6) must return 'fictional'.
        _insert_doc(conn, "d_at_thresh", 15, worldview_hint=None)
        themes_store.save_document_match(conn, document_id="d_at_thresh", kb_id=15, theme_id=1, knowledge_type="fictional", score=0.6, now=1.0)
        conn.commit()

        for kb_id, expected in ((12, "real"), (13, "real"), (14, "real"), (15, "fictional")):
            assert themes_store.knowledge_type_for_themes(conn, kb_id) == expected
            assert worldview.effective_worldview(conn, kb_id) == expected
    finally:
        conn.close()


def test_update_kb_type_changed_and_create_member_account_worldview_init(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    manager = KnowledgeBaseManager(settings)
    shared = manager.define_kb("Effective Divergent", knowledge_type="real", account_id=1)

    conn = dbm.connect(settings.db_file)
    try:
        # Simulate shared KB with knowledge_type='real' and effective_knowledge_type='fictional' attached to a fictional theme.
        f_theme = themes_store.create_theme(conn, label="Fic Theme", knowledge_type="fictional")
        conn.execute("UPDATE knowledge_bases SET effective_knowledge_type='fictional' WHERE id=?", (shared.id,))
        themes_store.add_theme_member(conn, theme_id=f_theme["id"], kb_id=shared.id, source="computed")
        conn.commit()
    finally:
        conn.close()

    rescued = manager.update_kb(shared.id, knowledge_type="real", allow_worldview_override=True, actor_account_id=1, reason="Fix divergent effective worldview")
    assert rescued.effective_knowledge_type == "real"

    conn = dbm.connect(settings.db_file)
    try:
        assert themes_store.themes_of_kb(conn, shared.id) == []
        new_acc = accounts_store.create_member_account(conn, username="new_member_wv", display_name="New Member", db_path=settings.db_file, now=500.0)
        row = conn.execute("SELECT effective_knowledge_type, worldview_updated_at FROM knowledge_bases WHERE id=?", (new_acc.kb_id,)).fetchone()
        assert row is not None
        assert (row["effective_knowledge_type"], row["worldview_updated_at"]) == ("real", 500.0)
    finally:
        conn.close()


def test_explain_document_worldview_all_five_reasons(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _insert_account(conn, 2, "alice")
        _insert_account(conn, 3, "bob")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, effective_knowledge_type, state, created_at, updated_at) VALUES (10, 10, 'Shared Real', 0, 1, NULL, 'real', 'real', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, knowledge_type, effective_knowledge_type, state, created_at, updated_at) VALUES (11, 11, 'Shared Fic', 0, 1, NULL, 'fictional', 'fictional', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, state, created_at, updated_at) VALUES (12, 12, 'Personal Real', 1, 1, 2, 'real', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, state, created_at, updated_at) VALUES (13, 13, 'Personal Fic', 1, 1, 3, 'fictional', 'active', 1, 1)")

        _insert_doc(conn, "s_real_unhinted", 10, worldview_hint=None)
        _insert_doc(conn, "s_real_mixed", 10, worldview_hint="mixed")
        _insert_doc(conn, "s_real_matched", 10, worldview_hint=None)
        themes_store.save_document_match(conn, document_id="s_real_matched", kb_id=10, theme_id=88, knowledge_type="fictional", score=0.75, now=1.0)
        _insert_doc(conn, "s_fic_unhinted", 11, worldview_hint=None)
        _insert_doc(conn, "s_fic_real_hint", 11, worldview_hint="real")
        _insert_doc(conn, "p_real_unhinted", 12, worldview_hint=None)
        _insert_doc(conn, "p_fic_unhinted", 13, worldview_hint=None)
        _insert_doc(conn, "p_fic_real_hint", 13, worldview_hint="real")
        _insert_doc(conn, "p_fic_fic_hint", 13, worldview_hint="fictional")
        _insert_doc(conn, "p_fic_mixed_hint", 13, worldview_hint="mixed")
        _insert_doc(conn, "p_fic_real_matched", 13, worldview_hint="real")
        themes_store.save_document_match(conn, document_id="p_fic_real_matched", kb_id=13, theme_id=88, knowledge_type="fictional", score=0.75, now=1.0)
        conn.commit()

        # 1. "real"
        assert worldview.explain_document_worldview(conn, 10, "s_real_unhinted") == ("real", "real")
        assert worldview.explain_document_worldview(conn, 12, "p_real_unhinted") == ("real", "real")
        assert worldview.explain_document_worldview(conn, 13, "p_fic_real_hint") == ("real", "real")
        # 2. "document_worldview_hint"
        assert worldview.explain_document_worldview(conn, 13, "p_fic_fic_hint") == ("fictional", "document_worldview_hint")
        assert worldview.explain_document_worldview(conn, 13, "p_fic_mixed_hint") == ("mixed", "document_worldview_hint")
        assert worldview.explain_document_worldview(conn, 10, "s_real_mixed") == ("mixed", "document_worldview_hint")
        # 3. "fictional_theme_match"
        assert worldview.explain_document_worldview(conn, 10, "s_real_matched") == ("fictional", "fictional_theme_match")
        assert worldview.explain_document_worldview(conn, 13, "p_fic_real_matched") == ("fictional", "fictional_theme_match")
        # 4. "unverified_personal_document"
        assert worldview.explain_document_worldview(conn, 13, "p_fic_unhinted") == ("fictional", "unverified_personal_document")
        # 5. "source_kb_fictional"
        assert worldview.explain_document_worldview(conn, 11, "s_fic_unhinted") == ("fictional", "source_kb_fictional")
        assert worldview.explain_document_worldview(conn, 11, "s_fic_real_hint") == ("fictional", "source_kb_fictional")

        with pytest.raises(KeyError):
            worldview.explain_document_worldview(conn, 9999, "s_real_unhinted")
        with pytest.raises(KeyError):
            worldview.explain_document_worldview(conn, 12, "missing_doc")
    finally:
        conn.close()


def test_set_document_worldview_hint_validation_and_w1_monotonicity(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _insert_account(conn, 2, "alice")
        _insert_account(conn, 3, "bob")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, state, created_at, updated_at) VALUES (12, 12, 'Alice Personal', 1, 1, 2, 'real', 'active', 1, 1)")
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, account_id, effective_knowledge_type, state, created_at, updated_at) VALUES (13, 13, 'Bob Personal', 1, 1, 3, 'real', 'active', 1, 1)")
        _insert_doc(conn, "a_doc_1", 12, worldview_hint=None)
        _insert_doc(conn, "a_doc_2", 12, worldview_hint=None)
        _insert_doc(conn, "b_doc_1", 13, worldview_hint=None)
        conn.commit()

        # Invalid hint values are rejected without mutating DB state.
        for bad_hint in ("invalid", "", "REAL", "fiction"):
            with pytest.raises(ValueError, match="invalid_worldview_hint"):
                dbm.set_document_worldview_hint(conn, "a_doc_1", bad_hint, kb_id=12)

        assert dbm.set_document_worldview_hint(conn, "missing_doc", "real") is False

        # Setting 'real' keeps a real personal KB at 'real'.
        assert dbm.set_document_worldview_hint(conn, "a_doc_1", "real", kb_id=12) is True
        assert worldview.effective_worldview(conn, 12) == "real"

        # Setting 'fictional' promotes personal KB monotonically to 'fictional'.
        assert dbm.set_document_worldview_hint(conn, "a_doc_2", "fictional", kb_id=12) is True
        assert worldview.effective_worldview(conn, 12) == "fictional"

        # Setting 'mixed' (with kb_id=None lookup) also promotes personal KB monotonically to 'fictional'.
        assert dbm.set_document_worldview_hint(conn, "b_doc_1", "mixed") is True
        assert worldview.effective_worldview(conn, 13) == "fictional"

        # Invariant W1: setting 'real' or clearing to None NEVER downgrades personal KB from 'fictional' back to 'real'.
        assert dbm.set_document_worldview_hint(conn, "a_doc_2", "real", kb_id=12) is True
        assert worldview.effective_worldview(conn, 12) == "fictional"
        assert worldview.explain_document_worldview(conn, 12, "a_doc_2") == ("real", "real")

        assert dbm.set_document_worldview_hint(conn, "a_doc_2", None, kb_id=12) is True
        assert worldview.effective_worldview(conn, 12) == "fictional"
        assert worldview.explain_document_worldview(conn, 12, "a_doc_2") == ("fictional", "unverified_personal_document")
    finally:
        conn.close()
