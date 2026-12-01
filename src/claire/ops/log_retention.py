"""Retention of the log files (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8 "Retention (TD13)").

The server setting ``log_retention_days`` (``server_settings`` of ``claire.db``) is a whole number, 0 or more. ``0`` means no limit.
The ``api`` service runs ``run_scheduler``: at its start and one time each day, it removes each dated file of the four subdirectories of the log directory whose date is more than ``log_retention_days`` days before the current UTC date.
A file without a date in its name (the current file of each writer) is never removed.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from ..core.log_paths import LOG_SUBDIRS, dated_log_date

__all__ = [
    "LOG_RETENTION_DAYS_INITIAL",
    "LOG_RETENTION_DAYS_KEY",
    "LOG_RETENTION_RUN_INTERVAL",
    "InvalidLogRetentionDays",
    "parse_log_retention_days",
    "read_log_retention_days",
    "remove_old_log_files",
    "run_log_retention",
    "run_scheduler",
    "write_log_retention_days",
]

log = logging.getLogger(__name__)

# The key in ``server_settings``.
LOG_RETENTION_DAYS_KEY = "log_retention_days"
# The value that schema step v62 writes when the key is absent (owner decision TD13). The code reads only the stored value.
LOG_RETENTION_DAYS_INITIAL = 92
# The time between two runs of the scheduler: one day.
LOG_RETENTION_RUN_INTERVAL = 24 * 3600


class InvalidLogRetentionDays(ValueError):
    """The value is not a whole number of 0 or more."""


def parse_log_retention_days(value: Any) -> int:
    """Accept only a whole number of 0 or more (a JSON integer, not a boolean, not a text). Else raise ``InvalidLogRetentionDays``."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InvalidLogRetentionDays("log_retention_days must be a whole number, 0 or more")
    return value


def read_log_retention_days(conn: sqlite3.Connection) -> int | None:
    """The stored value. ``None`` when the row is absent. A stored text that is not a whole number of 0 or more raises ``InvalidLogRetentionDays``."""
    row = conn.execute("SELECT value FROM server_settings WHERE key=?", (LOG_RETENTION_DAYS_KEY,)).fetchone()
    if row is None:
        return None
    text = str(row[0]).strip()
    if not text.isdecimal():
        raise InvalidLogRetentionDays(f"server_settings.{LOG_RETENTION_DAYS_KEY} is not a whole number of 0 or more: {text!r}")
    return int(text)


def write_log_retention_days(conn: sqlite3.Connection, days: int, *, updated_by: int | None) -> int:
    """Store the value and return it. The value must be a whole number of 0 or more."""
    value = parse_log_retention_days(days)
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (LOG_RETENTION_DAYS_KEY, str(value), time.time(), updated_by),
    )
    conn.commit()
    return value


def remove_old_log_files(log_dir: Path, retention_days: int, today: date) -> int:
    """Remove each dated file of the four subdirectories whose date is more than ``retention_days`` days before ``today`` (a UTC date). Return the number of removed files.

    ``retention_days`` 0 removes nothing. A file without a date in its name stays. A file that cannot be removed stays and gets a warning.
    """
    days = parse_log_retention_days(retention_days)
    if days == 0:
        return 0
    removed = 0
    for subdir in LOG_SUBDIRS:
        directory = Path(log_dir) / subdir
        if not directory.is_dir():
            continue
        for item in directory.iterdir():
            day = dated_log_date(item)
            if day is None or not item.is_file():
                continue
            if (today - day).days <= days:
                continue
            try:
                item.unlink()
            except FileNotFoundError:
                continue
            except OSError as exc:
                log.warning("log retention: cannot remove %s: %s", item, type(exc).__name__)
                continue
            removed += 1
    return removed


def run_log_retention(settings: Any, *, today: date | None = None) -> int | None:
    """One run with the stored setting and the log directory of ``settings``. Write one log line. Return the number of removed files, or ``None`` when the run removed nothing because of its state (no log directory, no valid setting)."""
    log_dir = settings.log_dir
    if log_dir is None:
        log.info("log retention: no log directory (CLAIRE_LOG_DIR is not set); no file removed")
        return None
    from ..store import db as dbm

    conn = dbm.connect_existing(Path(settings.db_file), readonly=True)
    try:
        try:
            days = read_log_retention_days(conn)
        except InvalidLogRetentionDays as exc:
            log.warning("log retention: %s; no file removed", exc)
            return None
    finally:
        conn.close()
    if days is None:
        log.warning("log retention: server setting %s is absent; no file removed", LOG_RETENTION_DAYS_KEY)
        return None
    if days == 0:
        log.info("log retention: %s is 0 (no limit); no file removed", LOG_RETENTION_DAYS_KEY)
        return 0
    current = today if today is not None else datetime.now(timezone.utc).date()
    removed = remove_old_log_files(Path(log_dir), days, current)
    log.info("log retention: removed %d dated log file(s) older than %d day(s) before %s (UTC)", removed, days, current.isoformat())
    return removed


async def run_scheduler(settings: Any) -> None:
    """Run ``run_log_retention`` at the start of the ``api`` service and then one time each day. Cancel the task to stop."""
    while True:
        try:
            await asyncio.to_thread(run_log_retention, settings)
        except Exception as exc:  # noqa: BLE001
            log.warning("log retention run failed: %s", type(exc).__name__)
        await asyncio.sleep(LOG_RETENTION_RUN_INTERVAL)
