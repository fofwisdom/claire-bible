"""Store functions for uploaded federation note media in ``client.db``."""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "MediaKind",
    "MediaStatus",
    "MediaUpload",
    "attach_uploads_to_note",
    "complete_av_upload",
    "create_queued_av_upload",
    "create_ready_image_upload",
    "fail_av_upload",
    "find_public_upload_by_digest",
    "find_public_upload_by_poster_digest",
    "get_upload_by_id",
    "get_upload_by_public_id",
    "set_upload_processing",
    "update_upload_metadata",
]

MediaKind = Literal["image", "video", "audio"]
MediaStatus = Literal["queued", "processing", "ready", "failed"]
_COLUMNS = "id, public_id, account_id, kind, status, store_key, poster_key, media_type, byte_size, width, height, duration_seconds, blurhash, alt_text, focal_x, focal_y, note_public_id, error_code, created_at, updated_at, digest_multibase, poster_digest_multibase"


@dataclass(frozen=True, slots=True)
class MediaUpload:
    id: int
    public_id: str
    account_id: int
    kind: MediaKind
    status: MediaStatus
    store_key: str | None
    poster_key: str | None
    media_type: str | None
    byte_size: int | None
    width: int | None
    height: int | None
    duration_seconds: float | None
    blurhash: str | None
    alt_text: str
    focal_x: float | None
    focal_y: float | None
    note_public_id: int | None
    error_code: str | None
    created_at: float
    updated_at: float
    digest_multibase: str | None = None
    poster_digest_multibase: str | None = None


def _row_to_upload(row: sqlite3.Row | tuple) -> MediaUpload:
    v = tuple(row)
    return MediaUpload(
        id=int(v[0]),
        public_id=str(v[1]),
        account_id=int(v[2]),
        kind=v[3],  # type: ignore[arg-type]
        status=v[4],  # type: ignore[arg-type]
        store_key=None if v[5] is None else str(v[5]),
        poster_key=None if v[6] is None else str(v[6]),
        media_type=None if v[7] is None else str(v[7]),
        byte_size=None if v[8] is None else int(v[8]),
        width=None if v[9] is None else int(v[9]),
        height=None if v[10] is None else int(v[10]),
        duration_seconds=None if v[11] is None else float(v[11]),
        blurhash=None if v[12] is None else str(v[12]),
        alt_text=str(v[13] or ""),
        focal_x=None if v[14] is None else float(v[14]),
        focal_y=None if v[15] is None else float(v[15]),
        note_public_id=None if v[16] is None else int(v[16]),
        error_code=None if v[17] is None else str(v[17]),
        created_at=float(v[18]),
        updated_at=float(v[19]),
        digest_multibase=None if len(v) < 21 or v[20] is None else str(v[20]),
        poster_digest_multibase=None if len(v) < 22 or v[21] is None else str(v[21]),
    )


def create_ready_image_upload(conn: sqlite3.Connection, *, account_id: int, public_id: str | None = None, store_key: str, media_type: str, byte_size: int, width: int, height: int, blurhash: str, alt_text: str, focal_point: tuple[float, float] | None, digest_multibase: str | None = None, now: float) -> MediaUpload:
    """Insert a processed ready image upload row in client.db and return it. Caller commits."""
    pid = public_id or f"fm_{secrets.token_urlsafe(12)}"
    fx = None if focal_point is None else float(focal_point[0])
    fy = None if focal_point is None else float(focal_point[1])
    cur = conn.execute(
        "INSERT INTO federation_media_uploads (public_id, account_id, kind, status, store_key, poster_key, media_type, byte_size, width, height, duration_seconds, blurhash, alt_text, focal_x, focal_y, note_public_id, error_code, created_at, updated_at, digest_multibase, poster_digest_multibase) VALUES (?, ?, 'image', 'ready', ?, NULL, ?, ?, ?, ?, NULL, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, NULL)",
        (pid, account_id, store_key, media_type, byte_size, width, height, blurhash, alt_text, fx, fy, now, now, digest_multibase),
    )
    assert cur.lastrowid is not None
    found = get_upload_by_id(conn, int(cur.lastrowid))
    assert found is not None
    return found


def create_queued_av_upload(conn: sqlite3.Connection, *, account_id: int, public_id: str | None = None, kind: Literal["video", "audio"], byte_size: int, alt_text: str, focal_point: tuple[float, float] | None, now: float) -> MediaUpload:
    """Insert a queued video or audio upload row in client.db and return it. Caller commits."""
    pid = public_id or f"fm_{secrets.token_urlsafe(12)}"
    fx = None if focal_point is None else float(focal_point[0])
    fy = None if focal_point is None else float(focal_point[1])
    cur = conn.execute(
        "INSERT INTO federation_media_uploads (public_id, account_id, kind, status, store_key, poster_key, media_type, byte_size, width, height, duration_seconds, blurhash, alt_text, focal_x, focal_y, note_public_id, error_code, created_at, updated_at) VALUES (?, ?, ?, 'queued', NULL, NULL, NULL, ?, NULL, NULL, NULL, NULL, ?, ?, ?, NULL, NULL, ?, ?)",
        (pid, account_id, kind, byte_size, alt_text, fx, fy, now, now),
    )
    assert cur.lastrowid is not None
    found = get_upload_by_id(conn, int(cur.lastrowid))
    assert found is not None
    return found


def set_upload_processing(conn: sqlite3.Connection, public_id: str, *, now: float) -> MediaUpload | None:
    """Move a queued upload row to processing when still queued. Caller commits."""
    conn.execute("UPDATE federation_media_uploads SET status='processing', updated_at=? WHERE public_id=? AND status='queued'", (now, public_id))
    return get_upload_by_public_id(conn, public_id)


def complete_av_upload(conn: sqlite3.Connection, public_id: str, *, store_key: str, poster_key: str | None, media_type: str, byte_size: int, width: int | None, height: int | None, duration_seconds: float | None, blurhash: str | None, digest_multibase: str | None = None, poster_digest_multibase: str | None = None, now: float) -> MediaUpload | None:
    """Mark a queued or processing upload row ready with final output metadata. Caller commits."""
    conn.execute(
        "UPDATE federation_media_uploads SET status='ready', store_key=?, poster_key=?, media_type=?, byte_size=?, width=?, height=?, duration_seconds=?, blurhash=?, digest_multibase=?, poster_digest_multibase=?, error_code=NULL, updated_at=? WHERE public_id=? AND status IN ('queued', 'processing')",
        (store_key, poster_key, media_type, byte_size, width, height, duration_seconds, blurhash, digest_multibase, poster_digest_multibase, now, public_id),
    )
    return get_upload_by_public_id(conn, public_id)


def fail_av_upload(conn: sqlite3.Connection, public_id: str, *, error_code: str, now: float) -> MediaUpload | None:
    """Mark a queued or processing upload row failed with an error code. Caller commits."""
    conn.execute("UPDATE federation_media_uploads SET status='failed', error_code=?, updated_at=? WHERE public_id=? AND status IN ('queued', 'processing')", (error_code, now, public_id))
    return get_upload_by_public_id(conn, public_id)


def get_upload_by_id(conn: sqlite3.Connection, row_id: int) -> MediaUpload | None:
    """Return an upload row by integer id, or None."""
    row = conn.execute(f"SELECT {_COLUMNS} FROM federation_media_uploads WHERE id=?", (row_id,)).fetchone()
    return None if row is None else _row_to_upload(row)


def get_upload_by_public_id(conn: sqlite3.Connection, public_id: str) -> MediaUpload | None:
    """Return an upload row by opaque public_id, or None."""
    row = conn.execute(f"SELECT {_COLUMNS} FROM federation_media_uploads WHERE public_id=?", (public_id,)).fetchone()
    return None if row is None else _row_to_upload(row)


def find_public_upload_by_digest(conn: sqlite3.Connection, digest_multibase: str, *, active_account_ids: set[int] | None = None) -> MediaUpload | None:
    """Return a ready upload attached to a non-deleted note matching a SHA-256 multibase digest, or None."""
    prefixed = ", ".join(f"u.{col.strip()}" for col in _COLUMNS.split(","))
    rows = conn.execute(
        f"SELECT {prefixed} FROM federation_media_uploads u JOIN federation_notes n ON n.public_id = u.note_public_id WHERE u.digest_multibase=? AND u.status='ready' AND u.store_key IS NOT NULL AND u.media_type IS NOT NULL AND u.note_public_id IS NOT NULL AND n.deleted_at IS NULL AND n.visibility='public'",
        (digest_multibase,),
    ).fetchall()
    for row in rows:
        item = _row_to_upload(row)
        if active_account_ids is None or item.account_id in active_account_ids:
            return item
    return None


def find_public_upload_by_poster_digest(conn: sqlite3.Connection, digest_multibase: str, *, active_account_ids: set[int] | None = None) -> MediaUpload | None:
    """Return a ready upload attached to a non-deleted note whose poster matches a SHA-256 multibase digest, or None."""
    prefixed = ", ".join(f"u.{col.strip()}" for col in _COLUMNS.split(","))
    rows = conn.execute(
        f"SELECT {prefixed} FROM federation_media_uploads u JOIN federation_notes n ON n.public_id = u.note_public_id WHERE u.poster_digest_multibase=? AND u.status='ready' AND u.poster_key IS NOT NULL AND u.note_public_id IS NOT NULL AND n.deleted_at IS NULL AND n.visibility='public'",
        (digest_multibase,),
    ).fetchall()
    for row in rows:
        item = _row_to_upload(row)
        if active_account_ids is None or item.account_id in active_account_ids:
            return item
    return None


def update_upload_metadata(conn: sqlite3.Connection, *, account_id: int, public_id: str, alt_text: str | None = None, update_focal: bool = False, focal_point: tuple[float, float] | None = None, now: float) -> MediaUpload | None:
    """Update alt_text or focal_point on an owned upload row. Caller commits."""
    existing = get_upload_by_public_id(conn, public_id)
    if existing is None or existing.account_id != account_id:
        return None
    next_alt = existing.alt_text if alt_text is None else alt_text
    next_fx = existing.focal_x
    next_fy = existing.focal_y
    if update_focal:
        next_fx = None if focal_point is None else float(focal_point[0])
        next_fy = None if focal_point is None else float(focal_point[1])
    conn.execute("UPDATE federation_media_uploads SET alt_text=?, focal_x=?, focal_y=?, updated_at=? WHERE id=?", (next_alt, next_fx, next_fy, now, existing.id))
    return get_upload_by_id(conn, existing.id)


def attach_uploads_to_note(conn: sqlite3.Connection, *, account_id: int, note_public_id: int, public_ids: list[str], alt_overrides: dict[str, str], now: float) -> list[MediaUpload]:
    """Verify ownership/readiness, bind upload rows to a note, and return ordered MediaUpload rows. Caller commits."""
    ordered: list[MediaUpload] = []
    seen: set[str] = set()
    for pid in public_ids:
        if pid in seen:
            continue
        seen.add(pid)
        row = get_upload_by_public_id(conn, pid)
        if row is None or row.account_id != account_id:
            raise LookupError(pid)
        if row.status != "ready":
            raise ValueError("media_not_ready")
        if row.note_public_id is not None and row.note_public_id != note_public_id:
            raise ValueError("media_already_attached")
        ordered.append(row)
    kinds = {row.kind for row in ordered}
    if len(kinds) > 1:
        raise ValueError("mixed_media_kinds")
    if ordered:
        limit = 4 if ordered[0].kind == "image" else 1
        if len(ordered) > limit:
            raise ValueError("too_many_attachments")
    updated: list[MediaUpload] = []
    for row in ordered:
        next_alt = alt_overrides.get(row.public_id, row.alt_text)
        conn.execute("UPDATE federation_media_uploads SET note_public_id=?, alt_text=?, updated_at=? WHERE id=?", (note_public_id, next_alt, now, row.id))
        refreshed = get_upload_by_id(conn, row.id)
        assert refreshed is not None
        updated.append(refreshed)
    return updated
