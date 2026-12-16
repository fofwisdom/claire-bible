"""The opinions of a published object for its public page (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 B and D, phase E7a).

``opinions_view`` gives the JSON of the 의견 tab: the opinions with their parent, the counts, and the refresh state of the fetch (the Async Refreshes of Mastodon). The text of a remote post goes to the page as data, not as markup: ``text_segments`` converts the HTML of the remote server to paragraphs of text and ``http``/``https`` links, and the page makes text nodes and links from them (Section 5.11 D2). No other markup, image, or style of a remote server enters the page.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from ..store import federation as federation_store
from ..store import federation_client as client_store
from ..store import federation_notes as notes_store
from ..store import federation_opinions as opinions_store
from ..store import federation_quotes as quotes_store
from . import moderation
from . import portable
from .lead_mentions import split_lead_mentions

__all__ = ["ACTIVE_SECONDS", "REFRESH_MAX_OBJECTS", "REFRESH_RETRY_SECONDS", "active_objects", "daily_refresh", "opinions_view", "own_post", "purge_gone_objects", "text_segments"]

# The page asks again after this time while a fetch runs (Section 5.11 B6).
REFRESH_RETRY_SECONDS = 3
# The scheduled refresh (Section 5.11 E): the objects with activity in the last 7 days, 200 at most in one run.
ACTIVE_SECONDS = 7 * 24 * 3600.0
REFRESH_MAX_OBJECTS = 200
_BLOCK_TAGS = {"p", "div", "li", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "table", "tr"}
_MAX_TEXT = 20000


class _Segments(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[list[dict[str, str]]] = [[]]
        self.link: str | None = None
        self.skip = 0
        self.size = 0

    def _break(self) -> None:
        if self.paragraphs[-1]:
            self.paragraphs.append([])

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "template"):
            self.skip += 1
        elif tag == "br":
            self.paragraphs[-1].append({"text": "\n"})
        elif tag in _BLOCK_TAGS:
            self._break()
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            try:
                scheme = urlsplit(href).scheme.lower()
            except ValueError:
                scheme = ""
            self.link = href if scheme in ("http", "https") and len(href) <= 2048 else None

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "template"):
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK_TAGS:
            self._break()
        elif tag == "a":
            self.link = None

    def handle_data(self, data: str) -> None:
        if self.skip or not data or self.size >= _MAX_TEXT:
            return
        text = data[: _MAX_TEXT - self.size]
        self.size += len(text)
        last = self.paragraphs[-1]
        if self.link is not None:
            if last and last[-1].get("href") == self.link:
                last[-1]["text"] += text
            else:
                last.append({"text": text, "href": self.link})
        elif last and "href" not in last[-1] and last[-1]["text"] != "\n":
            last[-1]["text"] += text
        else:
            last.append({"text": text})


def text_segments(html: str) -> list[list[dict[str, str]]]:
    """The paragraphs of a remote post: each paragraph is a list of ``{"text"}`` and ``{"text", "href"}`` segments (``href`` only ``http`` or ``https``). An empty paragraph is not in the list."""
    parser = _Segments()
    parser.feed(html or "")
    parser.close()
    out = []
    for paragraph in parser.paragraphs:
        kept = [segment for segment in paragraph if segment["text"].strip() or segment["text"] == "\n"]
        while kept and kept[0]["text"] == "\n":
            kept.pop(0)
        while kept and kept[-1]["text"] == "\n":
            kept.pop()
        if kept:
            out.append(kept)
    return out


def _body(html: str) -> dict[str, Any]:
    """``text`` (the paragraphs of ``text_segments``) and ``lead_mentions``: the mentions at the start of the first paragraph are a separate row of mentions, and ``text`` starts after them (``lead_mentions.split_lead_mentions``)."""
    mentions, rest = split_lead_mentions(html or "")
    return {"text": text_segments(rest), "lead_mentions": mentions}


def _local_replies(client: sqlite3.Connection, conn: sqlite3.Connection, parents: list[str], origin: str, actor_ids: set[int], *, handle_host: str | None = None) -> list[dict[str, Any]]:
    """The replies of the accounts of this server (their own notes) to the object or to one of its opinions (``parents``), oldest first."""
    out = []
    host = handle_host or urlsplit(origin).netloc
    for start in range(0, len(parents), 500):
        part = parents[start:start + 500]
        rows = client.execute(f"SELECT public_id, account_id, in_reply_to_iri FROM federation_notes WHERE in_reply_to_iri IN ({', '.join('?' for _ in part)}) AND deleted_at IS NULL AND visibility='public' ORDER BY public_id", part).fetchall()
        for public_id, account_id, parent in rows:
            if int(account_id) not in actor_ids:
                continue
            note = notes_store.get_note(client, int(public_id))
            row = conn.execute("SELECT public_id, username, display_name, portable_did, portable_actor_path FROM accounts WHERE id=?", (int(account_id),)).fetchone()
            if note is None or row is None:
                continue
            author_did = None if row[3] is None else str(row[3])
            actor_path = str(row[4]) if row[4] else portable.default_portable_actor_path(int(row[0]))
            actor = portable.compatible_uri(origin, author_did, actor_path) if author_did else f"{origin}/ap/actors/{row[0]}"
            iri = portable.object_portable_iri(origin, int(public_id), portable_did=author_did, portable_path=note.portable_path)
            out.append({
                "iri": iri, "parent": str(parent), "kind": "reply", "local": True, "origin_kind": "local", "hideable": False,
                "author": {"iri": actor, "name": row[2] or row[1], "handle": f"@{row[1]}@{host}"},
                "url": iri, "summary": note.summary, "sensitive": bool(note.sensitive), "language": note.language,
                "published": note.published_at, **_body(note.content_html),
            })
    return out


def own_post(conn: sqlite3.Connection, client: sqlite3.Connection, public_id: int) -> tuple[str, int, float] | None:
    """Return ``(kind, account_id, published_at)`` for an own published document, rendition, or non-deleted note, or ``None``."""
    owning = federation_store.owning_object(conn, public_id)
    if owning is not None:
        obj, rendition = owning
        if rendition is not None:
            return ("rendition", int(obj.account_id), float(rendition.created_at))
        return ("document", int(obj.account_id), float(obj.published_at))
    note = notes_store.get_note(client, public_id)
    if note is not None and note.deleted_at is None and note.visibility == "public":
        return ("note", int(note.account_id), float(note.published_at))
    return None


def opinions_view(conn: sqlite3.Connection, client: sqlite3.Connection, *, object_iri: str, object_public_id: int | None, origin: str, handle_host: str | None = None, actor_ids: set[int], now: float, reader_account_id: int | None, moderator: bool = False, frame_base: str | None = None, frame_url_fn: Callable[[str], str] | None = None) -> dict[str, Any]:
    """The JSON of the 의견 tab of one own object. ``conn`` is ``claire.db`` and ``client`` is ``client.db``. A ``moderator`` (the author of the object or a server admin, Section 5.11 D5) also gets the hidden opinions, each with ``hidden`` true, so that the page can show them again. With ``frame_url_fn`` or ``frame_base`` (the path of the opinions route of the page), each remote opinion has ``frame_url``: its formatted body and attachments in a frame (Section 5.11 D2).

    ``reader_account_id`` is the account that reads the page, or ``None`` for a reader that is not signed in. An opinion of an author on a host with the severity ``limit`` is not in the view when the reader does not follow the author (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 8.3, ``moderation.limit_hides``); this applies to a moderator too. The counts do not count such an opinion.
    """
    claire_hosts = {str(row[0]) for row in conn.execute("SELECT domain FROM federation_known_servers WHERE software_name='claire-bible'")}
    limited: dict[str, bool] = {}
    opinions: list[dict[str, Any]] = []
    for opinion in opinions_store.opinions_of(client, object_iri, include_hidden=moderator):
        local = opinion.author_iri.startswith(f"{origin}/")
        if not local:
            if opinion.author_iri not in limited:
                limited[opinion.author_iri] = moderation.limit_hides(conn, client, account_id=reader_account_id, author_iri=opinion.author_iri)
            if limited[opinion.author_iri]:
                continue
        host = None if local else federation_store.iri_host(opinion.author_iri)
        origin_kind = "local" if local else ("claire" if host in claire_hosts else "remote")
        opinions.append({
            # ``local``: the author is an account of this server (a badge only; RD30 gives the same controls). ``hideable``: a row of the opinions, which the author of the object can hide.
            "iri": opinion.opinion_iri, "parent": opinion.parent_iri, "kind": opinion.kind, "local": local, "origin_kind": origin_kind, "hideable": True, "hidden": opinion.hidden_at is not None,
            "author": {"iri": opinion.author_iri, "name": opinion.author_name, "handle": opinion.author_handle},
            "url": opinion.url or opinion.opinion_iri, "summary": opinion.summary, "sensitive": opinion.sensitive, "language": opinion.language,
            "published": opinion.published, **_body(opinion.content_html),
            "attachments": len(opinion.attachments),
            "frame_url": frame_url_fn(opinion.opinion_iri) if frame_url_fn is not None else (None if frame_base is None else f"{frame_base}/{opinions_store.opinion_key(opinion.opinion_iri)}"),
        })
    # Each opinion row, also a hidden one: a note of this server that is an opinion row (RD30) does not come back as a local reply.
    seen = {item["iri"] for item in opinions} | {opinion.opinion_iri for opinion in opinions_store.opinions_of(client, object_iri, include_hidden=True)}
    frontier = [object_iri, *(item["iri"] for item in opinions if not item.get("hidden"))]
    for _ in range(8):
        if not frontier:
            break
        batch = [item for item in _local_replies(client, conn, frontier, origin, actor_ids, handle_host=handle_host) if item["iri"] not in seen]
        if not batch:
            break
        seen.update(item["iri"] for item in batch)
        opinions += batch
        frontier = [item["iri"] for item in batch]
    opinions.sort(key=lambda item: (item["published"] or 0.0, item["iri"]))
    shown = [item for item in opinions if not item.get("hidden")]
    quoted = sum(1 for item in shown if item["kind"] == "quote")
    # An object of another server (``object_public_id`` None, Section 5.11 C2): this server does not have its likes and boosts.
    reactions = None if object_public_id is None else client_store.count_object_reactions(client, [object_public_id])[object_public_id]
    counts = {
        "replies": sum(1 for item in shown if item["kind"] == "reply"),
        "quotes": quoted if object_public_id is None else max(quoted, quotes_store.count_approved_quotes(client, [object_public_id])[object_public_id]),
        "likes": None if reactions is None else reactions["like"],
        "shares": None if reactions is None else reactions["announce"],
    }
    fetch = opinions_store.get_fetch(client, object_iri)
    refresh = None
    if fetch is not None:
        status = "running" if fetch.status == "pending" else fetch.status
        refresh = {"id": str(fetch.id), "status": status, "retry": REFRESH_RETRY_SECONDS if status == "running" else 0, "result_count": fetch.result_count}
    return {"published": True, "object": object_iri, "opinions": opinions, "counts": counts, "refresh": refresh, "moderation": {"url": "/api/federation/opinions/hide"} if moderator else None}


def purge_gone_objects(conn: sqlite3.Connection, client: sqlite3.Connection, *, origin: str) -> int:
    """Delete the opinions and the fetch of each object that is gone (Section 5.11 C4): an own object without its row (a retract, a gone rendition, a purge), and an object of another server that is not a cached rendition now (rule C2). A withdrawn object (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7) has its row and keeps its opinions. Return the number of deleted opinions. The caller commits ``client``."""
    removed = 0
    for object_iri in opinions_store.object_iris(client):
        local_pid = portable.local_object_public_id(conn, origin, object_iri, client_conn=client)
        if local_pid is not None:
            gone = own_post(conn, client, local_pid) is None
        else:
            gone = conn.execute("SELECT 1 FROM remote_renditions WHERE iri=?", (object_iri,)).fetchone() is None
        if gone:
            removed += opinions_store.delete_for_object(client, object_iri)
    return removed


def active_objects(conn: sqlite3.Connection, client: sqlite3.Connection, *, origin: str, now: float) -> list[tuple[str, float]]:
    """The own objects (published or withdrawn) that got a delivered reply, a like, or a quote request in the last 7 days (Section 5.11 E), the newest activity first, ``REFRESH_MAX_OBJECTS`` at most: (the object address, the time of its publication)."""
    since = now - ACTIVE_SECONDS
    prefix = f"{origin.rstrip('/')}/ap/objects/"
    gw_prefix = f"{origin.rstrip('/')}{portable.AP_GATEWAY_PREFIX}"
    last: dict[int, float] = {}

    def seen(number: int, at: float) -> None:
        last[number] = max(at, last.get(number, at))

    for iri, at in client.execute("SELECT in_reply_to_iri, MAX(received_at) FROM federation_timeline_items WHERE visibility='public' AND (substr(in_reply_to_iri, 1, ?)=? OR substr(in_reply_to_iri, 1, ?)=?) AND received_at>=? GROUP BY in_reply_to_iri", (len(prefix), prefix, len(gw_prefix), gw_prefix, since)).fetchall():
        local_pid = portable.local_object_public_id(conn, origin, str(iri), client_conn=client)
        if local_pid is not None:
            seen(local_pid, float(at))
    for number, at in client.execute("SELECT object_public_id, MAX(received_at) FROM federation_object_reactions WHERE kind='like' AND received_at>=? GROUP BY object_public_id", (since,)).fetchall():
        seen(int(number), float(at))
    for number, at in client.execute("SELECT object_public_id, MAX(created_at) FROM federation_quote_authorizations WHERE created_at>=? GROUP BY object_public_id", (since,)).fetchall():
        seen(int(number), float(at))
    out: list[tuple[str, float]] = []
    for number, _at in sorted(last.items(), key=lambda pair: (-pair[1], pair[0])):
        post = own_post(conn, client, number)
        if post is None:
            continue
        author_row = conn.execute("SELECT portable_did FROM accounts WHERE id=?", (post[1],)).fetchone()
        author_did = None if author_row is None or author_row[0] is None else str(author_row[0])
        obj = federation_store.get_object(conn, number)
        note_obj = None if obj is not None else notes_store.get_note(client, number)
        portable_path = obj.portable_path if obj is not None else (None if note_obj is None else note_obj.portable_path)
        out.append((portable.object_portable_iri(origin, number, portable_did=author_did, portable_path=portable_path), post[2]))
        if len(out) >= REFRESH_MAX_OBJECTS:
            break
    return out


def daily_refresh(conn: sqlite3.Connection, client: sqlite3.Connection, *, origin: str, now: float) -> int:
    """Ask for a fetch of the opinions of each active object (Section 5.11 E) with the conditions of rule B2. Return the number of fetches that wait after the run. The caller commits ``client``."""
    return sum(1 for object_iri, published in active_objects(conn, client, origin=origin, now=now) if opinions_store.request_fetch(client, object_iri, own=True, object_published=published, now=now) is not None)