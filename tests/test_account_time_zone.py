"""Time zone of an account (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.7, unit TL6): schema v61, the store, ``GET/PATCH /api/me``, the root attributes of the pages, and the send to Rauthy (``user_values.tz``)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from claire.accounts import rauthy_ops
from claire.api import server
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from tests.test_i18n_api import PUBLIC_URL, _Client, _Settings, _activate_admin, _session

_REAL_HTTPX_CLIENT = httpx.Client


@pytest.fixture
def settings(tmp_path: Path) -> _Settings:
    return _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path)


@pytest.fixture
def client(settings: _Settings):
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))  # ty: ignore[invalid-argument-type]  # a test double of Settings
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield _Client(tc)


def _account(settings: _Settings) -> accounts_store.Account:
    conn = dbm.connect_existing(settings.db_file)
    try:
        return accounts_store.AccountStore(conn).get(1)
    finally:
        conn.close()


# --- schema v61 and the store ----------------------------------------------------


def test_v61_adds_the_two_columns_to_a_database_of_version_60_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "claire.db"
    conn = dbm.connect(db_path)
    dbm.init_db(conn)
    accounts_store.AccountStore(conn).complete_setup(1, username="admin_master", display_name="Admin")
    conn.execute("ALTER TABLE accounts DROP COLUMN time_zone")
    conn.execute("ALTER TABLE accounts DROP COLUMN time_zone_seen")
    conn.execute("UPDATE meta SET value='60' WHERE key='schema_version'")
    conn.commit()
    conn.close()

    for _ in range(2):
        conn = dbm.connect(db_path)
        try:
            dbm.init_db(conn)
            assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 61
            assert {"time_zone", "time_zone_seen"} <= set(dbm._column_names(conn, "accounts"))
            account = accounts_store.AccountStore(conn).get(1)
            assert (account.time_zone, account.time_zone_seen, account.username) == (None, None, "admin_master")
        finally:
            conn.close()


def test_store_writes_only_valid_zone_names(tmp_path: Path) -> None:
    conn = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(conn)
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_master", display_name="Admin")
        before = store.get(1).updated_at
        seen = store.update_time_zone_seen(1, "America/New_York")
        # A browser report is not a change of the person: updated_at stays.
        assert (seen.time_zone, seen.time_zone_seen, seen.updated_at) == (None, "America/New_York", before)
        selected = store.update_time_zone(1, "Asia/Seoul", now=before + 10)
        assert (selected.time_zone, selected.time_zone_seen, selected.updated_at) == ("Asia/Seoul", "America/New_York", before + 10)
        for bad in ("Mars/Base", "", "../etc/passwd", "x" * 65):
            with pytest.raises(ValueError):
                store.update_time_zone(1, bad)
            with pytest.raises(ValueError):
                store.update_time_zone_seen(1, bad)
        assert (store.get(1).time_zone, store.get(1).time_zone_seen) == ("Asia/Seoul", "America/New_York")
        assert store.update_time_zone(1, None).time_zone is None
        with pytest.raises(accounts_store.AccountNotFound):
            store.update_time_zone(999, "UTC")
    finally:
        conn.close()


# --- GET/PATCH /api/me and the root attributes ------------------------------------------


def test_me_patch_time_zone_and_time_zone_seen(client, settings) -> None:
    _activate_admin(settings)
    token = _session(settings)
    me = client.request("GET", "/api/me", session=token).json()
    assert (me["time_zone"], me["time_zone_seen"], me["time_zone_effective"]) == (None, None, None)

    seen = client.request("PATCH", "/api/me", session=token, json={"time_zone_seen": "America/New_York"})
    assert seen.status_code == 200
    assert (seen.json()["time_zone"], seen.json()["time_zone_seen"], seen.json()["time_zone_effective"]) == (None, "America/New_York", "America/New_York")

    # A report with a name that zoneinfo refuses is ignored, not refused.
    ignored = client.request("PATCH", "/api/me", session=token, json={"time_zone_seen": "Mars/Base"})
    assert ignored.status_code == 200 and ignored.json()["time_zone_seen"] == "America/New_York"
    assert client.request("PATCH", "/api/me", session=token, json={"time_zone_seen": 9}).status_code == 200

    selected = client.request("PATCH", "/api/me", session=token, json={"time_zone": "Asia/Seoul"})
    assert (selected.json()["time_zone"], selected.json()["time_zone_effective"]) == ("Asia/Seoul", "Asia/Seoul")

    # A selection that zoneinfo refuses is a 400 and writes nothing (also not the other fields of the request).
    for bad in ("Mars/Base", 5, ["Asia/Seoul"], ""):
        refused = client.request("PATCH", "/api/me", session=token, json={"time_zone": bad, "display_name": "Changed"})
        assert refused.status_code == 400 and refused.json() == {"error": "invalid_time_zone"}
    assert (_account(settings).time_zone, _account(settings).display_name) == ("Asia/Seoul", "Admin")

    # null: automatic again; the reported zone applies.
    auto = client.request("PATCH", "/api/me", session=token, json={"time_zone": None})
    assert (auto.json()["time_zone"], auto.json()["time_zone_effective"]) == (None, "America/New_York")


def test_console_page_root_has_the_time_zone_attributes_of_the_account(client, settings) -> None:
    _activate_admin(settings)
    token = _session(settings)
    page = client.request("GET", "/account/profile", session=token)
    assert page.status_code == 200
    assert '<html lang="en" data-time-zone-seen="' in page.text
    assert 'id="settings-time-zone"' in page.text and "/static/js/time.js" in page.text
    client.request("PATCH", "/api/me", session=token, json={"time_zone_seen": "America/New_York", "time_zone": "Asia/Seoul"})
    page = client.request("GET", "/account/profile", session=token)
    assert '<html lang="en" data-time-zone="Asia/Seoul" data-time-zone-seen="America/New_York' in page.text
    # A visitor without a session gets no attribute.
    assert "data-time-zone" not in client.request("GET", "/login").text


# --- the send to Rauthy (external interface) ------------------------------------------


class _FakeRauthy:
    """``GET`` and ``PUT /auth/v1/users/{id}`` with the semantics measured on Rauthy 0.37.2: the PUT replaces the whole ``user_values`` object and refuses a zone that it cannot parse."""

    def __init__(self) -> None:
        self.user: dict[str, Any] = {"id": "usr-1", "email": "kim@claire.test", "given_name": "Kim", "family_name": "Lee", "language": "ko", "roles": ["user"], "groups": ["user"], "enabled": True, "email_verified": True, "user_values": {"city": "Seoul", "preferred_username": "kim"}}
        self.puts: list[dict[str, Any]] = []

    def client(self) -> httpx.Client:
        return _REAL_HTTPX_CLIENT(transport=httpx.MockTransport(self._handle))

    def _handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") != "API-Key claire-ops$boot-secret" or request.url.path != "/auth/v1/users/usr-1":
            return httpx.Response(404, json={"error": "NotFound"})
        if request.method == "GET":
            return httpx.Response(200, json=self.user)
        body = json.loads(request.content)
        self.puts.append(body)
        values = body.get("user_values") or {}
        if "tz" in values and values["tz"] not in ("Asia/Seoul", "UTC", "America/New_York"):
            return httpx.Response(400, json={"error": "BadRequest", "message": "'tz' cannot be parsed"})
        kept = {"preferred_username": self.user["user_values"]["preferred_username"]}
        self.user = {**self.user, **{k: v for k, v in body.items() if k != "user_values"}, "user_values": {**kept, **values}}
        return httpx.Response(200, json=self.user)


def _rauthy_setup(tmp_path: Path):
    data_dir = tmp_path / "data"
    rauthy_auth = data_dir / "auth" / "rauthy"
    rauthy_auth.mkdir(parents=True)
    (rauthy_auth / "admin_bootstrap.json").write_text(json.dumps({"api_key_name": "claire-ops", "api_key_secret": "boot-secret"}), encoding="utf-8")
    auth_conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
    return data_dir, auth_conn


def test_time_zone_send_puts_user_values_tz_and_keeps_the_other_values(tmp_path: Path) -> None:
    data_dir, auth_conn = _rauthy_setup(tmp_path)
    fake = _FakeRauthy()
    http_client = fake.client()
    try:
        # No Rauthy identity: no call.
        assert rauthy_ops.sync_account_time_zone_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, time_zone="Asia/Seoul", http_client=http_client) is False
        assert fake.puts == []
        auth_db.link_account_identity(auth_conn, iss="http://rauthy:8080/auth/v1", sub="usr-1", account_id=2, provider_id="rauthy", created_account=False)

        assert rauthy_ops.sync_account_time_zone_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, time_zone="Asia/Seoul", http_client=http_client) is True
        put = fake.puts[-1]
        # The PUT body is UpdateUserRequest: the stored fields stay, user_values has tz and the other stored values, and never preferred_username.
        assert put["user_values"] == {"city": "Seoul", "tz": "Asia/Seoul"}
        assert (put["email"], put["given_name"], put["family_name"], put["language"], put["roles"], put["groups"], put["enabled"]) == ("kim@claire.test", "Kim", "Lee", "ko", ["user"], ["user"], True)
        assert "password" not in put
        assert fake.user["user_values"] == {"preferred_username": "kim", "city": "Seoul", "tz": "Asia/Seoul"}

        # The e-mail sync (a PUT of the same path) keeps the zone: a PUT without user_values would remove it.
        assert rauthy_ops.sync_account_email_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, new_email="kim2@claire.test", http_client=http_client) is True
        assert fake.puts[-1]["user_values"] == {"city": "Seoul", "tz": "Asia/Seoul"}

        # None removes the zone: Rauthy then uses its tz_fallback.
        assert rauthy_ops.sync_account_time_zone_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, time_zone=None, http_client=http_client) is True
        assert fake.puts[-1]["user_values"] == {"city": "Seoul"}

        # A refusal of Rauthy is an error for the caller.
        with pytest.raises(rauthy_ops.RauthyOpsError):
            rauthy_ops.sync_account_time_zone_to_rauthy(data_dir=data_dir, auth_conn=auth_conn, account_id=2, time_zone="Europe/Unknown_Zone", http_client=http_client)
    finally:
        http_client.close()
        auth_conn.close()


def test_background_send_failure_writes_a_warning_and_does_not_raise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    data_dir, auth_conn = _rauthy_setup(tmp_path)
    auth_db.link_account_identity(auth_conn, iss="http://rauthy:8080/auth/v1", sub="usr-1", account_id=2, provider_id="rauthy", created_account=False)
    auth_conn.close()
    monkeypatch.setattr(rauthy_ops.httpx, "Client", lambda **_kw: _REAL_HTTPX_CLIENT(transport=httpx.MockTransport(lambda _r: (_ for _ in ()).throw(httpx.ConnectError("down")))))
    caplog.set_level("WARNING", logger="claire.accounts.rauthy_ops")
    thread = rauthy_ops.send_account_time_zone_in_background(auth_db_file=auth_db.auth_db_path(data_dir), data_dir=data_dir, account_id=2, time_zone="Asia/Seoul")
    assert thread is not None
    thread.join(timeout=10)
    assert "did not send the time zone to Rauthy" in caplog.text
    # A server without Rauthy ops credentials starts no thread.
    assert rauthy_ops.send_account_time_zone_in_background(auth_db_file=tmp_path / "none.db", data_dir=tmp_path / "other", account_id=2, time_zone="UTC") is None


def test_me_patch_sends_the_zone_only_when_the_effective_zone_changes(client, settings, monkeypatch: pytest.MonkeyPatch) -> None:
    _activate_admin(settings)
    token = _session(settings)
    sent: list[tuple[int, str | None]] = []
    monkeypatch.setattr(rauthy_ops, "send_account_time_zone_in_background", lambda **kw: sent.append((kw["account_id"], kw["time_zone"])))
    client.request("PATCH", "/api/me", session=token, json={"time_zone_seen": "America/New_York"})
    client.request("PATCH", "/api/me", session=token, json={"time_zone_seen": "America/New_York"})
    client.request("PATCH", "/api/me", session=token, json={"time_zone": "Asia/Seoul"})
    # A new report while a zone is selected does not change the effective zone.
    client.request("PATCH", "/api/me", session=token, json={"time_zone_seen": "UTC"})
    client.request("PATCH", "/api/me", session=token, json={"time_zone": None})
    assert sent == [(1, "America/New_York"), (1, "Asia/Seoul"), (1, "UTC")]
