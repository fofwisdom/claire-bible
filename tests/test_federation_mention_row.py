"""The mention row of a note (owner request 2026-12-02).

Interfaces under test: the HTML of ``federation.notes.render_note`` into ``federation.lead_mentions.split_lead_mentions``; the list fields and the frame page of ``api.usercontent``; the opinions view; and the route ``GET /api/federation/mention-suggestions`` (follows, followers, timeline authors, and accounts of this server in ``client.db`` and ``claire.db``).
"""

from __future__ import annotations

from claire.api import usercontent
from claire.federation import opinions
from claire.federation.lead_mentions import lead_mentions_html, split_lead_mentions
from claire.federation.notes import render_note
from claire.store import federation as federation_store
from tests.test_e2e_federation_outbound import ALPHA_ACTOR, NOTES, TIMELINE, env  # noqa: F401  (env is a fixture)
from tests.test_e2e_federation_timeline import CAROL, ERIN
from tests.test_federation_console import PUBLIC_URL, _db

SUGGESTIONS = "/api/federation/mention-suggestions"
MASTODON_REPLY = '<p><span class="h-card" translate="no"><a href="https://m.example/@ann" class="u-url mention">@<span>ann</span></a></span> <span class="h-card"><a href="https://n.example/users/bo" class="u-url mention">@<span>bo</span>@n.example</a></span></p><p>Thank you</p>'


def test_render_note_output_with_a_mention_line_splits_into_the_row_and_the_text() -> None:
    rendered = render_note("@alice@a.example @bob@b.example\n\nHello #Claire", origin="https://c.example", mention_iris={"@alice@a.example": "https://a.example/u/alice"})
    mentions, rest = split_lead_mentions(rendered.html)
    assert mentions == [{"label": "@alice@a.example", "href": "https://a.example/u/alice"}, {"label": "@bob@b.example", "href": None}]
    assert rest.startswith("<p>Hello") and "@alice" not in rest
    assert rendered.mentions == ("@alice@a.example", "@bob@b.example")


def test_the_mastodon_form_of_a_mention_paragraph_is_a_row() -> None:
    mentions, rest = split_lead_mentions(MASTODON_REPLY)
    assert mentions == [{"label": "@ann", "href": "https://m.example/@ann"}, {"label": "@bo@n.example", "href": "https://n.example/users/bo"}]
    assert rest == "<p>Thank you</p>"


def test_leading_mentions_before_text_in_one_paragraph_are_a_row() -> None:
    # Owner decision 2026-12-02: the usual reply form of Mastodon. The text of the paragraph starts after the leading mentions; a mention in the middle stays in the text.
    ann = '<span class="h-card" translate="no"><a href="https://m.example/@ann" class="u-url mention">@<span>ann</span></a></span>'
    cy = '<span class="h-card"><a href="https://o.example/@cy" class="u-url mention">@<span>cy</span></a></span>'
    mentions, rest = split_lead_mentions(f'<p>{ann} @bo@n.example <br>thank you, {cy}!</p><p>more</p>')
    assert mentions == [{"label": "@ann", "href": "https://m.example/@ann"}, {"label": "@bo@n.example", "href": None}]
    assert rest == f"<p>thank you, {cy}!</p><p>more</p>"
    assert split_lead_mentions(f'<p class="x">{ann} {ann} hi</p>') == ([{"label": "@ann", "href": "https://m.example/@ann"}], '<p class="x">hi</p>')
    # The same for the HTML of render_note when the handle and the text are on one line.
    rendered = render_note("@carol@remote.example thank you @dan@other.example", origin="https://c.example", mention_iris={"@carol@remote.example": CAROL})
    mentions, rest = split_lead_mentions(rendered.html)
    assert mentions == [{"label": "@carol@remote.example", "href": CAROL}]
    assert rest.startswith("<p>thank you") and "@dan@other.example" in rest
    assert usercontent.remote_item_list_fields("<p>@ann@m.example hi</p>") == {"text": "hi", "lead_mentions": [{"label": "@ann@m.example", "href": None}]}


def test_a_first_paragraph_without_leading_mentions_or_without_text_after_them_stays() -> None:
    middle = '<p>thank you <a href="https://m.example/@ann" class="u-url mention">@ann</a></p><p>more</p>'
    hashtag_first = '<p><a href="https://m.example/tags/x" class="mention hashtag">#x</a> <a href="https://m.example/@ann" class="u-url mention">@ann</a> hi</p>'
    only_row = '<p><a href="https://m.example/@ann" class="u-url mention">@ann</a></p>'
    hashtag = '<p><a href="https://m.example/tags/x" class="mention hashtag">#x</a></p><p>text</p>'
    script_link = '<p><a href="javascript:alert(1)">@ann</a></p><p>text</p>'
    emphasis = '<p><strong>@ann@m.example</strong></p><p>text</p>'
    glued = ['<p>@ann@m.example\'s post</p>', "<p>@ann@m.example, hi</p>", '<p><a href="https://m.example/@ann" class="u-url mention">@ann</a>: hi</p>', "<p>@ann hi</p>"]
    for source in (middle, hashtag_first, only_row, hashtag, script_link, emphasis, *glued, "", "<div><p>@ann@m.example</p></div><p>x</p>"):
        assert split_lead_mentions(source) == ([], source)


def test_list_fields_and_frame_page_show_the_row_apart() -> None:
    fields = usercontent.remote_item_list_fields(MASTODON_REPLY)
    assert fields == {"text": "Thank you", "lead_mentions": [{"label": "@ann", "href": "https://m.example/@ann"}, {"label": "@bo@n.example", "href": "https://n.example/users/bo"}]}
    assert usercontent.remote_item_list_fields("<p>@ann hi</p>") == {"text": "@ann hi", "lead_mentions": []}
    page = bytes(usercontent.remote_item_response(content_html=MASTODON_REPLY, attachments=[], language="en", frame_ancestors="'self'").body).decode()
    assert '<p class="cb-mention-row"' in page and 'class="cb-mention" href="https://m.example/@ann"' in page
    assert page.count("@<span>ann</span>") == 0 and "Thank you" in page
    # The row escapes each value.
    assert lead_mentions_html([{"label": "@a<b>", "href": 'https://x.example/"q'}], label="Mentions") == '<p class="cb-mention-row" title="Mentions"><a class="cb-mention" href="https://x.example/&quot;q">@a&lt;b&gt;</a></p>'


def test_opinion_body_has_the_row_and_the_text_after_it() -> None:
    body = opinions._body(MASTODON_REPLY)
    assert body["lead_mentions"][0] == {"label": "@ann", "href": "https://m.example/@ann"}
    assert body["text"] == [[{"text": "Thank you"}]]
    assert opinions._body("<p>plain</p>") == {"text": [[{"text": "plain"}]], "lead_mentions": []}


def _suggestions(env, query: str = "", **params: str) -> list[dict]:
    response = env.client.request("GET", SUGGESTIONS, session=env.alpha_session, params={"q": query, **params})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()["suggestions"]


def test_mention_suggestions_route(env):
    # Follows first, then the followers, then the authors of the timeline, then the accounts of this server with a public profile. The own account is not in the list.
    # The authority of this test server has a port: "@name@127.0.0.1:8765" is not a handle (notes.normalize_handle), thus no account of this server is a choice here.
    found = _suggestions(env)
    assert [(entry["handle"], entry["iri"], entry["source"]) for entry in found] == [("@carol@remote.example", CAROL, "following"), ("@erin@forum.example", ERIN, "timeline")]
    assert found[0]["name"] and all(entry["iri"] != ALPHA_ACTOR for entry in found)
    # The query matches the start of the handle or of a word of the name, without case.
    assert [entry["handle"] for entry in _suggestions(env, "@CAR")] == ["@carol@remote.example"]
    assert [entry["handle"] for entry in _suggestions(env, "erin")] == ["@erin@forum.example"]
    assert _suggestions(env, "nobody") == []
    assert len(_suggestions(env, "", limit="1")) == 1

    # A follower with a handle from the timeline is a choice with the source "follower"; a follower without a known handle is not a choice.
    def _followers(conn) -> None:
        conn.execute("INSERT INTO federation_followers (public_id, account_id, actor_iri, inbox_iri, created_at, updated_at) VALUES (9001, ?, ?, ?, 1, 1)", (env.alpha, ERIN, f"{ERIN}/inbox"))
        conn.execute("INSERT INTO federation_followers (public_id, account_id, actor_iri, inbox_iri, created_at, updated_at) VALUES (9002, ?, 'https://unknown.example/users/u', 'https://unknown.example/inbox', 1, 1)", (env.alpha,))
        conn.commit()

    _db(env.settings, _followers)
    found = _suggestions(env)
    assert [(entry["handle"], entry["source"]) for entry in found] == [("@carol@remote.example", "following"), ("@erin@forum.example", "follower")]

    # A blocked domain is not a choice.
    def _block(conn) -> None:
        federation_store.set_moderation_rule(conn, "forum.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=1.0)
        conn.commit()

    _db(env.settings, _block)
    assert "@erin@forum.example" not in [entry["handle"] for entry in _suggestions(env)]

    # Owner scope only; a bad limit or a long query is refused.
    assert env.client.request("GET", SUGGESTIONS).status_code == 404
    assert env.client.request("GET", SUGGESTIONS, session=env.alpha_session, params={"limit": "0"}).status_code == 400
    assert env.client.request("GET", SUGGESTIONS, session=env.alpha_session, params={"q": "x" * 300}).status_code == 400


def test_a_note_with_a_mention_line_renders_the_row_in_its_frame(env):
    response = env.client.request("POST", NOTES, session=env.alpha_session, json={"content": "@carol@remote.example\n\nHello from Claire"})
    assert response.status_code == 201, response.text
    assert response.json()["note"]["mentions"] == ["@carol@remote.example"]
    item_id = response.json()["item_id"]
    detail = env.client.request("GET", f"{TIMELINE}/{item_id}", session=env.alpha_session).json()["item"]
    page = env.client.request("GET", detail["render_url"], session=env.alpha_session)
    assert page.status_code == 200, page.text
    assert '<p class="cb-mention-row"' in page.text and f'href="{CAROL}"' in page.text and "Hello from Claire" in page.text


def test_a_warned_item_has_its_lead_mentions_and_no_text(env):
    # Owner decision 2026-12-02: the row shows above a closed content warning, so the item view gives lead_mentions also for a warned item.
    response = env.client.request("POST", NOTES, session=env.alpha_session, json={"content": "@carol@remote.example\n\nHidden text", "summary": "Spoiler"})
    assert response.status_code == 201, response.text
    item_id = response.json()["item_id"]
    items = env.client.request("GET", TIMELINE, session=env.alpha_session).json()["items"]
    [item] = [entry for entry in items if entry["id"] == item_id]
    assert (item["text"], item["summary"], item["lead_mentions"]) == ("", "Spoiler", [{"label": "@carol@remote.example", "href": CAROL}])
    detail = env.client.request("GET", f"{TIMELINE}/{item_id}", session=env.alpha_session).json()["item"]
    assert (detail["text"], detail["lead_mentions"]) == ("", [{"label": "@carol@remote.example", "href": CAROL}])
