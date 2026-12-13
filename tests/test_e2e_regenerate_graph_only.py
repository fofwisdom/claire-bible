"""End-to-end tests for CLI regenerate --graph-only --reset-graph across personal and shared KBs."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from claire import cli
from claire.core import ids
from claire.core.config import Settings, get_settings
from claire.extract.provider import ExtractedEntity, ExtractedRelation, ExtractionResult, LineageCollector, MockProvider
from claire.ontology import bridges
from claire.ontology.base import Document, Entity, Relation
from claire.store import db as dbm
from claire.store import layer_bridges, permalinks
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager


def _setup_e2e_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Settings, KnowledgeBaseManager]:
    """Configure an isolated SQLite database and settings for E2E CLI execution."""
    data_dir = tmp_path / "data"
    vault_dir = tmp_path / "vault"
    data_dir.mkdir(parents=True, exist_ok=True)
    vault_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"

    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    monkeypatch.setenv("CLAIRE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("CLAIRE_VAULT_DIR", str(vault_dir))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    monkeypatch.setenv("CLAIRE_ENVIRONMENT", "development")
    monkeypatch.setenv("CLAIRE_FQDN", "127.0.0.1:8765")
    get_settings.cache_clear()

    settings = Settings()
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    return settings, KnowledgeBaseManager(settings)


def test_e2e_regenerate_graph_only_reset_graph_shared_and_personal_kb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Verify dry-run preview, checkpoint creation, oldest-first rebuild, preservation, permalink revival, and bridge rebinding."""
    settings, km = _setup_e2e_env(tmp_path, monkeypatch)
    shared_kb = km.define_kb("Shared Systems", knowledge_type="real")
    remote_kb = km.define_kb("Remote Canon", knowledge_type="fictional")
    assert shared_kb.number is not None
    shared_ext_num = ids.format_public_id(shared_kb.number)

    conn = dbm.connect(settings.db_file)
    try:
        shared_theme = themes_store.create_theme(conn, label="Systems Theme", knowledge_type="real")
        remote_theme = themes_store.create_theme(conn, label="Canon Theme", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=int(shared_theme["id"]), kb_id=shared_kb.id, source="admin")
        themes_store.add_theme_member(conn, theme_id=int(remote_theme["id"]), kb_id=remote_kb.id, source="admin")
        layer_bridges.create_subscription(conn, kb_id=shared_kb.id, target_theme_id=int(remote_theme["id"]), mode="active")
        layer_bridges.create_subscription(conn, kb_id=0, target_theme_id=int(shared_theme["id"]), mode="active")

        # Seed personal KB (kb_id=0) document, entity, and relation that must remain untouched.
        doc_pers = Document(
            id="doc_pers_e2e",
            url="https://example.com/personal-note",
            canonical_url="https://example.com/personal-note",
            title="Personal Note",
            raw_text="Personal workspace reference.",
            source_type="web",
            content_hash="h_pers_1",
            fetched_at=1700000000.0,
            meta={"worldview_hint": "real"},
        )
        dbm.insert_document(conn, doc_pers, kb_id=0)
        ent_pers_a = Entity(id="ent_pers_a", type="Tool", name="PersonalEngine", sources=["doc_pers_e2e"], worldview="real")
        ent_pers_b = Entity(id="ent_pers_b", type="Org", name="PersonalOrg", sources=["doc_pers_e2e"], worldview="real")
        dbm.upsert_entity(conn, ent_pers_a, kb_id=0, commit=False)
        dbm.upsert_entity(conn, ent_pers_b, kb_id=0, commit=False)
        dbm.upsert_relation(conn, Relation(source_id=ent_pers_a.id, target_id=ent_pers_b.id, type="authored_by", sources=["doc_pers_e2e"]), kb_id=0, commit=False)

        # Seed two shared KB documents with distinct fetched_at timestamps (oldest-first rebuild verification).
        kept_lineage_old = {
            "stages": [
                {"stage": "summarize", "requested_provider": "mock", "requested_model": "kept-sum-old", "requested_effort": "medium", "final_provider": "mock", "final_model": "kept-sum-old", "status": "ok", "calls": 1},
                {"stage": "render_detail", "requested_provider": "mock", "requested_model": "kept-det-old", "requested_effort": "high", "final_provider": "mock", "final_model": "kept-det-old", "status": "ok", "calls": 1},
            ],
            "final_output_models": {
                "summarize": {"provider": "mock", "model": "kept-sum-old"},
                "render_detail": {"provider": "mock", "model": "kept-det-old"},
            },
        }
        doc_old = Document(
            id="doc_shared_old",
            url="https://example.com/shared/old",
            canonical_url="https://example.com/shared/old",
            title="Old Shared Article",
            raw_text="CoreRouter connects to StorageNode in legacy clusters.",
            source_type="web",
            content_hash="h_sh_old",
            fetched_at=1700000100.0,
            meta={"model_lineage": kept_lineage_old, "resolution_log": [{"entity": "PollutedOld"}], "worldview_hint": "real"},
        )
        doc_new = Document(
            id="doc_shared_new",
            url="https://example.com/shared/new",
            canonical_url="https://example.com/shared/new",
            title="New Shared Article",
            raw_text="CoreRouter integrates with TelemetryBus.",
            source_type="web",
            content_hash="h_sh_new",
            fetched_at=1700000200.0,
            meta={"resolution_log": [{"entity": "PollutedNew"}], "worldview_hint": "real"},
        )
        dbm.insert_document(conn, doc_old, kb_id=shared_kb.id)
        dbm.insert_document(conn, doc_new, kb_id=shared_kb.id)

        dbm.set_document_detail(conn, doc_old.id, "= Old Shared\n\nKept old AsciiDoc detail.", format="adoc", html="<p>Kept old HTML</p>", kb_id=shared_kb.id)
        dbm.set_document_detail(conn, doc_new.id, "= New Shared\n\nKept new AsciiDoc detail.", format="adoc", html="<p>Kept new HTML</p>", kb_id=shared_kb.id)
        conn.execute(
            "INSERT INTO document_renditions (document_id, kb_id, template, template_version, detail, detail_html, model_lineage, created_at, updated_at) VALUES (?, ?, 'concise', 'concise-v3', 'Concise kept text', '<p>Concise kept</p>', '{}', 1.0, 1.0)",
            (doc_old.id, shared_kb.id),
        )
        dbm.log_extraction(
            conn,
            document_id=doc_old.id,
            provider="mock",
            model="old-model",
            prompt_version="extract-v11",
            raw_response=json.dumps({"summary": "Kept summary for old doc.", "entities": [], "relations": []}),
            kb_id=shared_kb.id,
        )
        dbm.log_extraction(
            conn,
            document_id=doc_new.id,
            provider="mock",
            model="old-model",
            prompt_version="extract-v11",
            raw_response=json.dumps({"summary": "Kept summary for new doc.", "entities": [], "relations": []}),
            kb_id=shared_kb.id,
        )

        # Seed surviving entity (CoreRouter) and polluted entity (PollutedJunk), plus old relation/proposition.
        old_core = Entity(id="ent_old_core", type="Tool", name="CoreRouter", sources=[doc_old.id, doc_new.id])
        old_polluted = Entity(id="ent_old_polluted", type="Concept", name="PollutedJunk", sources=[doc_old.id])
        dbm.upsert_entity(conn, old_core, kb_id=shared_kb.id, commit=False)
        dbm.upsert_entity(conn, old_polluted, kb_id=shared_kb.id, commit=False)
        dbm.upsert_relation(conn, Relation(source_id=old_core.id, target_id=old_polluted.id, type="related_to", sources=[doc_old.id]), kb_id=shared_kb.id, commit=False)
        dbm.upsert_proposition(conn, kb_id=shared_kb.id, subject_entity_id=old_core.id, predicate="related_to", object_entity_id=old_polluted.id, commit=False)
        core_permalink_token = permalinks.ensure_entity(conn, old_core.id)
        assert core_permalink_token is not None

        # Seed remote target entity for outbound manual bridge from shared_kb, plus inbound bridge from personal KB.
        ent_remote = Entity(id="ent_rem_canon", type="Concept", name="CanonicalArc", sources=[])
        dbm.upsert_entity(conn, ent_remote, kb_id=remote_kb.id, commit=False)
        out_bridge = layer_bridges.upsert_bridge(
            conn,
            source_kb_id=shared_kb.id,
            source_entity_id=old_core.id,
            source_document_id=doc_old.id,
            target_theme_id=int(remote_theme["id"]),
            resolved_target_kb_id=remote_kb.id,
            resolved_target_entity_id=ent_remote.id,
            target_norm_name=ent_remote.norm_name,
            target_entity_type=ent_remote.type,
            bridge_kind=bridges.BridgeKind.ABOUT_WORK,
            origin="manual",
            status="active",
        )
        in_bridge = layer_bridges.upsert_bridge(
            conn,
            source_kb_id=0,
            source_entity_id=ent_pers_a.id,
            source_document_id=doc_pers.id,
            target_theme_id=int(shared_theme["id"]),
            resolved_target_kb_id=shared_kb.id,
            resolved_target_entity_id=old_core.id,
            target_norm_name=old_core.norm_name,
            target_entity_type=old_core.type,
            bridge_kind=bridges.BridgeKind.SAME_SUBJECT_CROSS_LAYER,
            origin="manual",
            status="active",
        )
        conn.commit()
    finally:
        conn.close()

    class _DeterministicGraphProvider(MockProvider):
        model = "fake-e2e-graph-model"

        def __init__(self) -> None:
            self._default_lineage = LineageCollector()
            self.extract_order: list[str] = []
            self.render_detail_calls = 0
            self.summarize_calls = 0

        @property
        def lineage(self) -> LineageCollector:
            return self._default_lineage

        def extract(self, doc: Document, ontology_block: str = "", **kwargs):
            self.extract_order.append(doc.id)
            self._default_lineage.record_stage(stage="extract_graph", requested_provider="mock", requested_model=self.model, requested_effort="medium", final_provider="mock", final_model=self.model, status="ok")
            if doc.id == "doc_shared_old":
                entities = [
                    ExtractedEntity(name="CoreRouter", type="Tool", observations=["routes cluster traffic"]),
                    ExtractedEntity(name="StorageNode", type="Tool", observations=["persists cluster blocks"]),
                ]
                relations = [ExtractedRelation(source="CoreRouter", target="StorageNode", type="integrates_with")]
            else:
                entities = [
                    ExtractedEntity(name="CoreRouter", type="Tool", observations=["routes telemetry"]),
                    ExtractedEntity(name="TelemetryBus", type="Tool", observations=["collects metrics"]),
                ]
                relations = [ExtractedRelation(source="CoreRouter", target="TelemetryBus", type="integrates_with")]
            raw_payload = {
                "summary": "NEW SUMMARY THAT MUST BE IGNORED",
                "key_claims": [str(doc.title or "")],
                "entities": [{"name": e.name, "type": e.type, "aliases": [], "observations": e.observations} for e in entities],
                "relations": [{"source": r.source, "target": r.target, "type": r.type} for r in relations],
            }
            return ExtractionResult(
                summary=raw_payload["summary"],
                key_claims=[str(doc.title or "")],
                entities=entities,
                relations=relations,
                raw_response=json.dumps(raw_payload),
                model=self.model,
                prompt_version="extract-v11",
            )

        def summarize_document(self, doc: Document, *, effort: str | None = None) -> str:
            self.summarize_calls += 1
            raise AssertionError("summarize_document must not run under --graph-only")

        def render_detail(self, doc: Document, format: str = "adoc", focus: str | None = None, *, template: str) -> str:
            self.render_detail_calls += 1
            raise AssertionError("render_detail must not run under --graph-only")

    fake_provider = _DeterministicGraphProvider()
    monkeypatch.setattr("claire.ingest.service.get_provider", lambda _s: fake_provider)
    monkeypatch.setattr("claire.cli.get_settings", lambda: settings)

    parser = cli.build_parser()

    # 1. Dry-run preview returns reset_scope and performs zero DB writes.
    capsys.readouterr()
    dry_args = parser.parse_args(["regenerate", "--kb", shared_ext_num, "--graph-only", "--reset-graph", "--json"])
    assert cli.cmd_regenerate(dry_args) == 0
    dry_res = json.loads(capsys.readouterr().out)
    assert dry_res["dry_run"] is True
    assert dry_res["graph_only"] is True
    assert dry_res["reset_graph"] is True
    assert dry_res["count"] == 2
    assert dry_res["reset_scope"]["entities"] == 2
    assert dry_res["reset_scope"]["outbound_bridges_preserved"] == 1
    assert dry_res["reset_scope"]["inbound_bridges"] == 1
    assert dry_res["reset_scope"]["extractions_preserved"] == 2
    assert dry_res["reset_scope"]["renditions_preserved"] == 1
    assert fake_provider.extract_order == []
    assert not (settings.data_dir / "backups").exists()

    # 2. Apply rebuild executes oldest-first, creates checkpoint, preserves content, revives permalink, and rebinds bridges.
    capsys.readouterr()
    apply_args = parser.parse_args(["regenerate", "--kb", shared_ext_num, "--graph-only", "--reset-graph", "--apply", "--yes", "--json"])
    assert cli.cmd_regenerate(apply_args) == 0
    apply_res = json.loads(capsys.readouterr().out)

    assert apply_res["dry_run"] is False
    assert apply_res["failed_count"] == 0
    assert apply_res["count"] == 2
    assert fake_provider.extract_order == ["doc_shared_old", "doc_shared_new"]
    assert fake_provider.render_detail_calls == 0
    assert fake_provider.summarize_calls == 0

    # Verify checkpoint DB file exists and is valid SQLite containing pre-reset rows.
    ckpt_path = Path(apply_res["checkpoint_path"])
    assert ckpt_path.is_file()
    ckpt_conn = sqlite3.connect(str(ckpt_path))
    try:
        assert ckpt_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        old_names = {r[0] for r in ckpt_conn.execute("SELECT name FROM entities WHERE kb_id=?", (shared_kb.id,)).fetchall()}
        assert "PollutedJunk" in old_names
    finally:
        ckpt_conn.close()

    conn = dbm.connect(settings.db_file)
    try:
        # Old polluted entities are gone; new entities, relations, and propositions exist.
        rebuilt_ents = dbm.all_entities(conn, kb_id=shared_kb.id)
        rebuilt_by_name = {e.name: e for e in rebuilt_ents}
        assert set(rebuilt_by_name) == {"CoreRouter", "StorageNode", "TelemetryBus"}
        assert "PollutedJunk" not in rebuilt_by_name
        new_core_id = rebuilt_by_name["CoreRouter"].id
        assert new_core_id != "ent_old_core"
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=?", (shared_kb.id,)).fetchone()[0] >= 2
        assert conn.execute("SELECT COUNT(*) FROM propositions WHERE kb_id=?", (shared_kb.id,)).fetchone()[0] >= 2

        # Stored summaries, detail, detail_html, renditions, and preserved model_lineage stay intact.
        assert dbm.latest_extraction_summary(conn, doc_old.id, kb_id=shared_kb.id) == "Kept summary for old doc."
        assert dbm.latest_extraction_summary(conn, doc_new.id, kb_id=shared_kb.id) == "Kept summary for new doc."
        saved_old = dbm.get_document(conn, doc_old.id, kb_id=shared_kb.id)
        assert saved_old is not None
        detail_old = conn.execute("SELECT detail, detail_html FROM documents WHERE id=? AND kb_id=?", (doc_old.id, shared_kb.id)).fetchone()
        detail_new = conn.execute("SELECT detail, detail_html FROM documents WHERE id=? AND kb_id=?", (doc_new.id, shared_kb.id)).fetchone()
        assert detail_old is not None and detail_old["detail"] == "= Old Shared\n\nKept old AsciiDoc detail." and detail_old["detail_html"] == "<p>Kept old HTML</p>"
        assert detail_new is not None and detail_new["detail"] == "= New Shared\n\nKept new AsciiDoc detail." and detail_new["detail_html"] == "<p>Kept new HTML</p>"
        assert {s["stage"]: s["final_model"] for s in saved_old.meta["model_lineage"]["stages"]}["summarize"] == "kept-sum-old"
        assert {s["stage"]: s["final_model"] for s in saved_old.meta["model_lineage"]["stages"]}["render_detail"] == "kept-det-old"
        rend_row = conn.execute("SELECT detail, detail_html FROM document_renditions WHERE document_id=? AND kb_id=?", (doc_old.id, shared_kb.id)).fetchone()
        assert rend_row is not None and rend_row["detail"] == "Concise kept text" and rend_row["detail_html"] == "<p>Concise kept</p>"

        # Entity /entity/<token> permalink is revived for surviving (type, norm_name).
        revived_token = permalinks.ensure_entity(conn, new_core_id)
        assert revived_token == core_permalink_token
        perm_row = conn.execute("SELECT target, gone_at FROM permalinks WHERE token=?", (core_permalink_token,)).fetchone()
        assert perm_row is not None and perm_row["target"] == new_core_id and perm_row["gone_at"] is None
        assert permalinks.entity_path(revived_token) == f"/entity/{core_permalink_token}"

        # Outbound manual bridge is restored onto new entity ID, and personal KB inbound bridge is rebound active.
        assert apply_res["bridges_restored"] == {"restored": 1, "unmatched": 0, "refused": 0}
        assert apply_res["inbound_bridges"] == {"rebound": 1, "staled": 0, "suggestions_cleared": 0}
        restored_out = conn.execute("SELECT id, source_entity_id, origin, status FROM cross_layer_bridges WHERE source_kb_id=?", (shared_kb.id,)).fetchone()
        assert restored_out is not None and restored_out["source_entity_id"] == new_core_id and restored_out["origin"] == "manual" and restored_out["status"] == "active"
        assert restored_out["id"] != out_bridge["id"]

        rebound_in = layer_bridges.get_bridge(conn, in_bridge["id"])
        assert rebound_in is not None and rebound_in["resolved_target_entity_id"] == new_core_id and rebound_in["status"] == "active"

        # Personal KB own entities and relations stay untouched.
        pers_ents = {e.id for e in dbm.all_entities(conn, kb_id=0)}
        assert pers_ents == {"ent_pers_a", "ent_pers_b"}
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=0").fetchone()[0] == 1
    finally:
        conn.close()


def test_e2e_regenerate_graph_only_reset_graph_partial_doc_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Verify a per-document extraction error continues the remaining batch documents and exits with code 1."""
    settings, km = _setup_e2e_env(tmp_path, monkeypatch)
    shared_kb = km.define_kb("Partial Fail Shared KB", knowledge_type="real")
    assert shared_kb.number is not None
    shared_ext_num = ids.format_public_id(shared_kb.number)

    conn = dbm.connect(settings.db_file)
    try:
        d1 = Document(id="doc_fail_first", url="https://example.com/pf1", canonical_url="https://example.com/pf1", title="First Fails", raw_text="First doc content.", source_type="web", content_hash="hpf1", fetched_at=1700000100.0)
        d2 = Document(id="doc_ok_second", url="https://example.com/pf2", canonical_url="https://example.com/pf2", title="Second Succeeds", raw_text="Second doc content.", source_type="web", content_hash="hpf2", fetched_at=1700000200.0)
        dbm.insert_document(conn, d1, kb_id=shared_kb.id)
        dbm.insert_document(conn, d2, kb_id=shared_kb.id)
        dbm.log_extraction(conn, document_id=d1.id, provider="mock", model="m1", prompt_version="extract-v11", raw_response=json.dumps({"summary": "First kept summary."}), kb_id=shared_kb.id)
        dbm.log_extraction(conn, document_id=d2.id, provider="mock", model="m1", prompt_version="extract-v11", raw_response=json.dumps({"summary": "Second kept summary."}), kb_id=shared_kb.id)
        conn.commit()
    finally:
        conn.close()

    class _PartialFailProvider(MockProvider):
        model = "fake-partial-model"

        def __init__(self) -> None:
            self.seen_ids: list[str] = []

        def extract(self, doc: Document, ontology_block: str = "", **kwargs):
            self.seen_ids.append(doc.id)
            if doc.id == "doc_fail_first":
                raise RuntimeError("simulated provider failure")
            entities = [ExtractedEntity(name="SurvivingTool", type="Tool", observations=["rebuilt after error"])]
            payload = {"summary": "IGNORED", "key_claims": [], "entities": [{"name": "SurvivingTool", "type": "Tool", "aliases": [], "observations": ["rebuilt after error"]}], "relations": []}
            return ExtractionResult(summary="IGNORED", key_claims=[], entities=entities, relations=[], raw_response=json.dumps(payload), model=self.model, prompt_version="extract-v11")

        def render_detail(self, doc: Document, format: str = "adoc", focus: str | None = None, *, template: str) -> str:
            raise AssertionError("render_detail must not run")

    prov = _PartialFailProvider()
    monkeypatch.setattr("claire.ingest.service.get_provider", lambda _s: prov)
    monkeypatch.setattr("claire.cli.get_settings", lambda: settings)

    parser = cli.build_parser()
    capsys.readouterr()
    args = parser.parse_args(["regenerate", "--kb", shared_ext_num, "--graph-only", "--reset-graph", "--apply", "--yes", "--json"])
    rc = cli.cmd_regenerate(args)
    res = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert prov.seen_ids == ["doc_fail_first", "doc_ok_second"]
    assert res["failed_count"] == 1
    assert len(res["errors"]) == 1
    assert res["errors"][0]["document_id"] == "doc_fail_first"

    conn = dbm.connect(settings.db_file)
    try:
        ent_names = [e.name for e in dbm.all_entities(conn, kb_id=shared_kb.id)]
        assert ent_names == ["SurvivingTool"]
        assert dbm.latest_extraction_summary(conn, "doc_ok_second", kb_id=shared_kb.id) == "Second kept summary."
    finally:
        conn.close()
