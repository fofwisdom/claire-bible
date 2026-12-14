"""The log files of the Python services and their collection (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md TL1, TL4, TL7).

I/O tests: the line form of each file handler with a clock of another zone, the daily change of a file at 00:00 UTC, the collection of the four subdirectories of the log directory, and the readers of the manifest times.
"""

from __future__ import annotations

import io
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import pytest

from claire.core.config import get_settings
from claire.core.log_paths import daily_log_handler
from claire.core.timefmt import parse_instant, utc_text
from claire.ops import loop_runtime
from claire.ops.graph_bundle import GraphBundleInfo
from claire.ops.support_bundle import SupportBundleInfo, collect_log_files
from claire.telegram.bot import _TELEGRAM_LOG_LOGGER_NAMES, setup_telegram_logging

TR3_LINE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z ")


@pytest.fixture
def seoul_clock() -> Iterator[None]:
    """The process clock is Asia/Seoul (UTC+09:00) for the test."""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Seoul"
    time.tzset()
    assert time.localtime().tm_gmtoff == 9 * 3600
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


def _remove_handlers(logger_names: tuple[str, ...], path: Path) -> None:
    for name in logger_names:
        target = logging.getLogger(name)
        for handler in list(target.handlers):
            if Path(str(getattr(handler, "baseFilename", ""))).resolve() == path.resolve():
                target.removeHandler(handler)
                handler.close()


def _assert_utc_line(line: str, before: float, after: float) -> None:
    assert TR3_LINE.match(line), line
    at = parse_instant(line.split(" ", 1)[0])
    assert before - 0.001 <= at <= after + 0.001


def test_daily_handler_writes_the_utc_instant_with_a_seoul_clock(tmp_path: Path, seoul_clock: None) -> None:
    path = tmp_path / "claire" / "api.log"
    handler = daily_log_handler(path)
    try:
        record = logging.LogRecord("uvicorn.error", logging.INFO, __file__, 1, "Uvicorn running", None, None)
        record.created = datetime(2026, 11, 30, 13, 4, 33, 215000, tzinfo=timezone.utc).timestamp()
        handler.handle(record)
    finally:
        handler.close()
    assert path.read_text(encoding="utf-8") == "2026-11-30T13:04:33.215Z INFO  [uvicorn.error] Uvicorn running\n"


def test_telegram_log_lines_have_the_utc_instant_with_a_seoul_clock(tmp_path: Path, seoul_clock: None) -> None:
    log_file = setup_telegram_logging(tmp_path)
    assert log_file == tmp_path / "claire" / "telegram.log"
    try:
        before = time.time()
        logging.getLogger("claire.telegram").info("tl1-telegram-line")
        after = time.time()
    finally:
        _remove_handlers(_TELEGRAM_LOG_LOGGER_NAMES, log_file)
    (line,) = [item for item in log_file.read_text(encoding="utf-8").splitlines() if "tl1-telegram-line" in item]
    _assert_utc_line(line, before, after)
    assert line.endswith(" INFO  [claire.telegram] tl1-telegram-line")


def test_loop_log_lines_have_the_utc_instant_with_a_seoul_clock(tmp_path: Path, seoul_clock: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    monkeypatch.setattr(loop_runtime, "LoopRecorder", lambda *args, **kwargs: None)
    monkeypatch.setattr("claire.ops.host_runtime.start_host_recorder", lambda *args, **kwargs: None)
    monkeypatch.setenv("CLAIRE_LOG_DIR", str(tmp_path / "log"))
    get_settings.cache_clear()
    path = loop_runtime.loop_log_path(tmp_path / "log", "tl1")
    try:
        loop_runtime.start_loop(tmp_path, "tl1", interval=60)
        before = time.time()
        print("[tl1] one cycle", flush=True)
        after = time.time()
    finally:
        get_settings.cache_clear()
        _remove_handlers(("claire.loop.tl1",), path)
    (line,) = path.read_text(encoding="utf-8").splitlines()
    _assert_utc_line(line, before, after)
    assert line.endswith(" INFO  [claire.loop.tl1] [tl1] one cycle")


def test_loop_without_a_log_directory_writes_no_log_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loop_runtime, "LoopRecorder", lambda *args, **kwargs: None)
    monkeypatch.setenv("CLAIRE_LOG_DIR", "")
    get_settings.cache_clear()
    try:
        assert get_settings().log_dir is None
        loop_runtime.start_loop(tmp_path, "tl1-none", interval=60)
    finally:
        get_settings.cache_clear()
    assert not logging.getLogger("claire.loop.tl1-none").handlers
    assert not (tmp_path / "logs").exists() and not (tmp_path / "claire").exists()


def test_daily_handler_changes_the_file_at_utc_midnight(tmp_path: Path, seoul_clock: None) -> None:
    path = tmp_path / "claire" / "api.log"
    handler = daily_log_handler(path)
    try:
        # 20:00 UTC is 05:00 of the next day in Seoul: the change is at 00:00 UTC, not at 00:00 of the process clock.
        fixed = int(datetime(2026, 11, 29, 20, 0, tzinfo=timezone.utc).timestamp())
        assert handler.computeRollover(fixed) == datetime(2026, 11, 30, 0, 0, tzinfo=timezone.utc).timestamp()
        handler.handle(logging.LogRecord("claire.api", logging.INFO, __file__, 1, "line of the old day", None, None))
        handler.rolloverAt = handler.computeRollover(fixed)
        handler.handle(logging.LogRecord("claire.api", logging.INFO, __file__, 1, "line of the new day", None, None))
    finally:
        handler.close()
    dated = tmp_path / "claire" / "api.log.2026-11-29"
    assert "line of the old day" in dated.read_text(encoding="utf-8")
    assert "line of the new day" in path.read_text(encoding="utf-8") and "old day" not in path.read_text(encoding="utf-8")
    assert sorted(item.name for item in path.parent.iterdir()) == ["api.log", "api.log.2026-11-29"]


def _lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


def test_bundle_collects_the_three_subdirectories(tmp_path: Path) -> None:
    log_dir = tmp_path / "log"
    _lines(log_dir / "claire" / "api.log", ["api current 1", "api current 2"])
    _lines(log_dir / "claire" / "api.log.2026-11-29", ["api old 1", "api old 2", "api old 3"])
    _lines(log_dir / "claire" / "api.log.2026-11-28", ["api older day"])
    # The second line is an old line that a log filter did not scrub: the Bot API file URL has the bot token with the colon in URL encoding.
    _lines(log_dir / "claire" / "telegram.log", ["GET https://x.example/a?token=tl7-secret-token&x=1", "GET https://api.telegram.org/file/bot123456789%3ATl7BotTokenSecretPart0123456789abc/documents/file_1.pdf"])
    _lines(log_dir / "claire" / "recover-loop.log.2026-11-29", ["loop of a stopped service"])
    _lines(log_dir / "fedify" / "fedify.log", ["\x1b[2m2026-11-30T13:00:00.000Z\x1b[0m WARN  [fedify.sidecar] sidecar line"])
    (log_dir / "fedify" / "fedify.log.2026-11-28.gz").write_bytes(b"\x1f\x8bcompressed")
    _lines(log_dir / "edge" / "error.log", ['2026/11/30 13:42:03 [error] 31#31: *7 upstream timed out, client: 203.0.113.9, request: "GET /share?s=tl7-share-secret HTTP/1.1"', "2026/11/30 13:42:04 [notice] 1#1: signal process started"])
    _lines(log_dir / "rauthy" / "rauthy.log", ["retired rauthy directory on disk is ignored"])
    _lines(log_dir / "other" / "x.log", ["not a subdirectory of the log directory"])

    collected = dict(collect_log_files(log_dir, max_lines=4))

    assert sorted(collected) == ["claire/api.log", "claire/recover-loop.log", "claire/telegram.log", "edge/error.log", "fedify/fedify.log"]
    # The current file has fewer lines than the limit: the newest dated file gives the lines before them.
    assert collected["claire/api.log"].splitlines() == ["api old 2", "api old 3", "api current 1", "api current 2"]
    assert collected["claire/recover-loop.log"] == "loop of a stopped service"
    assert "tl7-secret-token" not in collected["claire/telegram.log"] and "REDACTED" in collected["claire/telegram.log"]
    assert "Tl7BotTokenSecretPart" not in collected["claire/telegram.log"] and "/file/bot***REDACTED***/documents/" in collected["claire/telegram.log"]
    edge = collected["edge/error.log"].splitlines()
    assert edge[0].startswith("2026-11-30T13:42:03.000Z [error] 31#31: *7 upstream timed out") and "tl7-share-secret" not in edge[0]
    assert edge[1] == "2026-11-30T13:42:04.000Z [notice] 1#1: signal process started"
    # No color codes; a .gz file is not read.
    assert collected["fedify/fedify.log"] == "2026-11-30T13:00:00.000Z WARN  [fedify.sidecar] sidecar line"


@pytest.mark.parametrize("text", ["2026-11-30T13:04:33.215000+00:00", "2026-11-30T13:04:33.215Z"])
def test_bundle_readers_accept_the_old_and_the_new_time_text(text: str) -> None:
    expected = datetime(2026, 11, 30, 13, 4, 33, 215000, tzinfo=timezone.utc).timestamp()
    common = {"bundle_id": "b", "token": "t", "filename": "f", "filepath": "/x", "size_bytes": 1, "created_at": text, "expires_at": text, "download_url": "https://x.example/d"}
    support = SupportBundleInfo.from_dict({**common, "days_covered": 1})
    graph = GraphBundleInfo.from_dict(common)
    assert support.created_at == pytest.approx(expected) and support.expires_at == pytest.approx(expected)
    assert graph.created_at == pytest.approx(expected) and graph.expires_at == pytest.approx(expected)
    assert utc_text(support.created_at) == "2026-11-30T13:04:33.215Z"
