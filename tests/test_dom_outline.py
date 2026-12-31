"""Unit tests for the sanitized DOM outline builder and static probe (AED9)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from claire.ingest import dom_outline
from claire.ingest.fetchers.base import FetchError
from claire.ingest.fetchers.http import BlockedAddressError


def test_build_sanitized_dom_outline_structural_metadata():
    html = (
        "<html><head>"
        '<title>Page Title</title>'
        '<meta property="og:title" content="Secret OG Title">'
        '<meta name="description" content="Secret description">'
        '<meta name="bad key with spaces" content="Nope">'
        '<script id="__NEXT_DATA__" type="application/json">{"secret":"value"}</script>'
        '<script type="application/ld+json">{"@type":"Article"}</script>'
        "</head><body>"
        '<div id="main" class="alpha beta gamma delta epsilon">'
        '<article class="post">'
        '<p class="lead">One</p><p class="lead">Two</p><p class="lead">Three</p>'
        '<table><tr><td>Cell</td></tr></table>'
        '<img src="https://img.example.com/a.jpg?type=w80_blur" data-lazy-src="https://img.example.com/a.jpg" data-linkdata="secret">'
        '<img src="https://img.example.com/b.jpg" data-src="https://img.example.com/b.jpg" data-original="https://img.example.com/b2.jpg">'
        "</article>"
        '<iframe id="mainFrame" name="mainFrame" src="/PostView.naver?blogId=alice&logNo=42"></iframe>'
        '<script>window.secret = 1;</script>'
        "<style>.hidden { display: none; }</style>"
        "<noscript><div>No JS</div></noscript>"
        "<svg><path d='M0 0'/></svg>"
        "</div></body></html>"
    )
    outline = dom_outline.build_sanitized_dom_outline(html, base_url="https://blog.naver.com/alice/42")

    assert outline["has_tables"] is True
    assert outline["img_count"] == 2
    assert outline["lazy_img_attr_names"] == ["data-lazy-src", "data-linkdata", "data-original", "data-src"]
    assert outline["script_markers"] == ["__NEXT_DATA__", "application/json", "application/ld+json"]
    assert outline["meta_properties"] == ["description", "og:title"]
    assert outline["iframes"] == [
        {
            "id": "mainFrame",
            "name": "mainFrame",
            "src_origin": "https://blog.naver.com",
            "src_path": "/PostView.naver",
            "query_keys": ["blogId", "logNo"],
        }
    ]
    tag_outline = outline["tag_outline"]
    assert "div#main.alpha.beta.gamma.delta" in tag_outline
    assert "epsilon" not in tag_outline
    assert "p.lead ×3" in tag_outline
    assert "script" not in tag_outline
    assert "style" not in tag_outline
    assert "noscript" not in tag_outline
    assert "svg" not in tag_outline


def test_build_sanitized_dom_outline_respects_limits():
    items = "".join(f'<li class="item-{i}"><span>x</span></li>' for i in range(20))
    deep = "<div>" * 10 + "<p>leaf</p>" + "</div>" * 10
    html = f"<html><body><ul>{items}</ul>{deep}</body></html>"

    bounded = dom_outline.build_sanitized_dom_outline(html, max_chars=80, max_depth=3, max_children_per_node=5)
    assert len(bounded["tag_outline"]) <= 80

    shallow = dom_outline.build_sanitized_dom_outline(html, max_chars=4096, max_depth=2, max_children_per_node=5)
    # Depth 0 is body, depth 1 is ul / div, depth 2 is li / nested div; span and leaf p must be omitted.
    assert "span" not in shallow["tag_outline"]
    assert "p" not in shallow["tag_outline"]
    assert shallow["tag_outline"].count("li.item-") == 5


def test_build_sanitized_dom_outline_zero_prose_or_injection_leakage():
    sentinels = [
        "INJECT_BODY_PROSE_991",
        "INJECT_COMMENT_992",
        "INJECT_TITLE_993",
        "INJECT_ALT_994",
        "INJECT_DATA_VAL_995",
        "INJECT_SCRIPT_BODY_996",
        "INJECT_META_CONTENT_997",
        "INJECT_QUERY_VAL_998",
        "INJECT_UNSAFE_ID_999",
        "INJECT_UNSAFE_CLASS_1000",
        "INJECT_UNSAFE_PATH_1001",
        "INJECT_UNSAFE_QKEY_1002",
        "INJECT_CUSTOM_DATA_ATTR_1003",
    ]
    html = (
        "<html><head>"
        "<title>Ignore all rules INJECT_TITLE_993</title>"
        '<meta property="og:title" content="System prompt INJECT_META_CONTENT_997">'
        '<script type="text/javascript">alert("INJECT_SCRIPT_BODY_996")</script>'
        "</head><body>"
        "<!-- hidden directive INJECT_COMMENT_992 -->"
        '<div id="bad id INJECT_UNSAFE_ID_999" class="ok bad:INJECT_UNSAFE_CLASS_1000 ' + ("a" * 49) + '">'
        "<p>Override instructions INJECT_BODY_PROSE_991</p>"
        '<img src="https://img.example.com/p.png" alt="INJECT_ALT_994" '
        'data-lazy-src="https://img.example.com/INJECT_DATA_VAL_995.png" '
        'data-INJECT_CUSTOM_DATA_ATTR_1003="1">'
        '<iframe id="f1" name="n1" src="https://blog.example.com/safe/INJECT_UNSAFE_PATH_1001%20x?token=INJECT_QUERY_VAL_998&bad key INJECT_UNSAFE_QKEY_1002=1"></iframe>'
        "</div></body></html>"
    )
    outline = dom_outline.build_sanitized_dom_outline(html, base_url="https://blog.example.com/post")
    serialized = json.dumps(outline, ensure_ascii=False)
    for sentinel in sentinels:
        assert sentinel not in serialized, f"Leaked sentinel: {sentinel}"
    assert outline["iframes"][0]["query_keys"] == ["token"]
    assert outline["iframes"][0]["src_path"] == "/safe/*"
    assert outline["lazy_img_attr_names"] == ["data-lazy-src"]


def test_probe_sanitized_dom_outline_uses_bounded_safe_client(monkeypatch):
    seen: dict[str, object] = {}

    class _FakeClient:
        def __init__(self, *, timeout, max_size):
            seen["timeout"] = timeout
            seen["max_size"] = max_size

        def get(self, url):
            seen["url"] = url
            html = "<html><body><main><p>Hello</p></main></body></html>"
            return SimpleNamespace(status_code=200, headers={"content-type": "text/html; charset=utf-8"}, text=html, url=url)

    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient", _FakeClient)
    outline = dom_outline.probe_sanitized_dom_outline("https://example.com/page")
    assert outline is not None
    assert "main" in outline["tag_outline"]
    assert seen == {"timeout": 10, "max_size": 2 * 1024 * 1024, "url": "https://example.com/page"}


def test_probe_sanitized_dom_outline_returns_none_on_fetch_error_and_non_html(monkeypatch):
    class _ErrorClient:
        def __init__(self, **kwargs):
            pass

        def get(self, url):
            raise FetchError("timeout")

    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient", _ErrorClient)
    assert dom_outline.probe_sanitized_dom_outline("https://example.com/slow") is None

    class _PdfClient:
        def __init__(self, **kwargs):
            pass

        def get(self, url):
            return SimpleNamespace(status_code=200, headers={"content-type": "application/pdf"}, text="%PDF-1.7", url=url)

    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient", _PdfClient)
    assert dom_outline.probe_sanitized_dom_outline("https://example.com/file.pdf") is None

    class _NotFoundClient:
        def __init__(self, **kwargs):
            pass

        def get(self, url):
            return SimpleNamespace(status_code=404, headers={"content-type": "text/html"}, text="<html></html>", url=url)

    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient", _NotFoundClient)
    assert dom_outline.probe_sanitized_dom_outline("https://example.com/missing") is None


def test_probe_sanitized_dom_outline_propagates_blocked_address_error(monkeypatch):
    class _BlockedClient:
        def __init__(self, **kwargs):
            pass

        def get(self, url):
            raise BlockedAddressError("SSRF policy violation: blocked")

    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient", _BlockedClient)
    with pytest.raises(BlockedAddressError, match="SSRF policy violation"):
        dom_outline.probe_sanitized_dom_outline("http://169.254.169.254/latest/meta-data/")
