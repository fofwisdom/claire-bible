"""유저 단위 기능: 텔레그램 봇·서포트 번들·데이터 번들·백업 (api.accounts_routes.features).

- 계정 소유자는 자기 기능만 구성·제어한다. 다른 계정의 번들·백업은 404다.
- 봇 토큰은 쓰기 전용이다. 응답·DB 평문 어디에도 없다. 텔레그램 시험 호출은 monkeypatch한다(외부 호출 없음).
- 복원은 운영자 전용이며 단계 인증을 요구한다.

모든 상태는 ``tmp_path``에만 쓴다.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import sqlite3
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.kb_paths import kb_number
from compression import zstd
from starlette.testclient import TestClient

from claire.ops import account_backup
from claire.telegram import api as telegram_api
from claire.core import secret_scrub
from claire.api import server
from claire.ontology.base import Document, Entity, Relation
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store import telegram_bots
from claire.store.secrets import reset_secret_service
from claire.store.knowledge_base import get_kb_manager

PUBLIC_URL = "http://127.0.0.1:8765"
ORIGIN = PUBLIC_URL
OWNER_TOKEN = "owner-" + "o" * 32
ADMIN_PASSWORD = "Correct-Horse-Battery-123!"
TEST_MASTER_KEY_HEX = "22" * 32
BOT_TOKEN_A = "7100000001:" + "A" * 35
BOT_TOKEN_B = "7100000002:" + "B" * 35
SERVER_BOT_TOKEN = "7100000009:" + "I" * 35


@dataclass
class _Settings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = PUBLIC_URL
    inject_token: str = OWNER_TOKEN
    readonly_token: str = "readonly-" + "r" * 32
    cors_allowed_origins: str = ""
    fqdn: str = "notes.kimhome.net"
    multi_theme: bool = True
    telegram_bot_token: str = SERVER_BOT_TOKEN
    telemetry_retention_days: int = 30
    log_dir: Path | None = None


class _Client:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.responses: list[Any] = []

    def request(self, method: str, path: str, *, session: str | None = None, **kwargs: Any):
        headers = dict(kwargs.pop("headers", {}) or {})
        if session is not None:
            headers["Cookie"] = f"claire_session={session}"
        if method not in {"GET", "HEAD"}:
            headers["Origin"] = ORIGIN
        self.client.cookies.clear()
        response = self.client.request(method, path, headers=headers, follow_redirects=False, **kwargs)
        self.client.cookies.clear()
        self.responses.append(response)
        return response

    def assert_never_leaked(self, *values: str) -> None:
        for response in self.responses:
            blob = response.content.decode("utf-8", errors="replace") + repr(list(response.headers.items()))
            for value in values:
                assert value not in blob

def _without_kb_selector(html: str) -> str:
    """The page without the knowledge base selector of the app bar. The selector lists every shared knowledge base, because all shared knowledge bases are public (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md CT5)."""
    return re.sub(r'<select id="kb-select".*?</select>', "", html, flags=re.S)



@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch):
    for key in list(os.environ):
        if key.startswith("CLAIRE_") or key.startswith("TELEGRAM_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", TEST_MASTER_KEY_HEX)
    reset_secret_service()
    secret_scrub._reset_for_tests()
    yield
    reset_secret_service()
    secret_scrub._reset_for_tests()


@pytest.fixture
def fake_telegram(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``verify_bot_token`` 대역. 토큰 앞 숫자를 봇 ID로 돌려준다. ``Z``가 든 토큰은 거부한다."""
    calls: list[str] = []

    def _fake(token: str, **_kw: Any) -> telegram_api.BotIdentity:
        calls.append(token)
        if "Z" in token:
            raise telegram_api.TelegramVerifyRejected("rejected")
        return telegram_api.BotIdentity(bot_id=int(token.split(":", 1)[0]), username=f"bot{token[-3:].lower()}")

    monkeypatch.setattr(telegram_api, "verify_bot_token", _fake)
    return calls


def _session(settings: _Settings, account_id: int, *, authenticated_ago: float = 0.0, scope: str = "owner") -> str:
    conn = dbm.connect_existing(settings.db_file)
    try:
        return accounts_store.create_account_session(conn, account_id=account_id, scope=scope, now=time.time() - authenticated_ago)
    finally:
        conn.close()


def _add_member(settings: _Settings, username: str, public_id: int) -> int:
    conn = dbm.connect_existing(settings.db_file)
    try:
        cur = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, created_at, updated_at) VALUES (?, ?, 'member', 'active', 0, 0)",
            (public_id, username),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _seed_theme(settings: _Settings, account_id: int, label: str, *, prefix: str) -> int:
    theme = get_kb_manager(settings).define_kb(label, account_id=account_id, is_personal=True)
    conn = dbm.connect_existing(settings.db_file)
    try:
        dbm.insert_document(conn, Document(id=f"{prefix}-d1", url=f"https://x/{prefix}/1", raw_text=f"body {prefix}", source_type="web", content_hash=f"h-{prefix}"), kb_id=theme.id)
        dbm.upsert_entity(conn, Entity(id=f"{prefix}-e1", type="Tool", name=f"Tool {prefix}", sources=[f"{prefix}-d1"]), kb_id=theme.id)
        conn.execute(
            "INSERT INTO raw_inbox (kb_id, received_at, source, kind, payload, status, error, attempts, last_attempt) VALUES (?, ?, 'test', 'url', ?, 'failed', 'boom', 3, ?)",
            (theme.id, time.time(), f"https://x/{prefix}/fail", time.time()),
        )
        conn.commit()
    finally:
        conn.close()
    return theme.id


@pytest.fixture
def env(tmp_path: Path):
    settings = _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
    finally:
        conn.close()
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(tmp_path))
    try:
        auth_db.set_password(auth, 1, ADMIN_PASSWORD, username="admin_kim")
    finally:
        auth.close()
    member_a = _add_member(settings, "member_alpha", 223456789012)
    member_b = _add_member(settings, "member_bravo", 323456789012)
    theme_a = _seed_theme(settings, member_a, "Alpha notes", prefix="alpha")
    theme_b = _seed_theme(settings, member_b, "Bravo notes", prefix="bravo")
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield SimpleNamespace(
            client=_Client(tc), settings=settings, a=member_a, b=member_b, theme_a=theme_a, theme_b=theme_b,
            sa=_session(settings, member_a), sb=_session(settings, member_b), admin=_session(settings, 1),
        )


# --- 텔레그램 봇 저장소 (I/O) ---------------------------------------------------------------


def test_bot_store_encrypts_token_and_enforces_unique_bot(tmp_path: Path):
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(tmp_path))
    try:
        meta = telegram_bots.put_bot(auth, account_id=5, token=BOT_TOKEN_A, bot_username="alpha_bot", allowed_user_ids=[11, 12])
        assert meta.bot_id == 7100000001 and meta.status == "pending" and meta.allowed_user_ids == (11, 12)
        raw = b"".join(bytes(v) if isinstance(v, (bytes, memoryview)) else str(v).encode() for v in auth.execute("SELECT * FROM account_telegram_bots").fetchone())
        assert BOT_TOKEN_A.encode() not in raw
        with pytest.raises(telegram_bots.TelegramBotConflict):
            telegram_bots.put_bot(auth, account_id=6, token=BOT_TOKEN_A, bot_username="x", allowed_user_ids=[1])
        with pytest.raises(telegram_bots.TelegramBotConflict):
            telegram_bots.put_bot(auth, account_id=6, token=BOT_TOKEN_B, bot_username="x", allowed_user_ids=[1], reserved_bot_ids=[7100000002])
        profiles, errors = telegram_bots.load_enabled_bots(auth)
        assert errors == {} and [p.token for p in profiles] == [BOT_TOKEN_A]
        assert BOT_TOKEN_A not in repr(profiles[0])
        telegram_bots.update_settings(auth, account_id=5, enabled=False)
        assert telegram_bots.load_enabled_bots(auth)[0] == []
        assert telegram_bots.get_meta(auth, account_id=5).status == "disabled"
        # AAD: 암호문을 다른 계정 행으로 옮기면 복호화하지 못한다.
        auth.execute("UPDATE account_telegram_bots SET enabled=1, account_id=9 WHERE account_id=5")
        auth.commit()
        profiles, errors = telegram_bots.load_enabled_bots(auth)
        assert profiles == [] and 9 in errors
    finally:
        auth.close()


def test_allowed_user_ids_parser():
    assert telegram_bots.parse_allowed_user_ids("12, 34 34") == (12, 34)
    assert telegram_bots.parse_allowed_user_ids([5]) == (5,)
    for bad in ("", [], "abc", [0], [True], list(range(1, 22))):
        assert telegram_bots.parse_allowed_user_ids(bad) is None
    assert telegram_bots.parse_bot_token("123:short") is None
    assert telegram_bots.parse_bot_token(f"  {BOT_TOKEN_A} ") == (7100000001, BOT_TOKEN_A)


# --- 텔레그램 API ------------------------------------------------------------------------------


def test_telegram_register_update_delete_and_isolation(env, fake_telegram):
    c = env.client
    # 단계 인증이 지난 세션은 등록하지 못한다.
    stale = _session(env.settings, env.a, authenticated_ago=3600)
    r = c.request("PUT", "/api/me/telegram", session=stale, json={"bot_token": BOT_TOKEN_A, "allowed_user_ids": "11"})
    assert r.status_code == 401 and r.json()["error"] == "reauth_required"
    # 허용 사용자가 없으면 거부한다.
    r = c.request("PUT", "/api/me/telegram", session=env.sa, json={"bot_token": BOT_TOKEN_A, "allowed_user_ids": ""})
    assert r.status_code == 400 and r.json()["error"] == "invalid_allowed_user_ids"
    # 서버 봇과 같은 봇은 거부한다(텔레그램 호출 전).
    r = c.request("PUT", "/api/me/telegram", session=env.sa, json={"bot_token": SERVER_BOT_TOKEN, "allowed_user_ids": "11"})
    assert r.status_code == 409 and r.json()["error"] == "bot_in_use"
    # 텔레그램이 거부한 토큰은 저장하지 않는다.
    r = c.request("PUT", "/api/me/telegram", session=env.sa, json={"bot_token": "7100000003:" + "Z" * 35, "allowed_user_ids": "11"})
    assert r.status_code == 422
    r = c.request("PUT", "/api/me/telegram", session=env.sa, json={"bot_token": BOT_TOKEN_A, "allowed_user_ids": "11, 12"})
    assert r.status_code == 200, r.text
    bot = r.json()["bot"]
    assert bot["bot_username"] == "botaaa" and bot["allowed_user_ids"] == [11, 12] and bot["status"] == "pending"
    # 다른 계정은 같은 봇을 등록할 수 없고, 내 봇 정보를 보지 못한다.
    r = c.request("PUT", "/api/me/telegram", session=env.sb, json={"bot_token": BOT_TOKEN_A, "allowed_user_ids": "13"})
    assert r.status_code == 409
    assert c.request("GET", "/api/me/telegram", session=env.sb).json() == {"bot": None}
    # 끄기는 단계 인증 없이, 허용 사용자 변경은 단계 인증을 요구한다.
    r = c.request("PATCH", "/api/me/telegram", session=stale, json={"enabled": False})
    assert r.status_code == 200 and r.json()["bot"]["enabled"] is False and r.json()["bot"]["status"] == "disabled"
    r = c.request("PATCH", "/api/me/telegram", session=stale, json={"allowed_user_ids": [99]})
    assert r.status_code == 401
    r = c.request("PATCH", "/api/me/telegram", session=env.sa, json={"allowed_user_ids": [99]})
    assert r.status_code == 200 and r.json()["bot"]["allowed_user_ids"] == [99]
    # 설정 화면은 상태를 보여 주고 토큰을 싣지 않는다.
    page = c.request("GET", "/account/telegram", session=env.sa)
    assert page.status_code == 200 and "data-telegram-meta" in page.text and "console_features.js" in page.text
    assert "/admin/" not in page.text
    r = c.request("DELETE", "/api/me/telegram", session=env.sa)
    assert r.status_code == 200 and r.json()["deleted"] == 1
    assert c.request("GET", "/api/me/telegram", session=env.sa).json() == {"bot": None}
    # 익명은 404.
    assert c.request("GET", "/api/me/telegram").status_code == 404
    c.assert_never_leaked(BOT_TOKEN_A, BOT_TOKEN_A.split(":", 1)[1])


# --- 서포트 번들 ---------------------------------------------------------------------------------


def _read_tar_zst(data: bytes) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with zstd.ZstdFile(io.BytesIO(data), "rb") as reader, tarfile.open(fileobj=reader, mode="r|") as tar:
        for member in tar:
            f = tar.extractfile(member)
            if f is not None:
                out[member.name] = f.read()
    return out


def _bundle_files(c: Any, link: str) -> dict[str, bytes]:
    """Open the link of a bundle (the token address, no login) and read its members."""
    r = c.request("GET", "/support/bundle/" + link.split("/support/bundle/", 1)[1])
    assert r.status_code == 200 and r.headers["cache-control"].startswith("no-store")
    return _read_tar_zst(r.content)


def test_account_support_bundle_is_scoped_to_caller(env):
    c = env.client
    # The scope is required: there is no default.
    r = c.request("POST", "/api/support/bundles", session=env.sa, json={"days": 1, "target": "alpha-d1"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_scope"
    r = c.request("POST", "/api/support/bundles", session=env.sa, json={"scope": "account", "days": 1, "target": "alpha-d1"})
    assert r.status_code == 200, r.text
    bundle = r.json()["bundle"]
    assert bundle["target_kind"] == "document" and bundle["scope"] == "account" and "/support/bundle/sb3_" in bundle["link"]
    listing = c.request("GET", "/api/support/bundles", session=env.sa).json()
    assert listing["scopes"] == ["account"]
    assert listing["max_days"] == 30
    listed = listing["bundles"]
    assert [b["bundle_id"] for b in listed] == [bundle["bundle_id"]]
    # The owner gets the link in the list, thus the copy link of the row does not go away. The list has no token field and no download address.
    assert listed[0]["link"] == bundle["link"] and listed[0]["target_link"] == bundle["target_link"]
    assert "token" not in listed[0] and "download_url" not in listed[0]
    # 다른 계정은 목록에서 보지 못한다. The old account APIs are closed.
    assert c.request("GET", "/api/support/bundles", session=env.sb).json()["bundles"] == []
    assert c.request("GET", "/api/me/support-bundles", session=env.sa).status_code == 404
    files = _bundle_files(c, bundle["link"])
    blob = b"".join(files.values()).decode("utf-8")
    manifest = json.loads(next(v for k, v in files.items() if k.endswith("manifest.json")))
    assert manifest["scope"] == "account" and manifest["target"]["kind"] == "document"
    assert any(k.endswith("tracked_document/extraction_trail.json") for k in files)
    assert "https://x/alpha/fail" in blob  # 내 실패 항목
    assert "bravo" not in blob  # 다른 계정 정보 없음
    assert "body alpha" not in blob  # 문서 본문 없음
    assert not any("diagnostics/storage" in k or "/logs/" in k for k in files)
    # A link to a document of another account is refused, not tracked.
    r = c.request("POST", "/api/support/bundles", session=env.sa, json={"scope": "account", "days": 1, "target": "bravo-d1"})
    assert r.status_code == 404 and r.json()["error"] == "target_not_found"
    # A member cannot make a server bundle.
    assert c.request("POST", "/api/support/bundles", session=env.sa, json={"scope": "server", "days": 1}).status_code == 404
    assert c.request("DELETE", f"/api/support/bundles/{bundle['bundle_id']}", session=env.sb).status_code == 404
    assert c.request("DELETE", f"/api/support/bundles/{bundle['bundle_id']}", session=env.sa).status_code == 200
    assert c.request("GET", "/api/support/bundles", session=env.sa).json()["bundles"] == []


def test_support_bundle_of_a_document_link_has_the_extraction_trail(env):
    """The bundle of a Silvercord document link has the stored extractions with their models, the MCP calls of the document, and the findings that name a missing model."""
    from claire.store import permalinks
    from claire.store.telemetry import record_mcp_telemetry

    conn = dbm.connect_existing(env.settings.db_file)
    try:
        dbm.log_extraction(conn, document_id="alpha-d1", provider="agent_client", model="", prompt_version="v1", raw_response=json.dumps({"extraction_origin": "agent_client", "client_id": "oauth:claire_mcp_x", "oauth_client_id": "claire_mcp_x", "model": None}), kb_id=env.theme_a)
        token = permalinks.ensure_document(conn, "alpha-d1", env.theme_a)
        conn.execute("INSERT INTO federation_objects (public_id, account_id, kb_id, document_id, published_by_account_id, published_at, updated_at) VALUES (316412345678901234, ?, ?, 'alpha-d1', ?, ?, ?)", (env.a, env.theme_a, env.a, time.time(), time.time()))
        conn.commit()
    finally:
        conn.close()
    # The delivery journal of the sidecar (contract 1.26): the Update of the published object, and the Create of another object.
    journal = [
        {"at": time.time() - 10, "host": "remote.example", "inbox": "shared", "kind": "account", "type": "Update", "activity_id": f"{PUBLIC_URL}/ap/objects/316412345678901234#updates/1800000000000", "actor": f"{PUBLIC_URL}/ap/actors/1", "object_id": f"{PUBLIC_URL}/ap/objects/316412345678901234", "signature": "rfc9421", "status": 202, "error": None, "knock": 1, "attempt": 1},
        {"at": time.time() - 20, "host": "remote.example", "inbox": "shared", "kind": "account", "type": "Create", "activity_id": f"{PUBLIC_URL}/ap/objects/416412345678901234#create", "actor": f"{PUBLIC_URL}/ap/actors/1", "object_id": f"{PUBLIC_URL}/ap/objects/416412345678901234", "signature": "rfc9421", "status": 202, "error": None, "knock": 1, "attempt": 1},
    ]
    (Path(env.settings.data_dir) / "run").mkdir(parents=True, exist_ok=True)
    (Path(env.settings.data_dir) / "run" / "federation_heartbeat.json").write_text(json.dumps({"received_at": time.time(), "diagnostics": {"window_seconds": 86400, "deliveries": journal, "inbound_rejections": [], "inbound_rejected_by": [], "inbound_decisions": []}}), encoding="utf-8")
    record_mcp_telemetry(env.settings.data_dir, client_id="oauth:claire_mcp_x", tool_name="extract_submit", kb_id=env.theme_a, document_id="alpha-d1", detail={"dry_run": True, "model_field": "absent", "ok": True, "warnings": ["model_missing"]})
    record_mcp_telemetry(env.settings.data_dir, client_id="oauth:claire_mcp_x", tool_name="extract_submit", kb_id=env.theme_a, document_id="alpha-d1", detail={"dry_run": False, "model_field": "absent", "ok": True, "committed": True, "recorded_model": None})
    record_mcp_telemetry(env.settings.data_dir, client_id="oauth:claire_mcp_x", tool_name="extract_submit", kb_id=env.theme_b, document_id="bravo-d1", detail={"dry_run": False})
    link = f"{PUBLIC_URL}/silvercord/{token}"
    r = env.client.request("POST", "/api/support/bundles", session=env.sa, json={"scope": "account", "days": 1, "target": link})
    assert r.status_code == 200, r.text
    assert r.json()["bundle"]["target_link"] == link
    files = _bundle_files(env.client, r.json()["bundle"]["link"])
    trail = json.loads(next(v for k, v in files.items() if k.endswith("tracked_document/extraction_trail.json")))
    assert trail["extractions"][0]["provider"] == "agent_client" and trail["extractions"][0]["model_recorded"] is False
    assert trail["item_view"]["model_badge"] is None
    assert [c["detail"]["dry_run"] for c in trail["mcp_calls"]] == [True, False]
    assert {f["code"] for f in trail["findings"]} >= {"EXTRACTION_MODEL_MISSING", "SUBMIT_WITHOUT_MODEL", "MODEL_WARNING_NOT_ADDRESSED"}
    assert [(d["type"], d["host"], d["status"]) for d in trail["federation"]["deliveries"]] == [("Update", "remote.example", 202)]


def test_support_bundle_of_a_note_link_has_the_delivery_trail(env):
    from claire.store import permalinks
    from claire.store.client_db import client_db_path

    client = dbm.connect_existing(client_db_path(env.settings.db_file))
    try:
        client.execute("INSERT INTO federation_notes (public_id, account_id, content_text, content_html, published_at, updated_at) VALUES (900001, ?, 'secret note text', '<p>secret note text</p>', ?, ?)", (env.a, time.time(), time.time()))
        client.execute("INSERT INTO federation_client_outbox (account_id, kind, ref_id, status, error_code, created_at) VALUES (?, 'note', 900001, 'rejected', 'actor_gone', ?)", (env.a, time.time()))
        client.commit()
    finally:
        client.close()
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        token = permalinks.ensure_note(conn, 900001, env.a)
        conn.commit()
    finally:
        conn.close()
    link = f"{PUBLIC_URL}/silvercord/{token}"
    # The note of another account is refused.
    assert env.client.request("POST", "/api/support/bundles", session=env.sb, json={"scope": "account", "target": link}).status_code == 404
    r = env.client.request("POST", "/api/support/bundles", session=env.sa, json={"scope": "account", "days": 1, "target": link})
    assert r.status_code == 200, r.text
    assert r.json()["bundle"]["target_kind"] == "note"
    files = _bundle_files(env.client, r.json()["bundle"]["link"])
    trail = json.loads(next(v for k, v in files.items() if k.endswith("tracked_note/note_trail.json")))
    assert trail["note"]["text_chars"] == len("secret note text") and trail["client_tasks"][0]["error_code"] == "actor_gone"
    assert "CLIENT_TASK_REJECTED" in {f["code"] for f in trail["findings"]}
    assert b"secret note text" not in b"".join(files.values())


def test_administrator_makes_and_lists_server_bundles_on_the_same_page(env):
    c = env.client
    listing = c.request("GET", "/api/support/bundles", session=env.admin).json()
    assert listing["scopes"] == ["server", "account"]
    assert listing["max_days"] == 30
    r = c.request("POST", "/api/support/bundles", session=env.admin, json={"scope": "server", "days": 30})
    assert r.status_code == 200, r.text
    server_bundle = r.json()["bundle"]
    assert server_bundle["scope"] == "server" and server_bundle["days_covered"] == 30
    r_bad_days = c.request("POST", "/api/support/bundles", session=env.admin, json={"scope": "server", "days": 31})
    assert r_bad_days.status_code == 400 and r_bad_days.json()["error"] == "invalid_days"
    listed = c.request("GET", "/api/support/bundles", session=env.admin).json()["bundles"]
    assert [(b["bundle_id"], b["scope"]) for b in listed] == [(server_bundle["bundle_id"], "server")]
    # A member does not see the server bundle and cannot delete it.
    assert c.request("GET", "/api/support/bundles", session=env.sa).json()["bundles"] == []
    assert c.request("DELETE", f"/api/support/bundles/{server_bundle['bundle_id']}", session=env.sa).status_code == 404
    files = _bundle_files(c, server_bundle["link"])
    assert any(k.endswith("diagnostics/system.json") for k in files)
    assert c.request("DELETE", f"/api/support/bundles/{server_bundle['bundle_id']}", session=env.admin).status_code == 200
    assert c.request("GET", "/api/support/bundles", session=env.admin).json()["bundles"] == []
    # The page: every owner has the link field and period dropdown; only the administrator has the scope choice (with server first and selected by default).
    member_page = c.request("GET", "/support/bundles", session=env.sa)
    admin_page = c.request("GET", "/support/bundles", session=env.admin)
    assert member_page.status_code == admin_page.status_code == 200
    assert 'name="target"' in member_page.text and 'value="server"' not in member_page.text and "/admin/" not in member_page.text
    assert '<input type="hidden" name="scope" value="account"/>' in member_page.text
    assert '<select name="days" class="pref-select" required>' in member_page.text
    assert 'type="number" name="days"' not in member_page.text
    assert '<select name="days" class="pref-select" required>' in admin_page.text
    assert 'type="number" name="days"' not in admin_page.text
    for preset in ("1", "3", "7", "14", "30"):
        assert f'value="{preset}"' in admin_page.text
    assert '<option value="1" selected>' in admin_page.text
    assert '<option value="server" selected>' in admin_page.text and "console_admin.js" not in admin_page.text
    assert admin_page.text.index('<option value="server" selected>') < admin_page.text.index('<option value="account">')
    assert c.request("GET", "/account/bundles", session=env.sa).status_code == 404


def test_document_trail_provenance_and_incomplete_source_read(env):
    from claire.store import permalinks
    from claire.store.telemetry import record_mcp_telemetry

    conn = dbm.connect_existing(env.settings.db_file)
    try:
        meta = {
            "file_name": "secret-upload-name.html",
            "file_format": "html",
            "byte_length": 4096,
            "orig_chars": 2500,
            "raw_truncated": False,
            "extra_sources": [{"url": "https://private.example/a"}],
            "composite_ingest": True,
            "composite_kind": "attachment_with_link",
        }
        conn.execute(
            "UPDATE documents SET source_type='file', url=NULL, meta=? WHERE id='alpha-d1' AND kb_id=?",
            (json.dumps(meta), env.theme_a),
        )
        token = permalinks.ensure_document(conn, "alpha-d1", env.theme_a)
        conn.commit()
    finally:
        conn.close()

    record_mcp_telemetry(env.settings.data_dir, client_id="oauth:claire_mcp_x", tool_name="extract_read", kb_id=env.theme_a, document_id="alpha-d1", detail={"offset": 0, "returned_chars": 1000, "total_chars": 2500, "has_more": True})
    record_mcp_telemetry(env.settings.data_dir, client_id="oauth:claire_mcp_x", tool_name="extract_submit", kb_id=env.theme_a, document_id="alpha-d1", detail={"dry_run": False, "committed": True, "model_field": "set", "submitted_model": "gpt-6"})

    link = f"{PUBLIC_URL}/silvercord/{token}"
    r = env.client.request("POST", "/api/support/bundles", session=env.sa, json={"scope": "account", "days": 1, "target": link})
    assert r.status_code == 200, r.text
    files = _bundle_files(env.client, r.json()["bundle"]["link"])
    raw_trail = next(v for k, v in files.items() if k.endswith("tracked_document/extraction_trail.json"))
    assert b"secret-upload-name" not in raw_trail
    assert b"https://private.example" not in raw_trail
    trail = json.loads(raw_trail)
    doc = trail["document"]
    assert doc["source_type"] == "file"
    assert doc["has_url"] is False
    assert doc["file_format"] == "html"
    assert doc["file_ext"] == ".html"
    assert doc["byte_length"] == 4096
    assert doc["orig_chars"] == 2500
    assert doc["extra_sources_count"] == 1
    assert doc["composite_ingest"] is True
    assert doc["composite_kind"] == "attachment_with_link"
    assert doc["merge"] is None
    assert "INCOMPLETE_SOURCE_READ" in {f["code"] for f in trail["findings"]}


def test_support_bundle_document_trail_emits_stuck_extraction_findings(env):
    from claire.ops.support_bundle_target import document_trail
    from claire.store import permalinks
    from claire.store.telemetry import record_mcp_telemetry

    now = time.time()
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        conn.execute(
            "UPDATE documents SET extraction_status='pending', claimed_by_client_id='oauth:client_one', lease_expires_at=? WHERE id='alpha-d1' AND kb_id=?",
            (now - 120.0, env.theme_a),
        )
        token = permalinks.ensure_document(conn, "alpha-d1", env.theme_a)
        conn.commit()
    finally:
        conn.close()

    record_mcp_telemetry(env.settings.data_dir, client_id="oauth:codex_stage", tool_name="extract_stage", kb_id=env.theme_a, document_id="alpha-d1", detail={"mode": "file"})
    record_mcp_telemetry(env.settings.data_dir, client_id="oauth:client_one", tool_name="extract_claim", kb_id=env.theme_a, document_id="alpha-d1", detail={"renew": False, "force": False, "ok": True})
    record_mcp_telemetry(
        env.settings.data_dir,
        client_id="oauth:client_one",
        tool_name="extract_submit",
        kb_id=env.theme_a,
        document_id="alpha-d1",
        status="ERROR",
        error_message="validation_failed",
        detail={"dry_run": True, "ok": False, "error": "validation_failed", "errors": ["schema_validation_error"], "errors_total": 1, "error_summary": [{"code": "schema_validation_error", "field": "entities.*.worldview", "count": 1, "reason": "missing"}]},
    )
    record_mcp_telemetry(
        env.settings.data_dir,
        client_id="oauth:client_one",
        tool_name="extract_claim",
        kb_id=env.theme_a,
        document_id="alpha-d1",
        status="ERROR",
        error_message="claim_conflict",
        detail={"renew": False, "force": False, "ok": False, "error": "claim_conflict", "claimed_by_client_id": "oauth:client_one", "lease_remaining_seconds": 570.0},
    )

    conn_ro = dbm.connect_existing(env.settings.db_file, readonly=True)
    try:
        trail = document_trail(env.settings, conn_ro, kb_id=env.theme_a, document_id="alpha-d1", now=now)
    finally:
        conn_ro.close()
    codes = {f["code"] for f in trail["findings"]}
    assert {"PENDING_WITH_EXPIRED_CLAIM", "CLAIM_CONFLICT_OBSERVED", "SCHEMA_VALIDATION_FAILED", "MULTI_CLIENT_EXTRACTION_TRAIL"} <= codes
    assert "PENDING_WITHOUT_CLAIM" not in codes
    assert token


# --- 데이터 번들 -----------------------------------------------------------------------------------


def test_data_bundle_lifecycle_and_isolation(env):
    c = env.client
    listing = c.request("GET", "/api/me/data-bundles", session=env.sa).json()
    assert [t["kb_id"] for t in listing["themes"]] == [env.theme_a]
    # ``kb`` is required (CT23); a knowledge base of another account is 404.
    r = c.request("POST", "/api/me/data-bundles", session=env.sa, json={})
    assert r.status_code == 400 and r.json()["error"] == "kb_required"
    r = c.request("POST", "/api/me/data-bundles", session=env.sa, json={"kb": kb_number(env.settings, env.theme_b)})
    assert r.status_code == 404
    r = c.request("POST", "/api/me/data-bundles", session=env.sa, json={"kb": kb_number(env.settings, env.theme_a)})
    assert r.status_code == 200, r.text
    created = r.json()["bundle"]
    assert created["entities_count"] == 1 and created["documents_count"] == 1
    listed = c.request("GET", "/api/me/data-bundles", session=env.sa).json()["bundles"]
    assert [b["bundle_id"] for b in listed] == [created["bundle_id"]]
    assert listed[0]["download_url"] == created["download_url"] and "token" not in listed[0]
    assert c.request("GET", "/api/me/data-bundles", session=env.sb).json()["bundles"] == []
    # The page gives the link only: the download route of the account is closed, and the link opens without a login.
    assert c.request("GET", f"/api/me/data-bundles/download?bundle_id={created['bundle_id']}", session=env.sa).status_code == 404
    link_path = "/support/graph-bundle/" + created["download_url"].split("/support/graph-bundle/", 1)[1]
    dl = c.request("GET", link_path)
    assert dl.status_code == 200 and any(k.endswith("graph_export.db") for k in _read_tar_zst(dl.content))
    assert c.request("DELETE", f"/api/me/data-bundles?bundle_id={created['bundle_id']}", session=env.sa).status_code == 200
    assert c.request("GET", "/api/me/data-bundles", session=env.sa).json()["bundles"] == []


def test_data_bundles_support_fictional_shared_kb_for_moderator_and_all_kbs_for_admin(env):
    c = env.client
    # 1. Create a fictional shared KB (moderated by member A) and a real shared KB (moderated by member B).
    fic_res = c.request("POST", "/kb", session=env.sa, json={"label": "Reverse: 1999", "knowledge_type": "fictional"})
    assert fic_res.status_code == 201, fic_res.text
    fic_kb = fic_res.json()["knowledge_base"]

    real_res = c.request("POST", "/kb", session=env.sb, json={"label": "Real Archive", "knowledge_type": "real"})
    assert real_res.status_code == 201, real_res.text
    real_kb = real_res.json()["knowledge_base"]

    conn = dbm.connect_existing(env.settings.db_file)
    try:
        dbm.insert_document(
            conn,
            Document(id="fic-doc-1", url="https://example.org/fic/1", title="Storm Lore", raw_text="Vertin story", source_type="web", content_hash="h-fic-1"),
            kb_id=fic_kb["id"],
        )
        dbm.upsert_entity(conn, Entity(id="fic-ent-1", type="Person", name="Vertin", sources=["fic-doc-1"]), kb_id=fic_kb["id"])
        dbm.upsert_entity(conn, Entity(id="fic-ent-2", type="Concept", name="Storm", sources=["fic-doc-1"]), kb_id=fic_kb["id"])
        dbm.upsert_relation(conn, Relation(id="fic-rel-1", type="related_to", source_id="fic-ent-1", target_id="fic-ent-2", sources=["fic-doc-1"]), kb_id=fic_kb["id"])
        kb_collab.add_contribution(
            conn,
            kb_id=fic_kb["id"],
            document_id="fic-doc-1",
            origin="direct",
            state="visible",
            contributor_account_id=env.a,
            source_kb_id=env.theme_a,
            source_document_id="alpha-d1",
            root_kb_id=env.theme_a,
            root_document_id="alpha-d1",
            approved_by_account_id=env.a,
        )
        # Simulate a stale per-theme db_path on the shared KB row.
        conn.execute("UPDATE knowledge_bases SET db_path=? WHERE id=?", ("/app/data/themes/2/claire.db", fic_kb["id"]))
        conn.commit()
    finally:
        conn.close()

    # 2. Non-moderator member B: sees own personal KB and own moderated shared KB only, not the fictional KB or A's personal KB.
    page_b = c.request("GET", "/support/bundles", session=env.sb)
    assert page_b.status_code == 200
    assert "<optgroup" in page_b.text
    # Each personal knowledge base has the name "Default knowledge base" (interface text, 2026-12-04): the page shows which one by its number.
    assert kb_number(env.settings, env.theme_b) in page_b.text and "Real Archive" in page_b.text
    bundles_b = _without_kb_selector(page_b.text)
    assert "Reverse: 1999" not in bundles_b and kb_number(env.settings, env.theme_a) not in bundles_b and "/admin/" not in bundles_b

    denied_shared = c.request("POST", "/api/me/data-bundles", session=env.sb, json={"kb": fic_kb["number"]})
    assert denied_shared.status_code == 403 and denied_shared.json()["error"] == "kb_capability_required"
    denied_personal = c.request("POST", "/api/me/data-bundles", session=env.sb, json={"kb": kb_number(env.settings, env.theme_a)})
    assert denied_personal.status_code == 404 and denied_personal.json()["error"] == "theme_not_found"

    # 3. Moderator A: sees fictional shared KB on /support/bundles and can create/list/download/delete its data bundle.
    page_a = c.request("GET", "/support/bundles", session=env.sa)
    assert page_a.status_code == 200
    assert "<optgroup" in page_a.text and "Reverse: 1999" in page_a.text and ("Fiction" in page_a.text or "허구" in page_a.text)
    bundles_a = _without_kb_selector(page_a.text)
    assert "Real Archive" not in bundles_a and kb_number(env.settings, env.theme_b) not in bundles_a

    made_fic = c.request("POST", "/api/me/data-bundles", session=env.sa, json={"kb": fic_kb["number"]})
    assert made_fic.status_code == 200, made_fic.text
    fic_bundle = made_fic.json()["bundle"]
    assert fic_bundle["shared"] is True and fic_bundle["contributions_count"] == 1
    assert fic_bundle["documents_count"] == 1 and fic_bundle["entities_count"] == 2 and fic_bundle["relations_count"] == 1
    link_path = "/support/graph-bundle/" + fic_bundle["download_url"].split("/support/graph-bundle/", 1)[1]
    dl = c.request("GET", link_path)
    assert dl.status_code == 200 and any(k.endswith("graph_export.db") for k in _read_tar_zst(dl.content))

    listed_a = c.request("GET", "/api/me/data-bundles", session=env.sa).json()
    assert [b["bundle_id"] for b in listed_a["bundles"]] == [fic_bundle["bundle_id"]]
    themes_by_id = {t["kb_id"]: t for t in listed_a["themes"]}
    assert themes_by_id[fic_kb["id"]]["label"] == "Reverse: 1999"
    assert "Reverse: 1999" in themes_by_id[fic_kb["id"]]["display_label"]
    assert c.request("GET", "/api/me/data-bundles", session=env.sb).json()["bundles"] == []
    assert c.request("DELETE", f"/api/me/data-bundles?bundle_id={fic_bundle['bundle_id']}", session=env.sb).status_code == 404
    assert c.request("DELETE", f"/api/me/data-bundles?bundle_id={fic_bundle['bundle_id']}", session=env.sa).status_code == 200

    # 4. Server administrator (lab director): can select and export ALL KBs and manage ALL active bundles.
    sa_personal_bundle = c.request("POST", "/api/me/data-bundles", session=env.sa, json={"kb": kb_number(env.settings, env.theme_a)}).json()["bundle"]

    admin_page = c.request("GET", "/support/bundles", session=env.admin)
    assert admin_page.status_code == 200 and "console_admin.js" not in admin_page.text
    for expected_text in ("Reverse: 1999", "Real Archive", "Default knowledge base (@member_alpha)", "Default knowledge base (@member_bravo)"):
        assert expected_text in admin_page.text

    admin_fic = c.request("POST", "/api/me/data-bundles", session=env.admin, json={"kb": fic_kb["number"]})
    assert admin_fic.status_code == 200, admin_fic.text
    admin_real = c.request("POST", "/api/me/data-bundles", session=env.admin, json={"kb": real_kb["number"]})
    assert admin_real.status_code == 200, admin_real.text
    admin_alpha = c.request("POST", "/api/me/data-bundles", session=env.admin, json={"kb": kb_number(env.settings, env.theme_a)})
    assert admin_alpha.status_code == 200, admin_alpha.text

    admin_listing = c.request("GET", "/api/me/data-bundles", session=env.admin).json()
    admin_bundle_ids = {b["bundle_id"] for b in admin_listing["bundles"]}
    assert admin_bundle_ids == {
        sa_personal_bundle["bundle_id"],
        admin_fic.json()["bundle"]["bundle_id"],
        admin_real.json()["bundle"]["bundle_id"],
        admin_alpha.json()["bundle"]["bundle_id"],
    }
    # Member A still sees only A's own bundle and cannot delete admin's bundle even for theme_a.
    assert [b["bundle_id"] for b in c.request("GET", "/api/me/data-bundles", session=env.sa).json()["bundles"]] == [sa_personal_bundle["bundle_id"]]
    assert c.request("DELETE", f"/api/me/data-bundles?bundle_id={admin_alpha.json()['bundle']['bundle_id']}", session=env.sa).status_code == 404
    # Admin can delete member A's bundle as well as admin's own bundles.
    assert c.request("DELETE", f"/api/me/data-bundles?bundle_id={sa_personal_bundle['bundle_id']}", session=env.admin).status_code == 200
    remaining_ids = {b["bundle_id"] for b in c.request("GET", "/api/me/data-bundles", session=env.admin).json()["bundles"]}
    assert sa_personal_bundle["bundle_id"] not in remaining_ids


# --- 백업 -------------------------------------------------------------------------------------------


def _doc_count(settings: _Settings, kb_id: int) -> int:
    conn = sqlite3.connect(settings.db_file)
    try:
        return conn.execute("SELECT COUNT(*) FROM documents WHERE kb_id=?", (kb_id,)).fetchone()[0]
    finally:
        conn.close()


def test_backup_policy_and_scheduled_run(env):
    s = env.settings
    policy = account_backup.save_policy(s, account_id=env.a, schedule="daily", keep=2, now=1000.0)
    assert policy.next_run_at() == 1000.0
    with pytest.raises(ValueError):
        account_backup.save_policy(s, account_id=env.a, schedule="hourly", keep=2)
    results = account_backup.run_due_backups(s, now_epoch=2000.0)
    assert [r["status"] for r in results] == ["ok"] and results[0]["account_id"] == env.a
    assert account_backup.run_due_backups(s, now_epoch=2000.0 + 3600) == []
    account_backup.run_due_backups(s, now_epoch=2000.0 + 86400)
    account_backup.run_due_backups(s, now_epoch=2000.0 + 2 * 86400)
    # 보존 개수(2)를 넘는 백업은 지운다.
    assert len(account_backup.list_account_backups(s, account_id=env.a)) == 2
    assert account_backup.list_account_backups(s, account_id=env.b) == []


def test_backup_restore_round_trip_requires_admin(env):
    c = env.client
    s = env.settings
    r = c.request("POST", "/api/me/backups", session=env.sa, json={})
    assert r.status_code == 200, r.text
    backup_id = r.json()["backup"]["backup_id"]
    assert c.request("POST", "/api/me/backups", session=env.sa, json={}).status_code == 409  # 1분 간격
    assert c.request("GET", f"/api/me/backups/download?backup_id={backup_id}", session=env.sb).status_code == 404
    dl = c.request("GET", f"/api/me/backups/download?backup_id={backup_id}", session=env.sa)
    files = _read_tar_zst(dl.content)
    assert set(files) == {"manifest.json", f"themes/{env.theme_a}.db"}

    # 백업 뒤 데이터가 사라졌다고 하자.
    conn = dbm.connect_existing(s.db_file)
    try:
        conn.execute("DELETE FROM documents WHERE kb_id=?", (env.theme_a,))
        conn.commit()
    finally:
        conn.close()
    assert _doc_count(s, env.theme_a) == 0

    payload = {"account": "223456789012", "backup_id": backup_id}
    # 멤버는 복원할 수 없다(존재를 숨긴다).
    assert c.request("POST", "/api/admin/account-backups/restore", session=env.sa, json=payload).status_code == 404
    assert c.request("GET", "/admin/backups", session=env.sa).status_code == 404
    # 운영자도 단계 인증이 필요하다.
    stale_admin = _session(s, 1, authenticated_ago=3600)
    assert c.request("POST", "/api/admin/account-backups/restore", session=stale_admin, json=payload).status_code == 401
    listing = c.request("GET", "/api/admin/account-backups", session=env.admin).json()["accounts"]
    assert [a["account"]["public_id"] for a in listing] == ["223456789012"]
    r = c.request("POST", "/api/admin/account-backups/restore", session=env.admin, json=payload)
    assert r.status_code == 200, r.text
    assert r.json()["restored_themes"][0]["counts"]["documents"] == 1
    assert _doc_count(s, env.theme_a) == 1
    assert _doc_count(s, env.theme_b) == 1  # 다른 계정은 그대로
    assert (Path(s.data_dir) / "checkpoints" / r.json()["checkpoint"]).is_file()
    page = c.request("GET", "/admin/backups", session=env.admin)
    assert page.status_code == 200 and "console_features.js" in page.text

    # 백업 삭제는 단계 인증을 요구한다.
    stale = _session(s, env.a, authenticated_ago=3600)
    assert c.request("DELETE", f"/api/me/backups?backup_id={backup_id}", session=stale).status_code == 401
    assert c.request("DELETE", f"/api/me/backups?backup_id={backup_id}", session=env.sa).status_code == 200
    assert c.request("GET", "/api/me/backups", session=env.sa).json()["backups"] == []


def test_restore_refuses_theme_now_owned_by_other_account(env):
    s = env.settings
    record = account_backup.create_account_backup(s, account_id=env.a)
    conn = dbm.connect_existing(s.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET account_id=?, is_personal=0 WHERE id=?", (env.b, env.theme_a))
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(account_backup.AccountBackupConflict):
        account_backup.restore_account_backup(s, account_id=env.a, backup_id=record["backup_id"], actor_account_id=1)
    assert _doc_count(s, env.theme_a) == 1  # 아무것도 바꾸지 않았다


def test_restore_deletes_the_issued_judgement_ids_of_a_document_made_after_the_backup(env):
    """The restore deletes the rows of each table with a ``kb_id`` column of the knowledge base (claire.db v83 ``client_judgement_requests`` has one), thus the issued judgement request ids of a document that the backup does not have go with the document, and the foreign key check of the restore passes."""
    s = env.settings
    record = account_backup.create_account_backup(s, account_id=env.a)
    conn = dbm.connect_existing(s.db_file)
    try:
        dbm.insert_document(conn, Document(id="doc-after-backup", url="https://example.com/after-backup", title="After backup", raw_text="Made after the backup.", source_type="web", content_hash="hash-after-backup"), kb_id=env.theme_a, extraction_status="pending")
        conn.commit()
        claimed = dbm.claim_staged_document(conn, "doc-after-backup", kb_id=env.theme_a, client_id="test-client", lease_seconds=60.0)
        assert claimed is not None
        assert dbm.record_client_judgement_requests(conn, "doc-after-backup", str(claimed["claim_token"]), [("m_a", "same_entity"), ("w_b", "watch")]) == 2
        conn.commit()
        assert [int(r[0]) for r in conn.execute("SELECT kb_id FROM client_judgement_requests WHERE document_id='doc-after-backup'").fetchall()] == [env.theme_a, env.theme_a]
    finally:
        conn.close()
    assert _doc_count(s, env.theme_a) == 2
    result = account_backup.restore_account_backup(s, account_id=env.a, backup_id=record["backup_id"], actor_account_id=1)
    assert result["restored_themes"][0]["counts"]["documents"] == 1
    assert _doc_count(s, env.theme_a) == 1
    conn = sqlite3.connect(s.db_file)
    try:
        assert conn.execute("SELECT COUNT(*) FROM client_judgement_requests").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_purge_removes_account_features(env, fake_telegram):
    c = env.client
    assert c.request("PUT", "/api/me/telegram", session=env.sa, json={"bot_token": BOT_TOKEN_A, "allowed_user_ids": "11"}).status_code == 200
    account_backup.create_account_backup(env.settings, account_id=env.a)
    from claire.api.accounts_routes.features import purge_account_features

    auth = auth_db.connect_auth_db(auth_db.auth_db_path(env.settings.data_dir))
    try:
        stats = purge_account_features(auth, env.a, data_dir=env.settings.data_dir)
        assert stats["telegram_bots"] == 1 and stats["backups"] == 1
        assert telegram_bots.get_meta(auth, account_id=env.a) is None
    finally:
        auth.close()


# --- 봇 러너 (모듈 사이 인터페이스) ---------------------------------------------------------------------


class _FakeUpdater:
    def __init__(self) -> None:
        self.running = False

    async def start_polling(self) -> None:
        self.running = True

    async def stop(self) -> None:
        self.running = False


class _FakeApp:
    def __init__(self, profile: Any, fail: bool) -> None:
        self.profile = profile
        self.fail = fail
        self.updater = _FakeUpdater()
        self.running = False
        self.post_init = None
        self.shutdown_called = False

    async def initialize(self) -> None:
        if self.fail:
            raise RuntimeError(f"cannot start {self.profile.token}")

    async def start(self) -> None:
        self.running = True

    async def stop(self) -> None:
        self.running = False

    async def shutdown(self) -> None:
        self.shutdown_called = True


def test_supervisor_follows_webui_configuration(env, fake_telegram):
    from claire.telegram.supervisor import BotSupervisor

    c = env.client
    apps: list[_FakeApp] = []
    fail_accounts: set[int] = set()

    def factory(_settings: Any, *, profile: Any) -> _FakeApp:
        app = _FakeApp(profile, profile.account_id in fail_accounts)
        apps.append(app)
        return app

    sup = BotSupervisor(env.settings, app_factory=factory)
    asyncio.run(sup.sync())
    assert set(sup.running) == {("server", 1)}

    assert c.request("PUT", "/api/me/telegram", session=env.sa, json={"bot_token": BOT_TOKEN_A, "allowed_user_ids": "11"}).status_code == 200
    fail_accounts.add(env.b)
    assert c.request("PUT", "/api/me/telegram", session=env.sb, json={"bot_token": BOT_TOKEN_B, "allowed_user_ids": "12"}).status_code == 200
    asyncio.run(sup.sync())
    assert set(sup.running) == {("server", 1), ("account", env.a)}
    assert c.request("GET", "/api/me/telegram", session=env.sa).json()["bot"]["status"] == "running"
    failed = c.request("GET", "/api/me/telegram", session=env.sb).json()["bot"]
    assert failed["status"] == "error" and BOT_TOKEN_B not in (failed["last_error"] or "")

    # 허용 사용자를 바꾸면 다시 시작하고, 끄면 멈춘다.
    first = sup.running[("account", env.a)].app
    assert c.request("PATCH", "/api/me/telegram", session=env.sa, json={"allowed_user_ids": [11, 13]}).status_code == 200
    asyncio.run(sup.sync())
    assert first.shutdown_called and sup.running[("account", env.a)].app is not first
    assert c.request("PATCH", "/api/me/telegram", session=env.sa, json={"enabled": False}).status_code == 200
    asyncio.run(sup.sync())
    assert set(sup.running) == {("server", 1)}
    # 정지된 계정의 봇은 돌리지 않는다.
    assert c.request("PATCH", "/api/me/telegram", session=env.sa, json={"enabled": True}).status_code == 200
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        conn.execute("UPDATE accounts SET status='suspended' WHERE id=?", (env.a,))
        conn.commit()
    finally:
        conn.close()
    asyncio.run(sup.sync())
    assert ("account", env.a) not in sup.running
    asyncio.run(sup.shutdown())
    assert sup.running == {}
