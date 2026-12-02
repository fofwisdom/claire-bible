"""Publishing routes and the outbox store (Fedify sidecar design Sections 8.3, 9.1 to 9.3, 10.1, unit FP3-1)."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import federation as fed
from claire.store.secrets import reset_secret_service

PUBLIC_URL = "http://127.0.0.1:8765"
ALPHA_PUBLIC_ID = 116412345678901234
BETA_PUBLIC_ID = 216412345678901234
ALPHA_THEME = 316412345678901234
ALPHA_PRIVATE_THEME = 316412345678901235
ALPHA_OWNER_ONLY_THEME = 316412345678901236
BETA_THEME = 416412345678901234
SRC = Path(__file__).resolve().parents[1] / "src" / "claire"


@dataclass
class _Settings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = PUBLIC_URL
    inject_token: str = "owner-" + "o" * 32
    readonly_token: str = "readonly-" + "r" * 32
    cors_allowed_origins: str = ""
    fqdn: str = "127.0.0.1:8765"
    multi_theme: bool = True
    telemetry_retention_days: int = 30


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CLAIRE_SECRET_KEY", "55" * 32)
    reset_secret_service()
    yield
    reset_secret_service()


def _add_theme(conn, kb_id: int, number: int, account_id: int, *, is_public: int = 1, personal: int = 0) -> None:
    """``personal=1``: the personal knowledge base of the account (it publishes from this one). Else a row with the shape before version 28: the next start converts it to a shared knowledge base."""
    conn.execute(
        "INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?)",
        (kb_id, kb_id, f"theme-{kb_id}", personal, is_public, account_id, number),
    )


def _add_document(conn, document_id: str, kb_id: int, *, detail: str = "# Title\n\nBody text.", hidden: int = 0) -> None:
    conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, hidden, fetched_at) VALUES (?, ?, ?, ?, 'md', ?, 1)", (document_id, kb_id, f"Title of {document_id}", detail, hidden))


@pytest.fixture
def env(tmp_path):
    """A network-mode server with federation on. ``alpha`` is an actor with its personal knowledge base and two old themes that the start converts to shared knowledge bases. ``beta`` is an actor with its personal knowledge base."""
    settings = _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
        members = []
        for public_id, username in ((ALPHA_PUBLIC_ID, "member_alpha"), (BETA_PUBLIC_ID, "member_beta")):
            cur = conn.execute("INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, ?, 'member', 'active', ?, 1, 0, 0, 0)", (public_id, username, username))
            members.append(int(cur.lastrowid))
        alpha, beta = members
        _add_theme(conn, 11, ALPHA_THEME, alpha, personal=1)
        _add_theme(conn, 12, ALPHA_PRIVATE_THEME, alpha, is_public=0)
        _add_theme(conn, 13, ALPHA_OWNER_ONLY_THEME, alpha)
        _add_theme(conn, 21, BETA_THEME, beta, personal=1)
        _add_document(conn, "doc-a", 11)
        _add_document(conn, "doc-hidden", 11, hidden=1)
        _add_document(conn, "doc-empty", 11, detail="  ")
        _add_document(conn, "doc-private", 12)
        _add_document(conn, "doc-owner-only", 13)
        _add_document(conn, "doc-b", 21)
        conn.commit()
    finally:
        conn.close()

    def session(account_id: int, scope: str = "owner") -> str:
        c = dbm.connect_existing(settings.db_file)
        try:
            return accounts_store.create_account_session(c, account_id=account_id, scope=scope, now=time.time())
        finally:
            c.close()

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:

        def post(path: str, body: Any, *, session_token: str | None, origin: str | None = PUBLIC_URL, headers: dict[str, str] | None = None):
            headers = dict(headers or {})
            if session_token is not None:
                headers["Cookie"] = f"claire_session={session_token}"
            if origin is not None:
                headers["Origin"] = origin
            tc.cookies.clear()
            response = tc.post(path, json=body, headers=headers, follow_redirects=False)
            tc.cookies.clear()
            return response

        yield SimpleNamespace(settings=settings, post=post, session=session, alpha=alpha, beta=beta, alpha_session=session(alpha), beta_session=session(beta), admin_session=session(1), client=tc)


def _rows(settings: _Settings, sql: str, params: tuple = ()) -> list[tuple]:
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        return [tuple(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def _objects(settings: _Settings) -> list[tuple]:
    return _rows(settings, "SELECT account_id, kb_id, document_id, published_by_account_id FROM federation_objects ORDER BY public_id")


def _tasks(settings: _Settings) -> list[tuple]:
    return _rows(settings, "SELECT account_id, kind, object_public_id, status FROM federation_outbox ORDER BY id")


def _publish(env, document_id: str = "doc-a", theme: int = ALPHA_THEME, **kwargs):
    kwargs.setdefault("session_token", env.alpha_session)
    return env.post("/api/federation/publish", {"kb": str(theme), "document_id": document_id}, **kwargs)


# --- Schema (I/O) ---


def test_v17_database_migrates_and_the_migration_is_idempotent(tmp_path, monkeypatch):
    path = tmp_path / "claire.db"
    with monkeypatch.context() as m:
        m.setattr(dbm, "SCHEMA_VERSION", 17)
        m.setattr(dbm, "_migrate_v18_federation_publishing", lambda conn: None)
        conn = dbm.connect(path)
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == 17
        conn.close()
    conn = dbm.connect(path)
    try:
        tables = lambda: {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}  # noqa: E731
        assert not {"federation_objects", "federation_outbox"} & tables()
        dbm.init_db(conn)
        assert dbm.require_current_schema(conn) == dbm.SCHEMA_VERSION
        assert {"federation_objects", "federation_outbox"} <= tables()
        salt = accounts_store.AccountStore(conn).id_salt()
        _add_theme(conn, 11, ALPHA_THEME, 1)
        obj, _task, _made = fed.publish_document(conn, account_id=1, kb_id=11, document_id="d", published_by_account_id=1, salt=salt, now=100.0)
        fed.retract_object(conn, obj, now=101.0)
        fed.publish_document(conn, account_id=1, kb_id=11, document_id="e", published_by_account_id=1, salt=salt, now=102.0)
        conn.commit()
        # The first start after the insert converts the row of the old shape to a shared knowledge base (version 28); the next starts change nothing.
        dbm.init_db(conn)
        first = list(conn.iterdump())
        dbm.init_db(conn)
        dbm.init_db(conn)
        assert list(conn.iterdump()) == first
        # The outbox has no default account and no default status.
        columns = {r["name"]: r for r in conn.execute("PRAGMA table_info(federation_outbox)")}
        assert columns["account_id"]["notnull"] == 1 and columns["account_id"]["dflt_value"] is None
        for sql in ("INSERT INTO federation_outbox (kind, status, created_at) VALUES ('create', 'pending', 0)", "INSERT INTO federation_outbox (account_id, kind, status, created_at) VALUES (1, 'announce', 'pending', 0)", "INSERT INTO federation_outbox (account_id, kind, status, created_at) VALUES (1, 'create', 'done', 0)"):
            with pytest.raises(Exception, match="constraint"):
                conn.execute(sql)
    finally:
        conn.close()


def test_no_federation_module_uses_the_admin_account_as_a_default():
    """Design Section 8.3 item 5: no federation function has a default account."""
    modules = [SRC / "store" / "federation.py", SRC / "api" / "federation_routes.py", SRC / "api" / "accounts_routes" / "federation.py", SRC / "api" / "accounts_routes" / "console_federation_panels.py"]
    for module in modules:
        text = module.read_text(encoding="utf-8")
        assert "ADMIN_ACCOUNT_ID" not in text, module.name
        assert not re.search(r"account_id\s*(:\s*[\w| ]+)?\s*=\s*1\b", text), module.name
    with pytest.raises(TypeError):
        fed.add_outbox_task(None, kind="create", object_public_id=None, now=0.0)  # type: ignore[call-arg]


# --- Outbox store (I/O) ---


def test_lease_gives_ready_tasks_one_time_until_the_lease_ends_and_ack_is_final(tmp_path):
    conn = dbm.connect(tmp_path / "claire.db")
    try:
        dbm.init_db(conn)
        first = fed.add_outbox_task(conn, account_id=5, kind="create", object_public_id=70, now=100.0)
        second = fed.add_outbox_task(conn, account_id=5, kind="update", object_public_id=70, now=101.0)
        other = fed.add_outbox_task(conn, account_id=6, kind="create", object_public_id=71, now=102.0)
        lease = lambda now, accounts=(5, 6), limit=10: [t.id for t in fed.lease_outbox_tasks(conn, account_ids=list(accounts), actor_account_ids=list(accounts), now=now, lease_seconds=60.0, limit=limit)]  # noqa: E731

        assert lease(200.0, limit=1) == [first.id]
        assert lease(200.0, accounts=(5,)) == [second.id]
        assert lease(210.0, accounts=()) == []
        assert lease(210.0) == [other.id]
        assert lease(259.0) == []
        assert fed.count_pending_tasks(conn, 5) == 2

        # A task that was not acknowledged is ready again after its lease.
        assert fed.ack_outbox_task(conn, first.id, result="handed_off", error_code=None, now=230.0).status == "handed_off"
        assert lease(260.0) == [second.id]
        assert lease(270.0) == [other.id]

        done = fed.ack_outbox_task(conn, first.id, result="rejected", error_code="late", now=300.0)
        assert (done.status, done.error_code, done.handed_off_at, done.lease_until) == ("handed_off", None, 230.0, None)
        refused = fed.ack_outbox_task(conn, second.id, result="rejected", error_code="object_gone", now=300.0)
        assert (refused.status, refused.error_code, refused.handed_off_at) == ("rejected", "object_gone", None)
        assert fed.ack_outbox_task(conn, 9999, result="handed_off", error_code=None, now=300.0) is None
        assert fed.count_pending_tasks(conn, 5) == 0 and lease(1000.0) == [other.id]
    finally:
        conn.close()


# --- POST /api/federation/publish ---


def test_publish_makes_the_object_and_a_create_task_and_a_second_publish_makes_an_update_task(env):
    first = _publish(env)
    assert first.status_code == 202, first.text
    body = first.json()
    assert body["created"] is True and body["task"]["kind"] == "create"
    assert body["object"]["url"] == f"{PUBLIC_URL}/ap/objects/{body['object']['id']}"
    object_id = int(body["object"]["id"])
    assert _objects(env.settings) == [(env.alpha, 11, "doc-a", env.alpha)]
    assert _tasks(env.settings) == [(env.alpha, "create", object_id, "pending")]
    # The document has link access and one address token for the ``url`` of the object.
    assert len(_rows(env.settings, "SELECT token FROM permalinks WHERE kind='document' AND target='doc-a' AND kb_id=11 AND link_access=1 AND alias_of IS NULL")) == 1

    second = _publish(env)
    assert second.status_code == 202 and second.json()["created"] is False
    assert (second.json()["object"]["id"], second.json()["task"]["kind"]) == (str(object_id), "update")
    assert second.json()["object"]["updated_at"] >= second.json()["object"]["published_at"]
    assert _tasks(env.settings) == [(env.alpha, "create", object_id, "pending"), (env.alpha, "update", object_id, "pending")]
    assert len(_objects(env.settings)) == 1

    status = env.client.get("/api/federation/status", headers={"Cookie": f"claire_session={env.alpha_session}"})
    assert status.json()["pending_tasks"] == 2


def test_object_row_and_task_row_are_in_one_transaction(env, monkeypatch):
    def fail(*_args, **_kwargs):
        raise RuntimeError("task insert failed")

    with monkeypatch.context() as m:
        m.setattr(fed, "add_outbox_task", fail)
        assert _publish(env).status_code == 500
    assert _objects(env.settings) == [] and _tasks(env.settings) == []

    object_id = _publish(env).json()["object"]["id"]
    with monkeypatch.context() as m:
        m.setattr(fed, "add_outbox_task", fail)
        assert env.post("/api/federation/withdraw", {"object_id": object_id}, session_token=env.alpha_session).status_code == 500
    # The withdraw changed nothing: the object is published and its body readers have no mark.
    assert _rows(env.settings, "SELECT COUNT(*), COUNT(withdrawn_at) FROM federation_objects") == [(1, 0)]
    assert _rows(env.settings, "SELECT COUNT(*) FROM federation_tombstones") == [(0,)]


@pytest.mark.parametrize(
    "document_id, theme, status, error",
    [
        # A knowledge base that is not personal is a shared knowledge base after version 28: an account publishes only from its personal knowledge base.
        ("doc-private", ALPHA_PRIVATE_THEME, 404, "theme_not_found"),
        ("doc-hidden", ALPHA_THEME, 409, "document_not_public"),
        ("doc-empty", ALPHA_THEME, 409, "document_has_no_body"),
        ("no-such-doc", ALPHA_THEME, 404, "document_not_found"),
        ("doc-b", ALPHA_THEME, 404, "document_not_found"),
        ("doc-b", BETA_THEME, 404, "theme_not_found"),
        ("doc-a", 999999999999999999, 404, "theme_not_found"),
    ],
)
def test_only_a_document_of_a_public_theme_of_the_own_account_can_be_published(env, document_id, theme, status, error):
    response = _publish(env, document_id, theme)
    assert (response.status_code, response.json()["error"]) == (status, error)
    assert _objects(env.settings) == [] and _tasks(env.settings) == []


def test_suspended_account_cannot_publish_while_private_profile_actor_can_publish_public_kb(env):
    """Decision GD8: active actors can publish from a public KB regardless of ``profile_public``; suspended accounts cannot."""
    conn = dbm.connect_existing(env.settings.db_file)
    conn.execute("UPDATE accounts SET profile_public=0 WHERE username='member_alpha'")
    conn.commit()
    conn.close()
    assert _publish(env, session_token=env.alpha_session).status_code == 202

    conn = dbm.connect_existing(env.settings.db_file)
    conn.execute("UPDATE accounts SET status='suspended' WHERE username='member_alpha'")
    conn.commit()
    conn.close()
    suspended = _publish(env, session_token=env.alpha_session)
    assert suspended.status_code in (401, 403, 404, 409)


def test_each_task_has_the_account_of_the_caller_and_the_admin_cannot_publish_for_a_member(env):
    assert _publish(env, "doc-b", BETA_THEME, session_token=env.beta_session).status_code == 202
    assert _publish(env).status_code == 202
    # K5: the admin is not a content superuser.
    admin = _publish(env, session_token=env.admin_session)
    assert (admin.status_code, admin.json()) == (404, {"error": "theme_not_found"})
    assert [row[0] for row in _tasks(env.settings)] == [env.beta, env.alpha]
    assert [(row[0], row[3]) for row in _objects(env.settings)] == [(env.beta, env.beta), (env.alpha, env.alpha)]


def test_write_scope_publishes_only_from_the_personal_knowledge_base_and_readonly_cannot_publish(env):
    # SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 6.6: the scope ``write`` publishes, and only documents of the personal knowledge base of its account.
    writer = env.session(env.alpha, "write")
    assert _publish(env, session_token=writer).status_code == 202
    hidden = _publish(env, "doc-owner-only", ALPHA_OWNER_ONLY_THEME, session_token=writer)
    assert (hidden.status_code, hidden.json()) == (404, {"error": "theme_not_found"})
    # A shared knowledge base (version 28) is not a knowledge base of the account: also the owner session gets 404.
    shared = _publish(env, "doc-owner-only", ALPHA_OWNER_ONLY_THEME)
    assert (shared.status_code, shared.json()) == (404, {"error": "theme_not_found"})

    readonly = env.session(env.alpha, "readonly")
    for token in (readonly, None):
        refused = _publish(env, session_token=token)
        assert refused.status_code in (401, 403, 404), refused.status_code
    assert len(_tasks(env.settings)) == 1


def test_publish_with_a_cookie_needs_the_same_origin(env):
    assert _publish(env, origin="https://evil.example").status_code == 403
    assert _objects(env.settings) == []


@pytest.mark.parametrize("body", [{}, {"kb": str(ALPHA_THEME)}, {"kb": ALPHA_THEME, "document_id": "doc-a"}, {"kb": "0316", "document_id": "doc-a"}, {"kb": str(ALPHA_THEME), "document_id": ""}, {"kb": str(ALPHA_THEME), "document_id": "x" * 201}, {"kb": str(ALPHA_THEME), "document_id": "doc-a", "account_id": 1}])
def test_publish_refuses_a_body_outside_the_model(env, body):
    response = env.post("/api/federation/publish", body, session_token=env.alpha_session)
    assert (response.status_code, response.json()["error"]) == (400, "invalid_request")
    assert _tasks(env.settings) == []


# --- POST /api/federation/withdraw (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7) ---


def _preview(env, document_id: str = "doc-a") -> dict:
    return env.client.get(f"/api/federation/publish-preview?kb={ALPHA_THEME}&document_id={document_id}", headers={"Cookie": f"claire_session={env.alpha_session}"}).json()


def _published_ids(env) -> list[str]:
    return [item["id"] for item in env.client.get("/api/federation/objects", headers={"Cookie": f"claire_session={env.alpha_session}"}).json()["items"]]


def test_withdraw_keeps_the_object_and_makes_an_update_task_and_a_new_publish_restores_the_same_object(env):
    published = _publish(env).json()["object"]
    object_id = published["id"]
    other = _publish(env, "doc-b", BETA_THEME, session_token=env.beta_session).json()["object"]["id"]

    # An object of a different account gives the same answer as no object.
    for body in ({"object_id": other}, {"object_id": "999999999999999999"}):
        refused = env.post("/api/federation/withdraw", body, session_token=env.alpha_session)
        assert (refused.status_code, refused.json()) == (404, {"error": "object_not_found"})
    assert env.post("/api/federation/withdraw", {"object_id": object_id}, session_token=env.admin_session).status_code == 404
    assert env.post("/api/federation/withdraw", {"object_id": object_id}, session_token=env.session(env.alpha, "readonly")).status_code in (401, 403, 404)
    assert _rows(env.settings, "SELECT COUNT(*), COUNT(withdrawn_at) FROM federation_objects") == [(2, 0)]
    assert (_preview(env)["published"], _preview(env)["object_id"], _published_ids(env)) == (True, object_id, [object_id])

    done = env.post("/api/federation/withdraw", {"object_id": object_id}, session_token=env.alpha_session)
    assert done.status_code == 202, done.text
    assert (done.json()["withdrawn"], done.json()["object_id"], done.json()["task"]["kind"]) == (True, object_id, "update")
    # A withdraw is an edit: the row stays with the time of the withdraw, and there is no tombstone and no delete task.
    assert _objects(env.settings) == [(env.alpha, 11, "doc-a", env.alpha), (env.beta, 21, "doc-b", env.beta)]
    assert _rows(env.settings, "SELECT withdrawn_at IS NOT NULL, updated_at = withdrawn_at, published_at FROM federation_objects WHERE public_id=?", (int(object_id),)) == [(1, 1, published["published_at"])]
    assert _rows(env.settings, "SELECT COUNT(*) FROM federation_tombstones") == [(0,)]
    assert [task[1:3] for task in _tasks(env.settings) if task[0] == env.alpha] == [("create", int(object_id)), ("update", int(object_id))]
    # The document shows as not published, and no list of published documents has the object.
    assert (_preview(env)["published"], _preview(env)["object_id"], _published_ids(env)) == (False, None, [])
    # A second withdraw changes nothing and makes no task: the route takes a published object.
    again = env.post("/api/federation/withdraw", {"object_id": object_id}, session_token=env.alpha_session)
    assert (again.status_code, again.json()) == (404, {"error": "object_not_found"})
    assert len([task for task in _tasks(env.settings) if task[0] == env.alpha]) == 2

    # A new publish of the document gives the same object its content again: the same ID, the same time of publication, and an update task.
    restored = _publish(env).json()
    assert (restored["created"], restored["object"]["id"], restored["object"]["published_at"], restored["task"]["kind"]) == (False, object_id, published["published_at"], "update")
    assert _rows(env.settings, "SELECT withdrawn_at FROM federation_objects WHERE public_id=?", (int(object_id),)) == [(None,)]
    assert [task[1] for task in _tasks(env.settings) if task[0] == env.alpha] == ["create", "update", "update"]
    assert (_preview(env)["published"], _preview(env)["object_id"], _published_ids(env)) == (True, object_id, [object_id])


def test_the_old_retract_routes_do_not_exist(env):
    object_id = _publish(env).json()["object"]["id"]
    for path in ("/api/federation/retract", "/api/v1/federation/retract"):
        assert env.post(path, {"object_id": object_id}, session_token=env.alpha_session).status_code == 404, path
    assert _rows(env.settings, "SELECT COUNT(*), COUNT(withdrawn_at) FROM federation_objects") == [(1, 0)]


@pytest.mark.parametrize("body", [{}, {"object_id": 5}, {"object_id": "abc"}, {"object_id": "01"}, {"object_id": "5", "theme": "1"}])
def test_withdraw_refuses_a_body_outside_the_model(env, body):
    response = env.post("/api/federation/withdraw", body, session_token=env.alpha_session)
    assert (response.status_code, response.json()["error"]) == (400, "invalid_request")


def test_single_mode_has_no_publishing_routes(env):
    conn = dbm.connect_existing(env.settings.db_file)
    store = accounts_store.AccountStore(conn)
    store.set_setting("mode", "single", updated_by=1)
    conn.close()
    for path, body in (("/api/federation/publish", {"kb": str(ALPHA_THEME), "document_id": "doc-a"}), ("/api/federation/withdraw", {"object_id": "5"})):
        assert env.post(path, body, session_token=env.admin_session).status_code == 404
    assert _tasks(env.settings) == []


# --- End to end: the publish view of /syndication, in a real browser (unit FP3-5, PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1) ---


def test_e2e_owner_publishes_a_document_from_the_syndication_publish_view(tmp_path):
    import socket
    import threading

    sync_api = pytest.importorskip("playwright.sync_api")
    uvicorn = pytest.importorskip("uvicorn")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    base = f"http://127.0.0.1:{port}"
    from claire.core.config import Settings

    (tmp_path / "vault").mkdir()
    # The page reads the document list, so this test needs the full settings object.
    settings = Settings(CLAIRE_DB_PATH=str(tmp_path / "claire.db"), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN=f"127.0.0.1:{port}", )
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
        alpha = int(conn.execute("INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, 'member_alpha', 'member', 'active', 'Alpha', 1, 0, 0, 0)", (ALPHA_PUBLIC_ID,)).lastrowid)
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (11, 11, 'alpha public', 1, 1, 1, 1, ?, ?)", (alpha, ALPHA_THEME))
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (12, 12, 'alpha private', 0, 0, 1, 1, ?, ?)", (alpha, ALPHA_PRIVATE_THEME))
        _add_document(conn, "doc-a", 11)
        _add_document(conn, "doc-private", 12)
        conn.commit()
        owner = accounts_store.create_account_session(conn, account_id=alpha, scope="owner", now=time.time())
    finally:
        conn.close()

    def rows(sql: str) -> list[tuple]:
        c = dbm.connect_existing(settings.db_file, readonly=True)
        try:
            return [tuple(r) for r in c.execute(sql)]
        finally:
            c.close()

    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not srv.started:
        assert thread.is_alive() and time.monotonic() < deadline, "test server did not start"
        time.sleep(0.05)
    try:
        with sync_api.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as exc:  # noqa: BLE001
                pytest.skip(f"Playwright Chromium is not available: {exc}")
            try:
                # The browser asks for Korean (Accept-Language), so the interface text is the Korean catalog. The default of the interface is en.
                ctx = browser.new_context(locale="ko-KR")
                ctx.add_cookies([{"name": "claire_session", "value": owner, "url": base}])
                page = ctx.new_page()
                page.goto(f"{base}/syndication?theme={ALPHA_THEME}")
                # The reader has its own publish button. It opens the publish view in place of the document list, not a dialog (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1).
                publish_btn = page.locator("[data-open-publish='doc-a']")
                publish_btn.click()
                view = page.locator("[data-publish-view='doc-a']")
                view.wait_for(state="visible")
                assert page.locator("dialog[open]").count() == 0
                assert "publish=doc-a" in page.url
                # The view shows the handle of the account, the first line of the preview, and the notice about remote copies.
                assert view.locator("[data-publish-handle]").inner_text() == f"@member_alpha@127.0.0.1:{port}"
                view.locator("[data-preview-name]").wait_for(state="visible")
                assert view.locator("[data-preview-name]").inner_text() == "Title of doc-a"
                assert "보장되지 않습니다" in view.inner_text()
                assert "누구나" in view.inner_text()
                assert "팔로워에게 발행" not in view.inner_text()
                assert "액터" not in view.inner_text()
                with page.expect_response(lambda r: r.url.endswith("/api/federation/publish")) as published:
                    view.locator("#btn-confirm-publish").click()
                assert published.value.status == 202
                assert published.value.json()["created"] is True
                view.wait_for(state="hidden")
                assert "publish=" not in page.url
                assert rows("SELECT account_id, kb_id, document_id FROM federation_objects") == [(alpha, 11, "doc-a")]
                assert rows("SELECT account_id, kind, status FROM federation_outbox") == [(alpha, "create", "pending")]

                # A published document has no manual update: the button is "발행 취소", and the view has the withdraw control (owner, 2026-12-02).
                page.locator("[data-row-id='doc-a'] [data-published-badge]").wait_for(state="visible")
                assert publish_btn.inner_text().strip() == "발행 취소"
                publish_btn.click()
                view = page.locator("[data-publish-view='doc-a'][data-publish-mode='withdraw']")
                view.wait_for(state="visible")
                assert page.locator("#btn-confirm-publish").count() == 0
                assert "자동으로 갱신" in view.inner_text()
                # PV7: the view says that a withdraw is an edit, not a deletion.
                assert "삭제가 아니므로 글에 달린 의견·좋아요·부스트는 그대로 남습니다" in view.inner_text()
                assert "다시 발행하면 같은 글이 원래 내용으로 돌아옵니다" in view.inner_text()
                withdraw_btn = page.locator("#btn-confirm-withdraw:not([disabled])")
                withdraw_btn.wait_for(state="visible")
                with page.expect_response(lambda r: r.url.endswith("/api/federation/withdraw")) as withdrawn:
                    withdraw_btn.click()
                assert withdrawn.value.status == 202 and withdrawn.value.json()["withdrawn"] is True
                view.wait_for(state="hidden")
                page.locator("[data-row-id='doc-a'] [data-published-badge]").wait_for(state="detached")
                assert publish_btn.inner_text().strip() == "발행"
                # The object row stays with the time of the withdraw, and the followers get an Update, not a Delete.
                object_rows = rows("SELECT public_id, withdrawn_at IS NOT NULL FROM federation_objects")
                assert [r[1] for r in object_rows] == [1]
                assert rows("SELECT COUNT(*) FROM federation_tombstones") == [(0,)]
                assert [r[1] for r in rows("SELECT account_id, kind, status FROM federation_outbox")] == ["create", "update"]

                # A document of a private knowledge base cannot be published. After schema version 28 a knowledge base of one account is its personal knowledge base, so the test makes that one private (the row 12 is neither personal nor shared, and no route shows it).
                c = dbm.connect_existing(settings.db_file)
                try:
                    c.execute("UPDATE knowledge_bases SET is_public=0 WHERE id=11")
                    c.commit()
                finally:
                    c.close()
                page.goto(f"{base}/syndication?theme={ALPHA_THEME}")
                page.locator("[data-open-publish='doc-a']").wait_for(state="visible")
                assert page.locator("[data-open-publish='doc-a']").is_disabled()
                ctx.close()
                c = dbm.connect_existing(settings.db_file)
                try:
                    c.execute("UPDATE knowledge_bases SET is_public=1 WHERE id=11")
                    c.commit()
                finally:
                    c.close()

                # Under GD8, an account with profile_public=0 still can publish when its personal KB is public.
                c = dbm.connect_existing(settings.db_file)
                try:
                    accounts_store.AccountStore(c).update_profile_public(alpha, 0)
                finally:
                    c.close()
                ctx = browser.new_context()
                ctx.add_cookies([{"name": "claire_session", "value": owner, "url": base}])
                page = ctx.new_page()
                page.goto(f"{base}/syndication?theme={ALPHA_THEME}")
                page.locator("[data-open-publish='doc-a']").wait_for(state="visible")
                assert not page.locator("[data-open-publish='doc-a']").is_disabled()

                # A new publish of the withdrawn document gives the same object its content again (PV7).
                page.locator("[data-open-publish='doc-a']").click()
                view = page.locator("[data-publish-view='doc-a'][data-publish-mode='publish']")
                view.wait_for(state="visible")
                with page.expect_response(lambda r: r.url.endswith("/api/federation/publish")) as republished:
                    view.locator("#btn-confirm-publish").click()
                assert republished.value.status == 202 and republished.value.json()["created"] is False
                assert republished.value.json()["object"]["id"] == str(object_rows[0][0])
                view.wait_for(state="hidden")
                page.locator("[data-row-id='doc-a'] [data-published-badge]").wait_for(state="visible")
                assert rows("SELECT public_id, withdrawn_at FROM federation_objects") == [(object_rows[0][0], None)]
                # The tasks of the object; the change of the profile above made an ``update_actor`` task, which has no object.
                assert [r[0] for r in rows("SELECT kind FROM federation_outbox WHERE object_public_id IS NOT NULL ORDER BY id")] == ["create", "update", "update"]
                ctx.close()
            finally:
                browser.close()
    finally:
        srv.should_exit = True
        thread.join(timeout=10)


def test_a_new_summary_or_share_link_makes_an_update_task_and_a_new_body_makes_none(env):
    """Design Section 5.5 rule 5 (unit FP4-P1): the object has the summary and the share link, not the body."""
    object_id = int(_publish(env).json()["object"]["id"])
    create = (env.alpha, "create", object_id, "pending")
    update = (env.alpha, "update", object_id, "pending")
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        # A change of the body alone sends nothing.
        conn.execute("UPDATE documents SET detail='A different body.' WHERE id='doc-a' AND kb_id=11")
        conn.commit()
        assert fed.sync_object_content(conn, kb_id=11, document_id="doc-a", now=2000.0) is None
        # A new extraction with a summary changes the object. The same summary a second time changes nothing.
        for expected in ([create, update], [create, update]):
            dbm.log_extraction(conn, document_id="doc-a", provider="mock", model="m", prompt_version="1", raw_response=json.dumps({"summary": "The first summary."}), kb_id=11)
            assert _tasks(env.settings) == expected
        # A second share action gives the same address token: the object does not change.
        dbm.create_doc_share(conn, "doc-a", kb_id=11)
        assert _tasks(env.settings) == [create, update]
        # An extraction of a document that is not published makes no task.
        dbm.log_extraction(conn, document_id="doc-b", provider="mock", model="m", prompt_version="1", raw_response=json.dumps({"summary": "Other."}), kb_id=11)
        assert len(_tasks(env.settings)) == 2
        # An object from before version 23 has no digest: the first comparison stores the digest and sends nothing (rule 7).
        conn.execute("UPDATE federation_objects SET content_digest=NULL")
        conn.commit()
        dbm.log_extraction(conn, document_id="doc-a", provider="mock", model="m", prompt_version="1", raw_response=json.dumps({"summary": "The second summary."}), kb_id=11)
        assert len(_tasks(env.settings)) == 2 and _rows(env.settings, "SELECT content_digest IS NOT NULL FROM federation_objects") == [(1,)]
        dbm.log_extraction(conn, document_id="doc-a", provider="mock", model="m", prompt_version="1", raw_response=json.dumps({"summary": "The third summary."}), kb_id=11)
        assert len(_tasks(env.settings)) == 3
    finally:
        conn.close()


def test_a_new_title_of_the_body_makes_an_update_task_and_other_body_changes_make_none(env):
    """PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV5: the first line of the object is the ``= Title`` of the 대표 정리본 body, so a body write with a new title sends an update."""
    object_id = int(_publish(env).json()["object"]["id"])
    create = (env.alpha, "create", object_id, "pending")
    update = (env.alpha, "update", object_id, "pending")
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        dbm.set_document_detail(conn, "doc-a", "= Rendition Title\n\nBody text.", kb_id=11)
        assert _tasks(env.settings) == [create, update]
        # The same title with a different body sends nothing.
        dbm.set_document_detail(conn, "doc-a", "= Rendition Title\n\nAnother body.", kb_id=11)
        assert _tasks(env.settings) == [create, update]
    finally:
        conn.close()


def test_publish_preview_gives_what_a_publish_sends_and_changes_nothing(env):
    """PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1: the first line, the abstract, the permalink, the link card, and the renditions, for the caller's own personal knowledge base only."""
    conn = dbm.connect_existing(env.settings.db_file)
    try:
        conn.execute("UPDATE documents SET detail='= Rendition *Title*\n\nBody text.' WHERE id='doc-a'")
        dbm.log_extraction(conn, document_id="doc-a", provider="mock", model="m", prompt_version="1", raw_response=json.dumps({"summary": "An abstract <of> the document."}), kb_id=11)
        conn.commit()
    finally:
        conn.close()

    def preview(query: str, session_token: str | None = None):
        env.client.cookies.clear()
        response = env.client.get(f"/api/federation/publish-preview?{query}", headers={"Cookie": f"claire_session={session_token or env.alpha_session}"})
        env.client.cookies.clear()
        return response

    before = preview(f"kb={ALPHA_THEME}&document_id=doc-a")
    assert before.status_code == 200 and before.headers["cache-control"] == "no-store"
    data = before.json()
    assert (data["name"], data["summary"], data["text"], data["published"]) == ("Rendition Title", "An abstract <of> the document.", "An abstract <of> the document.", False)
    assert data["card"]["title"] == "Title of doc-a" and data["card"]["image"].endswith("/icon?p=android-chrome-512x512.png") and data["card"]["large"] is False
    assert _objects(env.settings) == [] and _tasks(env.settings) == []
    # After the publish the preview has the permalink, and it agrees with the object.
    _publish(env)
    after = preview(f"kb={ALPHA_THEME}&document_id=doc-a").json()
    assert after["published"] is True and after["url"].startswith(f"{PUBLIC_URL}/silvercord/") and after["url"] == (data["url"] or after["url"])
    assert data["object_id"] is None and after["object_id"] == str(_rows(env.settings, "SELECT public_id FROM federation_objects")[0][0])
    # Another account, another knowledge base, an unknown document, and a query outside the model.
    assert preview(f"kb={ALPHA_THEME}&document_id=doc-a", env.beta_session).json() == {"error": "theme_not_found"}
    assert preview(f"kb={ALPHA_THEME}&document_id=nope").json() == {"error": "document_not_found"}
    assert preview(f"kb={ALPHA_THEME}").status_code == 400
    assert preview(f"kb=x&document_id=doc-a").status_code == 400
    assert preview(f"kb={ALPHA_THEME}&document_id=doc-a", env.session(env.alpha, "readonly")).status_code in (403, 404)
