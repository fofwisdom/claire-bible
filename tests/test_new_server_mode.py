"""A new server starts in network mode (owner decision 2026-12-07, docs/implementation/ACCOUNTS.md Section 2.1).

``claire migrate`` writes the configuration of a new server when it makes the database. A database that was there keeps its mode. All state is in ``tmp_path``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from claire import cli
from claire.accounts import server_tier
from claire.api import server
from claire.core.config import Settings
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from tests.test_setup_flow import PUBLIC_URL, _Client, _form, _new_session_token, _Settings


def _migrate_settings(monkeypatch, tmp_path, *, environment: str = "development", usercontent_fqdn: str = "") -> Settings:
    monkeypatch.setenv("CLAIRE_DB_PATH", str(tmp_path / "claire.db"))
    monkeypatch.setenv("CLAIRE_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    monkeypatch.setenv("CLAIRE_ENVIRONMENT", environment)
    monkeypatch.setenv("CLAIRE_FQDN", "kb.example.org" if environment == "production" else "127.0.0.1:8765")
    monkeypatch.setenv("CLAIRE_USERCONTENT_FQDN", usercontent_fqdn)
    monkeypatch.setenv("CLAIRE_SITE_DOMAIN", "example.org" if usercontent_fqdn else "")
    settings = Settings()
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    return settings


def _stored(db_file) -> tuple[str, str | None]:
    conn = dbm.connect_existing(db_file)
    try:
        return accounts_store.AccountStore(conn).server_mode(), server_tier.read_stored_server_tier(conn)
    finally:
        conn.close()


def test_migrate_gives_a_new_server_network_mode_and_the_server_tier_none(monkeypatch, tmp_path, capsys):
    settings = _migrate_settings(monkeypatch, tmp_path)
    assert cli.cmd_migrate(SimpleNamespace()) == 0
    assert "migrate: new server: mode=network server_tier=none" in capsys.readouterr().out
    mode, tier = _stored(settings.db_file)
    assert mode == "network"
    assert tier is not None and server_tier.parse_server_tier(tier).provider == "none"

    # The administrator changes the mode later. The next migration (an update) keeps the stored mode.
    conn = dbm.connect_existing(settings.db_file)
    try:
        accounts_store.AccountStore(conn).set_setting("mode", "single", updated_by=accounts_store.ADMIN_ACCOUNT_ID)
    finally:
        conn.close()
    assert cli.cmd_migrate(SimpleNamespace()) == 0
    assert "new server" not in capsys.readouterr().out
    assert _stored(settings.db_file)[0] == "single"


def test_migrate_keeps_a_server_that_has_a_database_in_single_mode(monkeypatch, tmp_path):
    """A database from before this rule has no mode row: it is a single mode server, and it stays one."""
    settings = _migrate_settings(monkeypatch, tmp_path)
    conn = dbm.connect(settings.db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    assert cli.cmd_migrate(SimpleNamespace()) == 0
    conn = dbm.connect_existing(settings.db_file)
    try:
        assert accounts_store.AccountStore(conn).get_setting("mode") is None
        assert accounts_store.AccountStore(conn).server_mode() == "single"
        assert server_tier.read_stored_server_tier(conn) is None
    finally:
        conn.close()


def test_migrate_refuses_a_new_production_server_without_the_usercontent_host(monkeypatch, tmp_path, capsys):
    settings = _migrate_settings(monkeypatch, tmp_path, environment="production")
    assert cli.cmd_migrate(SimpleNamespace()) == 1
    assert "CLAIRE_USERCONTENT_FQDN" in capsys.readouterr().err
    assert not settings.db_file.exists()

    settings = _migrate_settings(monkeypatch, tmp_path, environment="production", usercontent_fqdn="usercontent.example.org")
    assert cli.cmd_migrate(SimpleNamespace()) == 0
    assert _stored(settings.db_file)[0] == "network"


def test_new_server_from_migrate_to_setup_in_network_mode_and_change_to_single_mode(monkeypatch, tmp_path, capsys):
    """End to end: the first migration, the setup link, the setup of the administrator in network mode, and the change to single mode on the admin API."""
    migrate_settings = _migrate_settings(monkeypatch, tmp_path)
    assert cli.cmd_migrate(SimpleNamespace()) == 0

    settings: Any = _Settings(db_file=migrate_settings.db_file, data_dir=migrate_settings.data_dir)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    app = server.create_app(settings, SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        client = _Client(tc)
        capsys.readouterr()
        assert cli.cmd_setup_link(SimpleNamespace(json=True)) == 0
        link = json.loads(capsys.readouterr().out)["url"][len(PUBLIC_URL):]
        session = _new_session_token(client.request("GET", link))
        done = client.request("POST", "/setup", session=session, data=_form())
        # Network mode: the home of the administrator is /@{username}/, and the root is the public directory.
        assert done.status_code == 303 and done.headers["location"] == "/@kim_lee/"
        session = _new_session_token(done)
        assert client.request("GET", "/@kim_lee/", session=session).status_code == 200
        assert client.request("GET", "/").status_code == 200

        page = client.request("GET", "/admin/server", session=session)
        assert page.status_code == 200
        assert 'name="target_mode" value="single"' in page.text

        # The administrator changes the server to single mode. The session is new, thus no second sign-in is necessary.
        changed = client.request("POST", "/api/admin/server/mode", session=session, json={"mode": "single"})
        assert changed.status_code == 200 and changed.json() == {"mode": "single", "changed": True}
        root = client.request("GET", "/", session=session)
        assert root.status_code == 302 and root.headers["location"] == "/@kim_lee/"
    assert _stored(settings.db_file)[0] == "single"
