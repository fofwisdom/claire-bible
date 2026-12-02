"""Canonical UTC temporal normalization and half-open interval helpers (Phase 2)."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:[Zz]|[+-]\d{2}:?\d{2})?$")


class TemporalValidationError(ValueError):
    """Raised when a temporal instant or [valid_from, valid_to) interval is invalid."""

    def __init__(self, message: str = "Invalid temporal interval", *, code: str = "invalid_temporal_interval", status_code: int = 422, field: str | None = None, valid_from: str | None = None, valid_to: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.field = field
        self.valid_from = valid_from
        self.valid_to = valid_to

    def to_details(self) -> dict[str, str | None]:
        return {"code": self.code, "field": self.field, "valid_from": self.valid_from, "valid_to": self.valid_to}


def _format_utc_instant(dt: datetime) -> str:
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}Z"


def normalize_utc_instant(value: str | None, *, field: str | None = None) -> str | None:
    """Normalize strict ISO-8601 extended date or datetime string to 20-char UTC 'YYYY-MM-DDTHH:MM:SSZ'."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TemporalValidationError("Temporal instant must be an ISO-8601 string", field=field)
    raw = value.strip()
    if not raw:
        raise TemporalValidationError("Temporal instant must not be empty", field=field)

    if _ISO_DATE_RE.match(raw):
        try:
            parsed_date = date.fromisoformat(raw)
        except ValueError as exc:
            raise TemporalValidationError(f"Invalid calendar date: {value!r}", field=field) from exc
        return f"{parsed_date.year:04d}-{parsed_date.month:02d}-{parsed_date.day:02d}T00:00:00Z"

    if _ISO_DATETIME_RE.match(raw):
        normalized_input = raw[:-1] + "+00:00" if raw[-1] in ("Z", "z") else raw
        try:
            dt = datetime.fromisoformat(normalized_input)
            dt_utc = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        except (ValueError, OverflowError) as exc:
            raise TemporalValidationError(f"Invalid ISO-8601 datetime: {value!r}", field=field) from exc
        dt_utc = dt_utc.replace(microsecond=0)
        return _format_utc_instant(dt_utc)

    raise TemporalValidationError(f"Invalid ISO-8601 timestamp: {value!r}", field=field)


def validate_temporal_interval(valid_from: str | None, valid_to: str | None) -> tuple[str | None, str | None]:
    """Normalize both bounds and enforce Invariant T3 (valid_from <= valid_to)."""
    norm_from = normalize_utc_instant(valid_from, field="valid_from")
    norm_to = normalize_utc_instant(valid_to, field="valid_to")
    if norm_from is not None and norm_to is not None and norm_from > norm_to:
        raise TemporalValidationError(f"valid_from ({norm_from}) must be <= valid_to ({norm_to})", field="valid_from", valid_from=norm_from, valid_to=norm_to)
    return norm_from, norm_to


def instant_in_interval(as_of: str, valid_from: str | None, valid_to: str | None) -> bool:
    """Evaluate half-open membership as_of in [valid_from, valid_to)."""
    norm_as_of = normalize_utc_instant(as_of, field="as_of")
    if norm_as_of is None:
        raise TemporalValidationError("Temporal instant as_of is required", field="as_of")
    norm_from, norm_to = validate_temporal_interval(valid_from, valid_to)
    return (norm_from is None or norm_from <= norm_as_of) and (norm_to is None or norm_as_of < norm_to)


def intervals_overlap(start1: str | None, end1: str | None, start2: str | None, end2: str | None) -> bool:
    """Return True iff half-open UTC intervals [start1, end1) and [start2, end2) intersect."""
    s1, e1 = validate_temporal_interval(start1, end1)
    s2, e2 = validate_temporal_interval(start2, end2)
    if (s1 is not None and e1 is not None and s1 == e1) or (s2 is not None and e2 is not None and s2 == e2):
        return False
    return (s1 is None or e2 is None or s1 < e2) and (s2 is None or e1 is None or s2 < e1)


def try_normalize_utc_instant(value: object) -> str | None:
    """Best-effort normalization returning None on non-string or invalid input (for legacy migrations)."""
    if not isinstance(value, str):
        return None
    try:
        return normalize_utc_instant(value)
    except TemporalValidationError:
        return None
