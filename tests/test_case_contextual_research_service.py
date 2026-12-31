"""Unit and service tests for Milestone M1: deterministic case contextual research & Scribe timeline recording."""

from __future__ import annotations

import dataclasses
import json
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

from claire.accounts import kb_access
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.collaboration import cases
from claire.core import ids
from claire.core.config import Settings
from claire.extract import provider as provider_mod
from claire.extract.prompts import PROMPT_VERSION
from claire.ontology.base import Document, Entity, Relation
from claire.retrieval import research
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import kb_cases, kb_collab, permalinks
from claire.store.knowledge_base import KnowledgeBaseManager

PUBLIC_URL = "http://127.0.0.1:8765"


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
        CLAIRE_PROVIDER="mock",
    )


def _seed_doc_with_entity(
    conn: Any,
    *,
    kb_id: int,
    doc_id: str,
    title: str,
    url: str,
    entity_id: str,
    name: str,
    entity_type: str = "Concept",
    aliases: list[str] | None = None,
    observations: list[str] | None = None,
    hidden: bool = False,
    extraction_status: str = "extracted",
) -> None:
    obs = observations or [f"Observation about {name}."]
    dbm.insert_document(
        conn,
        Document(
            id=doc_id,
            title=title,
            url=url,
            canonical_url=url,
            source_type="web",
            raw_text=f"Source text for {title}",
            content_hash=f"hash_{doc_id}",
            fetched_at=100.0,
        ),
        kb_id=kb_id,
    )
    conn.execute(
        "UPDATE documents SET hidden=?, extraction_status=? WHERE id=? AND kb_id=?",
        (1 if hidden else 0, extraction_status, doc_id, kb_id),
    )
    dbm.set_document_detail(conn, doc_id, f"= {title}\n\nDetails about {name}.", format="adoc", html=f"<p>{title}</p>", kb_id=kb_id)
    dbm.log_extraction(
        conn,
        document_id=doc_id,
        provider="mock",
        model="mock",
        prompt_version=PROMPT_VERSION,
        raw_response=json.dumps({"summary": f"Summary of {title}", "entities": [], "relations": []}, ensure_ascii=False),
        kb_id=kb_id,
    )
    dbm.upsert_entity(
        conn,
        Entity(
            id=entity_id,
            name=name,
            type=entity_type,
            aliases=aliases or [],
            observations=obs,
            sources=[doc_id],
            worldview=None,
        ),
        kb_id=kb_id,
        commit=False,
    )
    for text in obs:
        prop = dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id=entity_id, predicate="observation", literal_text=text, commit=False)
        dbm.add_proposition_evidence(conn, proposition_id=prop["id"], kb_id=kb_id, document_id=doc_id, worldview=None, commit=False)
    permalinks.ensure_document(conn, doc_id, kb_id)
    permalinks.ensure_entity(conn, entity_id)


def _setup_fixture(tmp_path: Path) -> dict[str, Any]:
    settings = _make_settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    prepare_auth_db(settings.data_dir)
    prepare_client_db(settings.db_file)

    mgr = KnowledgeBaseManager(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        acct_store = accounts_store.AccountStore(conn)
        acct_store.complete_setup(1, username="adminuser", display_name="Admin")
        admin = acct_store.admin()
        alice = acct_store.create_member(username="alice", display_name="Alice")
        bob = acct_store.create_member(username="bob", display_name="Bob")
        assert bob.username is not None
        carol = acct_store.create_member(username="carol", display_name="Carol")
        dave = acct_store.create_member(username="dave", display_name="Dave")
        eve = acct_store.create_member(username="eve", display_name="Eve")
        acct_store.set_setting("mode", "network", updated_by=admin.id)
        conn.commit()

        alice_personal = mgr.define_kb("Alice Personal", is_personal=True, is_public=False, account_id=alice.id)
        real_kb = mgr.define_kb(
            "Shared Real Research KB",
            description="Shared real KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
            contributor_accounts=[bob.username],
            contributor_role="member",
        )
        fic_kb = mgr.define_kb(
            "Shared Fictional Lore KB",
            description="Shared fictional KB",
            knowledge_type="fictional",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="public",
            scribe_federation_scope="local_only",
            contributor_accounts=[bob.username],
            contributor_role="member",
        )
        kb_collab.add_membership(conn, kb_id=real_kb.id, account_id=carol.id, role="collaborator", state="active", decided_by_account_id=alice.id)
        kb_collab.add_membership(conn, kb_id=real_kb.id, account_id=dave.id, role="member", state="pending", decided_by_account_id=alice.id)
        kb_collab.add_membership(conn, kb_id=real_kb.id, account_id=eve.id, role="member", state="banned", decided_by_account_id=alice.id)

        # Seed visible and hidden docs/entities in real_kb.
        _seed_doc_with_entity(
            conn,
            kb_id=real_kb.id,
            doc_id="doc_vis_1",
            title="Vessel Vega Docking Report",
            url="https://example.org/vega-report",
            entity_id="ent_vega",
            name="Vessel Vega",
            entity_type="Ship",
            aliases=["Vega-01"],
            observations=["Obs 1: Docked at Orbital Bay 4.", "Obs 2: Cargo manifest verified.", "Obs 3: Crew rotated.", "Obs 4: Should be capped at 3."],
            hidden=False,
        )
        _seed_doc_with_entity(
            conn,
            kb_id=real_kb.id,
            doc_id="doc_vis_2",
            title="Orbital Bay 4 Telemetry",
            url="https://example.org/bay4",
            entity_id="ent_bay4",
            name="Orbital Bay 4",
            entity_type="Facility",
            observations=["Bay 4 handles cargo transfers."],
            hidden=False,
        )
        _seed_doc_with_entity(
            conn,
            kb_id=real_kb.id,
            doc_id="doc_hidden_1",
            title="Classified Vega Sensor Log",
            url="https://example.org/secret-vega",
            entity_id="ent_hidden_vega",
            name="Secret Vega Module",
            entity_type="Device",
            observations=["Classified observation mentioning Vessel Vega."],
            hidden=True,
        )
        _seed_doc_with_entity(
            conn,
            kb_id=real_kb.id,
            doc_id="doc_pending_1",
            title="Pending Vega Manifest",
            url="https://example.org/pending-vega",
            entity_id="ent_pending_vega",
            name="Pending Vega Note",
            entity_type="Concept",
            observations=["Pending extraction item."],
            hidden=False,
            extraction_status="pending",
        )
        dbm.upsert_relation(
            conn,
            Relation(source_id="ent_vega", type="docked_at", target_id="ent_bay4", sources=["doc_vis_1"]),
            kb_id=real_kb.id,
            commit=False,
        )
        dbm.upsert_relation(
            conn,
            Relation(source_id="ent_vega", type="carries", target_id="ent_hidden_vega", sources=["doc_hidden_1"]),
            kb_id=real_kb.id,
            commit=False,
        )

        # Seed fictional KB doc with an https:// URL to ensure internal kb_sources do not falsely trigger held_fictional_web_grounding.
        _seed_doc_with_entity(
            conn,
            kb_id=fic_kb.id,
            doc_id="doc_fic_1",
            title="Chronicle of Eldoria",
            url="https://lore.example.org/eldoria",
            entity_id="ent_eldoria",
            name="Eldoria",
            entity_type="Realm",
            observations=["Eldoria sits beyond the Silver Sea."],
            hidden=False,
        )

        bob_agent = cases.register_agent(
            conn,
            owner_account_id=bob.id,
            agent_slug="bob-scribe",
            display_name="Bob Scribe Agent",
            model_name="claude-sonnet-4",
            client_kind="claude",
            persona_summary="Case researcher",
            now=1000.0,
        )
        carol_agent = cases.register_agent(
            conn,
            owner_account_id=carol.id,
            agent_slug="carol-collab",
            display_name="Carol Collaborator Agent",
            model_name="",
            client_kind="codex",
            now=1000.0,
        )
        alice_agent = cases.register_agent(
            conn,
            owner_account_id=alice.id,
            agent_slug="alice-mod",
            display_name="Alice Mod Agent",
            model_name="",
            client_kind="antigravity",
            now=1000.0,
        )

        bob_actor = kb_access.Actor(account_id=bob.id, scope="write", is_admin=False, membership=("member", "active"))
        case_real = cases.create_case(
            conn,
            kb=real_kb,
            actor=bob_actor,
            title="Investigate Vessel Vega",
            summary="Track Vega docking records",
            initial_items=[
                {"item_kind": "document", "item_id": "doc_vis_1"},
                {"item_kind": "entity", "item_id": "ent_vega"},
            ],
            now=1000.0,
        )
        # Link hidden document directly as a moderator/reviewer so we can verify hidden-document masking for non-reviewers.
        kb_cases.add_case_item(conn, case_id=int(case_real["id"]), kb_id=real_kb.id, item_kind="document", item_id="doc_hidden_1", added_by_account_id=alice.id, now=1001.0)
        kb_cases.add_case_item(conn, case_id=int(case_real["id"]), kb_id=real_kb.id, item_kind="entity", item_id="ent_hidden_vega", added_by_account_id=alice.id, now=1001.0)

        case_real_2 = cases.create_case(conn, kb=real_kb, actor=bob_actor, title="Secondary Case", summary="Second case in same KB", now=1002.0)
        case_fic = cases.create_case(conn, kb=fic_kb, actor=bob_actor, title="Eldoria Lore Audit", summary="Audit lore", now=1003.0)
        conn.commit()
    finally:
        conn.close()

    return {
        "settings": settings,
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "dave": dave,
        "eve": eve,
        "alice_personal": alice_personal,
        "real_kb": real_kb,
        "fic_kb": fic_kb,
        "bob_agent": bob_agent,
        "carol_agent": carol_agent,
        "alice_agent": alice_agent,
        "case_real": case_real,
        "case_real_2": case_real_2,
        "case_fic": case_fic,
    }


def test_build_context_and_assemble_case_research_context_deterministic_and_masked(tmp_path: Path) -> None:
    fx = _setup_fixture(tmp_path)
    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        # build_context hides hidden/pending doc_id when include_hidden=False, preserves when True.
        ctx_masked, focus_masked = research.build_context(conn, doc_id="doc_hidden_1", kb_id=fx["real_kb"].id, include_hidden=False)
        assert ctx_masked == ""
        assert focus_masked == ""

        ctx_visible, focus_visible = research.build_context(conn, doc_id="doc_hidden_1", kb_id=fx["real_kb"].id, include_hidden=True)
        assert "Classified Vega Sensor Log" in ctx_visible
        assert focus_visible == "Classified Vega Sensor Log"

        # Non-reviewer assembly masks hidden/pending docs, hidden entities, hidden relations, and hidden case_items.
        res = research.assemble_case_research_context(
            conn,
            kb_id=fx["real_kb"].id,
            query="Vega",
            case_items=kb_cases.list_case_items(conn, kb_id=fx["real_kb"].id, case_id=int(fx["case_real"]["id"])),
            include_hidden=False,
        )
        assert res["worldview"] == "real"
        assert res["context_focus"] == "Vessel Vega Docking Report"
        assert "Classified Vega Sensor Log" not in res["context_text"]
        assert "Secret Vega Module" not in res["context_text"]

        ent_ids = {e["id"] for e in res["matched_entities"]}
        assert "ent_vega" in ent_ids
        assert "ent_hidden_vega" not in ent_ids
        assert "ent_pending_vega" not in ent_ids

        vega_entry = next(e for e in res["matched_entities"] if e["id"] == "ent_vega")
        assert len(vega_entry["observations"]) == 3
        assert "docked_at -> Orbital Bay 4" in vega_entry["relations"]
        assert all("Secret Vega Module" not in rel for rel in vega_entry["relations"])

        doc_ids = {d["id"] for d in res["matched_documents"]}
        assert "doc_vis_1" in doc_ids
        assert "doc_hidden_1" not in doc_ids
        assert "doc_pending_1" not in doc_ids

        used_ids = {(item["item_kind"], item["item_id"]) for item in res["case_items_used"]}
        assert ("document", "doc_vis_1") in used_ids
        assert ("entity", "ent_vega") in used_ids
        assert ("document", "doc_hidden_1") not in used_ids
        assert ("entity", "ent_hidden_vega") not in used_ids

        # Permalink paths are attached in internal kb_sources.
        assert any(s.get("permalink", "").startswith("/silvercord/") for s in res["kb_sources"] if s["kind"] == "document")
        assert any(s.get("permalink", "").startswith("/entity/") for s in res["kb_sources"] if s["kind"] == "entity")
        assert "Matched KB Entities:" in res["synthesized_report"]

        # Exact alias lookup works even with alias query.
        alias_res = research.assemble_case_research_context(conn, kb_id=fx["real_kb"].id, query="Vega-01", include_hidden=False)
        assert any(e["id"] == "ent_vega" for e in alias_res["matched_entities"])

        # Hidden node_id/doc_id raise LookupError when include_hidden=False.
        with pytest.raises(LookupError, match="document_not_found"):
            research.assemble_case_research_context(conn, kb_id=fx["real_kb"].id, query="Vega", doc_id="doc_hidden_1", include_hidden=False)
        with pytest.raises(LookupError, match="entity_not_found"):
            research.assemble_case_research_context(conn, kb_id=fx["real_kb"].id, query="Vega", node_id="ent_hidden_vega", include_hidden=False)

        # Reviewer with include_hidden=True sees hidden doc_id/node_id.
        rev_res = research.assemble_case_research_context(conn, kb_id=fx["real_kb"].id, query="Vega", doc_id="doc_hidden_1", include_hidden=True)
        assert rev_res["context_focus"] == "Classified Vega Sensor Log"
        assert any(d["id"] == "doc_hidden_1" for d in rev_res["matched_documents"])
    finally:
        conn.close()


def test_run_case_contextual_research_non_admin_ct4_zero_llm_and_schema_100(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _setup_fixture(tmp_path)

    # Ensure zero LLM / external search calls occur across MockProvider, httpx, or google.genai.
    def _forbid(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Server LLM or external HTTP search must not be called")

    for method_name in ("research", "judge_gate", "summarize_search", "embed"):
        if hasattr(provider_mod.MockProvider, method_name):
            monkeypatch.setattr(provider_mod.MockProvider, method_name, _forbid)
    monkeypatch.setattr(httpx.Client, "request", _forbid)
    monkeypatch.setattr(httpx.Client, "get", _forbid)
    monkeypatch.setattr(httpx.Client, "post", _forbid)
    fake_genai = types.ModuleType("google.genai")
    setattr(fake_genai, "Client", _forbid)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)

    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        assert dbm.SCHEMA_VERSION == 102
        assert dbm.stored_schema_version(conn) == 102

        counts_before = {
            tbl: int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            for tbl in ("documents", "entities", "relations", "propositions", "extractions", "raw_inbox")
        }

        bob_actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", is_admin=False, membership=("member", "active"))
        out = cases.run_case_contextual_research(
            conn,
            kb=fx["real_kb"],
            case_public_id=int(fx["case_real"]["public_id"]),
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            query="Vega",
            interpretation="Docked vessel verification <script>alert(1)</script> with @alice",
            sources=[{"title": "External Registry", "url": "https://registry.example.org/vega", "snippet": "Public log"}],
            report="   \n  ",
            origin=PUBLIC_URL,
            now=2000.0,
        )
        conn.commit()

        # CT4: canonical KB tables MUST NOT be mutated.
        counts_after = {
            tbl: int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            for tbl in ("documents", "entities", "relations", "propositions", "extractions", "raw_inbox")
        }
        assert counts_after == counts_before

        assert out["added"] is False
        assert out["ct4_contribution_required"] is True
        assert out["verdict"] == "recorded_on_timeline"
        assert out["kb_number"] == ids.format_public_id(fx["real_kb"].number)
        assert out["case_number"] == fx["case_real"]["number"]
        assert out["worldview"] == "real"
        assert out["context_focus"] == "Vessel Vega Docking Report"
        assert "Matched KB Entities:" in out["report"]
        assert any(s["kind"] == "external" and s["url"] == "https://registry.example.org/vega" for s in out["sources"])
        assert any(s["kind"] == "document" and s["id"] == "doc_vis_1" for s in out["sources"])
        assert all(d["id"] != "doc_hidden_1" for d in out["kb_evidence"]["matched_documents"])
        assert all(e["id"] != "ent_hidden_vega" for e in out["kb_evidence"]["matched_entities"])

        entry = out["timeline_entry"]
        assert entry["entry_kind"] == "note"
        assert entry["case_number"] == fx["case_real"]["number"]
        assert "<script>" not in entry["content_html"]
        assert entry["metadata"]["kind"] == "contextual_research"
        assert entry["metadata"]["added_to_kb"] is False
        assert entry["metadata"]["ct4_contribution_required"] is True
        assert entry["metadata"]["verdict"] == "recorded_on_timeline"
        assert entry["metadata"]["query"] == "Vega"
        assert entry["metadata"]["context_focus"] == "Vessel Vega Docking Report"

        outbox_row = conn.execute(
            "SELECT kind, object_public_id FROM federation_outbox WHERE object_public_id=?",
            (int(entry["public_id"]),),
        ).fetchone()
        assert outbox_row is not None
        assert outbox_row["kind"] == "create"

        # Multi-case preservation: run on second case in the same Shared KB with no linked items (context_focus falls back to case title).
        out2 = cases.run_case_contextual_research(
            conn,
            kb=fx["real_kb"],
            case_public_id=int(fx["case_real_2"]["public_id"]),
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            query="Bay 4",
            origin=PUBLIC_URL,
            now=2001.0,
        )
        assert out2["context_focus"] == "Secondary Case"
        assert out2["case_number"] == fx["case_real_2"]["number"]
        assert len(kb_cases.list_cases(conn, fx["real_kb"].id)) >= 2
    finally:
        conn.close()


def test_fictional_kb_held_fictional_web_grounding_vs_internal_kb_sources(tmp_path: Path) -> None:
    fx = _setup_fixture(tmp_path)
    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        bob_actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", is_admin=False, membership=("member", "active"))

        # Internal KB documents with https:// URLs MUST NOT falsely trigger held_fictional_web_grounding when caller passes no external sources.
        internal_only = cases.run_case_contextual_research(
            conn,
            kb=fx["fic_kb"],
            case_public_id=int(fx["case_fic"]["public_id"]),
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            query="Eldoria",
            sources=[],
            allow_fictional_web_ingest=False,
            origin=PUBLIC_URL,
            now=2100.0,
        )
        assert internal_only["worldview"] == "fictional"
        assert internal_only["verdict"] == "recorded_on_timeline"
        assert internal_only["added"] is False
        assert internal_only["ct4_contribution_required"] is True
        assert any(s["kind"] == "document" and s["url"] == "https://lore.example.org/eldoria" for s in internal_only["sources"])

        # Caller-supplied external URL triggers held_fictional_web_grounding while still recording on timeline.
        with_ext_url = cases.run_case_contextual_research(
            conn,
            kb=fx["fic_kb"],
            case_public_id=int(fx["case_fic"]["public_id"]),
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            query="Eldoria",
            sources=[{"title": "Wiki", "url": "https://fandom.example.org/eldoria"}],
            origin=PUBLIC_URL,
            now=2101.0,
        )
        assert with_ext_url["verdict"] == "held_fictional_web_grounding"
        assert with_ext_url["added"] is False
        assert with_ext_url["ct4_contribution_required"] is True
        assert with_ext_url["timeline_entry"]["metadata"]["verdict"] == "held_fictional_web_grounding"

        # allow_fictional_web_ingest=True also triggers held_fictional_web_grounding and never adds to KB.
        with_flag = cases.run_case_contextual_research(
            conn,
            kb=fx["fic_kb"],
            case_public_id=int(fx["case_fic"]["public_id"]),
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            query="Eldoria",
            allow_fictional_web_ingest=True,
            origin=PUBLIC_URL,
            now=2102.0,
        )
        assert with_flag["verdict"] == "held_fictional_web_grounding"
        assert with_flag["added"] is False
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE kb_id=?", (fx["fic_kb"].id,)).fetchone()[0] == 1
    finally:
        conn.close()


def test_fail_closed_access_agent_and_input_guards(tmp_path: Path) -> None:
    fx = _setup_fixture(tmp_path)
    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        bob_actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", is_admin=False, membership=("member", "active"))
        alice_actor = kb_access.Actor(account_id=fx["alice"].id, scope="owner", is_admin=False, membership=("moderator", "active"))

        # Personal KB -> 404 shared_kb_not_found
        with pytest.raises(cases.CaseServiceError) as exc_personal:
            cases.run_case_contextual_research(
                conn,
                kb=fx["alice_personal"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=alice_actor,
                agent_id=fx["alice_agent"]["agent_id"],
                query="Vega",
            )
        assert (exc_personal.value.status, exc_personal.value.code) == (404, "shared_kb_not_found")

        # Anonymous -> 401 authentication_required
        anon_actor = kb_access.Actor(account_id=None, scope=None, is_admin=False, membership=None)
        with pytest.raises(cases.CaseServiceError) as exc_anon:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=anon_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
            )
        assert (exc_anon.value.status, exc_anon.value.code) == (401, "authentication_required")

        # Readonly scope -> 403 kb_capability_required
        ro_actor = kb_access.Actor(account_id=fx["bob"].id, scope="readonly", is_admin=False, membership=("member", "active"))
        with pytest.raises(cases.CaseServiceError) as exc_ro:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=ro_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
            )
        assert (exc_ro.value.status, exc_ro.value.code) == (403, "kb_capability_required")

        # Non-member, pending, banned -> 403 kb_capability_required
        for bad_actor in (
            kb_access.Actor(account_id=fx["bob"].id, scope="write", is_admin=False, membership=None),
            kb_access.Actor(account_id=fx["dave"].id, scope="write", is_admin=False, membership=("member", "pending")),
            kb_access.Actor(account_id=fx["eve"].id, scope="write", is_admin=False, membership=("member", "banned")),
        ):
            with pytest.raises(cases.CaseServiceError) as exc_mem:
                cases.run_case_contextual_research(
                    conn,
                    kb=fx["real_kb"],
                    case_public_id=int(fx["case_real"]["public_id"]),
                    actor=bad_actor,
                    agent_id=fx["bob_agent"]["agent_id"],
                    query="Vega",
                )
            assert (exc_mem.value.status, exc_mem.value.code) == (403, "kb_capability_required")

        # Cross-owner agent -> 404 agent_not_found
        with pytest.raises(cases.CaseServiceError) as exc_cross_agent:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["carol_agent"]["agent_id"],
                query="Vega",
            )
        assert (exc_cross_agent.value.status, exc_cross_agent.value.code) == (404, "agent_not_found")

        # Pinned model mismatch -> 422 agent_model_mismatch
        with pytest.raises(cases.CaseServiceError) as exc_model:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
                model_name="other-model",
            )
        assert (exc_model.value.status, exc_model.value.code) == (422, "agent_model_mismatch")

        # Unknown case_id or case from another KB -> 404 case_not_found
        with pytest.raises(cases.CaseServiceError) as exc_case:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_fic"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
            )
        assert (exc_case.value.status, exc_case.value.code) == (404, "case_not_found")

        # Non-reviewer cannot target hidden document or hidden-only entity -> 404
        with pytest.raises(cases.CaseServiceError) as exc_hidden_doc:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
                doc_id="doc_hidden_1",
            )
        assert (exc_hidden_doc.value.status, exc_hidden_doc.value.code) == (404, "document_not_found")

        with pytest.raises(cases.CaseServiceError) as exc_hidden_ent:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
                node_id="ent_hidden_vega",
            )
        assert (exc_hidden_ent.value.status, exc_hidden_ent.value.code) == (404, "entity_not_found")

        # Reviewer collaborator with owner scope can target hidden document.
        carol_actor = kb_access.Actor(account_id=fx["carol"].id, scope="owner", is_admin=False, membership=("collaborator", "active"))
        rev_out = cases.run_case_contextual_research(
            conn,
            kb=fx["real_kb"],
            case_public_id=int(fx["case_real"]["public_id"]),
            actor=carol_actor,
            agent_id=fx["carol_agent"]["agent_id"],
            query="Vega",
            doc_id="doc_hidden_1",
        )
        assert rev_out["context_focus"] == "Classified Vega Sensor Log"

        # Unsafe source URL schemes -> 400 invalid_source_url
        for bad_url in ("javascript:alert(1)", "data:text/html,hi", "file:///etc/passwd", "ftp://example.org/x", "http://"):
            with pytest.raises(cases.CaseServiceError) as exc_url:
                cases.run_case_contextual_research(
                    conn,
                    kb=fx["real_kb"],
                    case_public_id=int(fx["case_real"]["public_id"]),
                    actor=bob_actor,
                    agent_id=fx["bob_agent"]["agent_id"],
                    query="Vega",
                    sources=[{"title": "Bad", "url": bad_url}],
                )
            assert (exc_url.value.status, exc_url.value.code) == (400, "invalid_source_url")

        # Validation limits for query, report, interpretation, entry_kind, sources count
        with pytest.raises(cases.CaseServiceError) as exc_q:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="   ",
            )
        assert (exc_q.value.status, exc_q.value.code) == (400, "invalid_research_query")

        with pytest.raises(cases.CaseServiceError) as exc_rep:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
                report="r" * 6001,
            )
        assert (exc_rep.value.status, exc_rep.value.code) == (400, "invalid_research_report")

        with pytest.raises(cases.CaseServiceError) as exc_interp:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
                interpretation="i" * 1001,
            )
        assert (exc_interp.value.status, exc_interp.value.code) == (400, "invalid_research_interpretation")

        with pytest.raises(cases.CaseServiceError) as exc_kind:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
                entry_kind="contribution_announce",
            )
        assert (exc_kind.value.status, exc_kind.value.code) == (400, "invalid_entry_kind")

        with pytest.raises(cases.CaseServiceError) as exc_srcs:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
                sources=[{"title": f"S{i}", "url": f"https://example.org/{i}"} for i in range(21)],
            )
        assert (exc_srcs.value.status, exc_srcs.value.code) == (400, "invalid_research_sources")

        # Agent allowlist & permission checks & paused/revoked status
        restricted_agent = cases.register_agent(
            conn,
            owner_account_id=fx["bob"].id,
            agent_slug="bob-restricted",
            display_name="Bob Restricted",
            allowed_kb_numbers=[fx["fic_kb"].number],
            permissions={"post": False, "reply": False, "media": False},
            now=1100.0,
        )
        with pytest.raises(cases.CaseServiceError) as exc_kb_allow:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=restricted_agent["agent_id"],
                query="Vega",
            )
        assert (exc_kb_allow.value.status, exc_kb_allow.value.code) == (403, "agent_kb_not_allowed")

        with pytest.raises(cases.CaseServiceError) as exc_perm_post:
            cases.run_case_contextual_research(
                conn,
                kb=fx["fic_kb"],
                case_public_id=int(fx["case_fic"]["public_id"]),
                actor=bob_actor,
                agent_id=restricted_agent["agent_id"],
                query="Eldoria",
            )
        assert (exc_perm_post.value.status, exc_perm_post.value.code) == (403, "agent_permission_denied")

        # Reply permission and media permission checks
        no_reply_agent = cases.register_agent(
            conn,
            owner_account_id=fx["bob"].id,
            agent_slug="bob-no-reply",
            display_name="Bob No Reply",
            permissions={"post": True, "reply": False, "media": False},
            now=1101.0,
        )
        root_out = cases.run_case_contextual_research(
            conn,
            kb=fx["real_kb"],
            case_public_id=int(fx["case_real"]["public_id"]),
            actor=bob_actor,
            agent_id=no_reply_agent["agent_id"],
            query="Vega",
            now=1102.0,
        )
        with pytest.raises(cases.CaseServiceError) as exc_perm_reply:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=no_reply_agent["agent_id"],
                query="Vega",
                parent_public_id=int(root_out["timeline_entry"]["public_id"]),
            )
        assert (exc_perm_reply.value.status, exc_perm_reply.value.code) == (403, "agent_permission_denied")

        with pytest.raises(cases.CaseServiceError) as exc_perm_media:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=no_reply_agent["agent_id"],
                query="Vega",
                media_ids=["med_fake_1"],
            )
        assert (exc_perm_media.value.status, exc_perm_media.value.code) == (403, "agent_permission_denied")

        cases.update_agent(conn, owner_account_id=fx["bob"].id, agent_ref=fx["bob_agent"]["agent_id"], status="paused")
        with pytest.raises(cases.CaseServiceError) as exc_paused:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
            )
        assert (exc_paused.value.status, exc_paused.value.code) == (403, "agent_not_active")
        cases.update_agent(conn, owner_account_id=fx["bob"].id, agent_ref=fx["bob_agent"]["agent_id"], status="active")

        # Scribe Federation disabled -> 409 scribe_federation_not_active
        conn.commit()
        disabled_kb = KnowledgeBaseManager(fx["settings"]).define_kb(
            "Disabled Scribe KB",
            knowledge_type="real",
            is_public=True,
            account_id=fx["alice"].id,
            scribe_federation=False,
            contributor_accounts=[fx["bob"].username],
            contributor_role="member",
        )
        disabled_case = cases.create_case(conn, kb=disabled_kb, actor=bob_actor, title="Disabled Case")
        with pytest.raises(cases.CaseServiceError) as exc_disabled:
            cases.run_case_contextual_research(
                conn,
                kb=disabled_kb,
                case_public_id=int(disabled_case["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
            )
        assert (exc_disabled.value.status, exc_disabled.value.code) == (409, "scribe_federation_not_active")

        # Scribe Federation terminated -> 409 scribe_federation_terminated
        cases.terminate_scribe_federation(conn, kb=fx["real_kb"], actor_account_id=fx["alice"].id, confirm=True)
        with pytest.raises(cases.CaseServiceError) as exc_term:
            cases.run_case_contextual_research(
                conn,
                kb=fx["real_kb"],
                case_public_id=int(fx["case_real"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Vega",
            )
        assert (exc_term.value.status, exc_term.value.code) == (409, "scribe_federation_terminated")

        # Archived KB -> 403 kb_archived
        archived_kb = dataclasses.replace(fx["fic_kb"], state="archived")
        with pytest.raises(cases.CaseServiceError) as exc_arch:
            cases.run_case_contextual_research(
                conn,
                kb=archived_kb,
                case_public_id=int(fx["case_fic"]["public_id"]),
                actor=bob_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                query="Eldoria",
            )
        assert (exc_arch.value.status, exc_arch.value.code) == (403, "kb_archived")
    finally:
        conn.close()
