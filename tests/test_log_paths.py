"""Tests for shared log directory paths and daily UTC log rotation."""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from claire.core.log_paths import LOG_SUBDIRS, claire_log_dir, daily_log_handler, dated_log_date, dated_log_files, is_daily_log_handler, roll_daily_file
from ops import cb_manuscript


def test_log_subdirs_include_media_and_match_cb_manuscript() -> None:
    assert LOG_SUBDIRS == ("claire", "fedify", "edge", "media")
    assert cb_manuscript.LOG_SUBDIRS == LOG_SUBDIRS


def test_claire_log_dir_and_dated_log_helpers(tmp_path: Path) -> None:
    assert claire_log_dir(None) is None
    assert claire_log_dir(tmp_path) == tmp_path / "claire"

    media_dir = tmp_path / "media"
    media_dir.mkdir()
    old = media_dir / "media.log.2026-12-01"
    newer = media_dir / "media.log.2026-12-05.gz"
    current = media_dir / "media.log"
    old.write_text("old\n", encoding="utf-8")
    newer.write_bytes(b"gz")
    current.write_text("cur\n", encoding="utf-8")

    assert dated_log_date(current) is None
    assert dated_log_date(old) == datetime(2026, 12, 1, tzinfo=timezone.utc).date()
    assert dated_log_date(newer) == datetime(2026, 12, 5, tzinfo=timezone.utc).date()
    assert dated_log_files(media_dir, "media.log") == [newer, old]


def test_daily_log_handler_and_roll_daily_file(tmp_path: Path) -> None:
    path = tmp_path / "media" / "media.log"
    handler = daily_log_handler(path)
    try:
        assert is_daily_log_handler(handler, path)
        record = logging.LogRecord("media.daemon", logging.INFO, __file__, 1, "started", None, None)
        record.created = datetime(2026, 12, 8, 23, 59, 0, 500000, tzinfo=timezone.utc).timestamp()
        handler.handle(record)
    finally:
        handler.close()
    assert path.read_text(encoding="utf-8") == "2026-12-08T23:59:00.500Z INFO  [media.daemon] started\n"

    yesterday = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc).timestamp()
    os.utime(path, (yesterday, yesterday))
    now = datetime(2026, 12, 8, 0, 5, tzinfo=timezone.utc).timestamp()
    roll_daily_file(path, now)
    assert not path.exists()
    assert (tmp_path / "media" / "media.log.2026-12-07").is_file()
    assert time.time() > 0
