"""Entities of the Mastodon-compatible client API (unit ``FNU5``): the shapes ``Account``, ``Status``, ``MediaAttachment``, ``Poll``, ``Relationship``, and ``Notification`` of the documentation of the Mastodon API, made from the stored data of the federation client (``client.db``) and of the accounts (``claire.db``).

The builder reads only stored data. It makes no request to another server and no activity. What Claire does not store is an honest empty value, not a guess: the avatar of an actor of another server (a timeline item has the name and the handle of its author only) is the neutral image of this server, and the counters of a post of another server are 0.

Identifiers:

- A status ``id`` is the ID of the timeline item of the caller (``federation_timeline_items.id``); an item of another account does not exist for the caller.
- An item that a boost brought is a status of the announcer with the post in ``reblog``. The post in ``reblog`` has the ID of the item plus ``BOOST_INNER_OFFSET``, so that the two entities have different IDs in the store of a client application.
- The boost of the caller itself is a status of the caller with the post in ``reblog``; it has the ID of the item plus ``OWN_BOOST_OFFSET``.
- Each route takes the three forms (``item_id_of``).
- An account ``id`` is the number of the actor for the caller in ``mastodon_api_actors`` (``store.mastodon_api``). It is valid for the caller only.
"""

from __future__ import annotations

import html
import time
from datetime import UTC, datetime
from typing import Any

from ...federation import portable
from ...federation import notes as note_text
from ...store import accounts as accounts_store
from ...store import federation as federation_store
from ...store import federation_actors as actors_store
from ...store import federation_client as client_store
from ...store import federation_media as media_records
from ...store import federation_notes as notes_store
from ...store import federation_polls as polls_store
from ...store import federation_profile_media as profile_media_store
from ...store import mastodon_api as api_store
from .. import usercontent
from ..accounts_routes.common import AccountsContext
from ..accounts_routes.console_federation_panels import actor_state
from ..accounts_routes.federation_notes import item_extras

__all__ = ["BOOST_INNER_OFFSET", "OWN_BOOST_OFFSET", "Builder", "iso_time", "item_id_of"]

# See the module text. The sums stay inside a signed 64-bit integer, and an item ID is below 2**61.
BOOST_INNER_OFFSET = 1 << 62
OWN_BOOST_OFFSET = 1 << 61
_AVATAR_PATH = "/static/mastodon_api/avatar.png"
_HEADER_PATH = "/static/mastodon_api/header.png"
# The time of an actor whose creation time this server does not have. The entity needs a time.
_UNKNOWN_TIME = "1970-01-01T00:00:00.000Z"


def iso_time(value: float | None) -> str | None:
    """A Unix time as the ISO 8601 form of the Mastodon API (UTC, milliseconds), or ``None``. A time of another server that no calendar date of the years 1 to 9999 has (the object of an actor can have each number) is ``None`` too: one such post must not stop the answer of a list."""
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value), UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int((float(value) % 1) * 1000):03d}Z"
    except (ValueError, OverflowError, OSError):
        return None


def item_id_of(raw: str) -> tuple[int, str] | None:
    """The item ID of a status ``id`` of a path, and the form of the ID: ``item`` (the ID of the item), ``inner`` (the post inside a boost that brought the item), or ``own_boost`` (the boost of the caller). ``None`` for a value that is not a status ID."""
    if not (raw.isascii() and raw.isdigit() and raw[0] != "0" and len(raw) <= 19):
        return None
    number = int(raw)
    if number > BOOST_INNER_OFFSET:
        return (number - BOOST_INNER_OFFSET, "inner") if number - BOOST_INNER_OFFSET < OWN_BOOST_OFFSET else None
    if number > OWN_BOOST_OFFSET:
        return (number - OWN_BOOST_OFFSET, "own_boost") if number < BOOST_INNER_OFFSET else None
    return (number, "item") if number < OWN_BOOST_OFFSET else None


def _paragraphs(text: str) -> str:
    """Plain text as paragraphs of escaped HTML (the ``note`` of an account of this server)."""
    blocks = [block.strip() for block in text.replace("\r\n", "\n").split("\n\n") if block.strip()]
    return "".join(f"<p>{html.escape(block, quote=False).replace(chr(10), '<br>')}</p>" for block in blocks)


class Builder:
    """Makes the entities for one caller. ``conn`` is a ``claire.db`` connection, ``client`` a ``client.db`` connection that can write (a new actor gets its number). The caller of the builder commits ``client``."""

    def __init__(self, ctx: AccountsContext, conn: Any, client: Any, account: accounts_store.Account, *, now: float | None = None) -> None:
        self.ctx = ctx
        self.conn = conn
        self.client = client
        self.account = account
        self.now = time.time() if now is None else now
        self.origin = ctx.config.public_origin.rstrip("/")
        self.handle_host = ctx.config.handle_host
        self.own_actor = f"{self.origin}/ap/actors/{account.public_id}"
        self._store = accounts_store.AccountStore(conn)
        self._canonical: dict[str, str] = {}
        self._local: dict[str, accounts_store.Account | None] = {}
        self._remote_actors: dict[str, dict[str, Any] | None] = {}
        self._numbers: dict[str, int] = {}
        self._following: dict[str, Any] | None = None
        self._followers: set[str] | None = None

    # --- Actors -------------------------------------------------------------------------------------

    def canonical_actor(self, iri: str) -> str:
        """The address of an actor for the number table: the classic address for an actor of this server (also from its Compatible Identifier), else the address as it is."""
        found = self._canonical.get(iri)
        if found is None:
            public_id = portable.local_actor_public_id(self.conn, self.origin, iri)
            found = iri if public_id is None else f"{self.origin}/ap/actors/{public_id}"
            self._canonical[iri] = found
        return found

    def local_account(self, iri: str) -> accounts_store.Account | None:
        """The account of this server that is the actor ``iri`` now, or ``None`` (an actor of another server, or an account that is not an actor)."""
        key = self.canonical_actor(iri)
        if key not in self._local:
            public_id = portable.local_actor_public_id(self.conn, self.origin, key)
            account = None if public_id is None else self._store.find_by_public_id(public_id)
            self._local[key] = account if account is not None and actor_state(account) == "active" else None
        return self._local[key]

    def actor_numbers(self, iris: list[str]) -> None:
        """Give each actor address its number (one statement for a list)."""
        missing = [key for key in {self.canonical_actor(iri) for iri in iris if iri} if key not in self._numbers]
        if missing:
            self._numbers.update(api_store.actor_ids(self.client, self.account.id, missing, now=self.now))

    def actor_number(self, iri: str) -> int:
        key = self.canonical_actor(iri)
        if key not in self._numbers:
            self.actor_numbers([iri])
        return self._numbers[key]

    def actor_of_number(self, number: int) -> str | None:
        """The actor of a number that an answer gave to the caller. A number of another account is not a number here."""
        return api_store.actor_iri(self.client, self.account.id, number)

    def actor_addresses(self, iri: str) -> list[str]:
        """Each address that a stored row can have for the actor: for an account of this server its classic address, its Compatible Identifiers, and its ``ap://`` address; for another actor the address itself."""
        local = self.local_account(iri)
        if local is None:
            return [iri]
        return sorted(portable.actor_iri_aliases(self.origin, local.public_id, portable_did=local.portable_did, portable_actor_path=local.portable_actor_path, gateways=local.portable_gateways))

    def _media_address(self, path: str) -> str:
        return f"{self.origin}{path}"

    def _remote_actor_profile(self, iri: str) -> dict[str, Any] | None:
        if iri not in self._remote_actors:
            has_table = self.client.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='federation_remote_actors'").fetchone() is not None
            actor = actors_store.get_remote_actor(self.client, iri) if has_table else None
            self._remote_actors[iri] = None if actor is None else actor.to_profile_dict()
        return self._remote_actors[iri]

    def _remote_media_base(self) -> str:
        roles = self.ctx.config.host_roles
        return (None if roles is None else roles.origin("media")) or self.origin

    def account_entity(self, iri: str, profile: dict[str, Any] | None = None) -> dict[str, Any]:
        """The ``Account`` of an actor. ``profile`` is the stored profile of an actor of another server, enriched with ``federation_remote_actors`` when available."""
        local = self.local_account(iri)
        if local is not None:
            return self.local_account_entity(local)
        cached = self._remote_actor_profile(iri)
        merged: dict[str, Any] = dict(cached) if cached is not None else {}
        if profile:
            for key, value in profile.items():
                if value is not None or key not in merged:
                    merged[key] = value
        handle = str(merged.get("handle") or "").lstrip("@")
        host = federation_store.iri_host(iri) or ""
        username = handle.split("@", 1)[0] if handle else (iri.rstrip("/").rsplit("/", 1)[-1] or host)
        acct = handle if "@" in handle else (f"{username}@{host}" if host else username)
        name = str(merged.get("name") or "") or username
        actor_type = str(merged.get("type") or "")
        raw_url = merged.get("url")
        safe_url = str(raw_url).strip() if isinstance(raw_url, str) and raw_url.strip().startswith(("http://", "https://")) and federation_store.iri_host(raw_url.strip()) is not None else iri
        raw_summary_html = merged.get("summary_html")
        note = _paragraphs(usercontent.remote_item_text(str(raw_summary_html), 1000)) if isinstance(raw_summary_html, str) and raw_summary_html.strip() else ""
        fields_out = []
        for entry in (merged.get("fields") or [])[:4]:
            if not isinstance(entry, dict):
                continue
            f_name = str(entry.get("name") or "")
            if not f_name:
                continue
            f_val = str(entry.get("value") or "") or usercontent.remote_item_text(str(entry.get("value_html") or ""), 512)
            fields_out.append({"name": f_name, "value": html.escape(f_val, quote=False), "verified_at": None})

        local_prefix = f"{self.origin}/media/federation/"
        raw_icon = str(merged.get("icon") or "").strip()
        raw_image = str(merged.get("image") or "").strip()
        hl_gateways = [str(gw) for gw in (merged.get("gateways") or []) if isinstance(gw, str) and gw]
        if hl_gateways:
            hl_urls = [u for u in (raw_icon, raw_image) if portable.extract_hashlink_digest(u) is not None]
            if hl_urls:
                media_records.register_urls(self.client, hl_urls, now=self.now, fallback_gateways_by_url={u: hl_gateways for u in hl_urls})
        remote_media = [{"url": u, "media_type": "image/*"} for u in (raw_icon, raw_image) if u and u.startswith(("http://", "https://")) and not u.startswith(local_prefix)]
        if remote_media and self.client.in_transaction:
            self.client.commit()
        proxy = usercontent.remote_media_urls(self.ctx.db_file, account_id=self.account.id, content_html="", attachments=remote_media, media_base=self._remote_media_base(), secret_service=getattr(self.ctx.settings, "secret_service", None)) if remote_media else (lambda _u: None)
        avatar = raw_icon if raw_icon.startswith(local_prefix) else (proxy(raw_icon) if raw_icon else None) or self._media_address(_AVATAR_PATH)
        header = raw_image if raw_image.startswith(local_prefix) else (proxy(raw_image) if raw_image else None) or self._media_address(_HEADER_PATH)
        return {
            "id": str(self.actor_number(iri)), "username": username, "acct": acct, "display_name": name, "locked": bool(merged.get("locked")), "bot": actor_type in ("Service", "Application"), "group": actor_type == "Group", "discoverable": None, "indexable": bool(merged.get("indexable")), "noindex": None, "created_at": _UNKNOWN_TIME,
            "note": note, "url": safe_url, "uri": iri, "avatar": avatar, "avatar_static": avatar, "header": header, "header_static": header,
            "followers_count": 0, "following_count": 0, "statuses_count": 0, "last_status_at": None, "hide_collections": None, "emojis": [], "fields": fields_out,
        }

    def local_account_entity(self, account: accounts_store.Account) -> dict[str, Any]:
        """The ``Account`` of an account of this server that is an actor: its public profile data and its public numbers."""
        iri = f"{self.origin}/ap/actors/{account.public_id}"
        media = profile_media_store.list_account_profile_media(self.conn, account.id)
        avatar = self._media_address(f"/media/federation/{media['avatar'].media_id}" if "avatar" in media else _AVATAR_PATH)
        header = self._media_address(f"/media/federation/{media['header'].media_id}" if "header" in media else _HEADER_PATH)
        statuses = notes_store.count_notes(self.client, account.id, public_only=True) + federation_store.count_objects(self.conn, account.id, public_themes_only=True)
        return {
            "id": str(self.actor_number(iri)), "username": str(account.username), "acct": str(account.username), "display_name": account.display_name or str(account.username), "locked": False, "bot": False, "group": False,
            "discoverable": bool(account.profile_public), "indexable": bool(account.indexable), "noindex": not account.indexable, "created_at": iso_time(account.created_at), "note": _paragraphs(account.summary or ""),
            "url": f"{self.origin}/@{account.username}", "uri": iri, "avatar": avatar, "avatar_static": avatar, "header": header, "header_static": header,
            "followers_count": federation_store.count_followers(self.conn, account.id), "following_count": client_store.count_accepted_following(self.client, account.id), "statuses_count": statuses, "last_status_at": None, "hide_collections": bool(getattr(account, "hide_collections", False)), "emojis": [],
            "fields": [{"name": str(field.get("name") or ""), "value": html.escape(str(field.get("value") or ""), quote=False), "verified_at": None} for field in account.profile_fields],
        }

    def credential_account(self) -> dict[str, Any]:
        """The ``CredentialAccount`` of the caller: its ``Account`` with ``source``."""
        account = self.account
        entity = self.local_account_entity(account)
        entity["source"] = {
            "note": account.summary or "", "fields": [{"name": str(field.get("name") or ""), "value": str(field.get("value") or ""), "verified_at": None} for field in account.profile_fields],
            # RD11: a note of this server is public. The API has no other visibility here.
            "privacy": "public", "sensitive": False, "language": account.languages[0] if account.languages else None, "follow_requests_count": 0,
        }
        return entity

    # --- Relationships ------------------------------------------------------------------------------

    def _relations(self) -> tuple[dict[str, Any], set[str]]:
        if self._following is None:
            # Oldest first, so that the newest follow of an actor is the value. A follow that the sidecar did not resolve yet has its request text as the key (this API asks for a follow with the actor address).
            self._following = {self.canonical_actor(f.actor_iri or f.request): f for f in client_store.list_following(self.client, self.account.id, limit=100_000)[::-1]}
        if self._followers is None:
            self._followers = {self.canonical_actor(str(row[0])) for row in self.conn.execute("SELECT actor_iri FROM federation_followers WHERE account_id=?", (self.account.id,))}
        return self._following, self._followers

    def relationship(self, iri: str) -> dict[str, Any]:
        """The ``Relationship`` of the caller with an actor, from the stored follows, followers, and blocks."""
        from ...store import federation_blocks as blocks_store

        following, followers = self._relations()
        key = self.canonical_actor(iri)
        follow = following.get(key)
        return {
            "id": str(self.actor_number(iri)), "following": follow is not None and follow.state == "accepted", "showing_reblogs": True, "notifying": False, "languages": None, "followed_by": key in followers,
            "blocking": blocks_store.is_actor_blocked(self.client, self.account.id, iri), "blocked_by": False, "muting": False, "muting_notifications": False, "requested": follow is not None and follow.state == "pending", "requested_by": False,
            "domain_blocking": False, "endorsed": False, "note": "",
        }

    # --- Statuses -----------------------------------------------------------------------------------

    def _media_entities(self, item: client_store.TimelineItem) -> list[dict[str, Any]]:
        """The ``MediaAttachment`` list of an item. A file of this server has its public address; a file of another server has the address of the media proxy of the caller (FEDERATION.md Section 21), and no entry when the proxy has no address for it."""
        attachments = [a for a in item.attachments if isinstance(a, dict) and isinstance(a.get("url"), str) and a.get("url")]
        if not attachments:
            return []
        local_prefix = f"{self.origin}/media/federation/"
        remote = [a for a in attachments if not str(a["url"]).startswith(local_prefix)]
        posters = [{"url": a["poster_url"], "media_type": "image/jpeg"} for a in attachments if isinstance(a.get("poster_url"), str) and a["poster_url"] and not str(a["poster_url"]).startswith(local_prefix)]
        roles = self.ctx.config.host_roles
        media_base = (None if roles is None else roles.origin("media")) or self.origin
        if (remote or posters) and self.client.in_transaction:
            self.client.commit()
        proxy = usercontent.remote_media_urls(self.ctx.db_file, account_id=item.account_id, content_html="", attachments=[*remote, *posters], media_base=media_base, secret_service=getattr(self.ctx.settings, "secret_service", None)) if (remote or posters) else (lambda _url: None)
        out: list[dict[str, Any]] = []
        for index, att in enumerate(attachments):
            raw = str(att["url"])
            url = raw if raw.startswith(local_prefix) else proxy(raw)
            if url is None:
                continue
            media_type = str(att.get("media_type") or "")
            kind = att.get("kind") or ("video" if media_type.startswith("video/") else "audio" if media_type.startswith("audio/") else "image")
            raw_poster = att.get("poster_url")
            poster = None if not isinstance(raw_poster, str) or not raw_poster else (raw_poster if raw_poster.startswith(local_prefix) else proxy(raw_poster))
            width, height = att.get("width"), att.get("height")
            size = {"width": width, "height": height, "size": f"{width}x{height}", "aspect": width / height} if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0 else {}
            out.append({
                "id": str(att.get("id") or f"{item.id}-{index}"), "type": kind, "url": url, "preview_url": poster or (url if kind == "image" else None), "remote_url": None if raw.startswith(local_prefix) else raw,
                "meta": {"original": size} if size else {}, "description": att.get("name") or None, "blurhash": att.get("blurhash") or None,
            })
        return out

    def _poll_entity(self, status_id: str, item: client_store.TimelineItem, note_view: dict[str, Any] | None, own_votes: list[int] | None) -> dict[str, Any] | None:
        poll = (note_view or {}).get("poll") or polls_store.normalize_poll_view(item.poll, own_votes=own_votes, now=self.now)
        if poll is None:
            return None
        votes = sum(int(option["votes_count"]) for option in poll["options"])
        return {
            "id": status_id, "expires_at": iso_time(poll["closed_at"]), "expired": bool(poll["closed"]), "multiple": bool(poll["multiple"]), "votes_count": votes, "voters_count": poll["voters_count"],
            "options": [{"title": option["title"], "votes_count": option["votes_count"]} for option in poll["options"]], "emojis": [], "voted": bool(poll["own_votes"]), "own_votes": list(poll["own_votes"]),
        }

    def _content(self, item: client_store.TimelineItem) -> tuple[str, str]:
        """``(content, spoiler_text)`` of an item. The summary of a ``Note`` is its content warning. The summary of an ``Article`` is its abstract (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV4): it is part of the content, after the title."""
        body = usercontent.sanitize_remote_html(item.content_html or "")
        if item.object_type == "Article":
            title = f"<p><strong>{html.escape(item.name, quote=False)}</strong></p>" if item.name else ""
            abstract = usercontent.sanitize_remote_html(item.summary or "")
            if abstract and "<" not in abstract:
                abstract = f"<p>{abstract}</p>"
            link = f'<p><a href="{html.escape(item.url, quote=True)}" rel="nofollow noopener noreferrer" target="_blank">{html.escape(item.url, quote=False)}</a></p>' if item.url and item.url not in body else ""
            return title + abstract + body + link, ""
        if item.name and item.object_type != "Question":
            body = f"<p><strong>{html.escape(item.name, quote=False)}</strong></p>" + body
        return body, item.summary or ""

    def statuses(self, items: list[client_store.TimelineItem], *, plain_ids: set[int] | None = None) -> list[dict[str, Any]]:
        """The ``Status`` list of the items, in their sequence. An item whose ID is in ``plain_ids`` gives the post itself with the inner ID, without the boost around it."""
        if not items:
            return []
        account_id = self.account.id
        extras = item_extras(self.client, account_id, [item.id for item in items], origin=self.origin)
        parents = client_store.items_by_object_iris(self.client, account_id, [item.in_reply_to_iri for item in items if item.in_reply_to_iri])
        poll_iris = [item.object_iri for item in items if item.poll is not None]
        votes = polls_store.own_votes_map(self.client, account_id, poll_iris, self.own_actor) if poll_iris else {}
        self.actor_numbers([iri for item in items for iri in (item.author_iri, item.announced_by_iri) if iri] + [parent.author_iri for parent in parents.values()])
        _VISIBILITY_MAP = {"public": "public", "unlisted": "unlisted", "followers": "private", "direct": "direct"}
        out: list[dict[str, Any]] = []
        for item in items:
            extra = extras.get(item.id, {})
            note_view = extra.get("note")
            parent = parents.get(item.in_reply_to_iri) if item.in_reply_to_iri else None
            boost = item.announced_by_iri is not None and item.id not in (plain_ids or set())
            status_id = str(item.id + BOOST_INNER_OFFSET) if item.announced_by_iri is not None else str(item.id)
            content, spoiler = self._content(item)
            published = item.published_at if item.published_at is not None else item.received_at
            edited = item.updated_at if item.updated_at is not None and item.published_at is not None and item.updated_at > item.published_at + 1.0 else None
            mastodon_visibility = _VISIBILITY_MAP.get(getattr(item, "visibility", "public"), "private")
            post = {
                "id": status_id, "uri": item.object_iri, "url": item.url or item.object_iri, "created_at": iso_time(published) or iso_time(item.received_at), "edited_at": iso_time(edited), "account": self.account_entity(item.author_iri, item.author),
                "content": content, "visibility": mastodon_visibility, "sensitive": bool(item.sensitive), "spoiler_text": spoiler, "media_attachments": self._media_entities(item), "application": None, "mentions": [], "tags": [{"name": tag, "url": note_text.hashtag_href(self.origin, tag)} for tag in getattr(item, "tags", ())], "emojis": [],
                "reblogs_count": int(note_view["announces"]) if note_view else 0, "favourites_count": int(note_view["likes"]) if note_view else 0, "replies_count": 0,
                "in_reply_to_id": None if parent is None else str(parent.id + BOOST_INNER_OFFSET if parent.announced_by_iri is not None else parent.id), "in_reply_to_account_id": None if parent is None else str(self.actor_number(parent.author_iri)),
                "reblog": None, "poll": self._poll_entity(status_id, item, note_view, votes.get(item.object_iri)), "card": None, "language": item.language, "text": None,
                "favourited": bool(extra.get("favourited")), "reblogged": bool(extra.get("boosted")), "muted": False, "bookmarked": bool(item.starred), "pinned": bool(note_view["pinned"]) if note_view else False, "filtered": [],
            }
            if not boost:
                out.append(post)
                continue
            announcer = item.announced_by or {"iri": item.announced_by_iri}
            out.append({
                **post, "id": str(item.id), "uri": item.object_iri, "created_at": iso_time(item.received_at), "edited_at": None, "account": self.account_entity(str(item.announced_by_iri), announcer),
                "content": "", "sensitive": False, "spoiler_text": "", "media_attachments": [], "in_reply_to_id": None, "in_reply_to_account_id": None, "poll": None, "reblog": post,
            })
        return out

    def status(self, item: client_store.TimelineItem, *, plain: bool = False) -> dict[str, Any]:
        return self.statuses([item], plain_ids={item.id} if plain else None)[0]

    def own_boost(self, item: client_store.TimelineItem) -> dict[str, Any]:
        """The boost of the caller for the item: a status of the caller with the post in ``reblog`` and the ID form ``OWN_BOOST_OFFSET``."""
        post = self.status(item, plain=True)
        return {
            **post, "id": str(item.id + OWN_BOOST_OFFSET), "created_at": iso_time(self.now), "edited_at": None, "account": self.local_account_entity(self.account),
            "content": "", "sensitive": False, "spoiler_text": "", "media_attachments": [], "in_reply_to_id": None, "in_reply_to_account_id": None, "poll": None, "reblog": post,
        }
