"""Records of plugins: one ``claire.db`` ``server_settings`` row, key ``plugins`` (docs/implementation/INGESTION.md §2.2).

Value (JSON)::

    {"initialized_at": 1763500000.0,
     "auto_enable_new": false,
     "records": {"claire.youtube": {"enabled": true, "approved_digest": "sha256:…", "approved_revision": 1,
                                    "changed_at": 1763500000.0, "changed_by": 1}}}

Only this module reads and writes the key (store boundary R2). An absent row means that the plugin store has not started on this server yet (§11 item 1).
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, replace as dc_replace
from pathlib import Path
from typing import Any

SETTING_KEY = "plugins"
SUBMISSION_POLICIES: tuple[str, ...] = ("members", "admin_only", "off")
DEFAULT_SUBMISSION_POLICY = "members"


class PluginRecordError(RuntimeError):
    """The stored row is not valid JSON of the expected form. A defect of the data."""


@dataclass(frozen=True)
class PluginRecord:
    enabled: bool
    approved_digest: str | None
    approved_revision: int | None
    changed_at: float
    changed_by: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "approved_digest": self.approved_digest,
            "approved_revision": self.approved_revision,
            "changed_at": self.changed_at,
            "changed_by": self.changed_by,
        }


@dataclass(frozen=True)
class PluginRecords:
    initialized_at: float
    records: dict[str, PluginRecord]
    auto_enable_new: bool = False
    agent_adapter_submission_policy: str = DEFAULT_SUBMISSION_POLICY
    auto_review_submitted_adapters: bool = False
    auto_activate_reviewed_adapters: bool = False


def _validate_submission_policy(value: Any) -> str:
    if not isinstance(value, str) or value not in SUBMISSION_POLICIES:
        raise ValueError(f"agent_adapter_submission_policy must be one of {list(SUBMISSION_POLICIES)}, got {value!r}")
    return value


def _parse(raw: str) -> PluginRecords:
    try:
        data = json.loads(raw)
        records = {
            str(plugin_id): PluginRecord(
                enabled=bool(item["enabled"]),
                approved_digest=item.get("approved_digest"),
                approved_revision=item.get("approved_revision"),
                changed_at=float(item["changed_at"]),
                changed_by=item.get("changed_by"),
            )
            for plugin_id, item in data["records"].items()
        }
        raw_policy = data.get("agent_adapter_submission_policy", DEFAULT_SUBMISSION_POLICY)
        policy = DEFAULT_SUBMISSION_POLICY if raw_policy is None else _validate_submission_policy(raw_policy)
        return PluginRecords(
            initialized_at=float(data["initialized_at"]),
            records=records,
            auto_enable_new=bool(data.get("auto_enable_new", False)),
            agent_adapter_submission_policy=policy,
            auto_review_submitted_adapters=bool(data.get("auto_review_submitted_adapters", False)),
            auto_activate_reviewed_adapters=bool(data.get("auto_activate_reviewed_adapters", False)),
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PluginRecordError(f"server_settings.{SETTING_KEY} is not valid: {exc}") from exc


def _dump(records: PluginRecords) -> str:
    policy = _validate_submission_policy(records.agent_adapter_submission_policy)
    return json.dumps(
        {
            "initialized_at": records.initialized_at,
            "auto_enable_new": bool(records.auto_enable_new),
            "agent_adapter_submission_policy": policy,
            "auto_review_submitted_adapters": bool(records.auto_review_submitted_adapters),
            "auto_activate_reviewed_adapters": bool(records.auto_activate_reviewed_adapters),
            "records": {k: v.to_dict() for k, v in sorted(records.records.items())},
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def read_records(conn: sqlite3.Connection) -> PluginRecords | None:
    row = conn.execute("SELECT value FROM server_settings WHERE key=?", (SETTING_KEY,)).fetchone()
    return None if row is None else _parse(str(row[0]))


def read_records_file(db_file: Path) -> PluginRecords | None:
    """Read from the file without a change to it. ``None`` when the file, the table, or the row is absent."""
    if not Path(db_file).is_file():
        return None
    from .db import connect_existing

    conn = connect_existing(db_file, readonly=True)
    try:
        return read_records(conn)
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()


def _write(conn: sqlite3.Connection, records: PluginRecords, *, updated_by: int | None, now: float) -> None:
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (SETTING_KEY, _dump(records), now, updated_by),
    )


def initialize(conn: sqlite3.Connection, project_plugins: list[tuple[str, int, str]], *, now: float | None = None) -> int | None:
    """First start of the plugin store (O7, §11 item 1).

    When the row is absent, write it with ``auto_enable_new=True`` and an ``enabled`` record for each project plugin ``(id, revision, digest)``, and return the count. When the row exists, change nothing and return ``None``. One transaction.
    """
    ts = time.time() if now is None else now
    conn.execute("BEGIN IMMEDIATE")
    try:
        if read_records(conn) is not None:
            conn.execute("COMMIT")
            return None
        records = {
            plugin_id: PluginRecord(enabled=True, approved_digest=digest, approved_revision=revision, changed_at=ts, changed_by=None)
            for plugin_id, revision, digest in project_plugins
        }
        _write(conn, PluginRecords(initialized_at=ts, records=records, auto_enable_new=True), updated_by=None, now=ts)
        conn.execute("COMMIT")
        return len(records)
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def switch(
    conn: sqlite3.Connection,
    plugin_id: str,
    *,
    enabled: bool,
    digest: str | None,
    revision: int | None,
    replace: tuple[str, ...] = (),
    changed_by: int | None,
    now: float | None = None,
) -> PluginRecords:
    """Switch one plugin on or off, and switch the plugins of ``replace`` off, in one transaction (§10.2).

    The caller checks the states and the overlap before the call. The row must exist (the plugin store has started).
    """
    ts = time.time() if now is None else now
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = read_records(conn)
        if current is None:
            raise PluginRecordError("the plugin store has not started on this server")
        records = dict(current.records)
        for other in replace:
            old = records.get(other)
            records[other] = PluginRecord(
                enabled=False,
                approved_digest=old.approved_digest if old else None,
                approved_revision=old.approved_revision if old else None,
                changed_at=ts,
                changed_by=changed_by,
            )
        old = records.get(plugin_id)
        records[plugin_id] = PluginRecord(
            enabled=enabled,
            approved_digest=digest if enabled else (old.approved_digest if old else None),
            approved_revision=revision if enabled else (old.approved_revision if old else None),
            changed_at=ts,
            changed_by=changed_by,
        )
        result = dc_replace(current, records=records)
        _write(conn, result, updated_by=changed_by, now=ts)
        conn.execute("COMMIT")
        return result
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def set_auto_enable_new(
    conn: sqlite3.Connection,
    enabled: bool,
    *,
    changed_by: int | None,
    now: float | None = None,
) -> PluginRecords:
    """Set whether newly discovered valid non-overlapping ingest plugins are enabled automatically."""
    ts = time.time() if now is None else now
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = read_records(conn)
        if current is None:
            raise PluginRecordError("the plugin store has not started on this server")
        result = dc_replace(current, auto_enable_new=bool(enabled))
        _write(conn, result, updated_by=changed_by, now=ts)
        conn.execute("COMMIT")
        return result
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def set_submission_policies(
    conn: sqlite3.Connection,
    *,
    submission_policy: str | None = None,
    auto_review: bool | None = None,
    auto_activate: bool | None = None,
    changed_by: int | None,
    now: float | None = None,
) -> PluginRecords:
    """Update one or more agent-submitted adapter policy settings in one transaction."""
    validated_policy = _validate_submission_policy(submission_policy) if submission_policy is not None else None
    ts = time.time() if now is None else now
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = read_records(conn)
        if current is None:
            raise PluginRecordError("the plugin store has not started on this server")
        result = dc_replace(
            current,
            agent_adapter_submission_policy=validated_policy if validated_policy is not None else current.agent_adapter_submission_policy,
            auto_review_submitted_adapters=bool(auto_review) if auto_review is not None else current.auto_review_submitted_adapters,
            auto_activate_reviewed_adapters=bool(auto_activate) if auto_activate is not None else current.auto_activate_reviewed_adapters,
        )
        _write(conn, result, updated_by=changed_by, now=ts)
        conn.execute("COMMIT")
        return result
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def auto_enable_new_plugins(
    conn: sqlite3.Connection,
    candidates: list[tuple[str, int, str]],
    *,
    now: float | None = None,
) -> list[str]:
    """Enable each candidate ``(plugin_id, revision, digest)`` that has no record yet when ``auto_enable_new`` is on."""
    ts = time.time() if now is None else now
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = read_records(conn)
        if current is None or not current.auto_enable_new:
            conn.execute("COMMIT")
            return []
        records = dict(current.records)
        enabled_ids: list[str] = []
        for plugin_id, revision, digest in candidates:
            if plugin_id in records:
                continue
            records[plugin_id] = PluginRecord(
                enabled=True,
                approved_digest=digest,
                approved_revision=revision,
                changed_at=ts,
                changed_by=None,
            )
            enabled_ids.append(plugin_id)
        if enabled_ids:
            _write(conn, dc_replace(current, records=records), updated_by=None, now=ts)
        conn.execute("COMMIT")
        return enabled_ids
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def delete_record(conn: sqlite3.Connection, plugin_id: str, *, changed_by: int | None, now: float | None = None) -> bool:
    """Remove the record of one plugin. Return ``False`` when it has no record."""
    ts = time.time() if now is None else now
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = read_records(conn)
        if current is None or plugin_id not in current.records:
            conn.execute("COMMIT")
            return False
        records = {k: v for k, v in current.records.items() if k != plugin_id}
        _write(conn, dc_replace(current, records=records), updated_by=changed_by, now=ts)
        conn.execute("COMMIT")
        return True
    except BaseException:
        conn.execute("ROLLBACK")
        raise
