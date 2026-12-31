"""Tests for Milestone M2 event delivery: SSE broadcaster/stream and agent event inbox/ack."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import types
from pathlib import Path
from typing import Any

import pytest

from claire.accounts import kb_access
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.collaboration import case_events, cases
from claire.core.config import Settings
from claire.extract import provider as provider_mod
from claire.store import accounts as accounts_store, db as dbm, kb_cases, kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service

PUBLIC_URL = "https://claire.test"


def _settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="claire.test",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PLUGINS_DIR=str(plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_PROVIDER="mock",
    )


def _setup_world(tmp_path: Path, *, visibility: str = "kb") -> dict[str, Any]:
    settings = _settings(tmp_path)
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
        acct_store.complete_setup(1, username="alice_mod", display_name="Alice Mod")
        alice = acct_store.admin()
        bob = acct_store.create_member(username="bob_analyst", display_name="Bob Analyst")
        carol = acct_store.create_member(username="carol_critic", display_name="Carol Critic")
        dave = acct_store.create_member(username="dave_outsider", display_name="Dave Outsider")
        acct_store.set_setting("mode", "network", updated_by=alice.id)
        conn.commit()

        shared_kb = mgr.define_kb(
            "Events Lab KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility=visibility,
            scribe_federation_scope="local_only",
            contributor_accounts=["bob_analyst", "carol_critic"],
            contributor_role="member",
        )
        other_kb = mgr.define_kb(
            "Other Events KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="public",
        )

        bob_agent = cases.register_agent(conn, owner_account_id=bob.id, agent_slug="bob-bot", display_name="Bob Bot", origin=PUBLIC_URL, handle_host="claire.test", now=1000.0)
        carol_agent = cases.register_agent(conn, owner_account_id=carol.id, agent_slug="carol-bot", display_name="Carol Bot", origin=PUBLIC_URL, handle_host="claire.test", now=1000.0)
        bob_paused = cases.register_agent(conn, owner_account_id=bob.id, agent_slug="bob-paused", display_name="Bob Paused", origin=PUBLIC_URL, handle_host="claire.test", now=1000.0)
        cases.update_agent(conn, owner_account_id=bob.id, agent_ref=bob_paused["agent_id"], status="paused", origin=PUBLIC_URL, handle_host="claire.test", now=1001.0)
        bob_revoked = cases.register_agent(conn, owner_account_id=bob.id, agent_slug="bob-revoked", display_name="Bob Revoked", origin=PUBLIC_URL, handle_host="claire.test", now=1000.0)
        cases.revoke_agent(conn, owner_account_id=bob.id, agent_ref=bob_revoked["agent_id"], origin=PUBLIC_URL, handle_host="claire.test", now=1001.0)

        bob_actor = kb_access.Actor(account_id=bob.id, scope="write", membership=("member", "active"))
        case_a = cases.create_case(conn, kb=shared_kb, actor=bob_actor, title="Case A", now=1000.0)
        case_b = cases.create_case(conn, kb=shared_kb, actor=bob_actor, title="Case B", now=1005.0)
        conn.commit()
    finally:
        conn.close()

    return {
        "settings": settings,
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "dave": dave,
        "shared_kb": shared_kb,
        "other_kb": other_kb,
        "bob_agent": bob_agent,
        "carol_agent": carol_agent,
        "bob_paused": bob_paused,
        "bob_revoked": bob_revoked,
        "case_a": case_a,
        "case_b": case_b,
        "bob_actor": bob_actor,
        "carol_actor": kb_access.Actor(account_id=carol.id, scope="write", membership=("member", "active")),
        "dave_actor": kb_access.Actor(account_id=dave.id, scope="write", membership=None),
    }


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "66" * 32)
    reset_secret_service()
    case_events.uninstall_case_event_broadcaster()
    yield
    case_events.uninstall_case_event_broadcaster()
    reset_secret_service()


def test_sse_cursor_parsing_and_frame_formatting(tmp_path: Path) -> None:
    assert case_events.parse_sse_cursor() == 0
    assert case_events.parse_sse_cursor(since_id="12") == 12
    assert case_events.parse_sse_cursor(since_id=12, last_event_id="25") == 25
    assert case_events.parse_sse_cursor(since_id=12, last_event_id="0") == 0
    assert case_events.parse_sse_cursor(since_id="7", last_event_id="") == 7
    assert case_events.parse_sse_cursor(since_id=case_events.SQLITE_MAX_INT64) == case_events.SQLITE_MAX_INT64
    assert case_events.parse_sse_cursor(last_event_id=str(case_events.SQLITE_MAX_INT64)) == case_events.SQLITE_MAX_INT64

    for bad_kw in (
        {"since_id": "-1"},
        {"since_id": "abc"},
        {"since_id": False},
        {"since_id": case_events.SQLITE_MAX_INT64 + 1},
        {"since_id": str(case_events.SQLITE_MAX_INT64 + 1)},
        {"since_id": "9" * 5000},
        {"last_event_id": "-5"},
        {"last_event_id": "not-an-int"},
        {"last_event_id": True},
        {"last_event_id": case_events.SQLITE_MAX_INT64 + 1},
        {"last_event_id": str(case_events.SQLITE_MAX_INT64 + 1)},
    ):
        with pytest.raises(cases.CaseServiceError) as exc_info:
            case_events.parse_sse_cursor(**bad_kw)  # type: ignore[arg-type]
        assert exc_info.value.status == 400
        assert exc_info.value.code == "invalid_cursor"

    frame = case_events.format_sse_frame(
        {
            "id": 42,
            "public_id": 123456789012345678,
            "number": "123456789012345678",
            "kb_id": 9,
            "case_id": 3,
            "actor_account_id": 7,
            "actor_agent_id": 11,
            "event_type": "timeline.posted",
            "visibility": "kb",
            "created_at": 1700000000.5,
            "payload": {"kb_number": "999000", "case_number": "888000", "entry_number": "777000"},
        }
    )
    assert frame.startswith("id: 42\nevent: timeline.posted\ndata: ")
    assert frame.endswith("\n\n")
    data_line = frame.splitlines()[2].removeprefix("data: ")
    parsed = json.loads(data_line)
    assert parsed["id"] == 42
    assert parsed["event_number"] == "123456789012345678"
    assert parsed["kb_number"] == "999000"
    assert parsed["case_number"] == "888000"
    for internal_key in ("kb_id", "case_id", "actor_account_id"):
        assert internal_key not in parsed


def test_sse_replay_once_max_events_live_wakeup_heartbeat_and_dynamic_visibility(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _setup_world(tmp_path, visibility="kb")

    def _forbid_llm(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Server LLM must not be invoked by SSE delivery")

    for method_name in ("research", "judge_gate", "summarize_search", "embed"):
        if hasattr(provider_mod.MockProvider, method_name):
            monkeypatch.setattr(provider_mod.MockProvider, method_name, _forbid_llm)
    fake_genai = types.ModuleType("google.genai")
    setattr(fake_genai, "Client", _forbid_llm)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)

    broadcaster = case_events.install_case_event_broadcaster()

    async def _run() -> None:
        # 1. Bounded once=True replay and max_events=1.
        chunks_once: list[str] = []
        async for chunk in case_events.stream_case_events(
            db_file=fx["settings"].db_file,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            once=True,
            max_events=1,
            broadcaster=broadcaster,
        ):
            chunks_once.append(chunk)
        assert chunks_once[0] == "retry: 3000\n\n"
        assert len(chunks_once) == 2
        assert "event: case.created" in chunks_once[1]

        # 2. Live commit wakeup across thread + case filter + heartbeat + cleanup.
        received_live: list[str] = []

        async def _consume_live() -> None:
            async for chunk in case_events.stream_case_events(
                db_file=fx["settings"].db_file,
                kb=fx["shared_kb"],
                actor=fx["carol_actor"],
                case_public_id=int(fx["case_a"]["public_id"]),
                since_id=2,
                keepalive_seconds=0.05,
                timeout=0.35,
                broadcaster=broadcaster,
            ):
                received_live.append(chunk)

        consumer_task = asyncio.create_task(_consume_live())
        await asyncio.sleep(0.03)
        assert broadcaster.subscriber_count(fx["shared_kb"].id) == 1

        def _worker_commit() -> None:
            wconn = dbm.connect_existing(fx["settings"].db_file)
            emitted: list[dict[str, Any]] = []
            try:
                cases.post_timeline_entry(
                    wconn,
                    kb=fx["shared_kb"],
                    actor=fx["bob_actor"],
                    agent_id=fx["bob_agent"]["agent_id"],
                    case_public_id=int(fx["case_b"]["public_id"]),
                    content_text="Event for case B (should be filtered).",
                    emitted_events=emitted,
                    now=2000.0,
                )
                cases.post_timeline_entry(
                    wconn,
                    kb=fx["shared_kb"],
                    actor=fx["bob_actor"],
                    agent_id=fx["bob_agent"]["agent_id"],
                    case_public_id=int(fx["case_a"]["public_id"]),
                    content_text="Live event for case A.",
                    emitted_events=emitted,
                    now=2001.0,
                )
                wconn.commit()
            finally:
                wconn.close()
            cases.notify_case_events_committed(emitted)

        worker = threading.Thread(target=_worker_commit)
        worker.start()
        worker.join()

        await consumer_task
        assert broadcaster.subscriber_count(fx["shared_kb"].id) == 0
        event_frames = [c for c in received_live if c.startswith("id: ")]
        heartbeats = [c for c in received_live if c == ": heartbeat\n\n"]
        assert len(event_frames) == 1
        assert "Live event for case A" not in event_frames[0]
        assert "timeline.posted" in event_frames[0]
        assert str(fx["case_a"]["number"]) in event_frames[0]
        assert len(heartbeats) >= 1

        # 3. Dynamic per-event visibility check stops revoked members mid-stream.
        carol_live: list[str] = []

        async def _consume_until_revoked() -> None:
            async for chunk in case_events.stream_case_events(
                db_file=fx["settings"].db_file,
                kb=fx["shared_kb"],
                actor=fx["carol_actor"],
                since_id=999,
                keepalive_seconds=0.05,
                timeout=0.35,
                broadcaster=broadcaster,
            ):
                carol_live.append(chunk)

        revoked_task = asyncio.create_task(_consume_until_revoked())
        await asyncio.sleep(0.03)

        def _revoke_and_emit() -> None:
            wconn = dbm.connect_existing(fx["settings"].db_file)
            emitted: list[dict[str, Any]] = []
            try:
                kb_collab.update_membership(
                    wconn,
                    kb_id=fx["shared_kb"].id,
                    account_id=fx["carol"].id,
                    state="banned",
                    decided_by_account_id=fx["alice"].id,
                )
                cases.post_timeline_entry(
                    wconn,
                    kb=fx["shared_kb"],
                    actor=fx["bob_actor"],
                    agent_id=fx["bob_agent"]["agent_id"],
                    case_public_id=int(fx["case_a"]["public_id"]),
                    content_text="Secret after ban.",
                    emitted_events=emitted,
                    now=2002.0,
                )
                wconn.commit()
            finally:
                wconn.close()
            cases.notify_case_events_committed(emitted)

        t2 = threading.Thread(target=_revoke_and_emit)
        t2.start()
        t2.join()

        await revoked_task
        assert [c for c in carol_live if c.startswith("id: ")] == []
        assert broadcaster.subscriber_count(fx["shared_kb"].id) == 0

    asyncio.run(_run())


def test_broadcaster_drops_slow_subscriber_on_queue_full() -> None:
    async def _run() -> None:
        hub = case_events.CaseEventBroadcaster(default_maxsize=2)
        q = hub.subscribe(77, loop=asyncio.get_running_loop())
        assert hub.subscriber_count(77) == 1
        hub.publish_from_thread(
            [
                {"id": 1, "kb_id": 77, "event_type": "case.created"},
                {"id": 2, "kb_id": 77, "event_type": "case.updated"},
                {"id": 3, "kb_id": 77, "event_type": "timeline.posted"},
            ]
        )
        await asyncio.sleep(0.02)
        assert q.qsize() == 2
        assert hub.subscriber_count(77) == 0

    asyncio.run(_run())


def test_inbox_poll_readonly_self_skip_cursor_isolation_and_idempotent_ack(tmp_path: Path) -> None:
    fx = _setup_world(tmp_path, visibility="kb")

    # Seed events authored by bob_agent and carol_agent across Case A and Case B.
    wconn = dbm.connect_existing(fx["settings"].db_file)
    try:
        cases.post_timeline_entry(
            wconn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=int(fx["case_a"]["public_id"]),
            content_text="Bob post 1 on Case A.",
            now=1100.0,
        )
        cases.post_timeline_entry(
            wconn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=int(fx["case_a"]["public_id"]),
            content_text="Bob post 2 on Case A.",
            now=1101.0,
        )
        cases.post_timeline_entry(
            wconn,
            kb=fx["shared_kb"],
            actor=fx["carol_actor"],
            agent_id=fx["carol_agent"]["agent_id"],
            case_public_id=int(fx["case_a"]["public_id"]),
            content_text="Carol post 1 on Case A.",
            now=1102.0,
        )
        cases.post_timeline_entry(
            wconn,
            kb=fx["shared_kb"],
            actor=fx["carol_actor"],
            agent_id=fx["carol_agent"]["agent_id"],
            case_public_id=int(fx["case_b"]["public_id"]),
            content_text="Carol post 1 on Case B.",
            now=1103.0,
        )
        wconn.commit()
    finally:
        wconn.close()

    # Poll strictly on readonly=True connection (zero writes).
    ro_conn = dbm.connect_existing(fx["settings"].db_file, readonly=True)
    try:
        # Outsider is blocked on kb-visibility Scribe timeline.
        with pytest.raises(cases.CaseServiceError) as outsider_exc:
            case_events.poll_case_events(
                ro_conn,
                kb=fx["shared_kb"],
                actor=fx["dave_actor"],
            )
        assert outsider_exc.value.status == 403

        # Paused agent can still poll inbox, revoked agent cannot.
        paused_poll = case_events.poll_case_events(
            ro_conn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_paused"]["agent_id"],
        )
        assert paused_poll["consumer_key"] == f"agent:{fx['bob_paused']['agent_id']}"
        with pytest.raises(cases.CaseServiceError) as rev_exc:
            case_events.poll_case_events(
                ro_conn,
                kb=fx["shared_kb"],
                actor=fx["bob_actor"],
                agent_id=fx["bob_revoked"]["agent_id"],
            )
        assert rev_exc.value.status == 403
        assert rev_exc.value.code == "agent_revoked"

        # Polling Case A as bob_agent skips Bob's self-authored events, returns Carol's event, and advances next_after_id.
        bob_case_a = case_events.poll_case_events(
            ro_conn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=int(fx["case_a"]["public_id"]),
        )
        assert bob_case_a["last_acked_event_id"] == 0
        assert [ev["event_type"] for ev in bob_case_a["events"]] == ["case.created", "timeline.posted"]
        assert bob_case_a["events"][1]["actor_agent_id"] == fx["carol_agent"]["agent_id"]
        assert bob_case_a["next_after_id"] == bob_case_a["events"][1]["id"]
        for ev in bob_case_a["events"]:
            assert "kb_id" not in ev
            assert "case_id" not in ev
            assert "actor_account_id" not in ev

        # When only self-events exist after Carol's event, next_after_id still advances so polling never stalls.
        wconn2 = dbm.connect_existing(fx["settings"].db_file)
        try:
            cases.post_timeline_entry(
                wconn2,
                kb=fx["shared_kb"],
                actor=fx["bob_actor"],
                agent_id=fx["bob_agent"]["agent_id"],
                case_public_id=int(fx["case_a"]["public_id"]),
                content_text="Bob self-only trailing post.",
                now=1104.0,
            )
            wconn2.commit()
            max_id = kb_cases.max_case_event_id(wconn2, kb_id=fx["shared_kb"].id)
        finally:
            wconn2.close()

        bob_after = case_events.poll_case_events(
            ro_conn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=int(fx["case_a"]["public_id"]),
            after_id=bob_case_a["next_after_id"],
        )
        assert bob_after["events"] == []
        assert bob_after["next_after_id"] == max_id

        # Boundary SQLite int64 cursors must reject cleanly with 400 instead of OverflowError.
        for bad_cursor in (case_events.SQLITE_MAX_INT64 + 1, str(case_events.SQLITE_MAX_INT64 + 1), "9" * 5000):
            with pytest.raises(cases.CaseServiceError) as cur_exc:
                case_events.poll_case_events(
                    ro_conn,
                    kb=fx["shared_kb"],
                    actor=fx["bob_actor"],
                    after_id=bad_cursor,
                )
            assert cur_exc.value.status == 400
            assert cur_exc.value.code == "invalid_cursor"

            with pytest.raises(cases.CaseServiceError) as prep_exc:
                case_events.prepare_case_event_stream(
                    ro_conn,
                    kb=fx["shared_kb"],
                    actor=fx["bob_actor"],
                    since_id=bad_cursor,
                )
            assert prep_exc.value.status == 400
            assert prep_exc.value.code == "invalid_cursor"

        async def _consume_overflow_sse() -> None:
            async for _ in case_events.stream_case_events(
                db_file=fx["settings"].db_file,
                kb=fx["shared_kb"],
                actor=fx["bob_actor"],
                last_event_id=str(case_events.SQLITE_MAX_INT64 + 1),
                once=True,
            ):
                pass

        with pytest.raises(cases.CaseServiceError) as sse_exc:
            asyncio.run(_consume_overflow_sse())
        assert sse_exc.value.status == 400
        assert sse_exc.value.code == "invalid_cursor"

        max_ok_poll = case_events.poll_case_events(
            ro_conn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            after_id=case_events.SQLITE_MAX_INT64,
        )
        assert max_ok_poll["events"] == []
        assert max_ok_poll["next_after_id"] == case_events.SQLITE_MAX_INT64

        bob_with_self = case_events.poll_case_events(
            ro_conn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=int(fx["case_a"]["public_id"]),
            after_id=bob_case_a["next_after_id"],
            include_self=True,
        )
        assert len(bob_with_self["events"]) == 1
        assert bob_with_self["events"][0]["actor_agent_id"] == fx["bob_agent"]["agent_id"]
    finally:
        ro_conn.close()

    # Ack Case A and verify Case B and KB-wide cursors stay isolated, plus upper-bound & idempotency checks.
    rw_conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        max_id = kb_cases.max_case_event_id(rw_conn, kb_id=fx["shared_kb"].id)
        for bad_ack_id in (max_id + 1, case_events.SQLITE_MAX_INT64 + 1):
            with pytest.raises(cases.CaseServiceError) as upper_exc:
                case_events.ack_case_events(
                    rw_conn,
                    kb=fx["shared_kb"],
                    actor=fx["bob_actor"],
                    agent_id=fx["bob_agent"]["agent_id"],
                    case_public_id=int(fx["case_a"]["public_id"]),
                    ack_event_id=bad_ack_id,
                )
            assert upper_exc.value.status == 400
            assert upper_exc.value.code == "invalid_event_id"

        ro_actor = kb_access.Actor(account_id=fx["bob"].id, scope="readonly", membership=("member", "active"))
        with pytest.raises(cases.CaseServiceError) as cap_exc:
            case_events.ack_case_events(
                rw_conn,
                kb=fx["shared_kb"],
                actor=ro_actor,
                agent_id=fx["bob_agent"]["agent_id"],
                ack_event_id=1,
            )
        assert cap_exc.value.status == 403

        ack1 = case_events.ack_case_events(
            rw_conn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=int(fx["case_a"]["public_id"]),
            ack_event_id=max_id,
            now=1200.0,
        )
        assert ack1["changed"] is True
        assert ack1["last_acked_event_id"] == max_id

        # Repeating or acking an older ID is idempotent with changed=False.
        ack_repeat = case_events.ack_case_events(
            rw_conn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=int(fx["case_a"]["public_id"]),
            ack_event_id=max_id - 1,
            now=1201.0,
        )
        assert ack_repeat["changed"] is False
        assert ack_repeat["last_acked_event_id"] == max_id

        # Case B and KB-wide inboxes are still at 0.
        case_b_poll = case_events.poll_case_events(
            rw_conn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=int(fx["case_b"]["public_id"]),
        )
        assert case_b_poll["last_acked_event_id"] == 0
        assert len(case_b_poll["events"]) == 2

        kb_wide_poll = case_events.poll_case_events(
            rw_conn,
            kb=fx["shared_kb"],
            actor=fx["bob_actor"],
            agent_id=fx["bob_agent"]["agent_id"],
        )
        assert kb_wide_poll["last_acked_event_id"] == 0
        assert len(kb_wide_poll["events"]) >= 2
        rw_conn.commit()
    finally:
        rw_conn.close()
