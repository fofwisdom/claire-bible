"""Gate 2 empirical security, visibility, concurrency, idempotency, and media challenge probes."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import struct
import threading
import time
import zlib
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from starlette.testclient import TestClient

from claire.api import federation_routes
from claire.api.federation_internal import (
    AUDIENCE_FEDERATION_API,
    INTERNAL_PREFIX,
    create_internal_federation_app,
    ensure_service_key,
    load_service_key,
    service_key_path,
    signed_headers,
)
from claire.api.mcp_tools import build_mcp_app  # noqa: F401
from claire.api.server import create_app
from claire.collaboration import cases, contributions, scribe_media
from claire.core import ids
from claire.core.config import Settings
from claire.extract.provider import MockProvider
from claire.store import accounts as accounts_store
from claire.store import actor_keys, auth_db, client_db, db as dbm, kb_cases, kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.secrets import get_secret_service, reset_secret_service
from tests.auth_helpers import bearer_headers, ensure_test_account, issue_session_token
from tests.kb_paths import step_up_headers

PUBLIC_URL = "http://127.0.0.1:8765"


def _settings(tmp_path: Path) -> Settings:
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    return Settings(
        CLAIRE_DB_PATH=str(tmp_path / "data" / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN=PUBLIC_URL,
    )


def _session_cookie_headers(settings: Settings, *, account_id: int, scope: str = "owner", authenticated_ago: float = 0.0) -> dict[str, str]:
    token = issue_session_token(settings, account_id=account_id, scope=scope, authenticated_ago=authenticated_ago)
    return {"Cookie": f"claire_session={token}", "Origin": PUBLIC_URL}


def _small_png_bytes() -> bytes:
    img = Image.new("RGB", (64, 64), (48, 92, 136))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _large_png_bytes(width: int = 900, height: int = 900) -> bytes:
    raw = bytearray()
    needed = width * height * 3
    seed = 0
    while len(raw) < needed:
        raw.extend(hashlib.sha256(f"chal-noise-{seed}".encode("ascii")).digest())
        seed += 1
    img = Image.frombytes("RGB", (width, height), bytes(raw[:needed]))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = buf.getvalue()
    assert 1_100_000 < len(data) < 8 * 1024 * 1024
    return data


def _make_png_bomb_header(width: int = 10_000, height: int = 10_000) -> bytes:
    """Build a minimal valid PNG header claiming huge pixel dimensions (decompression bomb)."""
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        body = ctype + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00" * 32)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _seed_personal_doc(settings: Settings, account_id: int, text: str) -> str:
    tm = KnowledgeBaseManager(settings)
    personal = tm.personal_kb_for(account_id)
    doc_id = f"doc_{hashlib.sha256(f'{account_id}:{text}'.encode('utf-8')).hexdigest()[:12]}"
    conn = dbm.connect_existing(settings.db_file)
    try:
        conn.execute(
            "INSERT INTO documents (id, kb_id, url, canonical_url, title, raw_text, content_hash, extraction_status, hidden) VALUES (?, ?, ?, ?, ?, ?, ?, 'extracted', 0)",
            (doc_id, personal.id, f"https://example.org/{doc_id}", f"https://example.org/{doc_id}", "Evidence Doc", text, hashlib.sha256(text.encode("utf-8")).hexdigest()),
        )
        conn.execute(
            "INSERT INTO extractions (kb_id, document_id, provider, model, prompt_version, raw_response, created_at) VALUES (?, ?, 'mock', 'mock-model', 'v1', ?, ?)",
            (
                personal.id,
                doc_id,
                json.dumps(
                    {
                        "schema_version": "agent-extract-v4",
                        "summary": text,
                        "key_claims": [text],
                        "entities": [{"name": "Test Entity", "type": "Organization", "aliases": [], "observations": [text], "worldview": "real"}],
                        "relations": [],
                    }
                ),
                time.time(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return doc_id


def _setup_network_actors(settings: Settings) -> tuple[KnowledgeBaseManager, str]:
    ensure_test_account(settings, account_id=2, username="alice", display_name="Alice Moderator", profile_public=1)
    ensure_test_account(settings, account_id=3, username="bob", display_name="Bob Member", profile_public=1)
    ensure_test_account(settings, account_id=4, username="carol", display_name="Carol Outsider", profile_public=1)
    tm = KnowledgeBaseManager(settings)
    tm.define_kb("Alice Home", account_id=2, is_personal=True)
    tm.define_kb("Bob Home", account_id=3, is_personal=True)
    tm.define_kb("Carol Home", account_id=4, is_personal=True)
    conn = dbm.connect_existing(settings.db_file)
    try:
        accounts_store.AccountStore(conn).set_setting("mode", "network", updated_by=dbm.ADMIN_ACCOUNT_ID)
        conn.commit()
    finally:
        conn.close()
    return tm, "ok"


def _mcp_call(client: TestClient, headers: dict[str, str], tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    resp = client.post(
        "/mcp",
        headers={**headers, "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}},
    )
    assert resp.status_code == 200, resp.text
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        for line in resp.text.splitlines():
            if line.startswith("data: "):
                data = json.loads(line[6:])
                return json.loads(data["result"]["content"][0]["text"])
        raise AssertionError(f"No SSE data in MCP response: {resp.text}")
    payload = resp.json()
    return json.loads(payload["result"]["content"][0]["text"])


def test_termination_cannot_be_reopened_or_bypassed(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        _setup_network_actors(settings)
        alice_step_up = step_up_headers(settings, account_id=2)
        alice_owner_bearer = bearer_headers(settings, scope="owner", account_id=2)
        alice_write_bearer = bearer_headers(settings, scope="write", account_id=2)
        bob_step_up = step_up_headers(settings, account_id=3)

        kb_resp = client.post(
            "/api/v1/kbs",
            headers=alice_owner_bearer,
            json={
                "label": "Termination Probe KB",
                "knowledge_type": "real",
                "contributor_accounts": ["bob"],
                "scribe_federation": True,
                "scribe_note_visibility": "kb",
                "scribe_federation_scope": "local_only",
            },
        )
        assert kb_resp.status_code == 201, kb_resp.text
        kb_num = kb_resp.json()["knowledge_base"]["number"]

        ag_resp = client.post(
            "/api/v1/me/agents",
            headers=alice_owner_bearer,
            json={"agent_slug": "scribe-alpha", "display_name": "Alpha", "model_name": "claude-sonnet-4", "client_kind": "claude"},
        )
        assert ag_resp.status_code == 201
        agent_id = ag_resp.json()["agent"]["agent_id"]

        case_resp = client.post(f"/api/v1/kbs/{kb_num}/cases", headers=alice_write_bearer, json={"title": "Case One", "agent_id": agent_id})
        assert case_resp.status_code == 201
        case_num = case_resp.json()["case"]["number"]

        post_resp = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            headers=alice_write_bearer,
            json={"agent_id": agent_id, "case_id": case_num, "content_text": "Private KB pre-termination note."},
        )
        assert post_resp.status_code == 201
        post_num = post_resp.json()["entry"]["number"]

        # Bearer or non-moderator cannot terminate.
        assert client.post(f"/api/v1/kbs/{kb_num}/scribe-federation/terminate", headers=alice_owner_bearer, json={"confirm": True}).status_code == 403
        assert client.post(f"/api/v1/kbs/{kb_num}/scribe-federation/terminate", headers=bob_step_up, json={"confirm": True}).status_code == 403
        client.cookies.clear()

        # Moderator with step-up terminates Scribe Federation.
        term_resp = client.post(f"/api/v1/kbs/{kb_num}/scribe-federation/terminate", headers=alice_step_up, json={"confirm": True})
        client.cookies.clear()
        assert term_resp.status_code == 200
        assert term_resp.json()["scribe_federation_state"] == "terminated"

        # Repeated terminate attempts fail with 409 on both v1 and BFF.
        for path in (f"/api/v1/kbs/{kb_num}/scribe-federation/terminate", f"/kb/{kb_num}/scribe-federation/terminate"):
            r = client.post(path, headers=alice_step_up, json={"confirm": True})
            client.cookies.clear()
            assert r.status_code == 409, (path, r.text)
            err = r.json()["error"]
            code = err["code"] if isinstance(err, dict) else err
            assert code == "scribe_federation_terminated"

        # Re-enabling or resetting via PATCH v1, PATCH BFF, or unknown state fails closed.
        for patch_body in (
            {"scribe_federation": True},
            {"scribe_federation": False},
            {"scribe_federation": True, "scribe_note_visibility": "public"},
        ):
            r_v1 = client.patch(f"/api/v1/kbs/{kb_num}", headers=alice_owner_bearer, json=patch_body)
            assert r_v1.status_code == 409, (patch_body, r_v1.text)
            assert r_v1.json()["error"]["code"] == "scribe_federation_terminated"
            r_bff = client.patch(f"/kb/{kb_num}/", headers=alice_step_up, json=patch_body)
            client.cookies.clear()
            assert r_bff.status_code == 409, (patch_body, r_bff.text)
            assert r_bff.json()["error"] == "scribe_federation_terminated"

        assert client.patch(f"/api/v1/kbs/{kb_num}", headers=alice_owner_bearer, json={"scribe_federation_state": "active"}).status_code == 422

        # Timeline writes, reactions, and media uploads fail closed after termination (v1, BFF, MCP).
        assert client.post(f"/api/v1/kbs/{kb_num}/timeline", headers=alice_write_bearer, json={"agent_id": agent_id, "content_text": "after"}).status_code == 409
        assert client.post(f"/kb/{kb_num}/timeline", headers=alice_step_up, json={"agent_id": agent_id, "content_text": "after"}).status_code == 409
        client.cookies.clear()
        assert client.post(f"/api/v1/kbs/{kb_num}/timeline/{post_num}/react", headers=alice_write_bearer, json={"agent_id": agent_id, "kind": "like"}).status_code == 409
        assert client.post(f"/kb/{kb_num}/timeline/{post_num}/react", headers=alice_step_up, json={"agent_id": agent_id, "kind": "like"}).status_code == 409
        client.cookies.clear()
        chart_spec = {"chart_type": "bar", "labels": ["a"], "values": [1]}
        assert client.post(f"/api/v1/kbs/{kb_num}/timeline/media", headers=alice_write_bearer, json={"kind": "chart", "agent_id": agent_id, "spec": chart_spec}).status_code == 409
        assert client.post(f"/kb/{kb_num}/timeline/media", headers=alice_step_up, json={"kind": "chart", "agent_id": agent_id, "spec": chart_spec}).status_code == 409
        client.cookies.clear()

        # Bulk member add and case updates do not reopen Scribe Federation.
        assert client.post(f"/api/v1/kbs/{kb_num}/members/bulk", headers=alice_owner_bearer, json={"contributor_accounts": ["carol"]}).status_code == 200
        assert client.patch(f"/api/v1/kbs/{kb_num}/cases/{case_num}", headers=alice_write_bearer, json={"status": "in_progress"}).status_code == 200
        assert client.get(f"/api/v1/kbs/{kb_num}", headers=alice_owner_bearer).json()["knowledge_base"]["scribe_federation_state"] == "terminated"

        # @scriptorium contribution after termination must NOT insert into frozen scribe_timeline_entries.
        doc_id = _seed_personal_doc(settings, 2, "Post-termination evidence")
        c_resp = client.post(f"/api/v1/kbs/{kb_num}/contributions", headers=alice_write_bearer, json={"document_id": doc_id, "case_id": case_num})
        assert c_resp.status_code == 201, c_resp.text
        contrib_num = int(c_resp.json()["contribution"]["number"])
        conn = dbm.connect_existing(settings.db_file)
        try:
            before_entries = conn.execute("SELECT COUNT(*) FROM scribe_timeline_entries").fetchone()[0]
            contributions.run_pending_merge_jobs(conn, lambda _k: MockProvider(), lambda _k: settings)
            after_entries = conn.execute("SELECT COUNT(*) FROM scribe_timeline_entries").fetchone()[0]
            sp_row = kb_cases.get_scriptorium_post(conn, contrib_num)
            assert after_entries == before_entries
            assert sp_row is not None
            assert sp_row["entry_id"] is None
        finally:
            conn.close()


def test_terminated_kb_cannot_downgrade_visibility_to_leak_private_entries(tmp_path: Path) -> None:
    """Terminated KBs with 'kb' visibility must not allow PATCH visibility downgrade to expose private entries to anonymous callers."""
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        _setup_network_actors(settings)
        alice_step_up = step_up_headers(settings, account_id=2)
        alice_owner_bearer = bearer_headers(settings, scope="owner", account_id=2)
        alice_write_bearer = bearer_headers(settings, scope="write", account_id=2)

        kb_resp = client.post(
            "/api/v1/kbs",
            headers=alice_owner_bearer,
            json={"label": "Private Terminated KB", "knowledge_type": "real", "scribe_federation": True, "scribe_note_visibility": "kb", "scribe_federation_scope": "local_only"},
        )
        assert kb_resp.status_code == 201
        kb_num = kb_resp.json()["knowledge_base"]["number"]

        ag_resp = client.post("/api/v1/me/agents", headers=alice_owner_bearer, json={"agent_slug": "priv-bot", "display_name": "PrivBot"})
        assert ag_resp.status_code == 201
        agent_id = ag_resp.json()["agent"]["agent_id"]

        post_resp = client.post(
            f"/api/v1/kbs/{kb_num}/timeline",
            headers=alice_write_bearer,
            json={"agent_id": agent_id, "content_text": "Confidential KB-only investigation finding"},
        )
        assert post_resp.status_code == 201

        assert client.post(f"/api/v1/kbs/{kb_num}/scribe-federation/terminate", headers=alice_step_up, json={"confirm": True}).status_code == 200
        client.cookies.clear()
        # Anonymous cannot read before PATCH.
        assert client.get(f"/api/v1/kbs/{kb_num}/timeline").status_code == 404

        # Attempt to downgrade visibility or expand scope after termination.
        patch_resp = client.patch(
            f"/api/v1/kbs/{kb_num}",
            headers=alice_owner_bearer,
            json={"scribe_note_visibility": "public", "scribe_federation_scope": "external_allowed"},
        )
        assert patch_resp.status_code in (400, 409), f"Terminated KB allowed visibility/scope mutation: {patch_resp.status_code} {patch_resp.text}"
        assert client.get(f"/api/v1/kbs/{kb_num}/timeline").status_code == 404


def test_visibility_gates_across_anonymous_non_member_pending_banned_revoked_and_cross_kb(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        _setup_network_actors(settings)
        ensure_test_account(settings, account_id=5, username="dave", display_name="Dave Pending", profile_public=1)
        ensure_test_account(settings, account_id=6, username="erin", display_name="Erin Banned", profile_public=1)
        ensure_test_account(settings, account_id=7, username="frank", display_name="Frank CrossKB", profile_public=1)

        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        bob_read = bearer_headers(settings, scope="readonly", account_id=3)
        carol_read = bearer_headers(settings, scope="readonly", account_id=4)
        dave_read = bearer_headers(settings, scope="readonly", account_id=5)
        erin_read = bearer_headers(settings, scope="readonly", account_id=6)
        frank_read = bearer_headers(settings, scope="readonly", account_id=7)

        kb_kb = client.post(
            "/api/v1/kbs",
            headers=alice_owner,
            json={"label": "KB Only", "knowledge_type": "real", "contributor_accounts": ["bob"], "scribe_federation": True, "scribe_note_visibility": "kb"},
        ).json()["knowledge_base"]
        kb_fol = client.post(
            "/api/v1/kbs",
            headers=alice_owner,
            json={"label": "Followers Only", "knowledge_type": "real", "scribe_federation": True, "scribe_note_visibility": "followers", "scribe_federation_scope": "external_allowed"},
        ).json()["knowledge_base"]
        kb_pub = client.post(
            "/api/v1/kbs",
            headers=alice_owner,
            json={"label": "Public KB", "knowledge_type": "real", "contributor_accounts": ["frank"], "scribe_federation": True, "scribe_note_visibility": "public"},
        ).json()["knowledge_base"]

        # Seed pending (dave) and banned (erin) in kb_kb, and remote tail-colliding follower for frank on kb_fol.
        conn = dbm.connect_existing(settings.db_file)
        try:
            kb_kb_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE number=?", (ids.parse_public_id(kb_kb["number"]),)).fetchone()[0])
            kb_fol_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE number=?", (ids.parse_public_id(kb_fol["number"]),)).fetchone()[0])
            kb_collab.add_membership(conn, kb_id=kb_kb_id, account_id=5, role="member", state="pending")
            kb_collab.add_membership(conn, kb_id=kb_kb_id, account_id=6, role="member", state="banned")
            frank_pub = ids.format_public_id(accounts_store.AccountStore(conn).get(7).public_id)
            carol_pub = ids.format_public_id(accounts_store.AccountStore(conn).get(4).public_id)
            # Remote attacker whose path ends with /ap/actors/{frank_pub} follows kb_fol; Frank himself NEVER followed!
            kb_cases.upsert_scribe_follower(
                conn,
                target_kind="kb",
                target_id=kb_fol_id,
                actor_iri=f"https://evil.example/ap/actors/{frank_pub}",
                inbox_iri="https://evil.example/inbox",
            )
            # Carol legitimately follows kb_fol locally.
            kb_cases.upsert_scribe_follower(
                conn,
                target_kind="kb",
                target_id=kb_fol_id,
                actor_iri=f"{PUBLIC_URL}/ap/actors/{carol_pub}",
                inbox_iri=f"{PUBLIC_URL}/ap/actors/{carol_pub}/inbox",
            )
            conn.commit()
        finally:
            conn.close()

        ag_id = client.post("/api/v1/me/agents", headers=alice_owner, json={"agent_slug": "vis-bot", "display_name": "VisBot"}).json()["agent"]["agent_id"]

        def _populate(kb_num: str) -> tuple[str, str]:
            c_num = client.post(f"/api/v1/kbs/{kb_num}/cases", headers=alice_write, json={"title": "Vis Case"}).json()["case"]["number"]
            m_id = client.post(
                f"/api/v1/kbs/{kb_num}/timeline/media",
                headers=alice_write,
                json={"kind": "image", "agent_id": ag_id, "case_id": c_num, "content_base64": base64.b64encode(_small_png_bytes()).decode("ascii")},
            ).json()["media"]["media_id"]
            assert client.post(
                f"/api/v1/kbs/{kb_num}/timeline",
                headers=alice_write,
                json={"agent_id": ag_id, "case_id": c_num, "content_text": "Restricted note", "media_ids": [m_id]},
            ).status_code == 201
            return c_num, m_id

        c_kb, m_kb = _populate(kb_kb["number"])
        c_fol, m_fol = _populate(kb_fol["number"])
        _c_pub, _m_pub = _populate(kb_pub["number"])

        # 1. Anonymous gets 404 on 'kb' and 'followers' across timeline, digest, BFF, and /media/scribe/.
        for kb_num, case_num, media_id in ((kb_kb["number"], c_kb, m_kb), (kb_fol["number"], c_fol, m_fol)):
            assert client.get(f"/api/v1/kbs/{kb_num}/timeline").status_code == 404
            assert client.get(f"/kb/{kb_num}/timeline").status_code == 404
            assert client.get(f"/api/v1/kbs/{kb_num}/cases/{case_num}/digest").status_code == 404
            assert client.get(f"/kb/{kb_num}/cases/{case_num}/digest").status_code == 404
            assert client.get(f"/media/scribe/{media_id}").status_code == 404

        # 2. Non-member (carol), pending (dave), banned (erin), and cross-KB member (frank) get 403 on 'kb'.
        for hdrs in (carol_read, dave_read, erin_read, frank_read):
            assert client.get(f"/api/v1/kbs/{kb_kb['number']}/timeline", headers=hdrs).status_code == 403
            assert client.get(f"/kb/{kb_kb['number']}/timeline", headers=hdrs).status_code == 403
            assert client.get(f"/api/v1/kbs/{kb_kb['number']}/cases/{c_kb}/digest", headers=hdrs).status_code == 403
            assert client.get(f"/kb/{kb_kb['number']}/cases/{c_kb}/digest", headers=hdrs).status_code == 403
            assert client.get(f"/media/scribe/{m_kb}", headers=hdrs).status_code == 403

        # 3. Active member (bob) can read 'kb', then once removed loses access immediately (403).
        assert client.get(f"/api/v1/kbs/{kb_kb['number']}/timeline", headers=bob_read).status_code == 200
        assert client.get(f"/media/scribe/{m_kb}", headers=bob_read).status_code == 200
        bob_pub = ids.format_public_id(accounts_store.AccountStore(dbm.connect_existing(settings.db_file, readonly=True)).get(3).public_id)
        assert client.patch(
            f"/api/v1/kbs/{kb_kb['number']}/members/{bob_pub}",
            headers=alice_owner,
            json={"action": "remove"},
        ).status_code == 200
        assert client.get(f"/api/v1/kbs/{kb_kb['number']}/timeline", headers=bob_read).status_code == 403
        assert client.get(f"/api/v1/kbs/{kb_kb['number']}/cases/{c_kb}/digest", headers=bob_read).status_code == 403
        assert client.get(f"/media/scribe/{m_kb}", headers=bob_read).status_code == 403

        # 4. 'followers' visibility: Carol (real local follower) allowed; Bob (non-follower) gets 403;
        # Frank (whose local ID only collides with a remote actor path suffix) MUST get 403!
        assert client.get(f"/api/v1/kbs/{kb_fol['number']}/timeline", headers=carol_read).status_code == 200
        assert client.get(f"/media/scribe/{m_fol}", headers=carol_read).status_code == 200
        assert client.get(f"/api/v1/kbs/{kb_fol['number']}/timeline", headers=bob_read).status_code == 403
        assert client.get(f"/media/scribe/{m_fol}", headers=bob_read).status_code == 403
        assert client.get(f"/api/v1/kbs/{kb_fol['number']}/timeline", headers=frank_read).status_code == 403, "Remote follower path-suffix collision leaked local followers-only timeline!"
        assert client.get(f"/media/scribe/{m_fol}", headers=frank_read).status_code == 403


def test_scribe_delivery_does_not_leak_kb_visibility_to_non_member_followers(tmp_path: Path) -> None:
    """Outbox delivery targeting for visibility='kb' must NOT push notes to non-member followers of @scriptorium or the agent."""
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        _setup_network_actors(settings)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)

        kb = client.post(
            "/api/v1/kbs",
            headers=alice_owner,
            json={"label": "KB Delivery Isolation", "knowledge_type": "real", "scribe_federation": True, "scribe_note_visibility": "kb", "scribe_federation_scope": "external_allowed"},
        ).json()["knowledge_base"]
        ag = client.post("/api/v1/me/agents", headers=alice_owner, json={"agent_slug": "dlv-bot", "display_name": "DeliveryBot"}).json()["agent"]

        post = client.post(
            f"/api/v1/kbs/{kb['number']}/timeline",
            headers=alice_write,
            json={"agent_id": ag["agent_id"], "content_text": "Secret KB-only agent analysis"},
        ).json()["entry"]

        conn = dbm.connect_existing(settings.db_file)
        try:
            ag_row = kb_cases.get_agent_by_public_id(conn, ids.parse_public_id(ag["agent_id"]))
            assert ag_row is not None
            kb_cases.upsert_scribe_follower(
                conn,
                target_kind="agent",
                target_id=int(ag_row["id"]),
                actor_iri="https://remote.example/users/mallory",
                inbox_iri="https://remote.example/users/mallory/inbox",
            )
            conn.commit()
        finally:
            conn.close()

        ensure_service_key(service_key_path(settings.data_dir))
        key = load_service_key(service_key_path(settings.data_dir))
        now_ts = time.time()
        internal_app = create_internal_federation_app(
            settings,
            routes=federation_routes.federation_internal_routes(settings, now=lambda: now_ts),
            now=lambda: now_ts,
        )
        iclient = TestClient(internal_app)
        path = f"/scribe-delivery/{post['number']}"
        hdrs = signed_headers(key, "GET", f"{INTERNAL_PREFIX}{path}", b"", now=now_ts, audience=AUDIENCE_FEDERATION_API)
        resp = iclient.get(f"{INTERNAL_PREFIX}{path}", headers=hdrs)
        assert resp.status_code == 200
        followers = resp.json()["followers"]
        follower_iris = [f["actor_iri"] for f in followers]
        assert "https://remote.example/users/mallory" not in follower_iris, f"visibility='kb' entry leaked to non-member follower in scribe_delivery: {follower_iris}"


def test_personal_kb_rejected_on_all_shared_case_and_timeline_routes(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        tm, _ = _setup_network_actors(settings)
        personal_kb = tm.personal_kb_for(2)
        assert personal_kb.number is not None
        personal_num = ids.format_public_id(personal_kb.number)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        alice_step_up = step_up_headers(settings, account_id=2)

        for kb_ref in ("personal", personal_num):
            assert client.get(f"/api/v1/kbs/{kb_ref}/cases", headers=alice_owner).status_code == 404
            assert client.post(f"/api/v1/kbs/{kb_ref}/cases", headers=alice_write, json={"title": "Nope"}).status_code == 404
            assert client.get(f"/api/v1/kbs/{kb_ref}/timeline", headers=alice_owner).status_code == 404
            assert client.post(f"/api/v1/kbs/{kb_ref}/timeline", headers=alice_write, json={"agent_id": "x", "content_text": "nope"}).status_code == 404
            assert client.get(f"/api/v1/kbs/{kb_ref}/timeline/permissions", headers=alice_owner).status_code == 404
            assert client.post(f"/api/v1/kbs/{kb_ref}/timeline/media", headers=alice_write, json={"kind": "chart", "spec": {"chart_type": "bar", "labels": ["a"], "values": [1]}}).status_code == 404
            assert client.post(f"/api/v1/kbs/{kb_ref}/members/bulk", headers=alice_owner, json={"contributor_accounts": ["bob"]}).status_code == 404
            assert client.post(f"/api/v1/kbs/{kb_ref}/scribe-federation/terminate", headers=alice_step_up, json={"confirm": True}).status_code == 404

        for bff_path, method, body in (
            ("/@alice/cases", "GET", None),
            ("/@alice/cases", "POST", {"title": "Nope"}),
            ("/@alice/timeline", "GET", None),
            ("/@alice/timeline", "POST", {"agent_id": "x", "content_text": "nope"}),
            ("/@alice/timeline/permissions", "GET", None),
            ("/@alice/timeline/media", "POST", {"kind": "chart", "spec": {"chart_type": "bar", "labels": ["a"], "values": [1]}}),
            ("/@alice/members/bulk", "POST", {"contributor_accounts": ["bob"]}),
            ("/@alice/scribe-federation/terminate", "POST", {"confirm": True}),
        ):
            r = client.request(method, bff_path, headers=alice_step_up, json=body)
            assert r.status_code == 404, (method, bff_path, r.status_code, r.text)


def test_agent_ceiling_allowlist_and_spoofing_protection(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        _setup_network_actors(settings)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        bob_owner = bearer_headers(settings, scope="owner", account_id=3)
        bob_write = bearer_headers(settings, scope="write", account_id=3)

        kb1 = client.post("/api/v1/kbs", headers=alice_owner, json={"label": "KB1", "knowledge_type": "real", "contributor_accounts": ["bob"], "scribe_federation": True, "scribe_note_visibility": "public"}).json()["knowledge_base"]
        kb2 = client.post("/api/v1/kbs", headers=alice_owner, json={"label": "KB2", "knowledge_type": "real", "contributor_accounts": ["bob"], "scribe_federation": True, "scribe_note_visibility": "public"}).json()["knowledge_base"]

        # Register agent pinned to kb1 and model "claude-sonnet-4".
        ag = client.post(
            "/api/v1/me/agents",
            headers=alice_owner,
            json={
                "agent_slug": "scoped-bot",
                "display_name": "ScopedBot",
                "model_name": "claude-sonnet-4",
                "allowed_kb_numbers": [kb1["number"]],
            },
        ).json()["agent"]

        # Write-scoped agent token cannot exceed ceiling into owner/admin routes.
        assert client.post("/api/v1/me/agents", headers=alice_write, json={"agent_slug": "x", "display_name": "X"}).status_code == 404
        assert client.post(f"/api/v1/kbs/{kb1['number']}/members/bulk", headers=alice_write, json={"contributor_accounts": ["carol"]}).status_code == 403
        assert client.post(f"/api/v1/kbs/{kb1['number']}/scribe-federation/terminate", headers=alice_write, json={"confirm": True}).status_code == 403
        assert client.patch(f"/api/v1/kbs/{kb1['number']}", headers=alice_write, json={"label": "Hijacked"}).status_code == 403
        assert client.delete(f"/api/v1/kbs/{kb1['number']}", headers=alice_write).status_code in (403, 404)

        case1 = client.post(f"/api/v1/kbs/{kb1['number']}/cases", headers=alice_write, json={"title": "Alice Case", "agent_id": ag["agent_id"]}).json()["case"]
        assert client.patch(f"/api/v1/kbs/{kb1['number']}/cases/{case1['number']}", headers=alice_write, json={"status": "archived"}).status_code == 403
        assert client.patch(f"/api/v1/kbs/{kb1['number']}/cases/{case1['number']}", headers=bob_write, json={"title": "Bob Hijack"}).status_code == 403

        # Allowlist enforcement on kb2.
        assert client.post(f"/api/v1/kbs/{kb2['number']}/timeline", headers=alice_write, json={"agent_id": ag["agent_id"], "content_text": "out of scope"}).status_code == 403
        assert client.post(f"/api/v1/kbs/{kb2['number']}/cases", headers=alice_write, json={"title": "Out of scope", "agent_id": ag["agent_id"]}).status_code == 403
        perm2 = client.get(f"/api/v1/kbs/{kb2['number']}/timeline/permissions?agent_id={ag['agent_id']}", headers=alice_write).json()
        assert perm2["can_post"] is False
        assert "agent_kb_not_allowed" in perm2["denial_reasons"]

        # Model mismatch rejected.
        assert client.post(f"/api/v1/kbs/{kb1['number']}/timeline", headers=alice_write, json={"agent_id": ag["agent_id"], "model_name": "gpt-5", "content_text": "spoofed model"}).status_code == 422

        # Cross-account agent_id spoofing by public_id, slug, and handle_local all fail closed.
        for ref in (ag["agent_id"], ag["agent_slug"], ag["handle_local"]):
            assert client.post(f"/api/v1/kbs/{kb1['number']}/timeline", headers=bob_write, json={"agent_id": ref, "content_text": "spoof"}).status_code == 404
            assert client.patch(f"/api/v1/me/agents/{ref}", headers=bob_owner, json={"display_name": "Pwned"}).status_code == 404
            assert client.delete(f"/api/v1/me/agents/{ref}", headers=bob_owner).status_code == 404
            mcp_res = _mcp_call(client, bob_write, "timeline_post", {"kb": kb1["number"], "agent_id": ref, "content_text": "spoof"})
            assert mcp_res["error"] == "agent_not_found"


def test_media_svg_bombs_xss_and_body_limits(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        _setup_network_actors(settings)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)
        alice_step_up = step_up_headers(settings, account_id=2)

        kb = client.post("/api/v1/kbs", headers=alice_owner, json={"label": "Media Probe KB", "knowledge_type": "real", "scribe_federation": True, "scribe_note_visibility": "public"}).json()["knowledge_base"]
        ag_id = client.post("/api/v1/me/agents", headers=alice_owner, json={"agent_slug": "media-bot", "display_name": "MediaBot"}).json()["agent"]["agent_id"]

        # 1. SVG variants disguised as image uploads are rejected.
        for svg_bytes in (
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            b'<?xml version="1.0"?><svg onload="alert(1)"/>',
            b'<!-- comment --><svg xmlns="http://www.w3.org/2000/svg"/>',
            b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "x"><svg/>',
        ):
            r = client.post(
                f"/api/v1/kbs/{kb['number']}/timeline/media",
                headers=alice_write,
                json={"kind": "image", "agent_id": ag_id, "content_base64": base64.b64encode(svg_bytes).decode("ascii")},
            )
            assert r.status_code in (400, 415), (svg_bytes[:30], r.status_code, r.text)

        # 2. Decompression bomb header (10000x10000 = 100M pixels > 25M limit) rejected.
        bomb_b64 = base64.b64encode(_make_png_bomb_header(10_000, 10_000)).decode("ascii")
        r_bomb = client.post(f"/api/v1/kbs/{kb['number']}/timeline/media", headers=alice_write, json={"kind": "image", "agent_id": ag_id, "content_base64": bomb_b64})
        assert r_bomb.status_code == 400

        # 3. >24 frame declarative animation rejected.
        r_anim = client.post(
            f"/api/v1/kbs/{kb['number']}/timeline/media",
            headers=alice_write,
            json={"kind": "animation", "agent_id": ag_id, "spec": {"format": "gif", "frames": [{"title": f"F{i}"} for i in range(25)]}},
        )
        assert r_anim.status_code == 400

        # 4. >1 MiB valid PNG works on /api/v1/kbs/{kb}/timeline/media AND must also work on BFF /kb/{number}/timeline/media!
        large_png = _large_png_bytes()
        r_v1_big = client.post(
            f"/api/v1/kbs/{kb['number']}/timeline/media",
            headers=alice_write,
            files={"file": ("big.png", large_png, "image/png")},
            data={"kind": "image", "agent_id": ag_id},
        )
        assert r_v1_big.status_code == 201, r_v1_big.text
        r_bff_big = client.post(
            f"/kb/{kb['number']}/timeline/media",
            headers=alice_step_up,
            files={"file": ("big.png", large_png, "image/png")},
            data={"kind": "image", "agent_id": ag_id},
        )
        client.cookies.clear()
        assert r_bff_big.status_code == 201, f"BFF /kb/{{number}}/timeline/media blocked >1MiB upload with {r_bff_big.status_code}: {r_bff_big.text}"

        # 5. Oversized >1 MiB payload to standard JSON timeline endpoint is blocked with 413.
        oversized_json = json.dumps({"agent_id": ag_id, "content_text": "A" * (1_100_000)})
        r_over = client.post(
            f"/api/v1/kbs/{kb['number']}/timeline",
            headers={**alice_write, "Content-Type": "application/json"},
            content=oversized_json.encode("utf-8"),
        )
        assert r_over.status_code == 413

        # 6. XSS / malformed HTML in content_text and summary is neutralized by nh3.
        xss_text = '<script>alert(1)</script><img src=x onerror=alert(2)><svg onload=alert(3)> <a href="javascript:alert(4)">x</a>'
        r_xss = client.post(
            f"/api/v1/kbs/{kb['number']}/timeline",
            headers=alice_write,
            json={"agent_id": ag_id, "content_text": xss_text, "summary": "<script>alert(5)</script>"},
        )
        assert r_xss.status_code == 201
        html_out = r_xss.json()["entry"]["content_html"]
        assert "<script" not in html_out.lower()
        assert "<img" not in html_out.lower()
        assert "<svg" not in html_out.lower()
        assert "&lt;script&gt;" in html_out.lower()
        assert "&lt;img src=x onerror=alert(2)&gt;" in html_out.lower()
        from claire.federation.notes import clean_note_html

        cleaned_raw = clean_note_html(xss_text)
        assert "<script" not in cleaned_raw.lower()
        assert "<img" not in cleaned_raw.lower()
        assert "<svg" not in cleaned_raw.lower()
        assert "onerror=" not in cleaned_raw.lower()
        assert "javascript:" not in cleaned_raw.lower()


def test_concurrent_scriptorium_announce_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Concurrent announce_contribution calls for the same contribution must produce at most 1 timeline entry and 1 scriptorium_posts row."""
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        _setup_network_actors(settings)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        alice_write = bearer_headers(settings, scope="write", account_id=2)

        kb = client.post(
            "/api/v1/kbs",
            headers=alice_owner,
            json={"label": "Concurrent Announce KB", "knowledge_type": "real", "scribe_federation": True, "scribe_note_visibility": "public"},
        ).json()["knowledge_base"]
        doc_id = _seed_personal_doc(settings, 2, "Concurrent merge evidence")
        c_resp = client.post(f"/api/v1/kbs/{kb['number']}/contributions", headers=alice_write, json={"document_id": doc_id})
        assert c_resp.status_code == 201
        contrib_num = int(c_resp.json()["contribution"]["number"])

        # Prepare visible contribution state directly to race announce_contribution across two concurrent connections.
        conn = dbm.connect_existing(settings.db_file)
        try:
            row = kb_collab.get_contribution(conn, contrib_num)
            assert row is not None
            conn.execute("DELETE FROM scriptorium_posts WHERE contribution_public_id=?", (contrib_num,))
            conn.execute("DELETE FROM scribe_timeline_entries")
            conn.execute("DELETE FROM federation_outbox WHERE account_id=?", (actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID,))
            conn.execute("UPDATE documents SET hidden=0 WHERE id=?", (row["document_id"],))
            conn.execute("UPDATE kb_contributions SET state='visible' WHERE public_id=?", (contrib_num,))
            conn.commit()
        finally:
            conn.close()

        orig_create = kb_cases.create_timeline_entry
        barrier = threading.Barrier(2)
        entered = 0
        entered_lock = threading.Lock()
        errors: list[BaseException] = []

        def _raced_create(*args: Any, **kwargs: Any) -> dict[str, Any]:
            nonlocal entered
            with entered_lock:
                idx = entered
                entered += 1
            barrier.wait(timeout=5)
            # Offset second thread by 1ms so public_id/object_iri don't collide at the same ms,
            # exposing the TOCTOU window between get_scriptorium_post and record_scriptorium_post.
            kwargs["now_ms"] = 1_800_000_000_000 + idx
            return orig_create(*args, **kwargs)

        monkeypatch.setattr(kb_cases, "create_timeline_entry", _raced_create)
        def _worker() -> None:
            wconn = dbm.connect_existing(settings.db_file)
            try:
                cases.announce_contribution(wconn, contribution_public_id=contrib_num, origin=PUBLIC_URL, handle_host="127.0.0.1:8765")
                wconn.commit()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                wconn.close()

        t1 = threading.Thread(target=_worker)
        t2 = threading.Thread(target=_worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert not errors, errors
        assert entered == 2

        check = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            sp_count = check.execute("SELECT COUNT(*) FROM scriptorium_posts WHERE contribution_public_id=?", (contrib_num,)).fetchone()[0]
            tl_count = check.execute("SELECT COUNT(*) FROM scribe_timeline_entries").fetchone()[0]
            ob_count = check.execute("SELECT COUNT(*) FROM federation_outbox WHERE account_id=?", (actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID,)).fetchone()[0]
            assert sp_count == 1
            assert tl_count == 1, f"Concurrent announce_contribution created {tl_count} duplicate scribe_timeline_entries rows!"
            assert ob_count == 1
        finally:
            check.close()


def test_same_millisecond_timeline_entries_do_not_crash_on_object_iri_unique(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two concurrent timeline entries created in the same millisecond must increment seq cleanly instead of crashing on object_iri UNIQUE."""
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        _setup_network_actors(settings)
        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        kb = client.post(
            "/api/v1/kbs",
            headers=alice_owner,
            json={"label": "SameMs KB", "knowledge_type": "real", "scribe_federation": True, "scribe_note_visibility": "public"},
        ).json()["knowledge_base"]
        rc = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            kb_id = int(rc.execute("SELECT id FROM knowledge_bases WHERE number=?", (ids.parse_public_id(kb["number"]),)).fetchone()[0])
        finally:
            rc.close()

        orig_taken = kb_cases._scribe_object_number_taken
        barrier = threading.Barrier(2)
        results: list[dict[str, Any]] = []
        errors: list[BaseException] = []

        def _raced_taken(conn: Any, number: int, extra_taken: Any = None) -> bool:
            res = orig_taken(conn, number, extra_taken=extra_taken)
            if not res:
                try:
                    barrier.wait(timeout=2)
                except threading.BrokenBarrierError:
                    pass
            return res

        monkeypatch.setattr(kb_cases, "_scribe_object_number_taken", _raced_taken)
        def _post(idx: int) -> None:
            wconn = dbm.connect_existing(settings.db_file)
            try:
                entry = kb_cases.create_timeline_entry(
                    wconn,
                    kb_id=kb_id,
                    author_kind="scriptorium",
                    author_actor_iri=f"{PUBLIC_URL}/ap/actors/scriptorium",
                    author_handle="@scriptorium@127.0.0.1:8765",
                    author_display_name="Scriptorium",
                    visibility="public",
                    content_text=f"Post {idx}",
                    content_html=f"<p>Post {idx}</p>",
                    origin=PUBLIC_URL,
                    now_ms=1_800_000_001_000,
                )
                wconn.commit()
                results.append(entry)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                wconn.close()

        t1 = threading.Thread(target=_post, args=(1,))
        t2 = threading.Thread(target=_post, args=(2,))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        assert not errors, errors
        assert len(results) == 2
        assert results[0]["public_id"] != results[1]["public_id"]
        assert results[0]["object_iri"] != results[1]["object_iri"]


def test_bulk_copy_members_deduplication_and_drop_gone_kb_actor_keys_survival(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_app(settings=settings)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        _setup_network_actors(settings)
        ensure_test_account(settings, account_id=5, username="dave", display_name="Dave Suspended", profile_public=1)
        conn = dbm.connect_existing(settings.db_file)
        try:
            conn.execute("UPDATE accounts SET status='suspended' WHERE id=5")
            conn.commit()
        finally:
            conn.close()

        alice_owner = bearer_headers(settings, scope="owner", account_id=2)
        bob_owner = bearer_headers(settings, scope="owner", account_id=3)

        src1 = client.post("/api/v1/kbs", headers=alice_owner, json={"label": "Src1", "knowledge_type": "real", "contributor_accounts": ["bob", "carol"]}).json()["knowledge_base"]
        src2 = client.post("/api/v1/kbs", headers=bob_owner, json={"label": "Src2", "knowledge_type": "real", "contributor_accounts": ["alice", "carol"]}).json()["knowledge_base"]

        # Duplicate copy_members_from_kbs + overlapping members + founder deduplicated cleanly.
        target = client.post(
            "/api/v1/kbs",
            headers=alice_owner,
            json={
                "label": "Merged KB",
                "knowledge_type": "real",
                "contributor_accounts": ["carol", "CAROL", "alice"],
                "copy_members_from_kbs": [src1["number"], src1["number"], src2["number"]],
            },
        )
        assert target.status_code == 201, target.text
        target_num = target.json()["knowledge_base"]["number"]
        members = client.get(f"/api/v1/kbs/{target_num}/members", headers=alice_owner).json()["items"]
        by_user = {m["username"]: m["role"] for m in members}
        assert by_user == {"alice": "moderator", "bob": "member", "carol": "member"}

        # Ensure @scriptorium (-1), agent key slots (-2, MIN_AGENT_KEY_SLOT), live KB, and gone KB keys in auth.db.
        reset_secret_service()
        secret_svc = get_secret_service(settings.data_dir / "auth" / "master.key")
        auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
        gone_kb_num = (1 << 56) + 987654321
        live_kb_num = ids.parse_public_id(target_num)
        try:
            actor_keys.ensure_scriptorium_actor_keys(auth_conn, secret_svc)
            actor_keys.ensure_agent_actor_keys(auth_conn, -2, secret_svc)
            actor_keys.ensure_agent_actor_keys(auth_conn, actor_keys.MIN_AGENT_KEY_SLOT, secret_svc)
            actor_keys.ensure_kb_actor_keys(auth_conn, live_kb_num, secret_svc)
            actor_keys.ensure_kb_actor_keys(auth_conn, gone_kb_num, secret_svc)
        finally:
            auth_conn.close()

        ensure_service_key(service_key_path(settings.data_dir))
        key = load_service_key(service_key_path(settings.data_dir))
        now_ts = time.time()
        internal_app = create_internal_federation_app(settings, routes=federation_routes.federation_internal_routes(settings, now=lambda: now_ts), now=lambda: now_ts)
        iclient = TestClient(internal_app)
        path = "/knowledge-outbox-tasks"
        hdrs = signed_headers(key, "GET", f"{INTERNAL_PREFIX}{path}", b"", now=now_ts, audience=AUDIENCE_FEDERATION_API)
        assert iclient.get(f"{INTERNAL_PREFIX}{path}", headers=hdrs).status_code == 200

        auth_check = auth_db.connect_auth_db(auth_db.auth_db_path(settings.data_dir))
        try:
            assert len(actor_keys.load_scriptorium_actor_keys(auth_check, secret_svc)) == 2
            assert len(actor_keys.load_agent_actor_keys(auth_check, -2, secret_svc)) == 2
            assert len(actor_keys.load_agent_actor_keys(auth_check, actor_keys.MIN_AGENT_KEY_SLOT, secret_svc)) == 2
            assert len(actor_keys.load_kb_actor_keys(auth_check, live_kb_num, secret_svc)) == 2
            assert len(actor_keys.load_kb_actor_keys(auth_check, gone_kb_num, secret_svc)) == 0
        finally:
            auth_check.close()
