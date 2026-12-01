"""The log directory (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8).

One directory for all logs, outside the data directory. ``CLAIRE_LOG_DIR`` gives it to the Claire processes (Compose: ``/app/logs``).
Each component writes its own subdirectory. Each writer starts a new file at 00:00 UTC; the old file gets the date: ``<name>.log.<YYYY-MM-DD>``.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

__all__ = ["LOG_SUBDIRS", "DATED_LOG_RE", "claire_log_dir", "dated_log_date", "dated_log_files"]

# The subdirectories of the log directory and their writers: Python services, Fedify sidecar, edge (nginx), Rauthy.
LOG_SUBDIRS: tuple[str, ...] = ("claire", "fedify", "edge", "rauthy")

# A file of an earlier UTC day: ``api.log.2026-11-30``, also ``rauthy.log.2026-11-30.gz``.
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
