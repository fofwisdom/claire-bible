"""Phase RC5 tests: internal bot HMAC Unix socket, public X-Session removal, and per-account bot isolation."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.applications import Starlette
from starlette.testclient import TestClient

from claire.api import security
from claire.api.bot_internal import (
    BOT_INTERNAL_PREFIX,
    bot_service_key_path,
    bot_socket_path,
    create_internal_bot_app,
)
from claire.api.federation_internal import AUDIENCE_BOT_API, AUDIENCE_FEDERATION_API, SIGNATURE_HEADER, ensure_service_key, load_service_key, signed_headers
from claire.core.config import Settings
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store.knowledge_base import KnowledgeBaseManager, KnowledgeBaseNotFound
from claire.store.telegram_bots import TelegramBotProfile
from claire.telegram.bot import (
    AccountThemeScope,
    _create_graph_bundle_for_delivery,
    _create_support_bundle_for_delivery,
    build_app,
)
from tests.auth_helpers import ensure_test_account, issue_session_token


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _signed_headers(key: bytes, method: str, target: str, body: bytes, *, timestamp: int | None = None, audience: str = AUDIENCE_BOT_API) -> dict[str, str]:
    return {"Content-Type": "application/json", **signed_headers(key, method, target, body, audience=audience, now=None if timestamp is None else float(timestamp))}


def _seed_active_admin_and_members(settings: Settings) -> tuple[int, int, int, int]:
    """Initialize DB with active admin (1), moderator member (2), ordinary member (3), suspended member (4), and KBs."""
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        conn.execute(
            "UPDATE accounts SET status='active', username='admin_owner' WHERE id=?",
            (dbm.ADMIN_ACCOUNT_ID,),
        )
        conn.commit()
    finally:
        conn.close()

    mod_id = ensure_test_account(settings.db_file, account_id=2, username="mod_alice", role="member", status="active")
    mem_id = ensure_test_account(settings.db_file, account_id=3, username="mem_bob", role="member", status="active")
    susp_id = ensure_test_account(settings.db_file, account_id=4, username="susp_carol", role="member", status="suspended")

    km = KnowledgeBaseManager(settings)
    mod_kb = km.define_kb("Mod Personal KB", account_id=mod_id, is_personal=True)
    shared_kb = km.define_kb("Shared Ops KB", account_id=dbm.ADMIN_ACCOUNT_ID, is_personal=False, knowledge_type="real")

    conn = dbm.connect_existing(settings.db_file)
    try:
        kb_collab.add_membership(conn, kb_id=shared_kb.id, account_id=mod_id, role="moderator", state="active")
        kb_collab.add_membership(conn, kb_id=shared_kb.id, account_id=mem_id, role="member", state="active")
        conn.commit()
    finally:
        conn.close()
    return db_id_tuple(mod_kb.id, shared_kb.id, mod_id, mem_id, susp_id)


def db_id_tuple(mod_kb_id: int, shared_kb_id: int, mod_id: int, mem_id: int, susp_id: int) -> tuple[int, int, int, int]:
    return mod_kb_id, shared_kb_id, mod_id, susp_id


def test_bot_internal_enforces_hmac_signature_and_account_permissions(tmp_path: Path) -> None:
    settings = Settings(
        db_path=str(tmp_path / "claire.db"),
        environment="development",
        fqdn="127.0.0.1:8765",
    )
    mod_kb_id, shared_kb_id, mod_id, susp_id = _seed_active_admin_and_members(settings)
    ensure_service_key(bot_service_key_path(settings.data_dir))
    key = load_service_key(bot_service_key_path(settings.data_dir))
    app = create_internal_bot_app(settings)
    client = TestClient(app, base_url="http://claire.internal")
    sb_target = f"{BOT_INTERNAL_PREFIX}/support/bundle"
    gb_target = f"{BOT_INTERNAL_PREFIX}/support/graph-bundle"

    # Missing / tampered / stale HMAC signatures fail closed.
    unsigned_body = json.dumps({"account_id": dbm.ADMIN_ACCOUNT_ID, "days": 1}).encode("utf-8")
    assert client.post(sb_target, content=unsigned_body).status_code == 401
    bad_sig = _signed_headers(key, "POST", sb_target, unsigned_body)
    bad_sig[SIGNATURE_HEADER] = "0" * 64
    assert client.post(sb_target, content=unsigned_body, headers=bad_sig).status_code == 401
    stale = _signed_headers(key, "POST", sb_target, unsigned_body, timestamp=int(time.time()) - 600)
    assert client.post(sb_target, content=unsigned_body, headers=stale).status_code == 401
    # A request that is signed for the internal federation API (another channel) is not valid on the bot API, also with the bot key.
    other_channel = _signed_headers(key, "POST", sb_target, unsigned_body, audience=AUDIENCE_FEDERATION_API)
    assert client.post(sb_target, content=unsigned_body, headers=other_channel).status_code == 401

    # Unknown path returns 404 after signature check.
    unk_target = f"{BOT_INTERNAL_PREFIX}/unknown"
    assert client.post(unk_target, content=b"{}", headers=_signed_headers(key, "POST", unk_target, b"{}")).status_code == 404

    # Support bundle: active admin allowed; non-admin, suspended, unknown, or missing account_id rejected.
    for denied_account in (mod_id, susp_id, 9999):
        body = json.dumps({"account_id": denied_account, "days": 1, "source_channel": "telegram_command"}).encode("utf-8")
        resp = client.post(sb_target, content=body, headers=_signed_headers(key, "POST", sb_target, body))
        assert resp.status_code == 403

    no_acct_body = json.dumps({"days": 1}).encode("utf-8")
    assert client.post(sb_target, content=no_acct_body, headers=_signed_headers(key, "POST", sb_target, no_acct_body)).status_code == 400

    admin_sb_body = json.dumps({"account_id": dbm.ADMIN_ACCOUNT_ID, "days": 1, "source_channel": "telegram_command"}).encode("utf-8")
    sb_ok = client.post(sb_target, content=admin_sb_body, headers=_signed_headers(key, "POST", sb_target, admin_sb_body))
    assert sb_ok.status_code == 200
    assert Path(sb_ok.json()["filepath"]).is_file()

    # Graph bundle: KB settings capability ("owner" or moderator/admin on shared KB) enforced strictly.
    mod_own_body = json.dumps({"account_id": mod_id, "kb_id": mod_kb_id}).encode("utf-8")
    assert client.post(gb_target, content=mod_own_body, headers=_signed_headers(key, "POST", gb_target, mod_own_body)).status_code == 200

    mod_shared_body = json.dumps({"account_id": mod_id, "kb_id": shared_kb_id}).encode("utf-8")
    assert client.post(gb_target, content=mod_shared_body, headers=_signed_headers(key, "POST", gb_target, mod_shared_body)).status_code == 200

    mem_shared_body = json.dumps({"account_id": 3, "kb_id": shared_kb_id}).encode("utf-8")
    assert client.post(gb_target, content=mem_shared_body, headers=_signed_headers(key, "POST", gb_target, mem_shared_body)).status_code == 403

    admin_foreign_body = json.dumps({"account_id": dbm.ADMIN_ACCOUNT_ID, "kb_id": mod_kb_id}).encode("utf-8")
    assert client.post(gb_target, content=admin_foreign_body, headers=_signed_headers(key, "POST", gb_target, admin_foreign_body)).status_code in (403, 404)

    susp_body = json.dumps({"account_id": susp_id, "kb_id": mod_kb_id}).encode("utf-8")
    assert client.post(gb_target, content=susp_body, headers=_signed_headers(key, "POST", gb_target, susp_body)).status_code == 403

    missing_kb_body = json.dumps({"account_id": dbm.ADMIN_ACCOUNT_ID, "kb_id": 88888}).encode("utf-8")
    assert client.post(gb_target, content=missing_kb_body, headers=_signed_headers(key, "POST", gb_target, missing_kb_body)).status_code == 404


def test_public_x_session_rejected_even_with_valid_session_token(tmp_path: Path) -> None:
    settings = Settings(
        db_path=str(tmp_path / "claire.db"),
        environment="development",
        fqdn="127.0.0.1:8765",
    )
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        conn.execute("UPDATE accounts SET status='active', username='admin_owner' WHERE id=?", (dbm.ADMIN_ACCOUNT_ID,))
        conn.commit()
    finally:
        conn.close()
    valid_tok = issue_session_token(settings.db_file, account_id=dbm.ADMIN_ACCOUNT_ID, scope="owner")

    async def graph(_request: Any) -> JSONResponse:
        return JSONResponse({"ok": True})

    wrapped = security.wrap_web_app(
        Starlette(routes=[Route("/graph", graph, methods=["GET"]), Route("/mcp", graph, methods=["POST"])]),
        settings,
    )
    origin = settings.public_url.rstrip("/")
    with TestClient(wrapped, base_url=origin) as client:
        r_same = client.get("/graph", headers={"X-Session": valid_tok, "Origin": origin})
        assert r_same.status_code == 404

        r_cross = client.get("/graph", headers={"X-Session": valid_tok, "Origin": "https://evil.example"})
        assert r_cross.status_code == 403

        r_mcp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"X-Session": valid_tok})
        assert r_mcp.status_code == 401
        assert r_mcp.json()["error"] == "invalid_token"
        assert r_mcp.headers["WWW-Authenticate"].startswith("Bearer")

        # Cookie remains accepted on the same endpoint.
        r_cookie = client.get("/graph", headers={"Cookie": f"claire_session={valid_tok}", "Origin": origin})
        assert r_cookie.status_code == 200


@pytest.mark.asyncio
async def test_e2e_live_serve_api_bot_unix_socket_creates_bundles_without_sessions(tmp_path: Path) -> None:
    port = _free_port()
    data_dir = tmp_path / "data"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAIRE_", "CB_"))}
    env.update(
        CLAIRE_APP_ROOT=str(tmp_path),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="127.0.0.1",
        CLAIRE_INJECT_PORT=str(port),
        CLAIRE_FQDN=f"127.0.0.1:{port}",
        CLAIRE_PUBLIC_URL=f"http://127.0.0.1:{port}",
        PYTHONDONTWRITEBYTECODE="1",
    )
    mig = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert mig.returncode == 0, mig.stdout + mig.stderr

    key_path = bot_service_key_path(data_dir)
    assert key_path.is_file()
    assert (key_path.stat().st_mode & 0o777) == 0o600
    key = load_service_key(key_path)

    conn = dbm.connect_existing(data_dir / "claire.db")
    try:
        conn.execute("UPDATE accounts SET status='active', username='admin_owner' WHERE id=?", (dbm.ADMIN_ACCOUNT_ID,))
        conn.commit()
    finally:
        conn.close()

    sock_path = bot_socket_path(data_dir)
    public = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 60.0
        while True:
            if proc.poll() is not None:
                raise AssertionError(f"serve-api exited early: {proc.returncode}\n{proc.stdout.read() if proc.stdout else ''}")
            try:
                if httpx.get(f"{public}/health", timeout=2.0, trust_env=False).status_code == 200 and sock_path.exists():
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "serve-api did not open bot.sock in time"
            time.sleep(0.2)

        assert (sock_path.stat().st_mode & 0o777) == 0o660

        # Public TCP HTTP never exposes internal bot endpoints.
        pub_resp = httpx.post(
            f"{public}{BOT_INTERNAL_PREFIX}/support/bundle",
            json={"account_id": dbm.ADMIN_ACCOUNT_ID, "days": 1},
            headers=_signed_headers(key, "POST", f"{BOT_INTERNAL_PREFIX}/support/bundle", b'{"account_id":1,"days":1}'),
            timeout=5.0,
            trust_env=False,
        )
        assert pub_resp.status_code == 404

        # Tampered HMAC signature is rejected over the live Unix socket.
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock_path)), base_url="http://claire.internal") as internal:
            bad_body = json.dumps({"account_id": dbm.ADMIN_ACCOUNT_ID, "days": 1}).encode("utf-8")
            bad_hdrs = _signed_headers(key, "POST", f"{BOT_INTERNAL_PREFIX}/support/bundle", bad_body)
            bad_hdrs[SIGNATURE_HEADER] = "f" * 64
            assert internal.post(f"{BOT_INTERNAL_PREFIX}/support/bundle", content=bad_body, headers=bad_hdrs).status_code == 401

        bot_settings = Settings(
            db_path=str(data_dir / "claire.db"),
            environment="development",
            fqdn=f"127.0.0.1:{port}",
        )
        sb_info = await _create_support_bundle_for_delivery(bot_settings, days=1, target=None, channel="telegram_command")
        assert sb_info.filepath.is_file()
        assert sb_info.bundle_id.startswith("sb")

        gb_info = await _create_graph_bundle_for_delivery(bot_settings, kb_id=0, channel="telegram_command")
        assert gb_info.filepath.is_file()

        conn = dbm.connect_existing(data_dir / "claire.db", readonly=True)
        try:
            assert conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0] == 0
        finally:
            conn.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_c1_telegram_bots_are_per_account_only_with_isolated_kb_scope(tmp_path: Path) -> None:
    settings = Settings(
        db_path=str(tmp_path / "claire.db"),
        environment="development",
        fqdn="127.0.0.1:8765",
        telegram_bot_token="11111:admin_fake_token",
    )
    mod_kb_id, _shared_kb_id, member_id, _susp_id = _seed_active_admin_and_members(settings)
    base_mgr = KnowledgeBaseManager(settings)

    admin_scope = AccountThemeScope(base_mgr, dbm.ADMIN_ACCOUNT_ID)
    member_scope = AccountThemeScope(base_mgr, member_id)

    assert admin_scope.get_kb(0).id == 0
    with pytest.raises(KnowledgeBaseNotFound):
        admin_scope.get_kb(mod_kb_id)

    assert member_scope.get_kb(mod_kb_id).id == mod_kb_id
    with pytest.raises(KnowledgeBaseNotFound):
        member_scope.get_kb(0)

    admin_app = build_app(settings, profile=None)
    member_profile = TelegramBotProfile(
        account_id=member_id,
        bot_id=22222,
        token="22222:member_fake_token",
        allowed_user_ids=(9002,),
        fingerprint=hashlib.sha256(b"22222:member_fake_token").hexdigest()[:16],
        source="account",
    )
    member_app = build_app(settings, profile=member_profile)
    assert admin_app is not None and member_app is not None
    # Verify no shared /link command exists on per-account bots.
    member_cmds = {
        cmd
        for group in member_app.handlers.values()
        for handler in group
        for cmd in getattr(handler, "commands", ())
    }
    assert "link" not in member_cmds
