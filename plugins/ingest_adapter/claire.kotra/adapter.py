"""Ingest adapter claire.kotra: reports and articles from dream.kotra.or.kr.

The detail pages of dream.kotra.or.kr show only site navigation text, metadata, a table of contents, and a short summary. Attached PDF files are not linked with direct ``<a href="...pdf">`` URLs; JavaScript reads ``data-atfilesn`` attributes and downloads each file from ``/ajaxa/fileCpnt/fileDown.do`` (or opens ``/cms/frCom/actionPdfViewerPop.do``). This adapter gets the true title, publication date, and attached PDF text without site frame text.

Import only from ``claire.plugin_sdk``. Use the network only through ``ctx.http_client()`` or ``ctx.safe_get()``.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlsplit

from lxml import html as lh
from lxml.html import builder as E

from claire.plugin_sdk import (
    BROWSER_USER_AGENT,
    BaseFetcher,
    Document,
    FetchError,
    HTTPError,
    PluginContext,
    Settings,
    canonicalize_url,
    content_hash,
    emit_progress,
    extract_html,
    extract_pdf_bytes,
    fetch_settings,
    reroute,
    slice_document_text,
    slice_pdf_text,
    url_host,
)

HOSTS = ("dream.kotra.or.kr",)

_IND_REPORT_SUFFIX = "/actionindreportdetail.do"
_BOARD_SUFFIXES = (
    "/actionkotraboarddetail.do",
    "/actionkotraboarddowndetail.do",
)
_SHORT_URL_RE = re.compile(r"/actionkotrashorturl/[^/]+$", re.IGNORECASE)
_META_REFRESH_RE = re.compile(
    r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\'][^"\']*url=([^"\'>\s;]+)',
    re.IGNORECASE,
)
_JS_LOC_RE = re.compile(
    r"(?:window\.)?location(?:\.href\s*=|\.replace\s*\()\s*['\"]([^'\"]+)['\"]",
    re.IGNORECASE,
)
_MAX_SHORT_REDIRECTS = 5
_MAX_PDF_ATTACHMENTS = 20
_BOARD_BODY_MIN_CHARS = 300
_GENERIC_TITLE_PREFIX = "전체 - KOTRA"
_DATE_RE = re.compile(r"\b(\d{4})[-.](\d{2})[-.](\d{2})\b")

_ctx: PluginContext | None = None


@dataclass(frozen=True)
class KotraAttachment:
    """One PDF attachment declared in a KOTRA detail page."""

    atfilesn: str
    filename: str
    download_url: str
    viewer_url: str


def register(ctx: PluginContext) -> None:
    """Register the KOTRA fetcher when the plugin is enabled."""
    global _ctx
    _ctx = ctx
    ctx.fetcher(KotraFetcher, name="kotra", priority=100, hosts=HOSTS)


def _kotra_page_kind(url: str) -> str | None:
    """Return ``ind_report``, ``board``, ``short_url``, or ``None`` for ``url`` without network access."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    if url_host(url) != HOSTS[0]:
        return None
    path = parts.path.lower()
    if _SHORT_URL_RE.search(path):
        return "short_url"
    if path.endswith(_IND_REPORT_SUFFIX):
        return "ind_report"
    if path.endswith(_BOARD_SUFFIXES):
        return "board"
    return None


def _extract_html_redirect(body: str) -> str | None:
    """Extract a redirect destination from meta refresh or simple JavaScript redirects."""
    if not body:
        return None
    for pattern in (_META_REFRESH_RE, _JS_LOC_RE):
        match = pattern.search(body)
        if match:
            candidate = html.unescape(match.group(1)).strip()
            if candidate:
                return candidate
    return None


def _resolve_short_url(url: str) -> str:
    """Follow HTTP/HTML redirects on a KOTRA short URL without leaving ``dream.kotra.or.kr``."""
    assert _ctx is not None, "register(ctx) of claire.kotra was not called"
    current = url
    with _ctx.http_client(
        follow_redirects=False,
        timeout=30.0,
        headers={"User-Agent": BROWSER_USER_AGENT},
    ) as client:
        for _ in range(_MAX_SHORT_REDIRECTS):
            try:
                resp = client.get(current)
            except HTTPError as exc:
                raise FetchError(f"KOTRA short URL request failed: {exc}") from exc

            if resp.status_code in (301, 302, 303, 307, 308):
                location = (resp.headers.get("location") or "").strip()
                if not location:
                    raise FetchError(f"KOTRA short URL redirect missing Location header: {url}")
                target = urljoin(str(resp.url), location)
                if target == current:
                    raise FetchError(f"KOTRA short URL redirect loop: {url}")
                if _kotra_page_kind(target) == "short_url":
                    current = target
                    continue
                return target

            if resp.status_code >= 400:
                raise FetchError(f"KOTRA short URL request failed (HTTP {resp.status_code}): {url}")

            if resp.status_code == 200:
                hint = _extract_html_redirect(resp.text or "")
                if hint:
                    target = urljoin(str(resp.url), hint)
                    if target == current:
                        raise FetchError(f"KOTRA short URL redirect loop: {url}")
                    if _kotra_page_kind(target) == "short_url":
                        current = target
                        continue
                    return target

            raise FetchError(f"KOTRA short URL did not redirect to a target URL: {url}")

    raise FetchError(f"KOTRA short URL exceeded maximum redirects ({_MAX_SHORT_REDIRECTS}): {url}")


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(html.unescape(value).split())


def _extract_title(tree: Any) -> str | None:
    """Extract the true title of a report or board detail page."""
    meta_titles = tree.xpath("//meta[@property='title']/@content")
    for raw in meta_titles:
        cleaned = _clean_text(raw)
        if cleaned:
            return cleaned[:200]

    for xpath in (
        "//div[contains(@class, 'lineList_v')]//div[contains(@class, 'txtL')]//strong",
        "//div[contains(@class, 'board_area')]//div[contains(@class, 'txtL')]//strong",
        "//div[contains(@class, 'lineList_v')]//dt//strong",
    ):
        nodes = tree.xpath(xpath)
        for node in nodes:
            cleaned = _clean_text(node.text_content())
            if cleaned:
                return cleaned[:200]

    hidden_titles = tree.xpath("//form[@id='colctForm']//input[@name='pRptNm']/@value")
    for raw in hidden_titles:
        cleaned = _clean_text(raw)
        if cleaned:
            return cleaned[:200]

    og_titles = tree.xpath("//meta[@property='og:title']/@content")
    for raw in og_titles:
        cleaned = _clean_text(raw)
        if cleaned and not cleaned.startswith(_GENERIC_TITLE_PREFIX):
            return cleaned[:200]

    return None


def _extract_published_at(tree: Any) -> str | None:
    """Extract a ``YYYY-MM-DD`` publication date from report or board metadata."""
    for li in tree.xpath("//div[contains(@class, 'reportInfo')]//li"):
        labels = li.xpath(".//b[contains(@class, 'tit')]")
        if not labels:
            continue
        label = _clean_text(labels[0].text_content())
        if label in ("발간일", "게재일"):
            match = _DATE_RE.search(_clean_text(li.text_content()))
            if match:
                return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"

    for node in tree.xpath(
        "//div[contains(@class, 'board_area')]//dt//*[contains(@class, 'date') or contains(@class, 'info')] | "
        "//div[contains(@class, 'board_area')]//li[contains(@class, 'date')]"
    ):
        match = _DATE_RE.search(_clean_text(node.text_content()))
        if match:
            return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"

    return None


def _extract_record_id(tree: Any, page_kind: str, effective_url: str) -> str:
    """Read ``pRptNo`` (report) or ``pNttSn`` (board) from the form or query string."""
    field_name = "pRptNo" if page_kind == "ind_report" else "pNttSn"
    values = tree.xpath(f"//form[@id='sendForm']//input[@name='{field_name}']/@value")
    for raw in values:
        cleaned = (raw or "").strip()
        if cleaned:
            return cleaned
    qs = parse_qs(urlsplit(effective_url).query)
    for key, vals in qs.items():
        if key == field_name and vals and vals[0].strip():
            return vals[0].strip()
    return ""


def _is_pdf_anchor(anchor: Any) -> bool:
    """Return True when an attachment anchor refers to a PDF file."""
    file_ext = (anchor.get("data-fileext") or "").strip().lower()
    if file_ext == "pdf":
        return True
    filename = (anchor.get("data-filename") or "").strip().lower()
    if filename.endswith(".pdf"):
        return True
    title = (anchor.get("title") or "").strip().lower()
    if title.endswith(".pdf"):
        return True
    text = _clean_text(anchor.text_content()).lower()
    if text.endswith(".pdf"):
        return True
    classes = (anchor.get("class") or "").split()
    return "file_pdf" in classes


def _anchor_priority(anchor: Any) -> int:
    """Prefer download links (``fn_fileDown`` / ``data-filename``) over preview buttons."""
    score = 0
    if (anchor.get("data-filename") or "").strip():
        score += 2
    if "fn_fileDown" in (anchor.get("onclick") or ""):
        score += 1
    return score


def _build_attachment_urls(
    page_kind: str,
    record_id: str,
    atfilesn: str,
    base_url: str,
) -> tuple[str, str]:
    enc_sn = quote(atfilesn, safe="")
    enc_id = quote(record_id, safe="")
    if page_kind == "ind_report":
        id_param = f"&pRptNo={enc_id}" if enc_id else ""
        download_path = f"/ajaxa/fileCpnt/fileDown.do?gbn=e02&pAtFileSn={enc_sn}{id_param}&pFrontYn=Y"
        viewer_path = f"/cms/frCom/actionPdfViewerPop.do?pGbn=e02&pAtFileSn={enc_sn}"
    else:
        id_param = f"&nttSn={enc_id}" if enc_id else ""
        download_path = f"/ajaxa/fileCpnt/fileDown.do?gbn=n01{id_param}&atFileSn={enc_sn}&pFrontYn=Y"
        viewer_path = f"/cms/frCom/actionPdfViewerPop.do?pGbn=n01{id_param}&atFileSn={enc_sn}"
    return urljoin(base_url, download_path), urljoin(base_url, viewer_path)


def _discover_pdf_attachments(
    tree: Any,
    page_kind: str,
    record_id: str,
    base_url: str,
) -> list[KotraAttachment]:
    """Find deduplicated PDF attachments in the main detail area (not related reports)."""
    if page_kind == "ind_report":
        anchors = tree.xpath(
            "//div[contains(@class, 'lineList_v')]//a[@data-atfilesn and not(ancestor::*[contains(@class, 'moreVideoArea')])]"
        )
    else:
        anchors = tree.xpath("//div[contains(@class, 'fileArea')]//a[@data-atfilesn]")

    if not anchors:
        anchors = tree.xpath(
            "//div[contains(@class, 'board_area')]//a[@data-atfilesn and not(ancestor::*[contains(@class, 'moreVideoArea')])]"
        )

    by_sn: dict[str, tuple[int, Any]] = {}
    order: list[str] = []
    for anchor in anchors:
        if not _is_pdf_anchor(anchor):
            continue
        atfilesn = (anchor.get("data-atfilesn") or "").strip()
        if not atfilesn:
            continue
        priority = _anchor_priority(anchor)
        if atfilesn not in by_sn:
            order.append(atfilesn)
            by_sn[atfilesn] = (priority, anchor)
        elif priority > by_sn[atfilesn][0]:
            by_sn[atfilesn] = (priority, anchor)

    attachments: list[KotraAttachment] = []
    for atfilesn in order[:_MAX_PDF_ATTACHMENTS]:
        _, anchor = by_sn[atfilesn]
        raw_name = (
            (anchor.get("data-filename") or "").strip()
            or (anchor.get("title") or "").strip()
            or _clean_text(anchor.text_content())
            or f"kotra_{atfilesn}.pdf"
        )
        filename = _clean_text(raw_name)
        if not filename.lower().endswith(".pdf"):
            filename = f"{filename}.pdf"
        download_url, viewer_url = _build_attachment_urls(page_kind, record_id, atfilesn, base_url)
        attachments.append(
            KotraAttachment(
                atfilesn=atfilesn,
                filename=filename,
                download_url=download_url,
                viewer_url=viewer_url,
            )
        )
    return attachments


def _download_pdf_bytes(attachment: KotraAttachment, max_bytes: int) -> tuple[bytes, str]:
    """Download a KOTRA PDF via ``fileDown.do``, falling back to ``actionPdfViewerPop.do``."""
    assert _ctx is not None, "register(ctx) of claire.kotra was not called"
    resp = _ctx.safe_get(attachment.download_url, timeout=60.0, max_size=max_bytes)
    if resp.status_code < 400 and resp.content.startswith(b"%PDF-"):
        return resp.content, str(resp.url)

    if attachment.viewer_url:
        viewer_resp = _ctx.safe_get(attachment.viewer_url, timeout=30.0)
        if viewer_resp.status_code < 400:
            try:
                viewer_tree = lh.fromstring(viewer_resp.text)
            except Exception:  # noqa: BLE001
                viewer_tree = None
            if viewer_tree is not None:
                file_urls = viewer_tree.xpath("//input[@id='FILE_URL' or @name='FILE_URL']/@value")
                for raw_file_url in file_urls:
                    candidate = (raw_file_url or "").strip()
                    if not candidate:
                        continue
                    pdf_url = urljoin(str(viewer_resp.url), candidate)
                    pdf_resp = _ctx.safe_get(pdf_url, timeout=60.0, max_size=max_bytes)
                    if pdf_resp.status_code < 400 and pdf_resp.content.startswith(b"%PDF-"):
                        return pdf_resp.content, str(pdf_resp.url)

    raise FetchError(f"KOTRA PDF download failed ({attachment.filename}): response is not a PDF")


def _extract_clean_body(
    tree: Any,
    title: str | None,
    base_url: str,
) -> tuple[str, list[str], dict[str, str], list[dict[str, Any]]]:
    """Extract cleaned body content from ``.view_txt`` without site navigation chrome."""
    containers = tree.xpath("//div[contains(@class, 'view_txt')]//div[contains(@class, 'viewDataWrap')]")
    if not containers:
        containers = tree.xpath("//div[contains(@class, 'view_txt')]")
    if not containers:
        return "", [], {}, []

    fragment = lh.fromstring(lh.tostring(containers[0], encoding="unicode"))
    for bad in fragment.xpath(
        ".//*[contains(@class, 'txt_copyRightHolder') or contains(@class, 'add_openNoti')] | "
        ".//script | .//style"
    ):
        parent = bad.getparent()
        if parent is not None:
            parent.remove(bad)

    head_children = [E.META(property="og:title", content=title)] if title else []
    doc_html = lh.tostring(E.HTML(E.HEAD(*head_children), E.BODY(fragment)), encoding="unicode")
    _t, text, links, anchors, _err, images = extract_html(doc_html, base_url=base_url)
    return text or "", links or [], anchors or {}, images or []


def _merge_links(
    link_groups: list[tuple[list[str], dict[str, str]]],
) -> tuple[list[str], list[dict[str, str]]]:
    links: list[str] = []
    anchors: dict[str, str] = {}
    seen: set[str] = set()
    for group_links, group_anchors in link_groups:
        for u in group_links:
            if u not in seen:
                seen.add(u)
                links.append(u)
            if not anchors.get(u) and group_anchors.get(u):
                anchors[u] = group_anchors[u]
    trimmed = links[:500]
    anchor_pairs = [{"url": u, "anchor": anchors.get(u, "")} for u in trimmed]
    return trimmed, anchor_pairs


def fetch_kotra(
    url: str,
    *,
    full_content: bool = False,
    settings: Settings | None = None,
) -> Document:
    """Fetch a KOTRA report or board detail page and extract attached PDF content when present."""
    assert _ctx is not None, "register(ctx) of claire.kotra was not called"
    page_kind = _kotra_page_kind(url)
    if page_kind is None:
        raise FetchError(f"not a supported KOTRA detail URL: {url}")

    settings = fetch_settings(settings)
    if page_kind == "short_url":
        target_url = _resolve_short_url(url)
        if _kotra_page_kind(target_url) in ("ind_report", "board"):
            doc = fetch_kotra(target_url, full_content=full_content, settings=settings)
            doc.meta["short_url"] = url
            return doc
        return reroute(target_url, full_content=full_content)

    max_pdf_bytes = int(getattr(settings, "presentation_pdf_max_bytes", 100 * 1024 * 1024))

    resp = _ctx.safe_get(url, timeout=30.0)
    if resp.status_code >= 400:
        raise FetchError(f"KOTRA detail page request failed (HTTP {resp.status_code}): {url}")

    effective_url = str(resp.url) or url
    try:
        tree = lh.fromstring(resp.text)
    except Exception as exc:  # noqa: BLE001
        raise FetchError(f"KOTRA HTML parse failed: {exc}") from exc

    page_title = _extract_title(tree)
    published_at = _extract_published_at(tree)
    record_id = _extract_record_id(tree, page_kind, effective_url)
    attachments = _discover_pdf_attachments(tree, page_kind, record_id, effective_url)

    if attachments:
        pdf_sections: list[tuple[KotraAttachment, str]] = []
        link_groups: list[tuple[list[str], dict[str, str]]] = []
        first_pdf_res: Any = None
        for att in attachments:
            emit_progress(f"KOTRA 첨부 PDF 다운로드·추출 중: {att.filename}")
            pdf_bytes, resolved_pdf_url = _download_pdf_bytes(att, max_bytes=max_pdf_bytes)
            pdf_res = extract_pdf_bytes(
                pdf_bytes,
                url=resolved_pdf_url,
                fallback_title=att.filename,
            )
            pdf_title, pdf_text, pdf_links, pdf_anchors, pdf_err, _pdf_images = pdf_res[:6]
            if pdf_err or not (pdf_text or "").strip():
                raise FetchError(f"KOTRA PDF extraction failed ({att.filename}): {pdf_err or 'empty PDF content'}")
            if first_pdf_res is None:
                first_pdf_res = pdf_res
            pdf_sections.append((att, pdf_text))
            link_groups.append((pdf_links or [], pdf_anchors or {}))

        board_images: list[dict[str, Any]] = []
        parts: list[str] = []
        if page_kind == "board":
            body_text, body_links, body_anchors, body_images = _extract_clean_body(
                tree, page_title, effective_url
            )
            if len(body_text.strip()) >= _BOARD_BODY_MIN_CHARS:
                parts.append(body_text.strip())
                board_images = body_images
                link_groups.insert(0, (body_links, body_anchors))

        if len(pdf_sections) == 1 and not parts:
            combined_text = pdf_sections[0][1]
        else:
            for att, pdf_text in pdf_sections:
                parts.append(f"== 첨부 PDF: {att.filename}\n\n{pdf_text}")
            combined_text = "\n\n".join(parts)

        first_pdf_title = first_pdf_res[0] if first_pdf_res else None
        first_pdf_meta = getattr(first_pdf_res, "pdf_metadata", None) or {}
        final_title = page_title or first_pdf_title or attachments[0].filename
        raw_author = first_pdf_meta.get("Author")
        author = _clean_text(str(raw_author)) if raw_author else None
        if not author:
            author = None

        budget = 0 if full_content else settings.pdf_max_extract_chars
        exclude_app = False if full_content else settings.pdf_exclude_appendix
        exclude_ref = False if full_content else settings.pdf_exclude_references
        raw_text, is_truncated, appendix_truncated, references_truncated, orig_chars, raw_chars = slice_pdf_text(
            combined_text,
            budget,
            strategy=settings.slicing_strategy,
            exclude_appendix=exclude_app,
            exclude_references=exclude_ref,
        )

        links, anchor_pairs = _merge_links(link_groups)
        meta: dict[str, Any] = {
            "links": links,
            "link_anchors": anchor_pairs,
            "fetch_via": "kotra",
            "effective_url": effective_url,
            "images": board_images,
            "raw_truncated": is_truncated,
            "appendix_truncated": appendix_truncated,
            "references_truncated": references_truncated,
            "orig_chars": orig_chars,
            "raw_chars": raw_chars,
            "kotra_page_kind": page_kind,
            "kotra_attachments": [
                {
                    "atfilesn": att.atfilesn,
                    "filename": att.filename,
                    "download_url": att.download_url,
                }
                for att in attachments
            ],
            "pdf_parser_requested": getattr(first_pdf_res, "parser_requested", "pypdfium2"),
            "pdf_parser_used": getattr(first_pdf_res, "parser_used", "pypdfium2"),
            "pdf_parser_fallback": bool(getattr(first_pdf_res, "parser_fallback", False)),
            "pdf_encoding_flaw_detected": bool(getattr(first_pdf_res, "encoding_flaw_detected", False)),
            "pdf_encoding_flaws": list(getattr(first_pdf_res, "encoding_flaws", [])),
            "pdf_is_scanned": bool(getattr(first_pdf_res, "is_scanned", False)),
        }
        if getattr(first_pdf_res, "parser_fallback_reason", None):
            meta["pdf_parser_fallback_reason"] = getattr(first_pdf_res, "parser_fallback_reason")
        if first_pdf_meta:
            meta["pdf_metadata"] = first_pdf_meta

        return Document(
            url=url,
            canonical_url=canonicalize_url(effective_url),
            title=final_title,
            author=author,
            published_at=published_at,
            raw_text=raw_text,
            source_type="pdf",
            content_hash=content_hash(final_title or "", combined_text),
            meta=meta,
        )

    body_text, body_links, body_anchors, body_images = _extract_clean_body(
        tree, page_title, effective_url
    )
    if not body_text or len(body_text.strip()) < 50:
        raise FetchError(f"KOTRA page has no extractable text or PDF attachment: {url}")

    budget = 0 if full_content else settings.raw_char_budget
    raw_text, is_truncated, orig_chars, raw_chars = slice_document_text(
        body_text,
        budget,
        strategy=settings.slicing_strategy,
    )
    links, anchor_pairs = _merge_links([(body_links, body_anchors)])
    return Document(
        url=url,
        canonical_url=canonicalize_url(effective_url),
        title=page_title,
        author=None,
        published_at=published_at,
        raw_text=raw_text,
        source_type="web",
        content_hash=content_hash(page_title or "", body_text),
        meta={
            "links": links,
            "link_anchors": anchor_pairs,
            "fetch_via": "kotra",
            "effective_url": effective_url,
            "images": body_images,
            "raw_truncated": is_truncated,
            "appendix_truncated": False,
            "references_truncated": False,
            "orig_chars": orig_chars,
            "raw_chars": raw_chars,
            "kotra_page_kind": page_kind,
        },
    )


class KotraFetcher(BaseFetcher):
    @classmethod
    def can_handle(cls, url: str) -> bool:
        return _kotra_page_kind(url) is not None

    @classmethod
    def fetch(cls, url: str, **kwargs: Any) -> Document:
        return fetch_kotra(url, **kwargs)
