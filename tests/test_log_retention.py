"""Retention of the log files (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8 "Retention (TD13)", unit TL7b).

I/O: the removal in the four subdirectories of the log directory, the schema step v62 in ``claire.db``, and the run that reads the setting. Interface: ``PUT /api/admin/server/log-retention`` with the admin audit record, and the card ``#server-log-retention`` on ``/admin/server``.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.core.config import Settings
from claire.ops import log_retention
from claire.store import accounts as accounts_store
from claire.store import auth_db
from claire.store import db as dbm
from claire.store.secrets import reset_secret_service

TODAY = date(2026, 12, 1)
ORIGIN = "http://127.0.0.1:8765"


@pytest.fixture(autouse=True)
def _clean_claire_env(monkeypatch: pytest.MonkeyPatch):
    reset_secret_service()
    for key in list(os.environ):
        if key.startswith("CLAIRE_"):
            monkeypatch.delenv(key, raising=False)
    yield
    reset_secret_service()


def _dated(directory: Path, base: str, days_before: int, *, gz: bool = False) -> Path:
    path = directory / f"{base}.{(TODAY - timedelta(days=days_before)).isoformat()}{'.gz' if gz else ''}"
    path.write_text("line\n", encoding="utf-8")
    return path


def _log_tree(log_dir: Path) -> dict[str, Path]:
    """Files of different dates in each subdirectory, current files, unrelated files, and a dated file outside the four subdirectories."""
    files: dict[str, Path] = {}
    for sub in ("claire", "fedify", "edge", "rauthy"):
        (log_dir / sub).mkdir(parents=True)
    claire = log_dir / "claire"
    files["api_current"] = claire / "api.log"
    files["api_current"].write_text("now\n", encoding="utf-8")
    files["api_d1"] = _dated(claire, "api.log", 1)
    files["api_d2"] = _dated(claire, "api.log", 2)
    files["api_d92"] = _dated(claire, "api.log", 92)
    files["api_d93"] = _dated(claire, "api.log", 93)
    files["loop_d400"] = _dated(claire, "refresh-loop.log", 400)
    files["unrelated"] = claire / "notes.txt"
    files["unrelated"].write_text("keep\n", encoding="utf-8")
    files["fedify_d93"] = _dated(log_dir / "fedify", "fedify.log", 93)
    files["edge_d10"] = _dated(log_dir / "edge", "error.log", 10)
    files["rauthy_current"] = log_dir / "rauthy" / "rauthy.log"
    files["rauthy_current"].write_text("now\n", encoding="utf-8")
    files["rauthy_gz_d100"] = _dated(log_dir / "rauthy", "rauthy.log", 100, gz=True)
    # A directory with a dated name is not a file: it stays.
    files["dated_dir"] = log_dir / "edge" / f"error.log.{(TODAY - timedelta(days=500)).isoformat()}"
    files["dated_dir"].mkdir()
    # A dated file outside the four subdirectories stays.
    (log_dir / "other").mkdir()
    files["outside"] = _dated(log_dir / "other", "api.log", 500)
    return files


def _remaining(files: dict[str, Path]) -> set[str]:
    return {name for name, path in files.items() if path.exists()}


def test_removal_with_92_days(tmp_path: Path) -> None:
    files = _log_tree(tmp_path)
    removed = log_retention.remove_old_log_files(tmp_path, 92, TODAY)
    assert removed == 4
    assert _remaining(files) == set(files) - {"api_d93", "loop_d400", "fedify_d93", "rauthy_gz_d100"}


def test_removal_with_1_day(tmp_path: Path) -> None:
    files = _log_tree(tmp_path)
    removed = log_retention.remove_old_log_files(tmp_path, 1, TODAY)
    # Only the file of yesterday stays: its date is 1 day before the current UTC date, not more.
    assert removed == 7
    assert _remaining(files) == {"api_current", "api_d1", "unrelated", "rauthy_current", "dated_dir", "outside"}


def test_removal_with_0_removes_nothing(tmp_path: Path) -> None:
    files = _log_tree(tmp_path)
    assert log_retention.remove_old_log_files(tmp_path, 0, TODAY) == 0
    assert _remaining(files) == set(files)


def test_removal_without_subdirectories_and_with_a_large_value(tmp_path: Path) -> None:
    assert log_retention.remove_old_log_files(tmp_path / "absent", 92, TODAY) == 0
    files = _log_tree(tmp_path)
    assert log_retention.remove_old_log_files(tmp_path, 10**12, TODAY) == 0
    assert _remaining(files) == set(files)


def test_migration_v62_writes_92_one_time(tmp_path: Path) -> None:
    db_path = tmp_path / "claire.db"
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        assert dbm.SCHEMA_VERSION >= 62
        assert log_retention.read_log_retention_days(conn) == 92
        assert conn.execute("SELECT value FROM server_settings WHERE key='log_retention_days'").fetchone()[0] == "92"
        # A value of the administrator stays at the next start.
        log_retention.write_log_retention_days(conn, 0, updated_by=1)
        dbm.init_db(conn)
        assert log_retention.read_log_retention_days(conn) == 0
        # A database of version 60 has no row: the step writes 92.
        conn.execute("DELETE FROM server_settings WHERE key='log_retention_days'")
        conn.execute("UPDATE meta SET value='60' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()
    conn = dbm.connect(db_path)
    try:
        dbm.init_db(conn)
        assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION
        assert log_retention.read_log_retention_days(conn) == 92
        assert conn.execute("SELECT COUNT(*) FROM server_settings WHERE key='log_retention_days'").fetchone()[0] == 1
    finally:
        conn.close()


def _settings(tmp_path: Path, *, log_dir: Path | None) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
    finally:
        conn.close()
    settings = Settings(CLAIRE_DB_PATH=str(db_file), CLAIRE_PROVIDER="mock", CLAIRE_ENVIRONMENT="development", CLAIRE_FQDN="127.0.0.1:8765", CLAIRE_LOG_DIR="" if log_dir is None else str(log_dir))
    assert settings.log_dir == log_dir
    return settings


def test_run_reads_the_setting_and_writes_one_log_line(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    log_dir = tmp_path / "logs"
    files = _log_tree(log_dir)
    settings = _settings(tmp_path, log_dir=log_dir)
    caplog.set_level(logging.INFO, logger="claire.ops.log_retention")
    assert log_retention.run_log_retention(settings, today=TODAY) == 4
    lines = [r.getMessage() for r in caplog.records if r.name == "claire.ops.log_retention"]
    assert len(lines) == 1 and "removed 4 dated log file(s)" in lines[0]
    assert "api_d93" not in _remaining(files) and "api_d92" in _remaining(files)


def test_run_without_log_dir_does_nothing_and_says_so(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    settings = _settings(tmp_path, log_dir=None)
    caplog.set_level(logging.INFO, logger="claire.ops.log_retention")
    assert log_retention.run_log_retention(settings, today=TODAY) is None
    lines = [r.getMessage() for r in caplog.records if r.name == "claire.ops.log_retention"]
    assert len(lines) == 1 and "no log directory" in lines[0]


def _admin_and_member_sessions(settings: Settings) -> tuple[str, str]:
    server.create_app(settings)
    conn = dbm.connect_existing(Path(settings.db_file))
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="logadmin", display_name="Admin")
        now = time.time()
        cur = conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, created_at, activated_at, updated_at) VALUES (?, 'logmember', 'member', 'active', 'Member', ?, ?, ?)",
            ((1 << 57) + 778, now, now, now),
        )
        conn.commit()
        admin = accounts_store.create_account_session(conn, account_id=1, scope="owner", now=now)
        member_id = cur.lastrowid
        assert member_id is not None
        member = accounts_store.create_account_session(conn, account_id=member_id, scope="owner", now=now)
        return admin, member
    finally:
        conn.close()


def test_put_saves_the_value_writes_the_audit_record_and_the_card_shows_it(tmp_path: Path) -> None:
    settings = _settings(tmp_path, log_dir=None)
    admin, member = _admin_and_member_sessions(settings)
    app = server.create_app(settings)
    path = "/api/admin/server/log-retention"
    with TestClient(app, base_url=ORIGIN) as tc:
        admin_headers = {"Cookie": f"claire_session={admin}", "Origin": ORIGIN}
        member_headers = {"Cookie": f"claire_session={member}", "Origin": ORIGIN}
        page = tc.get("/admin/server", headers={**admin_headers, "Accept-Language": "en"})
        assert page.status_code == 200
        assert 'id="server-log-retention"' in page.text and 'name="log_retention_days"' in page.text and 'value="92"' in page.text
        assert "0: no limit" in page.text and "data-log-retention-no-dir" in page.text
        assert '<script src="/static/js/server_log_retention.js" defer></script>' in page.text

        # Another account does not see the card and cannot change the value.
        assert tc.get("/admin/server", headers=member_headers).status_code == 404
        assert tc.put(path, json={"log_retention_days": 1}, headers=member_headers).status_code == 404

        for bad in (-1, 1.5, "30", "abc", True, None, [3]):
            resp = tc.put(path, json={"log_retention_days": bad}, headers=admin_headers)
            assert resp.status_code == 400 and resp.json()["error"] == "invalid_log_retention_days", bad
        assert tc.put(path, json={}, headers=admin_headers).status_code == 400

        ok = tc.put(path, json={"log_retention_days": 30}, headers=admin_headers)
        assert ok.status_code == 200 and ok.json() == {"log_retention_days": 30}
        assert ok.headers.get("cache-control") == "no-store"
        assert tc.put(path, json={"log_retention_days": 0}, headers=admin_headers).json() == {"log_retention_days": 0}
        assert 'value="0"' in tc.get("/admin/server", headers=admin_headers).text

    conn = dbm.connect_existing(Path(settings.db_file))
    auth = auth_db.connect_auth_db(auth_db.auth_db_path(Path(settings.data_dir)))
    try:
        assert log_retention.read_log_retention_days(conn) == 0
        audits = [a for a in auth_db.list_admin_audit(auth) if a["action"] == "server.log_retention.update"]
        assert [a["detail"] for a in audits] == [{"old": 30, "new": 0}, {"old": 92, "new": 30}]
        assert {a["actor_account_id"] for a in audits} == {1}
    finally:
        auth.close()
        conn.close()
