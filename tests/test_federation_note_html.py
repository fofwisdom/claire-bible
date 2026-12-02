"""Unit tests for clean-room Note HTML rendering and tag helpers (unit FP4-9)."""

from __future__ import annotations

import pytest

from claire.federation.lead_mentions import split_lead_mentions
from claire.federation.notes import (
    NOTE_HASHTAG_MAX_CHARS,
    NOTE_MAX_MENTIONS,
    NOTE_MAX_TAGS,
    NoteTextError,
    hashtag_href,
    label_to_hashtag,
    normalize_hashtag,
    normalize_language,
    normalize_text,
    render_note,
)

ORIGIN = "https://claire.example.com"


def test_normalize_text_and_paragraphs_with_whitespace_blank_lines() -> None:
    """Paragraphs split on blank lines with spaces or tabs; single newlines become ``<br>``."""
    raw = "  \x00Hello\x1b\tworld\x7f\x85\r\nLine two\r\n \t \r\nSecond paragraph  "
    assert normalize_text(raw) == "Hello\tworld\nLine two\n \t \nSecond paragraph"
    rendered = render_note(raw, origin=ORIGIN)
    assert rendered.html == "<p>Hello\tworld<br>Line two</p><p>Second paragraph</p>"


def test_links_preserve_balanced_brackets_and_reject_invalid_hosts() -> None:
    """URLs strip outer sentence punctuation and unbalanced brackets, and reject hostless or invalid targets."""
    wiki = "https://en.wikipedia.org/wiki/Python_(programming_language)"
    rendered = render_note(f"See ({wiki}). Also [https://example.org/item[1]]!", origin=ORIGIN)
    assert f'(<a href="{wiki}" rel="nofollow noopener noreferrer" target="_blank">{wiki}</a>).' in rendered.html
    assert '[<a href="https://example.org/item[1]" rel="nofollow noopener noreferrer" target="_blank">https://example.org/item[1]</a>]!' in rendered.html
    assert 'class="invisible"' not in rendered.html and 'class="ellipsis"' not in rendered.html

    for bad in ("http://localhost/path", "https://", "https://.", "https://barehost", "https://example.org:99999/a"):
        plain = render_note(f"Check {bad} ok", origin=ORIGIN)
        assert "<a " not in plain.html and bad in plain.html

    angled = render_note("Link <https://example.org/a> end", origin=ORIGIN)
    assert angled.html == '<p>Link &lt;<a href="https://example.org/a" rel="nofollow noopener noreferrer" target="_blank">https://example.org/a</a>&gt; end</p>'


def test_mentions_known_and_unknown_iri_with_lead_row_compatibility() -> None:
    """Known actor IRIs render microformat links; unknown IRIs stay escaped text without links."""
    rendered = render_note(
        "@Alice@A.EXAMPLE @bob@B.EXAMPLE\n\nHello email@example.com foo@bar@baz.com https://x.example/@u@h",
        origin=ORIGIN,
        mention_iris={"@Alice@a.example": "https://a.example/users/alice"},
    )
    assert rendered.mentions == ("@Alice@a.example", "@bob@b.example")
    assert '<span class="h-card"><a href="https://a.example/users/alice" class="u-url mention" rel="nofollow noopener noreferrer">@Alice@a.example</a></span>' in rendered.html
    assert '<span class="h-card">@bob@b.example</span>' in rendered.html
    assert rendered.html.count("<a ") == 2  # Alice mention + https://x.example/@u@h

    lead, rest = split_lead_mentions(rendered.html)
    assert lead == [{"label": "@Alice@a.example", "href": "https://a.example/users/alice"}, {"label": "@bob@b.example", "href": None}]
    assert rest.startswith("<p>Hello ")


def test_unicode_hashtags_fullwidth_deduplication_and_boundaries() -> None:
    """Unicode and fullwidth hashtags emit ``rel=\"tag\"`` links, preserve visible case, and reject non-alphabetic tags."""
    rendered = render_note(
        "#Claire ＃Ｃｌａｉｒｅ #한국어 #日本語 #Café #2026년 #open_source (#Bracket) 「＃괄호」 #123 #___ foo#bar https://x.example/#frag &#123; ##double",
        origin=ORIGIN,
    )
    assert rendered.tags == ("Claire", "한국어", "日本語", "Café", "2026년", "open_source", "Bracket", "괄호")
    assert '<a href="https://claire.example.com/tags/claire" class="mention hashtag" rel="tag nofollow noopener noreferrer">#Claire</a>' in rendered.html
    assert '<a href="https://claire.example.com/tags/claire" class="mention hashtag" rel="tag nofollow noopener noreferrer">#Ｃｌａｉｒｅ</a>' in rendered.html
    assert f'<a href="{hashtag_href(ORIGIN, "한국어")}" class="mention hashtag" rel="tag nofollow noopener noreferrer">#한국어</a>' in rendered.html
    assert "#123" in rendered.html and "/tags/123" not in rendered.html
    assert "#___" in rendered.html and "/tags/___" not in rendered.html
    assert "/tags/bar" not in rendered.html and "/tags/frag" not in rendered.html and "/tags/double" not in rendered.html

    max_tag = "a" * NOTE_HASHTAG_MAX_CHARS
    too_long = "a" * (NOTE_HASHTAG_MAX_CHARS + 1)
    boundary = render_note(f"#{max_tag} #{too_long}", origin=ORIGIN)
    assert boundary.tags == (max_tag,)
    assert too_long not in boundary.tags


def test_hashtag_and_language_helpers() -> None:
    """NFKC normalization, CamelCase label conversion, tag URLs, and BCP 47 checks work as specified."""
    assert normalize_hashtag("Ｃｌａｉｒｅ") == "claire"
    assert normalize_hashtag("ﬁle") == "file"
    assert normalize_hashtag("한국어") == "한국어"
    assert hashtag_href(ORIGIN, "한국어") == "https://claire.example.com/tags/%ED%95%9C%EA%B5%AD%EC%96%B4"

    assert label_to_hashtag("Claire") == "Claire"
    assert label_to_hashtag("AI") == "AI"
    assert label_to_hashtag("Open Source") == "OpenSource"
    assert label_to_hashtag("AI research") == "AIResearch"
    assert label_to_hashtag("open-source_guide") == "OpenSourceGuide"
    assert label_to_hashtag("ＡＩ research") == "AIResearch"
    assert label_to_hashtag("한국어 태그") == "한국어태그"
    assert label_to_hashtag("") is None
    assert label_to_hashtag("12345") is None
    assert label_to_hashtag("---___") is None
    assert label_to_hashtag("long word", max_chars=4) is None

    assert normalize_language(" ko-KR ") == "ko-KR"
    assert normalize_language("bad lang") is None


def test_quote_inline_nh3_sanitization_and_limits() -> None:
    """Quote links, ``nh3`` XSS sanitization, and mention/tag/empty limits work together."""
    quoted = render_note(
        'Hello <script>alert(1)</script> <img src="https://evil.example/x.png" onerror="alert(1)"> #Test',
        origin=ORIGIN,
        quote_url="https://remote.example/users/carol/notes/1",
    )
    assert "<script>" not in quoted.html and "<img" not in quoted.html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in quoted.html and "&lt;img src=" in quoted.html
    assert 'rel="tag nofollow noopener noreferrer"' in quoted.html
    assert '<p class="quote-inline">RE: <a href="https://remote.example/users/carol/notes/1" rel="nofollow noopener noreferrer" target="_blank">https://remote.example/users/carol/notes/1</a></p>' in quoted.html

    unsafe_quote = render_note("Quote", origin=ORIGIN, quote_url="javascript:alert(1)")
    assert "href=" not in unsafe_quote.html

    unsafe_mention = render_note("Hi @alice@a.example", origin=ORIGIN, mention_iris={"@alice@a.example": "javascript:alert(1)"})
    assert "href=" not in unsafe_mention.html

    injected_quote = render_note("Quote", origin=ORIGIN, quote_url='https://x.example/" onclick="alert(1)')
    assert 'href="https://x.example/&quot; onclick=&quot;alert(1)"' in injected_quote.html

    with pytest.raises(NoteTextError, match="empty_content"):
        render_note("  \r\n\t  ", origin=ORIGIN)

    many_mentions = " ".join(f"@u{i}@example.org" for i in range(NOTE_MAX_MENTIONS))
    assert len(render_note(f"{many_mentions} @u0@EXAMPLE.ORG", origin=ORIGIN).mentions) == NOTE_MAX_MENTIONS
    with pytest.raises(NoteTextError, match="too_many_mentions"):
        render_note(f"{many_mentions} @extra@example.org", origin=ORIGIN)

    many_tags = " ".join(f"#tag{i}a" for i in range(NOTE_MAX_TAGS))
    assert len(render_note(f"{many_tags} #TAG0A", origin=ORIGIN).tags) == NOTE_MAX_TAGS
    with pytest.raises(NoteTextError, match="too_many_tags"):
        render_note(f"{many_tags} #extraTag", origin=ORIGIN)
