"""Time zone of an account (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.7, unit TL6): schema v61, the store, ``GET/PATCH /api/me``, and the root attributes of the pages."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from tests.test_i18n_api import PUBLIC_URL, _Client, _Settings, _activate_admin, _session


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
    assert '<html lang="en" data-ui-style="default" data-time-zone-seen="' in page.text
    assert 'id="settings-time-zone"' in page.text and "/static/js/time.js" in page.text
    client.request("PATCH", "/api/me", session=token, json={"time_zone_seen": "America/New_York", "time_zone": "Asia/Seoul"})
    page = client.request("GET", "/account/profile", session=token)
    assert '<html lang="en" data-ui-style="default" data-time-zone="Asia/Seoul" data-time-zone-seen="America/New_York' in page.text
    # A visitor without a session gets no attribute.
    assert "data-time-zone" not in client.request("GET", "/login").text
