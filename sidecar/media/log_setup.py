"""UTC logging helpers for the Claire media daemon (TR1/TR3 format)."""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

__all__ = ["LOG_FILE_ENV", "UtcFormatter", "configure_logging"]

LOG_FILE_ENV = "CLAIRE_MEDIA_LOG_FILE"


class UtcFormatter(logging.Formatter):
    """Format log records in UTC RFC 3339 millisecond format matching Claire services."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=timezone.utc)
        return f"{dt:%Y-%m-%dT%H:%M:%S}.{int(dt.microsecond / 1000):03d}Z"

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record)
        level = f"{record.levelname:<5}"
        message = record.getMessage().replace("\r", "\\r").replace("\n", "\\n")
        return f"{ts} {level} [{record.name}] {message}"


class _MaxLevelFilter(logging.Filter):
    def __init__(self, max_level: int) -> None:
        super().__init__()
        self._max_level = max_level

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno <= self._max_level


def configure_logging(logger_name: str = "media.daemon", log_file: str | None = None) -> logging.Logger:
    """Configure stdout/stderr and optional daily rotating UTC log file."""
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()

    formatter = UtcFormatter()

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setLevel(logging.INFO)
    stdout_handler.addFilter(_MaxLevelFilter(logging.INFO))
    stdout_handler.setFormatter(formatter)
    logger.addHandler(stdout_handler)

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.WARNING)
    stderr_handler.setFormatter(formatter)
    logger.addHandler(stderr_handler)

    target = log_file if log_file is not None else os.environ.get(LOG_FILE_ENV, "").strip()
    if target:
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = TimedRotatingFileHandler(str(path), when="midnight", utc=True, backupCount=0, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    else:
        logger.warning("the media daemon writes no log file: %s is not set", LOG_FILE_ENV)

    return logger
