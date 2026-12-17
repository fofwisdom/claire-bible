"""Routes of the outbound interactions of the federation client (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.3 and 5.4, unit FP4-9).

For the owner of the account, in both server modes (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5). A note, an edit, a favourite, and a boost need an account that is an actor (409 ``not_actor``).

- ``POST /api/federation/notes``: a new public note, or a reply to an item of the timeline (``in_reply_to`` is the item ID). ``in_reply_to_object`` is the address of a published object of this server, or of a note of an account of this server that is not deleted, for a reply from the 의견 tab (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 D4 and D9; 404 ``object_not_found`` when it is not one, and with ``in_reply_to``). ``quote_of`` is the ID of an item that the note quotes (FEP-044f, Section 5.4 rule 5, unit FP4-9Q); ``quote_policy`` is the quote policy of the note (rule 6).
- ``PATCH /api/federation/notes/{note_id}``: change the text, the content warning, the language (Section 5.4 rule 12), or the quote policy.
- ``DELETE /api/federation/notes/{note_id}``: delete an own note. The object path gives 410 from then on.
- ``POST``, ``DELETE /api/federation/timeline/{item_id}/favourite`` and ``.../boost``: ``Like`` and ``Announce`` of the object of an item, and their ``Undo``.
- ``GET /api/federation/mention-suggestions?q=``: the actors that the account can mention, for the mention field of the compose dialogs (owner request 2026-12-02): its follows, its followers, the authors of the items of its timeline, and the accounts of this server with a public profile. Only actors with a known handle; no network request.

The owner gives plain text. ``federation_notes.render_note`` makes the HTML and sanitizes it (RS10). The note row, its timeline item, and its task are in one transaction of ``client.db``.
"""

from __future__ import annotations

import asyncio
import json
import time
import unicodedata
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...federation import notes as note_text
from ...federation import portable
from ...core import ids
from ...store import accounts as accounts_store
from ...store import federation as federation_store
from ...store import federation_blocks as blocks_store
from ...store import federation_client as client_store
from ...store import federation_media_uploads as uploads_store
from ...store import federation_notes as notes_store
from ...store import federation_opinions as opinions_store
from ...store import federation_polls as polls_store
from ...store import federation_quotes as quotes_store
from ...store import permalinks
from ...store.media import MediaStoreError, get_media_store
from ...translation import scripts
from ..principal import request_principal
from ..security import read_json_body
from .common import AccountsContext, json_error, not_found, open_client_db, open_db
from .console_federation_panels import actor_state

FEDERATION_NOTES_API_PATH = "/api/federation/notes"
FEDERATION_TIMELINE_API_PATH = "/api/federation/timeline"
FEDERATION_MENTION_SUGGESTIONS_API_PATH = "/api/federation/mention-suggestions"
FEDERATION_KB_TARGETS_API_PATH = "/api/federation/kb-targets"
# The mention field asks for a few suggestions for each typed text.
_SUGGESTIONS_DEFAULT = 8
_SUGGESTIONS_MAX = 20
_SUGGESTION_QUERY_MAX = 256
_NO_STORE = {"Cache-Control": "no-store"}
_NOTE_FIELDS = {"content", "in_reply_to", "in_reply_to_object", "summary", "sensitive", "language", "quote_of", "quote_policy", "media_ids", "media_alts", "poll", "visibility", "target_kb_iri", "target_kb_number", "direct_recipients"}
# The fields that only a new note can have.
_CREATE_ONLY_FIELDS = {"in_reply_to", "in_reply_to_object", "quote_of", "poll", "visibility", "target_kb_iri", "target_kb_number", "direct_recipients"}
# Route name: the item column, the task kind, and the task kind of the Undo (Section 5.4 rule 4).
_INTERACTIONS = {"favourite": ("favourited", "like", "undo_like"), "boost": ("boosted", "announce", "undo_announce")}


class _Refused(Exception):
    def __init__(self, status: int, error: str, **extra: Any):
        super().__init__(error)
        self.status, self.body = status, {"error": error, **extra}


def _digits(raw: str, length: int = 18) -> int | None:
    return int(raw) if raw.isascii() and raw.isdigit() and raw[0] != "0" and len(raw) <= length else None


def _language_text(content: str) -> str:
    """The words of a note that can tell its language: the text without its handles (the mention line and the mentions in the text) and without its addresses. A handle and an address have Latin letters in a note of each language."""
    return " ".join(word for word in content.split() if not word.startswith(("http://", "https://")) and not (word.startswith("@") and note_text.normalize_handle(word) is not None))


def _new_note_language(content: str, candidates: tuple[str, ...]) -> str | None:
    """The language of a new note without a selected language. ``candidates`` is the preferred-language list of the author, in its sequence, and is not empty.

    The script rule (``translation.scripts``) tells only that a text cannot be in a language. The result is the first candidate that the text can have. ``None`` (the language is not known) when the rule excludes each candidate: the note then has no language map, and a reader finds the language. When the rule cannot tell (a text without letters, or a candidate without a rule), the result is the first candidate.
    """
    text = _language_text(content)
    possible = scripts.first_possible(text, candidates)
    if possible is not None:
        return possible
    return None if scripts.outside_all(text, candidates) else candidates[0]


def note_view(note: notes_store.Note, *, origin: str, reactions: dict[str, int] | None = None, quotes: int = 0, poll_override: dict[str, Any] | None = None, own_votes: list[int] | None = None, target_kb_label: str | None = None) -> dict[str, Any]:
    """The view of an own note. ``quote_policy`` is the quote policy of the note, ``quotes`` is the number of approved quotes of it, and ``quote`` is the object that the note quotes with the state of the quote (``pending``, ``approved``, ``refused``, ``revoked``), or ``None`` (unit FP4-9Q)."""
    counters = reactions or {"like": 0, "announce": 0}
    media = [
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
        for a in (note.attachments or [])[:4]
        if isinstance(a, dict)
    ]
    poll = polls_store.normalize_poll_view(poll_override if poll_override is not None else note.poll, own_votes=own_votes)
    return {
        "quote_policy": note.quote_policy, "quotes": quotes, "quote": None if note.quote_of_iri is None else {"iri": note.quote_of_iri, "state": note.quote_state},
        "id": str(note.public_id), "url": f"{origin}/ap/objects/{note.public_id}", "in_reply_to": note.in_reply_to_iri, "content": note.content_text, "summary": note.summary, "sensitive": note.sensitive, "language": note.language,
        "visibility": note.visibility, "target_kb_iri": note.target_kb_iri, "target_kb_label": target_kb_label, "direct_recipients": list(note.direct_recipients),
        "tags": note.tags, "mentions": [m.get("handle") or m.get("iri") for m in note.mentions], "media": media, "poll": poll, "published_at": note.published_at, "updated_at": note.updated_at, "edited_at": note.edited_at, "likes": counters["like"], "announces": counters["announce"], "pinned": note.pinned_at is not None, "pinned_at": note.pinned_at,
    }


def item_extras(client: Any, account_id: int, item_ids: list[int], *, origin: str) -> dict[int, dict[str, Any]]:
    """The keys that the outbound interactions add to an item of the timeline: ``favourited``, ``boosted``, ``note`` (the own note of the item with its counters, or ``None``), and ``quote`` (unit FP4-9Q). ``client`` is a ``client.db`` connection.

    ``quote``: ``None``, or the object that the item quotes: ``iri``, ``item_id`` (the item of the account with that object, or ``None``), and ``state`` (the quote state of an own note; ``None`` for an item of a remote actor, whose quote Claire does not verify).
    """
    flags = notes_store.item_flags(client, account_id, item_ids)
    prefix = f"{origin}/ap/objects/"
    own: dict[int, notes_store.Note] = {}
    for item_id, flag in flags.items():
        if flag["object_iri"].startswith(prefix):
            try:
                note = notes_store.get_note(client, ids.parse_public_id(flag["object_iri"][len(prefix) :]))
            except ValueError:
                note = None
            if note is not None and note.account_id == account_id and note.deleted_at is None:
                own[item_id] = note
    reactions = client_store.count_object_reactions(client, [note.public_id for note in own.values()])
    quotes = quotes_store.count_approved_quotes(client, [note.public_id for note in own.values()])
    quoted: dict[int, str] = {}
    if flags:
        marks = ",".join("?" for _ in flags)
        quoted = {int(r[0]): str(r[1]) for r in client.execute(f"SELECT id, quote_of_iri FROM federation_timeline_items WHERE account_id=? AND quote_of_iri IS NOT NULL AND id IN ({marks})", (account_id, *flags))}
    targets: dict[str, str] = {}
    if quoted:
        iris = sorted(set(quoted.values()))
        marks = ",".join("?" for _ in iris)
        targets = {str(r[0]): str(r[1]) for r in client.execute(f"SELECT object_iri, id FROM federation_timeline_items WHERE account_id=? AND object_iri IN ({marks})", (account_id, *iris))}

    def _quote(item_id: int) -> dict[str, Any] | None:
        if item_id not in quoted:
            return None
        return {"iri": quoted[item_id], "item_id": targets.get(quoted[item_id]), "state": own[item_id].quote_state if item_id in own else None}

    return {
        item_id: {
            "favourited": flag["favourited"],
            "boosted": flag["boosted"],
            "pinned": False if item_id not in own else (own[item_id].pinned_at is not None),
            "pinned_at": None if item_id not in own else own[item_id].pinned_at,
            "quote": _quote(item_id),
            "note": None if item_id not in own else note_view(own[item_id], origin=origin, reactions=reactions[own[item_id].public_id], quotes=quotes[own[item_id].public_id], poll_override=polls_store.compute_own_poll_tally(client, own[item_id])),
        }
        for item_id, flag in flags.items()
    }


def routes(ctx: AccountsContext) -> list[Route]:
    origin = ctx.config.public_origin

    def _owner_account_id(request: Request) -> int | None:
        principal = request_principal(request)
        return principal.account_id if principal.scope == "owner" and principal.account_id is not None else None

    def _actor(conn: Any, account_id: int, *, need_actor: bool = True, check_moved: bool = True) -> tuple[accounts_store.AccountStore, accounts_store.Account] | None:
        """The account of the caller. Raises 409 ``not_actor`` or ``account_moved`` when the route requires a writable active actor (Section 5.4 rule 11, FEDERATION_GO_LIVE_DESIGN.md decision GD7)."""
        store = accounts_store.AccountStore(conn)
        account = store.get(account_id)
        if need_actor and actor_state(account) != "active":
            raise _Refused(409, "not_actor")
        if check_moved and bool(getattr(account, "moved_locked", False)):
            raise _Refused(409, "account_moved")
        return store, account

    def _local_owner(conn: Any, client: Any, object_iri: str | None) -> int | None:
        """The account of this server that owns the object of a reply target: a published document object or a rendition object (its document), or a note that is not deleted. ``None`` for an object of another server."""
        number = portable.local_object_public_id(conn, origin, object_iri, client_conn=client)
        if number is None:
            return None
        owning = federation_store.owning_object(conn, int(number))
        if owning is not None:
            return int(owning[0].account_id)
        note = notes_store.get_note(client, int(number))
        return None if note is None or note.deleted_at is not None else int(note.account_id)

    def _blocked(conn: Any, host: str | None) -> bool:
        return host is not None and federation_store.blocking_domain(conn, host) is not None

    def _compose(conn: Any, client: Any, account: accounts_store.Account, *, text: str, parent_author: tuple[str, str | None] | None, old_mentions: list[dict[str, Any]], quote_url: str | None = None) -> tuple[note_text.RenderedNote, list[dict[str, Any]]]:
        """Make the HTML and the mentions of a note. The mentions are exactly the handles in the text (the mention line and the text; owner decision 2026-12-02). ``parent_author`` is the actor IRI and the handle of the author of the parent of a reply: when the text has that handle, the mention gets that IRI. When the text does not have it, the author is not a mention; the reply still goes to its inbox (the ``recipients`` of the task, ``federation_note_routes``)."""
        own_actor = f"{origin}/ap/actors/{account.public_id}"
        own_handles = {f"@{account.username}@{ctx.config.handle_host}".lower(), f"@{account.username}@{ctx.config.expected_authority}".lower()}
        try:
            first = note_text.render_note(text, origin=origin)
        except note_text.NoteTextError as exc:
            raise _Refused(400, exc.code) from exc
        handles = [handle for handle in first.mentions if handle.lower() not in own_handles]
        known = notes_store.known_actor_iris(client, account.id, handles)
        for old in old_mentions:
            if old.get("handle") in known and old.get("iri") and known[old["handle"]] is None:
                known[old["handle"]] = old["iri"]
        if parent_author is not None and parent_author[0] != own_actor:
            parent_handle = note_text.normalize_handle(parent_author[1] or "")
            if parent_handle is not None and parent_handle in known:
                known[parent_handle] = parent_author[0]
        mentions: list[dict[str, Any]] = [{"handle": handle, "iri": known[handle]} for handle in handles]
        if len(mentions) > note_text.NOTE_MAX_MENTIONS:
            raise _Refused(400, "too_many_mentions")
        for mention in mentions:
            host = federation_store.iri_host(mention["iri"]) if mention["iri"] else None
            try:
                handle_host = federation_store.normalize_domain(mention["handle"].rsplit("@", 1)[1]) if mention["handle"] else None
            except ValueError:
                raise _Refused(400, "invalid_mention") from None
            if _blocked(conn, host) or _blocked(conn, handle_host):
                raise _Refused(400, "blocked_domain")
        rendered = note_text.render_note(text, origin=origin, mention_iris={m["handle"]: m["iri"] for m in mentions if m["handle"]}, quote_url=quote_url)
        return rendered, mentions

    def _fields(body: dict[str, Any], *, conn: Any, account: accounts_store.Account, current: notes_store.Note | None) -> dict[str, Any]:
        """Check the composition fields of a request (Section 5.4 rule 12). A field that is absent keeps the value of ``current``, or gets the default of a new note."""
        limit = int(client_store.get_reading_settings(conn)["note_max_chars"])
        content = body.get("content", None if current is None else current.content_text)
        if not isinstance(content, str):
            raise _Refused(400, "invalid_request", fields=["content"])
        content = note_text.normalize_text(content)
        if len(content) > limit:
            raise _Refused(400, "content_too_long", limit=limit)
        summary = body.get("summary", None if current is None else current.summary)
        if summary is not None:
            if not isinstance(summary, str):
                raise _Refused(400, "invalid_request", fields=["summary"])
            summary = " ".join(note_text.normalize_text(summary).split()) or None
            if summary is not None and len(summary) > note_text.NOTE_SUMMARY_MAX_CHARS:
                raise _Refused(400, "summary_too_long", limit=note_text.NOTE_SUMMARY_MAX_CHARS)
        sensitive = body.get("sensitive", bool(summary) if current is None or "summary" in body else current.sensitive)
        if not isinstance(sensitive, bool):
            raise _Refused(400, "invalid_request", fields=["sensitive"])
        # Language (rule 12): the value of the request. Without one, an edit keeps the language of the note (also when the note has none), and a new note gets the first preferred language of the account that its text can have (``_new_note_language``).
        raw_language = body.get("language")
        language: str | None
        if raw_language:
            language = note_text.normalize_language(raw_language) if isinstance(raw_language, str) else None
            if language is None:
                raise _Refused(400, "invalid_language")
        elif current is not None:
            language = current.language
        else:
            language = _new_note_language(content, account.languages or (account.locale or getattr(ctx.settings, "ui_lang", "") or "en",))
            if language is not None and note_text.normalize_language(language) is None:
                raise _Refused(400, "invalid_language")
        # The quote policy (Section 5.4 rule 6): the default of a note is ``public``.
        policy = body.get("quote_policy", "public" if current is None else current.quote_policy)
        if policy not in quotes_store.QUOTE_POLICIES:
            raise _Refused(400, "invalid_quote_policy")
        # A content warning makes the note sensitive (Section 5.4 rule 12).
        return {"content": content, "summary": summary, "sensitive": bool(sensitive or summary), "language": language, "quote_policy": policy}

    def _author_profile(account: accounts_store.Account) -> dict[str, Any]:
        return {"iri": f"{origin}/ap/actors/{account.public_id}", "name": account.display_name or None, "handle": f"@{account.username}@{ctx.config.handle_host}"}

    async def _run(execute: Any) -> Response:
        try:
            result = await asyncio.to_thread(execute)
        except _Refused as refused:
            return JSONResponse(refused.body, status_code=refused.status, headers=_NO_STORE)
        if result is None:
            return not_found()
        return JSONResponse(result[1], status_code=result[0], headers=_NO_STORE)

    def _media_params(body: dict[str, Any]) -> tuple[list[str] | None, dict[str, str]]:
        media_ids: list[str] | None = None
        if "media_ids" in body:
            raw_ids = body["media_ids"]
            if raw_ids is None:
                media_ids = []
            elif not isinstance(raw_ids, list) or not all(isinstance(x, str) and x.strip() for x in raw_ids):
                raise _Refused(400, "invalid_request", fields=["media_ids"])
            elif len(raw_ids) > 4:
                raise _Refused(400, "too_many_attachments", limit=4)
            else:
                media_ids = [x.strip() for x in raw_ids]
        media_alts: dict[str, str] = {}
        if "media_alts" in body and body["media_alts"] is not None:
            raw_alts = body["media_alts"]
            if not isinstance(raw_alts, dict):
                raise _Refused(400, "invalid_request", fields=["media_alts"])
            for k, v in raw_alts.items():
                if not isinstance(k, str) or not isinstance(v, str):
                    raise _Refused(400, "invalid_alt_text")
                cleaned = v.strip()
                if len(cleaned) > 1500 or any(unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"} for ch in cleaned):
                    raise _Refused(400, "invalid_alt_text")
                media_alts[k] = cleaned
        return media_ids, media_alts

    def _serialize_attached(uploads: list[uploads_store.MediaUpload]) -> list[dict[str, Any]]:
        return [
            {
                "id": u.public_id,
                "kind": u.kind,
                "url": f"{origin}/media/federation/{u.public_id}",
                "poster_url": f"{origin}/media/federation/{u.public_id}/poster" if u.poster_key else None,
                "duration": u.duration_seconds,
                "media_type": u.media_type,
                "name": u.alt_text or None,
                "width": u.width,
                "height": u.height,
                "blurhash": u.blurhash,
                "focal_point": [u.focal_x, u.focal_y] if u.focal_x is not None and u.focal_y is not None else None,
                "digest_multibase": u.digest_multibase,
                "poster_digest_multibase": u.poster_digest_multibase,
            }
            for u in uploads
        ]

    async def notes_post(request: Request) -> Response:
        # Same-origin rule for a cookie request: ``AuthenticationMiddleware``.
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        body = await read_json_body(request)
        if "content" not in body or set(body) - _NOTE_FIELDS:
            return json_error(400, "invalid_request", fields=sorted(_NOTE_FIELDS))
        try:
            media_ids, media_alts = _media_params(body)
        except _Refused as refused:
            return JSONResponse(refused.body, status_code=refused.status, headers=_NO_STORE)
        parent_id = None
        if body.get("in_reply_to") is not None:
            parent_id = _digits(body["in_reply_to"]) if isinstance(body["in_reply_to"], str) else None
            if parent_id is None:
                return json_error(404, "item_not_found")
        # A reply to a published object of this server (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 D9, phase E7d): the address of a document object or a rendition object. It is not an item of the timeline.
        own_parent = body.get("in_reply_to_object")
        if own_parent is not None and (parent_id is not None or not isinstance(own_parent, str) or not own_parent.strip()):
            return json_error(404, "object_not_found")
        quoted_id = None
        if body.get("quote_of") is not None:
            quoted_id = _digits(body["quote_of"]) if isinstance(body["quote_of"], str) else None
            if quoted_id is None:
                return json_error(404, "item_not_found")

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                found = _actor(conn, account_id)
                if found is None:
                    return None
                store, account = found
                fields = _fields(body, conn=conn, account=account, current=None)
                visibility = body.get("visibility", "public")
                if not isinstance(visibility, str) or visibility not in notes_store.NOTE_VISIBILITIES:
                    raise _Refused(422, "invalid_visibility")
                if visibility != "kb" and (body.get("target_kb_iri") is not None or body.get("target_kb_number") is not None):
                    raise _Refused(400, "invalid_request", fields=["target_kb_iri", "target_kb_number"])
                if visibility != "direct" and body.get("direct_recipients"):
                    raise _Refused(400, "invalid_request", fields=["direct_recipients"])

                # Section 5.4 rule 5: a note can quote one object, an item of the timeline of the account.
                quoted = None if quoted_id is None else client_store.get_timeline_item(client, account_id, quoted_id)
                if quoted_id is not None and quoted is None:
                    raise _Refused(404, "item_not_found")
                if quoted is not None:
                    if quoted.visibility not in ("public", "unlisted"):
                        raise _Refused(422, "quote_not_public")
                    if _blocked(conn, federation_store.iri_host(quoted.object_iri)) or _blocked(conn, federation_store.iri_host(quoted.author_iri)):
                        raise _Refused(400, "blocked_domain")
                parent = None if parent_id is None else client_store.get_timeline_item(client, account_id, parent_id)
                if parent_id is not None and parent is None:
                    raise _Refused(404, "item_not_found")
                # A published object of this server, or a note of an account of this server (a reply of this server in the 의견 tab, design rule D4).
                if own_parent is not None and _local_owner(conn, client, own_parent) is None:
                    raise _Refused(404, "object_not_found")
                if parent is not None and (_blocked(conn, federation_store.iri_host(parent.object_iri)) or _blocked(conn, federation_store.iri_host(parent.author_iri))):
                    raise _Refused(400, "blocked_domain")

                when = time.time()
                target_kb_id: int | None = None
                target_kb_iri: str | None = None
                target_kb_label: str | None = None
                local_kb_number: int | None = None
                if visibility == "kb":
                    raw_num = body.get("target_kb_number")
                    raw_iri = body.get("target_kb_iri")
                    kb_prefix = f"{origin.rstrip('/')}/ap/kb/"
                    if raw_num is not None:
                        if isinstance(raw_num, int) and raw_num > 0:
                            local_kb_number = raw_num
                        elif isinstance(raw_num, str) and raw_num.isascii() and raw_num.isdigit() and int(raw_num) > 0:
                            local_kb_number = int(raw_num)
                        else:
                            raise _Refused(422, "invalid_kb_target")
                    elif isinstance(raw_iri, str) and raw_iri.strip().startswith(kb_prefix):
                        tail = raw_iri.strip()[len(kb_prefix):].rstrip("/")
                        if tail.isascii() and tail.isdigit() and int(tail) > 0:
                            local_kb_number = int(tail)
                        else:
                            raise _Refused(422, "invalid_kb_target")
                    if local_kb_number is not None:
                        kb_row = conn.execute("SELECT id, number, label FROM knowledge_bases WHERE number=? AND is_personal=0 AND account_id IS NULL AND is_public=1 AND knowledge_type IN ('real', 'fictional')", (local_kb_number,)).fetchone()
                        if kb_row is None:
                            raise _Refused(403, "kb_access_denied")
                        member_row = conn.execute("SELECT 1 FROM kb_memberships WHERE kb_id=? AND account_id=? AND state='active'", (int(kb_row["id"]), account_id)).fetchone()
                        if member_row is None:
                            raise _Refused(403, "kb_access_denied")
                        target_kb_id = int(kb_row["id"])
                        target_kb_iri = f"{origin.rstrip('/')}/ap/kb/{int(kb_row['number'])}"
                        target_kb_label = str(kb_row["label"])
                    elif isinstance(raw_iri, str) and raw_iri.strip().startswith(("http://", "https://")):
                        candidate_iri = raw_iri.strip()
                        grant_rows = conn.execute("SELECT DISTINCT g.kb_iri, r.label FROM kf_received_grants g LEFT JOIN kf_remote_knowledge_bases r ON r.iri=g.kb_iri WHERE g.account_id=? AND g.revoked_at IS NULL AND g.published_at<=? AND g.end_time>?", (account_id, when, when)).fetchall()
                        matched_grant = next((r for r in grant_rows if portable.same_actor_id(str(r["kb_iri"]), candidate_iri, conn=conn, origin=origin)), None)
                        if matched_grant is None:
                            raise _Refused(403, "kb_access_denied")
                        target_kb_iri = str(matched_grant["kb_iri"])
                        target_kb_label = str(matched_grant["label"]) if matched_grant["label"] else None
                    else:
                        raise _Refused(422, "invalid_kb_target")

                # Reply visibility ceiling (contract 1.41).
                if parent is not None or own_parent is not None:
                    parent_vis = "public"
                    parent_kb_iri: str | None = None
                    if parent is not None:
                        parent_vis = parent.visibility
                        parent_kb_iri = parent.target_kb_iri
                    else:
                        own_num = portable.local_object_public_id(conn, origin, own_parent, client_conn=client)
                        owning = None if own_num is None else federation_store.owning_object(conn, int(own_num))
                        if owning is None and own_num is not None:
                            p_note = notes_store.get_note(client, int(own_num))
                            if p_note is not None:
                                parent_vis = p_note.visibility
                                parent_kb_iri = p_note.target_kb_iri
                    if parent_vis == "unlisted" and visibility not in ("unlisted", "followers", "direct"):
                        raise _Refused(422, "visibility_ceiling")
                    if parent_vis == "direct" and visibility != "direct":
                        raise _Refused(422, "visibility_ceiling")
                    if parent_vis == "followers" and visibility not in ("followers", "direct"):
                        raise _Refused(422, "visibility_ceiling")
                    if parent_vis == "kb" and (visibility != "kb" or not target_kb_iri or not parent_kb_iri or not portable.same_actor_id(target_kb_iri, parent_kb_iri, conn=conn, origin=origin)):
                        raise _Refused(422, "visibility_ceiling")

                # The author of the parent is a mention of a reply only when the text has its handle (the first chip of the compose dialogs; owner decision 2026-12-02). The note goes to the inbox of the author in all cases, also for a reply to an object of this server (``in_reply_to_object``): the author gets the item and the notification as from another server (RD30, decision O22; ``federation_note_routes``).
                parent_author = None if parent is None else (parent.author_iri, parent.author.get("handle"))
                owner_id = None if own_parent is None else _local_owner(conn, client, own_parent)
                if owner_id is not None:
                    owner_account = store.get(owner_id)
                    parent_author = (portable.account_portable_actor_iri(owner_account, origin), f"@{owner_account.username}@{ctx.config.handle_host}")
                rendered, mentions = _compose(conn, client, account, text=fields["content"], parent_author=parent_author, old_mentions=[], quote_url=None if quoted is None else quoted.object_iri)

                if visibility == "kb" and target_kb_id is not None and local_kb_number is not None and mentions:
                    member_aliases: list[str] = []
                    for (member_aid,) in conn.execute("SELECT account_id FROM kb_memberships WHERE kb_id=? AND state='active'", (target_kb_id,)).fetchall():
                        try:
                            m_acc = store.get(int(member_aid))
                        except accounts_store.AccountNotFound:
                            continue
                        member_aliases.extend(portable.actor_iri_aliases(origin, m_acc.public_id, portable_did=m_acc.portable_did, portable_actor_path=m_acc.portable_actor_path, gateways=m_acc.portable_gateways))
                    grant_iris = [str(r[0]) for r in conn.execute("SELECT DISTINCT actor_iri FROM kf_grants WHERE kb_number=? AND revoked_at IS NULL AND published_at<=? AND end_time>?", (local_kb_number, when, when)).fetchall()]
                    allowed_actors = [*member_aliases, *grant_iris]
                    for m in mentions:
                        miri = m.get("iri")
                        if not miri or not any(portable.same_actor_id(str(miri), allowed, conn=conn, origin=origin) for allowed in allowed_actors):
                            raise _Refused(422, "non_member_mention", handle=m.get("handle"))

                direct_recipients: list[str] = []
                if visibility == "direct":
                    raw_recips = body.get("direct_recipients")
                    if not isinstance(raw_recips, list) or not raw_recips or not all(isinstance(r, str) and r.strip() for r in raw_recips):
                        raise _Refused(422, "direct_recipients_required")
                    mention_by_handle = {str(m["handle"]).lower(): str(m["iri"]) for m in mentions if m.get("handle") and m.get("iri")}
                    for raw_rec in raw_recips:
                        candidate = raw_rec.strip()
                        resolved_iri: str | None = None
                        if candidate.startswith(("http://", "https://")):
                            if _blocked(conn, federation_store.iri_host(candidate)):
                                raise _Refused(400, "blocked_domain")
                            resolved_iri = candidate
                        else:
                            norm_h = note_text.normalize_handle(candidate)
                            if norm_h is None:
                                raise _Refused(422, "invalid_recipient", recipient=candidate)
                            uname, uhost = norm_h.lstrip("@").rsplit("@", 1)
                            if _blocked(conn, uhost):
                                raise _Refused(400, "blocked_domain")
                            if uhost.lower() in {ctx.config.handle_host.lower(), ctx.config.expected_authority.lower()}:
                                row = conn.execute("SELECT id FROM accounts WHERE lower(username)=lower(?) AND status='active'", (uname,)).fetchone()
                                if row is not None:
                                    resolved_iri = portable.account_portable_actor_iri(store.get(int(row[0])), origin)
                            if resolved_iri is None:
                                resolved_iri = mention_by_handle.get(norm_h.lower()) or notes_store.known_actor_iris(client, account_id, [norm_h]).get(norm_h)
                            if resolved_iri is None:
                                raise _Refused(422, "invalid_recipient", recipient=candidate)
                        if resolved_iri not in direct_recipients:
                            direct_recipients.append(resolved_iri)
                    if not direct_recipients:
                        raise _Refused(422, "direct_recipients_required")

                validated_poll: dict[str, Any] | None = None
                if body.get("poll") is not None:
                    if media_ids:
                        raise _Refused(400, "poll_with_media")
                    try:
                        validated_poll = polls_store.validate_outbound_poll(body["poll"], now=when)
                    except polls_store.PollValidationError as exc:
                        raise _Refused(400, exc.code) from None

                def _taken(number: int) -> bool:
                    # RT7: the number space of the published documents, rendition objects, and their tombstones (claire.db).
                    return conn.execute("SELECT 1 FROM federation_objects WHERE public_id=? UNION ALL SELECT 1 FROM federation_rendition_objects WHERE public_id=? UNION ALL SELECT 1 FROM federation_tombstones WHERE public_id=?", (number, number, number)).fetchone() is not None

                note = notes_store.add_note(
                    client, account_id=account_id, salt=store.id_salt(), taken=_taken, in_reply_to_iri=own_parent if parent is None else parent.object_iri,
                    # A reply to a thread of a group also goes to the group (FEP-1b12, Section 5.4 rule 1).
                    audience_iri=None if parent is None else notes_store.group_audience(client, account_id, parent.announced_by_iri),
                    content_text=fields["content"], content_html=rendered.html, mentions=mentions, summary=fields["summary"], sensitive=fields["sensitive"], language=fields["language"], tags=list(rendered.tags), now=when,
                    quote_of_iri=None if quoted is None else quoted.object_iri, quote_author_iri=None if quoted is None else quoted.author_iri, quote_policy=fields["quote_policy"], poll=validated_poll,
                    visibility=visibility, target_kb_id=target_kb_id, target_kb_iri=target_kb_iri, direct_recipients=direct_recipients,
                )
                if media_ids:
                    try:
                        attached_uploads = uploads_store.attach_uploads_to_note(client, account_id=account_id, note_public_id=note.public_id, public_ids=media_ids, alt_overrides=media_alts, now=when)
                    except LookupError:
                        raise _Refused(404, "media_not_found") from None
                    except ValueError as exc:
                        raise _Refused(400, str(exc)) from None
                    attachments = _serialize_attached(attached_uploads)
                    client.execute("UPDATE federation_notes SET attachments_json=? WHERE public_id=?", (json.dumps(attachments, ensure_ascii=False), note.public_id))
                    refreshed = notes_store.get_note(client, note.public_id)
                    assert refreshed is not None
                    note = refreshed
                # The address token of the note (the permalink registry of claire.db): the ``url`` of the note comes from it (public and unlisted notes).
                if note.visibility in ("public", "unlisted"):
                    main_db_file = permalinks.database_file(conn)
                    if main_db_file is not None:
                        permalinks.ensure_note_token(main_db_file, note.public_id, account_id)
                # Section 5.4 rule 9: the own note is an item of the own timeline, so that the thread view shows it. It is read.
                object_iri = f"{origin}/ap/objects/{note.public_id}"
                client_store.upsert_timeline_item(client, account_id=account_id, item=notes_store.note_timeline_item(note, object_iri=object_iri, author=_author_profile(account), context_iri=None if parent is None else parent.context_iri), announced_by=None, in_timeline=True, now=when)
                client.execute("UPDATE federation_timeline_items SET unread=0 WHERE account_id=? AND object_iri=?", (account_id, object_iri))
                item_id = int(client.execute("SELECT id FROM federation_timeline_items WHERE account_id=? AND object_iri=?", (account_id, object_iri)).fetchone()[0])
                # The note and its task are in one transaction (DATA_STORE_LAYOUT_DESIGN.md Section 3 rule 2).
                # A note with a quote has the task ``quote_request``: the sidecar sends QuoteRequest to the author of the quoted object and then Create(Note) (Section 5.2).
                client_store.add_client_task(client, account_id=account_id, kind="note" if quoted is None else "quote_request", target_iri=None if quoted is None else quoted.object_iri, ref_id=note.public_id, now=when)
                client.commit()
                return 201, {"note": note_view(note, origin=origin, target_kb_label=target_kb_label), "item_id": str(item_id)}
            finally:
                client.close()
                conn.close()

        return await _run(_execute)

    def _own_note(client: Any, account_id: int, raw_id: str) -> notes_store.Note:
        """The note of the caller that is not deleted. A note of another account gives the same answer as no note."""
        try:
            note = notes_store.get_note(client, ids.parse_public_id(raw_id))
        except ValueError:
            note = None
        if note is None or note.account_id != account_id or note.deleted_at is not None:
            raise _Refused(404, "note_not_found")
        return note

    async def notes_patch(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        body = await read_json_body(request)
        if not body or set(body) - (_NOTE_FIELDS - _CREATE_ONLY_FIELDS):
            return json_error(400, "invalid_request", fields=sorted(_NOTE_FIELDS - _CREATE_ONLY_FIELDS))
        try:
            media_ids, media_alts = _media_params(body)
        except _Refused as refused:
            return JSONResponse(refused.body, status_code=refused.status, headers=_NO_STORE)

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                found = _actor(conn, account_id)
                if found is None:
                    return None
                _store, account = found
                note = _own_note(client, account_id, request.path_params["note_id"])
                fields = _fields(body, conn=conn, account=account, current=note)
                when = time.time()
                next_attachments: list[dict[str, Any]] | None = None
                if media_ids is not None:
                    client.execute("UPDATE federation_media_uploads SET note_public_id=NULL WHERE account_id=? AND note_public_id=?", (account_id, note.public_id))
                    try:
                        attached_uploads = uploads_store.attach_uploads_to_note(client, account_id=account_id, note_public_id=note.public_id, public_ids=media_ids, alt_overrides=media_alts, now=when)
                    except LookupError:
                        raise _Refused(404, "media_not_found") from None
                    except ValueError as exc:
                        raise _Refused(400, str(exc)) from None
                    next_attachments = _serialize_attached(attached_uploads)
                # Section 5.4 rule 6: a change of the quote policy is not an edit of the note. ``edited_at`` stays, and the followers get Update(Note) with the new policy.
                policy_changed = quotes_store.set_note_quote_policy(client, note.public_id, fields["quote_policy"], now=when)
                if set(body) == {"quote_policy"}:
                    if policy_changed:
                        client_store.add_client_task(client, account_id=account_id, kind="update_note", target_iri=None, ref_id=note.public_id, now=when)
                    same_text = notes_store.get_note(client, note.public_id)
                    assert same_text is not None
                    view = note_view(same_text, origin=origin, reactions=client_store.count_object_reactions(client, [note.public_id])[note.public_id], quotes=quotes_store.count_approved_quotes(client, [note.public_id])[note.public_id])
                    client.commit()
                    return 200, {"note": view}
                # The mentions of the edit are the handles of the new text (owner decision 2026-12-02): the author of the parent stays a mention only when the text keeps its handle.
                parent_iri = None if note.in_reply_to_iri is None else client_store.timeline_item_author(client, account_id, note.in_reply_to_iri)
                parent_author = None if parent_iri is None else (parent_iri, next((m.get("handle") for m in note.mentions if m.get("iri") == parent_iri), None))
                rendered, mentions = _compose(conn, client, account, text=fields["content"], parent_author=parent_author, old_mentions=note.mentions, quote_url=note.quote_of_iri)
                if note.visibility == "kb" and note.target_kb_id is not None and mentions:
                    kb_num_row = conn.execute("SELECT number FROM knowledge_bases WHERE id=? AND is_personal=0", (note.target_kb_id,)).fetchone()
                    if kb_num_row is not None and kb_num_row["number"] is not None:
                        kb_num = int(kb_num_row["number"])
                        member_aliases: list[str] = []
                        store = accounts_store.AccountStore(conn)
                        for (member_aid,) in conn.execute("SELECT account_id FROM kb_memberships WHERE kb_id=? AND state='active'", (note.target_kb_id,)).fetchall():
                            try:
                                m_acc = store.get(int(member_aid))
                            except accounts_store.AccountNotFound:
                                continue
                            member_aliases.extend(portable.actor_iri_aliases(origin, m_acc.public_id, portable_did=m_acc.portable_did, portable_actor_path=m_acc.portable_actor_path, gateways=m_acc.portable_gateways))
                        grant_iris = [str(r[0]) for r in conn.execute("SELECT DISTINCT actor_iri FROM kf_grants WHERE kb_number=? AND revoked_at IS NULL AND published_at<=? AND end_time>?", (kb_num, when, when)).fetchall()]
                        allowed_actors = [*member_aliases, *grant_iris]
                        for m in mentions:
                            miri = m.get("iri")
                            if not miri or not any(portable.same_actor_id(str(miri), allowed, conn=conn, origin=origin) for allowed in allowed_actors):
                                raise _Refused(422, "non_member_mention", handle=m.get("handle"))
                changed = notes_store.update_note(client, note.public_id, content_text=fields["content"], content_html=rendered.html, mentions=mentions, summary=fields["summary"], sensitive=fields["sensitive"], language=fields["language"], tags=list(rendered.tags), now=when, attachments=next_attachments)
                assert changed is not None
                object_iri = f"{origin}/ap/objects/{note.public_id}"
                client_store.update_timeline_items(client, item=notes_store.note_timeline_item(changed, object_iri=object_iri, author=_author_profile(account), context_iri=None), now=when)
                client_store.add_client_task(client, account_id=account_id, kind="update_note", target_iri=None, ref_id=note.public_id, now=when)
                reactions = client_store.count_object_reactions(client, [note.public_id])[note.public_id]
                quotes = quotes_store.count_approved_quotes(client, [note.public_id])[note.public_id]
                client.commit()
                return 200, {"note": note_view(changed, origin=origin, reactions=reactions, quotes=quotes)}
            finally:
                client.close()
                conn.close()

        return await _run(_execute)

    async def notes_delete(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                # An account that is not an actor now can delete its note: the task waits until the account is an actor again.
                found = _actor(conn, account_id, need_actor=False)
                if found is None:
                    return None
                _store, account = found
                note = _own_note(client, account_id, request.path_params["note_id"])
                # Section 5.4 rule 7: the row becomes the tombstone, the item goes, and the task sends Delete. One transaction.
                object_iri = f"{origin}/ap/objects/{note.public_id}"
                notes_store.delete_note(client, note, actor_iri=f"{origin}/ap/actors/{account.public_id}", object_iri=object_iri, now=time.time())
                opinions_store.delete_for_object(client, object_iri)
                if account.portable_did:
                    opinions_store.delete_for_object(client, portable.object_portable_iri(origin, note.public_id, portable_did=account.portable_did, portable_path=note.portable_path))
                client.execute("DELETE FROM federation_poll_votes WHERE note_public_id=?", (note.public_id,))
                upload_keys: list[str] = []
                for store_k, poster_k in client.execute("SELECT store_key, poster_key FROM federation_media_uploads WHERE account_id=? AND note_public_id=?", (account_id, note.public_id)).fetchall():
                    if store_k:
                        upload_keys.append(str(store_k))
                    if poster_k:
                        upload_keys.append(str(poster_k))
                client.execute("DELETE FROM federation_media_uploads WHERE account_id=? AND note_public_id=?", (account_id, note.public_id))
                client.commit()
                return 200, {"deleted": True, "id": str(note.public_id), "_cleanup_keys": upload_keys}
            finally:
                client.close()
                conn.close()

        res = await _run(_execute)
        if res.status_code == 200:
            payload = json.loads(bytes(res.body))
            cleanup_keys = payload.pop("_cleanup_keys", [])
            if cleanup_keys:
                store = get_media_store(ctx.settings)
                for key in cleanup_keys:
                    try:
                        await store.delete(key)
                    except MediaStoreError:
                        pass
            return JSONResponse(payload, status_code=200, headers=_NO_STORE)
        return res

    def _interaction(name: str, value: bool) -> Any:
        flag, kind, undo_kind = _INTERACTIONS[name]

        async def handler(request: Request) -> Response:
            account_id = _owner_account_id(request)
            if account_id is None:
                return not_found()
            item_id = _digits(request.path_params["item_id"])
            if item_id is None:
                return json_error(404, "item_not_found")

            def _execute() -> tuple[int, dict[str, Any]] | None:
                conn = open_db(ctx)
                client = open_client_db(ctx)
                try:
                    found = _actor(conn, account_id)
                    if found is None:
                        return None
                    _store, account = found
                    item = notes_store.item_flags(client, account_id, [item_id]).get(item_id)
                    if item is None:
                        raise _Refused(404, "item_not_found")
                    if name == "boost" and value and item["visibility"] not in ("public", "unlisted"):
                        raise _Refused(403, "boost_not_public")
                    if value and (_blocked(conn, federation_store.iri_host(item["object_iri"])) or _blocked(conn, federation_store.iri_host(item["author_iri"]))):
                        raise _Refused(400, "blocked_domain")
                    # Section 5.4 rule 4: the item records the state, and the task refers to the object. A repeated request changes nothing and makes no task.
                    if notes_store.set_item_flag(client, account_id, item_id, flag, value):  # type: ignore[arg-type]
                        client_store.add_client_task(client, account_id=account_id, kind=kind if value else undo_kind, target_iri=item["object_iri"], ref_id=item_id, now=time.time())
                    client.commit()
                    item[flag] = value
                    return 200, {"item_id": str(item_id), "favourited": item["favourited"], "boosted": item["boosted"]}
                finally:
                    client.close()
                    conn.close()

            return await _run(_execute)

        return handler

    def _matches(entry: dict[str, str], query: str) -> bool:
        if not query:
            return True
        name = entry["name"].lower()
        return entry["handle"].lower().lstrip("@").startswith(query) or name.startswith(query) or any(word.startswith(query) for word in name.split())

    async def mention_suggestions(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        raw_query = request.query_params.get("q", "")
        raw_limit = request.query_params.get("limit", str(_SUGGESTIONS_DEFAULT))
        if len(raw_query) > _SUGGESTION_QUERY_MAX or not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= _SUGGESTIONS_MAX):
            return json_error(400, "invalid_request")
        query = raw_query.strip().lstrip("@").lower()
        limit = int(raw_limit)

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                found = _actor(conn, account_id, need_actor=False, check_moved=False)
                if found is None:
                    return None
                _store, account = found
                own_iri = f"{origin}/ap/actors/{account.public_id}"
                followers = {str(row[0]) for row in conn.execute("SELECT actor_iri FROM federation_followers WHERE account_id=?", (account_id,))}
                entries = notes_store.mention_candidates(client, account_id, follower_iris=followers)
                known = {entry["iri"] for entry in entries}
                # The accounts of this server: a follower of the account, or an account with a public profile (``profile_public`` controls discovery, Section 3.1).
                for public_id, username, display_name, profile_public in conn.execute("SELECT public_id, username, display_name, profile_public FROM accounts WHERE status='active' AND username IS NOT NULL AND id<>? ORDER BY id", (account_id,)):
                    iri = f"{origin}/ap/actors/{public_id}"
                    if iri in known or not (iri in followers or profile_public):
                        continue
                    known.add(iri)
                    entries.append({"handle": f"@{username}@{ctx.config.handle_host}", "iri": iri, "name": str(display_name or username), "source": "follower" if iri in followers else "local"})
                out: list[dict[str, str]] = []
                for entry in entries:
                    if len(out) >= limit:
                        break
                    if entry["iri"] == own_iri or not _matches(entry, query):
                        continue
                    handle = note_text.normalize_handle(entry["handle"])
                    if handle is None or _blocked(conn, handle.rsplit("@", 1)[1]) or _blocked(conn, federation_store.iri_host(entry["iri"])):
                        continue
                    out.append({**entry, "handle": handle})
                return 200, {"suggestions": out}
            finally:
                client.close()
                conn.close()

        return await _run(_execute)

    async def timeline_vote_post(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()
        item_id = _digits(request.path_params["item_id"])
        if item_id is None:
            return json_error(404, "item_not_found")
        body = await read_json_body(request)
        if not isinstance(body, dict) or set(body) != {"choices"}:
            return json_error(400, "invalid_choices", fields=["choices"])

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                found = _actor(conn, account_id)
                if found is None:
                    return None
                _store, account = found
                item = client_store.get_timeline_item(client, account_id, item_id)
                if item is None:
                    raise _Refused(404, "item_not_found")
                if item.poll is None:
                    raise _Refused(404, "not_a_poll")
                if _blocked(conn, federation_store.iri_host(item.object_iri)) or _blocked(conn, federation_store.iri_host(item.author_iri)):
                    raise _Refused(400, "blocked_domain")
                if blocks_store.is_actor_blocked(client, account_id, item.author_iri):
                    raise _Refused(403, "blocked_actor")
                same_server_note: notes_store.Note | None = None
                prefix = f"{origin}/ap/objects/"
                if item.object_iri.startswith(prefix):
                    num = item.object_iri[len(prefix) :]
                    if num.isascii() and num.isdigit():
                        candidate = notes_store.get_note(client, int(num))
                        if candidate is not None and candidate.deleted_at is None:
                            same_server_note = candidate
                when = time.time()
                own_actor_iri = f"{origin}/ap/actors/{account.public_id}"
                try:
                    poll_view, chosen_titles = polls_store.validate_and_record_local_vote(
                        client,
                        account_id=account_id,
                        own_actor_iri=own_actor_iri,
                        item_id=item_id,
                        choices=body.get("choices"),
                        same_server_note=same_server_note,
                        now=when,
                    )
                except LookupError:
                    raise _Refused(404, "item_not_found") from None
                except polls_store.PollValidationError as exc:
                    raise _Refused(404 if exc.code == "not_a_poll" else 400, exc.code) from None
                for title in chosen_titles:
                    client_store.add_client_task(
                        client,
                        account_id=account_id,
                        kind="vote",
                        target_iri=item.author_iri,
                        ref_id=item_id,
                        now=when,
                        payload_json=json.dumps({"object_iris": [item.object_iri], "content": title}, ensure_ascii=False),
                    )
                client.commit()
                return 200, {"poll": poll_view}
            finally:
                client.close()
                conn.close()

        return await _run(_execute)

    async def kb_targets_get(request: Request) -> Response:
        account_id = _owner_account_id(request)
        if account_id is None:
            return not_found()

        def _execute() -> tuple[int, dict[str, Any]] | None:
            conn = open_db(ctx)
            try:
                found = _actor(conn, account_id, need_actor=False, check_moved=False)
                if found is None:
                    return None
                when = time.time()
                targets: list[dict[str, Any]] = []
                local_rows = conn.execute(
                    "SELECT kb.number, kb.label, kb.knowledge_type FROM kb_memberships m JOIN knowledge_bases kb ON kb.id = m.kb_id WHERE m.account_id=? AND m.state='active' AND kb.is_personal=0 AND kb.account_id IS NULL AND kb.is_public=1 AND kb.knowledge_type IN ('real', 'fictional') AND kb.number IS NOT NULL ORDER BY kb.label, kb.number",
                    (account_id,),
                ).fetchall()
                for row in local_rows:
                    num = int(row["number"])
                    targets.append({
                        "iri": f"{origin.rstrip('/')}/ap/kb/{num}",
                        "number": str(num),
                        "label": str(row["label"]),
                        "domain": ctx.config.handle_host,
                        "is_local": True,
                        "knowledge_type": row["knowledge_type"],
                    })
                remote_rows = conn.execute(
                    "SELECT DISTINCT g.kb_iri, g.domain, r.label, r.knowledge_type FROM kf_received_grants g LEFT JOIN kf_remote_knowledge_bases r ON r.iri = g.kb_iri WHERE g.account_id=? AND g.revoked_at IS NULL AND g.published_at<=? AND g.end_time>? ORDER BY COALESCE(r.label, g.kb_iri)",
                    (account_id, when, when),
                ).fetchall()
                for row in remote_rows:
                    kb_iri = str(row["kb_iri"])
                    targets.append({
                        "iri": kb_iri,
                        "number": None,
                        "label": str(row["label"] or kb_iri),
                        "domain": str(row["domain"] or federation_store.iri_host(kb_iri) or ""),
                        "is_local": False,
                        "knowledge_type": row["knowledge_type"],
                    })
                return 200, {"targets": targets}
            finally:
                conn.close()

        return await _run(_execute)

    def _note_pin(pinned: bool) -> Any:
        async def handler(request: Request) -> Response:
            account_id = _owner_account_id(request)
            if account_id is None:
                return not_found()

            def _execute() -> tuple[int, dict[str, Any]] | None:
                conn = open_db(ctx)
                client = open_client_db(ctx)
                try:
                    found = _actor(conn, account_id)
                    if found is None:
                        return None
                    note = _own_note(client, account_id, request.path_params["note_id"])
                    try:
                        updated = notes_store.set_note_pinned(client, account_id, note.public_id, pinned, now=time.time())
                    except LookupError:
                        raise _Refused(404, "note_not_found") from None
                    except ValueError as exc:
                        raise _Refused(422, str(exc)) from None
                    reactions = client_store.count_object_reactions(client, [updated.public_id])[updated.public_id]
                    quotes = quotes_store.count_approved_quotes(client, [updated.public_id])[updated.public_id]
                    poll_override = polls_store.compute_own_poll_tally(client, updated)
                    client.commit()
                    return 200, {"note": note_view(updated, origin=origin, reactions=reactions, quotes=quotes, poll_override=poll_override)}
                finally:
                    client.close()
                    conn.close()

            return await _run(_execute)

        return handler

    return [
        Route(FEDERATION_MENTION_SUGGESTIONS_API_PATH, mention_suggestions, methods=["GET"]),
        Route(FEDERATION_KB_TARGETS_API_PATH, kb_targets_get, methods=["GET"]),
        Route(FEDERATION_NOTES_API_PATH, notes_post, methods=["POST"]),
        Route(FEDERATION_NOTES_API_PATH + "/{note_id}", notes_patch, methods=["PATCH"]),
        Route(FEDERATION_NOTES_API_PATH + "/{note_id}", notes_delete, methods=["DELETE"]),
        Route(FEDERATION_NOTES_API_PATH + "/{note_id}/pin", _note_pin(True), methods=["POST"]),
        Route(FEDERATION_NOTES_API_PATH + "/{note_id}/pin", _note_pin(False), methods=["DELETE"]),
        Route(FEDERATION_TIMELINE_API_PATH + "/{item_id}/favourite", _interaction("favourite", True), methods=["POST"]),
        Route(FEDERATION_TIMELINE_API_PATH + "/{item_id}/favourite", _interaction("favourite", False), methods=["DELETE"]),
        Route(FEDERATION_TIMELINE_API_PATH + "/{item_id}/boost", _interaction("boost", True), methods=["POST"]),
        Route(FEDERATION_TIMELINE_API_PATH + "/{item_id}/boost", _interaction("boost", False), methods=["DELETE"]),
        Route(FEDERATION_TIMELINE_API_PATH + "/{item_id}/vote", timeline_vote_post, methods=["POST"]),
    ]
