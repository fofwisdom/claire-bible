"""Schema v63 and the store of the alias correction (ALIAS_CORRECTION_DESIGN.md Sections 11.3, 12.1, 15): migration from v62, tables, the unique open case, cascades, and the settings ranges."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from claire.ontology.base import Entity
from claire.store import accounts as accounts_store
from claire.store import alias_correction as store
from claire.store import db as dbm

TABLES = ("alias_correction_cases", "alias_correction_queries", "alias_correction_verdicts", "alias_correction_actions", "alias_exclusions", "alias_correction_sweeps")

def _entity(conn: sqlite3.Connection, entity_id: str) -> Entity:
    ent = dbm.get_entity(conn, entity_id, kb_id=dbm.ANY_KB)
    assert ent is not None
    return ent


def _case_row(conn: sqlite3.Connection, case_id: int) -> dict:
    case = store.get_case(conn, case_id)
    assert case is not None
    return case


def _action_row(conn: sqlite3.Connection, action_id: int) -> dict:
    action = store.get_action(conn, action_id)
    assert action is not None
    return action



def _db(path: Path) -> sqlite3.Connection:
    conn = dbm.connect(path)
    dbm.init_db(conn)
    return conn


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _case(conn: sqlite3.Connection, entity_id: str = "ent_x", norm: str = "vmware", *, kb_id: int = 0) -> int | None:
    return store.create_case(conn, kb_id=kb_id, entity_id=entity_id, alias="VMware", norm_alias=norm, alias_present=True, case_class="name_collision", other_ids=["ent_y"], detector_version="t")


def test_a_v62_database_gets_the_tables_and_the_initial_settings_and_keeps_its_data(tmp_path: Path) -> None:
    path = tmp_path / "claire.db"
    conn = _db(path)
    ent = Entity(type="Org", name="Broadcom", aliases=["VMware"], sources=["d0"])
    dbm.upsert_entity(conn, ent)
    # The state of version 62: no table, no setting, and the old version number. A stored value of a setting must stay.
    conn.execute("DROP TRIGGER alias_correction_entity_deleted")
    for table in ("alias_exclusions", "alias_correction_actions", "alias_correction_verdicts", "alias_correction_queries", "alias_correction_sweeps", "alias_correction_cases"):
        conn.execute(f"DROP TABLE {table}")
    conn.execute("DELETE FROM server_settings WHERE key LIKE 'alias_correction.%'")
    conn.execute("INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES ('alias_correction.required_streak.move', '25', 0, NULL)")
    conn.execute("UPDATE meta SET value='62' WHERE key='schema_version'")
    conn.commit()
    conn.close()

    conn = _db(path)
    assert dbm.stored_schema_version(conn) == dbm.SCHEMA_VERSION >= 64
    assert set(TABLES) <= _tables(conn)
    settings = store.read_settings(conn)
    assert settings[store.KEY_SWEEP_ENABLED] is False
    assert settings[store.KEY_SWEEP_INTERVAL_HOURS] == 24
    assert settings["alias_correction.role.remove"] == settings["alias_correction.role.move"] == "propose"
    assert settings["alias_correction.required_streak.remove"] == 10
    assert settings["alias_correction.required_streak.move"] == 25
    for key in (*store.THRESHOLD_KEYS, *store.RUN_CAP_KEYS):
        assert settings[key] is None
    got = _entity(conn, ent.id)
    assert got is not None and got.aliases == ["VMware"]
    conn.close()


def test_one_open_case_for_each_alias_and_a_closed_case_allows_a_new_one(tmp_path: Path) -> None:
    conn = _db(tmp_path / "claire.db")
    first = _case(conn)
    assert first is not None
    assert _case(conn) is None
    store.set_case_status(conn, first, "engine_error:timeout")
    assert _case(conn) is None
    store.set_case_status(conn, first, "stale")
    second = _case(conn)
    assert second is not None and second != first
    open_case = store.open_case_for(conn, kb_id=0, entity_id="ent_x", norm_alias="vmware")
    assert open_case is not None and open_case["id"] == second
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE alias_correction_cases SET status='unknown' WHERE id=?", (second,))


def test_the_entity_delete_removes_its_exclusions_and_an_upsert_does_not(tmp_path: Path) -> None:
    conn = _db(tmp_path / "claire.db")
    ent = Entity(type="Org", name="Broadcom", sources=["d0"])
    dbm.upsert_entity(conn, ent)
    case_id = _case(conn, ent.id)
    assert case_id is not None
    store.add_exclusion(conn, kb_id=0, entity_id=ent.id, norm_alias="vmware", alias="VMware", action_id=None)
    conn.commit()
    # upsert_entity writes with INSERT OR REPLACE: the exclusion must stay.
    ent.observations.append("a vendor")
    dbm.upsert_entity(conn, ent)
    assert store.excluded_norms(conn, 0, ent.id) == {"vmware"}
    conn.execute("DELETE FROM entities WHERE id=?", (ent.id,))
    conn.commit()
    assert store.excluded_norms(conn, 0, ent.id) == set()
    assert _case_row(conn, case_id)["status"] == "stale"


def test_the_v63_step_replaces_an_old_form_of_the_delete_trigger_and_the_trigger_uses_the_index(tmp_path: Path) -> None:
    path = tmp_path / "claire.db"
    conn = _db(path)
    # The first form of the trigger in a development database of v63: no kb_id condition.
    conn.execute("DROP TRIGGER alias_correction_entity_deleted")
    conn.execute("CREATE TRIGGER alias_correction_entity_deleted AFTER DELETE ON entities BEGIN DELETE FROM alias_exclusions WHERE entity_id = OLD.id; END")
    conn.commit()
    conn.close()
    conn = _db(path)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='alias_correction_entity_deleted'").fetchone()[0]
    assert "kb_id = OLD.kb_id AND entity_id = OLD.id" in sql and "alias_correction_cases" in sql
    # The condition of the trigger starts with kb_id: an index search, not a scan of all cases.
    plan = " ".join(str(r[-1]) for r in conn.execute("EXPLAIN QUERY PLAN UPDATE alias_correction_cases SET status = 'stale' WHERE kb_id = 0 AND entity_id = 'x' AND (status IN ('open', 'asked', 'proposed') OR substr(status, 1, 13) = 'engine_error:')"))
    assert "USING INDEX idx_alias_correction_cases_" in plan and "SCAN alias_correction_cases" not in plan
    conn.close()


def test_the_purge_of_a_knowledge_base_and_a_removed_account_remove_their_rows(tmp_path: Path) -> None:
    conn = _db(tmp_path / "claire.db")
    conn.execute("INSERT INTO knowledge_bases (id, seq, label, created_at, updated_at) VALUES (5, 5, 'kb5', 0, 0)")
    case_id = _case(conn, kb_id=5)
    assert case_id is not None
    action_id = store.insert_action(conn, case_id=case_id, kb_id=5, action="remove_alias", entity_id="ent_x", target_entity_id=None, alias="VMware", before={}, after={}, actor="account:1")
    store.add_exclusion(conn, kb_id=5, entity_id="ent_x", norm_alias="vmware", alias="VMware", action_id=action_id)
    store.set_verdict(conn, case_id=case_id, account_id=7, verdict="apply", action="remove_alias")
    store.set_verdict(conn, case_id=case_id, account_id=8, verdict="unsure")
    store.insert_query(conn, case_id=case_id, engine="gemini-decisions", model="m", status="ok", answers={"a": 1}, input_tokens=10, latency_ms=1.0, sweep_id=None)
    conn.commit()

    accounts_store._gc_account_disk_artifacts(conn, 7, data_dir=tmp_path)
    assert [v["account_id"] for v in store.verdicts_of_case(conn, case_id)] == [8]

    conn.execute("DELETE FROM knowledge_bases WHERE id=5")
    conn.commit()
    for table in ("alias_correction_cases", "alias_correction_actions", "alias_exclusions", "alias_correction_verdicts", "alias_correction_queries"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table


def test_actions_exclusions_and_sweeps_round_trip(tmp_path: Path) -> None:
    conn = _db(tmp_path / "claire.db")
    case_id = _case(conn)
    assert case_id is not None
    action_id = store.insert_action(conn, case_id=case_id, kb_id=0, action="move_alias", entity_id="ent_x", target_entity_id="ent_y", alias="VMware", before={"aliases": {"ent_x": ["VMware"]}}, after={"aliases": {"ent_x": []}}, actor="engine:auto")
    store.add_exclusion(conn, kb_id=0, entity_id="ent_x", norm_alias="vmware", alias="VMware", action_id=action_id)
    with pytest.raises(sqlite3.IntegrityError):
        store.add_exclusion(conn, kb_id=0, entity_id="ent_x", norm_alias="vmware", alias="vmware", action_id=None)
    row = _action_row(conn, action_id)
    assert row["before"] == {"aliases": {"ent_x": ["VMware"]}} and row["actor"] == "engine:auto"
    assert store.remove_exclusion(conn, kb_id=0, entity_id="ent_x", norm_alias="vmware", action_id=action_id + 1) == 0
    assert store.remove_exclusion(conn, kb_id=0, entity_id="ent_x", norm_alias="vmware", action_id=action_id) == 1
    store.mark_action_rolled_back(conn, action_id, by="account:1")
    assert _action_row(conn, action_id)["rolled_back_by"] == "account:1"
    sweep = store.start_sweep(conn, trigger="cli", kb_scope="all")
    store.finish_sweep(conn, sweep, cases_asked=2, requests=2, input_tokens=600, errors=0, auto_applied=0)
    last = store.last_sweep(conn)
    assert last is not None and last["id"] == sweep and last["trigger"] == "cli" and last["input_tokens"] == 600
    with pytest.raises(ValueError):
        store.set_verdict(conn, case_id=case_id, account_id=1, verdict="apply", note="x" * 501)


def test_settings_check_the_ranges_and_a_missing_threshold_reads_as_none(tmp_path: Path) -> None:
    conn = _db(tmp_path / "claire.db")
    assert store.read_settings(conn)["alias_correction.t_keep"] is None
    assert store.write_setting(conn, "alias_correction.t_keep", 0.9, updated_by=1) == 0.9
    assert store.write_setting(conn, store.KEY_SWEEP_ENABLED, True, updated_by=1) is True
    assert store.write_setting(conn, "alias_correction.run_cap.remove", 0, updated_by=1) == 0
    settings = store.read_settings(conn)
    assert settings["alias_correction.t_keep"] == 0.9 and settings[store.KEY_SWEEP_ENABLED] is True and settings["alias_correction.run_cap.remove"] == 0
    for key, value in (("alias_correction.t_keep", 1.5), ("alias_correction.required_streak.remove", 0), ("alias_correction.required_streak.move", 1001), ("alias_correction.role.move", "always"), (store.KEY_SWEEP_INTERVAL_HOURS, "abc"), ("alias_correction.unknown", 1)):
        with pytest.raises(store.InvalidAliasCorrectionSetting):
            store.write_setting(conn, key, value, updated_by=1)
    with pytest.raises(store.InvalidAliasCorrectionSetting):
        store.write_setting(conn, "alias_correction.required_streak.move", None, updated_by=1)
    assert store.write_setting(conn, "alias_correction.t_keep", None, updated_by=1) is None
    assert store.read_settings(conn)["alias_correction.t_keep"] is None
    conn.execute("UPDATE server_settings SET value='-3' WHERE key='alias_correction.required_streak.remove'")
    with pytest.raises(store.InvalidAliasCorrectionSetting):
        store.read_settings(conn)
