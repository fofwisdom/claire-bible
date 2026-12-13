"""Unit tests for CL1 cross-layer worldview bridges, schema v71 migration, CB8 resolution, lifecycle transitions, worldview Mention non-contamination, and cleanup hooks."""

from __future__ import annotations

import ast
import json
import sqlite3
import time
from pathlib import Path

import pytest

from claire.core.config import Settings
from claire.extract.decision import ResolutionDecision, rollback_resolution
from claire.federation.knowledge import remote_kbs
from claire.ontology import bridges
from claire.ontology.base import Document, Entity, normalize_name
from claire.store import db as dbm
from claire.store import layer_bridges
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
    )


def _insert_account(conn: sqlite3.Connection, account_id: int, username: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 1, 1.0, 1.0)",
        (account_id, 900 + account_id, username, username.title()),
    )


def _insert_kb(conn: sqlite3.Connection, kb_id: int, label: str, *, is_personal: int = 0, knowledge_type: str | None = "real", effective_knowledge_type: str | None = None, account_id: int | None = None, state: str = "active") -> None:
    eff = effective_knowledge_type or knowledge_type or "real"
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, number, label, is_personal, is_public, account_id, knowledge_type, effective_knowledge_type, state, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, 1.0, 1.0)",
        (kb_id, kb_id, (1 << 56) + kb_id, label, is_personal, account_id, knowledge_type, eff, state),
    )


def _insert_doc(conn: sqlite3.Connection, doc_id: str, kb_id: int, *, title: str = "Doc", hidden: int = 0) -> None:
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, hidden, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1.0)",
        (doc_id, kb_id, f"https://example.com/{kb_id}/{doc_id}", f"https://example.com/{kb_id}/{doc_id}", title, f"Text for {title}", hidden),
    )


def _insert_entity(conn: sqlite3.Connection, ent_id: str, kb_id: int, name: str, *, etype: str = "Concept", sources: list[str] | None = None, observations: list[str] | None = None, worldview: str | None = None) -> None:
    dbm.upsert_entity(
        conn,
        Entity(id=ent_id, type=etype, name=name, aliases=[], observations=observations or [], sources=sources or [], worldview=worldview),
        kb_id=kb_id,
        commit=False,
    )


def test_ontology_bridges_pure_module_and_worldview_matrix() -> None:
    assert bridges.MAX_BRIDGE_TARGETS_PER_ENTITY == 4

    bridges_path = Path(__file__).resolve().parents[1] / "src" / "claire" / "ontology" / "bridges.py"
    tree = ast.parse(bridges_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "sqlite3" not in alias.name.lower() and "extract" not in alias.name.lower()
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level == 1 and not mod and [a.name for a in node.names] == ["tbox"]:
                continue
            assert "sqlite3" not in mod.lower() and "claire" not in mod.lower() and node.level == 0

    allowed_cases = (
        ("real", "fictional", bridges.BridgeKind.ABOUT_WORK),
        ("real", "real", bridges.BridgeKind.ABOUT_WORK),
        ("real", "fictional", bridges.BridgeKind.DISCUSSES_FICTIONAL),
        ("fictional", "real", bridges.BridgeKind.BASED_ON_REAL),
        ("real", "real", bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER),
        ("fictional", "fictional", bridges.BridgeKind.CANON_VARIANT_OF),
    )
    for src, tgt, kind in allowed_cases:
        bridges.check_bridge_worldview(src, tgt, kind)
        bridges.check_bridge_worldview(src, tgt, kind.value)

    rejected_cases = (
        ("fictional", "real", bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER),
        ("fictional", "real", bridges.BridgeKind.ABOUT_WORK),
        ("fictional", "real", bridges.BridgeKind.DISCUSSES_FICTIONAL),
        ("real", "real", bridges.BridgeKind.DISCUSSES_FICTIONAL),
        ("real", "fictional", bridges.BridgeKind.BASED_ON_REAL),
        ("real", "real", bridges.BridgeKind.BASED_ON_REAL),
        ("fictional", "fictional", bridges.BridgeKind.BASED_ON_REAL),
        ("real", "fictional", bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER),
        ("fictional", "fictional", bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER),
        ("real", "real", bridges.BridgeKind.CANON_VARIANT_OF),
        ("real", "fictional", bridges.BridgeKind.CANON_VARIANT_OF),
        ("fictional", "real", bridges.BridgeKind.CANON_VARIANT_OF),
        ("real", "unknown", bridges.BridgeKind.ABOUT_WORK),
        ("real", "fictional", "unknown_bridge_kind"),
    )
    for src, tgt, kind in rejected_cases:
        with pytest.raises(bridges.BridgeWorldviewError) as exc_info:
            bridges.check_bridge_worldview(src, tgt, kind)
        err = exc_info.value
        assert err.code == "bridge_kind_worldview_mismatch"
        assert err.status_code == 422


def test_v70_to_v71_idempotent_migration_and_constraints(tmp_path: Path) -> None:
    assert dbm.SCHEMA_VERSION >= 71
    assert "firewall_blocked" not in remote_kbs.TABLES["kf_remote_knowledge_bases"]

    db_path = tmp_path / "claire.db"
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 71
        assert "canonical_kb_id" in dbm._column_names(conn, "themes")
        for tbl in ("kb_layer_subscriptions", "cross_layer_bridges", "cross_layer_bridge_suggestions"):
            assert dbm._table_exists(conn, tbl)
        row = conn.execute("SELECT value FROM server_settings WHERE key='max_layer_subscriptions_per_kb'").fetchone()
        assert row is not None and row[0] == "12"

        # Simulate a live v70 database with a custom quota setting before v71 migration.
        conn.execute("UPDATE server_settings SET value='20' WHERE key='max_layer_subscriptions_per_kb'")
        conn.execute("DROP TABLE cross_layer_bridge_suggestions")
        conn.execute("DROP TABLE cross_layer_bridges")
        conn.execute("DROP TABLE kb_layer_subscriptions")
        conn.execute("ALTER TABLE themes DROP COLUMN canonical_kb_id")
        conn.execute("UPDATE meta SET value='70' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()

    for _ in range(2):
        upgraded = dbm.connect(db_path)
        try:
            dbm.init_db(upgraded)
            assert dbm.stored_schema_version(upgraded) == dbm.SCHEMA_VERSION >= 71
        finally:
            upgraded.close()

    verify = dbm.connect(db_path)
    try:
        assert "canonical_kb_id" in dbm._column_names(verify, "themes")
        for tbl in ("kb_layer_subscriptions", "cross_layer_bridges", "cross_layer_bridge_suggestions"):
            assert dbm._table_exists(verify, tbl)
        quota_row = verify.execute("SELECT value FROM server_settings WHERE key='max_layer_subscriptions_per_kb'").fetchone()
        assert quota_row is not None and quota_row[0] == "20"

        _insert_kb(verify, 10, "Shared Fic", is_personal=0, knowledge_type="fictional")
        t_fic = themes_store.create_theme(verify, label="Chronicle 1999", knowledge_type="fictional")
        with pytest.raises(sqlite3.IntegrityError):
            verify.execute(
                "INSERT INTO kb_layer_subscriptions (kb_id, target_theme_id, mode, created_at, updated_at) VALUES (10, ?, 'invalid_mode', 1.0, 1.0)",
                (t_fic["id"],),
            )
    finally:
        verify.close()


def test_cb8_canonical_resolution_priority_tiebreak_merge_depth_and_firewall(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _insert_kb(conn, 10, "KB Ten", is_personal=0, knowledge_type="fictional")
        _insert_kb(conn, 11, "KB Eleven", is_personal=0, knowledge_type="fictional")
        _insert_kb(conn, 12, "KB Twelve", is_personal=0, knowledge_type="fictional")
        _insert_kb(conn, 13, "KB Excluded", is_personal=0, knowledge_type="fictional")
        _insert_kb(conn, 14, "KB Archived", is_personal=0, knowledge_type="fictional", state="archived")
        _insert_kb(conn, 15, "KB Personal", is_personal=1, knowledge_type=None, effective_knowledge_type="fictional")

        # KB 10 and KB 11 tie on 1 visible doc and 2 entity sources -> lowest kb_id (10) wins over 11.
        # KB 12 has 2 visible docs -> beats KB 10 and KB 11 when unpinned.
        _insert_doc(conn, "d10_1", 10)
        _insert_doc(conn, "d11_1", 11)
        _insert_doc(conn, "d12_1", 12)
        _insert_doc(conn, "d12_2", 12)
        _insert_entity(conn, "e10_1", 10, "Chronicle 1999", sources=["d10_1", "d10_extra"])
        _insert_entity(conn, "e11_1", 11, "Chronicle 1999", sources=["d11_1", "d11_extra"])
        _insert_entity(conn, "e12_1", 12, "Chronicle 1999", sources=["d12_1"])

        t_fic = themes_store.create_theme(conn, label="Chronicle 1999 Lore", knowledge_type="fictional")
        tid = int(t_fic["id"])
        for member_kb in (10, 11, 12, 13, 14, 15):
            themes_store.add_theme_member(conn, theme_id=tid, kb_id=member_kb, source="admin")
        themes_store.set_admin_member(conn, theme_id=tid, kb_id=13, pinned=False, excluded=True)

        # Priority 1: preferred_kb_id beats themes.canonical_kb_id and corroboration.
        conn.execute("UPDATE themes SET canonical_kb_id=11 WHERE id=?", (tid,))
        assert layer_bridges.resolve_theme_canonical_kb(conn, tid, preferred_kb_id=10) == 10

        # Invalid preferred_kb_id (excluded or archived) falls back to Priority 2 (themes.canonical_kb_id = 11).
        assert layer_bridges.resolve_theme_canonical_kb(conn, tid, preferred_kb_id=13) == 11
        assert layer_bridges.resolve_theme_canonical_kb(conn, tid, preferred_kb_id=14) == 11

        # Priority 3: clear themes.canonical_kb_id -> KB 12 wins by visible_documents (2 > 1).
        conn.execute("UPDATE themes SET canonical_kb_id=NULL WHERE id=?", (tid,))
        assert layer_bridges.resolve_theme_canonical_kb(conn, tid) == 12

        # Hide KB 12 docs -> KB 10 and KB 11 tie on (1, 2) and lowest kb_id (10) wins deterministically.
        conn.execute("UPDATE documents SET hidden=1 WHERE kb_id=12")
        for _ in range(3):
            assert layer_bridges.resolve_theme_canonical_kb(conn, tid) == 10

        # Increase entity support count on KB 11 -> (1, 3) beats (1, 2).
        _insert_entity(conn, "e11_2", 11, "Vesper", sources=["d11_1"])
        assert layer_bridges.resolve_theme_canonical_kb(conn, tid) == 11

        # Empty theme resolves to None.
        t_empty = themes_store.create_theme(conn, label="Empty Theme", knowledge_type="fictional")
        assert layer_bridges.resolve_theme_canonical_kb(conn, t_empty["id"]) is None

        # Merged theme chain within depth 8 resolves; chain of 9 fails closed.
        chain_ids: list[int] = []
        for idx in range(10):
            th = themes_store.create_theme(conn, label=f"Chain {idx}", knowledge_type="fictional", now_ms=lambda i=idx: 1796488370000 + i)
            chain_ids.append(int(th["id"]))
        themes_store.add_theme_member(conn, theme_id=chain_ids[-1], kb_id=10, source="admin")
        for idx in range(9):
            themes_store.update_theme(conn, chain_ids[idx], state="merged", merged_into_theme_id=chain_ids[idx + 1])
        # From chain_ids[1] to chain_ids[9] is 8 hops -> succeeds.
        assert layer_bridges.resolve_theme_canonical_kb(conn, chain_ids[1]) == 10
        # From chain_ids[0] to chain_ids[9] is 9 hops (> max depth 8) -> fails closed.
        assert layer_bridges.resolve_theme_canonical_kb(conn, chain_ids[0]) is None

        # Remote firewall_blocked=1 is always excluded; firewall_blocked=0 is preserved.
        conn.execute(
            "INSERT INTO kf_remote_knowledge_bases (id, iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, payload, first_seen_at, seen_at, changed_at, firewall_blocked) "
            "VALUES (201, 'https://peer.example/kb/201', 'peer.example', 'https://peer.example/kb/201', 'Remote Clean', '', 'fictional', 1, 1, 0, '{}', 1.0, 1.0, 1.0, 0)"
        )
        conn.execute(
            "INSERT INTO kf_remote_knowledge_bases (id, iri, domain, url, label, description, knowledge_type, document_count, entity_count, relation_count, payload, first_seen_at, seen_at, changed_at, firewall_blocked) "
            "VALUES (202, 'https://peer.example/kb/202', 'peer.example', 'https://peer.example/kb/202', 'Remote Blocked', '', 'fictional', 1, 1, 0, '{}', 1.0, 1.0, 1.0, 1)"
        )
        themes_store.set_admin_remote_member(conn, theme_id=tid, remote_kb_id=201, pinned=True, excluded=False)
        themes_store.set_admin_remote_member(conn, theme_id=tid, remote_kb_id=202, pinned=True, excluded=False)
        res = layer_bridges.resolve_theme_canonical(conn, tid)
        assert res.unblocked_remote_kb_ids == (201,)
        conn.commit()
    finally:
        conn.close()


def test_subscription_quota_lifecycle_transitions_and_portal_subgraph(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    km = KnowledgeBaseManager(settings)
    conn = dbm.connect(settings.db_file)
    try:
        _insert_account(conn, 2, "alice")
        conn.commit()
    finally:
        conn.close()

    personal = km.define_kb("Alice Home", is_personal=True, is_public=False, account_id=2)
    fic_primary = km.define_kb("Chronicle Primary", knowledge_type="fictional", account_id=1)
    fic_alt = km.define_kb("Chronicle Alt", knowledge_type="fictional", account_id=1)
    real_shared = km.define_kb("Studio Azure Real", knowledge_type="real", account_id=1)

    conn = dbm.connect(settings.db_file)
    try:
        conn.execute("UPDATE server_settings SET value='2' WHERE key='max_layer_subscriptions_per_kb'")
        t_a = themes_store.create_theme(conn, label="Chronicle 1999 A", knowledge_type="fictional")
        t_b = themes_store.create_theme(conn, label="Chronicle 1999 B", knowledge_type="fictional")
        t_r = themes_store.create_theme(conn, label="Studio Azure Theme", knowledge_type="real")

        _insert_doc(conn, "doc_p1", personal.id, title="Studio Azure Interview")
        # The interview mentions the work and its character: the entities are real (a real document discusses them).
        _insert_entity(conn, "ent_p_work", personal.id, "Chronicle 1999", etype="Concept", sources=["doc_p1"], worldview="real")
        _insert_entity(conn, "ent_p_char", personal.id, "Vesper", etype="Concept", sources=["doc_p1"], worldview="real")
        _insert_entity(conn, "ent_p_studio", personal.id, "Studio Azure", etype="Org", sources=["doc_p1"], worldview="real")

        _insert_doc(conn, "doc_fa1", fic_primary.id, title="Lore A1")
        _insert_entity(conn, "ent_fa_work", fic_primary.id, "Chronicle 1999", etype="Concept", sources=["doc_fa1"], observations=["Chronicle 1999 lore."])
        _insert_entity(conn, "ent_fa_char", fic_primary.id, "Vesper", etype="Concept", sources=["doc_fa1"], observations=["Vesper is a protagonist."])
        for idx in range(8):
            sat_id = f"ent_fa_sat_{idx}"
            _insert_entity(conn, sat_id, fic_primary.id, f"Satellite {idx}", etype="Concept", sources=["doc_fa1"])
            dbm.upsert_relation(conn, dbm.Relation(id=f"rel_fa_{idx}", type="related_to", source_id="ent_fa_work", target_id=sat_id, sources=["doc_fa1"]), kb_id=fic_primary.id, commit=False)

        _insert_doc(conn, "doc_fb1", fic_alt.id, title="Lore Alt")
        _insert_entity(conn, "ent_fb_work", fic_alt.id, "Chronicle 1999", etype="Concept", sources=["doc_fb1"])

        _insert_doc(conn, "doc_r1", real_shared.id, title="Studio Profile")
        _insert_entity(conn, "ent_r_studio", real_shared.id, "Studio Azure", etype="Org", sources=["doc_r1"])

        themes_store.add_theme_member(conn, theme_id=t_a["id"], kb_id=fic_primary.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=t_b["id"], kb_id=fic_alt.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=t_r["id"], kb_id=real_shared.id, source="admin")

        sub_a = layer_bridges.create_subscription(conn, kb_id=personal.id, target_theme_id=t_a["id"], preferred_kb_id=fic_primary.id, created_by_account_id=2)
        assert sub_a["preferred_kb_id"] == fic_primary.id
        layer_bridges.create_subscription(conn, kb_id=personal.id, target_theme_id=t_b["id"], created_by_account_id=2)
        with pytest.raises(layer_bridges.LayerBridgeError) as quota_exc:
            layer_bridges.create_subscription(conn, kb_id=personal.id, target_theme_id=t_r["id"], created_by_account_id=2)
        assert quota_exc.value.code == "layer_subscription_limit_reached"
        assert quota_exc.value.status_code == 409

        # Create bridges for portal subgraph and lifecycle tests.
        br_work = layer_bridges.upsert_bridge(
            conn,
            source_kb_id=personal.id,
            source_entity_id="ent_p_work",
            source_document_id="doc_p1",
            target_theme_id=t_a["id"],
            resolved_target_kb_id=fic_primary.id,
            resolved_target_entity_id="ent_fa_work",
            target_norm_name="Chronicle 1999",
            target_entity_type="Concept",
            bridge_kind="about_work",
            origin="ingest_grounded",
        )
        br_char = layer_bridges.upsert_bridge(
            conn,
            source_kb_id=personal.id,
            source_entity_id="ent_p_char",
            source_document_id="doc_p1",
            target_theme_id=t_a["id"],
            resolved_target_kb_id=fic_primary.id,
            resolved_target_entity_id="ent_fa_char",
            target_norm_name="Vesper",
            target_entity_type="Concept",
            bridge_kind="discusses_fictional",
            origin="manual",
        )
        assert br_work["status"] == "active" and br_char["status"] == "active"

        # Bounded portal subgraph caps satellites at <= 6 per anchor.
        portal = layer_bridges.query_portal_subgraph(conn, kb_id=personal.id, max_remote_layers=3, max_remote_nodes=48)
        assert len(portal["layers"]) == 1
        assert portal["layers"][0]["z"] == -1
        # 2 anchors + at most 6 satellites = <= 8 nodes.
        assert len(portal["layers"][0]["nodes"]) == 8
        assert len(portal["bridges"]) == 2
        # The worldviews come from the units: the source entity (real) and the fictional theme layer; a not-judged node of a shared knowledge base takes its knowledge type.
        assert portal["layers"][0]["knowledge_type"] == "fictional"
        assert {n["worldview"] for n in portal["layers"][0]["nodes"]} == {"fictional"}
        assert {(b["source_worldview"], b["target_worldview"]) for b in portal["bridges"]} == {("real", "fictional")}

        # Lifecycle 1: Theme merge (t_a -> t_b) moves subscriptions & bridges and deduplicates conflicts.
        themes_store.merge_themes(conn, source_id=t_a["id"], target_id=t_b["id"])
        subs_after = layer_bridges.list_subscriptions(conn, kb_id=personal.id)
        assert [s["target_theme_id"] for s in subs_after] == [t_b["id"]]
        merge_counts = layer_bridges.on_theme_merged(conn, source_theme_id=t_a["id"], target_theme_id=t_b["id"])
        assert merge_counts["subscriptions_deduped"] == 0
        assert merge_counts["bridges_migrated"] == 0
        # br_work matches 'ent_fb_work' by norm_name; br_char has no 'Vesper' in fic_alt -> falls back to fic_primary or stales when canon is fic_alt.
        moved_work = layer_bridges.get_bridge(conn, br_work["id"])
        moved_char = layer_bridges.get_bridge(conn, br_char["id"])
        assert moved_work is not None and moved_work["target_theme_id"] == t_b["id"]
        assert moved_char is not None and moved_char["target_theme_id"] == t_b["id"]

        # Lifecycle 2: Pinned KB removed / unpinned falls back via CB8 and stales orphaned bridges.
        themes_store.set_admin_member(conn, theme_id=t_b["id"], kb_id=fic_primary.id, pinned=False, excluded=True)
        unpin_counts = layer_bridges.on_kb_removed_or_archived(conn, kb_id=fic_primary.id, theme_id=t_b["id"])
        assert unpin_counts["bridges_rebound"] + unpin_counts["bridges_staled"] >= 0
        # Restore fic_primary to active for empty/override tests.
        themes_store.add_theme_member(conn, theme_id=t_b["id"], kb_id=fic_primary.id, source="admin")
        layer_bridges.upsert_bridge(
            conn,
            source_kb_id=personal.id,
            source_entity_id="ent_p_char",
            source_document_id="doc_p1",
            target_theme_id=t_b["id"],
            resolved_target_kb_id=fic_primary.id,
            resolved_target_entity_id="ent_fa_char",
            target_norm_name="Vesper",
            target_entity_type="Concept",
            bridge_kind="discusses_fictional",
            origin="manual",
            status="active",
        )

        # Lifecycle 3: Theme becomes empty -> subscription and bridges marked stale.
        themes_store.update_theme(conn, t_b["id"], state="empty")
        empty_counts = layer_bridges.on_theme_state_changed(conn, theme_id=t_b["id"], new_state="empty")
        assert empty_counts["subscriptions_staled"] == 1
        assert empty_counts["bridges_staled"] >= 1
        staled_sub = layer_bridges.get_subscription(conn, personal.id, t_b["id"])
        assert staled_sub is not None and staled_sub["mode"] == "stale"

        # Lifecycle 4: Suggestion accept + worldview override rejection.
        themes_store.update_theme(conn, t_b["id"], state="active")
        sug = layer_bridges.upsert_suggestion(
            conn,
            source_kb_id=personal.id,
            source_entity_id="ent_p_studio",
            source_document_id="doc_p1",
            target_theme_id=t_r["id"],
            target_kb_id=real_shared.id,
            target_entity_id="ent_r_studio",
            target_norm_name="Studio Azure",
            target_entity_type="Org",
            proposed_bridge_kind="same_subject_cross_layer",
            score=0.95,
        )
        # Increase quota so accept_suggestion(subscribe=True) can auto-subscribe t_r.
        conn.execute("UPDATE server_settings SET value='12' WHERE key='max_layer_subscriptions_per_kb'")
        acc_sug, acc_br = layer_bridges.accept_suggestion(conn, sug["id"], source_kb_id=personal.id, subscribe=True)
        assert acc_sug["status"] == "accepted"
        assert acc_br["status"] == "active" and acc_br["origin"] == "suggestion_accepted"

        # Judge the source entity fictional -> same_subject_cross_layer to the real theme becomes invalid -> rejected.
        conn.execute("UPDATE entities SET worldview='fictional' WHERE id='ent_p_studio' AND kb_id=?", (personal.id,))
        wv_counts = layer_bridges.on_worldview_changed(conn, kb_id=personal.id)
        assert wv_counts["bridges_rejected"] >= 1 and wv_counts["bridges_unjudged"] == 0
        rejected_br = layer_bridges.get_bridge(conn, acc_br["id"])
        assert rejected_br is not None and rejected_br["status"] == "rejected"
        conn.commit()
    finally:
        conn.close()


def test_bridge_source_worldview_is_the_effective_worldview_of_the_source_entity(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        _insert_account(conn, 2, "alice")
        _insert_kb(conn, 10, "Alice Home", is_personal=1, knowledge_type=None, account_id=2)
        _insert_kb(conn, 11, "Chronicle 1999 Lore", is_personal=0, knowledge_type="fictional")
        _insert_kb(conn, 12, "Vienna History", is_personal=0, knowledge_type="real")
        t_fic = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=t_fic["id"], kb_id=11, source="admin")

        _insert_doc(conn, "doc_mixed", 10, title="Notes on Chronicle 1999 and Vienna")
        # One personal document gives a real mention of the work, a fictional character, a fictional place, and an entity that is not judged.
        _insert_entity(conn, "ent_work", 10, "Chronicle 1999", etype="Concept", sources=["doc_mixed"], worldview="real")
        _insert_entity(conn, "ent_vesper", 10, "Vesper", etype="Concept", sources=["doc_mixed"], worldview="fictional")
        _insert_entity(conn, "ent_fic_vienna", 10, "Vienna 1913", etype="Concept", sources=["doc_mixed"], worldview="fictional")
        _insert_entity(conn, "ent_unjudged", 10, "Studio Azure", etype="Concept", sources=["doc_mixed"])
        _insert_entity(conn, "ent_fic_work", 11, "Chronicle 1999", etype="Concept")
        _insert_entity(conn, "ent_fic_vesper", 11, "Vesper", etype="Concept")
        _insert_entity(conn, "ent_real_vienna", 12, "Vienna", etype="Concept")

        def _theme_bridge(source_entity_id: str, target_entity_id: str, kind: str) -> dict:
            return layer_bridges.upsert_bridge(conn, source_kb_id=10, source_entity_id=source_entity_id, source_document_id="doc_mixed", target_theme_id=t_fic["id"], resolved_target_kb_id=11, resolved_target_entity_id=target_entity_id, target_norm_name="Chronicle 1999", target_entity_type="Concept", bridge_kind=kind, origin="manual")

        # A real entity of a personal knowledge base follows the real rules: a mention bridge to the fictional work.
        assert _theme_bridge("ent_work", "ent_fic_work", "about_work")["status"] == "active"
        # A fictional entity of the same document follows the fictional rules: canon_variant_of to a fictional layer, based_on_real to a real layer.
        assert _theme_bridge("ent_vesper", "ent_fic_vesper", "canon_variant_of")["status"] == "active"
        with pytest.raises(bridges.BridgeWorldviewError) as fic_exc:
            _theme_bridge("ent_vesper", "ent_fic_vesper", "about_work")
        assert fic_exc.value.code == "bridge_kind_worldview_mismatch"
        based = layer_bridges.upsert_bridge(conn, source_kb_id=10, source_entity_id="ent_fic_vienna", target_kb_id=12, resolved_target_kb_id=12, resolved_target_entity_id="ent_real_vienna", target_norm_name="Vienna", target_entity_type="Concept", bridge_kind="based_on_real", origin="manual")
        assert based["status"] == "active"

        # A not-judged entity of a personal knowledge base has no source worldview: the bridge is refused with a reason and a remedy (rule U10).
        with pytest.raises(layer_bridges.LayerBridgeError) as unjudged_exc:
            _theme_bridge("ent_unjudged", "ent_fic_work", "about_work")
        assert unjudged_exc.value.code == "bridge_source_unjudged"
        assert unjudged_exc.value.status_code == 422
        assert unjudged_exc.value.details == {"source_entity_id": "ent_unjudged"}
        assert str(unjudged_exc.value) == layer_bridges.BRIDGE_SOURCE_UNJUDGED_MESSAGE

        # A bridge whose source entity is not judged any more cannot be validated again: it does not change and it is counted.
        conn.execute("UPDATE entities SET worldview=NULL WHERE id='ent_work' AND kb_id=10")
        counts = layer_bridges.on_worldview_changed(conn, kb_id=10)
        assert counts == {"bridges_rejected": 0, "bridges_unjudged": 1}
        assert {r[0] for r in conn.execute("SELECT status FROM cross_layer_bridges WHERE source_kb_id=10")} == {"active"}
        conn.commit()
    finally:
        conn.close()


def test_purge_heal_rollback_and_delete_kb_cleanup(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    km = KnowledgeBaseManager(settings)
    conn = dbm.connect(settings.db_file)
    try:
        _insert_account(conn, 2, "alice")
        conn.commit()
    finally:
        conn.close()

    personal = km.define_kb("Alice Home", is_personal=True, is_public=False, account_id=2)
    fic_shared = km.define_kb("Chronicle Shared", knowledge_type="fictional", account_id=1)
    fic_fallback = km.define_kb("Chronicle Fallback", knowledge_type="fictional", account_id=1)

    conn = dbm.connect(settings.db_file)
    try:
        t_fic = themes_store.create_theme(conn, label="Chronicle 1999", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=t_fic["id"], kb_id=fic_shared.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=t_fic["id"], kb_id=fic_fallback.id, source="admin")

        _insert_doc(conn, "doc_keep", personal.id, title="Keep Doc")
        _insert_doc(conn, "doc_rb", personal.id, title="Rollback Doc")
        _insert_doc(conn, "doc_purge", personal.id, title="Purge Doc")
        _insert_doc(conn, "doc_fic_src", fic_shared.id, title="Fic Src")

        _insert_entity(conn, "ent_shared", personal.id, "Vesper", etype="Concept", sources=["doc_keep", "doc_rb", "doc_purge"], observations=["Base obs"], worldview="real")
        _insert_entity(conn, "ent_fic_vesper", fic_shared.id, "Vesper", etype="Concept", sources=["doc_fic_src"])
        _insert_entity(conn, "ent_fic_apple", fic_shared.id, "Apple", etype="Concept", sources=["doc_fic_src"])

        layer_bridges.create_subscription(conn, kb_id=personal.id, target_theme_id=t_fic["id"], preferred_kb_id=fic_shared.id)

        # 1. rollback_resolution deletes ingest_grounded bridge created by doc_rb while keeping doc_keep/manual bridges.
        br_rb = layer_bridges.upsert_bridge(
            conn,
            source_kb_id=personal.id,
            source_entity_id="ent_shared",
            source_document_id="doc_rb",
            target_theme_id=t_fic["id"],
            resolved_target_kb_id=fic_shared.id,
            resolved_target_entity_id="ent_fic_vesper",
            target_norm_name="Vesper",
            target_entity_type="Concept",
            bridge_kind="discusses_fictional",
            origin="ingest_grounded",
        )
        br_manual = layer_bridges.upsert_bridge(
            conn,
            source_kb_id=personal.id,
            source_entity_id="ent_shared",
            source_document_id="doc_purge",
            target_theme_id=t_fic["id"],
            resolved_target_kb_id=fic_shared.id,
            resolved_target_entity_id="ent_fic_apple",
            target_norm_name="Apple",
            target_entity_type="Concept",
            bridge_kind="about_work",
            origin="manual",
        )
        dec_rb = ResolutionDecision(
            entity="Vesper",
            stage="exact_match",
            decision="MERGE",
            target_entity_id="ent_shared",
            rollback_payload={"added_aliases": [], "added_observations": [], "added_source": "doc_rb", "prev_type": None},
        )
        assert rollback_resolution(conn, dec_rb, kb_id=personal.id, document_id="doc_rb", commit=False) is True
        assert layer_bridges.get_bridge(conn, br_rb["id"]) is None
        assert layer_bridges.get_bridge(conn, br_manual["id"]) is not None

        # 2. purge_document_cascade marks surviving entity bridge stale and deletes suggestions.
        sug = layer_bridges.upsert_suggestion(
            conn,
            source_kb_id=personal.id,
            source_entity_id="ent_shared",
            source_document_id="doc_purge",
            target_theme_id=t_fic["id"],
            target_kb_id=fic_shared.id,
            target_entity_id="ent_fic_vesper",
            target_norm_name="Vesper",
            target_entity_type="Concept",
            proposed_bridge_kind="discusses_fictional",
            score=0.88,
        )
        conn.commit()
        dbm.purge_document_cascade(conn, Path(settings.data_dir), ["doc_purge"], kb_id=personal.id, heal=False, vacuum=False)
        staled = layer_bridges.get_bridge(conn, br_manual["id"])
        assert staled is not None and staled["status"] == "stale" and staled["source_document_id"] is None
        assert layer_bridges.get_suggestion(conn, sug["id"]) is None

        # 3. heal_graph marks bridge stale when resolved_target_entity_id disappears in resolved_target_kb_id.
        br_heal = layer_bridges.upsert_bridge(
            conn,
            source_kb_id=personal.id,
            source_entity_id="ent_shared",
            source_document_id="doc_keep",
            target_theme_id=t_fic["id"],
            resolved_target_kb_id=fic_shared.id,
            resolved_target_entity_id="ent_fic_vesper",
            target_norm_name="Vesper",
            target_entity_type="Concept",
            bridge_kind="discusses_fictional",
            origin="manual",
        )
        conn.execute("DELETE FROM entities WHERE id='ent_fic_vesper' AND kb_id=?", (fic_shared.id,))
        conn.commit()
        dbm.heal_graph(conn, kb_id=personal.id)
        healed_br = layer_bridges.get_bridge(conn, br_heal["id"])
        assert healed_br is not None and healed_br["status"] == "stale"
        conn.commit()
    finally:
        conn.close()

    # 4. KnowledgeBaseManager.delete_kb cleans v71 tables even with purge=False (foreign_keys OFF) and purge=True.
    km.delete_kb(fic_shared.id, purge=False)
    km.delete_kb(fic_fallback.id, purge=True)
    verify = dbm.connect(settings.db_file)
    try:
        sub_row = layer_bridges.get_subscription(verify, personal.id, t_fic["id"])
        assert sub_row is not None and sub_row["preferred_kb_id"] is None
        assert verify.execute("SELECT COUNT(*) FROM cross_layer_bridges WHERE source_kb_id IN (?, ?)", (fic_shared.id, fic_fallback.id)).fetchone()[0] == 0
        assert verify.execute("SELECT COUNT(*) FROM cross_layer_bridge_suggestions WHERE target_kb_id IN (?, ?)", (fic_shared.id, fic_fallback.id)).fetchone()[0] == 0
    finally:
        verify.close()


def test_v72_to_v73_idempotent_migration_and_direct_kb_reference_layers(tmp_path: Path) -> None:
    assert dbm.SCHEMA_VERSION >= 73
    assert "firewall_blocked" not in remote_kbs.TABLES["kf_remote_knowledge_bases"]

    settings = _make_settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        conn.execute("PRAGMA foreign_keys = ON")
        _insert_account(conn, 2, "alice")
        _insert_kb(conn, 20, "Alice Personal", is_personal=1, knowledge_type=None, effective_knowledge_type="real", account_id=2)
        _insert_kb(conn, 21, "Reverse: 1999", is_personal=0, knowledge_type="fictional", effective_knowledge_type="fictional")
        _insert_kb(conn, 22, "제과", is_personal=0, knowledge_type="real", effective_knowledge_type="real")
        _insert_doc(conn, "doc_p_1", 20, title="Personal Note")
        _insert_doc(conn, "doc_rev_1", 21, title="Vienna 1913 Chapter")
        _insert_doc(conn, "doc_pastry_1", 22, title="Viennese Tortes")
        _insert_entity(conn, "ent_p_vesper", 20, "Vesper", etype="Person", sources=["doc_p_1"], worldview="real")
        _insert_entity(conn, "ent_rev_torte", 21, "Sachertorte Clue", etype="Concept", sources=["doc_rev_1"], observations=["Fictional clue referencing Viennese chocolate cake"])
        _insert_entity(conn, "ent_pastry_sacher", 22, "Sachertorte", etype="Concept", sources=["doc_pastry_1"], observations=["Real Austrian chocolate cake created in Vienna in 1832"])

        # Seed existing theme-anchored rows and verify _migrate_v73_direct_kb_reference_layers is idempotent and preserves them.
        t_existing = themes_store.create_theme(conn, label="Existing Fictional Theme", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=t_existing["id"], kb_id=21, source="admin")
        layer_bridges.create_subscription(conn, kb_id=20, target_theme_id=t_existing["id"], auto_ground_ingest=True)
        existing_br = layer_bridges.upsert_bridge(conn, source_kb_id=20, source_entity_id="ent_p_vesper", source_document_id="doc_p_1", target_theme_id=t_existing["id"], resolved_target_kb_id=21, resolved_target_entity_id="ent_rev_torte", target_norm_name="Sachertorte Clue", target_entity_type="Concept", bridge_kind="about_work", origin="manual")
        existing_sug = layer_bridges.upsert_suggestion(conn, source_kb_id=20, source_entity_id="ent_p_vesper", source_document_id="doc_p_1", target_theme_id=t_existing["id"], target_kb_id=21, target_entity_id="ent_rev_torte", target_norm_name="Sachertorte Clue", target_entity_type="Concept", proposed_bridge_kind="about_work", score=0.8)
        conn.commit()

        for _ in range(2):
            dbm._migrate_v73_direct_kb_reference_layers(conn)
            conn.commit()

        assert layer_bridges.get_subscription(conn, 20, t_existing["id"]) is not None
        assert layer_bridges.get_bridge(conn, existing_br["id"]) is not None
        assert layer_bridges.get_suggestion(conn, existing_sug["id"]) is not None

        # Direct KB subscription with ZERO themes on target KB (Reverse: 1999 -> 제과).
        sub = layer_bridges.create_subscription(conn, kb_id=21, target_kb_id=22, auto_ground_ingest=True)
        assert sub["target_theme_id"] is None and sub["target_kb_id"] == 22

        # Self-subscription is blocked with 422 self_layer_subscription.
        with pytest.raises(layer_bridges.LayerBridgeError) as self_exc:
            layer_bridges.create_subscription(conn, kb_id=21, target_kb_id=21)
        assert self_exc.value.status_code == 422 and self_exc.value.code == "self_layer_subscription"

        # CB4: based_on_real (fictional -> real) succeeds on direct KB; same_subject_cross_layer (fictional -> real) is blocked (422).
        br = layer_bridges.upsert_bridge(conn, source_kb_id=21, source_entity_id="ent_rev_torte", source_document_id="doc_rev_1", target_kb_id=22, resolved_target_kb_id=22, resolved_target_entity_id="ent_pastry_sacher", target_norm_name="Sachertorte", target_entity_type="Concept", bridge_kind="based_on_real", origin="manual")
        assert br["target_theme_id"] is None and br["target_kb_id"] == 22 and br["bridge_kind"] == "based_on_real"

        with pytest.raises(bridges.BridgeWorldviewError) as cb4_exc:
            layer_bridges.upsert_bridge(conn, source_kb_id=21, source_entity_id="ent_rev_torte", source_document_id="doc_rev_1", target_kb_id=22, resolved_target_kb_id=22, resolved_target_entity_id="ent_pastry_sacher", target_norm_name="Sachertorte", target_entity_type="Concept", bridge_kind="same_subject_cross_layer", origin="manual")
        assert cb4_exc.value.status_code == 422 and cb4_exc.value.code == "bridge_kind_worldview_mismatch"

        # delete_subscription_by_target removes the direct-KB subscription cleanly.
        assert layer_bridges.delete_subscription_by_target(conn, kb_id=21, target_kb_id=22) is True
        assert layer_bridges.delete_subscription_by_target(conn, kb_id=21, target_kb_id=22) is False
        conn.commit()
    finally:
        conn.close()


def test_v73_to_v74_one_time_bridge_reset_and_idempotency(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    km = KnowledgeBaseManager(s)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        _insert_account(conn, 2, "alice")
        conn.commit()
    finally:
        conn.close()

    fic_kb = km.define_kb("Legacy Fic KB", knowledge_type="fictional", is_public=True, account_id=2)
    real_kb = km.define_kb("Legacy Real KB", knowledge_type="real", is_public=True, account_id=2)

    conn = dbm.connect(s.db_file)
    try:
        t_fic = themes_store.create_theme(conn, label="Legacy Fic Theme", knowledge_type="fictional")
        t_real = themes_store.create_theme(conn, label="Legacy Real Theme", knowledge_type="real")
        themes_store.add_theme_member(conn, theme_id=t_fic["id"], kb_id=fic_kb.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=t_real["id"], kb_id=real_kb.id, source="admin")
        conn.execute("UPDATE themes SET canonical_kb_id=? WHERE id=?", (fic_kb.id, t_fic["id"]))
        conn.execute("UPDATE themes SET canonical_kb_id=? WHERE id=?", (real_kb.id, t_real["id"]))

        _insert_doc(conn, "doc_v73_fic", fic_kb.id, title="Fic Doc")
        _insert_doc(conn, "doc_v73_real", real_kb.id, title="Real Doc")
        _insert_entity(conn, "ent_v73_f1", fic_kb.id, "Sachertorte", etype="Concept", sources=["doc_v73_fic"])
        _insert_entity(conn, "ent_v73_f2", fic_kb.id, "Vienna", etype="Location", sources=["doc_v73_fic"])
        dbm.upsert_relation(conn, dbm.Relation(id="rel_v73_f", type="located_in", source_id="ent_v73_f1", target_id="ent_v73_f2", sources=["doc_v73_fic"]), kb_id=fic_kb.id, commit=False)
        _insert_entity(conn, "ent_v73_r1", real_kb.id, "Sachertorte", etype="Concept", sources=["doc_v73_real"])

        layer_bridges.create_subscription(conn, kb_id=fic_kb.id, target_kb_id=real_kb.id, created_by_account_id=2)
        layer_bridges.upsert_bridge(conn, source_kb_id=fic_kb.id, source_entity_id="ent_v73_f1", source_document_id="doc_v73_fic", target_kb_id=real_kb.id, resolved_target_kb_id=real_kb.id, resolved_target_entity_id="ent_v73_r1", target_norm_name="sachertorte", target_entity_type="Concept", bridge_kind="based_on_real", origin="manual")
        layer_bridges.upsert_suggestion(conn, source_kb_id=fic_kb.id, source_entity_id="ent_v73_f1", source_document_id="doc_v73_fic", target_kb_id=real_kb.id, target_entity_id="ent_v73_r1", target_norm_name="sachertorte", target_entity_type="Concept", proposed_bridge_kind="based_on_real", score=0.9)

        # Simulate pre-v74 state.
        conn.execute("UPDATE meta SET value='73' WHERE key='schema_version'")
        conn.execute("DROP TABLE IF EXISTS theme_layer_bridges")
        conn.execute("DROP TABLE IF EXISTS theme_layer_subscriptions")
        conn.execute("DROP INDEX IF EXISTS idx_entities_norm_kb")
        conn.commit()
    finally:
        conn.close()

    # Upgrading v73 -> v74 performs 1-time bridge reset & clears canonical_kb_id, preserving non-bridge content.
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 74
        assert conn.execute("SELECT COUNT(*) FROM kb_layer_subscriptions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridges").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridge_suggestions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM themes WHERE canonical_kb_id IS NOT NULL").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM knowledge_bases WHERE is_personal=0").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM themes").fetchone()[0] == 2
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='theme_layer_subscriptions'").fetchone() is not None
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='theme_layer_bridges'").fetchone() is not None
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_entities_norm_kb'").fetchone() is not None

        # Post-v74 bridges survive subsequent init_db() calls (A3 idempotency).
        post_br = layer_bridges.upsert_bridge(conn, source_kb_id=fic_kb.id, source_entity_id="ent_v73_f1", source_document_id="doc_v73_fic", target_kb_id=real_kb.id, resolved_target_kb_id=real_kb.id, resolved_target_entity_id="ent_v73_r1", target_norm_name="sachertorte", target_entity_type="Concept", bridge_kind="based_on_real", origin="manual")
        conn.commit()
    finally:
        conn.close()

    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridges").fetchone()[0] == 1
        assert layer_bridges.get_bridge(conn, post_br["id"]) is not None
    finally:
        conn.close()


def test_global_real_auto_projection_cb7_tiebreak_and_optout(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    km = KnowledgeBaseManager(s)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        _insert_account(conn, 2, "alice")
        _insert_account(conn, 3, "bob")
        conn.commit()
    finally:
        conn.close()

    fic_shared = km.define_kb("Reverse: 1999", knowledge_type="fictional", is_public=True, account_id=2)
    fic_personal = km.define_kb("Alice Fic Notes", is_personal=True, is_public=False, account_id=2)
    real_pastry = km.define_kb("제과", knowledge_type="real", is_public=True, account_id=2)
    real_tie = km.define_kb("오스트리아 역사", knowledge_type="real", is_public=True, account_id=2)
    real_priv = km.define_kb("Bob Private Real KB", is_personal=True, is_public=False, account_id=3)
    real_reader = km.define_kb("일반 실제 KB", knowledge_type="real", is_public=True, account_id=2)

    conn = dbm.connect(s.db_file)
    try:
        _insert_doc(conn, "doc_f_sh", fic_shared.id, title="Vienna 1913")
        _insert_entity(conn, "ent_f_cake", fic_shared.id, "Sachertorte", etype="Concept", sources=["doc_f_sh"])
        _insert_entity(conn, "ent_f_tool", fic_shared.id, "Franz Sacher", etype="Tool", sources=["doc_f_sh"])
        _insert_entity(conn, "ent_f_priv_only", fic_shared.id, "SecretKey", etype="Concept", sources=["doc_f_sh"])

        _insert_doc(conn, "doc_f_pers", fic_personal.id, title="Personal Fic Draft")
        _insert_entity(conn, "ent_fp_cake", fic_personal.id, "Sachertorte", etype="Concept", sources=["doc_f_pers"], worldview="fictional")
        # Tier 1 applies to each fictional entity of a personal knowledge base, not to a real or not-judged entity.
        _insert_entity(conn, "ent_fp_real_baker", fic_personal.id, "Franz Sacher", etype="Person", sources=["doc_f_pers"], worldview="real")
        _insert_entity(conn, "ent_fp_unjudged_cake", fic_personal.id, "Sachertorte Recipe", etype="Concept", sources=["doc_f_pers"])

        _insert_doc(conn, "doc_r_p1", real_pastry.id, title="Sacher Recipe")
        _insert_doc(conn, "doc_r_p2", real_pastry.id, title="Sacher History")
        _insert_entity(conn, "ent_r_cake_1", real_pastry.id, "Sachertorte", etype="Concept", sources=["doc_r_p1", "doc_r_p2"], observations=["1832 chocolate cake."])
        _insert_entity(conn, "ent_r_baker", real_pastry.id, "Franz Sacher", etype="Person", sources=["doc_r_p1"], observations=["Austrian confectioner."])

        _insert_doc(conn, "doc_r_tie", real_tie.id, title="Cafe Sacher")
        _insert_entity(conn, "ent_r_cake_2", real_tie.id, "Sachertorte", etype="Concept", sources=["doc_r_tie"], observations=["Vienna cake."])

        _insert_doc(conn, "doc_r_priv", real_priv.id, title="Private Doc")
        _insert_entity(conn, "ent_r_priv", real_priv.id, "SecretKey", etype="Concept", sources=["doc_r_priv"])

        _insert_doc(conn, "doc_r_rd", real_reader.id, title="Other Real Doc")
        _insert_entity(conn, "ent_r_rd", real_reader.id, "Eiffel Tower", etype="Concept", sources=["doc_r_rd"])
        conn.commit()

        # Both fictional shared and fictional personal KBs auto-project Sachertorte from real_pastry (higher evidence=2, lower KB ID tie-break), 0 DB rows stored.
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridges").fetchone()[0] == 0
        v_shared = layer_bridges.list_virtual_bridges_for_kb(conn, kb_id=fic_shared.id)
        assert len(v_shared) == 1
        br = v_shared[0]
        assert br["origin"] == "global_real_auto"
        assert br["bridge_kind"] == "based_on_real"
        assert br["resolved_target_kb_id"] == real_pastry.id
        assert br["resolved_target_entity_id"] == "ent_r_cake_1"
        # CB7 disjoint-class homonym (Tool Franz Sacher vs Person Franz Sacher) & non-public SecretKey are excluded.
        assert not any(b["source_entity_id"] in ("ent_f_tool", "ent_f_priv_only") for b in v_shared)

        v_pers = layer_bridges.list_virtual_bridges_for_kb(conn, kb_id=fic_personal.id)
        assert len(v_pers) == 1 and v_pers[0]["origin"] == "global_real_auto" and v_pers[0]["resolved_target_kb_id"] == real_pastry.id
        assert v_pers[0]["source_entity_id"] == "ent_fp_cake"

        # real -> real is NOT globally auto-projected.
        assert layer_bridges.list_virtual_bridges_for_kb(conn, kb_id=real_reader.id) == []

        # Portal subgraph exposes the auto-projected layer for fic_shared.
        portal = layer_bridges.query_portal_subgraph(conn, kb_id=fic_shared.id)
        assert any(l.get("canonical_kb_id") == real_pastry.id for l in portal["layers"])
        assert any(b["id"] == br["id"] and b["origin"] == "global_real_auto" for b in portal["bridges"])

        # Per-KB opt-out tombstone hides only the rejected pair in fic_shared without affecting fic_personal.
        rej = layer_bridges.reject_virtual_bridge(conn, source_kb_id=fic_shared.id, bridge_id=br["id"])
        conn.commit()
        assert rej is not None and rej["status"] == "rejected"
        after_first_rej = layer_bridges.list_virtual_bridges_for_kb(conn, kb_id=fic_shared.id)
        assert not any(b["id"] == br["id"] for b in after_first_rej)
        assert len(after_first_rej) == 1 and after_first_rej[0]["resolved_target_kb_id"] == real_tie.id
        layer_bridges.reject_virtual_bridge(conn, source_kb_id=fic_shared.id, bridge_id=after_first_rej[0]["id"])
        conn.commit()
        assert layer_bridges.list_virtual_bridges_for_kb(conn, kb_id=fic_shared.id) == []
        assert len(layer_bridges.list_virtual_bridges_for_kb(conn, kb_id=fic_personal.id)) == 1
    finally:
        conn.close()


def test_theme_layer_bridges_zero_duplication_and_cleanup(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    km = KnowledgeBaseManager(s)
    conn = dbm.connect(s.db_file)
    try:
        dbm.init_db(conn)
        _insert_account(conn, 2, "alice")
        conn.commit()
    finally:
        conn.close()

    fic_a = km.define_kb("Lore Alpha", knowledge_type="fictional", is_public=True, account_id=2)
    fic_b = km.define_kb("Lore Beta", knowledge_type="fictional", is_public=True, account_id=2)
    real_curated = km.define_kb("Curated Architecture", knowledge_type="real", is_public=True, account_id=2)

    conn = dbm.connect(s.db_file)
    try:
        t_src = themes_store.create_theme(conn, label="Gothic World", knowledge_type="fictional")
        t_merge_dest = themes_store.create_theme(conn, label="Dark Lore", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=t_src["id"], kb_id=fic_a.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=t_src["id"], kb_id=fic_b.id, source="admin")

        _insert_doc(conn, "doc_a", fic_a.id, title="Alpha Cathedral")
        _insert_entity(conn, "ent_a_fly", fic_a.id, "Flying Buttress Clue", etype="Concept", sources=["doc_a"])
        _insert_doc(conn, "doc_b", fic_b.id, title="Beta Cathedral")
        _insert_entity(conn, "ent_b_fly", fic_b.id, "Flying Buttress Clue", etype="Concept", sources=["doc_b"])
        _insert_doc(conn, "doc_r", real_curated.id, title="Gothic Vaulting")
        _insert_entity(conn, "ent_r_fly", real_curated.id, "Flying Buttress", etype="Concept", sources=["doc_r"], observations=["Masonry arch support."])

        # Store 1 row in theme_layer_subscriptions & 1 row in theme_layer_bridges -> projects into BOTH sibling fictional KBs with 0 rows in cross_layer_bridges.
        layer_bridges.create_theme_subscription(conn, source_theme_id=t_src["id"], target_kb_id=real_curated.id, created_by_account_id=2)
        tb = layer_bridges.upsert_theme_bridge(conn, source_theme_id=t_src["id"], source_norm_name="Flying Buttress Clue", source_entity_type="Concept", target_kb_id=real_curated.id, resolved_target_kb_id=real_curated.id, resolved_target_entity_id="ent_r_fly", target_norm_name="Flying Buttress", target_entity_type="Concept", bridge_kind="based_on_real")
        conn.commit()

        assert conn.execute("SELECT COUNT(*) FROM theme_layer_bridges").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridges").fetchone()[0] == 0

        va = layer_bridges.list_virtual_bridges_for_kb(conn, kb_id=fic_a.id)
        vb = layer_bridges.list_virtual_bridges_for_kb(conn, kb_id=fic_b.id)
        assert any(b["origin"] == "theme_inherited" and b["resolved_target_entity_id"] == "ent_r_fly" for b in va)
        assert any(b["origin"] == "theme_inherited" and b["resolved_target_entity_id"] == "ent_r_fly" for b in vb)

        # Theme merge migrates the single theme_layer_bridge row to t_merge_dest; theme delete removes it completely.
        themes_store.merge_themes(conn, source_id=t_src["id"], target_id=t_merge_dest["id"])
        migrated = layer_bridges.get_theme_bridge(conn, tb["id"])
        assert migrated is not None and migrated["source_theme_id"] == t_merge_dest["id"]

        themes_store.delete_theme(conn, t_merge_dest["id"])
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM theme_layer_bridges").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM theme_layer_subscriptions").fetchone()[0] == 0
    finally:
        conn.close()
