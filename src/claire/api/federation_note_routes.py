"""Internal federation API of the outbound interactions (contract 1.6, FEDERATION_REMOTE_READING_DESIGN.md Sections 5.2 and 5.4, unit FP4-9).

``federation_routes.federation_internal_routes`` adds these routes to its table:

- ``GET /notes/{public_id}``: the canonical form of an own note. The sidecar makes the ``Note`` of the object path and of the delivery from it. A deleted note gives 410.
- ``GET /interaction-tasks``: the ready tasks of the kinds ``note``, ``update_note``, ``delete_note``, ``like``, ``undo_like``, ``announce``, ``undo_announce``, and of the quote kinds ``quote_request``, ``quote_authorize``, ``quote_reject``, ``quote_revoke`` (contract 1.7, unit FP4-9Q), each with a lease.
- ``POST /interaction-tasks/{id}/ack``: the result of a task, with the actors that the sidecar resolved for the mentions of a note.

The models are sealed, as in ``federation_routes``. The store functions are in ``store.federation_notes``.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Callable
from typing import Any, Literal, cast

from pydantic import Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from ..federation import notes as note_text
from ..federation import portable
from ..core import ids
from ..store import accounts as accounts_store
from ..store import federation as federation_store
from ..store import federation_blocks as blocks_store
from ..store import federation_client as client_store
from ..store import federation_notes as notes_store
from ..store import federation_polls as polls_store
from ..store import federation_quotes as quotes_store
from ..store import permalinks
from ..translation import published as published_translations
from .federation_routes import _MAX_IRI_LENGTH, _NO_STORE, OUTBOX_LEASE_SECONDS, OUTBOX_TASKS_DEFAULT, OUTBOX_TASKS_MAX, SERVER_UNAVAILABLE, OutboxAckResponse, PollData, PublishedTranslation, _error, _json, _not_found, _remote_host, _Sealed, _unavailable

__all__ = ["InteractionAckRequest", "InteractionTasksResponse", "NoteAttachment", "NoteRecord", "note_internal_routes", "note_record", "rendered_note_html"]

_log = logging.getLogger("claire.federation.notes")


class NoteMention(_Sealed):
    """One mention of a note. ``handle`` is ``@name@host`` from the text, or ``None`` for the author of the parent of a reply that has no handle (only a note from before 2026-12-02: since then the mentions are the handles of the text). ``iri`` is the actor IRI, or ``None`` until the sidecar resolves the handle."""

    handle: str | None
    iri: str | None


class NoteTag(_Sealed):
    # ``#tag`` and its address. The address is the one in the HTML.
    name: str
    href: str


class NoteAttachment(_Sealed):
    """One media attachment on an own NoteRecord (contract 1.37)."""

    url: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)
    kind: Literal["image", "video", "audio"] = "image"
    media_type: str = Field(min_length=1, max_length=128)
    name: str | None = Field(max_length=1500)
    width: int | None = Field(ge=0)
    height: int | None = Field(ge=0)
    blurhash: str | None = Field(max_length=256)
    focal_point: list[float] | None = Field(default=None, min_length=2, max_length=2)
    poster_url: str | None = Field(default=None, max_length=_MAX_IRI_LENGTH)
    duration: float | None = Field(default=None, ge=0.0)
    digest_multibase: str | None = Field(default=None, max_length=128)
    poster_digest_multibase: str | None = Field(default=None, max_length=128)


class NoteRecord(_Sealed):
    """The canonical form of one own note (Section 5.4). The sidecar makes the ``Note`` from it. ``content`` is HTML that Claire made from plain text and sanitized (RS10)."""

    public_id: str
    actor_public_id: str
    type: Literal["Note"]
    content: str
    summary: str | None
    sensitive: bool
    language: str | None
    in_reply_to: str | None
    # The group of the thread (FEP-1b12), or ``None``.
    audience: str | None
    mentions: list[NoteMention]
    tags: list[NoteTag]
    published_at: float
    updated_at: float
    # ``None`` for a note that the owner did not edit. The sidecar sets ``updated`` only for an edited note.
    edited_at: float | None
    # Contract 1.7 (unit FP4-9Q). ``quote_policy``: the sidecar makes ``canQuote`` from it. ``quote``: the quoted object while the quote is ``pending`` or ``approved``; ``None`` for a note without a quote and for a ``refused`` or ``revoked`` quote (the HTML keeps the link). ``quote_authorization``: the QuoteAuthorization of an ``approved`` quote.
    quote_policy: Literal["public", "followers", "manual", "nobody"]
    quote: str | None
    quote_authorization: str | None
    # Contract 1.19 (phase E6): the numbers of ``Like`` and ``Announce`` that the note got.
    likes: int = Field(ge=0)
    shares: int = Field(ge=0)
    # Contract 1.17. The permalink of the note (``{origin}/silvercord/{token}``): the sidecar makes ``url`` from it. ``None``: the sidecar uses the object ID.
    url: str | None
    attachments: list[NoteAttachment] = Field(default_factory=list, max_length=4)
    poll: PollData | None = None
    portable_did: str | None = None
    portable_path: str | None = None
    visibility: Literal["public", "unlisted", "followers", "direct", "kb"] = "public"
    target_kb_iri: str | None = Field(default=None, max_length=_MAX_IRI_LENGTH)
    direct_recipients: list[str] = Field(default_factory=list)
    kb_recipients: list[str] = Field(default_factory=list)
    kb_relay_inbox: str | None = Field(default=None, max_length=_MAX_IRI_LENGTH)
    translations: list[PublishedTranslation] = Field(default_factory=list, max_length=16)


class InteractionQuote(_Sealed):
    """The request of a remote actor to quote an own object: the ID of its ``QuoteRequest`` and the quoting object."""

    request_iri: str
    quoting_object_iri: str


class InteractionTaskItem(_Sealed):
    """One task of the outbound interactions (Section 5.2).

    ``note``, ``update_note``: ``ref_id`` is the number of the note; the sidecar reads ``/notes/{ref_id}``. For a reply, ``recipients`` has the author of the parent: the sidecar sends the activity to its inbox also when the note does not mention it, without a ``Mention`` tag and without an entry in ``cc`` (owner decision 2026-12-02); else ``recipients`` is empty. ``delete_note``: ``ref_id`` is the number of the deleted note, and ``recipients`` has the actors that got the note in addition to the followers.
    ``like``, ``announce``: ``object_iri`` is the remote object, ``recipients`` has its author, and ``ref_id`` is the number in the activity ID (``{actor}#likes/{ref_id}``, ``{actor}#announces/{ref_id}``). ``undo_like``, ``undo_announce``: ``ref_id`` is the number of the activity that is undone.

    Quotes (contract 1.7, unit FP4-9Q). ``quote_request``: ``ref_id`` is the number of the quoting note, ``object_iri`` is the quoted object, and ``recipients`` has its author first, then the author of the parent of a reply; the sidecar sends ``QuoteRequest`` and then ``Create`` of the note. Without ``object_iri`` (a blocked domain applies to the quoted object now) the sidecar sends the ``Create`` only. ``quote_authorize``, ``quote_reject``, ``quote_revoke``: ``ref_id`` is the number of the authorization (``/ap/quote-authorizations/{ref_id}``), ``object_iri`` is the own object that is quoted, ``recipients`` has the quoting actor, and ``quote`` has the request and the quoting object.
    """

    id: int
    kind: Literal["note", "update_note", "delete_note", "like", "undo_like", "announce", "undo_announce", "quote_request", "quote_authorize", "quote_reject", "quote_revoke"]
    actor_public_id: str
    ref_id: str
    object_iri: str | None
    recipients: list[str]
    quote: InteractionQuote | None
    created_at: float
    lease_until: float


class InteractionTasksResponse(_Sealed):
    # Oldest first. Each task has a lease until ``lease_until``.
    tasks: list[InteractionTaskItem]


class ResolvedMention(_Sealed):
    handle: str = Field(min_length=3, max_length=512)
    iri: str = Field(min_length=1, max_length=_MAX_IRI_LENGTH)


class InteractionAckRequest(_Sealed):
    result: Literal["handed_off", "rejected"]
    error_code: str | None = Field(pattern=r"^[a-z0-9_]{1,64}$")
    # The actors that the sidecar resolved for the handles of a ``note`` or ``update_note`` task. Empty for the other kinds.
    mentions: list[ResolvedMention] = Field(max_length=note_text.NOTE_MAX_MENTIONS)


def note_record(note: notes_store.Note, *, actor_public_id: str, origin: str, url: str | None, likes: int, shares: int, poll_override: dict[str, Any] | None = None, portable_did: str | None = None, portable_path: str | None = None, visibility: Literal["public", "unlisted", "followers", "direct", "kb"] | None = None, target_kb_iri: str | None = None, direct_recipients: list[str] | tuple[str, ...] | None = None, kb_recipients: list[str] | tuple[str, ...] = (), kb_relay_inbox: str | None = None, translations: list[PublishedTranslation] | tuple[PublishedTranslation, ...] = ()) -> NoteRecord:
    attachments = [
        NoteAttachment(
            url=str(a["url"]),
            kind=cast(Literal["image", "video", "audio"], a.get("kind")) if a.get("kind") in ("image", "video", "audio") else "image",
            media_type=str(a["media_type"]),
            name=a.get("name"),
            width=a.get("width"),
            height=a.get("height"),
            blurhash=a.get("blurhash"),
            focal_point=a.get("focal_point"),
            poster_url=a.get("poster_url"),
            duration=a.get("duration"),
            digest_multibase=a.get("digest_multibase"),
            poster_digest_multibase=a.get("poster_digest_multibase"),
        )
        for a in (note.attachments or [])[:4]
        if isinstance(a, dict) and a.get("url") and a.get("media_type")
    ]
    poll_source = poll_override if poll_override is not None else note.poll
    poll = None if poll_source is None else PollData.model_validate(poll_source)
    resolved_visibility = visibility if visibility is not None else note.visibility
    resolved_kb_iri = target_kb_iri if target_kb_iri is not None else note.target_kb_iri
    resolved_direct = list(direct_recipients) if direct_recipients is not None else list(note.direct_recipients)
    return NoteRecord(
        public_id=str(note.public_id), actor_public_id=actor_public_id, type="Note", content=note.content_html, summary=note.summary, sensitive=note.sensitive, language=note.language, in_reply_to=note.in_reply_to_iri, audience=note.audience_iri,
        mentions=[NoteMention(handle=m.get("handle"), iri=m.get("iri")) for m in note.mentions], tags=[NoteTag(name=f"#{tag}", href=note_text.hashtag_href(origin, tag)) for tag in note.tags],
        published_at=note.published_at, updated_at=note.updated_at, edited_at=note.edited_at,
        quote_policy=note.quote_policy, quote=note.quote_of_iri if note.quote_state in ("pending", "approved") else None, quote_authorization=note.quote_authorization_iri if note.quote_state == "approved" else None,
        url=url, attachments=attachments, poll=poll, likes=likes, shares=shares, portable_did=portable_did, portable_path=portable_path,
        visibility=resolved_visibility, target_kb_iri=resolved_kb_iri, direct_recipients=resolved_direct, kb_recipients=list(kb_recipients), kb_relay_inbox=kb_relay_inbox, translations=list(translations),
    )


def rendered_note_html(note: notes_store.Note, *, origin: str) -> str:
    """The HTML of a note from its text, with a link for each mention that has an actor IRI."""
    known = {str(m["handle"]): m.get("iri") for m in note.mentions if m.get("handle")}
    return note_text.render_note(note.content_text, origin=origin, mention_iris=known, quote_url=note.quote_of_iri).html


def note_internal_routes(settings: Any, *, now: Callable[[], float], origin: Callable[[], str], open_store: Callable[[], Any], open_client: Callable[[], Any], actor_account_ids: Callable[[Any], list[int]], ensure_portable_identity: Callable[[Any], Any] | None = None) -> list[BaseRoute]:
    """The routes of this module. The callables are the helpers of ``federation_internal_routes``: the canonical origin, a read connection of ``claire.db`` as an ``AccountStore``, a connection of ``client.db``, and the accounts that are actors now (FEDERATION_GO_LIVE_DESIGN.md decisions GD5 and GD7)."""

    def _actors() -> dict[int, str]:
        """The accounts that are actors now, with their public IDs."""
        store = open_store()
        try:
            return {account_id: str(store.get(account_id).public_id) for account_id in actor_account_ids(store)}
        finally:
            store.conn.close()

    def _actor_account(account_id: int) -> Any:
        store = open_store()
        try:
            if account_id not in set(actor_account_ids(store)):
                return None
            account = store.get(account_id)
        finally:
            store.conn.close()
        return account if ensure_portable_identity is None else ensure_portable_identity(account)

    def _kb_delivery_targets(conn: Any, client: Any, *, base_origin: str, note_row: notes_store.Note, now_ts: float) -> tuple[list[str], str | None]:
        if note_row.visibility != "kb":
            return [], None
        if note_row.target_kb_id is not None:
            kb_row = conn.execute("SELECT number FROM knowledge_bases WHERE id=? AND is_personal=0", (note_row.target_kb_id,)).fetchone()
            if kb_row is None or kb_row["number"] is None:
                return [], None
            kb_num = int(kb_row["number"])
            recipients: list[str] = []
            acct_store = accounts_store.AccountStore(conn)
            for (member_aid,) in conn.execute("SELECT account_id FROM kb_memberships WHERE kb_id=? AND state='active'", (note_row.target_kb_id,)).fetchall():
                aid = int(member_aid)
                if aid == note_row.account_id:
                    continue
                try:
                    m_acc = acct_store.get(aid)
                except accounts_store.AccountNotFound:
                    continue
                if m_acc.status != "active" or not m_acc.username:
                    continue
                iri = portable.account_portable_actor_iri(m_acc, base_origin)
                if not blocks_store.is_actor_blocked(client, note_row.account_id, iri):
                    recipients.append(iri)
            for (grant_iri,) in conn.execute("SELECT DISTINCT actor_iri FROM kf_grants WHERE kb_number=? AND revoked_at IS NULL AND published_at<=? AND end_time>?", (kb_num, now_ts, now_ts)).fetchall():
                iri = str(grant_iri)
                if not _blocked(conn, iri) and not _no_delivery(conn, iri) and not blocks_store.is_actor_blocked(client, note_row.account_id, iri):
                    recipients.append(iri)
            return list(dict.fromkeys(recipients)), None
        if note_row.target_kb_iri:
            row = conn.execute("SELECT payload FROM kf_remote_knowledge_bases WHERE iri=?", (note_row.target_kb_iri,)).fetchone()
            relay_inbox = None
            if row is not None and row["payload"]:
                try:
                    payload = json.loads(str(row["payload"]))
                    if isinstance(payload, dict) and isinstance(payload.get("inbox"), str) and payload["inbox"].startswith(("http://", "https://")):
                        relay_inbox = str(payload["inbox"])
                except ValueError:
                    pass
            if relay_inbox is None:
                relay_inbox = f"{note_row.target_kb_iri.rstrip('/')}/inbox"
            return [], relay_inbox
        return [], None

    def note(request: Request) -> Response:
        try:
            public_id = ids.parse_public_id(request.path_params["public_id"])
        except ValueError:
            return _not_found()
        client = open_client()
        try:
            found = notes_store.get_note(client, public_id)
            reactions = client_store.count_object_reactions(client, [public_id])[public_id]
            live_poll = None if found is None or found.deleted_at is not None else polls_store.compute_own_poll_tally(client, found, now=now())
        finally:
            client.close()
        if found is None:
            return _not_found()
        # A deleted note is gone in all states of the account, the same as a deleted object.
        if found.deleted_at is not None:
            return JSONResponse({"error": "gone", "gone_at": found.deleted_at}, status_code=410, headers=_NO_STORE)
        actor_account = _actor_account(found.account_id)
        # Decision GD7: own notes follow Mastodon and Fedify defaults and stay public for each actor regardless of ``profile_public``.
        if actor_account is None:
            return _not_found()
        actor_public_id = str(actor_account.public_id)
        portable_did = actor_account.portable_did
        portable_path = (found.portable_path or portable.default_portable_object_path(found.public_id)) if portable_did else None
        token = permalinks.ensure_note_token(settings.db_file, found.public_id, found.account_id) if found.visibility in ("public", "unlisted") else None
        kb_recipients: list[str] = []
        kb_relay_inbox: str | None = None
        translations: list[PublishedTranslation] = []
        canonical_origin = origin()
        if found.visibility in ("kb", "public", "unlisted"):
            store = open_store()
            client2 = open_client()
            try:
                if found.visibility == "kb":
                    kb_recipients, kb_relay_inbox = _kb_delivery_targets(store.conn, client2, base_origin=canonical_origin, note_row=found, now_ts=now())
                else:
                    translations = [
                        PublishedTranslation.model_validate(item)
                        for item in published_translations.published_object_translations(store.conn, client2, origin=canonical_origin, public_id=found.public_id, part="post")
                    ]
            finally:
                client2.close()
                store.conn.close()
        return _json(note_record(found, actor_public_id=actor_public_id, origin=canonical_origin, url=None if token is None else permalinks.permalink_url(canonical_origin, token), likes=reactions["like"], shares=reactions["announce"], poll_override=live_poll, portable_did=portable_did, portable_path=portable_path, kb_recipients=kb_recipients, kb_relay_inbox=kb_relay_inbox, translations=translations))

    def _blocked(conn: Any, iri: str) -> bool:
        # RD30: an address of this server is a peer as an address of another server; this server is never a blocked domain.
        if iri.startswith(f"{origin()}/") or portable.local_actor_public_id(conn, origin(), iri) is not None:
            return False
        host = _remote_host(iri, origin())
        return host is None or federation_store.blocking_domain(conn, host) is not None

    def _no_delivery(conn: Any, iri: str) -> bool:
        """True when the server of the address ``iri`` gets no delivery (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 7.3). Claire makes the final check; the sidecar has the same rule (contract 1.29)."""
        return _unavailable(conn, federation_store.iri_host(iri))

    def _reply_author(conn: Any, client: Any, actors: dict[int, str], note: notes_store.Note) -> str | None:
        """The actor IRI of the author of the parent of a reply, or ``None``. The note goes to the inbox of this author also when the note does not mention it (owner decision 2026-12-02): the author gets no ``Mention`` tag and is not in ``cc``.

        The author is the author of the item of the account, else the account of this server that owns the published object or the note (a reply from the 의견 tab). The own actor and an actor on a blocked domain are not given.
        """
        if note.visibility in ("direct", "kb"):
            return None
        parent = note.in_reply_to_iri
        if parent is None:
            return None
        author = client_store.timeline_item_author(client, note.account_id, parent)
        number = portable.local_object_public_id(conn, origin(), parent, client_conn=client)
        acct_store = accounts_store.AccountStore(conn)
        if author is None and number is not None:
            owning = federation_store.owning_object(conn, number)
            parent_note = None if owning is not None else notes_store.get_note(client, number)
            owner = owning[0].account_id if owning is not None else None if parent_note is None or parent_note.deleted_at is not None else parent_note.account_id
            if owner is not None and int(owner) in actors:
                owner_acct = acct_store.get(int(owner))
                author = portable.account_portable_actor_iri(owner_acct, origin())
        own_acct = acct_store.get(note.account_id) if note.account_id in actors else None
        own_aliases = set() if own_acct is None else portable.actor_iri_aliases(origin(), own_acct.public_id, portable_did=own_acct.portable_did, portable_actor_path=own_acct.portable_actor_path, gateways=own_acct.portable_gateways)
        if author is None or author in own_aliases or _blocked(conn, author):
            return None
        if note.visibility == "followers":
            base = origin()
            is_follower = any(portable.same_actor_id(author, str(r[0]), conn=conn, origin=base) for r in conn.execute("SELECT actor_iri FROM federation_followers WHERE account_id=?", (note.account_id,)).fetchall())
            is_mentioned = any(isinstance(m, dict) and m.get("iri") and portable.same_actor_id(author, str(m["iri"]), conn=conn, origin=base) for m in note.mentions)
            if not (is_follower or is_mentioned):
                return None
        return author

    def interaction_tasks(request: Request) -> Response:
        raw_limit = request.query_params.get("limit", str(OUTBOX_TASKS_DEFAULT))
        if not (raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= OUTBOX_TASKS_MAX):
            return _error(400, "invalid_request")
        actors = _actors()
        store = open_store()
        client = open_client()
        try:
            # Only a task of an account that is an actor now is given (Section 5.4 rule 11, decision GD7).
            leased = notes_store.lease_interaction_tasks(client, account_ids=list(actors), now=now(), lease_seconds=OUTBOX_LEASE_SECONDS, limit=int(raw_limit))
            items = []

            def refuse(task: client_store.ClientTask, code: str) -> None:
                client_store.ack_client_task(client, task.id, result="rejected", error_code=code, now=now())
                if task.kind in ("like", "announce") and task.ref_id is not None:
                    notes_store.set_item_flag(client, task.account_id, task.ref_id, "favourited" if task.kind == "like" else "boosted", False)

            for task in leased:
                ref_id, object_iri, recipients, quote = task.ref_id, None, [], None
                if task.kind in quotes_store.QUOTE_TASK_KINDS and task.kind != "quote_request":
                    # The answer to a request of a remote actor. The state of the request can change before the sidecar takes the task (the owner revokes an approval): then the task of the new state follows.
                    row = None if task.ref_id is None else quotes_store.get_authorization(client, task.ref_id)
                    wanted = {"quote_authorize": ("approved",), "quote_reject": ("refused", "revoked"), "quote_revoke": ("revoked",)}[task.kind]
                    if row is None or row.account_id != task.account_id or row.state not in wanted:
                        refuse(task, "state_changed")
                        continue
                    if _blocked(store.conn, row.quoting_actor_iri) or _blocked(store.conn, row.quoting_object_iri):
                        refuse(task, "blocked_domain")
                        continue
                    if _no_delivery(store.conn, row.quoting_actor_iri):
                        # The answer has one recipient, and its server gets no delivery (decision A8).
                        refuse(task, SERVER_UNAVAILABLE)
                        continue
                    object_iri, recipients = f"{origin()}/ap/objects/{row.object_public_id}", [row.quoting_actor_iri]
                    quote = InteractionQuote(request_iri=row.request_iri, quoting_object_iri=row.quoting_object_iri)
                elif task.kind in ("note", "update_note", "delete_note", "quote_request"):
                    found = None if task.ref_id is None else notes_store.get_note(client, task.ref_id)
                    if found is None or found.account_id != task.account_id or (found.deleted_at is None) == (task.kind == "delete_note"):
                        # The owner deleted the note before the sidecar took the task: the delete_note task follows.
                        refuse(task, "note_removed")
                        continue
                    # The author of the parent of a reply gets the note also without a mention (owner decision 2026-12-02).
                    reply_author = _reply_author(store.conn, client, actors, found)
                    if reply_author is not None and _no_delivery(store.conn, reply_author):
                        if task.kind == "note":
                            # A new reply to an object of a server that gets no delivery is not sent (decision A8).
                            refuse(task, SERVER_UNAVAILABLE)
                            continue
                        # An edit, a delete, and a quote request go to the other recipients: an actor on that server is no recipient.
                        reply_author = None
                    if task.kind == "delete_note":
                        if found.visibility == "direct":
                            recipients = list(dict.fromkeys(iri for iri in found.direct_recipients if iri and not _blocked(store.conn, iri) and not _no_delivery(store.conn, iri)))
                        elif found.visibility == "kb":
                            kb_recips, _kb_inbox = _kb_delivery_targets(store.conn, client, base_origin=origin(), note_row=found, now_ts=now())
                            if found.target_kb_id is not None:
                                recipients = [iri for iri in kb_recips if not _blocked(store.conn, iri) and not _no_delivery(store.conn, iri)]
                            elif found.target_kb_iri:
                                recipients = [found.target_kb_iri] if not _blocked(store.conn, found.target_kb_iri) and not _no_delivery(store.conn, found.target_kb_iri) else []
                        else:
                            # The author of a quoted object and the author of the parent got the note too.
                            recipients = list(dict.fromkeys(iri for iri in [*(m.get("iri") for m in found.mentions), found.audience_iri, found.quote_author_iri, reply_author] if iri and not _blocked(store.conn, iri) and not _no_delivery(store.conn, iri)))
                    elif reply_author is not None:
                        recipients = [reply_author]
                    if task.kind == "quote_request":
                        if found.quote_of_iri is None or found.quote_author_iri is None:
                            refuse(task, "no_quote")
                            continue
                        if _blocked(store.conn, found.quote_of_iri) or _blocked(store.conn, found.quote_author_iri):
                            # A domain block came after the owner wrote the note: no request goes out, the quote is refused, and the note is sent with the link only.
                            client.execute("UPDATE federation_notes SET quote_state='refused' WHERE public_id=?", (found.public_id,))
                        else:
                            # The first recipient is the author of the quoted object; the author of the parent of a reply follows.
                            object_iri, recipients = found.quote_of_iri, list(dict.fromkeys([found.quote_author_iri, *recipients]))
                else:
                    flags = {} if task.ref_id is None else notes_store.item_flags(client, task.account_id, [task.ref_id])
                    item = flags.get(task.ref_id) if task.ref_id is not None else None
                    if item is None or item["object_iri"] != task.target_iri:
                        # The item is gone (for example, the author deleted the post).
                        refuse(task, "item_removed")
                        continue
                    if _blocked(store.conn, item["object_iri"]) or _blocked(store.conn, item["author_iri"]):
                        refuse(task, "blocked_domain")
                        continue
                    if task.kind in ("like", "undo_like") and _no_delivery(store.conn, item["author_iri"]):
                        # The author is the one recipient of a like, and its server gets no delivery (decision A8). A boost goes to the followers: its task keeps the address of the author, and the sidecar makes no delivery to that server.
                        refuse(task, SERVER_UNAVAILABLE)
                        continue
                    object_iri, recipients = item["object_iri"], [item["author_iri"]]
                    # The number of the activity ID: this task, or for an Undo the task of the activity that is undone.
                    ref_id = task.id if task.kind in ("like", "announce") else notes_store.original_task_id(client, task)
                if ref_id is None:
                    refuse(task, "no_activity")
                    continue
                items.append(InteractionTaskItem(id=task.id, kind=task.kind, actor_public_id=actors[task.account_id], ref_id=str(ref_id), object_iri=object_iri, recipients=recipients, quote=quote, created_at=task.created_at, lease_until=float(task.lease_until or 0.0)))
            client.commit()
        finally:
            client.close()
            store.conn.close()
        return _json(InteractionTasksResponse(tasks=items))

    async def interaction_task_ack(request: Request) -> Response:
        raw_id = request.path_params["task_id"]
        try:
            body = InteractionAckRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "invalid_request")
        if not (raw_id.isascii() and raw_id.isdigit() and raw_id[0] != "0" and len(raw_id) <= 18):
            return _not_found()
        canonical = origin()

        def _apply() -> Any:
            store = open_store()
            try:
                # Claire makes the final check of the domain blocks: a resolved actor on a blocked domain is not stored.
                resolved = {m.handle.lower(): m.iri for m in body.mentions if not _blocked(store.conn, m.iri)}
                public_ids = {account_id: store.get(account_id) for account_id in actor_account_ids(store)}
            finally:
                store.conn.close()
            client = open_client()
            try:
                task = client_store.get_client_task(client, int(raw_id))
                if task is None or task.kind not in notes_store.INTERACTION_KINDS:
                    return None
                if task.status == "pending":
                    if body.result == "handed_off" and task.kind in ("note", "update_note", "quote_request") and resolved and task.ref_id is not None:
                        found = notes_store.get_note(client, task.ref_id)
                        if found is not None and found.deleted_at is None:
                            mentions = [{**m, "iri": m.get("iri") or resolved.get(str(m.get("handle") or "").lower())} for m in found.mentions]
                            if mentions != found.mentions:
                                # The HTML gets the links of the resolved mentions, in the note and in its item of the timeline.
                                html = rendered_note_html(dataclasses.replace(found, mentions=mentions), origin=canonical)
                                notes_store.set_note_mentions(client, found.public_id, mentions=mentions, content_html=html)
                                author_acct = public_ids.get(found.account_id)
                                if author_acct is not None:
                                    author_iris = list(portable.actor_iri_aliases(canonical, author_acct.public_id, portable_did=author_acct.portable_did, portable_actor_path=author_acct.portable_actor_path, gateways=author_acct.portable_gateways))
                                    object_iris = [f"{canonical}/ap/objects/{found.public_id}"]
                                    if author_acct.portable_did:
                                        object_iris.append(portable.object_portable_iri(canonical, found.public_id, portable_did=author_acct.portable_did, portable_path=found.portable_path))
                                    obj_marks = ",".join("?" for _ in object_iris)
                                    auth_marks = ",".join("?" for _ in author_iris)
                                    client.execute(f"UPDATE federation_timeline_items SET content_html=? WHERE account_id=? AND object_iri IN ({obj_marks}) AND author_iri IN ({auth_marks})", (html, found.account_id, *object_iris, *author_iris))
                    if body.result == "rejected" and task.kind in ("like", "announce") and task.ref_id is not None:
                        # The remote server did not get the activity: the item shows no favourite or boost.
                        notes_store.set_item_flag(client, task.account_id, task.ref_id, "favourited" if task.kind == "like" else "boosted", False)
                task = client_store.ack_client_task(client, task.id, result=body.result, error_code=body.error_code, now=now())
                client.commit()
                return task
            finally:
                client.close()

        task = await run_in_threadpool(_apply)
        if task is None:
            return _not_found()
        _log.info("interaction task %s (%s): %s%s", task.id, task.kind, task.status, "" if task.error_code is None else f" ({task.error_code})")
        return _json(OutboxAckResponse(id=task.id, status=task.status))

    return [
        Route("/notes/{public_id}", note, methods=["GET"]),
        Route("/interaction-tasks", interaction_tasks, methods=["GET"]),
        Route("/interaction-tasks/{task_id}/ack", interaction_task_ack, methods=["POST"]),
    ]
