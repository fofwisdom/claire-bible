"""Unit tests for KB resolution, graph-only reset, graph-only extraction, bridge recovery, and CLI guards."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from claire import cli
from claire.core import ids
from claire.core.config import Settings
from claire.extract.provider import ExtractedEntity, ExtractedRelation, ExtractionResult, LineageCollector, MockProvider
from claire.ingest import extraction_store
from claire.ingest.pipeline import IngestReport, extract_resolve_store
from claire.ingest.service import IngestService
from claire.ontology import bridges
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store import layer_bridges, permalinks
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager, KnowledgeBaseNotFound
from claire.store.vectors import make_vector_store


def _make_settings(tmp_path: Path) -> Settings:
    """Create isolated test settings in a temporary directory."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="127.0.0.1:8765",
    )


def _insert_account(conn, account_id: int, username: str) -> None:
    """Insert one active account row for bridge tests."""
    conn.execute(
        "INSERT OR IGNORE INTO accounts (id, public_id, username, role, status, display_name, profile_public, created_at, updated_at) VALUES (?, ?, ?, 'member', 'active', ?, 1, 1.0, 1.0)",
        (account_id, 900 + account_id, username, username.title()),
    )


def test_resolve_cli_kb_and_get_kb_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify KB lookup by number, personal alias, internal ID, exact/partial label, and rejection of ambiguous or conflicting inputs."""
    settings = _make_settings(tmp_path)
    km = KnowledgeBaseManager(settings)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()

    shared_a = km.define_kb("Shared Alpha", knowledge_type="real")
    shared_b = km.define_kb("Shared Beta", knowledge_type="fictional")
    dup_one = km.define_kb("Shared Duplicate", knowledge_type="real")
    dup_two = km.define_kb("Shared Duplicate", knowledge_type="real")

    assert shared_a.number is not None
    ext_num_a = ids.format_public_id(shared_a.number)
    assert len(ext_num_a) == 18

    # External 18-digit KB number works in both resolve_cli_kb and get_kb.
    assert km.resolve_cli_kb(ext_num_a).id == shared_a.id
    assert km.get_kb(ext_num_a).id == shared_a.id

    # Personal alias and empty/None default to admin personal KB (id 0).
    assert km.resolve_cli_kb("personal").id == 0
    assert km.resolve_cli_kb("PERSONAL").id == 0
    assert km.resolve_cli_kb(None).id == 0
    assert km.resolve_cli_kb("  ").id == 0

    # Internal ID works as int and string.
    assert km.resolve_cli_kb(shared_b.id).id == shared_b.id
    assert km.resolve_cli_kb(str(shared_b.id)).id == shared_b.id

    # Exact case-insensitive label match works; partial match requires allow_partial_label=True.
    assert km.resolve_cli_kb("shared alpha").id == shared_a.id
    with pytest.raises(KnowledgeBaseNotFound):
        km.resolve_cli_kb("Alpha")
    assert km.resolve_cli_kb("Alpha", allow_partial_label=True).id == shared_a.id

    # Ambiguous exact or partial labels fail closed with KnowledgeBaseNotFound.
    with pytest.raises(KnowledgeBaseNotFound):
        km.resolve_cli_kb("Shared Duplicate")
    with pytest.raises(KnowledgeBaseNotFound):
        km.resolve_cli_kb("Shared", allow_partial_label=True)
    assert dup_one.id != dup_two.id

    # get_effective_settings rejects --kb and -t/--theme together and enforces strict_kb_match.
    monkeypatch.setattr("claire.cli.get_settings", lambda: settings)
    with pytest.raises(ValueError, match="Cannot specify both --kb and --theme/-t"):
        cli.get_effective_settings(argparse.Namespace(kb=ext_num_a, theme=str(shared_a.id), target=None, doc_id=None, token=None))

    eff_s, eff_kb = cli.get_effective_settings(argparse.Namespace(kb=ext_num_a, theme=None, target=None, doc_id=None, token=None), strict_kb_match=True)
    assert eff_kb is not None and eff_kb.id == shared_a.id
    assert getattr(eff_s, "kb_id", 0) == shared_a.id

    with pytest.raises(ValueError):
        cli.get_effective_settings(argparse.Namespace(kb="Alpha", theme=None, target=None, doc_id=None, token=None), strict_kb_match=True)


def test_inspect_and_reset_graph_only_preserves_content_and_other_kbs(tmp_path: Path) -> None:
    """Verify inspect_graph_reset_scope and reset_graph_only remove graph rows and keep summaries, details, renditions, permalinks, and other KBs."""
    settings = _make_settings(tmp_path)
    km = KnowledgeBaseManager(settings)
    shared_kb = km.define_kb("Target Real KB", knowledge_type="real")
    target_theme_kb = km.define_kb("Remote Lore KB", knowledge_type="fictional")

    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        _insert_account(conn, 2, "alice")
        theme_row = themes_store.create_theme(conn, label="Target Theme", knowledge_type="real")
        remote_theme_row = themes_store.create_theme(conn, label="Lore Theme", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=int(theme_row["id"]), kb_id=shared_kb.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=int(remote_theme_row["id"]), kb_id=target_theme_kb.id, source="admin")
        layer_bridges.create_subscription(conn, kb_id=shared_kb.id, target_theme_id=int(remote_theme_row["id"]), mode="active")
        layer_bridges.create_subscription(conn, kb_id=0, target_theme_id=int(theme_row["id"]), mode="active")

        # Seed personal KB (kb_id=0) rows that must stay intact.
        doc_p = Document(id="doc_p0", url="https://example.com/p0", canonical_url="https://example.com/p0", title="Personal Doc", raw_text="Personal body", source_type="web", content_hash="hp0", meta={"worldview_hint": "real", "resolution_log": [{"entity": "KeepMe"}]})
        dbm.insert_document(conn, doc_p, kb_id=0)
        ent_p = Entity(id="ent_p0", type="Tool", name="PersonalTool", sources=["doc_p0"], worldview="real")
        dbm.upsert_entity(conn, ent_p, kb_id=0, commit=False)

        # Seed target shared KB rows.
        doc_s = Document(
            id="doc_s1",
            url="https://example.com/s1",
            canonical_url="https://example.com/s1",
            title="Shared Doc",
            raw_text="Shared raw source body.",
            source_type="web",
            content_hash="hs1",
            meta={"resolution_log": [{"entity": "OldNode"}], "model_lineage": {"stages": [{"stage": "summarize", "final_model": "sum-m"}]}, "worldview_hint": "real"},
        )
        dbm.insert_document(conn, doc_s, kb_id=shared_kb.id)
        dbm.set_document_detail(conn, "doc_s1", "= Shared Title\n\nDetailed AsciiDoc body.", format="adoc", html="<p>Detailed HTML</p>", kb_id=shared_kb.id)
        conn.execute(
            "INSERT INTO document_renditions (document_id, kb_id, template, template_version, detail, detail_html, model_lineage, created_at, updated_at) VALUES (?, ?, 'concise', 'concise-v3', 'Concise body', '<p>Concise</p>', '{}', 1.0, 1.0)",
            ("doc_s1", shared_kb.id),
        )
        dbm.log_extraction(
            conn,
            document_id="doc_s1",
            provider="mock",
            model="old-model",
            prompt_version="extract-v11",
            raw_response=json.dumps({"summary": "Preserved summary text.", "entities": [], "relations": []}),
            kb_id=shared_kb.id,
        )
        ext_id = int(conn.execute("SELECT id FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1", ("doc_s1", shared_kb.id)).fetchone()[0])

        ent_s1 = Entity(id="ent_s1", type="Tool", name="AlphaCore", sources=["doc_s1"])
        ent_s2 = Entity(id="ent_s2", type="Org", name="AcmeLab", sources=["doc_s1"])
        dbm.upsert_entity(conn, ent_s1, kb_id=shared_kb.id, commit=False)
        dbm.upsert_entity(conn, ent_s2, kb_id=shared_kb.id, commit=False)
        dbm.upsert_relation(conn, Relation(source_id=ent_s1.id, target_id=ent_s2.id, type="authored_by", sources=["doc_s1"]), kb_id=shared_kb.id, commit=False)
        vstore = make_vector_store(conn, "brute", kb_id=shared_kb.id)
        vstore.put(ent_s1.id, [0.1] * 64, model="mock", embed_provider="mock")
        prop = dbm.upsert_proposition(conn, kb_id=shared_kb.id, subject_entity_id=ent_s1.id, predicate="uses", object_entity_id=ent_s2.id, commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=prop["id"], kb_id=shared_kb.id, document_id="doc_s1", extraction_id=ext_id, commit=False)
        dbm.log_proposal(conn, "entity_type", "Widget", "ctx", document_id="doc_s1", kb_id=shared_kb.id)

        doc_token = permalinks.ensure_document(conn, "doc_s1", shared_kb.id)
        ent_token = permalinks.ensure_entity(conn, ent_s1.id)
        assert ent_token is not None

        # Seed remote target entity for outbound bridge from shared_kb, plus inbound bridge from kb 0 into shared_kb.
        ent_remote = Entity(id="ent_rem1", type="Concept", name="Mythos", sources=[])
        dbm.upsert_entity(conn, ent_remote, kb_id=target_theme_kb.id, commit=False)
        layer_bridges.upsert_bridge(
            conn,
            source_kb_id=shared_kb.id,
            source_entity_id=ent_s1.id,
            source_document_id="doc_s1",
            target_theme_id=int(remote_theme_row["id"]),
            resolved_target_kb_id=target_theme_kb.id,
            resolved_target_entity_id=ent_remote.id,
            target_norm_name=ent_remote.norm_name,
            target_entity_type=ent_remote.type,
            bridge_kind=bridges.BridgeKind.ABOUT_WORK,
            origin="manual",
        )
        layer_bridges.upsert_bridge(
            conn,
            source_kb_id=shared_kb.id,
            source_entity_id=ent_s2.id,
            source_document_id="doc_s1",
            target_theme_id=int(remote_theme_row["id"]),
            resolved_target_kb_id=target_theme_kb.id,
            resolved_target_entity_id=ent_remote.id,
            target_norm_name=ent_remote.norm_name,
            target_entity_type=ent_remote.type,
            bridge_kind=bridges.BridgeKind.DISCUSSES_FICTIONAL,
            origin="ingest_grounded",
        )
        layer_bridges.upsert_suggestion(
            conn,
            source_kb_id=shared_kb.id,
            source_entity_id=ent_s1.id,
            source_document_id="doc_s1",
            target_theme_id=int(remote_theme_row["id"]),
            target_kb_id=target_theme_kb.id,
            target_entity_id=ent_remote.id,
            target_norm_name=ent_remote.norm_name,
            target_entity_type=ent_remote.type,
            proposed_bridge_kind=bridges.BridgeKind.ABOUT_WORK,
            score=0.9,
        )
        # Inbound bridge and pending inbound suggestion targeting shared_kb.
        layer_bridges.upsert_bridge(
            conn,
            source_kb_id=0,
            source_entity_id=ent_p.id,
            source_document_id="doc_p0",
            target_theme_id=int(theme_row["id"]),
            resolved_target_kb_id=shared_kb.id,
            resolved_target_entity_id=ent_s1.id,
            target_norm_name=ent_s1.norm_name,
            target_entity_type=ent_s1.type,
            bridge_kind=bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER,
            origin="manual",
        )
        layer_bridges.upsert_suggestion(
            conn,
            source_kb_id=0,
            source_entity_id=ent_p.id,
            source_document_id="doc_p0",
            target_theme_id=int(theme_row["id"]),
            target_kb_id=shared_kb.id,
            target_entity_id=ent_s1.id,
            target_norm_name=ent_s1.norm_name,
            target_entity_type=ent_s1.type,
            proposed_bridge_kind=bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER,
            score=0.8,
        )
        conn.commit()

        scope = dbm.inspect_graph_reset_scope(conn, shared_kb.id)
        assert scope["entities"] == 2
        assert scope["relations"] == 1
        assert scope["embeddings"] == 1
        assert scope["propositions"] == 2
        assert scope["proposition_evidence"] == 2
        assert scope["proposals"] == 1
        assert scope["outbound_bridges_total"] == 2
        assert scope["outbound_bridges_preserved"] == 1
        assert scope["outbound_bridges_ingest"] == 1
        assert scope["outbound_bridge_suggestions"] == 1
        assert scope["inbound_bridges"] == 1
        assert scope["inbound_bridge_suggestions"] == 1
        assert scope["extractions_preserved"] == 1
        assert scope["renditions_preserved"] == 1

        counts = dbm.reset_graph_only(conn, shared_kb.id)
        assert counts["entities"] == 2
        assert counts["relations"] == 1
        assert counts["embeddings"] == 1
        assert counts["propositions"] == 2
        assert counts["proposition_evidence"] == 2
        assert counts["proposals"] == 1
        assert counts["cross_layer_bridges"] == 2
        assert counts["cross_layer_bridge_suggestions"] == 1
        assert counts["resolution_logs_cleared"] == 1

        # Graph tables for shared_kb are empty.
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE kb_id=?", (shared_kb.id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM entities_fts WHERE entity_id IN (?, ?)", (ent_s1.id, ent_s2.id)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=?", (shared_kb.id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM embeddings WHERE kb_id=?", (shared_kb.id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=?", (shared_kb.id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM proposition_evidence WHERE kb_id=?", (shared_kb.id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM proposals WHERE kb_id=?", (shared_kb.id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridges WHERE source_kb_id=?", (shared_kb.id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridge_suggestions WHERE source_kb_id=?", (shared_kb.id,)).fetchone()[0] == 0

        # Preserved shared_kb data: extractions, detail/detail_html, renditions, permalinks, non-resolution meta keys.
        assert dbm.latest_extraction_summary(conn, "doc_s1", kb_id=shared_kb.id) == "Preserved summary text."
        saved_doc = dbm.get_document(conn, "doc_s1", kb_id=shared_kb.id)
        assert saved_doc is not None
        detail_row = conn.execute("SELECT detail, detail_html FROM documents WHERE id=? AND kb_id=?", ("doc_s1", shared_kb.id)).fetchone()
        assert detail_row is not None
        assert detail_row["detail"] == "= Shared Title\n\nDetailed AsciiDoc body."
        assert detail_row["detail_html"] == "<p>Detailed HTML</p>"
        assert "resolution_log" not in saved_doc.meta
        assert saved_doc.meta["model_lineage"]["stages"][0]["stage"] == "summarize"
        assert saved_doc.meta["worldview_hint"] == "real"
        assert conn.execute("SELECT COUNT(*) FROM document_renditions WHERE document_id=? AND kb_id=?", ("doc_s1", shared_kb.id)).fetchone()[0] == 1
        assert conn.execute("SELECT token FROM permalinks WHERE token=?", (doc_token,)).fetchone() is not None
        assert conn.execute("SELECT token FROM permalinks WHERE token=?", (ent_token,)).fetchone() is not None

        # Inbound bridge row (source_kb_id=0) and personal KB (kb_id=0) rows remain untouched.
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridges WHERE source_kb_id=0").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE kb_id=0").fetchone()[0] == 1
        p0_doc = dbm.get_document(conn, "doc_p0", kb_id=0)
        assert p0_doc is not None and "resolution_log" in p0_doc.meta
    finally:
        conn.close()


def test_extract_resolve_store_graph_only_preserves_summary_detail_lineage_and_skips_contributions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify extract_resolve_store(..., graph_only=True) skips summarize/render_detail/contributions and preserves prior summary and lineage."""
    settings = _make_settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        prior_lineage = {
            "stages": [
                {"stage": "extract_graph", "requested_provider": "mock", "requested_model": "old-extract", "requested_effort": "low", "final_provider": "mock", "final_model": "old-extract", "status": "ok", "calls": 1},
                {"stage": "summarize", "requested_provider": "mock", "requested_model": "kept-sum-model", "requested_effort": "medium", "final_provider": "mock", "final_model": "kept-sum-model", "status": "ok", "calls": 1},
                {"stage": "render_detail", "requested_provider": "mock", "requested_model": "kept-detail-model", "requested_effort": "high", "final_provider": "mock", "final_model": "kept-detail-model", "status": "ok", "calls": 1},
            ],
            "final_output_models": {
                "extract_graph": {"provider": "mock", "model": "old-extract"},
                "summarize": {"provider": "mock", "model": "kept-sum-model"},
                "render_detail": {"provider": "mock", "model": "kept-detail-model"},
            },
        }
        doc = Document(
            id="doc_graph_only_1",
            url="https://example.com/go1",
            canonical_url="https://example.com/go1",
            title="Graph Only Target",
            raw_text="GraphOnlyEngine integrates with StoreModule for knowledge extraction.",
            source_type="web",
            content_hash="h_go1",
            meta={"model_lineage": prior_lineage},
        )
        dbm.insert_document(conn, doc, kb_id=0)
        dbm.set_document_detail(conn, doc.id, "= Existing Detail\n\nMust remain untouched.", format="adoc", html="<p>Untouched HTML</p>", kb_id=0)
        dbm.log_extraction(
            conn,
            document_id=doc.id,
            provider="mock",
            model="old-extract",
            prompt_version="extract-v11",
            raw_response=json.dumps({"summary": "Preserved prior summary.", "entities": [], "relations": []}),
            kb_id=0,
        )
        conn.commit()

        class _TrackingProvider(MockProvider):
            model = "new-graph-model"

            def __init__(self) -> None:
                self._default_lineage = LineageCollector()
                self.extract_calls = 0
                self.summarize_calls = 0
                self.render_detail_calls = 0

            @property
            def lineage(self) -> LineageCollector:
                return self._default_lineage

            def slot_spec(self, slot: str):
                if slot == "summarize":
                    return ("mock", "separate-sum-model", "high")
                return ("mock", self.model, "low")

            def extract(self, doc: Document, ontology_block: str = "", **kwargs):
                self.extract_calls += 1
                self._default_lineage.record_stage(stage="extract_graph", requested_provider="mock", requested_model=self.model, requested_effort="low", final_provider="mock", final_model=self.model, status="ok")
                payload = {
                    "summary": "NEW MODEL SUMMARY THAT MUST NOT REPLACE PRIOR SUMMARY",
                    "key_claims": ["claim"],
                    "entities": [
                        {"name": "GraphOnlyEngine", "type": "Tool", "aliases": [], "observations": ["runs graph rebuild"]},
                        {"name": "StoreModule", "type": "Tool", "aliases": [], "observations": ["stores entities"]},
                    ],
                    "relations": [{"source": "GraphOnlyEngine", "target": "StoreModule", "type": "integrates_with"}],
                }
                return ExtractionResult(
                    summary=payload["summary"],
                    key_claims=payload["key_claims"],
                    entities=[
                        ExtractedEntity(name="GraphOnlyEngine", type="Tool", observations=["runs graph rebuild"]),
                        ExtractedEntity(name="StoreModule", type="Tool", observations=["stores entities"]),
                    ],
                    relations=[ExtractedRelation(source="GraphOnlyEngine", target="StoreModule", type="integrates_with")],
                    raw_response=json.dumps(payload),
                    model=self.model,
                    prompt_version="extract-v11",
                )

            def summarize_document(self, doc: Document, *, effort: str | None = None) -> str:
                self.summarize_calls += 1
                raise AssertionError("summarize_document must not be called when graph_only=True")

            def render_detail(self, doc: Document, format: str = "adoc", focus: str | None = None, *, template: str) -> str:
                self.render_detail_calls += 1
                raise AssertionError("render_detail must not be called when graph_only=True")

        contrib_rev_mock = MagicMock()
        auto_contrib_mock = MagicMock()
        monkeypatch.setattr(extraction_store, "start_contribution_revisions", contrib_rev_mock)
        monkeypatch.setattr(extraction_store, "auto_contribute_document", auto_contrib_mock)

        prov = _TrackingProvider()
        vstore = make_vector_store(conn, "brute", kb_id=0)
        report = IngestReport(document_id=doc.id)

        ok, err = extract_resolve_store(conn, prov, vstore, doc, report, kb_id=0, settings=settings, graph_only=True, is_revision=True, classify_watch=False)
        assert ok is True
        assert err is None
        assert prov.extract_calls == 1
        assert prov.summarize_calls == 0
        assert prov.render_detail_calls == 0
        assert report.detail_rendered is False
        assert report.detail_error is None
        contrib_rev_mock.assert_not_called()
        auto_contrib_mock.assert_not_called()

        # New extraction row keeps prior summary, and detail stays untouched.
        assert dbm.latest_extraction_summary(conn, doc.id, kb_id=0) == "Preserved prior summary."
        saved = dbm.get_document(conn, doc.id, kb_id=0)
        assert saved is not None
        detail_row = conn.execute("SELECT detail, detail_html FROM documents WHERE id=? AND kb_id=0", (doc.id,)).fetchone()
        assert detail_row is not None
        assert detail_row["detail"] == "= Existing Detail\n\nMust remain untouched."
        assert detail_row["detail_html"] == "<p>Untouched HTML</p>"

        # Model lineage preserves summarize/render_detail while updating extract_graph.
        lineage_meta = saved.meta["model_lineage"]
        stages_by_name = {s["stage"]: s for s in lineage_meta["stages"]}
        assert stages_by_name["summarize"]["final_model"] == "kept-sum-model"
        assert stages_by_name["render_detail"]["final_model"] == "kept-detail-model"
        assert stages_by_name["extract_graph"]["final_model"] == "new-graph-model"
        assert lineage_meta["final_output_models"]["summarize"]["model"] == "kept-sum-model"
        assert lineage_meta["final_output_models"]["render_detail"]["model"] == "kept-detail-model"
    finally:
        conn.close()


def test_layer_bridges_snapshot_restore_and_rebind_across_rebuild(tmp_path: Path) -> None:
    """Verify manual/accepted outbound bridge restore and inbound bridge rebinding (including stale->active and unmatched->stale)."""
    settings = _make_settings(tmp_path)
    km = KnowledgeBaseManager(settings)
    source_kb = km.define_kb("Source Shared KB", knowledge_type="real")
    remote_kb = km.define_kb("Remote Lore KB", knowledge_type="fictional")

    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        src_theme = themes_store.create_theme(conn, label="Source Theme", knowledge_type="real")
        rem_theme = themes_store.create_theme(conn, label="Remote Theme", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=int(src_theme["id"]), kb_id=source_kb.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=int(rem_theme["id"]), kb_id=remote_kb.id, source="admin")

        doc_src = Document(id="doc_src", url="https://example.com/src", canonical_url="https://example.com/src", title="Source", raw_text="body", source_type="web", content_hash="hsrc", meta={"worldview_hint": "real"})
        doc_p = Document(id="doc_p", url="https://example.com/p", canonical_url="https://example.com/p", title="Personal", raw_text="body", source_type="web", content_hash="hp", meta={"worldview_hint": "real"})
        dbm.insert_document(conn, doc_src, kb_id=source_kb.id)
        dbm.insert_document(conn, doc_p, kb_id=0)

        old_a = Entity(id="ent_old_a", type="Tool", name="WidgetA", sources=["doc_src"])
        old_b = Entity(id="ent_old_b", type="Tool", name="WidgetB", sources=["doc_src"])
        old_c = Entity(id="ent_old_c", type="Tool", name="WidgetC", sources=["doc_src"])
        ent_p = Entity(id="ent_pers", type="Tool", name="PersonalViewer", sources=["doc_p"], worldview="real")
        ent_rem = Entity(id="ent_rem", type="Concept", name="LoreObject", sources=[])
        for ent, kid in ((old_a, source_kb.id), (old_b, source_kb.id), (old_c, source_kb.id), (ent_p, 0), (ent_rem, remote_kb.id)):
            dbm.upsert_entity(conn, ent, kb_id=kid, commit=False)

        # Outbound bridges from source_kb: manual, suggestion_accepted, ingest_grounded, and rejected manual.
        layer_bridges.upsert_bridge(conn, source_kb_id=source_kb.id, source_entity_id=old_a.id, source_document_id="doc_src", target_theme_id=int(rem_theme["id"]), resolved_target_kb_id=remote_kb.id, resolved_target_entity_id=ent_rem.id, target_norm_name=ent_rem.norm_name, target_entity_type=ent_rem.type, bridge_kind=bridges.BridgeKind.ABOUT_WORK, origin="manual", status="active")
        layer_bridges.upsert_bridge(conn, source_kb_id=source_kb.id, source_entity_id=old_b.id, source_document_id="doc_src", target_theme_id=int(rem_theme["id"]), resolved_target_kb_id=remote_kb.id, resolved_target_entity_id=ent_rem.id, target_norm_name=ent_rem.norm_name, target_entity_type=ent_rem.type, bridge_kind=bridges.BridgeKind.ABOUT_WORK, origin="suggestion_accepted", status="active")
        layer_bridges.upsert_bridge(conn, source_kb_id=source_kb.id, source_entity_id=old_c.id, source_document_id="doc_src", target_theme_id=int(rem_theme["id"]), resolved_target_kb_id=remote_kb.id, resolved_target_entity_id=ent_rem.id, target_norm_name=ent_rem.norm_name, target_entity_type=ent_rem.type, bridge_kind=bridges.BridgeKind.ABOUT_WORK, origin="ingest_grounded", status="active")
        layer_bridges.upsert_bridge(conn, source_kb_id=source_kb.id, source_entity_id=old_a.id, source_document_id="doc_src", target_theme_id=int(rem_theme["id"]), resolved_target_kb_id=remote_kb.id, resolved_target_entity_id=ent_rem.id, target_norm_name=ent_rem.norm_name, target_entity_type=ent_rem.type, bridge_kind=bridges.BridgeKind.DISCUSSES_FICTIONAL, origin="manual", status="rejected")

        # Inbound bridges from kb 0 targeting old_a (active), old_b (stale), and old_c (active, missing after rebuild).
        in_a = layer_bridges.upsert_bridge(conn, source_kb_id=0, source_entity_id=ent_p.id, source_document_id="doc_p", target_theme_id=int(src_theme["id"]), resolved_target_kb_id=source_kb.id, resolved_target_entity_id=old_a.id, target_norm_name=old_a.norm_name, target_entity_type=old_a.type, bridge_kind=bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER, origin="manual", status="active")
        in_b = layer_bridges.upsert_bridge(conn, source_kb_id=0, source_entity_id=ent_p.id, source_document_id="doc_p", target_theme_id=int(src_theme["id"]), resolved_target_kb_id=source_kb.id, resolved_target_entity_id=old_b.id, target_norm_name=old_b.norm_name, target_entity_type=old_b.type, bridge_kind=bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER, origin="manual", status="stale")
        in_c = layer_bridges.upsert_bridge(conn, source_kb_id=0, source_entity_id=ent_p.id, source_document_id="doc_p", target_theme_id=int(src_theme["id"]), resolved_target_kb_id=source_kb.id, resolved_target_entity_id=old_c.id, target_norm_name=old_c.norm_name, target_entity_type=old_c.type, bridge_kind=bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER, origin="manual", status="active")
        layer_bridges.upsert_suggestion(conn, source_kb_id=0, source_entity_id=ent_p.id, source_document_id="doc_p", target_theme_id=int(src_theme["id"]), target_kb_id=source_kb.id, target_entity_id=old_a.id, target_norm_name=old_a.norm_name, target_entity_type=old_a.type, proposed_bridge_kind=bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER, score=0.85)
        conn.commit()

        snapshots = layer_bridges.snapshot_preserved_outbound_bridges(conn, source_kb.id)
        assert len(snapshots) == 2
        assert {s["origin"] for s in snapshots} == {"manual", "suggestion_accepted"}

        dbm.reset_graph_only(conn, source_kb.id)

        # Recreate WidgetA and WidgetB with new IDs; omit WidgetC.
        new_a = Entity(id="ent_new_a", type="Tool", name="WidgetA", sources=["doc_src"])
        new_b = Entity(id="ent_new_b", type="Tool", name="WidgetB", sources=["doc_src"])
        dbm.upsert_entity(conn, new_a, kb_id=source_kb.id, commit=False)
        dbm.upsert_entity(conn, new_b, kb_id=source_kb.id, commit=False)
        # Recreate ingest_grounded independently without conflict.
        layer_bridges.upsert_bridge(conn, source_kb_id=source_kb.id, source_entity_id=new_a.id, source_document_id="doc_src", target_theme_id=int(rem_theme["id"]), resolved_target_kb_id=remote_kb.id, resolved_target_entity_id=ent_rem.id, target_norm_name=ent_rem.norm_name, target_entity_type=ent_rem.type, bridge_kind=bridges.BridgeKind.DISCUSSES_FICTIONAL, origin="ingest_grounded", status="active")

        restored = layer_bridges.restore_preserved_outbound_bridges(conn, source_kb.id, snapshots)
        assert restored == {"restored": 2, "unmatched": 0, "refused": 0}
        out_rows = conn.execute("SELECT source_entity_id, origin FROM cross_layer_bridges WHERE source_kb_id=?", (source_kb.id,)).fetchall()
        assert {(r["source_entity_id"], r["origin"]) for r in out_rows} == {
            (new_a.id, "manual"),
            (new_b.id, "suggestion_accepted"),
            (new_a.id, "ingest_grounded"),
        }

        rebind = layer_bridges.rebind_inbound_bridges_for_target_kb(conn, source_kb.id)
        assert rebind == {"rebound": 2, "staled": 1, "suggestions_cleared": 1}

        row_a = layer_bridges.get_bridge(conn, in_a["id"])
        row_b = layer_bridges.get_bridge(conn, in_b["id"])
        row_c = layer_bridges.get_bridge(conn, in_c["id"])
        assert row_a is not None and row_a["resolved_target_entity_id"] == new_a.id and row_a["status"] == "active"
        assert row_b is not None and row_b["resolved_target_entity_id"] == new_b.id and row_b["status"] == "active"
        assert row_c is not None and row_c["resolved_target_entity_id"] is None and row_c["status"] == "stale"
        assert conn.execute("SELECT COUNT(*) FROM cross_layer_bridge_suggestions WHERE target_kb_id=?", (source_kb.id,)).fetchone()[0] == 0
    finally:
        conn.close()


def test_cmd_regenerate_fail_closed_guards_and_service_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Verify CLI and service fail-closed guards reject invalid flag combinations, missing KB, partial filters, and non-TTY apply without --yes."""
    settings = _make_settings(tmp_path)
    km = KnowledgeBaseManager(settings)
    shared = km.define_kb("Alpha Guard KB", knowledge_type="real")
    assert shared.number is not None
    ext_num = ids.format_public_id(shared.number)

    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        doc = Document(id="doc_guard_1", url="https://example.com/g1", canonical_url="https://example.com/g1", title="Guard Doc", raw_text="Guard text.", source_type="web", content_hash="hg1")
        dbm.insert_document(conn, doc, kb_id=shared.id)
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr("claire.cli.get_settings", lambda: settings)
    parser = cli.build_parser()

    def _run_args(argv: list[str]) -> tuple[int, str]:
        ns = parser.parse_args(["regenerate", *argv])
        capsys.readouterr()
        rc = cli.cmd_regenerate(ns)
        return rc, capsys.readouterr().out

    # 1. --reset-graph without explicit KB fails closed.
    rc, out = _run_args(["--graph-only", "--reset-graph"])
    assert rc == 1 and "--reset-graph requires an explicit --kb or -t/--theme" in out

    # 2. --reset-graph + --all-themes fails closed.
    rc, out = _run_args(["--kb", ext_num, "--graph-only", "--reset-graph", "--all-themes"])
    assert rc == 1 and "--all-themes" in out

    # 3. --reset-graph + single-doc or partial filters fail closed.
    for filter_argv in (
        ["doc_guard_1"],
        ["--token", "abcd1234efgh5678"],
        ["--doc-id", "doc_guard_1"],
        ["--corrupted"],
        ["--missing"],
        ["--tables"],
        ["--model", "mock"],
        ["--exclude-model", "mock"],
        ["--since", "2026-11-01"],
    ):
        rc, out = _run_args(["--kb", ext_num, "--graph-only", "--reset-graph", *filter_argv])
        assert rc == 1 and "single-document or partial filters" in out

    # 4. --reset-graph without graph/graph-only/all fails closed.
    rc, out = _run_args(["--kb", ext_num, "--reset-graph", "--summary"])
    assert rc == 1 and "--reset-graph requires --graph-only, --graph, or --all" in out

    # 5. --kb + -t/--theme fails closed.
    rc, out = _run_args(["--kb", ext_num, "-t", str(shared.id), "--graph-only"])
    assert rc == 1 and "Cannot specify both --kb and --theme/-t" in out

    # 6. --graph-only + incompatible flags fail closed.
    for bad_flag in (["--summary"], ["--detail"], ["--all"], ["--renditions"], ["--refetch"], ["--refetch-full"], ["-c", "summary"], ["-c", "detail"], ["-c", "all"], ["-c", "graph"], ["-c", "format"]):
        rc, out = _run_args(["--kb", ext_num, "--graph-only", *bad_flag])
        assert rc == 1 and "--graph-only cannot be combined" in out

    # 7. --reset-graph enforces strict KB label matching (rejects partial label).
    rc, out = _run_args(["--kb", "Alpha Guard", "--graph-only", "--reset-graph"])
    assert rc == 1 and "not found" in out

    # 8. Non-TTY --reset-graph --apply without --yes fails closed.
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
    rc, out = _run_args(["--kb", ext_num, "--graph-only", "--reset-graph", "--apply"])
    assert rc == 1 and "requires --yes" in out

    # 9. IngestService.regenerate_components direct API validation.
    svc = IngestService(km.get_settings_for_kb(shared.id, settings), kb_id=shared.id)
    with pytest.raises(ValueError, match="--graph-only cannot be combined"):
        svc.regenerate_components(graph_only=True, detail=True)
    with pytest.raises(ValueError, match="--reset-graph requires"):
        svc.regenerate_components(reset_graph=True, summary=True)
    with pytest.raises(ValueError, match="single-document or partial filters"):
        svc.regenerate_components(graph_only=True, reset_graph=True, doc_id="doc_guard_1")
