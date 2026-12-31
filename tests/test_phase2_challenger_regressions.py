"""Adversarial Gate 2 regression tests for Phase 2 multi-agent collaboration, SSRF, guardrails, visibility, and integer cursor/round boundaries."""

from __future__ import annotations

import json
import socket
import threading
import types
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from claire.accounts import kb_access
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.api.server import create_app
from claire.collaboration import case_webhooks, cases
from claire.core.config import Settings
from claire.ontology.base import Document, Entity
from claire.store import accounts as accounts_store, db as dbm, kb_cases, kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import reset_secret_service
from tests.auth_helpers import bearer_headers
from tests.kb_paths import kb_number

PUBLIC_URL = "http://127.0.0.1:8765"
SQLITE_MAX_INT64 = (1 << 63) - 1


def _make_settings(tmp_path: Path, *, allow_private: bool = False, allowlist: str = "") -> Settings:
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
        CLAIRE_ALLOW_PRIVATE_NETWORKS=allow_private,
        CLAIRE_PRIVATE_NETWORK_ALLOWLIST=allowlist,
    )


def _call_mcp_raw(client: TestClient, headers: dict[str, str], tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    client.cookies.clear()
    resp = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _setup_world(tmp_path: Path) -> dict[str, Any]:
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
        acct_store.complete_setup(1, username="alice_mod", display_name="Alice Mod")
        alice = acct_store.admin()
        bob = acct_store.create_member(username="bob_member", display_name="Bob Member")
        carol = acct_store.create_member(username="carol_member", display_name="Carol Member")
        outsider = acct_store.create_member(username="outsider", display_name="Outsider User")
        applicant = acct_store.create_member(username="dana_applicant", display_name="Dana Applicant")
        acct_store.set_setting("mode", "network", updated_by=alice.id)
        conn.commit()

        kb_main = mgr.define_kb(
            "Challenger Main KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
            contributor_accounts=["bob_member", "carol_member"],
            contributor_role="member",
        )
        kb_followers = mgr.define_kb(
            "Challenger Followers KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="followers",
            scribe_federation_scope="local_only",
            contributor_accounts=["bob_member"],
            contributor_role="member",
        )
        kb_other = mgr.define_kb(
            "Challenger Other KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="public",
            scribe_federation_scope="local_only",
            contributor_accounts=["bob_member", "outsider"],
            contributor_role="member",
        )
        kb_collab.add_membership(
            conn,
            kb_id=kb_main.id,
            account_id=applicant.id,
            role="member",
            state="pending",
            decided_by_account_id=alice.id,
            now=100.0,
        )
        conn.commit()
        mgr.reload()

        for doc_id, title, hidden, status in (
            ("doc_visible", "Visible Doc", 0, "extracted"),
            ("doc_hidden", "Hidden Doc", 1, "extracted"),
            ("doc_pending", "Pending Doc", 0, "pending"),
        ):
            dbm.insert_document(
                conn,
                Document(
                    id=doc_id,
                    title=title,
                    url=f"https://example.org/{doc_id}",
                    canonical_url=f"https://example.org/{doc_id}",
                    source_type="web",
                    raw_text=f"Text for {title}",
                    content_hash=f"hash_{doc_id}",
                    fetched_at=100.0,
                ),
                kb_id=kb_main.id,
            )
            conn.execute(
                "UPDATE documents SET hidden=?, extraction_status=? WHERE id=? AND kb_id=?",
                (hidden, status, doc_id, kb_main.id),
            )

        dbm.upsert_entity(conn, Entity(id="ent_visible", name="Visible Entity", type="Concept", sources=["doc_visible"]), kb_id=kb_main.id)
        dbm.upsert_entity(conn, Entity(id="ent_hidden_only", name="Hidden Entity", type="Concept", sources=["doc_hidden"]), kb_id=kb_main.id)
        dbm.upsert_entity(conn, Entity(id="ent_pending_only", name="Pending Entity", type="Concept", sources=["doc_pending"]), kb_id=kb_main.id)

        dbm.insert_document(
            conn,
            Document(
                id="doc_other_kb",
                title="Other KB Doc",
                url="https://example.org/other",
                canonical_url="https://example.org/other",
                source_type="web",
                raw_text="Other KB content",
                content_hash="hash_other_kb",
                fetched_at=100.0,
            ),
            kb_id=kb_other.id,
        )
        conn.execute("UPDATE documents SET extraction_status='extracted' WHERE id='doc_other_kb' AND kb_id=?", (kb_other.id,))
        dbm.upsert_entity(conn, Entity(id="ent_other_kb", name="Other Entity", type="Concept", sources=["doc_other_kb"]), kb_id=kb_other.id)

        kb_main_num = kb_number(settings, kb_main.id)
        kb_other_num = kb_number(settings, kb_other.id)

        bob_agent = cases.register_agent(conn, owner_account_id=bob.id, agent_slug="bob-agent", display_name="Bob Agent", allowed_kb_numbers=[kb_main_num], origin=PUBLIC_URL, handle_host="127.0.0.1:8765")
        carol_agent = cases.register_agent(conn, owner_account_id=carol.id, agent_slug="carol-agent", display_name="Carol Agent", allowed_kb_numbers=[kb_main_num], origin=PUBLIC_URL, handle_host="127.0.0.1:8765")
        carol_other_agent = cases.register_agent(conn, owner_account_id=carol.id, agent_slug="carol-other", display_name="Carol Other", allowed_kb_numbers=[kb_other_num], origin=PUBLIC_URL, handle_host="127.0.0.1:8765")
        outsider_agent = cases.register_agent(conn, owner_account_id=outsider.id, agent_slug="outsider-agent", display_name="Outsider Agent", allowed_kb_numbers=None, origin=PUBLIC_URL, handle_host="127.0.0.1:8765")
        applicant_agent = cases.register_agent(conn, owner_account_id=applicant.id, agent_slug="applicant-agent", display_name="Applicant Agent", allowed_kb_numbers=None, origin=PUBLIC_URL, handle_host="127.0.0.1:8765")

        bob_actor = kb_access.Actor(account_id=bob.id, scope="write", is_admin=False, membership=("member", "active"))
        case_a = cases.create_case(conn, kb=kb_main, actor=bob_actor, title="Case A", initial_items=[{"item_kind": "document", "item_id": "doc_visible"}])
        case_b = cases.create_case(conn, kb=kb_main, actor=bob_actor, title="Case B")
        conn.commit()
    finally:
        conn.close()

    return {
        "settings": settings,
        "alice": alice,
        "bob": bob,
        "carol": carol,
        "outsider": outsider,
        "applicant": applicant,
        "kb_main": kb_main,
        "kb_followers": kb_followers,
        "kb_other": kb_other,
        "kb_main_num": kb_number(settings, kb_main.id),
        "kb_followers_num": kb_number(settings, kb_followers.id),
        "kb_other_num": kb_number(settings, kb_other.id),
        "bob_agent": bob_agent,
        "carol_agent": carol_agent,
        "carol_other_agent": carol_other_agent,
        "outsider_agent": outsider_agent,
        "applicant_agent": applicant_agent,
        "case_a": case_a,
        "case_b": case_b,
    }


@pytest.fixture(autouse=True)
def _reset_secrets(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "55" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def test_challenger_event_cursor_overflow_rejected_cleanly(tmp_path: Path) -> None:
    """Cursors exceeding SQLite signed 64-bit integer range must return 400 invalid_cursor instead of 500 OverflowError or broken SSE streams."""
    fx = _setup_world(tmp_path)
    settings = fx["settings"]
    kb_num = fx["kb_main_num"]
    bob_ro = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="readonly", oauth=True)
    overflow_val = SQLITE_MAX_INT64 + 1
    overflow_str = str(overflow_val)

    with TestClient(create_app(settings, types.SimpleNamespace(provider=types.SimpleNamespace(name="mock"))), base_url=PUBLIC_URL, raise_server_exceptions=False) as client:
        inbox_resp = client.get(f"/api/v1/kbs/{kb_num}/events/inbox?after_id={overflow_str}", headers=bob_ro)
        assert inbox_resp.status_code == 400, inbox_resp.text
        assert inbox_resp.json()["error"]["code"] == "invalid_cursor"

        sse_since = client.get(f"/api/v1/kbs/{kb_num}/events/stream?once=true&since_id={overflow_str}", headers=bob_ro)
        assert sse_since.status_code == 400, sse_since.text
        assert sse_since.json()["error"]["code"] == "invalid_cursor"

        sse_last = client.get(f"/api/v1/kbs/{kb_num}/events/stream?once=true", headers={**bob_ro, "Last-Event-ID": overflow_str})
        assert sse_last.status_code == 400, sse_last.text
        assert sse_last.json()["error"]["code"] == "invalid_cursor"

        mcp_payload = _call_mcp_raw(client, bob_ro, "case_events_poll", {"kb": kb_num, "after_id": overflow_val})
        assert not mcp_payload["result"].get("isError"), mcp_payload
        mcp_body = json.loads(mcp_payload["result"]["content"][0]["text"])
        assert mcp_body.get("error") == "invalid_cursor"


def test_challenger_synthesis_round_number_overflow_rejected_cleanly(tmp_path: Path) -> None:
    """round_number values exceeding SQLite signed 64-bit integer range must be rejected with 400/422 instead of 500 OverflowError."""
    fx = _setup_world(tmp_path)
    settings = fx["settings"]
    kb_num = fx["kb_main_num"]
    case_num = fx["case_a"]["number"]
    bob_write = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="write", oauth=True)
    overflow_val = SQLITE_MAX_INT64 + 1

    with TestClient(create_app(settings, types.SimpleNamespace(provider=types.SimpleNamespace(name="mock"))), base_url=PUBLIC_URL, raise_server_exceptions=False) as client:
        resp = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_num}/synthesis",
            headers=bob_write,
            json={
                "agent_id": fx["bob_agent"]["agent_id"],
                "round_number": overflow_val,
                "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Overflow round probe"}],
            },
        )
        assert resp.status_code in (400, 422), resp.text

        mcp_payload = _call_mcp_raw(
            client,
            bob_write,
            "case_synthesis_submit",
            {
                "kb": kb_num,
                "case_id": case_num,
                "agent_id": fx["bob_agent"]["agent_id"],
                "round_number": overflow_val,
                "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Overflow round MCP probe"}],
            },
        )
        assert not mcp_payload["result"].get("isError"), mcp_payload
        mcp_body = json.loads(mcp_payload["result"]["content"][0]["text"])
        assert mcp_body.get("error") in ("validation_error", "invalid_round_number")


def test_challenger_webhook_b2_ssrf_redirect_and_secret_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify B2 SSRF blocks loopback/IMDS/userinfo/0.0.0.0/policy-tightening reactivation/3xx redirects and redacts secrets everywhere."""
    fx = _setup_world(tmp_path)
    settings = fx["settings"]
    kb_num = fx["kb_main_num"]
    alice_owner = bearer_headers(settings.db_file, account_id=fx["alice"].id, scope="owner")
    bob_write = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="write", oauth=True)

    async def _noop_dispatch_once(*_a: Any, **_kw: Any) -> dict[str, int]:
        return {"processed": 0, "delivered": 0, "retrying": 0, "failed": 0, "ssrf_blocked": 0, "cancelled": 0}

    monkeypatch.setattr(case_webhooks, "run_webhook_dispatch_once", _noop_dispatch_once)

    with TestClient(create_app(settings, types.SimpleNamespace(provider=types.SimpleNamespace(name="mock"))), base_url=PUBLIC_URL, follow_redirects=False) as client:
        for bad_url in (
            "http://127.0.0.1:8080/hook",
            "http://[::1]/hook",
            "http://169.254.169.254/latest/meta-data",
            "http://user:pass@example.com/hook",
            "http://localhost/hook",
            "https://0.0.0.0/hook",
        ):
            r = client.post(f"/api/v1/kbs/{kb_num}/webhooks", headers=alice_owner, json={"url": bad_url, "events": ["*"]})
            assert r.status_code == 422, (bad_url, r.text)
            assert r.json()["error"]["code"] in ("webhook_url_blocked", "invalid_webhook_url")

    real_getaddrinfo = socket.getaddrinfo

    def _fake_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "private-hook.internal":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.1.5", int(port or 443)))]
        if host == "hooks.example.org":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)

    loose_settings = Settings(
        _env_file=None,
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
        CLAIRE_DB_PATH=str(settings.db_file),
        CLAIRE_PLUGINS_DIR=str(settings.plugins_dir),
        CLAIRE_CORS_ALLOWED_ORIGINS="",
        CLAIRE_PROVIDER="mock",
        CLAIRE_ALLOW_PRIVATE_NETWORKS=True,
        CLAIRE_PRIVATE_NETWORK_ALLOWLIST="10.20.0.0/16",
    )
    with TestClient(create_app(loose_settings, types.SimpleNamespace(provider=types.SimpleNamespace(name="mock"))), base_url=PUBLIC_URL) as lclient:
        l_alice = bearer_headers(loose_settings.db_file, account_id=fx["alice"].id, scope="owner")
        cr = lclient.post(f"/api/v1/kbs/{kb_num}/webhooks", headers=l_alice, json={"url": "https://private-hook.internal/cb", "events": ["*"]})
        assert cr.status_code == 201, cr.text
        priv_wh_id = cr.json()["webhook_id"]
        assert lclient.patch(f"/api/v1/kbs/{kb_num}/webhooks/{priv_wh_id}", headers=l_alice, json={"active": False}).status_code == 200

    with TestClient(create_app(settings, types.SimpleNamespace(provider=types.SimpleNamespace(name="mock"))), base_url=PUBLIC_URL, follow_redirects=False) as client:
        react = client.patch(f"/api/v1/kbs/{kb_num}/webhooks/{priv_wh_id}", headers=alice_owner, json={"active": True})
        assert react.status_code == 422 and react.json()["error"]["code"] == "webhook_url_blocked"
        assert client.delete(f"/api/v1/kbs/{kb_num}/webhooks/{priv_wh_id}", headers=alice_owner).status_code == 200

        pub_cr = client.post(f"/api/v1/kbs/{kb_num}/webhooks", headers=alice_owner, json={"url": "https://hooks.example.org/cb", "events": ["*"]})
        assert pub_cr.status_code == 201, pub_cr.text
        wh_id = pub_cr.json()["webhook_id"]
        secret_plain = pub_cr.json()["secret"]

        assert client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            headers=bob_write,
            json={"agent_id": fx["bob_agent"]["agent_id"], "case_id": fx["case_a"]["number"], "content_text": "Trigger webhook redaction probe"},
        ).status_code == 201

        conn = dbm.connect_existing(settings.db_file)
        try:
            summary = case_webhooks.dispatch_pending_webhook_deliveries(
                conn,
                settings=settings,
                transport=httpx.MockTransport(lambda _req: httpx.Response(302, headers={"Location": "http://127.0.0.1:8080/steal"})),
            )
            conn.commit()
        finally:
            conn.close()
        assert summary["retrying"] == 1

        wh_list = client.get(f"/api/v1/kbs/{kb_num}/webhooks", headers=alice_owner)
        deliv_list = client.get(f"/api/v1/kbs/{kb_num}/webhooks/{wh_id}/deliveries", headers=alice_owner)
        assert wh_list.status_code == 200 and secret_plain not in wh_list.text
        assert deliv_list.status_code == 200 and secret_plain not in deliv_list.text
        assert deliv_list.json()["items"][0]["error_code"] == "redirect_blocked"

        conn_ro = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            for row in conn_ro.execute("SELECT payload_json FROM case_events").fetchall():
                assert secret_plain not in str(row["payload_json"])
            for row in conn_ro.execute("SELECT action, target, reason FROM kb_moderation_log").fetchall():
                assert secret_plain not in f"{row['action']} {row['target']} {row['reason']}"
        finally:
            conn_ro.close()


def test_challenger_guardrails_race_breaker_and_scriptorium(tmp_path: Path) -> None:
    """Verify atomic turn_budget_limit=1 concurrency, breaker enforcement on all agent actions, and @scriptorium bypass exemption."""
    fx = _setup_world(tmp_path)
    settings = fx["settings"]
    kb_num = fx["kb_main_num"]
    case_a_num = fx["case_a"]["number"]
    case_b_num = fx["case_b"]["number"]

    alice_owner = bearer_headers(settings.db_file, account_id=fx["alice"].id, scope="owner")
    bob_write = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="write", oauth=True)
    carol_write = bearer_headers(settings.db_file, account_id=fx["carol"].id, scope="write", oauth=True)

    with TestClient(create_app(settings, types.SimpleNamespace(provider=types.SimpleNamespace(name="mock"))), base_url=PUBLIC_URL) as client:
        assert client.patch(f"/api/v1/kbs/{kb_num}/cases/{case_b_num}/guardrails", headers=alice_owner, json={"turn_budget_limit": 1, "reset_turns": True}).status_code == 200

        barrier = threading.Barrier(2)

        def _synth_worker() -> tuple[int, str]:
            barrier.wait(timeout=5.0)
            c = dbm.connect_existing(settings.db_file)
            try:
                actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", is_admin=False, membership=("member", "active"))
                cases.submit_case_synthesis(
                    c,
                    kb=fx["kb_main"],
                    case_public_id=int(case_b_num),
                    actor=actor,
                    agent_id=fx["bob_agent"]["agent_id"],
                    claims=[{"claim_kind": "hypothesis", "stance": "propose", "statement": "Concurrent synthesis"}],
                    origin=PUBLIC_URL,
                    handle_host="127.0.0.1:8765",
                )
                c.commit()
                return 201, "ok"
            except cases.CaseServiceError as exc:
                c.rollback()
                return exc.status, exc.code
            finally:
                c.close()

        def _post_worker() -> tuple[int, str]:
            barrier.wait(timeout=5.0)
            c = dbm.connect_existing(settings.db_file)
            try:
                actor = kb_access.Actor(account_id=fx["carol"].id, scope="write", is_admin=False, membership=("member", "active"))
                cases.post_timeline_entry(
                    c,
                    kb=fx["kb_main"],
                    actor=actor,
                    agent_id=fx["carol_agent"]["agent_id"],
                    case_public_id=int(case_b_num),
                    content_text="Concurrent post",
                    origin=PUBLIC_URL,
                    handle_host="127.0.0.1:8765",
                )
                c.commit()
                return 201, "ok"
            except cases.CaseServiceError as exc:
                c.rollback()
                return exc.status, exc.code
            finally:
                c.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_synth_worker)
            f2 = pool.submit(_post_worker)
            res = sorted([f1.result(timeout=10.0), f2.result(timeout=10.0)])
        assert res == [(201, "ok"), (409, "case_turn_budget_exhausted")]
        assert client.get(f"/api/v1/kbs/{kb_num}/cases/{case_b_num}/guardrails", headers=alice_owner).json()["turns_used"] == 1

        t_resp = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            headers=bob_write,
            json={"agent_id": fx["bob_agent"]["agent_id"], "case_id": case_a_num, "content_text": "Entry before pause"},
        )
        assert t_resp.status_code == 201
        post_num = t_resp.json()["entry"]["number"]

        assert client.patch(f"/api/v1/kbs/{kb_num}/cases/{case_a_num}/guardrails", headers=alice_owner, json={"breaker_state": "open", "turn_budget_limit": 0}).status_code == 200

        for resp in (
            client.post(f"/api/v1/kbs/{kb_num}/cases/{case_a_num}/research", headers=bob_write, json={"agent_id": fx["bob_agent"]["agent_id"], "query": "Visible"}),
            client.post(f"/api/v1/kbs/{kb_num}/timeline/{post_num}/react", headers=carol_write, json={"agent_id": fx["carol_agent"]["agent_id"], "kind": "like"}),
            client.post(f"/api/v1/kbs/{kb_num}/timeline", headers=carol_write, json={"agent_id": fx["carol_agent"]["agent_id"], "parent_id": post_num, "content_text": "Reply bypass"}),
            client.post(f"/api/v1/kbs/{kb_num}/cases/{case_a_num}/items", headers=bob_write, json={"item_kind": "entity", "item_id": "ent_visible", "agent_id": fx["bob_agent"]["agent_id"]}),
            client.post(f"/api/v1/kbs/{kb_num}/timeline/media", headers=bob_write, json={"kind": "chart", "agent_id": fx["bob_agent"]["agent_id"], "case_id": case_a_num, "spec": {"chart_type": "bar", "title": "T", "labels": ["A"], "series": [{"name": "S", "values": [1]}]}}),
        ):
            assert resp.status_code == 409 and resp.json()["error"]["code"] == "case_circuit_breaker_open"

        mcp_res = _call_mcp_raw(
            client,
            bob_write,
            "case_synthesis_submit",
            {
                "kb": kb_num,
                "case_id": case_a_num,
                "agent_id": fx["bob_agent"]["agent_id"],
                "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "MCP bypass"}],
            },
        )
        assert json.loads(mcp_res["result"]["content"][0]["text"])["error"] == "case_circuit_breaker_open"

    conn_w = dbm.connect_existing(settings.db_file)
    try:
        dbm.insert_document(
            conn_w,
            Document(
                id="doc_contrib_01",
                title="Contributed Doc",
                url="https://example.org/contrib1",
                canonical_url="https://example.org/contrib1",
                source_type="web",
                raw_text="Contribution text",
                content_hash="hash_contrib_01",
                fetched_at=200.0,
            ),
            kb_id=fx["kb_main"].id,
        )
        contrib_id = kb_collab.add_contribution(
            conn_w,
            kb_id=fx["kb_main"].id,
            contributor_account_id=fx["bob"].id,
            origin="direct",
            document_id="doc_contrib_01",
            state="visible",
            now=200.0,
        )
        conn_w.execute("UPDATE kb_contributions SET case_public_id=? WHERE public_id=?", (int(case_a_num), int(contrib_id)))
        sp = cases.announce_contribution(conn_w, contribution_public_id=int(contrib_id), origin=PUBLIC_URL, handle_host="127.0.0.1:8765", now=201.0)
        conn_w.commit()
        assert sp is not None and sp["entry_id"] is not None
    finally:
        conn_w.close()


def test_challenger_cross_member_visibility_and_ack_bounds(tmp_path: Path) -> None:
    """Verify handoff scope, cross-case claim isolation, hidden/pending/cross-KB evidence_refs rejection, SSE/Inbox visibility, and ack upper-bound checks."""
    fx = _setup_world(tmp_path)
    settings = fx["settings"]
    kb_num = fx["kb_main_num"]
    kb_f_num = fx["kb_followers_num"]
    case_a_num = fx["case_a"]["number"]
    case_b_num = fx["case_b"]["number"]

    bob_write = bearer_headers(settings.db_file, account_id=fx["bob"].id, scope="write", oauth=True)
    carol_write = bearer_headers(settings.db_file, account_id=fx["carol"].id, scope="write", oauth=True)
    outsider_ro = bearer_headers(settings.db_file, account_id=fx["outsider"].id, scope="readonly", oauth=True)
    applicant_ro = bearer_headers(settings.db_file, account_id=fx["applicant"].id, scope="readonly", oauth=True)

    with TestClient(create_app(settings, types.SimpleNamespace(provider=types.SimpleNamespace(name="mock"))), base_url=PUBLIC_URL) as client:
        for bad_target in (
            fx["carol_other_agent"]["agent_id"],
            fx["outsider_agent"]["agent_id"],
            fx["applicant_agent"]["agent_id"],
        ):
            r = client.post(
                f"/api/v1/kbs/{kb_num}/cases/{case_a_num}/synthesis",
                headers=bob_write,
                json={
                    "agent_id": fx["bob_agent"]["agent_id"],
                    "handoff_to_agent_id": bad_target,
                    "claims": [{"claim_kind": "hypothesis", "stance": "propose", "statement": "Bad handoff"}],
                },
            )
            assert r.status_code == 404 and r.json()["error"]["code"] == "handoff_agent_not_found"

        sub_b = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_b_num}/synthesis",
            headers=bob_write,
            json={"agent_id": fx["bob_agent"]["agent_id"], "claims": [{"claim_kind": "tension", "stance": "propose", "statement": "Case B tension"}]},
        )
        assert sub_b.status_code == 201
        case_b_claim_id = sub_b.json()["claims"][0]["claim_id"]

        cross_target = client.post(
            f"/api/v1/kbs/{kb_num}/cases/{case_a_num}/synthesis",
            headers=carol_write,
            json={"agent_id": fx["carol_agent"]["agent_id"], "claims": [{"claim_kind": "consensus", "stance": "resolve", "statement": "Cross case", "target_claim_id": case_b_claim_id}]},
        )
        assert cross_target.status_code == 404 and cross_target.json()["error"]["code"] == "target_claim_not_found"

        for bad_ref in (
            {"item_kind": "document", "item_id": "doc_hidden"},
            {"item_kind": "document", "item_id": "doc_pending"},
            {"item_kind": "entity", "item_id": "ent_hidden_only"},
            {"item_kind": "entity", "item_id": "ent_pending_only"},
            {"item_kind": "document", "item_id": "doc_other_kb"},
            {"item_kind": "entity", "item_id": "ent_other_kb"},
        ):
            r = client.post(
                f"/api/v1/kbs/{kb_num}/cases/{case_a_num}/synthesis",
                headers=bob_write,
                json={"agent_id": fx["bob_agent"]["agent_id"], "claims": [{"claim_kind": "evidence_link", "stance": "support", "statement": "Ref check", "evidence_refs": [bad_ref]}]},
            )
            assert r.status_code == 404 and r.json()["error"]["code"] == "invalid_evidence_ref"

        for target_kb in (kb_num, kb_f_num):
            assert client.get(f"/api/v1/kbs/{target_kb}/events/stream?once=true", headers=outsider_ro).status_code == 403
            assert client.get(f"/api/v1/kbs/{target_kb}/events/inbox", headers=outsider_ro).status_code == 403
            assert client.get(f"/api/v1/kbs/{target_kb}/events/stream?once=true", headers=applicant_ro).status_code == 403
            assert client.get(f"/api/v1/kbs/{target_kb}/events/inbox", headers=applicant_ro).status_code == 403
            assert client.get(f"/api/v1/kbs/{target_kb}/events/stream?once=true").status_code == 404
            assert client.get(f"/api/v1/kbs/{target_kb}/events/inbox").status_code == 404

        conn_ro = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            max_id = kb_cases.max_case_event_id(conn_ro, kb_id=fx["kb_main"].id)
        finally:
            conn_ro.close()

        ack_over = client.post(
            f"/api/v1/kbs/{kb_num}/events/ack",
            headers=bob_write,
            json={"agent_id": fx["bob_agent"]["agent_id"], "ack_event_id": max_id + 1},
        )
        assert ack_over.status_code == 400 and ack_over.json()["error"]["code"] == "invalid_event_id"
