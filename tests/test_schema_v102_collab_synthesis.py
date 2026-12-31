"""Store and schema migration tests for claire.db v102 (real-time multi-agent collaboration, synthesis, events, and guardrails)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from claire.core import ids
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import actor_keys, auth_db, db as dbm, kb_cases
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import SecretService, reset_secret_service


def _settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="claire.test",
    )


@pytest.fixture(autouse=True)
def _reset_secrets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "44" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def test_schema_v102_migration_and_idempotency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "claire.db"
    v102_tables = (
        "case_webhook_deliveries",
        "case_webhooks",
        "case_event_cursors",
        "case_events",
        "case_synthesis_claims",
        "case_synthesis_rounds",
    )
    with monkeypatch.context() as m:
        m.setattr(dbm, "SCHEMA_VERSION", 101)
        m.setattr(dbm, "_migrate_v102_realtime_collab_synthesis_and_guardrails", lambda conn: None)
        conn = dbm.connect(db_file)
        try:
            dbm.init_db(conn)
            assert dbm.stored_schema_version(conn) == 101

            # Strip v102 DDL created by SCHEMA so this pre-upgrade fixture genuinely represents a v101 database.
            for tbl in v102_tables:
                conn.execute(f"DROP TABLE IF EXISTS {tbl}")
            conn.execute("DROP TABLE IF EXISTS kb_cases")
            conn.execute(
                """
                CREATE TABLE kb_cases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    public_id INTEGER UNIQUE NOT NULL,
                    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'resolved', 'archived')),
                    created_by_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    resolved_at REAL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kb_cases_kb ON kb_cases(kb_id, public_id DESC)")

            salt = dbm.read_id_salt(conn)
            cid = ids.timestamp_id("kb_cases", salt=salt, unix_ms=1_760_000_000_000, seq=0)
            conn.execute(
                "INSERT INTO kb_cases (public_id, kb_id, title, summary, status, created_by_account_id, created_at, updated_at) VALUES (?, 0, 'Pre-v102 Case', 'Legacy', 'open', 1, 100.0, 100.0)",
                (cid,),
            )
            conn.commit()

            pre_cols = {r[1] for r in conn.execute("PRAGMA table_info(kb_cases)")}
            assert not ({"turn_budget_limit", "turns_used", "breaker_state", "breaker_reason", "breaker_updated_at", "breaker_updated_by_account_id"} & pre_cols)
            pre_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert not (set(v102_tables) & pre_tables)
        finally:
            conn.close()

    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == 102
        dump_first = list(conn.iterdump())
        dbm.init_db(conn)
        assert list(conn.iterdump()) == dump_first

        kb_case_cols = {r[1] for r in conn.execute("PRAGMA table_info(kb_cases)")}
        assert {
            "turn_budget_limit",
            "turns_used",
            "breaker_state",
            "breaker_reason",
            "breaker_updated_at",
            "breaker_updated_by_account_id",
        } <= kb_case_cols

        legacy_case = kb_cases.get_case(conn, 1)
        assert legacy_case is not None
        assert legacy_case["turn_budget_limit"] is None
        assert legacy_case["turns_used"] == 0
        assert legacy_case["turns_remaining"] is None
        assert legacy_case["breaker_state"] == "closed"
        assert legacy_case["breaker_reason"] == ""

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert set(v102_tables) <= tables

        cursor_cols = {r[1] for r in conn.execute("PRAGMA table_info(case_event_cursors)")}
        assert cursor_cols == {"kb_id", "case_scope_id", "consumer_key", "last_acked_event_id", "updated_at"}
        assert "lease_seconds" not in cursor_cols
        assert "leased_until" not in cursor_cols
    finally:
        conn.close()


def test_kb_cases_store_synthesis_events_cursors_webhooks_and_retention(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(dbm.ADMIN_ACCOUNT_ID, username="alice_admin", display_name="Alice", now=100.0)
        mgr = KnowledgeBaseManager(settings)
        kb = mgr.define_kb(
            "Collab Store KB",
            knowledge_type="real",
            is_public=True,
            account_id=dbm.ADMIN_ACCOUNT_ID,
            scribe_federation=True,
            scribe_note_visibility="kb",
        )
        agent = kb_cases.create_agent_identity(
            conn,
            owner_account_id=dbm.ADMIN_ACCOUNT_ID,
            owner_username="alice_admin",
            agent_slug="agent-one",
            display_name="Agent One",
            now=101.0,
        )
        case_row = kb_cases.create_case(
            conn,
            kb_id=kb.id,
            title="Guardrail Test Case",
            turn_budget_limit=2,
            now=102.0,
        )
        assert case_row["turns_remaining"] == 2

        ok1, c1, exh1 = kb_cases.consume_case_turn(conn, int(case_row["id"]), now=103.0)
        assert (ok1, exh1) == (True, False)
        assert c1 is not None and c1["turns_used"] == 1 and c1["turns_remaining"] == 1

        ok2, c2, exh2 = kb_cases.consume_case_turn(conn, int(case_row["id"]), now=104.0)
        assert (ok2, exh2) == (True, True)
        assert c2 is not None and c2["turns_used"] == 2 and c2["turns_remaining"] == 0

        ok3, c3, exh3 = kb_cases.consume_case_turn(conn, int(case_row["id"]), now=105.0)
        assert (ok3, exh3) == (False, False)
        assert c3 is not None and c3["turns_used"] == 2

        # Moderator resets turns and opens/closes circuit breaker.
        paused = kb_cases.update_case_guardrails(
            conn,
            int(case_row["id"]),
            breaker_state="open",
            breaker_reason="Manual pause",
            turn_budget_limit=None,
            reset_turns=True,
            updated_by_account_id=dbm.ADMIN_ACCOUNT_ID,
            now=106.0,
        )
        assert paused is not None
        assert paused["breaker_state"] == "open"
        assert paused["turns_used"] == 0
        assert paused["turn_budget_limit"] is None
        ok_open, _, _ = kb_cases.consume_case_turn(conn, int(case_row["id"]), now=107.0)
        assert ok_open is False

        # Synthesis rounds and claims CRUD.
        r1 = kb_cases.create_synthesis_round(
            conn,
            kb_id=kb.id,
            case_id=int(case_row["id"]),
            round_number=1,
            topic="Initial synthesis",
            initiated_by_account_id=dbm.ADMIN_ACCOUNT_ID,
            initiated_by_agent_id=int(agent["id"]),
            now=108.0,
        )
        claim1 = kb_cases.create_synthesis_claim(
            conn,
            kb_id=kb.id,
            case_id=int(case_row["id"]),
            round_id=int(r1["id"]),
            author_account_id=dbm.ADMIN_ACCOUNT_ID,
            author_agent_id=int(agent["id"]),
            claim_kind="tension",
            stance="propose",
            statement="Conflicting docking dates",
            confidence=0.6,
            now=109.0,
        )
        assert len(claim1["claim_id"]) >= 16
        assert kb_cases.resolve_synthesis_claims(conn, case_id=int(case_row["id"]), claim_ids=[int(claim1["id"])], now=110.0) == 1
        assert (claim_row := kb_cases.get_synthesis_claim(conn, int(claim1["id"]))) is not None
        assert claim_row["status"] == "resolved"
        assert kb_cases.supersede_open_synthesis_rounds(conn, case_id=int(case_row["id"]), now=111.0) == 1

        # Webhooks encrypted secret isolation + delivery retention + event retention preserving pending deliveries.
        secret_svc = SecretService(key_path=settings.data_dir / "auth" / "master.key")
        wh_pub = ids.timestamp_id("case_webhooks", salt=dbm.read_id_salt(conn), unix_ms=1_760_000_001_000, seq=0)
        sealed = secret_svc.encrypt("whsec_test_secret", f"case_webhook|{kb.id}|{wh_pub}")
        wh = kb_cases.create_case_webhook(
            conn,
            kb_id=kb.id,
            created_by_account_id=dbm.ADMIN_ACCOUNT_ID,
            url="https://hooks.example.org/claire",
            events=("*",),
            secret_ciphertext=sealed.ciphertext,
            secret_nonce=sealed.nonce,
            secret_key_version=sealed.key_version,
            secret_fingerprint=secret_svc.compute_fingerprint("whsec_test_secret", purpose="case_webhook"),
            public_id=wh_pub,
            now=112.0,
        )
        assert "secret_ciphertext" not in wh
        assert "secret_nonce" not in wh
        mat = kb_cases.get_case_webhook_secret_material(conn, int(wh["id"]))
        assert mat is not None and secret_svc.decrypt(mat["secret_ciphertext"], mat["secret_nonce"], f"case_webhook|{kb.id}|{wh_pub}").decode("utf-8") == "whsec_test_secret"

        # Record 5 events with max_per_kb=2; pin event #1 with a pending webhook delivery so it is preserved.
        ev1 = kb_cases.record_case_event(conn, kb_id=kb.id, case_id=int(case_row["id"]), event_type="case.created", visibility="kb", payload={"n": 1}, max_per_kb=2, now=120.0)
        kb_cases.enqueue_case_webhook_delivery(conn, webhook_id=int(wh["id"]), kb_id=kb.id, event_id=int(ev1["id"]), event_type="case.created", payload={"n": 1}, max_per_webhook=3, now=120.0)
        for idx in range(2, 6):
            ev = kb_cases.record_case_event(conn, kb_id=kb.id, case_id=int(case_row["id"]), event_type="case.updated", visibility="kb", payload={"n": idx}, max_per_kb=2, now=120.0 + idx)
            deliv = kb_cases.enqueue_case_webhook_delivery(conn, webhook_id=int(wh["id"]), kb_id=kb.id, event_id=int(ev["id"]), event_type="case.updated", payload={"n": idx}, max_per_webhook=3, now=120.0 + idx)
            assert deliv is not None
            kb_cases.update_webhook_delivery(conn, deliv["delivery_id"], status="delivered", now=130.0 + idx)

        kept_events = kb_cases.list_case_events(conn, kb_id=kb.id, after_id=0, limit=20)
        kept_ids = [e["id"] for e in kept_events]
        assert int(ev1["id"]) in kept_ids
        assert len(kept_ids) == 3  # 2 newest + 1 pinned by pending delivery

        # Monotonic cursor ack across isolated case scopes.
        c_global = kb_cases.ack_case_event_cursor(conn, kb_id=kb.id, case_scope_id=0, consumer_key=f"agent:{agent['agent_id']}", ack_event_id=5, now=140.0)
        assert c_global["changed"] is True and c_global["last_acked_event_id"] == 5
        c_stale = kb_cases.ack_case_event_cursor(conn, kb_id=kb.id, case_scope_id=0, consumer_key=f"agent:{agent['agent_id']}", ack_event_id=2, now=141.0)
        assert c_stale["changed"] is False and c_stale["last_acked_event_id"] == 5
        c_case = kb_cases.ack_case_event_cursor(conn, kb_id=kb.id, case_scope_id=int(case_row["id"]), consumer_key=f"agent:{agent['agent_id']}", ack_event_id=2, now=142.0)
        assert c_case["changed"] is True and c_case["last_acked_event_id"] == 2
        conn.commit()
    finally:
        conn.close()


def test_account_purge_revokes_agents_and_deletes_actor_keys(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
    secret = SecretService(key_path=settings.data_dir / "auth" / "master.key")
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(dbm.ADMIN_ACCOUNT_ID, username="alice_admin", display_name="Alice", now=100.0)
        bob = accounts_store.create_member_account(conn, username="bob_member", display_name="Bob", db_path=settings.db_file, now=101.0)
        bob_acct = store.get(bob.account_id)
        assert bob_acct.username is not None
        ag1 = kb_cases.create_agent_identity(conn, owner_account_id=bob.account_id, owner_username=bob_acct.username, agent_slug="bob-a", display_name="Bob A", now=102.0)
        ag2 = kb_cases.create_agent_identity(conn, owner_account_id=bob.account_id, owner_username=bob_acct.username, agent_slug="bob-b", display_name="Bob B", now=103.0)
        kb_cases.update_agent_identity(conn, int(ag2["id"]), status="paused", now=104.0)
        actor_keys.ensure_agent_actor_keys(auth, int(ag1["key_slot"]), secret, now=102.0)
        actor_keys.ensure_agent_actor_keys(auth, int(ag2["key_slot"]), secret, now=103.0)
        conn.commit()

        store.purge(bob.account_id, data_dir=settings.data_dir, skip_federated_delete=True, now=110.0)

        ag1_after = kb_cases.get_agent_identity(conn, int(ag1["id"]))
        ag2_after = kb_cases.get_agent_identity(conn, int(ag2["id"]))
        assert ag1_after is not None and ag1_after["status"] == "revoked"
        assert ag2_after is not None and ag2_after["status"] == "revoked"
        assert actor_keys.load_agent_actor_keys(auth, int(ag1["key_slot"]), secret) == []
        assert actor_keys.load_agent_actor_keys(auth, int(ag2["key_slot"]), secret) == []
    finally:
        auth.close()
        conn.close()


def test_delete_kb_cleans_up_cases_events_and_webhooks_without_fk_cascade(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        accounts_store.AccountStore(conn).complete_setup(dbm.ADMIN_ACCOUNT_ID, username="alice_admin", display_name="Alice", now=100.0)
        conn.close()

        mgr = KnowledgeBaseManager(settings)
        kb = mgr.define_kb(
            "Delete Cleanup KB",
            knowledge_type="real",
            is_public=True,
            account_id=dbm.ADMIN_ACCOUNT_ID,
            scribe_federation=True,
            scribe_note_visibility="kb",
        )
        conn = dbm.connect_existing(settings.db_file)
        try:
            case_row = kb_cases.create_case(conn, kb_id=kb.id, title="Temp Case", now=101.0)
            r1 = kb_cases.create_synthesis_round(conn, kb_id=kb.id, case_id=int(case_row["id"]), round_number=1, now=102.0)
            kb_cases.create_synthesis_claim(conn, kb_id=kb.id, case_id=int(case_row["id"]), round_id=int(r1["id"]), claim_kind="hypothesis", statement="Test claim", now=103.0)
            ev = kb_cases.record_case_event(conn, kb_id=kb.id, case_id=int(case_row["id"]), event_type="case.created", visibility="kb", payload={"ok": True}, now=104.0)
            kb_cases.ack_case_event_cursor(conn, kb_id=kb.id, case_scope_id=0, consumer_key="account:1", ack_event_id=int(ev["id"]), now=105.0)
            wh = kb_cases.create_case_webhook(conn, kb_id=kb.id, created_by_account_id=1, url="https://hooks.example.org/x", secret_ciphertext=b"c", secret_nonce=b"n", secret_fingerprint="12345678", now=106.0)
            kb_cases.enqueue_case_webhook_delivery(conn, webhook_id=int(wh["id"]), kb_id=kb.id, event_id=int(ev["id"]), event_type="case.created", payload=json.dumps({"ok": True}), now=106.0)
            conn.commit()
        finally:
            conn.close()

        mgr.delete_kb(kb.id, purge=False)

        conn = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            for tbl in ("kb_cases", "case_synthesis_rounds", "case_synthesis_claims", "case_events", "case_event_cursors", "case_webhooks", "case_webhook_deliveries"):
                cnt = int(conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE kb_id=?", (kb.id,)).fetchone()[0])
                assert cnt == 0, f"Orphan rows in {tbl}"
        finally:
            conn.close()
    except BaseException:
        raise
