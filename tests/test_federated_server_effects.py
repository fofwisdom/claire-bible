"""The effects of the moderation rules of servers (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 8.3 and 8.4; unit FS5): the cleanup of a new ``suspend``, the option "reject media files" with the media proxy, and the severity ``limit`` for the opinions of a public page and for the federation of shared knowledge.

One Claire server (B) is a real app with real ``claire.db`` and ``client.db`` files. The data comes from the store functions and from the internal route of the sidecar, as in ``tests/test_federated_server_purge.py``.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from claire.api import usercontent
from claire.collaboration import theme_judgement
from claire.federation import media_proxy, server_purge
from claire.federation import opinions as opinions_mod
from claire.federation.knowledge import grants, remote_kbs
from claire.store import db as dbm
from claire.store import federation as federation_store
from claire.store import federation_client as client_store
from claire.store import federation_media as media_store
from claire.store import federation_opinions as opinions_store
from claire.store import themes as themes_store
from claire.store.media import get_media_store
from tests.knowledge_federation_servers import KfWorld
from tests.test_contributions import no_llm  # noqa: F401 (fixture)
from tests.test_federated_server_purge import HOSTS, LOOK_ALIKE, OTHER, PURGED, SUBDOMAIN, _actor, _client, _fill_claire_db, _fill_client_db, _isolate, _mentions, _offer  # noqa: F401 (fixture)


@pytest.fixture
def b(tmp_path: Path):
    world = KfWorld(tmp_path, "https://b.example")
    yield world
    world.close()


def _rule(world: KfWorld, domain: str, severity: Any, *, reject_media: bool = False) -> None:
    world.db(lambda conn: federation_store.set_moderation_rule(conn, domain, severity=severity, reject_media=reject_media, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=world.now))


def _kb(world: KfWorld) -> tuple[dict[str, Any], str, int]:
    kb = world.client.post("/kb", json={"label": "Cities", "knowledge_type": "real"}, headers=world.headers("ann")).json()["knowledge_base"]
    theme_id = world.db(lambda conn: int(themes_store.create_theme(conn, label="Places", knowledge_type="real")["id"]))
    return kb, f"{world.origin}/ap/kb/{kb['number']}", theme_id


def _client_rows(world: KfWorld, sql: str, args: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    client = _client(world)
    try:
        return [tuple(row) for row in client.execute(sql, args).fetchall()]
    finally:
        client.close()


# --- suspend (Section 8.3 column ``suspend``) ------------------------------------------------------------------


def test_a_new_suspend_deletes_the_account_data_of_the_domain_and_its_subdomains_and_keeps_the_copies(b: KfWorld, no_llm) -> None:  # noqa: F811
    kb, kb_actor, theme_id = _kb(b)
    media = {}
    for host in HOSTS:
        _fill_claire_db(b, kb, theme_id, host)
        media[host] = _fill_client_db(b, host)
        assert b.deliver(_offer(kb_actor, host), signer=f"https://{host}/ap/actors/1846000000000000001", recipient=kb_actor).json()["decision"] == "processed"
    before = {host: _mentions(b, host) for host in HOSTS}
    conn = dbm.connect_existing(b.settings.db_file)
    client = _client(b)
    try:
        # The numbers of the dialog before the rule: the dry run of the cleanup. They are not the numbers of a purge (the exact host only).
        counts = server_purge.suspend_counts(conn, client, PURGED)
        assert counts["following"] == 4 and server_purge.server_counts(conn, client, PURGED)["following"] == 2
    finally:
        conn.close()
        client.close()
    assert {host: _mentions(b, host) for host in HOSTS} == before, "suspend_counts changes no row"
    _rule(b, PURGED, "suspend")
    conn = dbm.connect_existing(b.settings.db_file)
    client = _client(b)
    try:
        assert server_purge.suspend_counts(conn, client, PURGED) == counts
        result = server_purge.suspend_cleanup(conn, client, PURGED, now=b.now)
        client.commit()
        conn.commit()
    finally:
        conn.close()
        client.close()
    # Each host of the rule: the domain and its subdomain. The opinion of another server on an object of the domain stays (only its author counts).
    assert result.deleted == {**dict.fromkeys(server_purge.DELETED_KEYS, 0), "followers": 2, "following": 4, "timeline_items": 4, "opinions": 2, "reactions": 4, "quote_authorizations": 2, "notifications": 4, "media_entries": 4, "knowledge_bases": 2, "listed_documents": 2, "kb_followers": 2}
    # The dry run gives exactly the numbers of the cleanup, and the bytes of the stored media files.
    assert counts == {**result.deleted, "media_bytes": 36}
    assert sorted(result.media_store_keys) == sorted([*media[PURGED].values(), *media[SUBDOMAIN].values()])
    assert server_purge.delete_media_files(b.settings, result.media_store_keys) == 4
    for host in (PURGED, SUBDOMAIN):
        left = _mentions(b, host)
        # No account data of the host stays in ``client.db``. The knowledge federation has no exchange with the domain: the records of its knowledge bases, their lists, and its followers of the knowledge base actors go. The copies of documents stay (decision A6).
        assert {table for table in left if table.startswith("client.")} == {"client.federation_client_outbox", "client.federation_fills", "client.federation_auto_replies", "client.federation_opinions"}, (host, left)
        assert "federation_followers" not in left and "rendition_plus_ones" not in left
        assert {"kb_contributions", "documents", "federation_known_servers"} <= set(left)
        assert not {"kf_kb_followers", "kf_remote_knowledge_bases", "kf_remote_documents", "theme_remote_knowledge_bases"} & set(left)
    for host in (LOOK_ALIKE, OTHER):
        assert _mentions(b, host) == before[host], host
        assert all(asyncio.run(get_media_store(b.settings).head(key)) is not None for key in media[host].values())
    # A second run deletes nothing.
    conn = dbm.connect_existing(b.settings.db_file)
    client = _client(b)
    try:
        assert server_purge.suspend_cleanup(conn, client, PURGED, now=b.now).deleted == dict.fromkeys(server_purge.DELETED_KEYS, 0)
    finally:
        conn.close()
        client.close()


# --- Reject media files (Section 8.4) --------------------------------------------------------------------------


class _Fetcher(media_proxy.MediaFetcher):
    """A fetcher that records each URL and makes no request."""

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def fetch(self, url: str, *, fallback_gateways: Sequence[str] = ()) -> media_proxy.MediaFetchResult:
        self.calls.append(url)
        return media_proxy.MediaFetchResult(state="stored", media_type="image/png", body=b"\x89PNG new")


def test_reject_media_deletes_the_entries_of_the_hosts_and_the_proxy_and_the_render_fetch_nothing_more(b: KfWorld) -> None:
    media = {host: _fill_client_db(b, host) for host in HOSTS}
    _rule(b, PURGED, "none", reject_media=True)
    client = _client(b)
    try:
        result = server_purge.reject_media_cleanup(client, PURGED)
        client.commit()
    finally:
        client.close()
    # Only the files on the hosts of the rule; a file of another host (``cdn.files.test``) stays, also when an item of the domain uses it.
    assert result.deleted == {**dict.fromkeys(server_purge.DELETED_KEYS, 0), "media_entries": 2}
    assert sorted(result.media_store_keys) == sorted([media[PURGED]["own"], media[SUBDOMAIN]["own"]])
    assert server_purge.delete_media_files(b.settings, result.media_store_keys) == 2
    assert server_purge.delete_media_files(b.settings, result.media_store_keys) == 0

    calls: list[str] = []
    proxy = media_proxy.MediaProxy(b.settings, get_media_store(b.settings), fetcher_factory=lambda _reading: _Fetcher(calls))
    rejected = f"https://{SUBDOMAIN}/media/new.png"
    allowed = f"https://{LOOK_ALIKE}/media/new.png"
    client = _client(b)
    try:
        hashes = {url: entry.url_hash for url, entry in media_store.register_urls(client, [rejected, allowed], now=b.now).items()}
        client.commit()
    finally:
        client.close()
    answer = asyncio.run(proxy.serve(hashes[rejected]))
    assert (answer.status, answer.code) == (403, "media_rejected")
    assert media_proxy.proxy_response(answer).body == b"media_rejected"
    assert asyncio.run(proxy.serve(hashes[allowed])).status == 200
    assert calls == [allowed]
    # A server under ``suspend``: the same refusal, also for a file that the cache has.
    _rule(b, LOOK_ALIKE, "suspend")
    assert asyncio.run(proxy.serve(hashes[allowed])).status == 403
    assert calls == [allowed]

    # The render of an item makes no entry and no proxy address for a refused host: the page shows only the link.
    avatar = f"https://{PURGED}/avatars/new.png"
    kept = f"https://{OTHER}/media/new.png"
    media_url = usercontent.remote_media_urls(b.settings.db_file, account_id=2, content_html=f'<p><img src="{avatar}"><img src="{kept}"></p>', attachments=[], media_base="")
    assert media_url(avatar) is None and media_url(kept) is not None
    assert _client_rows(b, "SELECT remote_url FROM federation_media_cache WHERE remote_url IN (?, ?)", (avatar, kept)) == [(kept,)]


# --- limit (Section 8.3 column ``limit``) ----------------------------------------------------------------------


def test_limit_hides_the_opinions_of_the_domain_from_a_reader_that_does_not_follow_the_author(b: KfWorld) -> None:
    own_object = f"{b.origin}/ap/objects/1846000000000000300"
    limited_author = {"iri": _actor(SUBDOMAIN), "name": "Fan", "handle": f"@fan@{SUBDOMAIN}"}
    other_author = {"iri": _actor(OTHER), "name": "Other", "handle": f"@fan@{OTHER}"}
    client = _client(b)
    try:
        opinions_store.store_objects(client, own_object, [
            {"object_iri": f"https://{SUBDOMAIN}/notes/reply", "in_reply_to": own_object, "author": limited_author, "content_html": "<p>Limited</p>", "published_at": 1.0},
            {"object_iri": f"https://{OTHER}/notes/reply", "in_reply_to": own_object, "author": other_author, "content_html": "<p>Other</p>", "published_at": 2.0},
        ], quoting=set(), delivered=set(), now=b.now)
        following, _new = client_store.add_following(client, account_id=2, request=f"@fan@{SUBDOMAIN}", now=b.now)
        client_store.resolve_following(client, following.id, actor_iri=_actor(SUBDOMAIN), actor_type="Person", inbox_iri=f"{_actor(SUBDOMAIN)}/inbox", shared_inbox_iri=None, display_name="Fan", now=b.now)
        client_store.set_following_state(client, following.id, "accepted", now=b.now)
        client.commit()
    finally:
        client.close()
    _rule(b, PURGED, "limit")

    def _view(reader: int | None, *, moderator: bool = False) -> dict[str, Any]:
        conn = dbm.connect_existing(b.settings.db_file)
        client = _client(b)
        try:
            return opinions_mod.opinions_view(conn, client, object_iri=own_object, object_public_id=1846000000000000300, origin=b.origin, actor_ids={2, 3}, now=b.now, reader_account_id=reader, moderator=moderator)
        finally:
            conn.close()
            client.close()

    def _authors(view: dict[str, Any]) -> list[str]:
        return [item["author"]["iri"] for item in view["opinions"]]

    # A reader that is not signed in, and an account that does not follow the author (also the moderator of the object): no opinion of the limited host, and the counts do not count it.
    for view in (_view(None), _view(3), _view(3, moderator=True)):
        assert _authors(view) == [_actor(OTHER)] and view["counts"]["replies"] == 1
    # An account that follows the author sees the opinion.
    followed = _view(2)
    assert _authors(followed) == [_actor(SUBDOMAIN), _actor(OTHER)] and followed["counts"]["replies"] == 2
    # Without the rule each reader sees each opinion.
    b.db(lambda conn: federation_store.remove_moderation_rule(conn, PURGED))
    assert _authors(_view(None)) == [_actor(SUBDOMAIN), _actor(OTHER)]


def test_limit_makes_each_offer_wait_for_a_review_also_with_a_grant(b: KfWorld, no_llm) -> None:  # noqa: F811
    kb, kb_actor, _theme_id = _kb(b)
    _rule(b, PURGED, "limit")
    states = {}
    for host in (SUBDOMAIN, OTHER):
        actor = f"https://{host}/ap/actors/1846000000000000001"
        grant = b.db(lambda conn, a=actor, h=host: grants.give(conn, kb_number=int(kb["number"]), iri=grants.grant_iri(kb_actor), actor_iri=a, domain=h, account_id=2, now=b.now - 5)[0])
        offer = _offer(kb_actor, host, capability=grant["grant_iri"])
        assert b.deliver(offer, signer=actor, recipient=kb_actor).json()["decision"] == "processed"
        states[host] = b.db(lambda conn, h=host: tuple(conn.execute("SELECT c.state, o.grant_valid FROM kb_contributions c JOIN kf_inbound_offers o ON o.contribution_public_id=c.public_id WHERE c.remote_source_iri LIKE ?", (f"https://{h}/%",)).fetchone()))
    # The grant is valid in the two cases; only the server without ``limit`` gets the contribution without a review.
    assert states[SUBDOMAIN] == ("pending", 1)
    assert states[OTHER][1] == 1 and states[OTHER][0] in ("merging", "visible")


def test_limit_gives_the_knowledge_bases_of_the_server_no_computed_theme_and_keeps_a_pin_of_the_admin(b: KfWorld) -> None:
    kb, _kb_actor, theme_id = _kb(b)
    for host in (SUBDOMAIN, OTHER):
        _fill_claire_db(b, kb, theme_id, host)

    def _members(conn: sqlite3.Connection) -> list[str]:
        records = [remote_kbs.get(conn, int(m["remote_kb_id"])) for m in themes_store.remote_members(conn, theme_id=theme_id)]
        return sorted(record.domain for record in records if record is not None)

    assert b.db(_members) == [OTHER, SUBDOMAIN]
    _rule(b, PURGED, "limit")
    assert b.db(theme_judgement.limited_remote_kb_ids) == {b.db(lambda conn: remote_kbs.list_of_domain(conn, SUBDOMAIN)[0].id)}
    b.db(lambda conn: theme_judgement.run_judgement(conn))
    # The judgement gives no computed membership to the records of ``limited_remote_kb_ids``. A pin is a decision of the admin for that knowledge base: the two pins stay.
    assert b.db(_members) == [OTHER, SUBDOMAIN]
