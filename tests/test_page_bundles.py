"""Page bundles: the linked pages name them (``bible.web.pages``), and the static file handler sends them (``claire.api.static_assets``)."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from bible.web import pages
from claire.api.static_assets import BUNDLE_CACHE_CONTROL, BundleStaticFiles

BUNDLE_NAME = re.compile(r'(?:href|src)="/static/bundle/([^"]+)"')


def _client(static_dir: Path) -> TestClient:
    (static_dir / "app.css").write_text("body{}", encoding="utf-8")
    bundles = {"page.0123456789abcdef0123.js": (b"var a = 1;", "text/javascript; charset=utf-8")}
    return TestClient(Starlette(routes=[Mount("/static", BundleStaticFiles(directory=str(static_dir), bundles=bundles))]))


def test_the_handler_sends_a_bundle_that_a_browser_can_keep_without_a_time_limit(tmp_path: Path) -> None:
    client = _client(tmp_path)
    answer = client.get("/static/bundle/page.0123456789abcdef0123.js")
    assert answer.status_code == 200
    assert answer.content == b"var a = 1;"
    assert answer.headers["content-type"] == "text/javascript; charset=utf-8"
    assert answer.headers["cache-control"] == BUNDLE_CACHE_CONTROL == "public, max-age=31536000, immutable"
    assert client.head("/static/bundle/page.0123456789abcdef0123.js").status_code == 200


def test_the_handler_refuses_an_unknown_bundle_and_sends_a_file_without_a_cache_rule(tmp_path: Path) -> None:
    # A file in a directory with the name of the bundle path is not reachable: that path has only the bundles.
    (tmp_path / "bundle").mkdir()
    (tmp_path / "bundle" / "file.js").write_text("var file = 1;", encoding="utf-8")
    client = _client(tmp_path)
    assert client.get("/static/bundle/page.ffffffffffffffffffff.js").status_code == 404
    assert client.get("/static/bundle/file.js").status_code == 404
    assert client.post("/static/bundle/page.0123456789abcdef0123.js").status_code == 405
    file_answer = client.get("/static/app.css")
    assert file_answer.status_code == 200
    assert file_answer.text == "body{}"
    assert "cache-control" not in file_answer.headers


@pytest.mark.parametrize(
    ("linked", "standalone"),
    [(pages.WORKSPACE_PAGE_HTML, pages.WORKSPACE_HTML), (pages.SYNDICATION_PAGE_HTML, pages.SYNDICATION_HTML), (pages._SHARED_PAGE_HTML, pages._SHARED_HTML)],
    ids=["workspace", "syndication", "share"],
)
def test_a_linked_page_names_bundles_that_exist_and_that_have_the_code_of_the_standalone_page(linked: str, standalone: str) -> None:
    names = BUNDLE_NAME.findall(linked)
    assert {name.rsplit(".", 1)[1] for name in names} == {"css", "js"}
    for name in names:
        content, media_type = pages.BUNDLE_ASSETS[name]
        # The name has the hash of the content: an address never gives other bytes.
        assert name.split(".")[1] == hashlib.sha256(content).hexdigest()[:20]
        assert media_type.startswith("text/css" if name.endswith(".css") else "text/javascript")
        assert content.decode("utf-8") in standalone
    assert len(linked) * 5 < len(standalone)
    inlined = pages.inline_bundles(linked)
    assert "/static/bundle/" not in inlined
    assert len(inlined) >= len(standalone) - 64


@pytest.mark.parametrize("text", ["var kbs = __KBS_JSON__;", "var base = '__SOURCE_BASE_URL__';", "var label = '${t:nav.brand_home}';", "var lang = '${html_lang}';"])
def test_a_bundle_with_a_slot_is_refused(text: str) -> None:
    before = dict(pages.BUNDLE_ASSETS)
    with pytest.raises(ValueError, match="slot"):
        pages._bundle_address("refused", "js", text)
    assert pages.BUNDLE_ASSETS == before
