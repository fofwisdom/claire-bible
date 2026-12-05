"""Deterministic document merge candidate detection, LSH band maintenance, invariants, and settings (docs/design/DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Sections 6, 7.4, 18, 19 DM3).

No function in this module calls a model (PRINCIPLES A2).
"""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import time
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..core.timefmt import parse_instant
from ..ingest.normalize import canonicalize_url, minhash_estimate, minhash_signature
from ..store import db as dbm
from ..store import document_merge as store_dm
from ..store.vectors import _cosine, is_kb_active_space_eos, read_embed_pin, read_kb_embedding_spaces, unpack_vector

logger = logging.getLogger(__name__)

SETTINGS_PREFIX = "document_merge."
KEY_SWEEP_ENABLED = SETTINGS_PREFIX + "sweep_enabled"
KEY_SWEEP_INTERVAL_HOURS = SETTINGS_PREFIX + "sweep_interval_hours"
KEY_MAX_CALLS_PER_RUN = SETTINGS_PREFIX + "max_calls_per_run"
KEY_CONFIDENCE_THRESHOLD = SETTINGS_PREFIX + "confidence_threshold"
KEY_MINHASH_THRESHOLD = SETTINGS_PREFIX + "minhash_threshold"
KEY_MINHASH_MIN_LEN = SETTINGS_PREFIX + "minhash_min_len"
KEY_ENTITY_JACCARD_THRESHOLD = SETTINGS_PREFIX + "entity_jaccard_threshold"
KEY_ENTITY_MIN_SHARED = SETTINGS_PREFIX + "entity_min_shared"
KEY_EMBED_COSINE_THRESHOLD = SETTINGS_PREFIX + "embed_cosine_threshold"
KEY_EMBED_TOP_K = SETTINGS_PREFIX + "embed_top_k"
KEY_DATE_WINDOW_DAYS = SETTINGS_PREFIX + "date_window_days"
KEY_CONSECUTIVE_WINDOW_SECONDS = SETTINGS_PREFIX + "consecutive_window_seconds"
KEY_MAX_DUPLICATE_CLUSTER = SETTINGS_PREFIX + "max_duplicate_cluster"
KEY_MAX_COMPILATION_CLUSTER = SETTINGS_PREFIX + "max_compilation_cluster"

PROBABILITY_KEYS: tuple[str, ...] = (
    KEY_CONFIDENCE_THRESHOLD,
    KEY_MINHASH_THRESHOLD,
    KEY_ENTITY_JACCARD_THRESHOLD,
    KEY_EMBED_COSINE_THRESHOLD,
)
INT_RANGES: dict[str, tuple[int, int]] = {
    KEY_SWEEP_INTERVAL_HOURS: (1, 8760),
    KEY_MAX_CALLS_PER_RUN: (1, 10000),
    KEY_MINHASH_MIN_LEN: (0, 100000),
    KEY_ENTITY_MIN_SHARED: (1, 100),
    KEY_EMBED_TOP_K: (1, 100),
    KEY_MAX_DUPLICATE_CLUSTER: (2, 100),
    KEY_MAX_COMPILATION_CLUSTER: (2, 200),
}
FLOAT_RANGES: dict[str, tuple[float, float]] = {
    KEY_DATE_WINDOW_DAYS: (0.0, 365.0),
    KEY_CONSECUTIVE_WINDOW_SECONDS: (0.0, 2592000.0),
}

SETTING_KEYS: tuple[str, ...] = (
    KEY_SWEEP_ENABLED,
    KEY_SWEEP_INTERVAL_HOURS,
    KEY_MAX_CALLS_PER_RUN,
    KEY_CONFIDENCE_THRESHOLD,
    KEY_MINHASH_THRESHOLD,
    KEY_MINHASH_MIN_LEN,
    KEY_ENTITY_JACCARD_THRESHOLD,
    KEY_ENTITY_MIN_SHARED,
    KEY_EMBED_COSINE_THRESHOLD,
    KEY_EMBED_TOP_K,
    KEY_DATE_WINDOW_DAYS,
    KEY_CONSECUTIVE_WINDOW_SECONDS,
    KEY_MAX_DUPLICATE_CLUSTER,
    KEY_MAX_COMPILATION_CLUSTER,
)

DEFAULT_SETTINGS: dict[str, Any] = {
    KEY_SWEEP_ENABLED: False,
    KEY_SWEEP_INTERVAL_HOURS: 24,
    KEY_MAX_CALLS_PER_RUN: 50,
    KEY_CONFIDENCE_THRESHOLD: 0.80,
    KEY_MINHASH_THRESHOLD: 0.80,
    KEY_MINHASH_MIN_LEN: 100,
    KEY_ENTITY_JACCARD_THRESHOLD: 0.50,
    KEY_ENTITY_MIN_SHARED: 2,
    KEY_EMBED_COSINE_THRESHOLD: 0.88,
    KEY_EMBED_TOP_K: 5,
    KEY_DATE_WINDOW_DAYS: 7.0,
    KEY_CONSECUTIVE_WINDOW_SECONDS: 3600.0,
    KEY_MAX_DUPLICATE_CLUSTER: 8,
    KEY_MAX_COMPILATION_CLUSTER: 20,
}

INITIAL_SETTINGS: dict[str, str] = {
    k: ("1" if v is True else "0" if v is False else str(v))
    for k, v in DEFAULT_SETTINGS.items()
}

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)")
_ARXIV_RE = re.compile(r"(?:arxiv\s*:\s*|arxiv\.org/(?:abs|pdf|html)/)([0-9]{4}\.[0-9]{4,5}|[a-z-]+(?:\.[a-z-]+)?/[0-9]{7})(?:v\d+)?(?:\.pdf)?", re.IGNORECASE)
_URL_SEQ_QUERY_PARAMS = frozenset({"page", "p", "part"})
_URL_PART_SEG_RE = re.compile(r"^(.*?)(?:[-_](?:part|p)|part)[-_]?(\d{1,4})((?:\.[A-Za-z0-9]+)?)$", re.IGNORECASE)
_URL_BARE_NUM_RE = re.compile(r"^0*(\d{1,4})$")
_URL_NAMED_NUM_RE = re.compile(r"^(?:page|part|p)$", re.IGNORECASE)

_TITLE_FRACTION_RE = re.compile(r"(?:^|[\s(\[-])(\d{1,3})\s*/\s*(\d{1,3})(?:$|[\s)\]-])")
_TITLE_PARENS_RE = re.compile(r"(?:^|\s)[(\[](\d{1,3})[)\]]\s*$")
_TITLE_WORD_NUM_RE = re.compile(r"\b(?:part|pt\.?|chapter|ch\.?|episode|ep\.?|section|sec\.?|vol\.?)\s*#?\s*(\d{1,4})\b", re.IGNORECASE)
_TITLE_HASH_NUM_RE = re.compile(r"(?:^|\s)#(\d{1,4})\b")
_TITLE_KO_NUM_RE = re.compile(r"(?:제\s*)?(\d{1,4})\s*(?:부|편|장|화)\b")
_TITLE_CJK_PART_RE = re.compile(r"(?:[\(\[（【]?\s*([上中下상중하])\s*[\)\]）】]?)\s*$")
_CIRCLED_START = 0x2460
_CIRCLED_END = 0x2473
_CJK_ORD_MAP: dict[str, int] = {"上": 1, "상": 1, "中": 2, "중": 2, "下": 3, "하": 3}

_BATCH_STEM_RE = re.compile(r"^(.*?)[-_.\s]*(?:part|pt|ch|ep|p)?[-_.\s]*(\d{1,4})$", re.IGNORECASE)
_BATCH_WINDOW_SECONDS = 300.0
_CONTINUATION_TAIL_CHARS = 120
_CONTINUATION_MIN_OVERLAP_WORDS = 5


class InvalidDocumentMergeSetting(ValueError):
    """A stored or input document merge setting is not valid or is out of range."""


@dataclass
class DetectResult:
    """Summary of one deterministic candidate detection run."""

    created: list[int] = field(default_factory=list)
    skipped: int = 0
    documents_scanned: int = 0
    bands_backfilled: int = 0
    duplicate_candidates: int = 0
    compilation_candidates: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "created": list(self.created),
            "created_count": len(self.created),
            "skipped": self.skipped,
            "documents_scanned": self.documents_scanned,
            "bands_backfilled": self.bands_backfilled,
            "duplicate_candidates": self.duplicate_candidates,
            "compilation_candidates": self.compilation_candidates,
        }


# --- settings ----------------------------------------------------------------


def _parse_bool(value: Any, key: str) -> bool:
    if isinstance(value, bool):
        return value
    if value in (0, 1, "0", "1"):
        return str(value) == "1"
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "yes", "on"):
            return True
        if low in ("false", "no", "off"):
            return False
    raise InvalidDocumentMergeSetting(f"{key} must be a boolean or 0/1")


def _parse_int(value: Any, low: int, high: int, key: str) -> int:
    if isinstance(value, bool):
        raise InvalidDocumentMergeSetting(f"{key} must be an integer between {low} and {high}")
    if isinstance(value, str):
        text = value.strip()
        if not text.isdecimal():
            raise InvalidDocumentMergeSetting(f"{key} must be an integer between {low} and {high}")
        value = int(text)
    if not isinstance(value, int) or not (low <= value <= high):
        raise InvalidDocumentMergeSetting(f"{key} must be an integer between {low} and {high}")
    return value


def _parse_float(value: Any, low: float, high: float, key: str) -> float:
    if isinstance(value, bool):
        raise InvalidDocumentMergeSetting(f"{key} must be a number between {low} and {high}")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise InvalidDocumentMergeSetting(f"{key} must be a number between {low} and {high}") from exc
    if not math.isfinite(num) or not (low <= num <= high):
        raise InvalidDocumentMergeSetting(f"{key} must be a number between {low} and {high}")
    return num


def parse_setting(key: str, value: Any) -> Any:
    """Validate and convert one setting value for ``key``."""
    if key == KEY_SWEEP_ENABLED:
        return _parse_bool(value, key)
    if key in PROBABILITY_KEYS:
        return _parse_float(value, 0.0, 1.0, key)
    if key in INT_RANGES:
        low, high = INT_RANGES[key]
        return _parse_int(value, low, high, key)
    if key in FLOAT_RANGES:
        low_f, high_f = FLOAT_RANGES[key]
        return _parse_float(value, low_f, high_f, key)
    raise InvalidDocumentMergeSetting(f"unknown document merge setting: {key}")


def _stored_text(key: str, value: Any) -> str:
    if key == KEY_SWEEP_ENABLED:
        return "1" if value else "0"
    return str(value)


def read_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    """Read document merge settings from ``server_settings``, applying defaults when absent."""
    rows = {
        str(r[0]): r[1]
        for r in conn.execute("SELECT key, value FROM server_settings WHERE key LIKE ?", (SETTINGS_PREFIX + "%",)).fetchall()
    }
    out: dict[str, Any] = {}
    for key in SETTING_KEYS:
        if key in rows and rows[key] is not None:
            out[key] = parse_setting(key, rows[key])
        else:
            out[key] = DEFAULT_SETTINGS[key]
    return out


def write_setting(conn: sqlite3.Connection, key: str, value: Any, *, updated_by: int | None = None) -> Any:
    """Validate and persist one document merge setting in ``server_settings``. Commit."""
    if key not in SETTING_KEYS:
        raise InvalidDocumentMergeSetting(f"unknown document merge setting: {key}")
    if value is None:
        conn.execute("DELETE FROM server_settings WHERE key=?", (key,))
        conn.commit()
        return DEFAULT_SETTINGS[key]
    parsed = parse_setting(key, value)
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (key, _stored_text(key, parsed), time.time(), updated_by),
    )
    conn.commit()
    return parsed


def update_settings(conn: sqlite3.Connection, updates: Mapping[str, Any], *, updated_by: int | None = None) -> dict[str, Any]:
    """Validate and persist multiple document merge settings atomically. Commit."""
    parsed_items: list[tuple[str, Any]] = []
    for raw_key, value in updates.items():
        key = raw_key if str(raw_key).startswith(SETTINGS_PREFIX) else SETTINGS_PREFIX + str(raw_key)
        if key not in SETTING_KEYS:
            raise InvalidDocumentMergeSetting(f"unknown document merge setting: {raw_key}")
        parsed = None if value is None else parse_setting(key, value)
        parsed_items.append((key, parsed))
    now = time.time()
    for key, parsed in parsed_items:
        if parsed is None:
            conn.execute("DELETE FROM server_settings WHERE key=?", (key,))
        else:
            conn.execute(
                "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (key, _stored_text(key, parsed), now, updated_by),
            )
    conn.commit()
    return read_settings(conn)


# --- MinHash & LSH band maintenance ------------------------------------------


def _parse_sig(raw_minhash: Any) -> list[int] | None:
    if raw_minhash is None:
        return None
    if isinstance(raw_minhash, list):
        return [int(x) for x in raw_minhash]
    try:
        parsed = json.loads(raw_minhash)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, list) or not parsed:
        return None
    try:
        return [int(x) for x in parsed]
    except (TypeError, ValueError):
        return None


def sync_document_minhash_and_bands(
    conn: sqlite3.Connection,
    document_id: str,
    *,
    kb_id: int,
    title: str | None = None,
    raw_text: str | None = None,
    minhash_json: str | None = None,
) -> list[int] | None:
    """Ensure ``documents.minhash`` and ``document_minhash_bands`` are synchronized for ``document_id``. No commit."""
    sig = _parse_sig(minhash_json)
    if sig is None and (title is not None or raw_text is not None):
        sig = minhash_signature(f"{title or ''} {raw_text or ''}")
        if sig is not None:
            conn.execute("UPDATE documents SET minhash=? WHERE id=? AND kb_id=?", (json.dumps(sig), str(document_id), int(kb_id)))
    if sig is None:
        store_dm.delete_minhash_bands(conn, document_id=str(document_id), kb_id=int(kb_id))
        return None
    store_dm.upsert_minhash_bands(conn, kb_id=int(kb_id), document_id=str(document_id), signature=sig)
    return sig


def backfill_minhash_bands(conn: sqlite3.Connection, *, kb_id: int | None = None, limit: int | None = None) -> dict[str, int]:
    """Backfill missing MinHash signatures and ``document_minhash_bands`` index entries. Commits when changes occur."""
    where = ["COALESCE(d.source_type, '') != ?"]
    params: list[Any] = [store_dm.COMPILED_SOURCE_TYPE]
    if kb_id is not None:
        where.append("d.kb_id=?")
        params.append(int(kb_id))
    where.append("(d.minhash IS NULL OR NOT EXISTS (SELECT 1 FROM document_minhash_bands b WHERE b.kb_id = d.kb_id AND b.document_id = d.id))")
    sql = "SELECT d.id, d.kb_id, d.title, d.raw_text, d.minhash FROM documents d WHERE " + " AND ".join(where) + " ORDER BY d.kb_id ASC, d.id ASC"
    if limit is not None and limit > 0:
        sql += f" LIMIT {int(limit)}"
    rows = conn.execute(sql, tuple(params)).fetchall()
    docs = len(rows)
    filled = 0
    for row in rows:
        sig = sync_document_minhash_and_bands(
            conn,
            str(row["id"]),
            kb_id=int(row["kb_id"]),
            title=str(row["title"] or ""),
            raw_text=str(row["raw_text"] or ""),
            minhash_json=row["minhash"],
        )
        if sig is not None:
            filled += 1
    if docs > 0:
        conn.commit()
    return {"docs": docs, "filled": filled}


# --- normalization and deterministic signal extractors -----------------------


def _norm_text_key(text: str | None) -> str:
    if not text:
        return ""
    nfkc = unicodedata.normalize("NFKC", str(text)).casefold()
    cleaned = re.sub(r"[^\w\uAC00-\uD7A3\u3040-\u30FF\u4E00-\u9FFF]+", " ", nfkc, flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _norm_author(author: str | None) -> str:
    if not author:
        return ""
    nfkc = unicodedata.normalize("NFKC", str(author)).casefold().strip()
    nfkc = nfkc.lstrip("@")
    return re.sub(r"\s+", " ", nfkc).strip()


def _url_host(url: str | None) -> str:
    if not url:
        return ""
    try:
        host = (urlsplit(str(url).strip()).hostname or "").lower()
    except ValueError:
        return ""
    for prefix in ("www.", "m.", "mobile.", "amp."):
        if host.startswith(prefix):
            host = host[len(prefix):]
            break
    return host


def _canonical_doc_url(doc: Mapping[str, Any]) -> str:
    raw_url = str(doc.get("url") or "").strip()
    canon = str(doc.get("canonical_url") or "").strip()
    target = raw_url or canon
    if not target:
        return ""
    normalized = canonicalize_url(target)
    if normalized:
        return normalized
    return canonicalize_url(canon) if canon else ""


def _parse_published_ts(value: Any) -> float | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return parse_instant(raw)
    except ValueError:
        pass
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", raw)
    if m:
        try:
            return parse_instant(f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}")
        except ValueError:
            return None
    return None


def _loads_meta(raw_meta: Any) -> dict[str, Any]:
    if isinstance(raw_meta, dict):
        return raw_meta
    if not raw_meta:
        return {}
    try:
        parsed = json.loads(raw_meta)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _extract_identifiers(doc: Mapping[str, Any]) -> tuple[set[str], set[str]]:
    """Extract normalized DOIs and arXiv base IDs from URL, metadata, and text."""
    dois: set[str] = set()
    arxivs: set[str] = set()
    meta = _loads_meta(doc.get("meta"))
    chunks: list[str] = [
        str(doc.get("url") or ""),
        str(doc.get("canonical_url") or ""),
        str(doc.get("title") or ""),
        str(doc.get("raw_text") or "")[:6000],
    ]
    for key in ("doi", "arxiv_id", "arxiv", "identifier", "url"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            chunks.append(val)
        elif isinstance(val, list):
            chunks.extend(str(x) for x in val if x)
    if isinstance(meta.get("identifiers"), dict):
        chunks.extend(f"{k}:{v}" for k, v in meta["identifiers"].items() if v)
    blob = "\n".join(chunks)
    for m in _DOI_RE.finditer(blob):
        doi = m.group(1).rstrip(".,;)]}>\"'").lower()
        if doi:
            dois.add(doi)
    for m in _ARXIV_RE.finditer(blob):
        ax = m.group(1).lower()
        if ax:
            arxivs.add(ax)
    return dois, arxivs


def _extract_url_sequence(url: str | None) -> tuple[str, int] | None:
    """Extract ``(stem_url, seq_num)`` for paginated or multi-part URLs."""
    if not url:
        return None
    canon = canonicalize_url(str(url).strip())
    if not canon:
        return None
    try:
        parts = urlsplit(canon)
    except ValueError:
        return None

    q_items = parse_qsl(parts.query, keep_blank_values=False)
    for idx, (k, v) in enumerate(q_items):
        if k.lower() in _URL_SEQ_QUERY_PARAMS and v.isdigit():
            seq_val = int(v)
            if 1 <= seq_val <= 9999:
                masked = [(qk, "{seq}" if qi == idx else qv) for qi, (qk, qv) in enumerate(q_items)]
                stem = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(masked), ""))
                return stem, seq_val

    segments = parts.path.split("/")
    for idx in range(len(segments) - 1, -1, -1):
        seg = segments[idx]
        if not seg:
            continue
        m_part = _URL_PART_SEG_RE.match(seg)
        if m_part:
            seq_val = int(m_part.group(2))
            if 1 <= seq_val <= 9999:
                new_segs = list(segments)
                new_segs[idx] = f"{m_part.group(1)}-part-{{seq}}{m_part.group(3)}"
                stem = urlunsplit((parts.scheme, parts.netloc, "/".join(new_segs), parts.query, ""))
                return stem, seq_val
        m_num = _URL_BARE_NUM_RE.match(seg)
        if m_num:
            seq_val = int(m_num.group(1))
            prev_seg = segments[idx - 1] if idx > 0 else ""
            is_named = bool(_URL_NAMED_NUM_RE.match(prev_seg))
            if 1 <= seq_val <= 9999 and (is_named or not (1900 <= seq_val <= 2100)):
                new_segs = list(segments)
                new_segs[idx] = "{seq}"
                stem = urlunsplit((parts.scheme, parts.netloc, "/".join(new_segs), parts.query, ""))
                return stem, seq_val
    return None


def _extract_title_sequence(title: str | None) -> tuple[str, int] | None:
    """Extract ``(normalized_stem, seq_num)`` from titles carrying sequence markers."""
    if not title:
        return None
    raw_orig = str(title).strip()
    if not raw_orig:
        return None

    for idx, ch in enumerate(raw_orig):
        code = ord(ch)
        if _CIRCLED_START <= code <= _CIRCLED_END:
            seq_val = code - _CIRCLED_START + 1
            stem = _norm_text_key(raw_orig[:idx] + " " + raw_orig[idx + 1 :])
            if len(stem) >= 2:
                return stem, seq_val

    raw = unicodedata.normalize("NFKC", raw_orig)

    m_frac = _TITLE_FRACTION_RE.search(raw)
    if m_frac:
        num, total = int(m_frac.group(1)), int(m_frac.group(2))
        if 1 <= num <= total <= 50 and total >= 2:
            stem = _norm_text_key(raw[: m_frac.start()] + " " + raw[m_frac.end() :])
            if len(stem) >= 2:
                return stem, num

    m_word = _TITLE_WORD_NUM_RE.search(raw)
    if m_word:
        seq_val = int(m_word.group(1))
        if 1 <= seq_val <= 9999:
            stem = _norm_text_key(raw[: m_word.start()] + " " + raw[m_word.end() :])
            if len(stem) >= 2:
                return stem, seq_val

    m_ko = _TITLE_KO_NUM_RE.search(raw)
    if m_ko:
        seq_val = int(m_ko.group(1))
        if 1 <= seq_val <= 9999:
            stem = _norm_text_key(raw[: m_ko.start()] + " " + raw[m_ko.end() :])
            if len(stem) >= 2:
                return stem, seq_val

    m_hash = _TITLE_HASH_NUM_RE.search(raw)
    if m_hash:
        seq_val = int(m_hash.group(1))
        if 1 <= seq_val <= 9999:
            stem = _norm_text_key(raw[: m_hash.start()] + " " + raw[m_hash.end() :])
            if len(stem) >= 2:
                return stem, seq_val

    m_parens = _TITLE_PARENS_RE.search(raw)
    if m_parens:
        seq_val = int(m_parens.group(1))
        if 1 <= seq_val <= 999:
            stem = _norm_text_key(raw[: m_parens.start()])
            if len(stem) >= 2:
                return stem, seq_val

    m_cjk = _TITLE_CJK_PART_RE.search(raw)
    if m_cjk:
        marker = m_cjk.group(1)
        seq_val = _CJK_ORD_MAP.get(marker, 0)
        if seq_val > 0:
            stem = _norm_text_key(raw[: m_cjk.start()])
            if len(stem) >= 2:
                return stem, seq_val

    return None


def _extract_filename_sequence(file_name: str | None) -> tuple[str, int] | None:
    """Extract ``(normalized_stem, seq_num)`` from an uploaded file name."""
    if not file_name:
        return None
    base = str(file_name).strip().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." in base:
        base = base.rsplit(".", 1)[0]
    m = _BATCH_STEM_RE.match(base)
    if not m:
        return None
    stem = _norm_text_key(m.group(1))
    seq_val = int(m.group(2))
    if not stem or not (0 <= seq_val <= 9999):
        return None
    return stem, seq_val


def _has_tail_head_continuation(first_text: str, second_text: str) -> bool:
    """Return True when the tail of ``first_text`` overlaps the start of ``second_text``."""
    a = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", first_text or "")).strip().casefold()
    b = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", second_text or "")).strip().casefold()
    if len(a) < 30 or len(b) < 30:
        return False
    a_words = a[-400:].split()
    b_words = b[:400].split()
    if len(a_words) < _CONTINUATION_MIN_OVERLAP_WORDS or len(b_words) < _CONTINUATION_MIN_OVERLAP_WORDS:
        return False
    max_k = min(len(a_words), len(b_words), 20)
    for k in range(max_k, _CONTINUATION_MIN_OVERLAP_WORDS - 1, -1):
        if a_words[-k:] == b_words[:k]:
            return True
    tail = a[-_CONTINUATION_TAIL_CHARS:].strip()
    if len(tail) >= 32 and tail in b[: _CONTINUATION_TAIL_CHARS * 2]:
        return True
    return False


# --- graph construction and anti-chaining splitting --------------------------


@dataclass
class _PairEdge:
    a: str
    b: str
    weight: float
    signals: set[str] = field(default_factory=set)
    details: list[dict[str, Any]] = field(default_factory=list)


def _add_edge(edges: dict[tuple[str, str], _PairEdge], u: str, v: str, *, weight: float, signal: str, detail: dict[str, Any] | None = None) -> None:
    if u == v:
        return
    a, b = (u, v) if u < v else (v, u)
    edge = edges.get((a, b))
    if edge is None:
        edge = _PairEdge(a=a, b=b, weight=weight)
        edges[(a, b)] = edge
    else:
        edge.weight = max(edge.weight, weight)
    edge.signals.add(signal)
    if detail is not None:
        edge.details.append({"signal": signal, **detail})


def _connected_components(nodes: Iterable[str], edges: Mapping[tuple[str, str], _PairEdge]) -> list[list[str]]:
    adj: dict[str, set[str]] = defaultdict(set)
    node_set = set(nodes)
    for a, b in edges:
        if a in node_set and b in node_set:
            adj[a].add(b)
            adj[b].add(a)
    visited: set[str] = set()
    components: list[list[str]] = []
    for node in sorted(adj):
        if node in visited:
            continue
        stack = [node]
        comp: list[str] = []
        visited.add(node)
        while stack:
            curr = stack.pop()
            comp.append(curr)
            for nxt in sorted(adj[curr]):
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append(nxt)
        if len(comp) >= 2:
            components.append(sorted(comp))
    return components


def _split_duplicate_component(component: list[str], edges: Mapping[tuple[str, str], _PairEdge], max_size: int) -> list[list[str]]:
    """Split an oversized duplicate component deterministically by edge similarity."""
    if len(component) <= max_size:
        return [sorted(component)]
    remaining = set(component)
    clusters: list[list[str]] = []
    while len(remaining) >= 2:
        rem_edges = [e for (a, b), e in edges.items() if a in remaining and b in remaining]
        if not rem_edges:
            break
        rem_edges.sort(key=lambda e: (-e.weight, e.a, e.b))
        seed = rem_edges[0]
        group = [seed.a, seed.b]
        group_set = {seed.a, seed.b}
        remaining.difference_update(group_set)
        while len(group) < max_size and remaining:
            best_node: str | None = None
            best_score: tuple[float, float, str] | None = None
            for cand in sorted(remaining):
                incident = [
                    edges[(min(cand, m), max(cand, m))]
                    for m in group
                    if (min(cand, m), max(cand, m)) in edges
                ]
                if not incident:
                    continue
                total_w = sum(e.weight for e in incident)
                max_w = max(e.weight for e in incident)
                key = (-total_w, -max_w, cand)
                if best_score is None or key < best_score:
                    best_score = key
                    best_node = cand
            if best_node is None:
                break
            group.append(best_node)
            group_set.add(best_node)
            remaining.remove(best_node)
        clusters.append(sorted(group))
    return clusters


def _split_compilation_component(
    component: list[str],
    seq_keys: Mapping[str, tuple[int, float, str]],
    max_size: int,
) -> list[list[str]]:
    """Split an oversized compilation component deterministically by sequence order."""
    ordered = sorted(component, key=lambda d: seq_keys.get(d, (10**9, 0.0, d)))
    n = len(ordered)
    if n <= max_size:
        return [ordered]
    chunks: list[list[str]] = []
    idx = 0
    while idx < n:
        rem = n - idx
        if rem <= max_size:
            chunks.append(ordered[idx:])
            break
        if rem - max_size == 1 and max_size > 2:
            take = max_size - 1
        else:
            take = max_size
        chunks.append(ordered[idx : idx + take])
        idx += take
    return [c for c in chunks if len(c) >= 2]


# --- data loading and pairwise signal matching -------------------------------


def _load_kb_docs(conn: sqlite3.Connection, kb_id: int) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, kb_id, url, canonical_url, title, author, published_at, fetched_at, raw_text, source_type, content_hash, lang, partial, meta, minhash, hidden, extraction_status "
        "FROM documents WHERE kb_id=? AND COALESCE(source_type, '') != ? ORDER BY id ASC",
        (int(kb_id), store_dm.COMPILED_SOURCE_TYPE),
    ).fetchall()
    docs: dict[str, dict[str, Any]] = {}
    for row in rows:
        item = {k: row[k] for k in row.keys()}
        item["meta_dict"] = _loads_meta(item.get("meta"))
        item["parsed_sig"] = _parse_sig(item.get("minhash"))
        item["canon_url"] = _canonical_doc_url(item)
        item["norm_title"] = _norm_text_key(item.get("title"))
        item["norm_author"] = _norm_author(item.get("author"))
        item["pub_ts"] = _parse_published_ts(item.get("published_at"))
        item["host"] = _url_host(item.get("url") or item.get("canonical_url"))
        dois, arxivs = _extract_identifiers(item)
        item["dois"] = dois
        item["arxivs"] = arxivs
        item["url_seq"] = _extract_url_sequence(item.get("url") or item.get("canonical_url"))
        item["title_seq"] = _extract_title_sequence(item.get("title"))
        docs[str(item["id"])] = item
    return docs


def _load_doc_entities(conn: sqlite3.Connection, kb_id: int, valid_doc_ids: set[str]) -> dict[str, set[str]]:
    doc_entities: dict[str, set[str]] = defaultdict(set)
    rows = conn.execute("SELECT id, sources FROM entities WHERE kb_id=? AND sources IS NOT NULL", (int(kb_id),)).fetchall()
    for row in rows:
        ent_id = str(row["id"])
        try:
            sources = json.loads(row["sources"])
        except (TypeError, ValueError):
            continue
        if not isinstance(sources, list):
            continue
        for src in sources:
            doc_id = str(src or "").strip()
            if doc_id and doc_id in valid_doc_ids:
                doc_entities[doc_id].add(ent_id)
    return doc_entities


def _load_doc_embeddings(conn: sqlite3.Connection, kb_id: int, valid_doc_ids: set[str]) -> dict[str, list[float]]:
    if not valid_doc_ids or is_kb_active_space_eos(conn, kb_id):
        return {}
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(embeddings)")}
    has_space = "space_id" in cols
    active_sid, _ = read_kb_embedding_spaces(conn, kb_id)
    pin = read_embed_pin(conn, kb_id)
    if has_space and active_sid and pin is not None:
        rows = conn.execute(
            "SELECT owner_id, vector FROM embeddings WHERE kb_id=? AND (space_id=? OR (space_id='' AND model=?))",
            (int(kb_id), active_sid, pin.model),
        ).fetchall()
    elif pin is not None:
        rows = conn.execute("SELECT owner_id, vector FROM embeddings WHERE kb_id=? AND model=?", (int(kb_id), pin.model)).fetchall()
    else:
        rows = conn.execute("SELECT owner_id, vector FROM embeddings WHERE kb_id=?", (int(kb_id),)).fetchall()

    doc_vecs: dict[str, list[float]] = {}
    summary_vecs: dict[str, list[float]] = {}
    for row in rows:
        owner_id = str(row["owner_id"] or "")
        blob = row["vector"]
        if not blob:
            continue
        vec = unpack_vector(blob)
        if not vec:
            continue
        if owner_id in valid_doc_ids:
            doc_vecs[owner_id] = vec
        elif owner_id.startswith("doc:"):
            did = owner_id[4:]
            if did in valid_doc_ids:
                doc_vecs[did] = vec
        elif owner_id.startswith("summary:"):
            did = owner_id[8:]
            if did in valid_doc_ids:
                summary_vecs[did] = vec
    for did, vec in summary_vecs.items():
        if did not in doc_vecs:
            doc_vecs[did] = vec
    return doc_vecs


def _collect_duplicate_edges(
    conn: sqlite3.Connection,
    kb_id: int,
    docs: dict[str, dict[str, Any]],
    settings: Mapping[str, Any],
    *,
    focus_doc_id: str | None = None,
) -> dict[tuple[str, str], _PairEdge]:
    edges: dict[tuple[str, str], _PairEdge] = {}
    doc_ids = sorted(docs)
    if len(doc_ids) < 2:
        return edges

    target_ids = [focus_doc_id] if (focus_doc_id and focus_doc_id in docs) else doc_ids

    def _in_scope(u: str, v: str) -> bool:
        return focus_doc_id is None or u == focus_doc_id or v == focus_doc_id

    # 1. Exact content_hash
    by_hash: dict[str, list[str]] = defaultdict(list)
    for did in doc_ids:
        ch = str(docs[did].get("content_hash") or "").strip()
        if ch:
            by_hash[ch].append(did)
    for ch, group in by_hash.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                if _in_scope(group[i], group[j]):
                    _add_edge(edges, group[i], group[j], weight=1.0, signal="content_hash", detail={"value": ch})

    # 2. Canonical URL under canonicalize_url
    by_url: dict[str, list[str]] = defaultdict(list)
    for did in doc_ids:
        cu = str(docs[did].get("canon_url") or "").strip()
        if cu:
            by_url[cu].append(did)
    for cu, group in by_url.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                if _in_scope(group[i], group[j]):
                    _add_edge(edges, group[i], group[j], weight=0.98, signal="canonical_url", detail={"value": cu})

    # 3. MinHash similarity >= threshold via document_minhash_bands LSH index
    mh_thresh = float(settings[KEY_MINHASH_THRESHOLD])
    mh_min_len = int(settings[KEY_MINHASH_MIN_LEN])
    for did in target_ids:
        doc = docs[did]
        if int(doc.get("partial") or 0) == 1 or len(str(doc.get("raw_text") or "")) < mh_min_len:
            continue
        sig = doc.get("parsed_sig")
        if not sig:
            continue
        lsh_hits = store_dm.find_lsh_candidates(conn, kb_id=kb_id, signature=sig, exclude_document_id=did)
        for other_id in lsh_hits:
            other = docs.get(other_id)
            if other is None:
                continue
            if int(other.get("partial") or 0) == 1 or len(str(other.get("raw_text") or "")) < mh_min_len:
                continue
            other_sig = other.get("parsed_sig")
            if not other_sig:
                continue
            score = minhash_estimate(sig, other_sig)
            if score >= mh_thresh:
                _add_edge(edges, did, other_id, weight=float(score), signal="minhash_lsh", detail={"score": round(score, 4)})

    # 4. Shared entity Jaccard >= setting
    ent_thresh = float(settings[KEY_ENTITY_JACCARD_THRESHOLD])
    ent_min_shared = int(settings[KEY_ENTITY_MIN_SHARED])
    doc_entities = _load_doc_entities(conn, kb_id, set(docs))
    ent_to_docs: dict[str, list[str]] = defaultdict(list)
    for did, ents in doc_entities.items():
        for eid in ents:
            ent_to_docs[eid].append(did)
    shared_counts: dict[tuple[str, str], int] = defaultdict(int)
    for eid, holders in ent_to_docs.items():
        if len(holders) < 2:
            continue
        holders_sorted = sorted(holders)
        for i in range(len(holders_sorted)):
            for j in range(i + 1, len(holders_sorted)):
                u, v = holders_sorted[i], holders_sorted[j]
                if _in_scope(u, v):
                    shared_counts[(u, v)] += 1
    for (u, v), shared_n in shared_counts.items():
        if shared_n < ent_min_shared:
            continue
        union_n = len(doc_entities[u] | doc_entities[v])
        if union_n <= 0:
            continue
        jacc = shared_n / union_n
        if jacc >= ent_thresh:
            _add_edge(edges, u, v, weight=float(jacc), signal="entity_jaccard", detail={"jaccard": round(jacc, 4), "shared": shared_n})

    # 5. Document/summary embedding Top-K cosine neighbors >= setting
    emb_thresh = float(settings[KEY_EMBED_COSINE_THRESHOLD])
    emb_top_k = int(settings[KEY_EMBED_TOP_K])
    doc_vecs = _load_doc_embeddings(conn, kb_id, set(docs))
    if len(doc_vecs) >= 2:
        vec_ids = sorted(doc_vecs)
        for did in target_ids:
            vec = doc_vecs.get(did)
            if vec is None:
                continue
            scored: list[tuple[float, str]] = []
            for other_id in vec_ids:
                if other_id == did:
                    continue
                other_vec = doc_vecs[other_id]
                if len(other_vec) != len(vec):
                    continue
                sim = _cosine(vec, other_vec)
                if sim >= emb_thresh:
                    scored.append((sim, other_id))
            scored.sort(key=lambda item: (-item[0], item[1]))
            for sim, other_id in scored[:emb_top_k]:
                _add_edge(edges, did, other_id, weight=float(sim), signal="embedding_cosine", detail={"cosine": round(sim, 4)})

    # 6. Normalized title + author + close published date window
    date_window_s = float(settings[KEY_DATE_WINDOW_DAYS]) * 86400.0
    by_title_author: dict[tuple[str, str], list[str]] = defaultdict(list)
    for did in doc_ids:
        nt = docs[did]["norm_title"]
        na = docs[did]["norm_author"]
        if nt and na and docs[did]["pub_ts"] is not None:
            by_title_author[(nt, na)].append(did)
    for (nt, na), group in by_title_author.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                u, v = group[i], group[j]
                if not _in_scope(u, v):
                    continue
                ts_u = docs[u]["pub_ts"]
                ts_v = docs[v]["pub_ts"]
                if ts_u is not None and ts_v is not None and abs(ts_u - ts_v) <= date_window_s:
                    u_seq_u, u_seq_v = docs[u]["url_seq"], docs[v]["url_seq"]
                    if u_seq_u is not None and u_seq_v is not None and u_seq_u[0] == u_seq_v[0] and u_seq_u[1] != u_seq_v[1]:
                        continue
                    _add_edge(edges, u, v, weight=0.90, signal="title_author_date", detail={"title": nt[:80], "author": na[:60]})

    # 7. Matching DOI or arXiv ID
    by_doi: dict[str, list[str]] = defaultdict(list)
    by_arxiv: dict[str, list[str]] = defaultdict(list)
    for did in doc_ids:
        for doi in docs[did]["dois"]:
            by_doi[doi].append(did)
        for ax in docs[did]["arxivs"]:
            by_arxiv[ax].append(did)
    for doi, group in by_doi.items():
        if len(group) >= 2:
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    if _in_scope(group[i], group[j]):
                        _add_edge(edges, group[i], group[j], weight=0.96, signal="doi_match", detail={"doi": doi})
    for ax, group in by_arxiv.items():
        if len(group) >= 2:
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    if _in_scope(group[i], group[j]):
                        _add_edge(edges, group[i], group[j], weight=0.95, signal="arxiv_match", detail={"arxiv_id": ax})

    return edges


def _collect_compilation_edges(
    conn: sqlite3.Connection,
    kb_id: int,
    docs: dict[str, dict[str, Any]],
    settings: Mapping[str, Any],
    *,
    focus_doc_id: str | None = None,
) -> tuple[dict[tuple[str, str], _PairEdge], dict[str, tuple[int, float, str]]]:
    edges: dict[tuple[str, str], _PairEdge] = {}
    seq_keys: dict[str, tuple[int, float, str]] = {}
    visible_ids = [did for did in sorted(docs) if int(docs[did].get("hidden") or 0) == 0]
    if len(visible_ids) < 2:
        return edges, seq_keys

    if focus_doc_id is not None and focus_doc_id not in visible_ids:
        return edges, seq_keys

    def _in_scope(u: str, v: str) -> bool:
        return focus_doc_id is None or u == focus_doc_id or v == focus_doc_id

    def _set_seq(did: str, seq_num: int) -> None:
        ts = docs[did]["pub_ts"]
        if ts is None:
            f_val = docs[did].get("fetched_at")
            ts = float(f_val) if f_val is not None else 0.0
        prev = seq_keys.get(did)
        cand = (int(seq_num), float(ts), did)
        if prev is None or cand < prev:
            seq_keys[did] = cand

    for did in visible_ids:
        ts = docs[did]["pub_ts"]
        if ts is None:
            f_val = docs[did].get("fetched_at")
            ts = float(f_val) if f_val is not None else 0.0
        seq_keys[did] = (10**9, float(ts), did)

    # 1. URL sequence (page=N, /N/, -part-N, p=N)
    by_url_stem: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for did in visible_ids:
        u_seq = docs[did]["url_seq"]
        if u_seq is not None:
            stem, seq_num = u_seq
            by_url_stem[stem].append((seq_num, did))
    for stem, entries in by_url_stem.items():
        if len({s for s, _ in entries}) < 2:
            continue
        for seq_num, did in entries:
            _set_seq(did, seq_num)
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                s_i, d_i = entries[i]
                s_j, d_j = entries[j]
                if s_i != s_j and _in_scope(d_i, d_j):
                    _add_edge(edges, d_i, d_j, weight=0.95, signal="url_sequence", detail={"stem": stem, "seq_a": s_i, "seq_b": s_j})

    # 2. Title sequence marker with matching stem + author (or host when author is absent on both)
    by_title_stem: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    for did in visible_ids:
        t_seq = docs[did]["title_seq"]
        if t_seq is None:
            continue
        stem, seq_num = t_seq
        na = docs[did]["norm_author"]
        scope_key = f"author:{na}" if na else f"host:{docs[did]['host']}"
        if not na and not docs[did]["host"]:
            scope_key = "global"
        by_title_stem[(stem, scope_key)].append((seq_num, did))
    for (stem, scope_key), entries in by_title_stem.items():
        if len({s for s, _ in entries}) < 2:
            continue
        for seq_num, did in entries:
            _set_seq(did, seq_num)
        for i in range(len(entries)):
            for j in range(i + 1, len(entries)):
                s_i, d_i = entries[i]
                s_j, d_j = entries[j]
                if s_i != s_j and _in_scope(d_i, d_j):
                    _add_edge(edges, d_i, d_j, weight=0.92, signal="title_sequence", detail={"stem": stem, "scope": scope_key, "seq_a": s_i, "seq_b": s_j})

    # 3. Partial document + continuation
    for i in range(len(visible_ids)):
        for j in range(i + 1, len(visible_ids)):
            u, v = visible_ids[i], visible_ids[j]
            if not _in_scope(u, v):
                continue
            du, dv = docs[u], docs[v]
            if int(du.get("partial") or 0) == 0 and int(dv.get("partial") or 0) == 0:
                continue
            tu = str(du.get("raw_text") or "")
            tv = str(dv.get("raw_text") or "")
            if _has_tail_head_continuation(tu, tv):
                _add_edge(edges, u, v, weight=0.88, signal="partial_continuation", detail={"order": [u, v]})
            elif _has_tail_head_continuation(tv, tu):
                _add_edge(edges, v, u, weight=0.88, signal="partial_continuation", detail={"order": [v, u]})
            elif du["norm_author"] and du["norm_author"] == dv["norm_author"] and du["norm_title"] and du["norm_title"] == dv["norm_title"]:
                _add_edge(edges, u, v, weight=0.82, signal="partial_continuation", detail={"title": du["norm_title"][:80]})

    # 4. Consecutive posts by one author/channel
    consec_window = float(settings[KEY_CONSECUTIVE_WINDOW_SECONDS])
    by_channel: dict[tuple[str, str], list[tuple[float, str]]] = defaultdict(list)
    for did in visible_ids:
        doc = docs[did]
        meta = doc["meta_dict"]
        channel = _norm_author(str(meta.get("channel") or meta.get("thread_id") or ""))
        na = doc["norm_author"]
        actor_key = na or channel
        if not actor_key:
            continue
        source_scope = channel or doc["host"] or str(doc.get("source_type") or "")
        ts = doc["pub_ts"]
        if ts is None and (channel or str(doc.get("source_type") or "") in ("xcom", "telegram")) and doc.get("fetched_at") is not None:
            ts = float(doc["fetched_at"])
        if ts is None:
            continue
        by_channel[(actor_key, source_scope)].append((float(ts), did))
    for (actor_key, source_scope), items in by_channel.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x[0], x[1]))
        for idx in range(len(items) - 1):
            ts_a, d_a = items[idx]
            ts_b, d_b = items[idx + 1]
            if abs(ts_b - ts_a) <= consec_window and _in_scope(d_a, d_b):
                _add_edge(edges, d_a, d_b, weight=0.80, signal="consecutive_posts", detail={"actor": actor_key, "scope": source_scope})

    # 5. Same domain + same author + close publication date window
    date_window_s = float(settings[KEY_DATE_WINDOW_DAYS]) * 86400.0
    by_domain_author: dict[tuple[str, str], list[tuple[float, str]]] = defaultdict(list)
    for did in visible_ids:
        doc = docs[did]
        if doc["host"] and doc["norm_author"] and doc["pub_ts"] is not None:
            by_domain_author[(doc["host"], doc["norm_author"])].append((float(doc["pub_ts"]), did))
    for (host, na), items in by_domain_author.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x[0], x[1]))
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                ts_i, d_i = items[i]
                ts_j, d_j = items[j]
                if ts_j - ts_i > date_window_s:
                    break
                if _in_scope(d_i, d_j):
                    _add_edge(edges, d_i, d_j, weight=0.78, signal="domain_author_window", detail={"host": host, "author": na[:60]})

    # 6. Sequential filenames in same raw_inbox upload batch
    inbox_rows = conn.execute(
        "SELECT source, user_id, file_name, document_id, received_at FROM raw_inbox "
        "WHERE kb_id=? AND document_id IS NOT NULL AND file_name IS NOT NULL ORDER BY received_at ASC, id ASC",
        (int(kb_id),),
    ).fetchall()
    visible_set = set(visible_ids)
    by_batch_stem: dict[tuple[str, Any, str], list[tuple[float, int, str]]] = defaultdict(list)
    for row in inbox_rows:
        did = str(row["document_id"] or "")
        if did not in visible_set:
            continue
        f_seq = _extract_filename_sequence(row["file_name"])
        if f_seq is None:
            continue
        stem, seq_num = f_seq
        received = float(row["received_at"]) if row["received_at"] is not None else 0.0
        by_batch_stem[(str(row["source"] or ""), row["user_id"], stem)].append((received, seq_num, did))
    for (source_val, _uid, stem), items in by_batch_stem.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x[0], x[1], x[2]))
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                r_i, s_i, d_i = items[i]
                r_j, s_j, d_j = items[j]
                if abs(r_j - r_i) > _BATCH_WINDOW_SECONDS:
                    break
                if d_i != d_j and s_i != s_j and _in_scope(d_i, d_j):
                    _set_seq(d_i, s_i)
                    _set_seq(d_j, s_j)
                    _add_edge(edges, d_i, d_j, weight=0.93, signal="raw_inbox_batch", detail={"source": source_val, "stem": stem, "seq_a": s_i, "seq_b": s_j})

    return edges, seq_keys


# --- open-merge expansion and invariant checks (§6.2) ------------------------


def check_candidate_invariants(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    kind: str,
    member_ids: Sequence[str],
    allow_supersede: bool = True,
    is_followup: bool = False,
) -> tuple[str, str | None, int | None]:
    """Evaluate Section 6.2 hard invariants for a candidate set.

    Returns ``('ok', None, supersedes_merge_id)``, ``('wait', 'extraction_pending', None)``, or ``('close', fail_reason, None)``.
    """
    ok, fail_reason, supersedes_id = store_dm.check_merge_invariants(
        conn,
        kb_id=int(kb_id),
        kind=kind,
        member_ids=member_ids,
        allow_supersede=allow_supersede,
    )
    if ok:
        return "ok", None, supersedes_id
    if fail_reason == "extraction_pending":
        return "wait", fail_reason, None
    if is_followup and fail_reason == "merge_excluded":
        unique_ids = [str(x) for x in dict.fromkeys(member_ids) if str(x).strip()]
        ph = ",".join("?" for _ in unique_ids)
        open_rows = conn.execute(
            f"SELECT DISTINCT m.id, m.kind FROM document_merges m JOIN document_merge_members mm ON mm.merge_id = m.id WHERE m.split_at IS NULL AND mm.document_id IN ({ph})",
            tuple(unique_ids),
        ).fetchall()
        if not open_rows:
            return "ok", None, None
        return "close", "member_already_merged", None
    return "close", fail_reason, None


def _expand_with_open_merge(
    conn: sqlite3.Connection,
    kb_id: int,
    kind: str,
    cluster: list[str],
    docs: Mapping[str, Mapping[str, Any]],
    *,
    max_size: int,
) -> list[str] | None:
    """Include existing members when a cluster touches one open merge of the same kind (Section 7.4)."""
    ph = ",".join("?" for _ in cluster)
    open_rows = conn.execute(
        f"SELECT DISTINCT m.id, m.kind FROM document_merges m JOIN document_merge_members mm ON mm.merge_id = m.id "
        f"WHERE m.kb_id=? AND m.split_at IS NULL AND mm.document_id IN ({ph})",
        (int(kb_id), *cluster),
    ).fetchall()
    if not open_rows:
        return cluster
    if len(open_rows) > 1 or str(open_rows[0]["kind"]) != kind:
        return None
    merge_id = int(open_rows[0]["id"])
    existing_members = [
        str(r[0])
        for r in conn.execute("SELECT document_id FROM document_merge_members WHERE merge_id=? ORDER BY position ASC, document_id ASC", (merge_id,)).fetchall()
    ]
    merged_set = set(cluster) | set(existing_members)
    if len(merged_set) <= len(existing_members):
        return None
    if len(merged_set) > max_size:
        return None
    if kind == "compilation" and any(int(docs.get(did, {}).get("hidden") or 0) == 1 for did in merged_set):
        return None
    return sorted(merged_set)


def _summarize_cluster_signals(
    kind: str,
    cluster: Sequence[str],
    edges: Mapping[tuple[str, str], _PairEdge],
    *,
    suggested_order: Sequence[str] | None = None,
) -> dict[str, Any]:
    member_set = set(cluster)
    signal_names: set[str] = set()
    details: list[dict[str, Any]] = []
    max_score = 0.0
    for (a, b), edge in sorted(edges.items()):
        if a in member_set and b in member_set:
            signal_names.update(edge.signals)
            max_score = max(max_score, edge.weight)
            if len(details) < 12:
                details.append({"pair": [a, b], "signals": sorted(edge.signals), "weight": round(edge.weight, 4)})
    payload: dict[str, Any] = {
        "kind": kind,
        "reasons": sorted(signal_names),
        "max_score": round(max_score, 4),
        "details": details,
    }
    if suggested_order is not None:
        payload["suggested_order"] = list(suggested_order)
    return payload


def _store_clusters(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    kind: str,
    clusters: Sequence[list[str]],
    edges: Mapping[tuple[str, str], _PairEdge],
    docs: Mapping[str, Mapping[str, Any]],
    max_size: int,
    seq_keys: Mapping[str, tuple[int, float, str]] | None,
    defer_pending: bool,
    now: float,
    seen_set_keys: set[str],
    result: DetectResult,
) -> None:
    for raw_cluster in clusters:
        expanded = _expand_with_open_merge(conn, kb_id, kind, raw_cluster, docs, max_size=max_size)
        if expanded is None or len(expanded) < 2:
            result.skipped += 1
            continue
        if kind == "compilation":
            expanded = [d for d in expanded if int(docs.get(d, {}).get("hidden") or 0) == 0]
            if len(expanded) < 2:
                result.skipped += 1
                continue
        set_key = store_dm.compute_set_key(expanded)
        if set_key in seen_set_keys:
            result.skipped += 1
            continue

        status, fail_reason, _ = check_candidate_invariants(conn, kb_id=kb_id, kind=kind, member_ids=expanded, allow_supersede=True)
        if status == "close":
            result.skipped += 1
            continue
        if status == "wait" and defer_pending:
            result.skipped += 1
            continue

        suggested_order: list[str] | None = None
        if kind == "compilation" and seq_keys is not None:
            suggested_order = sorted(expanded, key=lambda d: seq_keys.get(d, (10**9, 0.0, d)))
        signals = _summarize_cluster_signals(kind, expanded, edges, suggested_order=suggested_order)
        cand_id = store_dm.create_candidate(conn, kb_id=kb_id, member_ids=expanded, signals=signals, now=now)
        if cand_id is None:
            result.skipped += 1
            continue
        seen_set_keys.add(set_key)
        result.created.append(cand_id)
        if kind == "duplicate":
            result.duplicate_candidates += 1
        else:
            result.compilation_candidates += 1


# --- public detection and revision hooks -------------------------------------


def detect_candidates_for_kb(
    conn: sqlite3.Connection,
    kb_id: int,
    *,
    focus_doc_id: str | None = None,
    defer_pending: bool = False,
    now: float | None = None,
) -> DetectResult:
    """Detect deterministic duplicate and compilation candidates in ``kb_id`` (no model calls)."""
    kb_id = int(kb_id)
    ts = time.time() if now is None else float(now)
    settings = read_settings(conn)
    backfill = backfill_minhash_bands(conn, kb_id=kb_id)
    docs = _load_kb_docs(conn, kb_id)

    result = DetectResult(documents_scanned=len(docs), bands_backfilled=int(backfill["filled"]))
    if len(docs) < 2:
        return result
    if focus_doc_id is not None and focus_doc_id not in docs:
        return result

    dup_max = int(settings[KEY_MAX_DUPLICATE_CLUSTER])
    comp_max = int(settings[KEY_MAX_COMPILATION_CLUSTER])

    dup_edges = _collect_duplicate_edges(conn, kb_id, docs, settings, focus_doc_id=focus_doc_id)
    dup_components = _connected_components(docs.keys(), dup_edges)
    dup_clusters: list[list[str]] = []
    for comp in dup_components:
        dup_clusters.extend(_split_duplicate_component(comp, dup_edges, dup_max))

    comp_edges, seq_keys = _collect_compilation_edges(conn, kb_id, docs, settings, focus_doc_id=focus_doc_id)
    comp_components = _connected_components(docs.keys(), comp_edges)
    comp_clusters: list[list[str]] = []
    for comp in comp_components:
        comp_clusters.extend(_split_compilation_component(comp, seq_keys, comp_max))

    seen_set_keys: set[str] = set()
    _store_clusters(
        conn,
        kb_id=kb_id,
        kind="duplicate",
        clusters=dup_clusters,
        edges=dup_edges,
        docs=docs,
        max_size=dup_max,
        seq_keys=None,
        defer_pending=defer_pending,
        now=ts,
        seen_set_keys=seen_set_keys,
        result=result,
    )
    _store_clusters(
        conn,
        kb_id=kb_id,
        kind="compilation",
        clusters=comp_clusters,
        edges=comp_edges,
        docs=docs,
        max_size=comp_max,
        seq_keys=seq_keys,
        defer_pending=defer_pending,
        now=ts,
        seen_set_keys=seen_set_keys,
        result=result,
    )
    if result.created:
        conn.commit()
    return result


def detect_candidates_for_document(
    conn: sqlite3.Connection,
    kb_id: int,
    document_id: str,
    *,
    is_revision: bool = False,
    defer_pending: bool = False,
    now: float | None = None,
) -> DetectResult:
    """Sync LSH bands and run deterministic candidate detection for one document (and open-merge re-verification on revision)."""
    kb_id = int(kb_id)
    doc_id = str(document_id)
    ts = time.time() if now is None else float(now)
    row = conn.execute("SELECT id, title, raw_text, minhash, source_type FROM documents WHERE id=? AND kb_id=?", (doc_id, kb_id)).fetchone()
    if row is not None and str(row["source_type"] or "") != store_dm.COMPILED_SOURCE_TYPE:
        sync_document_minhash_and_bands(
            conn,
            doc_id,
            kb_id=kb_id,
            title=str(row["title"] or ""),
            raw_text=str(row["raw_text"] or ""),
            minhash_json=row["minhash"],
        )
        conn.commit()
    if is_revision:
        reverify_open_merge_after_revision(conn, kb_id=kb_id, document_id=doc_id, now=ts)
    return detect_candidates_for_kb(conn, kb_id, focus_doc_id=doc_id, defer_pending=defer_pending, now=ts)


def reverify_open_merge_after_revision(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    document_id: str,
    now: float | None = None,
) -> int | None:
    """Re-check deterministic signals of an open merge when ``document_id`` was revised (Section 7.4).

    If the deterministic signals no longer hold across the open merge, register a re-verification candidate for the sweep.
    """
    kb_id = int(kb_id)
    doc_id = str(document_id)
    ts = time.time() if now is None else float(now)
    merge = store_dm.open_merge_for_document(conn, doc_id)
    if merge is None or int(merge["kb_id"]) != kb_id:
        return None
    merge_id = int(merge["id"])
    kind = str(merge["kind"])
    member_ids = [str(m["document_id"]) for m in merge["members"]]
    if len(member_ids) < 2:
        return None

    docs = _load_kb_docs(conn, kb_id)
    subset_docs = {did: docs[did] for did in member_ids if did in docs}
    if len(subset_docs) < 2:
        return None
    settings = read_settings(conn)

    if kind == "duplicate":
        edges = _collect_duplicate_edges(conn, kb_id, subset_docs, settings)
    else:
        edges, _ = _collect_compilation_edges(conn, kb_id, subset_docs, settings)

    # Check if the revised document still connects to at least one other member in the open merge.
    still_connected = any((min(doc_id, other), max(doc_id, other)) in edges for other in subset_docs if other != doc_id)
    if still_connected:
        return None

    cand_id = store_dm.create_candidate(
        conn,
        kb_id=kb_id,
        member_ids=member_ids,
        signals={
            "kind": kind,
            "reverify_merge_id": merge_id,
            "reason": "member_revised",
            "revised_document_id": doc_id,
            "signals_failed": True,
        },
        now=ts,
    )
    if cand_id is not None:
        conn.commit()
    return cand_id


def post_ingest_candidate_check(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    document_id: str,
    inbox_id: int | None = None,
) -> DetectResult | None:
    """Non-fatal candidate hook called after ingest completes."""
    del inbox_id
    try:
        return detect_candidates_for_document(conn, int(kb_id), str(document_id), is_revision=False)
    except Exception as exc:  # noqa: BLE001 - candidate check must never fail ingest
        try:
            if conn.in_transaction:
                conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.warning("document merge candidate check after ingest of %s failed: %s: %s", document_id, type(exc).__name__, exc)
        return None


def post_revision_candidate_check(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    document_id: str,
    inbox_id: int | None = None,
) -> DetectResult | None:
    """Non-fatal candidate and open-merge re-verification hook called after document revision."""
    del inbox_id
    try:
        return detect_candidates_for_document(conn, int(kb_id), str(document_id), is_revision=True)
    except Exception as exc:  # noqa: BLE001 - candidate check must never fail revision
        try:
            if conn.in_transaction:
                conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.warning("document merge candidate check after revision of %s failed: %s: %s", document_id, type(exc).__name__, exc)
        return None
