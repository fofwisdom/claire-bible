"""The log directory (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8).

One directory for all logs, outside the data directory. ``CLAIRE_LOG_DIR`` gives it to the Claire processes (Compose: ``/app/logs``).
Each component writes its own subdirectory. Each writer starts a new file at 00:00 UTC; the old file gets the date: ``<name>.log.<YYYY-MM-DD>``.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from .timefmt import UtcFormatter

__all__ = ["LOG_SUBDIRS", "DATED_LOG_RE", "claire_log_dir", "daily_log_handler", "dated_log_date", "dated_log_files", "is_daily_log_handler", "roll_daily_file"]

# The subdirectories of the log directory and their writers: Python services, Fedify sidecar, edge (nginx), and media daemon.
LOG_SUBDIRS: tuple[str, ...] = ("claire", "fedify", "edge", "media")

# A file of an earlier UTC day: ``api.log.2026-11-30``, also ``error.log.2026-11-30.gz``.
DATED_LOG_RE = re.compile(r"^(?P<base>.+)\.(?P<date>\d{4}-\d{2}-\d{2})(?:\.gz)?$")


def claire_log_dir(log_dir: Path | None) -> Path | None:
    """The subdirectory of the Python services, or ``None`` when the process has no log directory."""
    return None if log_dir is None else Path(log_dir) / "claire"


def dated_log_date(path: Path) -> date | None:
    """The UTC day in the name of a dated log file, else ``None`` (a current file has no date)."""
    match = DATED_LOG_RE.match(path.name)
    if match is None:
        return None
    try:
        return date.fromisoformat(match.group("date"))
    except ValueError:
        return None


def dated_log_files(directory: Path, base_name: str) -> list[Path]:
    """The dated files of one current file (``base_name`` such as ``api.log``), newest first."""
    if not directory.is_dir():
        return []
    found: list[tuple[date, Path]] = []
    for item in directory.iterdir():
        match = DATED_LOG_RE.match(item.name)
        if match is None or match.group("base") != base_name or not item.is_file():
            continue
        day = dated_log_date(item)
        if day is not None:
            found.append((day, item))
    found.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in found]


def daily_log_handler(path: Path) -> TimedRotatingFileHandler:
    """A file handler with ``UtcFormatter`` that starts a new file at 00:00 UTC. The old file gets the date of its day: ``api.log.2026-11-30``.

    The handler removes no file: the retention of the server administrator removes the old files. It makes the parent directory.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = TimedRotatingFileHandler(str(path), when="midnight", utc=True, backupCount=0, encoding="utf-8")
    handler.setFormatter(UtcFormatter())
    return handler


def is_daily_log_handler(handler: logging.Handler, path: Path) -> bool:
    """True when ``handler`` is a daily handler of ``path``."""
    base = getattr(handler, "baseFilename", None)
    return isinstance(handler, TimedRotatingFileHandler) and bool(base) and Path(str(base)).resolve() == path.resolve()


def roll_daily_file(path: Path, now: float) -> None:
    """Give the date of its last write to a file that a writer did not write on the UTC day of ``now``: ``host-api.log`` becomes ``host-api.log.2026-11-30``.

    For writers that open the file for each record (host records, stall record). When the dated name exists, the file stays (the same rule as ``TimedRotatingFileHandler``).
    """
    try:
        modified = path.stat().st_mtime
    except OSError:
        return
    day = datetime.fromtimestamp(modified, tz=timezone.utc).date()
    if day >= datetime.fromtimestamp(now, tz=timezone.utc).date():
        return
    target = path.with_name(f"{path.name}.{day.isoformat()}")
    if target.exists():
        return
    os.replace(path, target)
