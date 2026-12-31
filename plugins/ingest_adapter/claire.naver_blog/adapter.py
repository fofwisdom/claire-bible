"""Ingest adapter claire.naver_blog: posts of blog.naver.com and m.blog.naver.com.

Naver Blog PC URLs return an outer frameset with only an iframe pointing to PostView.naver, and PC PostView.naver wraps the post body inside a layout table that breaks text extraction and drops images. The adapter normalizes post URLs to m.blog.naver.com/{blog_id}/{log_no}, selects the SmartEditor ONE, 3.0, or 2.0 body container, promotes non-blur image URLs, preserves captions, content tables, and link cards, and sends a clean HTML document to ``extract_html``.

Import only from ``claire.plugin_sdk``. Use the network only through ``ctx.http_client()`` or ``ctx.safe_get()``.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from lxml import html as lh
from lxml.html import builder as E

from claire.plugin_sdk import BaseWebAdapter, PluginContext, WebAdapterResult, extract_html

HOSTS = ("blog.naver.com", "m.blog.naver.com")

_BLOG_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_POST_VIEW_PATHS = frozenset({"postview.naver", "postview.nhn"})
_ZERO_WIDTH = "\u200b"
_BLOCK_TAGS = frozenset({"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "figure", "li"})
_NOISE_CLASSES = (
    "se-popup-dim",
    "se-audio-player-btn",
    "u_likeit_list_module",
    "wrap_post_share",
    "post_footer",
    "se-image-resource-link-icon",
)

_ctx: PluginContext | None = None


def register(ctx: PluginContext) -> None:
    """Called once when the server administrator switches the plugin on."""
    global _ctx
    _ctx = ctx
    ctx.web_adapter(NaverBlogAdapter, name="naver_blog", priority=35, hosts=HOSTS)


def _has_class_xpath(class_name: str) -> str:
    return f"contains(concat(' ', normalize-space(@class), ' '), ' {class_name} ')"


def _clean_text(value: str | None) -> str:
    """Remove zero-width spaces and normalize whitespace."""
    if not value:
        return ""
    return " ".join(value.replace(_ZERO_WIDTH, "").split())


def _is_blur_url(url: str) -> bool:
    return "w80_blur" in url.lower()


def _valid_https_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if cleaned.startswith("https://"):
        return cleaned
    return None


def _parse_naver_blog_url(url: str) -> tuple[str, str] | None:
    """Extract ``(blog_id, log_no)`` from a Naver Blog post URL, or return ``None``."""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host not in HOSTS:
        return None

    segments = [seg for seg in parts.path.split("/") if seg]
    params = {k.lower(): v for k, v in parse_qs(parts.query).items()}

    def _first(key: str) -> str:
        values = params.get(key) or []
        return values[0].strip() if values else ""

    def _valid_pair(blog_id: str, log_no: str) -> tuple[str, str] | None:
        if not blog_id or not log_no:
            return None
        if not log_no.isdigit():
            return None
        if not _BLOG_ID_RE.fullmatch(blog_id):
            return None
        return blog_id, log_no

    # Format: /PostView.naver?blogId=<blog_id>&logNo=<log_no> (or PostView.nhn)
    if len(segments) == 1 and segments[0].lower() in _POST_VIEW_PATHS:
        return _valid_pair(_first("blogid"), _first("logno"))

    # Format: /<blog_id>/<log_no>
    if len(segments) == 2 and segments[1].isdigit():
        return _valid_pair(segments[0], segments[1])

    # Format: /<blog_id>?Redirect=Log&logNo=<log_no>
    if len(segments) == 1 and _first("redirect").lower() == "log":
        blog_id = segments[0]
        if "." in blog_id and blog_id.lower().endswith((".naver", ".nhn")):
            return None
        return _valid_pair(blog_id, _first("logno"))

    return None


def _first_text(tree: Any, xpaths: tuple[str, ...]) -> str:
    for expr in xpaths:
        nodes = tree.xpath(expr)
        for node in nodes:
            raw = node if isinstance(node, str) else node.text_content()
            text = _clean_text(raw)
            if text:
                return text
    return ""


def _extract_body_container(tree: Any) -> Any | None:
    """Select the post body container in priority order and return a deep copy."""
    # 1) SmartEditor ONE
    se_one = tree.xpath(f"//*[{_has_class_xpath('se-main-container')}]")
    if se_one:
        return copy.deepcopy(se_one[0])

    # 2) SmartEditor 3.0
    se_viewer = tree.xpath(f"//*[{_has_class_xpath('se_doc_viewer')}]")
    if se_viewer:
        return copy.deepcopy(se_viewer[0])

    se_wraps = tree.xpath(f"//*[{_has_class_xpath('se_component_wrap')}]")
    if se_wraps:
        # Keep only top-level component wraps to avoid duplicating nested ones.
        wrap_set = set(se_wraps)
        top_wraps = [w for w in se_wraps if not any(anc in wrap_set for anc in w.iterancestors())]
        container = E.DIV()
        for wrap in top_wraps:
            container.append(copy.deepcopy(wrap))
        return container

    # 3) SmartEditor 2.0
    for node_id in ("postViewArea", "viewTypeSelector"):
        nodes = tree.xpath(f"//*[@id='{node_id}']")
        if nodes:
            return copy.deepcopy(nodes[0])

    return None


def _remove_noise(container: Any) -> None:
    """Remove script, style, noscript, button, svg, and known UI noise elements."""
    class_filter = " or ".join(_has_class_xpath(cls) for cls in _NOISE_CLASSES)
    for bad in list(container.xpath(f".//script | .//style | .//noscript | .//button | .//svg | .//*[{class_filter}]")):
        parent = bad.getparent()
        if parent is not None:
            parent.remove(bad)


def _strip_zero_width(container: Any) -> None:
    """Strip zero-width spaces from all text and tail nodes inside ``container``."""
    for el in container.iter():
        if el.text and _ZERO_WIDTH in el.text:
            el.text = el.text.replace(_ZERO_WIDTH, "")
        if el.tail and _ZERO_WIDTH in el.tail:
            el.tail = el.tail.replace(_ZERO_WIDTH, "")


def _linkdata_src(img: Any) -> str | None:
    """Extract a valid non-blur ``https://`` image URL from ``data-linkdata`` JSON."""
    raw_values: list[str] = []
    img_data = img.get("data-linkdata")
    if img_data:
        raw_values.append(img_data)
    for anchor in img.xpath("ancestor::a[@data-linkdata][1]"):
        raw_values.append(anchor.get("data-linkdata") or "")

    for raw in raw_values:
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict):
            url = _valid_https_url(payload.get("src"))
            if url and not _is_blur_url(url):
                return url
    return None


def _promote_images(container: Any) -> None:
    """Promote high-resolution image URLs over ``w80_blur`` placeholders."""
    for img in container.xpath(".//img"):
        original_src = (img.get("src") or "").strip()
        candidates = (
            _linkdata_src(img),
            _valid_https_url(img.get("data-lazy-src")),
            _valid_https_url(img.get("data-src")),
            _valid_https_url(img.get("data-original")),
            _valid_https_url(original_src),
        )
        chosen = next((url for url in candidates if url and not _is_blur_url(url)), None)
        if chosen:
            img.set("src", chosen)
            if chosen != original_src and _is_blur_url(original_src):
                # Replace tiny placeholder dimensions with data-width/data-height when available.
                for attr, data_attr in (("width", "data-width"), ("height", "data-height")):
                    data_val = img.get(data_attr)
                    if data_val:
                        img.set(attr, data_val)
                    else:
                        cur = img.get(attr)
                        if cur and cur.rstrip("px").isdigit() and int(cur.rstrip("px")) < 150:
                            img.attrib.pop(attr, None)
        elif _is_blur_url(original_src):
            img.attrib.pop("src", None)

        for lazy_attr in ("data-lazy-src", "data-src", "data-original"):
            img.attrib.pop(lazy_attr, None)


def _has_inner_candidate(section: Any, captions: list[Any], candidates: set[Any]) -> bool:
    for cap in captions:
        for parent in cap.iterancestors():
            if parent is section:
                break
            if parent in candidates:
                return True
    return False


def _convert_image_captions(container: Any) -> None:
    """Convert SmartEditor image modules paired with ``.se-caption`` into ``<figure>`` elements."""
    caption_xpath = f".//*[{_has_class_xpath('se-caption')}]"
    image_module_xpath = f".//*[{_has_class_xpath('se-module-image')}]"
    section_xpath = f".//*[{_has_class_xpath('se-section-image')} or {_has_class_xpath('se-component-content')}]"

    candidates = list(container.xpath(section_xpath))
    candidate_set = set(candidates)
    for section in candidates:
        captions = section.xpath(caption_xpath)
        if not captions:
            continue
        # Skip outer wrapper if an inner .se-section-image already owns these captions.
        if _has_inner_candidate(section, captions, candidate_set):
            continue

        img_modules = section.xpath(image_module_xpath)
        imgs = [img for mod in img_modules for img in mod.xpath(".//img")] if img_modules else section.xpath(".//img[not(ancestor::table)]")
        if not imgs:
            continue

        caption_text = " ".join(part for cap in captions if (part := _clean_text(cap.text_content())))
        if not caption_text:
            continue

        figure = E.FIGURE()
        for img in imgs:
            new_img = E.IMG()
            for attr in ("src", "alt", "width", "height"):
                val = img.get(attr)
                if val is not None:
                    new_img.set(attr, val)
            figure.append(new_img)
        figure.append(E.FIGCAPTION(caption_text))

        # Replace the section content with the figure to avoid duplicate caption text.
        target = img_modules[0] if len(img_modules) == 1 else section
        parent = target.getparent()
        if parent is not None:
            figure.tail = target.tail
            parent.replace(target, figure)
            if target is not section:
                for cap in captions:
                    cap_parent = cap.getparent()
                    if cap_parent is not None:
                        cap_parent.remove(cap)


def _preserve_oglinks(container: Any) -> None:
    """Normalize ``.se-oglink`` cards into clean anchor elements with title and summary."""
    oglink_xpath = f".//*[{_has_class_xpath('se-module-oglink')} or {_has_class_xpath('se-oglink')}]"
    nodes = list(container.xpath(oglink_xpath))
    node_set = set(nodes)
    # Process only outermost oglink wrappers.
    top_nodes = [n for n in nodes if not any(anc in node_set for anc in n.iterancestors())]

    for node in top_nodes:
        info_links = node.xpath(f".//a[@href and {_has_class_xpath('se-oglink-info')}]")
        all_links = info_links or node.xpath(".//a[@href]")
        href = next((url for a in all_links if (url := _valid_https_url(a.get("href")))), None)
        if not href:
            continue

        title = _first_text(node, (f".//*[{_has_class_xpath('se-oglink-title')}]",))
        summary = _first_text(node, (f".//*[{_has_class_xpath('se-oglink-summary')}]",))
        link_label = title or href
        para = E.P(E.A(link_label, href=href))
        if summary:
            para[-1].tail = f" — {summary}"

        parent = node.getparent()
        if parent is not None:
            para.tail = node.tail
            parent.replace(node, para)


def _preserve_paragraph_breaks(container: Any) -> None:
    """Add explicit blank-line tails after block elements outside tables and figcaptions."""
    for el in container.iter():
        if not isinstance(el.tag, str) or el.tag.lower() not in _BLOCK_TAGS:
            continue
        if el.xpath("ancestor::table | ancestor::figcaption"):
            continue
        if el.tag.lower() == "div" and any(isinstance(child.tag, str) and child.tag.lower() in _BLOCK_TAGS for child in el):
            continue
        if not (el.tail or "").strip():
            el.tail = "\n\n"
        elif "\n\n" not in el.tail:
            el.tail = el.tail + "\n\n"


def _build_document_html(tree: Any, body_container: Any) -> str:
    """Build a clean synthetic HTML document for ``extract_html``."""
    title = _first_text(
        tree,
        (
            "//meta[@property='og:title']/@content",
            f"//*[{_has_class_xpath('se-title-text')}]",
            f"//*[{_has_class_xpath('tit_h3')}]",
        ),
    )
    author = _first_text(
        tree,
        (
            f"//*[{_has_class_xpath('blog_author')}]",
            f"//*[{_has_class_xpath('nick')}]",
        ),
    )
    date = _first_text(
        tree,
        (
            f"//*[{_has_class_xpath('blog_date')}]",
            f"//*[{_has_class_xpath('se_publishDate')}]",
        ),
    )
    category = _first_text(
        tree,
        (
            f"//*[{_has_class_xpath('blog_category')}]",
            f"//*[{_has_class_xpath('blog2_series')}]",
        ),
    )

    head = []
    if title:
        head.append(E.META(property="og:title", content=title))
    og_images = tree.xpath("//meta[@property='og:image']/@content")
    if og_images:
        og_image = _valid_https_url(og_images[0])
        if og_image and not _is_blur_url(og_image):
            head.append(E.META(property="og:image", content=og_image))

    meta_parts = [part for part in (category, f"글 {author}" if author else "", date) if part]
    body = []
    if meta_parts:
        meta_p = E.P(" · ".join(meta_parts))
        meta_p.tail = "\n\n"
        body.append(meta_p)
    body.append(body_container)

    return lh.tostring(E.HTML(E.HEAD(*head), E.BODY(*body)), encoding="unicode")


class NaverBlogAdapter(BaseWebAdapter):
    @classmethod
    def name(cls) -> str:
        return "naver_blog"

    @classmethod
    def try_fetch(cls, url: str, **kwargs: Any) -> WebAdapterResult | None:
        """Return ``None`` to give the URL to the next step of the web chain."""
        parsed = _parse_naver_blog_url(url)
        if parsed is None:
            return None
        blog_id, log_no = parsed

        assert _ctx is not None
        mobile_url = f"https://m.blog.naver.com/{blog_id}/{log_no}"
        response = _ctx.safe_get(mobile_url)
        if response.status_code != 200 or not (response.text or "").strip():
            return None

        try:
            tree = lh.fromstring(response.text)
        except Exception:  # noqa: BLE001
            return None

        container = _extract_body_container(tree)
        if container is None:
            return None

        _remove_noise(container)
        _strip_zero_width(container)
        _preserve_oglinks(container)
        _promote_images(container)
        _convert_image_captions(container)
        _preserve_paragraph_breaks(container)

        canonical_post_url = f"https://blog.naver.com/{blog_id}/{log_no}"
        doc_html = _build_document_html(tree, container)
        title, text, links, anchors, _error, images = extract_html(doc_html, canonical_post_url)
        if not text:
            return None
        return WebAdapterResult(title=title, text=text, links=links, anchors=anchors, images=images)
