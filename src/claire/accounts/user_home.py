"""User Home (``/@{username}/``) ActivityPub profile, always-public KB summary, and public outbox timeline builders."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
import html
import json
import re
import sqlite3
import time
from typing import Any
from urllib.parse import urlsplit

import nh3

from ..api.federation_routes import published_text_languages
from ..federation.lead_mentions import split_lead_mentions
from ..federation import moderation
from ..federation import notes as note_text
from ..federation import opinions as opinions_mod
from ..store import accounts as accounts_store
from ..store import db as dbm
from ..store.document_renditions import published_title
from ..store import federation as federation_store
from ..store import federation_client as client_store
from ..store import federation_notes as notes_store
from ..store import federation_opinions as opinions_store
from ..store import federation_polls as polls_store
from ..store import federation_profile_media as profile_media_store
from ..store import federation_quotes as quotes_store
from ..store import permalinks
from ..store.knowledge_base import KnowledgeBaseInfo
from ..store.queries import document_merge_metadata, documents_count

__all__ = [
    "TIMELINE_DEFAULT_LIMIT",
    "TIMELINE_KINDS",
    "TIMELINE_MAX_LIMIT",
    "build_user_home_profile",
    "build_user_home_thread",
    "build_user_home_timeline",
    "extract_field_urls",
    "format_field_value_html",
    "load_user_home_thread_frame",
]

TIMELINE_DEFAULT_LIMIT = 20
TIMELINE_MAX_LIMIT = 50
TIMELINE_KINDS: tuple[str, ...] = ("all", "note", "article", "media", "poll", "reply", "quote", "pinned")
_ARTICLE_SUMMARY_MAX_CHARS = 500
_REPLY_TO_EXCERPT_MAX_CHARS = 200
_MAX_ANCESTORS = 16
_LOCAL_REPLY_DEPTH = 8
_FIELD_URL_RE = re.compile(r"""https?://[^\s<>"']+""")


def _trim_field_url(raw: str) -> tuple[str, str]:
    trailing = ""
    while raw and raw[-1] in ".,;:!?)":
        if raw.endswith(")") and raw.count("(") >= raw.count(")"):
            break
        trailing = raw[-1] + trailing
        raw = raw[:-1]
    return raw, trailing


def extract_field_urls(fields: Sequence[dict[str, Any]] | None) -> list[str]:
    """Extract unique valid http(s) URLs from up to 4 profile fields for ``<link rel="me">`` tags."""
    if not fields:
        return []
    urls: list[str] = []
    seen: set[str] = set()
    for entry in fields[:4]:
        if not isinstance(entry, dict):
            continue
        value = entry.get("value")
        if not isinstance(value, str) or not value:
            continue
        for match in _FIELD_URL_RE.finditer(value):
            raw, _trailing = _trim_field_url(match.group(0))
            if not raw:
                continue
            try:
                parsed = urlsplit(raw)
            except ValueError:
                continue
            if parsed.scheme in ("http", "https") and parsed.netloc and raw not in seen:
                seen.add(raw)
                urls.append(raw)
    return urls


def format_field_value_html(value: str) -> str:
    """Escape a profile field value as HTML and linkify http/https URLs with ``rel="me"``."""
    out: list[str] = []
    cursor = 0
    for match in _FIELD_URL_RE.finditer(value):
        start, end = match.span()
        raw, trailing = _trim_field_url(match.group(0))
        out.append(html.escape(value[cursor:start], quote=False))
        try:
            parsed = urlsplit(raw)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.scheme in ("http", "https") and parsed.netloc:
            safe_href = html.escape(raw, quote=True)
            out.append(f'<a href="{safe_href}" target="_blank" rel="nofollow noopener noreferrer me" translate="no">{html.escape(raw, quote=False)}</a>{html.escape(trailing, quote=False)}')
        else:
            out.append(html.escape(match.group(0), quote=False))
        cursor = end
    out.append(html.escape(value[cursor:], quote=False))
    return "".join(out)


def _profile_media_view(origin: str, item: profile_media_store.ProfileMedia | None) -> dict[str, Any] | None:
    if item is None:
        return None
    return {
        "url": f"{origin.rstrip('/')}/media/federation/{item.media_id}",
        "media_type": item.media_type,
        "width": item.width,
        "height": item.height,
        "blurhash": item.blurhash,
    }


def _is_actor(account: accounts_store.Account | None) -> bool:
    return account is not None and account.status == "active" and bool(account.username)


def _segments_and_mentions(content_html: str) -> dict[str, Any]:
    """Split leading mentions from HTML and convert remaining text into safe segments."""
    mentions, rest = split_lead_mentions(content_html or "")
    return {"text": opinions_mod.text_segments(rest), "lead_mentions": mentions}


def _plain_excerpt(segments: list[list[dict[str, str]]], max_chars: int = _REPLY_TO_EXCERPT_MAX_CHARS) -> str:
    """Flatten plain text segments into a single excerpt capped at ``max_chars``."""
    paragraphs = [" ".join("".join(seg["text"] for seg in para).split()) for para in segments]
    plain = " ".join(p for p in paragraphs if p)
    return plain[:max_chars]


def _claire_hosts(conn: sqlite3.Connection) -> set[str]:
    return {str(row[0]) for row in conn.execute("SELECT domain FROM federation_known_servers WHERE software_name='claire-bible'")}


def _active_actor_ids(conn: sqlite3.Connection) -> set[int]:
    return {int(row[0]) for row in conn.execute("SELECT id FROM accounts WHERE status='active' AND username IS NOT NULL")}


def _origin_kind(author_iri: str, *, origin: str, claire_hosts: set[str]) -> tuple[bool, str]:
    local = author_iri.startswith(f"{origin}/")
    if local:
        return True, "local"
    host = federation_store.iri_host(author_iri)
    return False, "claire" if host in claire_hosts else "remote"


def _parse_local_object_id(iri: str, *, origin: str) -> int | None:
    prefix = f"{origin}/ap/objects/"
    if not iri.startswith(prefix):
        return None
    tail = iri[len(prefix) :]
    return int(tail) if tail.isascii() and tail.isdigit() and tail[0] != "0" and len(tail) <= 19 else None


def _public_article_row(conn: sqlite3.Connection, obj: federation_store.FederationObject) -> sqlite3.Row | None:
    if obj.withdrawn_at is not None:
        return None
    kb_row = conn.execute("SELECT is_public FROM knowledge_bases WHERE id=?", (obj.kb_id,)).fetchone()
    if kb_row is None or int(kb_row[0]) != 1:
        return None
    doc = dbm.get_document_row(conn, obj.document_id, kb_id=obj.kb_id)
    if doc is None or doc["hidden"]:
        return None
    return doc


def _resolve_own_post(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account: accounts_store.Account,
    post_id: int,
) -> tuple[str, Any, sqlite3.Row | None, float] | None:
    """Return ``('Article', obj, doc, published_at)`` or ``('Note', note, None, published_at)`` when visible."""
    if not _is_actor(account):
        return None
    obj = federation_store.get_object(conn, post_id)
    if obj is not None:
        if int(obj.account_id) != int(account.id):
            return None
        doc = _public_article_row(conn, obj)
        if doc is None:
            return None
        return ("Article", obj, doc, float(obj.published_at))
    if client_conn is None:
        return None
    note = notes_store.get_note(client_conn, post_id)
    if note is None or int(note.account_id) != int(account.id) or note.deleted_at is not None or note.visibility not in ("public", "unlisted"):
        return None
    return ("Note", note, None, float(note.published_at))


def _note_permalink(conn: sqlite3.Connection, origin: str, public_id: int, account_id: int) -> str | None:
    """The permalink of a note. A note that has no address token gets one, with a short write connection to the same database."""
    token = permalinks.token_of(conn, "note", str(public_id))
    if token is None:
        db_file = permalinks.database_file(conn)
        token = None if db_file is None else permalinks.ensure_note_token(db_file, public_id, account_id)
    return None if token is None else permalinks.permalink_url(origin, token)


def _has_merge_state_table(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_merge_state' LIMIT 1").fetchone() is not None


def _is_folded_merge_role(conn: sqlite3.Connection, document_id: str, *, has_dms: bool) -> bool:
    if not has_dms:
        return False
    row = conn.execute("SELECT role FROM document_merge_state WHERE document_id = ?", (str(document_id),)).fetchone()
    return row is not None and str(row[0]) in ("copy", "part", "retired")


def _count_visible_articles(conn: sqlite3.Connection, account_id: int, *, has_dms: bool) -> int:
    dms_join = " LEFT JOIN document_merge_state dms ON dms.document_id = fo.document_id" if has_dms else ""
    dms_filter = " AND (dms.role IS NULL OR dms.role NOT IN ('copy', 'part', 'retired'))" if has_dms else ""
    row = conn.execute(
        f"SELECT COUNT(*) FROM federation_objects fo "
        f"JOIN knowledge_bases kb ON kb.id = fo.kb_id "
        f"JOIN documents d ON d.id = fo.document_id AND d.kb_id = fo.kb_id{dms_join} "
        f"WHERE fo.account_id = ? AND fo.withdrawn_at IS NULL AND kb.is_public = 1 AND COALESCE(d.hidden, 0) = 0{dms_filter}",
        (int(account_id),),
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _article_excerpt(raw: str | None) -> str:
    collapsed = " ".join((raw or "").split())
    if len(collapsed) <= _ARTICLE_SUMMARY_MAX_CHARS:
        return collapsed
    cut = collapsed[:_ARTICLE_SUMMARY_MAX_CHARS].rsplit(" ", 1)[0]
    return (cut or collapsed[:_ARTICLE_SUMMARY_MAX_CHARS]) + "…"


def _monthly_post_window(now: float) -> tuple[list[str], float, float]:
    """Return the 12 UTC ``YYYY-MM`` month labels (oldest to newest) and half-open Unix bounds ``[start, end)``."""
    dt = datetime.fromtimestamp(now, UTC)
    cur_index = dt.year * 12 + (dt.month - 1)
    months: list[str] = []
    for offset in range(11, -1, -1):
        year, month0 = divmod(cur_index - offset, 12)
        months.append(f"{year:04d}-{month0 + 1:02d}")
    start_year, start_month0 = divmod(cur_index - 11, 12)
    end_year, end_month0 = divmod(cur_index + 1, 12)
    start_ts = datetime(start_year, start_month0 + 1, 1, tzinfo=UTC).timestamp()
    end_ts = datetime(end_year, end_month0 + 1, 1, tzinfo=UTC).timestamp()
    return months, start_ts, end_ts


def _article_stats(conn: sqlite3.Connection, account_id: int, *, has_dms: bool, start_ts: float, end_ts: float) -> tuple[int, float | None, dict[str, int]]:
    dms_join = " LEFT JOIN document_merge_state dms ON dms.document_id = fo.document_id" if has_dms else ""
    dms_filter = " AND (dms.role IS NULL OR dms.role NOT IN ('copy', 'part', 'retired'))" if has_dms else ""
    base_where = (
        f"FROM federation_objects fo "
        f"JOIN knowledge_bases kb ON kb.id = fo.kb_id "
        f"JOIN documents d ON d.id = fo.document_id AND d.kb_id = fo.kb_id{dms_join} "
        f"WHERE fo.account_id = ? AND fo.withdrawn_at IS NULL AND kb.is_public = 1 AND COALESCE(d.hidden, 0) = 0{dms_filter}"
    )
    total_row = conn.execute(f"SELECT COUNT(*), MAX(fo.published_at) {base_where}", (int(account_id),)).fetchone()
    total = int(total_row[0]) if total_row and total_row[0] is not None else 0
    last_at = float(total_row[1]) if total_row and total_row[1] is not None else None
    monthly: dict[str, int] = {}
    for ym, cnt in conn.execute(
        f"SELECT strftime('%Y-%m', fo.published_at, 'unixepoch') AS ym, COUNT(*) {base_where} AND fo.published_at >= ? AND fo.published_at < ? GROUP BY ym",
        (int(account_id), start_ts, end_ts),
    ).fetchall():
        if ym:
            monthly[str(ym)] = int(cnt)
    return total, last_at, monthly


def _note_stats(client_conn: sqlite3.Connection | None, account_id: int, *, start_ts: float, end_ts: float) -> tuple[int, float | None, dict[str, int]]:
    if client_conn is None:
        return 0, None, {}
    total_row = client_conn.execute(
        "SELECT COUNT(*), MAX(published_at) FROM federation_notes WHERE account_id = ? AND deleted_at IS NULL AND visibility IN ('public', 'unlisted')",
        (int(account_id),),
    ).fetchone()
    total = int(total_row[0]) if total_row and total_row[0] is not None else 0
    last_at = float(total_row[1]) if total_row and total_row[1] is not None else None
    monthly: dict[str, int] = {}
    for ym, cnt in client_conn.execute(
        "SELECT strftime('%Y-%m', published_at, 'unixepoch') AS ym, COUNT(*) FROM federation_notes WHERE account_id = ? AND deleted_at IS NULL AND visibility IN ('public', 'unlisted') AND published_at >= ? AND published_at < ? GROUP BY ym",
        (int(account_id), start_ts, end_ts),
    ).fetchall():
        if ym:
            monthly[str(ym)] = int(cnt)
    return total, last_at, monthly


def _pinned_count(client_conn: sqlite3.Connection | None, account_id: int) -> int:
    if client_conn is None:
        return 0
    row = client_conn.execute(
        "SELECT COUNT(*) FROM federation_notes WHERE account_id = ? AND deleted_at IS NULL AND pinned_at IS NOT NULL AND visibility IN ('public', 'unlisted')",
        (int(account_id),),
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _featured_tags(client_conn: sqlite3.Connection | None, account_id: int, *, limit: int = 12) -> list[dict[str, Any]]:
    """Return top public hashtags of an account as ``[{"name": ..., "count": ...}]``."""
    if client_conn is None:
        return []
    counts: dict[str, int] = {}
    rows = client_conn.execute(
        "SELECT tags_json FROM federation_notes WHERE account_id = ? AND deleted_at IS NULL AND visibility = 'public' AND tags_json != '[]'",
        (int(account_id),),
    ).fetchall()
    for (raw_tags,) in rows:
        try:
            parsed = json.loads(str(raw_tags))
        except ValueError:
            continue
        if not isinstance(parsed, list):
            continue
        seen_in_note: set[str] = set()
        for tag in parsed:
            if not isinstance(tag, str):
                continue
            norm = note_text.normalize_hashtag(tag)
            if norm and norm not in seen_in_note:
                seen_in_note.add(norm)
                counts[norm] = counts.get(norm, 0) + 1
    top = sorted(counts.items(), key=lambda entry: (-entry[1], entry[0]))[:limit]
    return [{"name": name, "count": count} for name, count in top]


def _note_media_views(raw_obj: notes_store.Note) -> list[dict[str, Any]]:
    return [
        {
            "id": a.get("id"),
            "kind": a.get("kind") or "image",
            "url": a.get("url"),
            "poster_url": a.get("poster_url"),
            "duration": a.get("duration"),
            "media_type": a.get("media_type"),
            "width": a.get("width"),
            "height": a.get("height"),
            "blurhash": a.get("blurhash"),
            "alt_text": a.get("name") or "",
            "focal_point": a.get("focal_point"),
        }
        for a in (raw_obj.attachments or [])[:4]
        if isinstance(a, dict)
    ]


def build_user_home_profile(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account: accounts_store.Account,
    personal_kb: KnowledgeBaseInfo | None,
    origin: str,
    handle_host: str,
    now: float | None = None,
) -> dict[str, Any]:
    """Build the public ActivityPub actor profile and always-public personal KB summary."""
    has_dms = _has_merge_state_table(conn)
    actor: dict[str, Any] | None = None
    if _is_actor(account):
        username = str(account.username)
        now_ts = time.time() if now is None else float(now)
        months, start_ts, end_ts = _monthly_post_window(now_ts)
        followers_count = federation_store.count_followers(conn, account.id)
        following_count = client_store.count_accepted_following(client_conn, account.id) if client_conn is not None else 0
        public_articles, last_article_at, article_months = _article_stats(conn, account.id, has_dms=has_dms, start_ts=start_ts, end_ts=end_ts)
        own_notes, last_note_at, note_months = _note_stats(client_conn, account.id, start_ts=start_ts, end_ts=end_ts)
        last_candidates = [ts for ts in (last_article_at, last_note_at) if ts is not None]
        last_post_at = max(last_candidates) if last_candidates else None
        monthly_posts = [
            {
                "month": month,
                "count": note_months.get(month, 0) + article_months.get(month, 0),
                "notes": note_months.get(month, 0),
                "articles": article_months.get(month, 0),
            }
            for month in months
        ]
        media_map = profile_media_store.list_account_profile_media(conn, account.id)
        actor = {
            "public_id": str(account.public_id),
            "username": username,
            "display_name": account.display_name or username,
            "handle": f"@{username}@{handle_host}",
            "actor_url": f"{origin}/ap/actors/{account.public_id}",
            "profile_url": f"{origin}/@{username}/",
            "summary": account.summary or "",
            "avatar": _profile_media_view(origin, media_map.get("avatar")),
            "header": _profile_media_view(origin, media_map.get("header")),
            "fields": [{"name": str(f.get("name") or ""), "value": str(f.get("value") or "")} for f in account.profile_fields[:4]],
            "indexable": bool(account.indexable),
            "activated_at": account.activated_at,
            "discoverable": bool(account.profile_public),
            "hide_collections": bool(getattr(account, "hide_collections", False)),
            "manually_approves_followers": False,
            "followers_count": followers_count,
            "following_count": following_count,
            "notes_count": own_notes,
            "articles_count": public_articles,
            "outbox_count": public_articles + own_notes,
            "pinned_count": _pinned_count(client_conn, account.id),
            "featured_tags": _featured_tags(client_conn, account.id),
            "last_post_at": last_post_at,
            "monthly_posts": monthly_posts,
        }

    kb_summary: dict[str, Any] | None = None
    if personal_kb is not None:
        counts = dbm.counts(conn, include_hidden=False, kb_id=personal_kb.id)
        logical_docs = documents_count(conn, include_hidden=False, kb_id=personal_kb.id)
        dms_join = " LEFT JOIN document_merge_state dms ON dms.document_id = d.id" if has_dms else ""
        dms_filter = " AND (dms.role IS NULL OR dms.role NOT IN ('copy', 'part', 'retired'))" if has_dms else ""
        last_row = conn.execute(
            f"SELECT MAX(d.fetched_at) FROM documents d{dms_join} WHERE d.kb_id=? AND COALESCE(d.hidden, 0)=0{dms_filter}",
            (personal_kb.id,),
        ).fetchone()
        last_ingest_at = float(last_row[0]) if last_row and last_row[0] is not None else None
        kb_summary = {
            "label": personal_kb.label,
            "is_public": bool(personal_kb.is_public),
            "documents": int(logical_docs),
            "entities": int(counts.get("entities", 0)),
            "relations": int(counts.get("relations", 0)),
            "last_ingest_at": last_ingest_at,
        }

    return {"actor": actor, "kb_summary": kb_summary}


def _render_article_item(
    conn: sqlite3.Connection,
    *,
    origin: str,
    raw_obj: federation_store.FederationObject,
    doc: sqlite3.Row,
) -> dict[str, Any]:
    public_id = int(raw_obj.public_id)
    address_token = permalinks.token_of(conn, "document", raw_obj.document_id)
    share_url = None if address_token is None else permalinks.permalink_url(origin, address_token)
    # The first line of a published object: the title of the 대표 정리본 body, else the document title (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV5).
    title = published_title(doc["title"], doc["detail"])
    excerpt = _article_excerpt(dbm.latest_extraction_summary(conn, raw_obj.document_id, kb_id=raw_obj.kb_id))
    summary_text = excerpt or title
    content_html = nh3.clean(f"<p>{html.escape(summary_text)}</p>") if summary_text else ""
    merge_meta, member_count = document_merge_metadata(conn, raw_obj.document_id, include_hidden=False, kb_id=raw_obj.kb_id, include_members=True)
    return {
        "id": str(public_id),
        "kind": "Article",
        "object_url": f"{origin}/ap/objects/{public_id}",
        "title": title,
        "summary_text": summary_text,
        "content_html": content_html,
        "share_url": share_url,
        "document_id": str(raw_obj.document_id),
        "source_type": str(doc["source_type"] or ""),
        "member_count": member_count,
        "merge": merge_meta,
        "published_at": raw_obj.published_at,
        "updated_at": raw_obj.updated_at,
        "edited_at": None,
        "sensitive": False,
        "cw_summary": None,
        # The language of the text of the card (the summary, else the title): the content language of the object (contract 1.27).
        "language": published_text_languages(doc, body=doc["detail"], summary=excerpt or None)[1],
        "tags": [],
        "media": [],
        "poll": None,
        "pinned": False,
        "pinned_at": None,
        "visibility": "public",
        "in_reply_to": None,
        "quote_policy": federation_store.DOCUMENT_QUOTE_POLICY,
        "quote": None,
        "likes": 0,
        "announces": 0,
        "quotes": 0,
        "replies": 0,
        "reply_preview": [],
        "reply_to": None,
    }


def _render_note_item(
    conn: sqlite3.Connection,
    *,
    origin: str,
    account: accounts_store.Account,
    raw_obj: notes_store.Note,
    client_conn: sqlite3.Connection | None = None,
    own_votes: list[int] | None = None,
) -> dict[str, Any]:
    public_id = int(raw_obj.public_id)
    poll_source = polls_store.compute_own_poll_tally(client_conn, raw_obj) if (client_conn is not None and raw_obj.poll is not None) else raw_obj.poll
    visibility = raw_obj.visibility if raw_obj.visibility in ("public", "unlisted") else "public"
    return {
        "id": str(public_id),
        "kind": "Note",
        "object_url": f"{origin}/ap/objects/{public_id}",
        "title": None,
        "summary_text": None,
        "content_html": nh3.clean(raw_obj.content_html),
        # The permalink of the note: the same field and the same form as for a document (PERMALINK_UNIFICATION_DESIGN.md U10).
        "share_url": _note_permalink(conn, origin, public_id, account.id),
        "document_id": None,
        "source_type": None,
        "published_at": raw_obj.published_at,
        "updated_at": raw_obj.updated_at,
        "edited_at": raw_obj.edited_at,
        "sensitive": bool(raw_obj.sensitive),
        "cw_summary": raw_obj.summary,
        "language": raw_obj.language,
        "tags": list(raw_obj.tags),
        "media": _note_media_views(raw_obj),
        "poll": polls_store.normalize_poll_view(poll_source, own_votes=own_votes),
        "pinned": raw_obj.pinned_at is not None,
        "pinned_at": raw_obj.pinned_at,
        "visibility": visibility,
        "in_reply_to": raw_obj.in_reply_to_iri,
        "quote_policy": raw_obj.quote_policy,
        "quote": None if raw_obj.quote_of_iri is None else {"iri": raw_obj.quote_of_iri, "state": raw_obj.quote_state},
        "likes": 0,
        "announces": 0,
        "quotes": 0,
        "replies": 0,
        "reply_preview": [],
        "reply_to": None,
    }


def _local_reply_entries(
    client_conn: sqlite3.Connection,
    conn: sqlite3.Connection,
    parents: list[str],
    *,
    origin: str,
    handle_host: str,
    actor_ids: set[int],
    owner_actor_iri: str,
    object_iri: str,
) -> list[dict[str, Any]]:
    """Return local active-actor note replies to ``parents``, oldest first."""
    out: list[dict[str, Any]] = []
    for start in range(0, len(parents), 500):
        part = parents[start : start + 500]
        marks = ", ".join("?" for _ in part)
        rows = client_conn.execute(
            f"SELECT public_id, account_id, in_reply_to_iri FROM federation_notes WHERE in_reply_to_iri IN ({marks}) AND deleted_at IS NULL AND visibility IN ('public', 'unlisted') ORDER BY public_id",
            part,
        ).fetchall()
        account_list = sorted({int(r[1]) for r in rows if int(r[1]) in actor_ids})
        avatar_by_account: dict[int, str] = {}
        if account_list and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_profile_media'").fetchone() is not None:
            a_marks = ", ".join("?" for _ in account_list)
            for aid, media_id in conn.execute(f"SELECT account_id, media_id FROM federation_profile_media WHERE slot='avatar' AND account_id IN ({a_marks})", account_list).fetchall():
                avatar_by_account[int(aid)] = f"{origin.rstrip('/')}/media/federation/{media_id}"
        for public_id, account_id, parent in rows:
            if int(account_id) not in actor_ids:
                continue
            note = notes_store.get_note(client_conn, int(public_id))
            row = conn.execute("SELECT public_id, username, display_name FROM accounts WHERE id=?", (int(account_id),)).fetchone()
            if note is None or row is None:
                continue
            actor_iri = f"{origin}/ap/actors/{row[0]}"
            iri = f"{origin}/ap/objects/{public_id}"
            parent_str = str(parent)
            out.append(
                {
                    "iri": iri,
                    "parent": parent_str,
                    "depth": 0,
                    "kind": "reply",
                    "local": True,
                    "origin_kind": "local",
                    "own_continuation": parent_str == object_iri and actor_iri == owner_actor_iri,
                    "hideable": False,
                    "hidden": False,
                    "author": {"iri": actor_iri, "name": row[2] or row[1], "handle": f"@{row[1]}@{handle_host}", "avatar_url": avatar_by_account.get(int(account_id))},
                    "url": iri,
                    "summary": note.summary,
                    "sensitive": bool(note.sensitive),
                    "language": note.language,
                    "published": note.published_at,
                    **_segments_and_mentions(note.content_html),
                    "attachments": 0,
                    "frame_url": None,
                }
            )
    return out


def _limited_opinion_iris(conn: sqlite3.Connection, client_conn: sqlite3.Connection, opinions: list[opinions_store.Opinion], *, origin: str, reader_account_id: int | None) -> set[str]:
    """The addresses of the opinions that the severity ``limit`` hides from the reader (``moderation.limit_hides``). An opinion of an account of this server is not limited."""
    hidden_authors: dict[str, bool] = {}
    found: set[str] = set()
    for opinion in opinions:
        if opinion.author_iri.startswith(f"{origin}/"):
            continue
        if opinion.author_iri not in hidden_authors:
            hidden_authors[opinion.author_iri] = moderation.limit_hides(conn, client_conn, account_id=reader_account_id, author_iri=opinion.author_iri)
        if hidden_authors[opinion.author_iri]:
            found.add(opinion.opinion_iri)
    return found


def _collect_thread_replies(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection,
    *,
    object_iri: str,
    owner_actor_iri: str,
    origin: str,
    handle_host: str,
    claire_hosts: set[str],
    actor_ids: set[int],
    moderator: bool,
    frame_base: str | None,
    frame_url_fn: Callable[[str], str] | None,
    reader_account_id: int | None,
) -> tuple[list[dict[str, Any]], int]:
    """Build DFS-ordered replies for ``object_iri`` plus the visible quote count.

    ``reader_account_id`` is the account that reads, or ``None`` for a reader that is not signed in. An opinion of an author on a host with the severity ``limit`` is not in the result and not in the quote count when the reader does not follow the author (``moderation.limit_hides``), as in ``opinions.opinions_view``.
    """
    all_opinions = opinions_store.opinions_of(client_conn, object_iri, include_hidden=True)
    seen = {o.opinion_iri for o in all_opinions}
    limited = _limited_opinion_iris(conn, client_conn, all_opinions, origin=origin, reader_account_id=reader_account_id)
    shown_opinions = [o for o in all_opinions if o.opinion_iri not in limited]
    quotes_count = sum(1 for o in shown_opinions if o.kind == "quote" and o.hidden_at is None)

    entries: list[dict[str, Any]] = []
    for opinion in shown_opinions:
        if opinion.kind != "reply":
            continue
        is_hidden = opinion.hidden_at is not None
        if is_hidden and not moderator:
            continue
        local, origin_kind = _origin_kind(opinion.author_iri, origin=origin, claire_hosts=claire_hosts)
        frame_url = (
            frame_url_fn(opinion.opinion_iri)
            if frame_url_fn is not None
            else (None if frame_base is None else f"{frame_base}/{opinions_store.opinion_key(opinion.opinion_iri)}")
        )
        entries.append(
            {
                "iri": opinion.opinion_iri,
                "parent": opinion.parent_iri,
                "depth": 0,
                "kind": "reply",
                "local": local,
                "origin_kind": origin_kind,
                "own_continuation": opinion.parent_iri == object_iri and opinion.author_iri == owner_actor_iri,
                "hideable": True,
                "hidden": is_hidden,
                "author": {"iri": opinion.author_iri, "name": opinion.author_name, "handle": opinion.author_handle},
                "url": opinion.url or opinion.opinion_iri,
                "summary": opinion.summary,
                "sensitive": opinion.sensitive,
                "language": opinion.language,
                "published": opinion.published,
                **_segments_and_mentions(opinion.content_html),
                "attachments": len(opinion.attachments),
                "frame_url": frame_url,
            }
        )

    frontier = [object_iri, *(o.opinion_iri for o in shown_opinions if o.hidden_at is None)]
    for _ in range(_LOCAL_REPLY_DEPTH):
        if not frontier:
            break
        batch = [
            item
            for item in _local_reply_entries(
                client_conn,
                conn,
                frontier,
                origin=origin,
                handle_host=handle_host,
                actor_ids=actor_ids,
                owner_actor_iri=owner_actor_iri,
                object_iri=object_iri,
            )
            if item["iri"] not in seen
        ]
        if not batch:
            break
        seen.update(item["iri"] for item in batch)
        entries.extend(batch)
        frontier = [item["iri"] for item in batch]

    by_iri = {item["iri"]: item for item in entries}
    roots: list[dict[str, Any]] = []
    children: dict[str, list[dict[str, Any]]] = {}
    for item in entries:
        parent = item["parent"]
        if parent == object_iri or parent not in by_iri:
            roots.append(item)
        else:
            children.setdefault(parent, []).append(item)

    sort_key = lambda item: (item["published"] or 0.0, item["iri"])
    roots.sort(key=sort_key)
    for child_list in children.values():
        child_list.sort(key=sort_key)

    ordered: list[dict[str, Any]] = []
    visited: set[str] = set()

    def _walk(nodes: list[dict[str, Any]], depth: int) -> None:
        for node in nodes:
            iri = node["iri"]
            if iri in visited:
                continue
            visited.add(iri)
            node["depth"] = depth
            ordered.append(node)
            _walk(children.get(iri, []), depth + 1)

    _walk(roots, 0)
    return ordered, quotes_count


def _preview_entry(reply: dict[str, Any]) -> dict[str, Any]:
    return {
        "iri": reply["iri"],
        "parent": reply["parent"],
        "local": reply["local"],
        "origin_kind": reply["origin_kind"],
        "author": reply["author"],
        "url": reply["url"],
        "summary": reply["summary"],
        "sensitive": reply["sensitive"],
        "language": reply["language"],
        "published": reply["published"],
        "text": reply["text"],
        "lead_mentions": reply["lead_mentions"],
        "attachments": reply["attachments"],
        "frame_url": reply["frame_url"],
    }


def _resolve_parent_post(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    iri: str,
    account: accounts_store.Account,
    ancestors_by_iri: dict[str, opinions_store.Opinion],
    origin: str,
    handle_host: str,
    claire_hosts: set[str],
    frame_base: str | None,
    frame_url_fn: Callable[[str], str] | None,
) -> tuple[dict[str, Any] | None, bool, str | None]:
    """Resolve one parent IRI to ``(entry_dict, is_own, next_parent_iri)`` or ``(None, False, None)``."""
    owner_actor_iri = f"{origin}/ap/actors/{account.public_id}"
    owner_avatar_row = (
        conn.execute("SELECT media_id FROM federation_profile_media WHERE account_id=? AND slot='avatar'", (int(account.id),)).fetchone()
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_profile_media'").fetchone() is not None
        else None
    )
    owner_author = {
        "iri": owner_actor_iri,
        "name": account.display_name or account.username,
        "handle": f"@{account.username}@{handle_host}",
        "avatar_url": None if owner_avatar_row is None else f"{origin.rstrip('/')}/media/federation/{owner_avatar_row[0]}",
    }
    pid = _parse_local_object_id(iri, origin=origin)
    if pid is not None:
        obj = federation_store.get_object(conn, pid)
        if obj is not None:
            doc = _public_article_row(conn, obj)
            if int(obj.account_id) == int(account.id):
                if doc is None:
                    return None, False, None
                title = published_title(doc["title"], doc["detail"])
                excerpt = _article_excerpt(dbm.latest_extraction_summary(conn, obj.document_id, kb_id=obj.kb_id))
                summary_text = excerpt or title
                content_html = nh3.clean(f"<p>{html.escape(summary_text)}</p>") if summary_text else ""
                token = permalinks.token_of(conn, "document", obj.document_id)
                url = iri if token is None else permalinks.permalink_url(origin, token)
                entry = {
                    "state": "available",
                    "iri": iri,
                    "local": True,
                    "origin_kind": "local",
                    "author": owner_author,
                    "url": url,
                    "summary": None,
                    "sensitive": False,
                    "language": published_text_languages(doc, body=doc["detail"], summary=excerpt or None)[1],
                    "published": obj.published_at,
                    **_segments_and_mentions(content_html),
                    "attachments": 0,
                    "frame_url": None,
                }
                return entry, True, None
            if doc is None:
                return None, False, None
        elif client_conn is not None:
            note = notes_store.get_note(client_conn, pid)
            if note is not None:
                if note.deleted_at is not None or note.visibility not in ("public", "unlisted"):
                    return None, False, None
                if int(note.account_id) == int(account.id):
                    entry = {
                        "state": "available",
                        "iri": iri,
                        "local": True,
                        "origin_kind": "local",
                        "author": owner_author,
                        "url": iri,
                        "summary": note.summary,
                        "sensitive": bool(note.sensitive),
                        "language": note.language,
                        "published": note.published_at,
                        **_segments_and_mentions(note.content_html),
                        "attachments": 0,
                        "frame_url": None,
                    }
                    return entry, True, note.in_reply_to_iri

    anc = ancestors_by_iri.get(iri)
    if anc is not None:
        local, okind = _origin_kind(anc.author_iri, origin=origin, claire_hosts=claire_hosts)
        frame_url = (
            frame_url_fn(anc.opinion_iri)
            if frame_url_fn is not None
            else (None if frame_base is None else f"{frame_base}/{opinions_store.opinion_key(anc.opinion_iri)}")
        )
        entry = {
            "state": "available",
            "iri": anc.opinion_iri,
            "local": local,
            "origin_kind": okind,
            "author": {"iri": anc.author_iri, "name": anc.author_name, "handle": anc.author_handle},
            "url": anc.url or anc.opinion_iri,
            "summary": anc.summary,
            "sensitive": anc.sensitive,
            "language": anc.language,
            "published": anc.published,
            **_segments_and_mentions(anc.content_html),
            "attachments": len(anc.attachments),
            "frame_url": frame_url,
        }
        return entry, False, anc.parent_iri or None

    if client_conn is not None:
        row = client_conn.execute(
            "SELECT object_iri, url, author_iri, author_json, summary, sensitive, content_html, language, attachments_json, in_reply_to_iri, published_at "
            "FROM federation_timeline_items WHERE account_id=? AND object_iri=? AND visibility IN ('public', 'unlisted')",
            (account.id, iri),
        ).fetchone()
        if row is not None:
            import json

            obj_iri, item_url, author_iri, author_json, summary, sensitive, content_html, language, attachments_json, in_reply_to_iri, published_at = tuple(row)
            try:
                author = json.loads(author_json)
            except ValueError:
                author = {}
            try:
                attachments = json.loads(attachments_json or "[]")
            except ValueError:
                attachments = []
            author_iri_str = str(author_iri)
            local, okind = _origin_kind(author_iri_str, origin=origin, claire_hosts=claire_hosts)
            entry = {
                "state": "available",
                "iri": str(obj_iri),
                "local": local,
                "origin_kind": okind,
                "author": {"iri": author_iri_str, "name": author.get("name"), "handle": author.get("handle")},
                "url": item_url or str(obj_iri),
                "summary": summary,
                "sensitive": bool(sensitive),
                "language": language,
                "published": published_at,
                **_segments_and_mentions(str(content_html or "")),
                "attachments": len(attachments) if isinstance(attachments, list) else 0,
                "frame_url": None,
            }
            return entry, False, in_reply_to_iri or None

    return None, False, None


def _build_reply_to(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account: accounts_store.Account,
    object_iri: str,
    in_reply_to_iri: str | None,
    origin: str,
    handle_host: str,
    claire_hosts: set[str],
) -> dict[str, Any] | None:
    if not in_reply_to_iri:
        return None
    ancestors_by_iri = (
        {a.opinion_iri: a for a in opinions_store.ancestors_of(client_conn, object_iri)}
        if client_conn is not None
        else {}
    )
    entry, is_own, _next = _resolve_parent_post(
        conn,
        client_conn,
        iri=in_reply_to_iri,
        account=account,
        ancestors_by_iri=ancestors_by_iri,
        origin=origin,
        handle_host=handle_host,
        claire_hosts=claire_hosts,
        frame_base=None,
        frame_url_fn=None,
    )
    if entry is None:
        return {"iri": in_reply_to_iri, "own": False, "state": "unavailable"}
    if is_own:
        return {"iri": in_reply_to_iri, "own": True, "state": "available"}
    return {
        "iri": in_reply_to_iri,
        "own": False,
        "author": entry["author"],
        "text": _plain_excerpt(entry["text"]),
        "language": entry.get("language"),
        "state": "available",
    }


def _query_public_notes(
    client_conn: sqlite3.Connection,
    account_id: int,
    *,
    limit: int,
    max_id: int | None,
    kind: str,
    exclude_replies: bool,
    tag: str | None,
) -> tuple[list[notes_store.Note], int]:
    """Query public or unlisted own notes matching ``kind``, ``exclude_replies``, and ``tag``."""
    norm_tag = note_text.normalize_hashtag(tag.strip().lstrip("#\uff03")) if tag else None
    if kind == "pinned":
        pinned = notes_store.list_pinned_notes(client_conn, account_id, limit=5)
        if exclude_replies:
            pinned = [n for n in pinned if n.in_reply_to_iri is None]
        if norm_tag:
            pinned = [n for n in pinned if any(note_text.normalize_hashtag(t) == norm_tag for t in n.tags)]
        total = len(pinned)
        if max_id is not None:
            pinned = [n for n in pinned if n.public_id < max_id]
        return pinned[: limit + 1], total

    clauses = "account_id=? AND deleted_at IS NULL AND visibility IN ('public', 'unlisted')"
    params: list[Any] = [account_id]
    if kind == "media":
        clauses += " AND attachments_json != '[]' AND attachments_json != ''"
    elif kind == "poll":
        clauses += " AND poll_json IS NOT NULL"
    elif kind == "reply":
        clauses += " AND in_reply_to_iri IS NOT NULL"
    elif kind == "quote":
        clauses += " AND quote_of_iri IS NOT NULL"
    if exclude_replies:
        clauses += " AND in_reply_to_iri IS NULL"
    if norm_tag:
        clauses += " AND tags_json != '[]'"
        all_rows = client_conn.execute(f"SELECT {notes_store._NOTE_COLUMNS} FROM federation_notes WHERE {clauses} ORDER BY public_id DESC", params).fetchall()
        matched = [notes_store._note(r) for r in all_rows]
        matched = [n for n in matched if any(note_text.normalize_hashtag(t) == norm_tag for t in n.tags)]
        total = len(matched)
        if max_id is not None:
            matched = [n for n in matched if n.public_id < max_id]
        return matched[: limit + 1], total

    total = int(client_conn.execute(f"SELECT COUNT(*) FROM federation_notes WHERE {clauses}", params).fetchone()[0])
    page_clauses = clauses
    page_params = list(params)
    if max_id is not None:
        page_clauses += " AND public_id < ?"
        page_params.append(max_id)
    rows = client_conn.execute(f"SELECT {notes_store._NOTE_COLUMNS} FROM federation_notes WHERE {page_clauses} ORDER BY public_id DESC LIMIT ?", (*page_params, limit + 1)).fetchall()
    return [notes_store._note(r) for r in rows], total


def build_user_home_timeline(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account: accounts_store.Account,
    origin: str,
    limit: int = TIMELINE_DEFAULT_LIMIT,
    max_id: int | None = None,
    kind: str | None = None,
    exclude_replies: bool = False,
    tag: str | None = None,
    now: float | None = None,
    handle_host: str | None = None,
    thread_prefix: str | None = None,
    frame_url_fn_factory: Callable[[str], Callable[[str], str] | None] | None = None,
    reader_account_id: int | None,
) -> dict[str, Any]:
    """Build one cursor page of the merged public ActivityPub timeline (own Notes + public-KB Articles).

    ``reader_account_id`` is the account that reads, or ``None`` for a reader that is not signed in: the reply counts and previews do not have the opinions that the severity ``limit`` hides from that reader.
    """
    if not _is_actor(account):
        return {"items": [], "total": 0, "next_max_id": None}

    norm_origin = origin.rstrip("/")
    norm_host = handle_host or urlsplit(norm_origin).netloc
    prefix = f"/@{account.username}" if thread_prefix is None else thread_prefix
    clamped_limit = max(1, min(TIMELINE_MAX_LIMIT, int(limit)))
    norm_kind = kind if kind in TIMELINE_KINDS else "all"
    norm_tag = tag.strip().lstrip("#\uff03") if isinstance(tag, str) and tag.strip() else None
    _ = time.time() if now is None else now

    has_dms = _has_merge_state_table(conn)
    articles: list[federation_store.FederationObject] = []
    article_total = 0
    if norm_kind in ("all", "article") and not norm_tag:
        article_total = _count_visible_articles(conn, account.id, has_dms=has_dms)
        cursor_max_id = max_id
        batch_size = max(clamped_limit + 1, 20)
        while len(articles) < clamped_limit + 1:
            batch = federation_store.list_objects(
                conn,
                account.id,
                limit=batch_size,
                max_id=cursor_max_id,
                public_themes_only=True,
            )
            if not batch:
                break
            for obj in batch:
                cursor_max_id = obj.public_id
                doc = dbm.get_document_row(conn, obj.document_id, kb_id=obj.kb_id)
                if doc is None or doc["hidden"] or _is_folded_merge_role(conn, obj.document_id, has_dms=has_dms):
                    continue
                articles.append(obj)
                if len(articles) >= clamped_limit + 1:
                    break
            if len(batch) < batch_size:
                break

    notes: list[notes_store.Note] = []
    note_total = 0
    if client_conn is not None and norm_kind != "article":
        notes, note_total = _query_public_notes(
            client_conn,
            account.id,
            limit=clamped_limit,
            max_id=max_id,
            kind=norm_kind,
            exclude_replies=exclude_replies,
            tag=norm_tag,
        )

    candidates: list[tuple[int, str, Any]] = []
    for obj in articles:
        candidates.append((obj.public_id, "Article", obj))
    for note in notes:
        candidates.append((note.public_id, "Note", note))
    if norm_kind != "pinned":
        candidates.sort(key=lambda entry: entry[0], reverse=True)

    owner_actor_iri = f"{norm_origin}/ap/actors/{account.public_id}"
    own_votes_map: dict[str, list[int]] = {}
    if client_conn is not None and reader_account_id is not None and int(reader_account_id) == int(account.id):
        poll_iris = [f"{norm_origin}/ap/objects/{note.public_id}" for note in notes if note.poll is not None]
        if poll_iris:
            own_votes_map = polls_store.own_votes_map(client_conn, account.id, poll_iris, owner_actor_iri)

    rendered_items: list[dict[str, Any]] = []
    public_ids_for_counts: list[int] = []
    has_more = False

    for public_id, entry_kind, raw_obj in candidates:
        if len(rendered_items) >= clamped_limit:
            has_more = True
            break
        if entry_kind == "Article":
            doc = dbm.get_document_row(conn, raw_obj.document_id, kb_id=raw_obj.kb_id)
            if doc is None or doc["hidden"]:
                continue
            public_ids_for_counts.append(public_id)
            rendered_items.append(_render_article_item(conn, origin=norm_origin, raw_obj=raw_obj, doc=doc))
        else:
            public_ids_for_counts.append(public_id)
            object_url = f"{norm_origin}/ap/objects/{public_id}"
            rendered_items.append(
                _render_note_item(
                    conn,
                    origin=norm_origin,
                    account=account,
                    raw_obj=raw_obj,
                    client_conn=client_conn,
                    own_votes=own_votes_map.get(object_url),
                )
            )

    if client_conn is not None and public_ids_for_counts:
        reactions = client_store.count_object_reactions(client_conn, public_ids_for_counts)
        quotes = quotes_store.count_approved_quotes(client_conn, public_ids_for_counts)
        claire_hosts = _claire_hosts(conn)
        actor_ids = _active_actor_ids(conn)
        owner_actor_iri = f"{norm_origin}/ap/actors/{account.public_id}"
        for item in rendered_items:
            pid = int(item["id"])
            object_iri = item["object_url"]
            rx = reactions.get(pid, {"like": 0, "announce": 0})
            item["likes"] = int(rx.get("like", 0))
            item["announces"] = int(rx.get("announce", 0))
            item["quotes"] = int(quotes.get(pid, 0))
            frame_url_fn = None if frame_url_fn_factory is None else frame_url_fn_factory(object_iri)
            frame_base = None if frame_url_fn is not None else f"{prefix}/posts/{pid}/thread"
            replies, _ = _collect_thread_replies(
                conn,
                client_conn,
                object_iri=object_iri,
                owner_actor_iri=owner_actor_iri,
                origin=norm_origin,
                handle_host=norm_host,
                claire_hosts=claire_hosts,
                actor_ids=actor_ids,
                moderator=False,
                frame_base=frame_base,
                frame_url_fn=frame_url_fn,
                reader_account_id=reader_account_id,
            )
            item["replies"] = len(replies)
            item["reply_preview"] = [_preview_entry(r) for r in replies if r["parent"] == object_iri][:2]
            if item["kind"] == "Note" and item["in_reply_to"]:
                item["reply_to"] = _build_reply_to(
                    conn,
                    client_conn,
                    account=account,
                    object_iri=object_iri,
                    in_reply_to_iri=item["in_reply_to"],
                    origin=norm_origin,
                    handle_host=norm_host,
                    claire_hosts=claire_hosts,
                )

    next_max_id = rendered_items[-1]["id"] if has_more and rendered_items else None
    return {
        "items": rendered_items,
        "total": article_total + note_total,
        "next_max_id": next_max_id,
    }


def build_user_home_thread(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account: accounts_store.Account,
    post_id: int,
    origin: str,
    handle_host: str | None = None,
    actor_ids: set[int] | None = None,
    moderator: bool = False,
    frame_base: str | None = None,
    frame_url_fn: Callable[[str], str] | None = None,
    thread_prefix: str | None = None,
    now: float | None = None,
    reader_account_id: int | None,
) -> dict[str, Any] | None:
    """Build the full thread payload (post, ancestors, DFS replies, counts, refresh, moderation) or ``None`` if not visible.

    ``reader_account_id`` is the account that reads, or ``None`` for a reader that is not signed in. The replies and the counts do not have the opinions that the severity ``limit`` hides from that reader; this applies to a moderator too, as in ``opinions.opinions_view``.
    """
    resolved = _resolve_own_post(conn, client_conn, account=account, post_id=post_id)
    if resolved is None:
        return None
    entry_kind, raw_obj, doc, published = resolved
    norm_origin = origin.rstrip("/")
    norm_host = handle_host or urlsplit(norm_origin).netloc
    current_time = time.time() if now is None else now
    object_iri = f"{norm_origin}/ap/objects/{post_id}"
    prefix = f"/@{account.username}" if thread_prefix is None else thread_prefix
    effective_frame_base = frame_base if frame_base is not None else f"{prefix}/posts/{post_id}/thread"
    if frame_url_fn is not None:
        effective_frame_base = None

    if entry_kind == "Article":
        assert doc is not None
        post = _render_article_item(conn, origin=norm_origin, raw_obj=raw_obj, doc=doc)
    else:
        owner_actor_iri_for_poll = f"{norm_origin}/ap/actors/{account.public_id}"
        own_votes = None
        if client_conn is not None and raw_obj.poll is not None and reader_account_id is not None and int(reader_account_id) == int(account.id):
            own_votes = polls_store.own_votes_map(client_conn, account.id, [object_iri], owner_actor_iri_for_poll).get(object_iri)
        post = _render_note_item(conn, origin=norm_origin, account=account, raw_obj=raw_obj, client_conn=client_conn, own_votes=own_votes)

    claire_hosts = _claire_hosts(conn)
    active_actors = _active_actor_ids(conn) if actor_ids is None else actor_ids
    owner_actor_iri = f"{norm_origin}/ap/actors/{account.public_id}"

    replies: list[dict[str, Any]] = []
    ancestors: list[dict[str, Any]] = []
    quotes_count = 0
    reactions = {"like": 0, "announce": 0}
    approved_quotes = 0
    refresh: dict[str, Any] | None = None

    if client_conn is not None:
        opinions_store.request_fetch(client_conn, object_iri, own=True, object_published=published, now=current_time)
        replies, quotes_count = _collect_thread_replies(
            conn,
            client_conn,
            object_iri=object_iri,
            owner_actor_iri=owner_actor_iri,
            origin=norm_origin,
            handle_host=norm_host,
            claire_hosts=claire_hosts,
            actor_ids=active_actors,
            moderator=moderator,
            frame_base=effective_frame_base,
            frame_url_fn=frame_url_fn,
            reader_account_id=reader_account_id,
        )
        reactions = client_store.count_object_reactions(client_conn, [post_id])[post_id]
        approved_quotes = quotes_store.count_approved_quotes(client_conn, [post_id])[post_id]

        if entry_kind == "Note" and raw_obj.in_reply_to_iri:
            ancestors_by_iri = {a.opinion_iri: a for a in opinions_store.ancestors_of(client_conn, object_iri)}
            seen_ancestors = {object_iri}
            current_iri: str | None = raw_obj.in_reply_to_iri
            for _ in range(_MAX_ANCESTORS):
                if not current_iri or current_iri in seen_ancestors:
                    break
                seen_ancestors.add(current_iri)
                entry, _is_own, next_parent = _resolve_parent_post(
                    conn,
                    client_conn,
                    iri=current_iri,
                    account=account,
                    ancestors_by_iri=ancestors_by_iri,
                    origin=norm_origin,
                    handle_host=norm_host,
                    claire_hosts=claire_hosts,
                    frame_base=effective_frame_base,
                    frame_url_fn=frame_url_fn,
                )
                if entry is None:
                    ancestors.append({"iri": current_iri, "state": "unavailable"})
                    break
                ancestors.append(entry)
                current_iri = next_parent
            ancestors.reverse()
            post["reply_to"] = _build_reply_to(
                conn,
                client_conn,
                account=account,
                object_iri=object_iri,
                in_reply_to_iri=raw_obj.in_reply_to_iri,
                origin=norm_origin,
                handle_host=norm_host,
                claire_hosts=claire_hosts,
            )

        fetch = opinions_store.get_fetch(client_conn, object_iri)
        if fetch is not None:
            status = "running" if fetch.status == "pending" else fetch.status
            refresh = {
                "id": str(fetch.id),
                "status": status,
                "retry": opinions_mod.REFRESH_RETRY_SECONDS if status == "running" else 0,
                "result_count": fetch.result_count,
            }

    shown_replies = [r for r in replies if not r["hidden"]]
    post["likes"] = int(reactions.get("like", 0))
    post["announces"] = int(reactions.get("announce", 0))
    post["quotes"] = max(quotes_count, int(approved_quotes))
    post["replies"] = len(shown_replies)
    post["reply_preview"] = [_preview_entry(r) for r in shown_replies if r["parent"] == object_iri][:2]

    counts = {
        "replies": len(shown_replies),
        "quotes": post["quotes"],
        "likes": post["likes"],
        "shares": post["announces"],
    }
    return {
        "post": post,
        "ancestors": ancestors,
        "replies": replies,
        "counts": counts,
        "refresh": refresh,
        "moderation": {"url": "/api/federation/opinions/hide"} if moderator else None,
        "actions": None,
    }


def load_user_home_thread_frame(
    conn: sqlite3.Connection,
    client_conn: sqlite3.Connection | None,
    *,
    account: accounts_store.Account,
    post_id: int,
    key: str,
    origin: str,
    reader_account_id: int | None,
) -> opinions_store.Opinion | None:
    """Return the non-hidden opinion or ancestor row matching ``opinion_key(iri) == key`` under post visibility rules.

    ``reader_account_id`` is the account that reads, or ``None`` for a reader that is not signed in. An opinion that the severity ``limit`` hides from that reader has no frame, as it is not in the thread (``moderation.limit_hides``).
    """
    if client_conn is None or _resolve_own_post(conn, client_conn, account=account, post_id=post_id) is None:
        return None
    norm_origin = origin.rstrip("/")
    object_iri = f"{norm_origin}/ap/objects/{post_id}"
    for opinion in opinions_store.opinions_of(client_conn, object_iri, include_hidden=False):
        if opinions_store.opinion_key(opinion.opinion_iri) == key:
            if _limited_opinion_iris(conn, client_conn, [opinion], origin=norm_origin, reader_account_id=reader_account_id):
                return None
            return opinion
    for ancestor in opinions_store.ancestors_of(client_conn, object_iri):
        if opinions_store.opinion_key(ancestor.opinion_iri) == key:
            return ancestor
    return None
