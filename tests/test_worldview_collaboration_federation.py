"""Deterministic unit & integration tests for Milestone M2.2: Collaboration Firewall, same_as vs based_on, and Knowledge Federation v3."""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from claire.collaboration import auto_contribution, contributions, reputation, worldview
from claire.extract.provider import MockProvider
from claire.federation import known_servers
from claire.federation.knowledge import actors, grants, handlers, journal, offers, remote_documents, remote_kbs, vocabulary
from claire.ontology.base import Document, normalize_name
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store import themes as themes_store
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.knowledge_federation_servers import KfWorld, fixture
from tests.test_contributions import _personal_document, no_llm, world  # noqa: F401

ANN, BEN, CHO = 2, 3, 4


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "66" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def _create_shared_kb(world_obj: Any, *, label: str, knowledge_type: str, headers: dict[str, str] | None = None, seed_entities: list[dict[str, str]] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"label": label, "knowledge_type": knowledge_type}
    if seed_entities is not None:
        payload["seed_entities"] = seed_entities
    resp = world_obj.client.post("/kb", json=payload, headers=headers or world_obj.ann)
    assert resp.status_code == 201, resp.text
    return resp.json()["knowledge_base"]


def _entity_props(conn: sqlite3.Connection, kb_id: int) -> dict[str, dict[str, Any]]:
    rows = conn.execute("SELECT name, props FROM entities WHERE kb_id=?", (int(kb_id),)).fetchall()
    return {str(r["name"]): json.loads(r["props"] or "{}") for r in rows}


def _extraction_payload(entities: list[dict[str, Any]], *, relations: list[dict[str, Any]] | None = None, top_same_as: dict[str, list[str]] | None = None, top_based_on: dict[str, list[str]] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "summary": "Synthetic chronicle for worldview testing.",
        "key_claims": ["Claim one."],
        "entities": entities,
        "relations": relations or [],
    }
    if top_same_as is not None:
        data["same_as"] = top_same_as
    if top_based_on is not None:
        data["based_on"] = top_based_on
    return data


def _insert_doc_with_extraction(conn: sqlite3.Connection, *, kb_id: int, doc_id: str, title: str, url: str, raw_response: dict[str, Any]) -> str:
    """One document with its stored extraction. The judgement of the document is in the extraction (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U6)."""
    now = time.time()
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, source_type, content_hash, partial, detail_format, seen, watch_enabled, pinned, hidden, fetched_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'web', ?, 0, 'adoc', 1, 0, 0, 0, ?)",
        (doc_id, int(kb_id), url, url, title, title, f"hash_{doc_id}", now),
    )
    conn.execute(
        "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock', 'extract-v10', ?, ?)",
        (int(kb_id), doc_id, json.dumps(raw_response, ensure_ascii=False), now),
    )
    return doc_id


# ---------------------------------------------------------------------------
# 1. same_as vs based_on separation & synthetic 갑 non-merge
# ---------------------------------------------------------------------------


def test_fictional_kb_stores_based_on_and_never_merges_via_same_as(world, no_llm) -> None:  # noqa: F811
    fic_kb = _create_shared_kb(world, label="Fictional Chronicles", knowledge_type="fictional")
    real_kb = _create_shared_kb(world, label="Historical Figures", knowledge_type="real")
    fic_id, real_id = int(fic_kb["id"]), int(real_kb["id"])

    conn = dbm.connect(world.settings.db_file)
    try:
        # Top-level and per-entity authority IDs with duplicates and >10 IDs to check cap at AUTHORITY_IDS_MAX = 10.
        many_ids = [f"wd:Q{900000 + i}" for i in range(12)]
        ext_a = _extraction_payload([{"name": "갑", "type": "Person", "aliases": [], "observations": ["Modeled on historical figure."], "same_as": ["wd:Q999999"], "based_on": many_ids}])
        ext_b = _extraction_payload(
            [{"name": "Historical Figure", "type": "Person", "aliases": ["Gap"], "observations": ["Real biography."]}],
            top_same_as={"Historical Figure": ["wd:Q999999", "invalid:foo"]},
        )
        _insert_doc_with_extraction(conn, kb_id=fic_id, doc_id="doc_fic_a", title="Chronicle of 갑", url="https://example.com/fiction/chronicle-gap", raw_response=ext_a)
        _insert_doc_with_extraction(conn, kb_id=fic_id, doc_id="doc_fic_b", title="Figure Bio", url="https://example.com/history/figure-bio", raw_response=ext_b)
        _insert_doc_with_extraction(conn, kb_id=real_id, doc_id="doc_real_a", title="Figure Bio", url="https://example.com/history/figure-bio", raw_response=ext_b)
        _insert_doc_with_extraction(
            conn,
            kb_id=real_id,
            doc_id="doc_real_b",
            title="Figure Alias Bio",
            url="https://example.com/history/figure-alias",
            raw_response=_extraction_payload(
                [{"name": "Real Alias", "type": "Person", "aliases": ["Gap"], "observations": ["Second real bio."]}],
                top_same_as={"Real Alias": ["wd:Q999999"]},
                top_based_on={"Real Alias": ["isbn:9780134685991"]},
            ),
        )
        conn.commit()

        provider = MockProvider()
        contributions.build_graph_from_extraction(conn, provider, world.settings, kb_id=fic_id, document_id="doc_fic_a")
        contributions.build_graph_from_extraction(conn, provider, world.settings, kb_id=fic_id, document_id="doc_fic_b")
        fic_props = _entity_props(conn, fic_id)
        # In fictional KB: 갑 and Historical Figure MUST NOT merge despite sharing wd:Q999999; and zero same_as stored.
        assert set(fic_props) == {"갑", "Historical Figure"}
        assert "same_as" not in fic_props["갑"] and "same_as" not in fic_props["Historical Figure"]
        assert len(fic_props["갑"]["based_on"]) == contributions.AUTHORITY_IDS_MAX
        assert fic_props["Historical Figure"]["based_on"] == ["wd:Q999999"]
        # Guarded helper always returns None in fictional KB.
        assert contributions._entity_with_authority_id(conn, fic_id, ["wd:Q999999"], etype="Person", names=["갑", "Gap"], entity_worldview=None) is None
        assert contributions._entity_with_authority_id(conn, fic_id, ["wd:Q999999"], etype="Person", names=["갑", "Gap"], entity_worldview="real") is None
        # Direct call to _add_authority_ids with same_as in fictional KB is a no-op.
        ent_gap = conn.execute("SELECT id FROM entities WHERE kb_id=? AND name='갑'", (fic_id,)).fetchone()[0]
        contributions._add_authority_ids(conn, fic_id, ent_gap, ["wd:Q7259"], prop_key="same_as")
        assert "same_as" not in _entity_props(conn, fic_id)["갑"]

        # In real KB: same_as merging stays active AND based_on is persisted without merging on based_on.
        contributions.build_graph_from_extraction(conn, provider, world.settings, kb_id=real_id, document_id="doc_real_a")
        # A not-judged entity in a ``real`` knowledge base is ``real`` (U9) and matches by the identifier; a ``fictional`` entity has no ``same_as`` (I2) and matches by no identifier.
        assert contributions._entity_with_authority_id(conn, real_id, ["wd:Q999999"], etype="Person", names=["Real Alias", "Gap"], entity_worldview=None) == "Historical Figure"
        assert contributions._entity_with_authority_id(conn, real_id, ["wd:Q999999"], etype="Person", names=["Real Alias", "Gap"], entity_worldview="fictional") is None
        contributions.build_graph_from_extraction(conn, provider, world.settings, kb_id=real_id, document_id="doc_real_b")
        real_props = _entity_props(conn, real_id)
        assert list(real_props) == ["Historical Figure"]
        assert real_props["Historical Figure"]["same_as"] == ["wd:Q999999"]
        assert real_props["Historical Figure"]["based_on"] == ["isbn:9780134685991"]
        assert no_llm == []
    finally:
        conn.close()


def test_copy_remote_document_separates_same_as_and_based_on_by_target_worldview(world) -> None:
    fic_kb = _create_shared_kb(world, label="Fic Target", knowledge_type="fictional")
    real_kb = _create_shared_kb(world, label="Real Target", knowledge_type="real")
    article = {
        "id": "https://remote.example/ap/kb/1/documents/1",
        "type": "Article",
        "name": "Remote Story",
        "content": "<p>Remote text.</p>",
        "url": "https://source.example/remote-story",
        vocabulary.ROOT: "https://remote.example/ap/kb/1/documents/1",
        vocabulary.CONTENT_HASH: "aa" * 32,
        "published": "2026-11-16T12:00:00Z",
        vocabulary.EXTRACTION_OF: {
            "type": ["Object", vocabulary.EXTRACTION],
            "summary": "Summary.",
            vocabulary.KEY_CLAIMS: [],
            vocabulary.ENTITIES: [
                {"name": "갑", "type": "Person", "norm_name": "갑", "aliases": [], "observations": ["Obs"], "sameAs": ["wd:Q999999"], "basedOn": ["wd:Q42"]},
            ],
            vocabulary.RELATIONS: [],
        },
    }
    conn = dbm.connect(world.settings.db_file)
    try:
        fic_doc = contributions.copy_remote_document(conn, article=article, sanitized_html="<p>Remote text.</p>", canonical_url="https://source.example/remote-story", credit=None, root=article["id"], target_kb_id=int(fic_kb["id"]), hidden=True)
        real_doc = contributions.copy_remote_document(conn, article=article, sanitized_html="<p>Remote text.</p>", canonical_url="https://source.example/remote-story", credit=None, root=article["id"], target_kb_id=int(real_kb["id"]), hidden=True)
        fic_raw = json.loads(conn.execute("SELECT raw_response FROM extractions WHERE document_id=?", (fic_doc,)).fetchone()[0])
        real_raw = json.loads(conn.execute("SELECT raw_response FROM extractions WHERE document_id=?", (real_doc,)).fetchone()[0])
        assert fic_raw["same_as"] == {}
        assert fic_raw["based_on"] == {"갑": ["wd:Q42", "wd:Q999999"]}
        assert real_raw["same_as"] == {"갑": ["wd:Q999999"]}
        assert real_raw["based_on"] == {"갑": ["wd:Q42"]}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 2. Unidirectional firewall across collaboration flows
# ---------------------------------------------------------------------------


# Stored extractions of personal documents with each kind of judgement (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 5).
_REAL_EXT = {"summary": "Summary.", "key_claims": [], "entities": [{"name": "갑", "type": "Person", "aliases": [], "worldview": "real", "observations": ["Obs."]}], "relations": []}
_FICTIONAL_EXT = {"summary": "Summary.", "key_claims": [], "entities": [{"name": "갑", "type": "Person", "aliases": [], "worldview": "fictional", "observations": [], "fictional_observations": ["Obs."]}], "relations": []}
_UNJUDGED_EXT = {"summary": "Summary.", "key_claims": [], "entities": [{"name": "갑", "type": "Person", "aliases": [], "observations": ["Obs."]}], "relations": []}
_MIXED_EXT = {"summary": "Summary.", "key_claims": [], "entities": [
    {"name": "을", "type": "Person", "aliases": [], "worldview": "real", "observations": ["A real fact."], "fictional_observations": ["A fact of the novel."]},
    {"name": "병", "type": "Person", "aliases": [], "worldview": "fictional", "observations": [], "fictional_observations": ["A character."]},
], "relations": []}


def test_firewall_projection_across_direct_theme_and_curation(world, no_llm) -> None:  # noqa: F811
    real_kb = _create_shared_kb(world, label="Real KB", knowledge_type="real")
    fic_kb = _create_shared_kb(world, label="Fictional KB", knowledge_type="fictional")
    real_id, fic_id = int(real_kb["id"]), int(fic_kb["id"])
    ben_personal = world.manager.personal_kb_for(BEN).id

    doc_real = _personal_document(world.settings, world.manager, BEN, "Real content " * 3, url="https://example.com/real", extraction=_REAL_EXT)
    doc_real_sub = _personal_document(world.settings, world.manager, BEN, "Real submit content " * 3, url="https://example.com/real-sub", extraction=_REAL_EXT)
    doc_fic = _personal_document(world.settings, world.manager, BEN, "Fictional content " * 3, url="https://example.com/fic", extraction=_FICTIONAL_EXT)
    doc_mixed = _personal_document(world.settings, world.manager, BEN, "Mixed content " * 3, url="https://example.com/mixed", extraction=_MIXED_EXT)
    doc_unjudged = _personal_document(world.settings, world.manager, BEN, "Unjudged content " * 3, url="https://example.com/unjudged", extraction=_UNJUDGED_EXT)
    doc_curated = _personal_document(world.settings, world.manager, BEN, "Curated content " * 3, url="https://example.com/curated", extraction=_MIXED_EXT)

    conn = dbm.connect(world.settings.db_file)
    try:
        # A personal knowledge base has no knowledge type (U1).
        assert worldview.kb_knowledge_type(conn, ben_personal) is None
        real_theme = themes_store.create_theme(conn, label="Real Theme", knowledge_type="real")
        fic_theme = themes_store.create_theme(conn, label="Fic Theme", knowledge_type="fictional")
        themes_store.add_theme_member(conn, theme_id=real_theme["id"], kb_id=real_id, source="admin", pinned=True)
        themes_store.add_theme_member(conn, theme_id=fic_theme["id"], kb_id=fic_id, source="admin", pinned=True)
        themes_store.update_theme(conn, real_theme["id"], state="active")
        themes_store.update_theme(conn, fic_theme["id"], state="active")
        conn.commit()

        # --- contribute_direct: personal -> shared (design Section 9, rows 1 and 2) ---
        c_rr = contributions.contribute_direct(conn, kb_id=real_id, source_kb_id=ben_personal, source_document_id=doc_real, contributor_account_id=BEN, approved=True)
        assert (c_rr["state"], c_rr["kept_statements"], c_rr["dropped_statements"]) == ("merging", 1, 0)
        # The projection keeps the real statements of a mixed document and drops the fictional ones.
        c_mr = contributions.contribute_direct(conn, kb_id=real_id, source_kb_id=ben_personal, source_document_id=doc_mixed, contributor_account_id=BEN, approved=True)
        assert (c_mr["kept_statements"], c_mr["dropped_statements"]) == (1, 2)
        # A fictional knowledge base takes each unit, also a unit that is not judged; no projection runs.
        for document, kept in ((doc_real, 1), (doc_fic, 1), (doc_unjudged, 1)):
            row = contributions.contribute_direct(conn, kb_id=fic_id, source_kb_id=ben_personal, source_document_id=document, contributor_account_id=BEN, approved=True)
            assert (row["state"], row["kept_statements"], row["dropped_statements"]) == ("merging", kept, 0)
        # A refusal of the projection has the status of the firewall error and the target knowledge type.
        for bad_doc, code in ((doc_fic, "worldview_no_real_statement"), (doc_unjudged, "worldview_unjudged")):
            with pytest.raises(contributions.ContributionError) as caught:
                contributions.contribute_direct(conn, kb_id=real_id, source_kb_id=ben_personal, source_document_id=bad_doc, contributor_account_id=BEN, approved=True)
            assert (caught.value.status, caught.value.code) == (403, code)
            assert caught.value.extra["target_worldview"] == "real"
        conn.commit()

        # --- submit_to_themes: each target skips a refused document with the code of the refusal ---
        sub_id = contributions.submit_to_themes(conn, account_id=BEN, is_admin=False, personal_kb_id=ben_personal, documents=[doc_fic, doc_unjudged], theme_id=real_theme["id"], origin=None)
        assert [item["skipped"] for item in kb_collab.submission_items(conn, sub_id)] == [[{"kb_id": real_id, "reason": "worldview_no_real_statement"}], [{"kb_id": real_id, "reason": "worldview_unjudged"}]]
        sub_rf = contributions.submit_to_themes(conn, account_id=BEN, is_admin=False, personal_kb_id=ben_personal, documents=[doc_real_sub], theme_id=fic_theme["id"], origin=None)
        assert kb_collab.submission_items(conn, sub_rf)[0]["skipped"] == []

        # --- curation_source & curate ---
        # Private personal KB -> 404 source_not_found
        conn.commit()
        world.manager.update_kb(ben_personal, is_public=False)
        with pytest.raises(contributions.ContributionError) as caught_priv:
            contributions.curation_source(conn, kb_id=real_id, source_kb_id=ben_personal)
        assert (caught_priv.value.status, caught_priv.value.code) == (404, "source_not_found")
        # Fictional shared KB -> real shared KB -> 403 worldview_firewall_blocked (design Section 9, row 4)
        with pytest.raises(contributions.ContributionError) as caught_cur:
            contributions.curation_source(conn, kb_id=real_id, source_kb_id=fic_id)
        assert (caught_cur.value.status, caught_cur.value.code) == (403, "worldview_firewall_blocked")
        # A public personal KB of the theme is a source of a real KB: it has no knowledge type, and the projection runs for each document in ``curate``.
        conn.commit()
        world.manager.update_kb(ben_personal, is_public=True)
        themes_store.add_theme_member(conn, theme_id=real_theme["id"], kb_id=ben_personal, source="admin", pinned=True)
        conn.commit()
        source = contributions.curation_source(conn, kb_id=real_id, source_kb_id=ben_personal)
        with pytest.raises(contributions.ContributionError) as caught_pcur:
            contributions.curate(conn, kb_id=real_id, source=source, document_id=doc_fic, curator_account_id=ANN)
        assert (caught_pcur.value.status, caught_pcur.value.code) == (403, "worldview_no_real_statement")
        curated = contributions.curate(conn, kb_id=real_id, source=source, document_id=doc_curated, curator_account_id=ANN)
        assert (curated["origin"], curated["kept_statements"], curated["dropped_statements"]) == ("curation", 1, 2)
        stored = json.loads(conn.execute("SELECT raw_response FROM extractions WHERE document_id=?", (curated["document_id"],)).fetchone()[0])
        assert [(e["name"], e["observations"], e["fictional_observations"]) for e in stored["entities"]] == [("을", ["A real fact."], [])]
        # Real shared KB -> fictional shared KB (when sharing no theme -> 409 source_not_in_theme, NOT 403!)
        with pytest.raises(contributions.ContributionError) as caught_rf_cur:
            contributions.curation_source(conn, kb_id=fic_id, source_kb_id=real_id)
        assert (caught_rf_cur.value.status, caught_rf_cur.value.code) == (409, "source_not_in_theme")
    finally:
        conn.close()


def test_start_revisions_freezes_incompatible_real_kb_contributions(world, no_llm) -> None:  # noqa: F811
    real_kb = _create_shared_kb(world, label="Real Target", knowledge_type="real")
    fic_kb = _create_shared_kb(world, label="Fic Target", knowledge_type="fictional")
    real_id, fic_id = int(real_kb["id"]), int(fic_kb["id"])
    ben_personal = world.manager.personal_kb_for(BEN).id
    ext = {"summary": "Summary.", "key_claims": [], "entities": [{"name": "Korea", "type": "Concept", "aliases": [], "worldview": "real", "observations": ["Obs."]}], "relations": []}
    doc_id = _personal_document(world.settings, world.manager, BEN, "Original real text " * 3, url="https://example.com/evolving", extraction=ext)

    conn = dbm.connect(world.settings.db_file)
    try:
        c_real = contributions.contribute_direct(conn, kb_id=real_id, source_kb_id=ben_personal, source_document_id=doc_id, contributor_account_id=BEN, approved=True)
        c_fic = contributions.contribute_direct(conn, kb_id=fic_id, source_kb_id=ben_personal, source_document_id=doc_id, contributor_account_id=BEN, approved=True)
        conn.commit()
    finally:
        conn.close()

    provider = MockProvider()

    def _merge() -> None:
        run_conn = dbm.connect(world.settings.db_file)
        try:
            contributions.run_pending_merge_jobs(run_conn, lambda _kb: provider, lambda _kb: world.settings)
        finally:
            run_conn.close()

    def _new_version(content_hash: str, extraction: dict[str, Any]) -> list[int]:
        """The root gets a new content and a new stored extraction (U6), and the revisions start."""
        conn = dbm.connect(world.settings.db_file)
        try:
            conn.execute("UPDATE documents SET content_hash=? WHERE id=? AND kb_id=?", (content_hash, doc_id, ben_personal))
            conn.execute("INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock', 'test', ?, ?)", (ben_personal, doc_id, json.dumps(extraction), time.time()))
            conn.commit()
            return contributions.start_revisions(conn, Path(world.settings.data_dir), root_kb_id=ben_personal, root_document_id=doc_id)
        finally:
            conn.close()

    def _frozen() -> tuple[int, int]:
        conn = dbm.connect_existing(world.settings.db_file, readonly=True)
        try:
            real_row, fic_row = kb_collab.get_contribution(conn, c_real["public_id"]), kb_collab.get_contribution(conn, c_fic["public_id"])
            assert real_row is not None and fic_row is not None
            return int(real_row["updates_frozen"]), int(fic_row["updates_frozen"])
        finally:
            conn.close()

    _merge()
    # A version that is not judged: the real KB copy gets no revision and its updates stay on (the remedy is a judgement of the root); the fictional KB copy takes it.
    unjudged = {**ext, "entities": [{k: v for k, v in e.items() if k != "worldview"} for e in ext["entities"]]}
    assert len(_new_version("new_hash_v2", unjudged)) == 1
    assert _frozen() == (0, 0)
    _merge()
    # A version with fictional statements only: the real KB copy freezes instead of revising; the fictional KB copy gets a revision merge job.
    fictional = {**ext, "entities": [{"name": "Korea", "type": "Concept", "aliases": [], "worldview": "fictional", "observations": [], "fictional_observations": ["Obs."]}]}
    assert len(_new_version("new_hash_v3", fictional)) == 1
    assert _frozen() == (1, 0)
    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        mod_reasons = [r["reason"] for r in kb_collab.list_moderation_log(conn, real_id) if r["action"] == "contribution_stop_updates"]
        assert mod_reasons == ["wrong_knowledge_type"]
        assert [r["state"] for r in kb_collab.list_revisions(conn, c_real["public_id"])] == []
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 3. auto_contribution & reputation
# ---------------------------------------------------------------------------


def test_auto_contribution_and_reputation_worldview_guards(world) -> None:
    ann_personal = world.manager.personal_kb_for(ANN).id
    conn_seed = dbm.connect(world.settings.db_file)
    try:
        for idx, name in enumerate(("Korea", "Seoul", "Busan", "Dragon", "Castle", "Wizard")):
            conn_seed.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', '[]', 1.0, 1.0) ON CONFLICT(id) DO NOTHING",
                (f"ent_seed_ann_{idx}", ann_personal, name, normalize_name(name)),
            )
        conn_seed.commit()
    finally:
        conn_seed.close()
    real_kb = _create_shared_kb(world, label="Real Auto", knowledge_type="real", seed_entities=[{"type": "Concept", "name": n} for n in ("Korea", "Seoul", "Busan")])
    fic_kb = _create_shared_kb(world, label="Fic Auto", knowledge_type="fictional", seed_entities=[{"type": "Concept", "name": n} for n in ("Dragon", "Castle", "Wizard")])
    real_id, fic_id = int(real_kb["id"]), int(fic_kb["id"])
    ben_personal = world.manager.personal_kb_for(BEN).id
    names = ("Korea", "Seoul", "Busan")
    # The score of a target reads the keys of the units of its knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10): not-judged entities are keys of ``real`` targets, ``fictional`` entities keys of ``fictional`` targets.
    fictional_names = ("Dragon", "Castle", "Wizard")
    real_ext = {"summary": "Summary.", "key_claims": [], "entities": [{"name": n, "type": "Concept", "aliases": [], "worldview": "real", "observations": [f"O{i}"]} for i, n in enumerate(names)], "relations": []}
    fic_ext = {"summary": "Summary.", "key_claims": [], "entities": [{"name": n, "type": "Concept", "aliases": [], "worldview": "fictional", "observations": [], "fictional_observations": [f"O{i}"]} for i, n in enumerate(names)], "relations": []}
    unjudged_ext = {"summary": "Summary.", "key_claims": [], "entities": [{"name": n, "type": "Concept", "aliases": [], "observations": [f"O{i}"]} for i, n in enumerate(names)], "relations": []}
    doc_real = _personal_document(world.settings, world.manager, BEN, "Real Korea " * 3, url="https://example.com/auto-real", extraction=real_ext)
    doc_fic = _personal_document(world.settings, world.manager, BEN, "Fic Korea " * 3, url="https://example.com/auto-fic", extraction=fic_ext)
    doc_other_fic = _personal_document(world.settings, world.manager, BEN, "Other fic Korea " * 3, url="https://example.com/auto-other-fic", extraction=fic_ext)
    doc_unjudged = _personal_document(world.settings, world.manager, BEN, "Unjudged Korea " * 3, url="https://example.com/auto-unjudged", extraction=unjudged_ext)
    documents = [doc_real, doc_fic, doc_other_fic, doc_unjudged]

    conn = dbm.connect(world.settings.db_file)
    try:
        conn.execute(f"UPDATE documents SET source_type='web' WHERE kb_id=? AND id IN ({', '.join('?' for _ in documents)})", (ben_personal, *documents))
        for idx, name in enumerate(names):
            conn.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', ?, 1.0, 1.0) "
                "ON CONFLICT(id) DO UPDATE SET sources=excluded.sources",
                (f"ent_auto_{idx}", ben_personal, name, normalize_name(name), json.dumps(documents)),
            )
        for idx, name in enumerate(fictional_names):
            conn.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, sources, worldview, created_at, updated_at) VALUES (?, ?, 'Concept', ?, ?, '[]', ?, 'fictional', 1.0, 1.0)",
                (f"ent_auto_fic_{idx}", ben_personal, name, normalize_name(name), json.dumps(documents)),
            )
        conn.commit()

        # Fiction in the personal knowledge base does not change the reputation (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 11).
        assert reputation.compute(conn, BEN).level == "good"

        # Contribute doc_fic to a fictional KB.
        contributions.contribute_direct(conn, kb_id=fic_id, source_kb_id=ben_personal, source_document_id=doc_fic, contributor_account_id=BEN, approved=True)

        # candidates: the real target lists each document with the result of the projection, and the plan sends only doc_real; the fictional target takes each document (doc_fic already contributed).
        real_cands = {c["document"]: (c["refusal"], c["kept_statements"], c["dropped_statements"]) for c in auto_contribution.candidates(conn, account_id=BEN, personal_kb_id=ben_personal, kb_id=real_id, include_uploads=False)}
        fic_cands = {c["document"]: (c["refusal"], c["kept_statements"], c["dropped_statements"]) for c in auto_contribution.candidates(conn, account_id=BEN, personal_kb_id=ben_personal, kb_id=fic_id, include_uploads=False)}
        assert real_cands == {doc_real: (None, 3, 0), doc_fic: ("worldview_no_real_statement", 0, 0), doc_other_fic: ("worldview_no_real_statement", 0, 0), doc_unjudged: ("worldview_unjudged", 0, 0)}
        assert fic_cands == {doc_real: (None, 3, 0), doc_other_fic: (None, 3, 0), doc_unjudged: (None, 3, 0)}

        # Remote targets & remote_candidates exclude firewall_blocked remote KBs.
        blocked_kb = {
            **{k: v for k, v in fixture("objects", "knowledge_base").items() if k != "@context"},
            "id": "https://b.example/ap/kb/1846000000000000777",
            "inbox": "https://b.example/ap/kb/1846000000000000777/inbox",
            "outbox": "https://b.example/ap/kb/1846000000000000777/outbox",
            "followers": "https://b.example/ap/kb/1846000000000000777/followers",
            "claire:documents": "https://b.example/ap/kb/1846000000000000777/documents",
            "claire:knowledgeType": "fictional",
            "claire:signature": {"entities": [["Concept", "korea", 5], ["Concept", "seoul", 4], ["Concept", "busan", 3]], "visible_documents": 3, "computed_at": "2026-11-16T11:00:00Z"},
        }
        remote_kbs._store(conn, blocked_kb, "b.example", None, now=10.0)
        rec = remote_kbs.get_by_iri(conn, blocked_kb["id"])
        assert rec is not None
        grants.receive(conn, iri=f"{blocked_kb['id']}#grants/1", kb_iri=blocked_kb["id"], domain="b.example", account_id=BEN, published_at=5.0, end_time=1000.0, now=10.0)
        rule = {"to_memberships": True, "to_mutual": False, "include_uploads": False, "theme_ids": []}
        assert [r.id for r in auto_contribution.remote_targets(conn, BEN, rule, now=10.0)] == [rec.id]
        # Flip fictional -> real triggers firewall_blocked=1.
        remote_kbs._store(conn, {**blocked_kb, vocabulary.KNOWLEDGE_TYPE: "real"}, "b.example", rec, now=20.0)
        flipped = remote_kbs.get(conn, rec.id)
        assert flipped is not None and flipped.firewall_blocked is True
        assert auto_contribution.remote_targets(conn, BEN, rule, now=20.0) == []
        assert auto_contribution.remote_candidates(conn, account_id=BEN, personal_kb_id=ben_personal, record=flipped, include_uploads=False) == []
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 4. Federation v3, conditional context, actors, offers, handlers, remote_kbs
# ---------------------------------------------------------------------------


def test_vocabulary_v3_conditional_context_and_fictional_same_as_rejection() -> None:
    # v1 and v2 contexts stay immutable.
    v1_doc = vocabulary.context_document()["@context"]
    v2_doc = vocabulary.context_document_v2()["@context"]
    v3_doc = vocabulary.context_document_v3()["@context"]
    assert vocabulary.BASED_ON not in v1_doc and vocabulary.BASED_ON not in v2_doc
    assert v3_doc[vocabulary.BASED_ON] == {"@id": vocabulary.BASED_ON}
    assert vocabulary.CLAIRE_CONTEXT_V3 == "https://w3id.org/claire-bible/ns/v3"
    assert "fictional_same_as_forbidden" in vocabulary.ERROR_CODES

    row = {
        "summary": "Summary.",
        "key_claims": ["Claim."],
        "entities": [{"name": "갑", "type": "Person", "aliases": [], "observations": ["Obs."]}],
        "relations": [],
    }
    ext_v1 = vocabulary.build_extraction(row, {"갑": ["wd:Q999999"]})
    assert tuple(vocabulary.with_context(ext_v1)["@context"]) == vocabulary.WIRE_CONTEXT

    ext_v3 = vocabulary.build_extraction(row, {}, based_on={"갑": ["wd:Q999999"]})
    wrapped_v3 = vocabulary.with_context(ext_v3)
    assert tuple(wrapped_v3["@context"]) == vocabulary.WIRE_CONTEXT_V3
    assert vocabulary.validate_object(wrapped_v3, top_level=True) == "extraction"

    # Under v1 or v2, basedOn and relation v3 keys (validFrom/validTo/fact) are rejected with unknown_field.
    for old_ctx in (vocabulary.WIRE_CONTEXT, vocabulary.WIRE_CONTEXT_V2):
        with pytest.raises(vocabulary.ContractError) as err_based:
            vocabulary.validate_object({**ext_v3, "@context": list(old_ctx)}, top_level=True)
        assert (err_based.value.code, err_based.value.path) == ("unknown_field", "claire:entities.0.basedOn")

    rel_v3 = {
        "@context": list(vocabulary.WIRE_CONTEXT),
        "type": ["Object", vocabulary.EXTRACTION],
        "summary": "S.",
        vocabulary.KEY_CLAIMS: [],
        vocabulary.ENTITIES: [
            {"name": "A", "type": "Concept", "norm_name": "a", "aliases": [], "observations": []},
            {"name": "B", "type": "Concept", "norm_name": "b", "aliases": [], "observations": []},
        ],
        vocabulary.RELATIONS: [{"source": "A", "target": "B", "type": "uses", "validFrom": "2026-01-01T00:00:00Z", "fact": "A uses B."}],
    }
    with pytest.raises(vocabulary.ContractError) as err_rel:
        vocabulary.validate_object(rel_v3, top_level=True)
    assert err_rel.value.code == "unknown_field"
    rel_v3["@context"] = list(vocabulary.WIRE_CONTEXT_V3)
    assert vocabulary.validate_object(rel_v3, top_level=True) == "extraction"

    # Fictional contribution carrying sameAs is rejected with fictional_same_as_forbidden.
    fic_doc = vocabulary.build_document(
        {"title": "Story", "content_html": "<p>Story</p>", "canonical_url": None, "content_hash": "11" * 32, "published": 1700000000, "updated": None},
        {"id": "https://a.example/ap/actors/1/documents/d1", "attributed_to": "https://a.example/ap/actors/1", "origin": None, "root": "https://a.example/ap/actors/1/documents/d1"},
        ext_v1,
    )
    with pytest.raises(vocabulary.ContractError) as err_fic:
        vocabulary.validate_object(
            vocabulary.with_context(vocabulary.build_contribution(document=fic_doc, attributed_to="https://a.example/ap/actors/1", knowledge_base="https://b.example/ap/kb/1", contribution_id=None, automatic=False, knowledge_type="fictional")),
            top_level=True,
        )
    assert err_fic.value.code == "fictional_same_as_forbidden"


def test_federation_actors_offers_handlers_and_remote_kbs_quarantine(tmp_path: Path, no_llm) -> None:  # noqa: F811
    a = KfWorld(tmp_path / "a", "https://a.example")
    b = KfWorld(tmp_path / "b", "https://b.example")
    try:
        a_fic = a.client.post("/kb", json={"label": "A Fic", "knowledge_type": "fictional"}, headers=a.headers("ann")).json()["knowledge_base"]
        b_real = b.client.post("/kb", json={"label": "B Real", "knowledge_type": "real"}, headers=b.headers("ann")).json()["knowledge_base"]
        b_fic = b.client.post("/kb", json={"label": "B Fic", "knowledge_type": "fictional"}, headers=b.headers("ann")).json()["knowledge_base"]
        b_real_iri = f"{b.origin}/ap/kb/{b_real['number']}"
        b_fic_iri = f"{b.origin}/ap/kb/{b_fic['number']}"

        # Local fictional KB document emits basedOn under WIRE_CONTEXT_V3, never sameAs.
        def _seed_local_fic(conn: sqlite3.Connection) -> dict[str, Any] | None:
            _insert_doc_with_extraction(
                conn,
                kb_id=int(a_fic["id"]),
                doc_id="doc_local_fic",
                title="Local Gap",
                url="https://example.com/local-gap",
                raw_response=_extraction_payload([{"name": "갑", "type": "Person", "aliases": [], "observations": ["Obs"]}]),
            )
            pub_id = kb_collab.add_contribution(conn, kb_id=int(a_fic["id"]), document_id="doc_local_fic", origin="direct", state="visible", contributor_account_id=2, approved_at=a.now, approved_by_account_id=2, now=a.now)
            conn.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, observations, sources, props, created_at, updated_at) "
                "VALUES ('ent_local_gap', ?, 'Person', '갑', '갑', '[]', '[\"Obs\"]', '[\"doc_local_fic\"]', '{\"based_on\": [\"wd:Q999999\"]}', 1.0, 1.0)",
                (int(a_fic["id"]),),
            )
            kb_row = actors.shared_kb(conn, int(a_fic["number"]))
            contrib = kb_collab.get_contribution(conn, pub_id)
            assert kb_row is not None and contrib is not None
            return actors.document_object(conn, kb_row, contrib, origin=a.origin)

        doc_obj = a.db(_seed_local_fic)
        assert doc_obj is not None
        wrapped = vocabulary.with_context(doc_obj)
        assert tuple(wrapped["@context"]) == vocabulary.WIRE_CONTEXT_V3
        assert doc_obj[vocabulary.EXTRACTION_OF][vocabulary.ENTITIES][0]["basedOn"] == ["wd:Q999999"]
        assert "sameAs" not in doc_obj[vocabulary.EXTRACTION_OF][vocabulary.ENTITIES][0]

        # An offer from a personal knowledge base (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Sections 9 and 13): for a remote real knowledge base the sender projects the document.
        a_ben_personal = a.db(lambda conn: int(conn.execute("SELECT id FROM knowledge_bases WHERE is_personal=1 AND account_id=3").fetchone()[0]))

        def _seed_personal(conn: sqlite3.Connection) -> None:
            _insert_doc_with_extraction(conn, kb_id=a_ben_personal, doc_id="doc_ben_unjudged", title="Ben Unjudged", url="https://example.com/ben-unjudged", raw_response=_extraction_payload([{"name": "을", "type": "Person", "aliases": [], "observations": ["Obs"]}]))
            _insert_doc_with_extraction(conn, kb_id=a_ben_personal, doc_id="doc_ben_fic", title="Ben Fic", url="https://example.com/ben-fic", raw_response=_extraction_payload([{"name": "갑", "type": "Person", "worldview": "fictional", "aliases": [], "observations": [], "fictional_observations": ["Obs"]}]))
            conn.execute("INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, observations, sources, props, created_at, updated_at, worldview) VALUES ('ent_ben_gap', ?, 'Person', '갑', '갑', '[]', '[\"Obs\"]', '[\"doc_ben_fic\"]', '{\"based_on\": [\"wd:Q999999\"]}', 1.0, 1.0, 'fictional')", (a_ben_personal,))
            mixed = _extraction_payload(
                [
                    {"name": "Seoul", "type": "Place", "worldview": "real", "aliases": [], "observations": ["The capital of Korea."], "fictional_observations": ["The home of the sea dragon."]},
                    {"name": "Korea", "type": "Place", "worldview": "real", "aliases": [], "observations": ["A country in East Asia."], "fictional_observations": []},
                    {"name": "Hong Gildong", "type": "Person", "worldview": "fictional", "aliases": [], "observations": ["A character of a Joseon novel."], "fictional_observations": ["He can fly."]},
                    {"name": "Sea Dragon", "type": "Person", "worldview": "fictional", "aliases": [], "observations": [], "fictional_observations": ["It rules the sea."]},
                ],
                relations=[{"source": "Seoul", "target": "Korea", "type": "part_of", "worldview": "real"}, {"source": "Sea Dragon", "target": "Seoul", "type": "located_in", "worldview": "fictional"}],
            )
            _insert_doc_with_extraction(conn, kb_id=a_ben_personal, doc_id="doc_ben_mixed", title="Ben Mixed", url="https://example.com/ben-mixed", raw_response=mixed)
            for ent_id, etype, name, props, wv in (("ent_mixed_seoul", "Place", "Seoul", {"same_as": ["wd:Q8684"]}, "real"), ("ent_mixed_hong", "Person", "Hong Gildong", {"same_as": ["wd:Q1234567"]}, "fictional")):
                conn.execute(
                    "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, observations, sources, props, created_at, updated_at, worldview) VALUES (?, ?, ?, ?, ?, '[]', '[]', '[\"doc_ben_mixed\"]', ?, 1.0, 1.0, ?)",
                    (ent_id, a_ben_personal, etype, name, normalize_name(name), json.dumps(props), wv),
                )

        a.db(_seed_personal)
        b_real_remote = remote_kbs.RemoteKnowledgeBase(id=1, iri=b_real_iri, domain="b.example", url=f"{b.origin}/kb/{b_real['number']}/", label="B Real", description="", knowledge_type="real", document_count=0, entity_count=0, relation_count=0, signature=None, payload=None, first_seen_at=a.now, seen_at=a.now, changed_at=a.now)

        def _send(document_id: str, remote: remote_kbs.RemoteKnowledgeBase) -> dict[str, Any]:
            return a.db(lambda conn: offers.send(conn, account_id=3, source_kb_id=a_ben_personal, source_document_id=document_id, remote_kb=remote, submission_item_id=None, pending_limit=5, automatic=False, origin=a.origin, now=a.now))

        # A unit that is not judged, or no real statement: no offer goes to the real knowledge base.
        assert [(row["state"], row["reason_code"]) for row in (_send("doc_ben_unjudged", b_real_remote), _send("doc_ben_fic", b_real_remote))] == [("skipped", "worldview_unjudged"), ("skipped", "worldview_no_real_statement")]

        # A fictional knowledge base gets each unit, with claire:knowledgeType 'fictional' and basedOn under v3.
        b_fic_remote = remote_kbs.RemoteKnowledgeBase(id=2, iri=b_fic_iri, domain="b.example", url=f"{b.origin}/kb/{b_fic['number']}/", label="B Fic", description="", knowledge_type="fictional", document_count=0, entity_count=0, relation_count=0, signature=None, payload=None, first_seen_at=a.now, seen_at=a.now, changed_at=a.now)
        assert _send("doc_ben_fic", b_fic_remote)["state"] == "pending"
        # A document with real and fictional statements goes to the real knowledge base with only its real statements.
        assert _send("doc_ben_mixed", b_real_remote)["state"] == "pending"
        outbox_tasks = a.internal("GET", "/knowledge-outbox-tasks?limit=10").json()["tasks"]
        offer_activity = next(task["activity"] for task in outbox_tasks if task["activity"].get("target") == b_fic_iri)
        assert tuple(offer_activity["@context"]) == vocabulary.WIRE_CONTEXT_V3
        assert offer_activity["object"][vocabulary.KNOWLEDGE_TYPE] == "fictional"
        fic_entities = offer_activity["object"][vocabulary.DOCUMENT][vocabulary.EXTRACTION_OF][vocabulary.ENTITIES]
        assert [(e["name"], e["observations"], e.get("basedOn"), "sameAs" in e) for e in fic_entities] == [("갑", ["Obs"], ["wd:Q999999"], False)]
        real_activity = next(task["activity"] for task in outbox_tasks if task["activity"].get("target") == b_real_iri)
        assert real_activity["object"][vocabulary.KNOWLEDGE_TYPE] == "real"
        real_extraction = real_activity["object"][vocabulary.DOCUMENT][vocabulary.EXTRACTION_OF]
        assert {e["name"]: e["observations"] for e in real_extraction[vocabulary.ENTITIES]} == {"Seoul": ["The capital of Korea."], "Korea": ["A country in East Asia."], "Hong Gildong": ["A character of a Joseon novel."]}
        assert [(r["source"], r["type"], r["target"]) for r in real_extraction[vocabulary.RELATIONS]] == [("Seoul", "part_of", "Korea")]
        # Rule I2 on the wire: the real entity has sameAs; the fictional entity has no sameAs, and its identifiers are in basedOn.
        by_name = {e["name"]: e for e in real_extraction[vocabulary.ENTITIES]}
        assert (by_name["Seoul"].get("sameAs"), by_name["Seoul"].get("basedOn")) == (["wd:Q8684"], None)
        assert ("sameAs" in by_name["Hong Gildong"], by_name["Hong Gildong"].get("basedOn")) == (False, ["wd:Q1234567"])

        # Inbound: the real knowledge base takes the projected document; an offer without a declared knowledge type fails closed.
        assert b.deliver(real_activity, signer=real_activity["actor"], recipient=b_real_iri).json()["decision"] == "processed"
        inbound_real = b.db(lambda conn: offers.inbound_of_iri(conn, real_activity["id"]))
        assert inbound_real is not None and inbound_real["state"] == "pending"
        untyped = copy.deepcopy(real_activity)
        untyped["id"] = f"{real_activity['actor']}#offers/untyped"
        del untyped["object"][vocabulary.KNOWLEDGE_TYPE]
        assert b.deliver(untyped, signer=untyped["actor"], recipient=b_real_iri).json()["decision"] == "processed"
        inbound_untyped = b.db(lambda conn: offers.inbound_of_iri(conn, untyped["id"]))
        assert inbound_untyped is not None and (inbound_untyped["state"], inbound_untyped["reason_code"], inbound_untyped["detail"]) == ("rejected", "wrong_knowledge_type", "worldview_firewall_blocked")

        # Inbound handlers.offer_contribution rejects fictional -> real with Reject(reason="wrong_knowledge_type").
        bad_offer = copy.deepcopy(offer_activity)
        bad_offer["id"] = f"{offer_activity['actor']}#offers/to-real"
        bad_offer["target"] = b_real_iri
        bad_offer["to"] = [b_real_iri]
        bad_offer["object"]["context"] = b_real_iri
        resp_bad = b.deliver(bad_offer, signer=bad_offer["actor"], recipient=b_real_iri).json()
        assert resp_bad["decision"] == "processed"
        inbound_bad = b.db(lambda conn: offers.inbound_of_iri(conn, bad_offer["id"]))
        assert inbound_bad is not None and (inbound_bad["state"], inbound_bad["reason_code"], inbound_bad["detail"]) == ("rejected", "wrong_knowledge_type", "worldview_firewall_blocked")

        # Inbound fictional -> fictional succeeds and preserves based_on without same_as.
        resp_ok = b.deliver(offer_activity, signer=offer_activity["actor"], recipient=b_fic_iri).json()
        assert resp_ok["decision"] == "processed"
        inbound_ok = b.db(lambda conn: offers.inbound_of_iri(conn, offer_activity["id"]))
        assert inbound_ok is not None and inbound_ok["state"] == "pending"

        # remote_kbs fictional -> real flip sets firewall_blocked=1, detaches theme memberships, hides from list_all, and blocks remote_documents.
        kb_item = {
            **{k: v for k, v in fixture("objects", "knowledge_base").items() if k != "@context"},
            "id": b_fic_iri,
            "url": f"{b.origin}/kb/{b_fic['number']}/",
            "inbox": f"{b_fic_iri}/inbox",
            "outbox": f"{b_fic_iri}/outbox",
            "followers": f"{b_fic_iri}/followers",
            vocabulary.DOCUMENTS: f"{b_fic_iri}/documents",
            vocabulary.KNOWLEDGE_TYPE: "fictional",
        }

        def _setup_flip(conn: sqlite3.Connection) -> tuple[int, int]:
            known_servers.note_contact(conn, "b.example", source="admin", added_by=1, now=a.now)
            remote_kbs._store(conn, kb_item, "b.example", None, now=a.now)
            rec = remote_kbs.get_by_iri(conn, b_fic_iri)
            assert rec is not None
            t_fic = themes_store.create_theme(conn, label="Fic Theme", knowledge_type="fictional")
            themes_store.set_admin_remote_member(conn, theme_id=t_fic["id"], remote_kb_id=rec.id, pinned=True, excluded=False)
            assert [r.id for r in remote_kbs.list_all(conn)] == [rec.id]
            remote_kbs._store(conn, {**kb_item, vocabulary.KNOWLEDGE_TYPE: "real"}, "b.example", rec, now=a.now + 5)
            after = remote_kbs.get(conn, rec.id)
            assert after is not None and after.firewall_blocked is True
            assert remote_kbs.view(after)["firewall_blocked"] is True
            assert remote_kbs.list_all(conn) == []
            assert [r.id for r in remote_kbs.list_all(conn, include_blocked=True)] == [rec.id]
            assert themes_store.remote_members(conn, theme_id=t_fic["id"]) == []
            return rec.id, int(t_fic["id"])

        rec_id, _ = a.db(_setup_flip)
        a_real = a.client.post("/kb", json={"label": "A Real", "knowledge_type": "real"}, headers=a.headers("ann")).json()["knowledge_base"]
        with pytest.raises(remote_documents.SourceError) as src_err:
            a.db(lambda conn: remote_documents.source_of(conn, kb_id=int(a_real["id"]), remote_kb_id=rec_id))
        assert (src_err.value.status, src_err.value.code) == (403, "worldview_firewall_blocked")
        assert a.db(lambda conn: remote_documents.sources_of(conn, kb_id=int(a_real["id"]))) == []

        # curate_remote & contribute_remote enforce firewall while keeping legacy v1 compatibility when remote_kbs row and claire:knowledgeType are absent.
        remote_article = copy.deepcopy(doc_obj)
        remote_article["id"] = f"{b_fic_iri}/documents/legacy-v1"
        remote_article["url"] = "https://source.example/legacy-v1"
        remote_article[vocabulary.ROOT] = remote_article["id"]
        remote_article[vocabulary.CONTENT_HASH] = "bb" * 32
        remote_article[vocabulary.EXTRACTION_OF] = {
            "type": ["Object", vocabulary.EXTRACTION],
            "summary": "Legacy summary.",
            vocabulary.KEY_CLAIMS: [],
            vocabulary.ENTITIES: [{"name": "갑", "type": "Person", "norm_name": "갑", "aliases": [], "observations": ["Obs."]}],
            vocabulary.RELATIONS: [],
        }

        def _check_remote_collab(conn: sqlite3.Connection) -> None:
            # Blocked remote KB (rec_id) -> real KB rejected by curate_remote.
            with pytest.raises(contributions.ContributionError) as cur_err:
                contributions.curate_remote(conn, kb_id=int(a_real["id"]), source_kb_iri=b_fic_iri, article=remote_article, curator_account_id=2, now=a.now + 10)
            assert (cur_err.value.status, cur_err.value.code) == (403, "worldview_firewall_blocked")
            # Legacy v1 article with unknown remote KB and no claire:knowledgeType remains allowed for curate_remote into real KB.
            legacy_cur = contributions.curate_remote(conn, kb_id=int(a_real["id"]), source_kb_iri=f"{b.origin}/ap/kb/999999", article=remote_article, curator_account_id=2, now=a.now + 10)
            assert legacy_cur["state"] == "merging"
            # contribute_remote blocks fictional -> real while allowing fictional -> fictional.
            with pytest.raises(contributions.ContributionError) as cr_err:
                contributions.contribute_remote(conn, kb_id=int(a_real["id"]), article={**remote_article, vocabulary.KNOWLEDGE_TYPE: "fictional"}, actor_iri=f"{b.origin}/ap/actors/ben", approved=True, automatic=False, source_knowledge_type="fictional", now=a.now + 10)
            assert (cr_err.value.status, cr_err.value.code) == (403, "worldview_firewall_blocked")

        a.db(_check_remote_collab)
    finally:
        a.close()
        b.close()


def test_remote_recheck_blocks_quarantined_kb_without_mutating_revisions_or_documents(tmp_path: Path, no_llm) -> None:  # noqa: F811
    a = KfWorld(tmp_path / "a_recheck", "https://a.example")
    try:
        a_fic = a.client.post("/kb", json={"label": "A Fic", "knowledge_type": "fictional"}, headers=a.headers("ann")).json()["knowledge_base"]
        a_fic_id = int(a_fic["id"])
        remote_kb_iri = "https://remote.example/ap/kb/7"
        source_doc_iri = f"{remote_kb_iri}/documents/doc-r1"

        def _seed_quarantined_recheck(conn: sqlite3.Connection) -> int:
            known_servers.note_contact(conn, "remote.example", source="admin", added_by=1, now=a.now)
            kb_item = {
                **{k: v for k, v in fixture("objects", "knowledge_base").items() if k != "@context"},
                "id": remote_kb_iri,
                "url": "https://remote.example/kb/7/",
                "inbox": f"{remote_kb_iri}/inbox",
                "outbox": f"{remote_kb_iri}/outbox",
                "followers": f"{remote_kb_iri}/followers",
                vocabulary.DOCUMENTS: f"{remote_kb_iri}/documents",
                vocabulary.KNOWLEDGE_TYPE: "fictional",
            }
            remote_kbs._store(conn, kb_item, "remote.example", None, now=a.now)
            rec = remote_kbs.get_by_iri(conn, remote_kb_iri)
            assert rec is not None
            # Flip remote KB fictional -> real to trigger firewall_blocked=1 quarantine.
            remote_kbs._store(conn, {**kb_item, vocabulary.KNOWLEDGE_TYPE: "real"}, "remote.example", rec, now=a.now + 1)
            quarantined = remote_kbs.get_by_iri(conn, remote_kb_iri)
            assert quarantined is not None and quarantined.firewall_blocked is True

            _insert_doc_with_extraction(conn, kb_id=a_fic_id, doc_id="doc-r1", title="Old Title", url="https://source.example/r1", raw_response=_extraction_payload([{"name": "갑", "type": "Person", "aliases": [], "observations": ["Initial."]}]))
            pub_id = kb_collab.add_contribution(
                conn,
                kb_id=a_fic_id,
                document_id="doc-r1",
                origin="curation",
                state="visible",
                contributor_account_id=None,
                curator_account_id=2,
                approved_at=a.now,
                approved_by_account_id=2,
                remote={
                    "source_kb_iri": remote_kb_iri,
                    "source_iri": source_doc_iri,
                    "root_iri": source_doc_iri,
                    "credit_iri": None,
                },
                now=a.now,
            )
            kb_collab.update_contribution(conn, pub_id, now=a.now, remote_updated_at=a.now)
            assert remote_documents.request_rechecks(conn, kb_iri=remote_kb_iri, domain="remote.example", now=a.now + 2) == 1
            read_row = conn.execute("SELECT id FROM kf_remote_reads WHERE kind='recheck' AND target_iri=? ORDER BY id DESC LIMIT 1", (source_doc_iri,)).fetchone()
            assert read_row is not None
            return int(read_row["id"])

        read_id = a.db(_seed_quarantined_recheck)
        newer_article = {
            "@context": list(vocabulary.WIRE_CONTEXT_V3),
            "id": source_doc_iri,
            "type": "Article",
            "name": "Updated Title",
            "content": "<p>Quarantined updated body.</p>",
            "url": "https://source.example/r1",
            vocabulary.ROOT: source_doc_iri,
            vocabulary.CONTENT_HASH: "cc" * 32,
            "published": "2026-11-16T12:00:00Z",
            "updated": "2026-11-17T12:00:00Z",
            vocabulary.EXTRACTION_OF: {
                "type": ["Object", vocabulary.EXTRACTION],
                "summary": "Updated summary.",
                vocabulary.KEY_CLAIMS: [],
                vocabulary.ENTITIES: [{"name": "갑", "type": "Person", "norm_name": "갑", "aliases": [], "observations": ["Updated."]}],
                vocabulary.RELATIONS: [],
            },
        }
        res = a.db(lambda conn: remote_documents.record_result(conn, read_id, document=newer_article, error=None, origin="https://remote.example", now=a.now + 10))
        assert res is not None
        assert (res["status"], res["error_code"]) == ("failed", "worldview_firewall_blocked")

        def _assert_zero_mutations(conn: sqlite3.Connection) -> None:
            revs = conn.execute("SELECT id, document_id, state FROM kb_contribution_revisions").fetchall()
            docs = conn.execute("SELECT id, title FROM documents WHERE kb_id=? ORDER BY id", (a_fic_id,)).fetchall()
            assert revs == []
            assert [(str(r["id"]), str(r["title"])) for r in docs] == [("doc-r1", "Old Title")]

        a.db(_assert_zero_mutations)
    finally:
        a.close()


# ---------------------------------------------------------------------------
# 5. Projection Leakage Guard & Actors Real-KB Fictional Entity Wire Guard
# ---------------------------------------------------------------------------


def test_e2e_projection_leakage_guard_gates_non_reviewers_and_stamps_meta(world, no_llm) -> None:  # noqa: F811
    """Mixed documents projected to a real KB stamp meta['worldview_projection'], report preview flags, and require pending review for non-reviewers."""
    client = world.client
    ben_personal = world.manager.personal_kb_for(BEN).id
    ann_personal = world.manager.personal_kb_for(ANN).id
    real_id = int(world.kb["id"])

    doc_mixed_ben = _personal_document(world.settings, world.manager, BEN, "Mixed content with fictional summary narrative " * 3, url="https://example.com/ben-mixed-guard", extraction=_MIXED_EXT)
    doc_real_ben = _personal_document(world.settings, world.manager, BEN, "Pure real content " * 3, url="https://example.com/ben-real-guard", extraction=_REAL_EXT)
    doc_mixed_ann = _personal_document(world.settings, world.manager, ANN, "Mixed content by reviewer " * 3, url="https://example.com/ann-mixed-guard", extraction=_MIXED_EXT)
    doc_mixed_auto = _personal_document(world.settings, world.manager, BEN, "Mixed content via auto direct " * 3, url="https://example.com/ben-auto-guard", extraction=_MIXED_EXT)

    conn = dbm.connect(world.settings.db_file)
    try:
        # transfer_preview reports projected_from_mixed & requires_text_review accurately.
        prev_mixed_real = contributions.transfer_preview(conn, source_kb_id=ben_personal, source_document_id=doc_mixed_ben, target_type="real")
        assert prev_mixed_real == {"refusal": None, "kept_statements": 1, "dropped_statements": 2, "projected_from_mixed": True, "requires_text_review": True}
        prev_real_real = contributions.transfer_preview(conn, source_kb_id=ben_personal, source_document_id=doc_real_ben, target_type="real")
        assert prev_real_real == {"refusal": None, "kept_statements": 1, "dropped_statements": 0, "projected_from_mixed": False, "requires_text_review": False}
        prev_mixed_fic = contributions.transfer_preview(conn, source_kb_id=ben_personal, source_document_id=doc_mixed_ben, target_type="fictional")
        assert prev_mixed_fic == {"refusal": None, "kept_statements": 3, "dropped_statements": 0, "projected_from_mixed": False, "requires_text_review": False}

        # direct_mode unit interface also enforces pending review when given source_kb_id/source_document_id.
        assert contributions.direct_mode(conn, kb_id=real_id, account_id=BEN, is_reviewer=False, is_admin=False, source_kb_id=ben_personal, source_document_id=doc_mixed_ben) == (False, True)
        assert contributions.direct_mode(conn, kb_id=real_id, account_id=BEN, is_reviewer=False, is_admin=False, source_kb_id=ben_personal, source_document_id=doc_real_ben) == (False, False)
        assert contributions.direct_mode(conn, kb_id=real_id, account_id=ANN, is_reviewer=True, is_admin=False, source_kb_id=ann_personal, source_document_id=doc_mixed_ann) == (True, False)
        assert contributions.direct_mode(conn, kb_id=real_id, account_id=1, is_reviewer=False, is_admin=True, source_kb_id=ben_personal, source_document_id=doc_mixed_ben) == (True, False)

        # copy_document stamps meta['worldview_projection'] only when dropped_statements > 0.
        copied_clean = contributions.copy_document(conn, source_document_id=doc_real_ben, source_kb_id=ben_personal, target_kb_id=real_id, hidden=True)
        clean_meta = json.loads(conn.execute("SELECT meta FROM documents WHERE id=?", (copied_clean.document_id,)).fetchone()[0] or "{}")
        assert "worldview_projection" not in clean_meta
        conn.rollback()

        # Non-reviewer direct/auto contribution (approved=False, pending=False) is forced to pending by _add_copy when dropped_statements > 0.
        auto_row = contributions.contribute_direct(conn, kb_id=real_id, source_kb_id=ben_personal, source_document_id=doc_mixed_auto, contributor_account_id=BEN, approved=False, pending=False, origin="auto")
        assert auto_row["state"] == "pending" and auto_row["approved_at"] is None
        auto_meta = json.loads(conn.execute("SELECT meta FROM documents WHERE id=?", (auto_row["document_id"],)).fetchone()[0])
        assert auto_meta["worldview_projection"] == {"projected": True, "kept_statements": 1, "dropped_statements": 2, "requires_text_review": True}
        conn.commit()
    finally:
        conn.close()

    # E2E HTTP: Ben (active member, good reputation, non-reviewer) submits mixed doc -> forced pending!
    resp_mixed = client.post(f"{world.base}/contributions", json={"document": doc_mixed_ben}, headers=world.ben)
    assert resp_mixed.status_code == 201, resp_mixed.text
    c_mixed = resp_mixed.json()["contribution"]
    assert c_mixed["state"] == "pending" and c_mixed["approved"] is False

    # Ben submitting pure real doc still goes straight to visible.
    resp_real = client.post(f"{world.base}/contributions", json={"document": doc_real_ben}, headers=world.ben)
    assert resp_real.status_code == 201, resp_real.text
    assert resp_real.json()["contribution"]["state"] == "visible"

    # Reviewer Ann submitting mixed doc still approves immediately, while copied doc keeps worldview_projection metadata.
    resp_ann = client.post(f"{world.base}/contributions", json={"document": doc_mixed_ann}, headers=world.ann)
    assert resp_ann.status_code == 201, resp_ann.text
    c_ann = resp_ann.json()["contribution"]
    assert c_ann["state"] == "visible" and c_ann["approved"] is True

    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        ben_meta = json.loads(conn.execute("SELECT meta FROM documents WHERE id=?", (c_mixed["document"],)).fetchone()[0])
        ann_meta = json.loads(conn.execute("SELECT meta FROM documents WHERE id=?", (c_ann["document"],)).fetchone()[0])
        assert ben_meta["worldview_projection"] == {"projected": True, "kept_statements": 1, "dropped_statements": 2, "requires_text_review": True}
        assert ann_meta["worldview_projection"] == {"projected": True, "kept_statements": 1, "dropped_statements": 2, "requires_text_review": True}
    finally:
        conn.close()

    # Moderator rejects Ben's pending projected contribution for leaking fictional text with wrong_knowledge_type -> updates worldview_rejections.
    rej = client.patch(f"{world.base}/contributions/{c_mixed['number']}", json={"action": "reject", "reason": "wrong_knowledge_type"}, headers=world.ann)
    assert rej.status_code == 200
    assert client.get("/api/reputation", headers=world.ben).json()["worldview_rejections"] == 1
    assert no_llm == []


def test_real_shared_kb_wire_entity_with_fictional_worldview_never_emits_same_as(tmp_path: Path, no_llm) -> None:  # noqa: F811
    """In a real shared KB, a fictional entity (e.g. endpoint kept by projection) never emits sameAs on the wire; identifiers move to basedOn under WIRE_CONTEXT_V3."""
    a = KfWorld(tmp_path / "wire_guard", "https://a.example")
    try:
        a_real = a.client.post("/kb", json={"label": "A Real", "knowledge_type": "real"}, headers=a.headers("ann")).json()["knowledge_base"]
        real_id = int(a_real["id"])

        def _seed_and_build(conn: sqlite3.Connection) -> dict[str, Any] | None:
            raw = _extraction_payload(
                [
                    {"name": "Seoul", "type": "Place", "worldview": "real", "aliases": [], "observations": ["Capital of South Korea."]},
                    {"name": "Hong Gildong", "type": "Person", "worldview": "fictional", "aliases": [], "observations": []},
                ],
                relations=[{"source": "Hong Gildong", "target": "Seoul", "type": "cites", "worldview": "real"}],
            )
            _insert_doc_with_extraction(conn, kb_id=real_id, doc_id="doc_real_with_fic_ent", title="Real Essay Citing Fiction", url="https://example.com/essay", raw_response=raw)
            pub_id = kb_collab.add_contribution(conn, kb_id=real_id, document_id="doc_real_with_fic_ent", origin="direct", state="visible", contributor_account_id=2, approved_at=a.now, approved_by_account_id=2, now=a.now)
            conn.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, observations, sources, props, created_at, updated_at, worldview) "
                "VALUES ('ent_seoul', ?, 'Place', 'Seoul', 'seoul', '[]', '[\"Capital of South Korea.\"]', '[\"doc_real_with_fic_ent\"]', '{\"same_as\": [\"wd:Q8684\"]}', 1.0, 1.0, 'real')",
                (real_id,),
            )
            conn.execute(
                "INSERT INTO entities (id, kb_id, type, name, norm_name, aliases, observations, sources, props, created_at, updated_at, worldview) "
                "VALUES ('ent_hong', ?, 'Person', 'Hong Gildong', 'hong gildong', '[]', '[]', '[\"doc_real_with_fic_ent\"]', '{\"same_as\": [\"wd:Q1\"]}', 1.0, 1.0, 'fictional')",
                (real_id,),
            )
            kb_row = actors.shared_kb(conn, int(a_real["number"]))
            contrib = kb_collab.get_contribution(conn, pub_id)
            assert kb_row is not None and contrib is not None
            return actors.document_object(conn, kb_row, contrib, origin=a.origin)

        doc_obj = a.db(_seed_and_build)
        assert doc_obj is not None
        wrapped = vocabulary.with_context(doc_obj)
        assert tuple(wrapped["@context"]) == vocabulary.WIRE_CONTEXT_V3
        assert vocabulary.validate_object(wrapped, top_level=True) == "document"
        by_name = {e["name"]: e for e in doc_obj[vocabulary.EXTRACTION_OF][vocabulary.ENTITIES]}
        assert by_name["Seoul"].get("sameAs") == ["wd:Q8684"]
        assert "sameAs" not in by_name["Hong Gildong"]
        assert by_name["Hong Gildong"].get("basedOn") == ["wd:Q1"]
    finally:
        a.close()
