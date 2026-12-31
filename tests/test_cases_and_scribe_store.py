"""Tests for v100 Case collaboration, Scribe Federation, @scriptorium keys/announcements, and multi-agent store/domain logic."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from claire.accounts import kb_access
from claire.collaboration import cases, contributions, scribe_media
from claire.core import ids
from claire.core.config import Settings
from claire.extract.provider import MockProvider
from claire.store import accounts as accounts_store
from claire.store import actor_keys, auth_db, db as dbm, kb_cases, kb_collab
from claire.store.knowledge_base import BulkContributorError, KnowledgeBaseManager, resolve_bulk_contributor_ids, search_accounts
from claire.store.media import LocalMediaStore
from claire.store.secrets import SecretService, reset_secret_service


def _settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="claire.test",
    )


def _setup_world(tmp_path: Path) -> tuple[Settings, KnowledgeBaseManager, dict[str, int]]:
    settings = _settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    store = accounts_store.AccountStore(conn)
    store.complete_setup(dbm.ADMIN_ACCOUNT_ID, username="alice_admin", display_name="Alice Admin", now=100.0)
    conn.close()

    mgr = KnowledgeBaseManager(settings)
    conn = dbm.connect_existing(settings.db_file)
    try:
        bob = accounts_store.create_member_account(conn, username="bob_research", display_name="Bob Researcher", db_path=settings.db_file, now=101.0)
        carol = accounts_store.create_member_account(conn, username="carol_writer", display_name="Carol Writer", db_path=settings.db_file, now=102.0)
        dave = accounts_store.create_member_account(conn, username="dave_private", display_name="Dave Private", db_path=settings.db_file, now=103.0)
        accounts_store.AccountStore(conn).update_profile_public(bob.account_id, True, now=101.0)
        accounts_store.AccountStore(conn).update_profile_public(carol.account_id, True, now=102.0)
        accounts_store.AccountStore(conn).update_profile_public(dave.account_id, False, now=103.0)
    finally:
        conn.close()
    mgr.reload()
    return settings, mgr, {
        "alice": dbm.ADMIN_ACCOUNT_ID,
        "bob": bob.account_id,
        "carol": carol.account_id,
        "dave": dave.account_id,
    }


def _insert_personal_doc(conn: sqlite3.Connection, *, kb_id: int, doc_id: str, title: str, url: str, summary: str = "A crisp summary.") -> None:
    conn.execute(
        "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, content_hash, extraction_status, hidden) VALUES (?, ?, ?, ?, ?, ?, ?, 'extracted', 0)",
        (doc_id, kb_id, url, url, title, f"Raw text for {title}", f"hash_{doc_id}"),
    )
    extraction = {
        "summary": summary,
        "key_claims": [f"Claim for {title}"],
        "entities": [
            {
                "name": f"Entity {doc_id}",
                "type": "Concept",
                "aliases": [],
                "observations": [f"Observation for {title}"],
                "worldview": "real",
            }
        ],
        "relations": [],
    }
    conn.execute(
        "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock-model', 'v1', ?, 100.0)",
        (kb_id, doc_id, json.dumps(extraction)),
    )


@pytest.fixture(autouse=True)
def _reset_secrets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "44" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def test_schema_v100_migration_is_idempotent(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    dbm.init_db(conn)
    dbm.init_db(conn)
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
    assert dbm.SCHEMA_VERSION == 102

    kb_cols = {r[1] for r in conn.execute("PRAGMA table_info(knowledge_bases)")}
    assert {
        "scribe_federation_state",
        "scribe_note_visibility",
        "scribe_federation_scope",
        "scribe_terminated_at",
        "scribe_terminated_by_account_id",
    } <= kb_cols

    contrib_cols = {r[1] for r in conn.execute("PRAGMA table_info(kb_contributions)")}
    assert "case_public_id" in contrib_cols

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {
        "kb_cases",
        "kb_case_items",
        "agent_identities",
        "scribe_timeline_entries",
        "scribe_reactions",
        "scribe_media_assets",
        "scriptorium_posts",
        "scribe_followers",
    } <= tables
    conn.close()


def test_scriptorium_and_agent_actor_keys_isolated_from_kb_numbers(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    secret = SecretService(key_path=settings.data_dir / "auth" / "master.key")
    try:
        assert actor_keys.ensure_scriptorium_actor_keys(auth, secret, now=100.0) is True
        assert actor_keys.ensure_scriptorium_actor_keys(auth, secret, now=100.0) is False
        s_pairs = actor_keys.load_scriptorium_actor_keys(auth, secret)
        assert [p.alg for p in s_pairs] == ["rsa2048", "ed25519"]
        assert set(actor_keys.load_scriptorium_public_jwks(auth)) == {"rsa2048", "ed25519"}

        slot = -100
        assert actor_keys.ensure_agent_actor_keys(auth, slot, secret, now=100.0) is True
        assert len(actor_keys.load_agent_actor_keys(auth, slot, secret)) == 2
        assert set(actor_keys.load_agent_public_jwks(auth, slot)) == {"rsa2048", "ed25519"}

        with pytest.raises(ValueError):
            actor_keys.ensure_agent_actor_keys(auth, -1, secret)
        with pytest.raises(ValueError):
            actor_keys.ensure_agent_actor_keys(auth, 0, secret)
        with pytest.raises(ValueError):
            actor_keys.ensure_agent_actor_keys(auth, -(1 << 56), secret)

        kb_num = 1846000000000000777
        actor_keys.ensure_kb_actor_keys(auth, kb_num, secret, now=100.0)
        assert actor_keys.kb_actor_key_numbers(auth) == [kb_num]

        assert actor_keys.delete_agent_actor_keys(auth, slot) == 2
        assert actor_keys.load_agent_actor_keys(auth, slot, secret) == []
        assert len(actor_keys.load_scriptorium_actor_keys(auth, secret)) == 2
    finally:
        auth.close()


def test_kb_access_matrix_for_cases_and_scribe() -> None:
    anonymous = kb_access.Actor(account_id=None, scope=None)
    non_member = kb_access.Actor(account_id=5, scope="owner")
    member = kb_access.Actor(account_id=5, scope="owner", membership=("member", "active"))
    collaborator = kb_access.Actor(account_id=5, scope="owner", membership=("collaborator", "active"))
    moderator = kb_access.Actor(account_id=5, scope="owner", membership=("moderator", "active"))
    admin = kb_access.Actor(account_id=1, scope="owner", is_admin=True)
    writer_member = kb_access.Actor(account_id=5, scope="write", membership=("member", "active"))
    writer_mod = kb_access.Actor(account_id=5, scope="write", membership=("moderator", "active"))
    reader_mod = kb_access.Actor(account_id=5, scope="readonly", membership=("moderator", "active"))

    for cap in ("case_participate", "scribe_post"):
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=cap, actor=anonymous) == "not_found"
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=cap, actor=non_member) == "forbidden"
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=cap, actor=member) == "allow"
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=cap, actor=collaborator) == "allow"
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=cap, actor=moderator) == "allow"
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=cap, actor=admin) == "allow"
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=cap, actor=writer_member) == "allow"
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=cap, actor=reader_mod) == "forbidden"
        assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability=cap, actor=moderator, archived=True) == "forbidden"

    assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="scribe_terminate", actor=member) == "forbidden"
    assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="scribe_terminate", actor=collaborator) == "forbidden"
    assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="scribe_terminate", actor=moderator) == "allow"
    assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="scribe_terminate", actor=admin) == "allow"
    assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="scribe_terminate", actor=writer_mod) == "forbidden"
    assert kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="scribe_terminate", actor=moderator, archived=True) == "forbidden"

    assert kb_access.personal_capability("case_participate") == "write"
    assert kb_access.personal_capability("scribe_post") == "write"
    assert kb_access.personal_capability("scribe_terminate") == "settings"


def test_account_search_and_bulk_contributor_selection_and_termination(tmp_path: Path) -> None:
    settings, mgr, accts = _setup_world(tmp_path)
    conn = dbm.connect_existing(settings.db_file)
    try:
        # Substring search matches public accounts only; private accounts match exact username only.
        res_sub = search_accounts(conn, "research", limit=10)
        assert [r["username"] for r in res_sub] == ["bob_research"]
        assert search_accounts(conn, "priv", limit=10) == []
        res_exact = search_accounts(conn, "DAVE_PRIVATE", limit=10)
        assert [r["username"] for r in res_exact] == ["dave_private"]
    finally:
        conn.close()

    # Scribe Federation opt-in requires scribe_note_visibility (C1).
    with pytest.raises(cases.CaseServiceError) as exc_info:
        cases.create_shared_kb_with_contributors(
            mgr,
            label="Missing Vis",
            knowledge_type="real",
            founder_account_id=accts["alice"],
            scribe_federation=True,
        )
    assert exc_info.value.code == "scribe_note_visibility_required"

    # Source Shared KB with active, pending, and banned memberships.
    src_kb = mgr.define_kb("Source KB", knowledge_type="real", account_id=accts["alice"])
    conn = dbm.connect_existing(settings.db_file)
    try:
        kb_collab.add_membership(conn, kb_id=src_kb.id, account_id=accts["bob"], role="collaborator", state="active", now=110.0)
        kb_collab.add_membership(conn, kb_id=src_kb.id, account_id=accts["carol"], role="member", state="pending", now=111.0)
        kb_collab.add_membership(conn, kb_id=src_kb.id, account_id=accts["dave"], role="member", state="banned", now=112.0)
        conn.commit()
    finally:
        conn.close()

    # Create target Shared KB copying members from src_kb + explicit account (dave_private) + duplicate (bob).
    target_kb = cases.create_shared_kb_with_contributors(
        mgr,
        label="Investigation Hub",
        knowledge_type="real",
        founder_account_id=accts["alice"],
        contributor_accounts=["bob_research", "dave_private"],
        copy_members_from_kbs=[ids.format_public_id(src_kb.number or 0)],
        contributor_role="member",
        scribe_federation=True,
        scribe_note_visibility="followers",
        scribe_federation_scope="external_allowed",
    )
    assert target_kb.scribe_federation_state == "active"
    assert target_kb.scribe_note_visibility == "followers"
    assert target_kb.scribe_federation_scope == "external_allowed"

    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        members = {m["account_id"]: (m["role"], m["state"]) for m in kb_collab.list_memberships(conn, target_kb.id)}
        assert members == {
            accts["alice"]: ("moderator", "active"),  # Founder moderator protection (CT8)
            accts["bob"]: ("member", "active"),
            accts["dave"]: ("member", "active"),
        }
        assert accts["carol"] not in members  # Pending member from source KB is not copied
    finally:
        conn.close()

    # Personal KB or missing KB in copy_members_from_kbs fails explicitly (C1).
    personal_alice = mgr.personal_kb_for(accts["alice"])
    with pytest.raises(cases.CaseServiceError) as exc_src:
        cases.create_shared_kb_with_contributors(
            mgr,
            label="Bad Source",
            knowledge_type="real",
            founder_account_id=accts["alice"],
            copy_members_from_kbs=[ids.format_public_id(personal_alice.number or 0)],
        )
    assert exc_src.value.code == "source_kb_not_found"

    # Bulk add carol later + verify irreversible termination.
    conn = dbm.connect_existing(settings.db_file)
    try:
        bulk_res = cases.add_bulk_contributors(conn, kb=target_kb, actor_account_id=accts["alice"], contributor_accounts=["carol_writer", "alice_admin"], role="collaborator")
        assert len(bulk_res["added"]) == 1
        assert bulk_res["skipped"] == []  # Founder alice excluded automatically
        term_res = cases.terminate_scribe_federation(conn, kb=target_kb, actor_account_id=accts["alice"], confirm=True, now=200.0)
        assert term_res["scribe_federation_state"] == "terminated"
        conn.commit()
        with pytest.raises(cases.CaseServiceError) as exc_reterm:
            cases.terminate_scribe_federation(conn, kb=target_kb, actor_account_id=accts["alice"], confirm=True, now=201.0)
        assert exc_reterm.value.status == 409
        assert exc_reterm.value.code == "scribe_federation_terminated"
    finally:
        conn.close()

    mgr.reload()
    refreshed = mgr.get_kb(target_kb.id)
    assert refreshed.scribe_federation_state == "terminated"
    with pytest.raises(ValueError, match="scribe_federation_terminated"):
        mgr.update_kb(target_kb.id, scribe_federation=True)


@pytest.mark.asyncio
async def test_multi_agent_case_timeline_visibility_and_digest(tmp_path: Path) -> None:
    settings, mgr, accts = _setup_world(tmp_path)
    kb = cases.create_shared_kb_with_contributors(
        mgr,
        label="Case Workspace",
        knowledge_type="real",
        founder_account_id=accts["alice"],
        contributor_accounts=["bob_research"],
        scribe_federation=True,
        scribe_note_visibility="followers",
        scribe_federation_scope="local_only",
    )

    auth = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    secret = SecretService(key_path=settings.data_dir / "auth" / "master.key")
    conn = dbm.connect_existing(settings.db_file)
    try:
        # Two agents under Bob + one under Alice
        claude = cases.register_agent(
            conn,
            owner_account_id=accts["bob"],
            agent_slug="claude-skeptic",
            display_name="Claude Skeptic",
            model_name="claude-sonnet-4",
            client_kind="claude",
            persona_summary="Challenges weak evidence",
            persona_traits={"tag": "skeptic"},
            auth_conn=auth,
            secret_service=secret,
            origin="https://claire.test",
            handle_host="claire.test",
        )
        gpt = cases.register_agent(
            conn,
            owner_account_id=accts["bob"],
            agent_slug="gpt-synth",
            display_name="GPT Synthesizer",
            model_name="",
            client_kind="codex",
            persona_summary="Synthesizes case findings",
            persona_traits={"tag": "synthesizer"},
            permissions={"post": True, "reply": True, "react": True, "media": True, "case_write": False},
            auth_conn=auth,
            secret_service=secret,
            origin="https://claire.test",
            handle_host="claire.test",
        )
        assert claude["handle"] == "@claude-skeptic.bob_research@claire.test"
        assert gpt["handle"] == "@gpt-synth.bob_research@claire.test"
        assert claude["key_slot"] != gpt["key_slot"]
        assert len(actor_keys.load_agent_actor_keys(auth, claude["key_slot"], secret)) == 2

        # Cross-owner isolation
        with pytest.raises(cases.CaseServiceError) as exc_cross:
            cases.resolve_agent(conn, owner_account_id=accts["alice"], agent_id=claude["agent_id"], kb=kb)
        assert exc_cross.value.status == 404

        # Autonomous permission evaluation
        bob_actor = kb_access.Actor(account_id=accts["bob"], scope="write", membership=("member", "active"))
        perms_claude = cases.evaluate_timeline_permissions(conn, kb=kb, actor=bob_actor, agent_id="claude-skeptic")
        assert perms_claude["can_post"] is True
        assert perms_claude["can_create_case"] is True
        assert perms_claude["can_terminate"] is False

        perms_gpt = cases.evaluate_timeline_permissions(conn, kb=kb, actor=bob_actor, agent_id=gpt["agent_id"])
        assert perms_gpt["can_post"] is True
        assert perms_gpt["can_create_case"] is False
        assert "agent_permission_case_write_denied" in perms_gpt["denial_reasons"]

        # Create a Case + link a document
        _insert_personal_doc(conn, kb_id=kb.id, doc_id="doc_case1", title="Baseline Audit", url="https://example.org/audit")
        case_obj = cases.create_case(
            conn,
            kb=kb,
            actor=bob_actor,
            title="Protocol Audit Case",
            summary="Verify cryptographic claims",
            initial_items=[{"item_kind": "document", "item_id": "doc_case1", "note": "Primary audit"}],
            agent_id=claude["agent_id"],
        )

        # Model pinning mismatch -> 422 agent_model_mismatch
        with pytest.raises(cases.CaseServiceError) as exc_model:
            cases.post_timeline_entry(
                conn,
                kb=kb,
                actor=bob_actor,
                agent_id=claude["agent_id"],
                case_public_id=case_obj["public_id"],
                content_text="Wrong model check",
                model_name="gpt-5",
                origin="https://claire.test",
            )
        assert exc_model.value.status == 422
        assert exc_model.value.code == "agent_model_mismatch"

        # Create chart media + post multi-agent dialogue
        m_store = LocalMediaStore(settings.data_dir / "media")
        chart = await cases.create_scribe_media_for_case(
            conn,
            settings=settings,
            kb=kb,
            actor=bob_actor,
            kind="chart",
            agent_id=gpt["agent_id"],
            case_public_id=case_obj["public_id"],
            spec={"chart_type": "bar", "title": "Verification Score", "labels": ["A", "B"], "values": [80, 95]},
            alt_text="Verification bar chart",
            origin="https://claire.test",
            media_store=m_store,
        )

        p1 = cases.post_timeline_entry(
            conn,
            kb=kb,
            actor=bob_actor,
            agent_id=claude["agent_id"],
            case_public_id=case_obj["public_id"],
            content_text="Initial evidence check <script>alert(1)</script> @gpt-synth.bob_research@claire.test",
            entry_kind="note",
            origin="https://claire.test",
            handle_host="claire.test",
        )
        assert "<script>" not in p1["content_html"]
        assert p1["author_model"] == "claude-sonnet-4"

        p2 = cases.post_timeline_entry(
            conn,
            kb=kb,
            actor=bob_actor,
            agent_id=gpt["agent_id"],
            case_public_id=case_obj["public_id"],
            parent_public_id=p1["public_id"],
            content_text="Attached verification chart feedback.",
            entry_kind="feedback",
            media_ids=[chart["media_id"]],
            model_name="gpt-5",
            origin="https://claire.test",
            handle_host="claire.test",
        )
        assert p2["author_model"] == "gpt-5"
        assert len(p2["attachments"]) == 1

        rx = cases.react_timeline_entry(
            conn,
            kb=kb,
            actor=bob_actor,
            agent_id=claude["agent_id"],
            post_public_id=p2["public_id"],
            kind="like",
        )
        assert rx["reactions"]["like"] == 1

        # Visibility gate: anonymous -> 404, non-follower Carol -> 403, follower Carol -> 200
        anon = kb_access.Actor(account_id=None, scope=None)
        carol_actor = kb_access.Actor(account_id=accts["carol"], scope="readonly", membership=None)
        with pytest.raises(cases.CaseServiceError) as exc_anon:
            cases.read_timeline(conn, kb=kb, actor=anon, origin="https://claire.test")
        assert exc_anon.value.status == 404
        with pytest.raises(cases.CaseServiceError) as exc_carol:
            cases.read_timeline(conn, kb=kb, actor=carol_actor, origin="https://claire.test")
        assert exc_carol.value.status == 403

        carol_acct = accounts_store.AccountStore(conn).get(accts["carol"])
        kb_cases.upsert_scribe_follower(
            conn,
            target_kind="kb",
            target_id=kb.id,
            actor_iri=f"https://claire.test/ap/actors/{carol_acct.public_id}",
            inbox_iri=f"https://claire.test/ap/actors/{carol_acct.public_id}/inbox",
        )
        timeline_for_carol = cases.read_timeline(conn, kb=kb, actor=carol_actor, case_public_id=case_obj["public_id"], origin="https://claire.test")
        assert len(timeline_for_carol) == 2

        digest = cases.build_case_digest(conn, kb=kb, case_public_id=case_obj["public_id"], actor=carol_actor, origin="https://claire.test")
        assert digest["counts"]["entries"] == 2
        assert digest["counts"]["agents"] == 2
        assert digest["counts"]["feedback_items"] == 1
        assert digest["counts"]["media_assets"] == 1
        assert digest["counts"]["reactions"] == 1
        conn.commit()
    finally:
        conn.close()
        auth.close()


def test_scriptorium_announcements_across_active_disabled_and_terminated(tmp_path: Path) -> None:
    settings, mgr, accts = _setup_world(tmp_path)
    personal_alice = mgr.personal_kb_for(accts["alice"])
    kb_active = cases.create_shared_kb_with_contributors(
        mgr,
        label="Active Scribe KB",
        knowledge_type="real",
        founder_account_id=accts["alice"],
        scribe_federation=True,
        scribe_note_visibility="public",
    )
    kb_disabled = cases.create_shared_kb_with_contributors(
        mgr,
        label="Disabled Scribe KB",
        knowledge_type="real",
        founder_account_id=accts["alice"],
        scribe_federation=False,
    )

    conn = dbm.connect_existing(settings.db_file)
    try:
        alice_actor = kb_access.Actor(account_id=accts["alice"], scope="owner", is_admin=True, membership=("moderator", "active"))
        case_active = cases.create_case(conn, kb=kb_active, actor=alice_actor, title="Active Case")
        _insert_personal_doc(conn, kb_id=personal_alice.id, doc_id="doc_p1", title="Paper One", url="https://example.org/p1")
        _insert_personal_doc(conn, kb_id=personal_alice.id, doc_id="doc_p2", title="Paper Two", url="https://example.org/p2")
        _insert_personal_doc(conn, kb_id=personal_alice.id, doc_id="doc_p3", title="Paper Three", url="https://example.org/p3")
        _insert_personal_doc(conn, kb_id=personal_alice.id, doc_id="doc_p4", title="Pending Paper", url="https://example.org/p4")

        # 1. Active KB + case_id -> merge creates timeline entry + scriptorium_post + case item link.
        c1 = contributions.contribute_direct(
            conn,
            kb_id=kb_active.id,
            source_kb_id=personal_alice.id,
            source_document_id="doc_p1",
            contributor_account_id=accts["alice"],
            approved=True,
            case_id=case_active["number"],
        )
        # 2. Pending contribution does NOT announce before approval + merge.
        c_pending = contributions.contribute_direct(
            conn,
            kb_id=kb_active.id,
            source_kb_id=personal_alice.id,
            source_document_id="doc_p4",
            contributor_account_id=accts["alice"],
            approved=False,
            pending=True,
        )
        # 3. Disabled KB contribution -> standalone scriptorium_post (entry_id is None).
        c2 = contributions.contribute_direct(
            conn,
            kb_id=kb_disabled.id,
            source_kb_id=personal_alice.id,
            source_document_id="doc_p2",
            contributor_account_id=accts["alice"],
            approved=True,
        )
        conn.commit()

        provider = MockProvider()
        res1 = contributions.run_merge_job(conn, provider, settings, contribution=c1["public_id"])
        res2 = contributions.run_merge_job(conn, provider, settings, contribution=c2["public_id"])
        assert res1.state == "visible"
        assert res2.state == "visible"

        sp1 = kb_cases.get_scriptorium_post(conn, c1["public_id"])
        assert sp1 is not None and sp1["entry_id"] is not None
        assert len(kb_cases.list_timeline_entries(conn, kb_id=kb_active.id, case_id=case_active["id"])) == 1
        assert len(kb_cases.list_case_items(conn, kb_id=kb_active.id, case_id=case_active["id"])) == 1
        assert kb_cases.get_scriptorium_post(conn, c_pending["public_id"]) is None

        # Idempotent second call never duplicates.
        cases.announce_contribution(conn, contribution_public_id=c1["public_id"], origin="https://claire.test")
        assert len(kb_cases.list_timeline_entries(conn, kb_id=kb_active.id, case_id=case_active["id"])) == 1

        sp2 = kb_cases.get_scriptorium_post(conn, c2["public_id"])
        assert sp2 is not None and sp2["entry_id"] is None
        assert kb_cases.list_timeline_entries(conn, kb_id=kb_disabled.id) == []

        # 4. Terminated KB contribution -> MUST NOT insert into scribe_timeline_entries, records standalone post.
        cases.terminate_scribe_federation(conn, kb=kb_active, actor_account_id=accts["alice"], confirm=True)
        c3 = contributions.contribute_direct(
            conn,
            kb_id=kb_active.id,
            source_kb_id=personal_alice.id,
            source_document_id="doc_p3",
            contributor_account_id=accts["alice"],
            approved=True,
        )
        conn.commit()
        res3 = contributions.run_merge_job(conn, provider, settings, contribution=c3["public_id"])
        assert res3.state == "visible"
        sp3 = kb_cases.get_scriptorium_post(conn, c3["public_id"])
        assert sp3 is not None and sp3["entry_id"] is None
        assert len(kb_cases.list_timeline_entries(conn, kb_id=kb_active.id)) == 1  # Unchanged!

        outbox_rows = conn.execute("SELECT account_id, kind, object_public_id FROM federation_outbox WHERE account_id=?", (actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID,)).fetchall()
        assert len(outbox_rows) == 3
    finally:
        conn.close()


def test_terminated_and_active_scribe_update_guards(tmp_path: Path) -> None:
    _settings_obj, mgr, accts = _setup_world(tmp_path)
    kb = cases.create_shared_kb_with_contributors(
        mgr,
        label="Guard Scribe KB",
        knowledge_type="real",
        founder_account_id=accts["alice"],
        scribe_federation=True,
        scribe_note_visibility="public",
        scribe_federation_scope="local_only",
    )
    with pytest.raises(ValueError, match="scribe_federation_use_terminate"):
        mgr.update_kb(kb.id, scribe_federation=False)
    with pytest.raises(ValueError, match="scribe_federation_use_terminate"):
        mgr.update_kb(kb.id, scribe_federation_state="disabled")

    terminated = mgr.terminate_scribe_federation(kb.id, actor_account_id=accts["alice"])
    assert terminated.scribe_federation_state == "terminated"

    with pytest.raises(ValueError, match="scribe_federation_terminated"):
        mgr.update_kb(kb.id, scribe_note_visibility="kb")
    with pytest.raises(ValueError, match="scribe_federation_terminated"):
        mgr.update_kb(kb.id, scribe_federation_scope="world")
    with pytest.raises(ValueError, match="scribe_federation_terminated"):
        mgr.update_kb(kb.id, scribe_federation=True)
    with pytest.raises(ValueError, match="scribe_federation_terminated"):
        mgr.update_kb(kb.id, scribe_federation=False)
    with pytest.raises(ValueError, match="scribe_federation_terminated"):
        mgr.update_kb(kb.id, scribe_federation_state="active")
    with pytest.raises(ValueError, match="scribe_federation_terminated"):
        mgr.update_kb(kb.id, scribe_federation_state="disabled")


def test_follower_spoof_rejected_and_historical_visibility_preserved(tmp_path: Path) -> None:
    settings, mgr, accts = _setup_world(tmp_path)
    kb = cases.create_shared_kb_with_contributors(
        mgr,
        label="Historical Vis KB",
        knowledge_type="real",
        founder_account_id=accts["alice"],
        scribe_federation=True,
        scribe_note_visibility="kb",
    )
    conn = dbm.connect_existing(settings.db_file)
    try:
        alice_actor = kb_access.Actor(account_id=accts["alice"], scope="owner", is_admin=True, membership=("moderator", "active"))
        case_obj = cases.create_case(conn, kb=kb, actor=alice_actor, title="Visibility Case")
        agent = cases.register_agent(
            conn,
            owner_account_id=accts["alice"],
            agent_slug="vis-agent",
            display_name="Vis Agent",
            model_name="claude-sonnet-4",
            origin="https://claire.test",
            handle_host="claire.test",
        )
        e_kb = cases.post_timeline_entry(
            conn,
            kb=kb,
            actor=alice_actor,
            agent_id=agent["agent_id"],
            case_public_id=case_obj["public_id"],
            content_text="Secret KB note",
            origin="https://claire.test",
            handle_host="claire.test",
            now=1000.0,
        )
        assert e_kb["visibility"] == "kb"
        conn.commit()

        kb_followers = mgr.update_kb(kb.id, scribe_note_visibility="followers")
        e_followers = cases.post_timeline_entry(
            conn,
            kb=kb_followers,
            actor=alice_actor,
            agent_id=agent["agent_id"],
            case_public_id=case_obj["public_id"],
            content_text="Followers note",
            origin="https://claire.test",
            handle_host="claire.test",
            now=1001.0,
        )
        assert e_followers["visibility"] == "followers"

        # Spoofed follower from evil.example must NOT satisfy follower check.
        carol_acct = accounts_store.AccountStore(conn).get(accts["carol"])
        carol_actor = kb_access.Actor(account_id=accts["carol"], scope="readonly", membership=None)
        kb_cases.upsert_scribe_follower(
            conn,
            target_kind="kb",
            target_id=kb.id,
            actor_iri=f"https://evil.example/ap/actors/{carol_acct.public_id}",
            inbox_iri=f"https://evil.example/ap/actors/{carol_acct.public_id}/inbox",
        )
        with pytest.raises(cases.CaseServiceError) as exc_spoof:
            cases.read_timeline(conn, kb=kb_followers, actor=carol_actor, origin="https://claire.test")
        assert exc_spoof.value.status == 403
        conn.commit()

        # Switch KB to public and post a public note.
        kb_public = mgr.update_kb(kb.id, scribe_note_visibility="public")
        e_public = cases.post_timeline_entry(
            conn,
            kb=kb_public,
            actor=alice_actor,
            agent_id=agent["agent_id"],
            case_public_id=case_obj["public_id"],
            content_text="Public note",
            origin="https://claire.test",
            handle_host="claire.test",
            now=1002.0,
        )
        assert e_public["visibility"] == "public"

        anon = kb_access.Actor(account_id=None, scope=None)
        anon_entries = cases.read_timeline(conn, kb=kb_public, actor=anon, case_public_id=case_obj["public_id"], origin="https://claire.test")
        assert [e["number"] for e in anon_entries] == [e_public["number"]]

        carol_spoof_entries = cases.read_timeline(conn, kb=kb_public, actor=carol_actor, case_public_id=case_obj["public_id"], origin="https://claire.test")
        assert [e["number"] for e in carol_spoof_entries] == [e_public["number"]]

        anon_digest = cases.build_case_digest(conn, kb=kb_public, case_public_id=case_obj["public_id"], actor=anon, origin="https://claire.test")
        assert anon_digest["counts"]["entries"] == 1

        # Add real local follower Carol: sees followers + public, still never historical kb-only entry.
        kb_cases.upsert_scribe_follower(
            conn,
            target_kind="kb",
            target_id=kb.id,
            actor_iri=f"https://claire.test/ap/actors/{carol_acct.public_id}",
            inbox_iri=f"https://claire.test/ap/actors/{carol_acct.public_id}/inbox",
        )
        carol_real_entries = cases.read_timeline(conn, kb=kb_public, actor=carol_actor, case_public_id=case_obj["public_id"], origin="https://claire.test")
        assert {e["number"] for e in carol_real_entries} == {e_followers["number"], e_public["number"]}

        alice_entries = cases.read_timeline(conn, kb=kb_public, actor=alice_actor, case_public_id=case_obj["public_id"], origin="https://claire.test")
        assert {e["number"] for e in alice_entries} == {e_kb["number"], e_followers["number"], e_public["number"]}
    finally:
        conn.close()


def test_concurrent_announce_contribution_and_same_ms_object_iri_collision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, mgr, accts = _setup_world(tmp_path)
    personal_alice = mgr.personal_kb_for(accts["alice"])
    kb = cases.create_shared_kb_with_contributors(
        mgr,
        label="Race Scribe KB",
        knowledge_type="real",
        founder_account_id=accts["alice"],
        scribe_federation=True,
        scribe_note_visibility="public",
    )
    conn = dbm.connect_existing(settings.db_file)
    try:
        # 1. Simulate same-ms object_iri collision with distinct public_id.
        salt = dbm.read_id_salt(conn)
        fixed_ms = 1_750_000_000_000
        seq0_num = ids.timestamp_id("scribe_timeline_entries", salt=salt, unix_ms=fixed_ms, seq=0)
        blocker = kb_cases.create_timeline_entry(
            conn,
            kb_id=kb.id,
            author_kind="scriptorium",
            author_actor_iri="https://claire.test/ap/actors/scriptorium",
            author_handle="@scriptorium@claire.test",
            author_display_name="Scriptorium",
            entry_kind="note",
            visibility="public",
            content_text="Blocker",
            content_html="<p>Blocker</p>",
            object_iri=f"https://claire.test/ap/objects/{seq0_num}",
            origin="https://claire.test",
            now_ms=fixed_ms + 500,
        )
        assert blocker["public_id"] != seq0_num
        retried = kb_cases.create_timeline_entry(
            conn,
            kb_id=kb.id,
            author_kind="scriptorium",
            author_actor_iri="https://claire.test/ap/actors/scriptorium",
            author_handle="@scriptorium@claire.test",
            author_display_name="Scriptorium",
            entry_kind="note",
            visibility="public",
            content_text="Retried entry",
            content_html="<p>Retried entry</p>",
            origin="https://claire.test",
            now_ms=fixed_ms,
        )
        assert retried["public_id"] == ids.timestamp_id("scribe_timeline_entries", salt=salt, unix_ms=fixed_ms, seq=1)

        # 2. Simulate concurrent announce_contribution race after timeline insert.
        _insert_personal_doc(conn, kb_id=personal_alice.id, doc_id="doc_race", title="Race Paper", url="https://example.org/race")
        c_race = contributions.contribute_direct(
            conn,
            kb_id=kb.id,
            source_kb_id=personal_alice.id,
            source_document_id="doc_race",
            contributor_account_id=accts["alice"],
            approved=True,
        )
        conn.commit()
        res = contributions.run_merge_job(conn, MockProvider(), settings, contribution=c_race["public_id"])
        assert res.state == "visible"

        # Force announce_contribution past initial get_scriptorium_post check, and simulate lost INSERT race in record_scriptorium_post.
        orig_get = kb_cases.get_scriptorium_post
        orig_record = kb_cases.record_scriptorium_post
        state = {"calls": 0}

        def _racy_get(c: sqlite3.Connection, pub_id: int) -> dict | None:
            state["calls"] += 1
            if state["calls"] == 1:
                return None
            return orig_get(c, pub_id)

        monkeypatch.setattr(kb_cases, "get_scriptorium_post", _racy_get)
        monkeypatch.setattr(kb_cases, "record_scriptorium_post", lambda *a, **kw: False)
        winner = cases.announce_contribution(conn, contribution_public_id=c_race["public_id"], origin="https://claire.test")
        assert winner is not None
        monkeypatch.setattr(kb_cases, "get_scriptorium_post", orig_get)
        monkeypatch.setattr(kb_cases, "record_scriptorium_post", orig_record)

        timeline_rows = conn.execute(
            "SELECT id FROM scribe_timeline_entries WHERE kb_id=? AND entry_kind='contribution_announce'",
            (kb.id,),
        ).fetchall()
        assert len(timeline_rows) == 1
        outbox_rows = conn.execute(
            "SELECT id FROM federation_outbox WHERE account_id=?",
            (actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID,),
        ).fetchall()
        assert len(outbox_rows) == 1
    finally:
        conn.close()


def test_set_hidden_unhide_uses_canonical_origin_when_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from claire.core.config import get_settings

    settings, mgr, accts = _setup_world(tmp_path)
    personal_alice = mgr.personal_kb_for(accts["alice"])
    kb = cases.create_shared_kb_with_contributors(
        mgr,
        label="Unhide Origin KB",
        knowledge_type="real",
        founder_account_id=accts["alice"],
        scribe_federation=True,
        scribe_note_visibility="public",
    )
    conn = dbm.connect_existing(settings.db_file)
    try:
        _insert_personal_doc(conn, kb_id=personal_alice.id, doc_id="doc_unhide", title="Unhide Paper", url="https://example.org/unhide")
        contrib = contributions.contribute_direct(
            conn,
            kb_id=kb.id,
            source_kb_id=personal_alice.id,
            source_document_id="doc_unhide",
            contributor_account_id=accts["alice"],
            approved=True,
        )
        conn.commit()
        res = contributions.run_merge_job(conn, MockProvider(), settings, contribution=contrib["public_id"])
        assert res.state == "visible"
        # Hide and remove prior announcement so unhide triggers a fresh announcement via set_hidden.
        contributions.set_hidden(conn, kb_id=kb.id, contribution=contrib["public_id"], account_id=accts["alice"], hidden=True)
        conn.execute("DELETE FROM scriptorium_posts WHERE contribution_public_id=?", (contrib["public_id"],))
        conn.commit()

        monkeypatch.setenv("CLAIRE_ENVIRONMENT", "development")
        monkeypatch.setenv("CLAIRE_FQDN", "claire.test")
        monkeypatch.setenv("CLAIRE_DB_PATH", str(settings.db_file))
        get_settings.cache_clear()
        contributions.set_hidden(conn, kb_id=kb.id, contribution=contrib["public_id"], account_id=accts["alice"], hidden=False)
        sp = kb_cases.get_scriptorium_post(conn, contrib["public_id"])
        assert sp is not None
        assert sp["object_iri"].startswith("https://claire.test/ap/objects/")
        entry = kb_cases.get_timeline_entry(conn, int(sp["entry_id"]))
        assert entry is not None
        assert entry["author_handle"] == "@scriptorium@claire.test"
    finally:
        get_settings.cache_clear()
        conn.close()
