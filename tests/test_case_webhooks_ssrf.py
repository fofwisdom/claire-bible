"""Tests for Milestone M2 outbound webhooks: B2 SSRF policy, SecretService encryption/redaction, HMAC-SHA256 signing, and retry/backoff."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import socket
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from claire.accounts import kb_access
from claire.api.accounts_routes import prepare_auth_db, prepare_client_db
from claire.collaboration import case_webhooks, cases
from claire.core.config import Settings
from claire.extract import provider as provider_mod
from claire.store import accounts as accounts_store, db as dbm, kb_cases
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import SecretService, reset_secret_service

PUBLIC_URL = "https://claire.test"


@dataclass
class StubSettings:
    db_file: Path
    data_dir: Path


def _settings(tmp_path: Path, *, allow_private: bool = False, allowlist: str = "") -> Settings:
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
        CLAIRE_ALLOW_PRIVATE_NETWORKS=allow_private,
        CLAIRE_PRIVATE_NETWORK_ALLOWLIST=allowlist,
    )


def _setup_world(tmp_path: Path, *, allow_private: bool = False, allowlist: str = "") -> dict[str, Any]:
    settings = _settings(tmp_path, allow_private=allow_private, allowlist=allowlist)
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
        acct_store.set_setting("mode", "network", updated_by=alice.id)
        conn.commit()

        shared_kb = mgr.define_kb(
            "Webhook Lab KB",
            knowledge_type="real",
            is_public=True,
            account_id=alice.id,
            scribe_federation=True,
            scribe_note_visibility="kb",
            scribe_federation_scope="local_only",
            contributor_accounts=["bob_member"],
            contributor_role="member",
        )
        bob_agent = cases.register_agent(
            conn,
            owner_account_id=bob.id,
            agent_slug="bob-agent",
            display_name="Bob Agent",
            origin=PUBLIC_URL,
            handle_host="claire.test",
            now=1000.0,
        )
        alice_actor = kb_access.Actor(account_id=alice.id, scope="owner", is_admin=True, membership=("moderator", "active"))
        case_obj = cases.create_case(
            conn,
            kb=shared_kb,
            actor=alice_actor,
            title="Webhook Case",
            summary="Test event dispatch",
            now=1000.0,
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "settings": settings,
        "mgr": mgr,
        "alice": alice,
        "bob": bob,
        "shared_kb": shared_kb,
        "bob_agent": bob_agent,
        "case_obj": case_obj,
        "alice_actor": alice_actor,
    }


@pytest.fixture(autouse=True)
def _reset_secrets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "55" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def test_webhook_url_ssrf_and_allowlist_policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _setup_world(tmp_path)
    host_ips = {
        "hooks.example.com": "93.184.216.34",
        "internal.corp": "10.20.0.5",
        "localhost": "127.0.0.1",
        "metadata.internal": "169.254.169.254",
    }
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (host_ips[host], 443))],
    )

    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        # Reject invalid URL formats and embedded userinfo.
        for bad_url in (
            "ftp://hooks.example.com/cb",
            "https://user:pass@hooks.example.com/cb",
            "https://user@hooks.example.com/cb",
            "https://",
            "https://hooks.example.com/" + ("a" * 2050),
        ):
            with pytest.raises(cases.CaseServiceError) as exc_info:
                case_webhooks.create_webhook(
                    conn,
                    settings=fx["settings"],
                    kb=fx["shared_kb"],
                    actor=fx["alice_actor"],
                    url=bad_url,
                )
            assert exc_info.value.status == 422
            assert exc_info.value.code == "invalid_webhook_url"

        # Block private, loopback, and IMDS hosts by default.
        for blocked_url in (
            "https://internal.corp/hook",
            "http://localhost:8080/hook",
            "http://metadata.internal/latest/meta-data/",
        ):
            with pytest.raises(cases.CaseServiceError) as exc_info:
                case_webhooks.create_webhook(
                    conn,
                    settings=fx["settings"],
                    kb=fx["shared_kb"],
                    actor=fx["alice_actor"],
                    url=blocked_url,
                )
            assert exc_info.value.status == 422
            assert exc_info.value.code == "webhook_url_blocked"

        # Allow private network with allowlist override, but still block IMDS.
        allowlist_settings = _settings(tmp_path / "al", allow_private=True, allowlist="10.20.0.0/16")
        assert case_webhooks.validate_webhook_url("https://internal.corp/hook", settings=allowlist_settings) == "https://internal.corp/hook"
        with pytest.raises(cases.CaseServiceError) as imds_exc:
            case_webhooks.validate_webhook_url("http://metadata.internal/latest/meta-data/", settings=allowlist_settings)
        assert imds_exc.value.status == 422
        assert imds_exc.value.code == "webhook_url_blocked"

        # StubSettings without allow_private_networks attribute must not fail.
        stub = StubSettings(db_file=fx["settings"].db_file, data_dir=fx["settings"].data_dir)
        assert case_webhooks.validate_webhook_url("https://hooks.example.com/ok", settings=stub) == "https://hooks.example.com/ok"
        with pytest.raises(cases.CaseServiceError) as stub_blocked:
            case_webhooks.validate_webhook_url("https://internal.corp/hook", settings=stub)
        assert stub_blocked.value.code == "webhook_url_blocked"
    finally:
        conn.close()


def test_webhook_crud_encryption_redaction_rotation_and_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _setup_world(tmp_path)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "")
    reset_secret_service()
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        # Non-owner scope or non-moderator member is rejected.
        write_actor = kb_access.Actor(account_id=fx["alice"].id, scope="write", is_admin=True, membership=("moderator", "active"))
        with pytest.raises(cases.CaseServiceError) as scope_exc:
            case_webhooks.create_webhook(
                conn,
                settings=fx["settings"],
                kb=fx["shared_kb"],
                actor=write_actor,
                url="https://hooks.example.com/cb",
            )
        assert scope_exc.value.status == 403

        # Reject invalid event list.
        with pytest.raises(cases.CaseServiceError) as ev_exc:
            case_webhooks.create_webhook(
                conn,
                settings=fx["settings"],
                kb=fx["shared_kb"],
                actor=fx["alice_actor"],
                url="https://hooks.example.com/cb",
                events=["not.an.event"],
            )
        assert ev_exc.value.status == 400
        assert ev_exc.value.code == "invalid_webhook_events"

        created = case_webhooks.create_webhook(
            conn,
            settings=fx["settings"],
            kb=fx["shared_kb"],
            actor=fx["alice_actor"],
            url="https://hooks.example.com/cb",
            events=["timeline.posted", "synthesis.submitted"],
            description="Primary callback",
            now=1100.0,
        )
        assert created["secret"].startswith("whsec_")
        assert len(created["secret_fingerprint"]) == 8
        assert "id" not in created
        assert (fx["settings"].data_dir / "auth" / "master.key").is_file()

        # Verify encrypted secret material in DB decrypts with the same explicit master.key path.
        raw_row = kb_cases.get_case_webhook_by_public_id(conn, int(created["webhook_id"]), kb_id=fx["shared_kb"].id)
        assert raw_row is not None
        mat = kb_cases.get_case_webhook_secret_material(conn, int(raw_row["id"]))
        assert mat is not None
        svc = SecretService(key_path=fx["settings"].data_dir / "auth" / "master.key")
        decrypted = svc.decrypt(
            mat["secret_ciphertext"],
            mat["secret_nonce"],
            f"case_webhook|{fx['shared_kb'].id}|{mat['public_id']}",
            key_version=mat["secret_key_version"],
        )
        assert decrypted.decode("utf-8") == created["secret"]

        # List, get, and update redact plaintext secret.
        listed = case_webhooks.list_webhooks(conn, kb=fx["shared_kb"], actor=fx["alice_actor"])
        assert len(listed) == 1
        assert "secret" not in listed[0]
        assert listed[0]["secret_fingerprint"] == created["secret_fingerprint"]

        fetched = case_webhooks.get_webhook(conn, kb=fx["shared_kb"], actor=fx["alice_actor"], webhook_public_id=int(created["webhook_id"]))
        assert "secret" not in fetched

        # Deactivating cancels pending deliveries; re-activating re-validates URL.
        ev = kb_cases.record_case_event(
            conn,
            kb_id=fx["shared_kb"].id,
            case_id=int(fx["case_obj"]["id"]),
            event_type="timeline.posted",
            visibility="kb",
            payload={"kb_number": str(fx["shared_kb"].number), "case_number": str(fx["case_obj"]["number"])},
            now=1101.0,
        )
        kb_cases.enqueue_matching_webhook_deliveries(
            conn,
            event=ev,
            kb_number=str(fx["shared_kb"].number),
            case_number=str(fx["case_obj"]["number"]),
            now=1101.0,
        )
        updated = case_webhooks.update_webhook(
            conn,
            settings=fx["settings"],
            kb=fx["shared_kb"],
            actor=fx["alice_actor"],
            webhook_public_id=int(created["webhook_id"]),
            active=False,
            now=1102.0,
        )
        assert "secret" not in updated
        assert updated["active"] is False
        deliveries = case_webhooks.list_webhook_deliveries(
            conn,
            kb=fx["shared_kb"],
            actor=fx["alice_actor"],
            webhook_public_id=int(created["webhook_id"]),
        )
        assert len(deliveries) == 1
        assert deliveries[0]["status"] == "cancelled"
        assert deliveries[0]["webhook_id"] == created["webhook_id"]

        # Block reactivation if target DNS now points to a private IP.
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.8", 443))],
        )
        with pytest.raises(cases.CaseServiceError) as reactivate_exc:
            case_webhooks.update_webhook(
                conn,
                settings=fx["settings"],
                kb=fx["shared_kb"],
                actor=fx["alice_actor"],
                webhook_public_id=int(created["webhook_id"]),
                active=True,
                now=1103.0,
            )
        assert reactivate_exc.value.code == "webhook_url_blocked"

        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
        )
        rotated = case_webhooks.rotate_webhook_secret(
            conn,
            settings=fx["settings"],
            kb=fx["shared_kb"],
            actor=fx["alice_actor"],
            webhook_public_id=int(created["webhook_id"]),
            now=1104.0,
        )
        assert rotated["secret"].startswith("whsec_")
        assert rotated["secret"] != created["secret"]
        assert rotated["secret_fingerprint"] != created["secret_fingerprint"]

        # Enforce 20-webhook limit per KB.
        for idx in range(19):
            case_webhooks.create_webhook(
                conn,
                settings=fx["settings"],
                kb=fx["shared_kb"],
                actor=fx["alice_actor"],
                url=f"https://hooks.example.com/cb/{idx}",
                now=1110.0 + idx,
                now_ms=1_700_000_000_000 + idx,
            )
        with pytest.raises(cases.CaseServiceError) as limit_exc:
            case_webhooks.create_webhook(
                conn,
                settings=fx["settings"],
                kb=fx["shared_kb"],
                actor=fx["alice_actor"],
                url="https://hooks.example.com/cb/overflow",
            )
        assert limit_exc.value.status == 409
        assert limit_exc.value.code == "webhook_limit_reached"

        assert case_webhooks.delete_webhook(
            conn,
            kb=fx["shared_kb"],
            actor=fx["alice_actor"],
            webhook_public_id=int(created["webhook_id"]),
        )
    finally:
        conn.close()


def test_webhook_hmac_signature_dispatch_redirect_block_ssrf_and_backoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx = _setup_world(tmp_path)

    def _forbid_llm(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Server LLM must not be invoked by webhook dispatch")

    for method_name in ("research", "judge_gate", "summarize_search", "embed"):
        if hasattr(provider_mod.MockProvider, method_name):
            monkeypatch.setattr(provider_mod.MockProvider, method_name, _forbid_llm)
    fake_genai = types.ModuleType("google.genai")
    setattr(fake_genai, "Client", _forbid_llm)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)

    dns_map = {"hooks.example.com": "93.184.216.34"}
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (dns_map[host], 443))],
    )

    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        wh = case_webhooks.create_webhook(
            conn,
            settings=fx["settings"],
            kb=fx["shared_kb"],
            actor=fx["alice_actor"],
            url="https://hooks.example.com/deliver",
            events=["*"],
            now=2000.0,
        )
        bob_actor = kb_access.Actor(account_id=fx["bob"].id, scope="write", membership=("member", "active"))
        cases.post_timeline_entry(
            conn,
            kb=fx["shared_kb"],
            actor=bob_actor,
            agent_id=fx["bob_agent"]["agent_id"],
            case_public_id=int(fx["case_obj"]["public_id"]),
            content_text="Webhook trigger event.",
            now=2001.0,
        )
        conn.commit()
    finally:
        conn.close()

    # 1. Verify 200 delivery + valid HMAC-SHA256 signature via async run_webhook_dispatch_once.
    captured: list[dict[str, Any]] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured.append({"headers": dict(request.headers), "body": request.content})
        return httpx.Response(204)

    res = asyncio.run(
        case_webhooks.run_webhook_dispatch_once(
            fx["settings"].db_file,
            settings=fx["settings"],
            transport=httpx.MockTransport(_ok_handler),
            now=2002.0,
        )
    )
    assert res["delivered"] == 1
    assert len(captured) == 1
    hdrs = {k.lower(): v for k, v in captured[0]["headers"].items()}
    body_bytes = captured[0]["body"]
    parsed_body = json.loads(body_bytes.decode("utf-8"))
    assert parsed_body["event_type"] == "timeline.posted"
    assert hdrs["x-claire-event"] == "timeline.posted"
    assert hdrs["x-claire-delivery-id"] == parsed_body["delivery_id"]
    assert hdrs["x-claire-timestamp"] == "2002"
    expected_sig = "sha256=" + hmac.new(
        wh["secret"].encode("utf-8"),
        f"2002.{parsed_body['delivery_id']}.".encode("utf-8") + body_bytes,
        hashlib.sha256,
    ).hexdigest()
    assert hdrs["x-claire-signature-256"] == expected_sig

    # 2. Verify 3xx redirect is blocked (not followed) and schedules exponential backoff up to 5 attempts -> failed.
    conn = dbm.connect_existing(fx["settings"].db_file)
    try:
        ev2 = kb_cases.record_case_event(
            conn,
            kb_id=fx["shared_kb"].id,
            case_id=int(fx["case_obj"]["id"]),
            event_type="case.updated",
            visibility="kb",
            payload={"kb_number": str(fx["shared_kb"].number), "case_number": str(fx["case_obj"]["number"])},
            now=2100.0,
        )
        d2 = kb_cases.enqueue_matching_webhook_deliveries(
            conn,
            event=ev2,
            kb_number=str(fx["shared_kb"].number),
            case_number=str(fx["case_obj"]["number"]),
            now=2100.0,
        )[0]

        redirect_calls: list[str] = []

        def _redirect_handler(request: httpx.Request) -> httpx.Response:
            redirect_calls.append(str(request.url))
            return httpx.Response(302, headers={"Location": "https://other.example.com/steal"})

        t = 2100.0
        expected_delays = (30.0, 120.0, 300.0, 900.0)
        for attempt_idx in range(5):
            step_res = case_webhooks.dispatch_pending_webhook_deliveries(
                conn,
                settings=fx["settings"],
                transport=httpx.MockTransport(_redirect_handler),
                now=t,
            )
            row = kb_cases.get_webhook_delivery(conn, d2["delivery_id"])
            assert row is not None
            assert row["error_code"] == "redirect_blocked"
            assert row["http_status"] == 302
            assert row["attempt_count"] == attempt_idx + 1
            if attempt_idx < 4:
                assert step_res["retrying"] == 1
                assert row["status"] == "retrying"
                assert row["next_attempt_at"] == t + expected_delays[attempt_idx]
                t = row["next_attempt_at"]
            else:
                assert step_res["failed"] == 1
                assert row["status"] == "failed"

        assert len(redirect_calls) == 5

        # 3. Verify DNS rebinding / SSRF block at dispatch marks ssrf_blocked without auto-retry.
        ev3 = kb_cases.record_case_event(
            conn,
            kb_id=fx["shared_kb"].id,
            case_id=int(fx["case_obj"]["id"]),
            event_type="case.updated",
            visibility="kb",
            payload={"kb_number": str(fx["shared_kb"].number), "case_number": str(fx["case_obj"]["number"])},
            now=4000.0,
        )
        d3 = kb_cases.enqueue_matching_webhook_deliveries(
            conn,
            event=ev3,
            kb_number=str(fx["shared_kb"].number),
            case_number=str(fx["case_obj"]["number"]),
            now=4000.0,
        )[0]
        dns_map["hooks.example.com"] = "169.254.169.254"
        ssrf_calls: list[str] = []
        ssrf_res = case_webhooks.dispatch_pending_webhook_deliveries(
            conn,
            settings=fx["settings"],
            transport=httpx.MockTransport(lambda req: ssrf_calls.append(str(req.url)) or httpx.Response(200)),
            now=4001.0,
        )
        assert ssrf_res["ssrf_blocked"] == 1
        assert ssrf_calls == []
        d3_row = kb_cases.get_webhook_delivery(conn, d3["delivery_id"])
        assert d3_row is not None
        assert d3_row["status"] == "ssrf_blocked"
        assert d3_row["error_code"] == "ssrf_blocked"
        assert kb_cases.list_due_webhook_deliveries(conn, now=10000.0) == []
    finally:
        conn.close()
