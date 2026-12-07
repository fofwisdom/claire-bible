"""Ingest adapter claire.arte: articles and reviews of arte.co.kr.

arte.co.kr is a Next.js site that sends an article only in its page data (`__NEXT_DATA__`) and draws it in the browser. The server HTML has the site frame (texts of dialogs for reports, the rating policy, and sharing) but not the article. The adapter makes the text from the page data only, so the frame does not go into the document, and it keeps the data that the article HTML does not have: the series line, the writer, the date, the reviewed work, the image captions, and the keywords.

Import only from ``claire.plugin_sdk``. Use the network only through ``ctx.http_client()`` or ``ctx.safe_get()``.
"""

from __future__ import annotations

import html
import json
from typing import Any

from lxml import html as lh
from lxml.html import builder as E

from claire.plugin_sdk import BaseWebAdapter, PluginContext, WebAdapterResult, extract_html

HOSTS = ("arte.co.kr", "*.arte.co.kr")

# The key of the item in `props.pageProps.data.data` for each page kind: `/…/review/…`, `/…/theme/…`, `/…/news/…`.
_ITEM_KEYS = ("review", "article", "news")
# The key of the article HTML in the item: reviews use `contents`, the other kinds `content`.
_BODY_KEYS = ("contents", "content")

_ctx: PluginContext | None = None


def register(ctx: PluginContext) -> None:
    """Called once when the server administrator switches the plugin on."""
    global _ctx
    _ctx = ctx
    ctx.web_adapter(ArteAdapter, name="arte", priority=36, hosts=HOSTS)


def _page_item(page_html: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The item (article or review) of the page and the object that holds it, or None when the page is not an article page."""
    try:
        scripts = lh.fromstring(page_html).xpath("//script[@id='__NEXT_DATA__']/text()")
        data = json.loads(scripts[0])["props"]["pageProps"]["data"]["data"]
    except (IndexError, KeyError, TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for key in _ITEM_KEYS:
        item = data.get(key)
        if isinstance(item, dict) and isinstance(item.get("title"), str) and any(isinstance(item.get(body), str) for body in _BODY_KEYS):
            return item, data
    return None


def _text(value: Any) -> str:
    """A field as plain text: the site keeps HTML character references in some text fields."""
    return " ".join(html.unescape(value).split()) if isinstance(value, str) else ""


def _body_element(item: dict[str, Any], data: dict[str, Any]):
    """The article HTML as an element, each image with its caption from `caption_list`."""
    body = next(item[key] for key in _BODY_KEYS if isinstance(item.get(key), str))
    element = lh.fragment_fromstring(body, create_parent="div")
    captions = {entry.get("image_url"): _text(entry.get("caption_content")) for entry in data.get("caption_list") or [] if isinstance(entry, dict)}
    for image in element.xpath(".//img"):
        caption = captions.get(image.get("src"))
        if not caption:
            continue
        figure = E.FIGURE()
        figure.tail, image.tail = image.tail, None
        image.getparent().replace(image, figure)
        figure.append(image)
        figure.append(E.FIGCAPTION(caption))
    return element


def _document_html(item: dict[str, Any], data: dict[str, Any]) -> str:
    """A plain HTML document of the item for `extract_html`: the head lines, the article, the keywords."""
    head = [E.META(property="og:title", content=_text(item["title"]))]
    thumbnail = item.get("thumbnail")
    if isinstance(thumbnail, str) and thumbnail.startswith("https://"):
        head.append(E.META(property="og:image", content=thumbnail))

    lines: list[str] = []
    series = _text(item.get("sub_title"))
    if series:
        lines.append(series)
    writer = _text(item.get("user_name"))
    kind = _text(item.get("review_type_name"))
    date = _text(item.get("article_date")) or _text(item.get("reg_date"))
    by = " · ".join(part for part in (f"{kind} 리뷰" if kind else "", f"글 {writer}" if writer else "", date) if part)
    if by:
        lines.append(by)
    work = _text(item.get("perf_title"))
    if work:
        genre = _text(item.get("genre"))
        lines.append(f"대상 작품: {work}" + (f" ({genre})" if genre else ""))

    body = [E.P(line) for line in lines]
    body.append(_body_element(item, data))
    keywords = [_text(entry.get("keyword")) for entry in data.get("keywords") or [] if isinstance(entry, dict)]
    keywords = [keyword for keyword in keywords if keyword]
    if keywords:
        body.append(E.P("키워드: " + ", ".join(keywords)))
    return lh.tostring(E.HTML(E.HEAD(*head), E.BODY(*body)), encoding="unicode")


class ArteAdapter(BaseWebAdapter):
    @classmethod
    def name(cls) -> str:
        return "arte"

    @classmethod
    def try_fetch(cls, url: str, **kwargs: Any) -> WebAdapterResult | None:
        """Return ``None`` to give the URL to the next step of the web chain."""
        assert _ctx is not None
        response = _ctx.safe_get(url)
        if response.status_code != 200:
            return None
        found = _page_item(response.text)
        if found is None:
            return None
        title, text, links, anchors, _error, images = extract_html(_document_html(*found), str(response.url))
        if not text:
            return None
        return WebAdapterResult(title=title, text=text, links=links, anchors=anchors, images=images)
