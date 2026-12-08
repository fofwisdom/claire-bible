"""health_report — liveness(ok) + degraded(주의 신호) 판정."""

from __future__ import annotations

import pytest

from claire.core.config import Settings
from claire.ops.health import health_report, liveness_report
from claire.store import auth_db, client_db, db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager


def _settings(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAIRE_DB_PATH", str(tmp_path / "h.db"))
    monkeypatch.setenv("CLAIRE_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    return Settings()


def test_healthy_when_no_errors(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file); dbm.init_db(conn); conn.close()
    rep = health_report(s, "mock")
    assert rep["ok"] is True
    assert rep["db"] == "ok"
    assert rep["schema_version"] == dbm.SCHEMA_VERSION
    assert rep["schema_lineage"] == dbm.SCHEMA_LINEAGE
    assert rep["expected_schema_version"] == dbm.SCHEMA_VERSION
    assert rep["expected_schema_lineage"] == dbm.SCHEMA_LINEAGE
    assert rep["databases"][0]["schema_lineage"] == dbm.SCHEMA_LINEAGE
    assert rep["degraded"] is False
    assert "attention" not in rep
    assert rep["graph"] == {"documents": 0, "entities": 0, "relations": 0}
    assert "last_backup" not in rep
    assert "backup_count" not in rep


def test_degraded_when_error_or_failed(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file); dbm.init_db(conn)
    conn.execute("INSERT INTO raw_inbox(status,payload) VALUES ('error','a')")
    conn.execute("INSERT INTO raw_inbox(status,payload) VALUES ('failed','b')")
    conn.execute("INSERT INTO raw_inbox(status,payload) VALUES ('done','c')")
    conn.commit(); conn.close()
    rep = health_report(s, "mock")
    assert rep["ok"] is True          # 살아있음
    assert rep["degraded"] is True    # 주의 필요
    assert rep["attention"] == {"error": 1, "failed": 1}
    # error 행은 recover 대상(due)으로 집계, failed 는 영구라 제외
    assert rep["recover_due"] == 1


def test_not_ok_when_db_unreadable(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    # db_path 를 디렉터리로 만들어 연결/쿼리가 실패하게 한다.
    (tmp_path / "h.db").mkdir()
    rep = health_report(s, "mock")
    assert rep["ok"] is False
    assert "error" in rep["db"]


def test_health_does_not_create_a_missing_database(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    assert not s.db_file.exists()

    rep = health_report(s, "mock")

    assert rep["ok"] is False
    assert not s.db_file.exists()


def test_health_rejects_stale_schema_without_migrating(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    stale = dbm._RETIRED_SUPPORT_RECOVERY_TARGET
    conn.execute(
        "UPDATE meta SET value=? WHERE key='schema_version'", (str(stale),)
    )
    conn.commit()
    conn.close()

    rep = health_report(s, "mock")

    assert rep["ok"] is False
    assert "schema_version mismatch" in rep["db"]
    conn = dbm.connect(s.db_file)
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone()
        assert int(row["value"]) == stale
    finally:
        conn.close()


def test_health_rejects_foreign_lineage_without_migrating(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    conn.execute(
        "UPDATE meta SET value='unrelated/root' WHERE key='schema_lineage'"
    )
    conn.commit()
    conn.close()

    rep = health_report(s, "mock")

    assert rep["ok"] is False
    assert "schema_lineage mismatch" in rep["db"]
    conn = dbm.connect(s.db_file)
    try:
        assert dbm.stored_schema_lineage(conn) == "unrelated/root"
    finally:
        conn.close()


def test_multi_theme_health_aggregates_and_reports_each_database(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    conn.execute("INSERT INTO raw_inbox(status,payload) VALUES ('error','base')")
    conn.commit()
    conn.close()
    manager = KnowledgeBaseManager(s)
    theme = manager.define_kb("추가 테마", knowledge_type="real")
    themed = manager.get_settings_for_kb(theme.id, s)
    conn = dbm.connect(themed.db_file)
    conn.execute("INSERT INTO raw_inbox(status,payload) VALUES ('failed','theme')")
    conn.commit()
    conn.close()

    rep = health_report(s, "mock")

    assert rep["ok"] is True
    assert [item["kb_id"] for item in rep["databases"]] == [0, 1]
    assert rep["attention"] == {"error": 1, "failed": 1}
    assert rep["degraded"] is True


def test_multi_theme_health_fails_when_one_database_is_stale(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    conn.close()
    manager = KnowledgeBaseManager(s)
    theme = manager.define_kb("오래된 테마", knowledge_type="real")
    themed = manager.get_settings_for_kb(theme.id, s)
    conn = dbm.connect(themed.db_file)
    conn.execute(
        "UPDATE meta SET value=? WHERE key='schema_version'",
        (str(dbm._RETIRED_SUPPORT_RECOVERY_TARGET),),
    )
    conn.commit()
    conn.close()

    rep = health_report(s, "mock")

    assert rep["ok"] is False
    assert any(d["ok"] is False for d in rep["databases"])
    assert any("schema_version mismatch" in d.get("db", "") for d in rep["databases"])


@pytest.mark.parametrize("failure", ["missing", "corrupt", "stale"])
def test_multi_theme_liveness_fails_for_each_database_fault(
    monkeypatch, tmp_path, failure
):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    conn.close()
    manager = KnowledgeBaseManager(s)
    theme = manager.define_kb("점검 대상", knowledge_type="real")
    themed = manager.get_settings_for_kb(theme.id, s)
    if failure == "missing":
        themed.db_file.unlink()
    elif failure == "corrupt":
        themed.db_file.write_bytes(b"not a sqlite database")
    else:
        conn = dbm.connect(themed.db_file)
        conn.execute(
            "UPDATE meta SET value=? WHERE key='schema_version'",
            (str(dbm._RETIRED_SUPPORT_RECOVERY_TARGET),),
        )
        conn.commit()
        conn.close()

    rep = liveness_report(s)

    assert rep["ok"] is False
    assert any(d["ok"] is False for d in rep["databases"])
    failed_details = [d.get("db", "") for d in rep["databases"] if not d["ok"]]
    if failure == "missing":
        assert any("missing" in detail for detail in failed_details)
    elif failure == "stale":
        assert any("schema_version mismatch" in detail for detail in failed_details)
    else:
        assert any("database" in detail.lower() for detail in failed_details)


def test_liveness_deduplicates_consolidated_db_and_reports_absent_extra_stores(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    conn.close()
    manager = KnowledgeBaseManager(s)
    theme = manager.define_kb("Second KB", knowledge_type="real")

    rep = liveness_report(s)

    assert rep["ok"] is True
    assert rep["kb_count"] == 2
    assert len(rep["databases"]) == 1
    assert rep["databases"][0]["kb_count"] == 2
    assert rep["databases"][0]["kb_ids"] == [0, theme.id]
    assert rep["schema_version"] == dbm.SCHEMA_VERSION
    assert rep["schema_lineage"] == dbm.SCHEMA_LINEAGE
    stores = {store["name"]: store for store in rep["stores"]}
    assert stores["h.db"]["present"] is True
    assert stores["h.db"]["schema_version"] == dbm.SCHEMA_VERSION
    assert stores["h.db"]["kb_count"] == 2
    assert stores["auth.db"]["present"] is False
    assert stores["auth.db"]["db"] == "not_initialized"
    assert stores["client.db"]["present"] is False
    assert stores["client.db"]["db"] == "not_initialized"
    assert not auth_db.auth_db_path(s.data_dir).exists()
    assert not client_db.client_db_path(s.db_file).exists()


def test_liveness_checks_present_auth_and_client_databases(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    conn.close()
    auth_db.connect_auth_db(auth_db.auth_db_path(s.data_dir)).close()
    client_db.connect_client_db(client_db.client_db_path(s.db_file)).close()

    rep = liveness_report(s)

    assert rep["ok"] is True
    stores = {store["name"]: store for store in rep["stores"]}
    assert stores["auth.db"]["present"] is True
    assert stores["auth.db"]["schema_version"] == auth_db.AUTH_DB_SCHEMA_VERSION
    assert stores["auth.db"]["db"] == "ok"
    assert stores["client.db"]["present"] is True
    assert stores["client.db"]["schema_version"] == client_db.CLIENT_SCHEMA_VERSION
    assert stores["client.db"]["schema_lineage"] == client_db.CLIENT_SCHEMA_LINEAGE
    assert stores["client.db"]["db"] == "ok"


@pytest.mark.parametrize("target_store,fault", [("auth.db", "stale"), ("auth.db", "corrupt"), ("client.db", "stale"), ("client.db", "corrupt")])
def test_liveness_fails_when_present_extra_store_is_stale_or_corrupt(monkeypatch, tmp_path, target_store, fault):
    s = _settings(monkeypatch, tmp_path)
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    conn.close()
    auth_path = auth_db.auth_db_path(s.data_dir)
    client_path = client_db.client_db_path(s.db_file)
    auth_db.connect_auth_db(auth_path).close()
    client_db.connect_client_db(client_path).close()

    if target_store == "auth.db":
        if fault == "corrupt":
            auth_path.write_bytes(b"corrupt")
        else:
            c = auth_db.connect_auth_db(auth_path)
            c.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
            c.commit()
            c.close()
    else:
        if fault == "corrupt":
            client_path.write_bytes(b"corrupt")
        else:
            c = client_db.connect_client_db(client_path)
            c.execute("UPDATE client_meta SET value='1' WHERE key='schema_version'")
            c.commit()
            c.close()

    rep = liveness_report(s)

    assert rep["ok"] is False
    assert target_store in rep["db"]
    stores = {store["name"]: store for store in rep["stores"]}
    assert stores[target_store]["ok"] is False
