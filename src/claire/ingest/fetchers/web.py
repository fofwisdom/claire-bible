"""일반 웹 fetcher — 명시적 fallback 체인.

  1) static   : httpx + lxml 정적 추출 (가장 싸고 빠름, 브라우저 불필요) 2) law      : 국가법령정보센터(law.go.kr) iframe/AJAX 2중 구조 역추적 및 조문 정적 확보 3) discourse : 본문 빈약 + Discourse 토픽이면 `.json` API 로 본문 확보 (싸고 결정적) 4) scrapling : curl-cffi (browser TLS fingerprint and headers; private network check and DNS pinning on each redirect hop). No browser required. Used to bypass bot blocks that return 403 for static UAs (e.g., openai.com). 5) cdp       : patchright controls system Chromium for real rendering. JS-only SPAs (hash routing, etc.) receive only an empty shell from static/curl-cffi, so real browser execution is required. Python packages and browser binaries are separated so the image installs only system Chromium.

체인을 다 돌고도 본문이 MIN_CONTENT 미만이면 FetchError 로 *실패 처리* — 제목만 적재되는 빈약 스크랩을 막고 raw_inbox 에 error 로 남겨 replay-failed 로 재적재. 임계 300 은 측정 기준: 정상 페이지 최소 ~1300자, 실패 페이지 73~111자 → 깔끔히 분리.
"""

from __future__ import annotations

from contextvars import ContextVar
import html as html_mod
import logging
import re
import shutil
import urllib.parse
from pathlib import Path
from typing import Any

from ...core.config import ProviderUnavailableError, get_settings
from .adoc_text import adoc_cell, adoc_table
from ...extract.table_budget import (
    slice_document_text,
    slice_text_with_table_exemption,
    slice_text_with_table_exemption_info,
)
from ...ontology.base import Document
from ..normalize import canonicalize_url, content_hash
from .base import FetchError, attach_usage_hooks, fetch_settings
from .guard import validate_web_content
from .http_policy import BROWSER_USER_AGENT

logger = logging.getLogger(__name__)

_UA = BROWSER_USER_AGENT
_LAST_CDP_ERROR: ContextVar[str | None] = ContextVar("claire_last_cdp_error", default=None)

# 본문이 이 길이 미만이면 "빈약"으로 보고 다음 fallback 시도, 끝까지 미달이면 실패.
MIN_CONTENT = 300

_HTTP_STATUS_CODE_RE = re.compile(r"\bhttp\s+(\d{3})\b", re.IGNORECASE)
_SAFE_CODE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_VALID_DIAG_OUTCOMES = frozenset({"ok", "http_error", "thin", "blocked", "low_quality", "error", "skipped"})
_KNOWN_GUARD_REASONS = frozenset({
    "empty_content",
    "blocked: ssl_or_browser_error",
    "blocked: bot_challenge",
    "blocked: access_denied",
    "low_quality: not_found",
    "low_quality: paywall_or_login",
    "low_quality: low_alphanumeric_density",
    "low_quality: ui_shell_noise",
    "low_quality: hashtag_spam_noise",
    "low_quality: ui_and_hashtag_noise",
    "low_quality: low_lexical_diversity",
})


def _step_diag(step: str, outcome: str, *, http_status: int | None = None, reason: str | None = None) -> dict[str, Any]:
    """Build a strictly prose-free step diagnostic dict for fetch_web (AED9)."""
    safe_outcome = outcome if outcome in _VALID_DIAG_OUTCOMES else "error"
    safe_status = int(http_status) if isinstance(http_status, int) and not isinstance(http_status, bool) and 100 <= http_status <= 599 else None
    return {"step": step, "outcome": safe_outcome, "http_status": safe_status, "reason": reason}


def _classify_guard_reason(guard_err: str | None, text_len: int) -> tuple[str, str]:
    """Map a _is_usable/validate_web_content reason into a fixed (outcome, sanitized_reason) pair."""
    if not guard_err:
        return ("thin", f"thin_content(len={text_len})")
    if guard_err in _KNOWN_GUARD_REASONS:
        if guard_err == "empty_content":
            return ("thin", "empty_content")
        if guard_err.startswith("blocked:"):
            return ("blocked", guard_err)
        return ("low_quality", guard_err)
    if guard_err.startswith("본문 빈약"):
        return ("thin", f"thin_content(len={text_len})")
    return ("low_quality", "content_guard_rejected")


def _classify_exception_code(exc: BaseException) -> str:
    """Return a fixed diagnostic code or exception class name without untrusted message prose."""
    msg = str(exc).lower()
    if "timeout" in msg or "timed out" in msg or "deadline" in msg:
        return "timeout"
    if "ssl" in msg or "tls" in msg or "certificate" in msg:
        return "ssl_error"
    if "too many redirects" in msg:
        return "too_many_redirects"
    if "failed to resolve" in msg or "no ip address" in msg:
        return "dns_error"
    return type(exc).__name__


def _sanitize_step_error(err: str | None, http_status: int | None) -> tuple[str, int | None, str | None]:
    """Map a step error string and optional HTTP status into a fixed (outcome, status, reason) triple."""
    if isinstance(http_status, int) and not isinstance(http_status, bool) and http_status >= 400:
        return ("http_error", http_status, f"http {http_status}")
    if err:
        match = _HTTP_STATUS_CODE_RE.search(err)
        if match:
            code = int(match.group(1))
            if code >= 400:
                return ("http_error", code, f"http {code}")
        lower = err.lower()
        if "timeout" in lower or "timed out" in lower or "deadline" in lower:
            return ("error", http_status, "timeout")
        if "ssl" in lower or "tls" in lower or "certificate" in lower:
            return ("error", http_status, "ssl_error")
        if "parse failed" in lower:
            return ("error", http_status, "parse_error")
        if "empty_html" in lower:
            return ("error", http_status, "empty_html")
        if "too many redirects" in lower:
            return ("error", http_status, "too_many_redirects")
        if "failed to resolve" in lower or "no ip address" in lower:
            return ("error", http_status, "dns_error")
        stripped = err.strip()
        if _SAFE_CODE_RE.fullmatch(stripped):
            return ("error", http_status, stripped)
        return ("error", http_status, "fetch_error")
    return ("error", http_status, None)


def _format_step_summary(step_diagnostics: list[dict[str, Any]]) -> str:
    """Format a concise prose-free summary of attempted fetch steps."""
    if not step_diagnostics:
        return "none"
    return ",".join(f"{d['step']}={d['reason'] or d['outcome']}" for d in step_diagnostics)


def _is_usable(title: str | None, text: str | None) -> tuple[bool, str | None]:
    """본문이 최소 길이를 만족하고 차단/저품질 가드를 통과하는지 확인."""
    if not text or len(text) < MIN_CONTENT:
        return False, f"본문 빈약(len={len(text or '')})"
    return validate_web_content(title, text)


# 본문 콘텐츠 이미지(다이어그램·차트·스크린샷·도식)만 후보로. 장식/추적/UI 잡동사니는 사전 제외.
# (최종 선별은 render_detail 의 LLM 큐레이션이 한 번 더 — 여기선 명백한 잡음만 거른다.)
_IMG_NOISE_RE = re.compile(
    r"(?:^|[/_\-.])(?:icon|logo|avatar|sprite|emoji|badge|pixel|spacer|favicon|"
    r"gravatar|profile|thumb|placeholder|loading|blank|1x1|button|btn|arrow|"
    r"share|social|ads?|advert|banner|tracking|beacon|analytics)(?:[/_\-.]|$)",
    re.IGNORECASE,
)
_IMG_PLACEHOLDER_RE = re.compile(
    r"w80_blur|(?:^|[/_\-.?=&])(?:placeholder|loading|blank|spacer|1x1)(?:[/_\-.?=&]|$)",
    re.IGNORECASE,
)
_PRIMARY_IFRAME_NAMES = frozenset({"mainframe", "contentframe", "main"})
_TWO_LEVEL_SUFFIXES = frozenset({
    "co.kr", "or.kr", "go.kr", "ac.kr", "ne.kr", "re.kr", "pe.kr",
    "co.jp", "or.jp", "go.jp", "ac.jp", "ne.jp",
    "co.uk", "org.uk", "gov.uk", "ac.uk",
    "com.au", "org.au", "gov.au", "edu.au",
    "com.br", "com.cn", "org.cn", "gov.cn", "com.tw",
})
_AD_TRACKING_FRAME_HOST_RE = re.compile(
    r"(?:^|\.)(?:doubleclick\.net|googlesyndication\.com|googleadservices\.com|"
    r"googletagmanager\.com|google-analytics\.com|adservice\.google\.[a-z.]+|"
    r"adnxs\.com|criteo\.(?:com|net)|taboola\.com|outbrain\.com|"
    r"amazon-adsystem\.com|scorecardresearch\.com|quantserve\.com|"
    r"rubiconproject\.com|pubmatic\.com|openx\.net|casalemedia\.com)$",
    re.IGNORECASE,
)
_AD_TRACKING_FRAME_PATH_RE = re.compile(
    r"(?:^|/)(?:tr|pixel|beacon|adframe|ad_frame|ads?\.html?|analytics)(?:/|$|\?)",
    re.IGNORECASE,
)
_HEAD_OPEN_RE = re.compile(r"(<head\b[^>]*>)", re.IGNORECASE)
_HTML_OPEN_RE = re.compile(r"(<html\b[^>]*>)", re.IGNORECASE)
_MAX_IMAGES = 12        # 문서당 후보 이미지 상한(LLM 큐레이션 입력 폭 통제)
_IMG_MIN_DIM = 150      # width/height 속성이 명시돼 있고 이보다 작으면 장식/아이콘으로 보고 제외


def _is_placeholder_img_src(val: str) -> bool:
    """Return True when an image src value is empty, a data URI, or a placeholder URL."""
    s = (val or "").strip()
    if not s or s.lower().startswith("data:"):
        return True
    return bool(_IMG_PLACEHOLDER_RE.search(s))


def _origin_key(url: str) -> tuple[str, str, int] | None:
    """Return the normalized (scheme, hostname, port) origin tuple for an http(s) URL."""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def _registrable_domain(host: str) -> str:
    """Return an approximate registrable domain suffix for frame preference checks."""
    labels = [part for part in host.lower().strip(".").split(".") if part]
    if len(labels) <= 2:
        return ".".join(labels)
    if ".".join(labels[-2:]) in _TWO_LEVEL_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _is_ad_tracking_frame(url: str) -> bool:
    """Return True when a frame URL points to a known ad or tracking endpoint."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if host and _AD_TRACKING_FRAME_HOST_RE.search(host):
        return True
    if parts.path and _AD_TRACKING_FRAME_PATH_RE.search(parts.path):
        return True
    return False


def _find_primary_iframe_url(html: str, page_url: str) -> str | None:
    """Return the resolved same-origin URL of the primary iframe candidate, or None."""
    from lxml import html as lh

    page_origin = _origin_key(page_url)
    if page_origin is None:
        return None
    try:
        tree = lh.fromstring(html)
    except Exception:  # noqa: BLE001
        return None

    body_iframes = tree.xpath("//body//iframe")
    candidate = None
    for iframe in body_iframes or tree.xpath("//iframe"):
        raw_src = (iframe.get("src") or "").strip()
        if not raw_src:
            continue
        ident = (iframe.get("id") or "").strip().lower()
        name = (iframe.get("name") or "").strip().lower()
        if ident in _PRIMARY_IFRAME_NAMES or name in _PRIMARY_IFRAME_NAMES:
            candidate = iframe
            break

    if candidate is None and len(body_iframes) == 1:
        raw_src = (body_iframes[0].get("src") or "").strip()
        if raw_src:
            candidate = body_iframes[0]

    if candidate is None:
        return None
    resolved = urllib.parse.urljoin(page_url, (candidate.get("src") or "").strip())
    if resolved == page_url:
        return None
    if _origin_key(resolved) != page_origin:
        return None
    return resolved


def _has_html_title_metadata(raw_html: str) -> bool:
    """Return True when HTML contains a non-empty og:title or <title> element."""
    from lxml import html as lh

    try:
        tree = lh.fromstring(raw_html)
    except Exception:  # noqa: BLE001
        return False
    if any((v or "").strip() for v in tree.xpath("//meta[@property='og:title']/@content")):
        return True
    return any((v or "").strip() for v in tree.xpath("//title/text()"))


def _with_fallback_title(raw_html: str, fallback_title: str) -> str:
    """Insert an escaped <title> tag into HTML that lacks title metadata."""
    tag = f"<title>{html_mod.escape(fallback_title)}</title>"
    if _HEAD_OPEN_RE.search(raw_html):
        return _HEAD_OPEN_RE.sub(lambda m: m.group(1) + tag, raw_html, count=1)
    if _HTML_OPEN_RE.search(raw_html):
        return _HTML_OPEN_RE.sub(lambda m: m.group(1) + f"<head>{tag}</head>", raw_html, count=1)
    return f"<head>{tag}</head>{raw_html}"


def _select_cdp_frame_html(page: Any, rendered_html: str, url: str) -> str:
    """Pick a richer child frame HTML when the rendered main document is shorter than MIN_CONTENT."""
    main_title, main_text = _extract_html(rendered_html, base_url=url)[:2]
    if len(main_text) >= MIN_CONTENT:
        return rendered_html

    frames = getattr(page, "frames", ()) or ()
    main_frame = getattr(page, "main_frame", None)
    page_origin = _origin_key(url)
    page_domain = _registrable_domain(page_origin[1]) if page_origin else ""

    best_key: tuple[int, int, int] | None = None
    best_html: str | None = None
    for frame in frames:
        if main_frame is not None and frame is main_frame:
            continue
        f_url = str(getattr(frame, "url", "") or "").strip()
        if not f_url.lower().startswith(("http://", "https://")):
            continue
        if _is_ad_tracking_frame(f_url):
            continue
        f_origin = _origin_key(f_url)
        if f_origin is None:
            continue
        if page_origin is not None and f_origin == page_origin:
            affinity = 2
        elif page_domain and _registrable_domain(f_origin[1]) == page_domain:
            affinity = 1
        else:
            affinity = 0
        try:
            f_html = frame.content()
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(f_html, str) or not f_html:
            continue
        if len(f_html.encode("utf-8")) > BROWSER_MAX_TOTAL_BYTES:
            continue
        f_text = _extract_html(f_html, base_url=f_url)[1]
        if len(f_text) <= len(main_text):
            continue
        key = (1 if affinity > 0 else 0, len(f_text), affinity)
        if best_key is None or key > best_key:
            best_key = key
            best_html = f_html

    if best_html is None:
        return rendered_html
    if main_title and not _has_html_title_metadata(best_html):
        candidate = _with_fallback_title(best_html, main_title)
        if len(candidate.encode("utf-8")) <= BROWSER_MAX_TOTAL_BYTES:
            return candidate
    return best_html


class FetchStaticResult(tuple):
    """8개 튜플(title, text, links, anchors, error, effective_url, images, is_pdf) 호환 객체."""

    def __new__(cls, title, text, links, anchors, error, effective_url, images, is_pdf, biblio=None, parser_info=None, doc_type=None, http_status=None):
        inst = super().__new__(cls, (title, text, links, anchors, error, effective_url, images, is_pdf))
        inst.biblio = biblio or {}
        inst.parser_info = parser_info or {}
        inst.doc_type = doc_type or ("pdf" if is_pdf else "web")
        inst.http_status = http_status
        return inst


class FetchScraplingResult(tuple):
    """6개 튜플(title, text, links, anchors, images, is_pdf) 호환 객체."""

    def __new__(cls, title, text, links, anchors, images, is_pdf, biblio=None, parser_info=None, doc_type=None, error=None, http_status=None):
        inst = super().__new__(cls, (title, text, links, anchors, images, is_pdf))
        inst.biblio = biblio or {}
        inst.parser_info = parser_info or {}
        inst.doc_type = doc_type or ("pdf" if is_pdf else "web")
        inst.error = error
        inst.http_status = http_status
        return inst


class FetchCdpResult(tuple):
    """5개 튜플(title, text, links, anchors, images) 호환 객체."""

    def __new__(cls, title, text, links, anchors, images, *, error=None):
        inst = super().__new__(cls, (title, text, links, anchors, images))
        inst.error = error
        return inst


def fetch_web(url: str, *, full_content: bool = False) -> Document:
    """Run the fallback chain for ``url``.

    Each step checks the URL with the private network guard before it connects: the static step (``SafeHttpClient``), the scrapling step on each redirect hop (``_fetch_scrapling``), and Chromium on each request of the page (``render_html_cdp``). A refusal of the guard (``BlockedAddressError``), also on a redirect hop of a step, stops the chain with that error; no later step tries the URL.
    """
    from ..registry import registry, report_entry_error
    from .http import BlockedAddressError

    via = "static"
    title: str | None = None
    text: str | None = None
    links: list[str] = []
    anchors: dict[str, str] = {}
    err: str | None = None
    effective_url: str = url
    images: list[dict[str, Any]] = []
    is_pdf: bool = False
    doc_type: str = "web"
    parser_info: dict[str, Any] = {}
    usable: bool = False
    guard_err: str | None = None
    step_diagnostics: list[dict[str, Any]] = []

    # 1) 도메인 특화 Web Adapter 우선 시도 (heavy UI boilerplate 사이트 등)
    domain_adapters = registry.web_adapter_entries(url, domain_only=True)
    for adapter_entry in domain_adapters:
        step_name = f"adapter:{adapter_entry.name}"
        try:
            res_ad = adapter_entry.cls.try_fetch(url)
            if res_ad is not None:
                r_title, r_text, r_links, r_anchors, r_images = (
                    res_ad.title, res_ad.text, res_ad.links, res_ad.anchors, res_ad.images
                )
                r_usable, r_guard_err = _is_usable(r_title or "", r_text)
                if r_usable:
                    title, text, links, anchors, images, via = (
                        r_title or "", r_text, r_links or [], r_anchors or {},
                        r_images or [], adapter_entry.name
                    )
                    usable, guard_err, is_pdf = True, None, getattr(res_ad, "is_pdf", False)
                    doc_type = getattr(res_ad, "doc_type", None) or ("pdf" if is_pdf else "web")
                    if getattr(res_ad, "parser_info", None):
                        parser_info = res_ad.parser_info
                    step_diagnostics.append(_step_diag(step_name, "ok"))
                    break
                else:
                    outcome, reason = _classify_guard_reason(r_guard_err, len(r_text or ""))
                    step_diagnostics.append(_step_diag(step_name, outcome, reason=reason))
                    if r_text and len(r_text) > len(text or ""):
                        title, text, links, anchors, images, via = (
                            r_title or "", r_text, r_links or [], r_anchors or {},
                            r_images or [], adapter_entry.name
                        )
                        usable, guard_err, is_pdf = r_usable, r_guard_err, getattr(res_ad, "is_pdf", False)
                        doc_type = getattr(res_ad, "doc_type", None) or ("pdf" if is_pdf else "web")
                        if getattr(res_ad, "parser_info", None):
                            parser_info = res_ad.parser_info
            else:
                step_diagnostics.append(_step_diag(step_name, "skipped", reason="no_result"))
        except BlockedAddressError:
            raise
        except Exception as exc:  # noqa: BLE001 - the next step of the chain runs (§7.3 item 4)
            report_entry_error(adapter_entry, exc)
            step_diagnostics.append(_step_diag(step_name, "error", reason=type(exc).__name__))

    # 2) 도메인 어댑터 결과가 없거나 미달 시 정적 추출(_fetch_static) 진행
    if not usable:
        via = "static"
        res = _fetch_static(url)
        title, text, links, anchors, err, effective_url, images = res[:7]
        is_pdf = bool(res[7]) if len(res) > 7 else False
        static_status = getattr(res, "http_status", None)
        doc_type = getattr(res, "doc_type", None) or ("pdf" if is_pdf else "web")
        if doc_type == "video":
            from .video import fetch_video
            return fetch_video(effective_url or url, full_content=full_content)

        parser_info = getattr(res, "parser_info", {}) or {}
        usable, guard_err = _is_usable(title, text)
        if usable:
            step_diagnostics.append(_step_diag("static", "ok", http_status=static_status))
        elif err or (isinstance(static_status, int) and static_status >= 400):
            outcome, parsed_status, reason = _sanitize_step_error(err, static_status)
            step_diagnostics.append(_step_diag("static", outcome, http_status=parsed_status, reason=reason))
        else:
            outcome, reason = _classify_guard_reason(guard_err, len(text or ""))
            step_diagnostics.append(_step_diag("static", outcome, http_status=static_status, reason=reason))

    # 3) Registry 기반 일반 Web Adapter 에스컬레이션
    if not usable:
        for adapter_entry in registry.web_adapter_entries(url):
            if adapter_entry in domain_adapters:
                continue
            step_name = f"adapter:{adapter_entry.name}"
            try:
                res = adapter_entry.cls.try_fetch(url)
                if res is not None:
                    r_title, r_text, r_links, r_anchors, r_images = res.title, res.text, res.links, res.anchors, res.images
                    r_usable, r_guard_err = _is_usable(r_title or title, r_text)
                    if r_usable:
                        title, text, links, anchors, images, via = (
                            r_title or title, r_text, r_links or links, r_anchors or anchors,
                            r_images or images, adapter_entry.name
                        )
                        usable, guard_err, is_pdf = True, None, getattr(res, "is_pdf", False)
                        if getattr(res, "parser_info", None):
                            parser_info = res.parser_info
                        step_diagnostics.append(_step_diag(step_name, "ok"))
                        break
                    else:
                        outcome, reason = _classify_guard_reason(r_guard_err, len(r_text or ""))
                        step_diagnostics.append(_step_diag(step_name, outcome, reason=reason))
                        if r_text and len(r_text) > len(text or ""):
                            title, text, links, anchors, images, via = (
                                r_title or title, r_text, r_links or links, r_anchors or anchors,
                                r_images or images, adapter_entry.name
                            )
                            usable, guard_err, is_pdf = r_usable, r_guard_err, getattr(res, "is_pdf", False)
                            if getattr(res, "parser_info", None):
                                parser_info = res.parser_info
                else:
                    step_diagnostics.append(_step_diag(step_name, "skipped", reason="no_result"))
            except BlockedAddressError:
                raise
            except Exception as exc:  # noqa: BLE001 - the next step of the chain runs (§7.3 item 4)
                report_entry_error(adapter_entry, exc)
                step_diagnostics.append(_step_diag(step_name, "error", reason=type(exc).__name__))

    # 4) curl-cffi escalation (scrapling step) — browser TLS fingerprint impersonation without a browser.
    if not usable:
        c_res = _fetch_scrapling(url)
        c_title, c_text, c_links, c_anchors, c_images = c_res[:5]
        c_is_pdf = bool(c_res[5]) if len(c_res) > 5 else False
        c_err = getattr(c_res, "error", None)
        c_status = getattr(c_res, "http_status", None)
        c_doc_type = getattr(c_res, "doc_type", None) or ("pdf" if c_is_pdf else "web")
        c_parser_info = getattr(c_res, "parser_info", None) or (c_res[7] if len(c_res) > 7 and isinstance(c_res[7], dict) else {})
        c_usable, c_guard_err = _is_usable(c_title or title, c_text)
        if c_usable:
            title, text, links, anchors, images, via = (
                c_title or title, c_text, c_links or links, c_anchors or anchors,
                c_images or images, "scrapling")
            usable, guard_err, is_pdf, doc_type = True, None, c_is_pdf, c_doc_type
            if c_parser_info:
                parser_info = c_parser_info
            step_diagnostics.append(_step_diag("scrapling", "ok", http_status=c_status))
        else:
            if c_err or (isinstance(c_status, int) and c_status >= 400):
                outcome, parsed_status, reason = _sanitize_step_error(c_err, c_status)
                step_diagnostics.append(_step_diag("scrapling", outcome, http_status=parsed_status, reason=reason))
            else:
                outcome, reason = _classify_guard_reason(c_guard_err, len(c_text or ""))
                step_diagnostics.append(_step_diag("scrapling", outcome, http_status=c_status, reason=reason))
            if c_text and len(c_text) > len(text or ""):
                title, text, links, anchors, images, via = (
                    c_title or title, c_text, c_links or links, c_anchors or anchors,
                    c_images or images, "scrapling")
                usable, guard_err, is_pdf, doc_type = c_usable, c_guard_err, c_is_pdf, c_doc_type
                if c_parser_info:
                    parser_info = c_parser_info

    # 5) CDP (patchright) escalation — real Chromium rendering as a last resort (slow, requires a browser).
    if not usable:
        from .video import is_video_or_audio_url
        if is_video_or_audio_url(url) or (effective_url and is_video_or_audio_url(effective_url)):
            step_diagnostics.append(_step_diag("cdp", "skipped", reason="media_unsupported"))
            summary = _format_step_summary(step_diagnostics)
            raise FetchError(
                f"미디어/비디오 URL은 웹 브라우저 크롤러(CDP)로 fallback할 수 없습니다 (steps={summary}): {effective_url or url}",
                diagnostics=step_diagnostics,
            )
        d_res = _fetch_cdp(url)
        d_title, d_text, d_links, d_anchors, d_images = d_res[:5]
        d_err = getattr(d_res, "error", None)
        d_usable, d_guard_err = _is_usable(d_title or title, d_text)
        if d_usable:
            title, text, links, anchors, images, via = (
                d_title or title, d_text, d_links or links, d_anchors or anchors,
                d_images or images, "cdp")
            usable, guard_err, is_pdf, doc_type = True, None, False, "web"
            step_diagnostics.append(_step_diag("cdp", "ok"))
        else:
            if d_err and not d_text:
                outcome, parsed_status, reason = _sanitize_step_error(d_err, None)
                step_diagnostics.append(_step_diag("cdp", outcome, http_status=parsed_status, reason=reason))
            else:
                outcome, reason = _classify_guard_reason(d_guard_err, len(d_text or ""))
                step_diagnostics.append(_step_diag("cdp", outcome, reason=reason))
            if d_text and len(d_text) > len(text or ""):
                title, text, links, anchors, images, via = (
                    d_title or title, d_text, d_links or links, d_anchors or anchors,
                    d_images or images, "cdp")
                usable, guard_err, is_pdf, doc_type = d_usable, d_guard_err, False, "web"

    # 5) VLM 에스컬레이션 — 모든 텍스트 스크랩 후에도 본문이 빈약하지만 본문 이미지가 있는 경우 VLM 전사 시도
    if not usable and images:
        settings = fetch_settings(None, get_settings)
        if getattr(settings, "enable_vlm_transcription", True):
            try:
                from ...extract.vision.factory import get_vision_provider
                v_provider = get_vision_provider(settings)
                attach_usage_hooks(v_provider, settings)
                target_vlm_lang = getattr(settings, "effective_vlm_language", None) or (settings.effective_preferred_languages[0] if getattr(settings, "effective_preferred_languages", None) else "ko")
                v_res = v_provider.transcribe_images(images, title=title, language=target_vlm_lang)
                if v_res.text:
                    combined_text = (text + "\n\n" + v_res.text).strip() if text else v_res.text
                    v_usable, v_guard_err = _is_usable(title, combined_text)
                    if v_usable:
                        text = combined_text
                        via = f"{via}+vlm" if via else "vlm"
                        usable, guard_err = True, None
                        if "vlm" not in parser_info:
                            parser_info = dict(parser_info)
                            parser_info["vlm_transcribed"] = True
                            parser_info["vlm_images_count"] = v_res.images_processed
                            parser_info["vlm_model"] = v_res.model
                            parser_info["vlm_language"] = v_res.language or target_vlm_lang
                        step_diagnostics.append(_step_diag("vlm", "ok"))
                    else:
                        outcome, reason = _classify_guard_reason(v_guard_err, len(combined_text or ""))
                        step_diagnostics.append(_step_diag("vlm", outcome, reason=reason))
                else:
                    step_diagnostics.append(_step_diag("vlm", "thin", reason="empty_content"))
            except ProviderUnavailableError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("VLM transcription failed for %s: %s: %s", url, type(exc).__name__, exc)
                step_diagnostics.append(_step_diag("vlm", "error", reason=_classify_exception_code(exc)))
        else:
            step_diagnostics.append(_step_diag("vlm", "skipped", reason="disabled"))

    # thin-guard & content-guard: 체인 끝까지 미달/차단이면 실패 처리(raw_inbox error → replay-failed 대상)
    if not usable:
        fail_reason = guard_err or err or f"본문 빈약(len={len(text or '')})"
        summary = _format_step_summary(step_diagnostics)
        raise FetchError(
            f"{fail_reason} (via={via}; steps={summary}): {url}",
            diagnostics=step_diagnostics,
        )

    # canonical 은 서버 redirect 이후의 *실제 도달 URL* 기준(dedup 핵심).
    #   직접링크와 share/단축링크가 같은 페이지로 풀리면 같은 canonical 로 수렴 → 중복 방지.
    #   static 이 실패해 effective 를 못 얻으면 입력 url 로 폴백.
    effective = effective_url or url

    # link_anchors: 자동 확장 LLM 선별용 신호(url→앵커 텍스트). links 와 같은 상한.
    anchor_pairs = [{"url": u, "anchor": anchors.get(u, "")} for u in links[:500]]
    if doc_type == "odt" or url.lower().split("?", 1)[0].endswith(".odt") or (effective_url and effective_url.lower().split("?", 1)[0].endswith(".odt")):
        doc_type = "odt"
        is_pdf = False
    elif (
        is_pdf
        or url.lower().split("?", 1)[0].endswith(".pdf")
        or (effective_url and effective_url.lower().split("?", 1)[0].endswith(".pdf"))
        or via == "pdf"
    ):
        doc_type = "pdf"
        is_pdf = True
    else:
        doc_type = "web"
        is_pdf = False

    settings = fetch_settings(None, get_settings)
    budget = 0 if full_content else (settings.pdf_max_extract_chars if doc_type in ("pdf", "odt") else settings.raw_char_budget)
    appendix_truncated = False
    references_truncated = False
    if doc_type == "pdf":
        from .pdf import slice_pdf_text

        exclude_app = False if full_content else settings.pdf_exclude_appendix
        exclude_ref = False if full_content else settings.pdf_exclude_references
        raw_text, is_truncated, appendix_truncated, references_truncated, orig_chars, raw_chars = slice_pdf_text(
            text or "",
            budget,
            strategy=settings.slicing_strategy,
            exclude_appendix=exclude_app,
            exclude_references=exclude_ref,
        )
    else:
        raw_text, is_truncated, orig_chars, raw_chars = slice_document_text(
            text or "", budget, strategy=settings.slicing_strategy
        )
    meta: dict[str, Any] = {
        "links": links[:500],
        "link_anchors": anchor_pairs,
        "fetch_via": via,
        "effective_url": effective,
        "images": images or [],
        "raw_truncated": is_truncated,
        "appendix_truncated": appendix_truncated,
        "references_truncated": references_truncated,
        "orig_chars": orig_chars,
        "raw_chars": raw_chars,
    }
    if parser_info:
        meta.update(parser_info)
    return Document(
        url=url,
        canonical_url=canonicalize_url(effective),
        title=title,
        author=None,
        published_at=None,
        raw_text=raw_text,
        source_type=doc_type if doc_type in ("pdf", "odt") else "web",
        content_hash=content_hash(title or "", text),
        # images: 본문 콘텐츠 이미지 후보(다이어그램·차트·스크린샷). render_detail 의 LLM
        # 큐레이션이 이해에 도움 되는 것만 골라 마크다운에 삽입한다(이미지/도식 보존).
        meta=meta,
    )


def _fetch_static(
    url: str,
) -> tuple[str | None, str, list[str], dict[str, str], str | None, str | None, list[dict], bool]:
    """(title, text, links, anchors, error, effective_url, images, is_pdf). httpx + lxml.

    effective_url 은 httpx 의 follow_redirects 가 따라간 최종 URL(resp.url) — dedup 의 canonical 기준. 실패하면 None. 실패해도 예외 대신 빈 결과를 돌려준다. images 는 본문 이미지 후보(상대경로는 effective_url 기준으로 절대경로화).
    """
    from .http import BlockedAddressError, SafeHttpClient, MediaResponseDetected, is_media_content_type, has_media_disposition
    from .base import FetchError

    try:
        client = SafeHttpClient(timeout=30)
        try:
            resp = client.get(url)
        except MediaResponseDetected as e:
            return FetchStaticResult(None, "", [], {}, None, e.url, [], False, {}, doc_type="video")
        except BlockedAddressError:
            # A refusal of the private network guard (also on a redirect hop) stops the chain (fetch_web).
            raise
        except FetchError as e:
            return FetchStaticResult(None, "", [], {}, str(e), None, [], False, {})
        if resp.status_code >= 400:
            return FetchStaticResult(None, "", [], {}, f"http {resp.status_code} for {url}", None, [], False, {}, http_status=int(resp.status_code))

        ctype = resp.headers.get("content-type", "").lower()
        cdisp = resp.headers.get("content-disposition", "").lower()

        # 미디어 응답 체크 (video/audio 감지 시 fetch_video로 위임하도록 doc_type 설정)
        if is_media_content_type(ctype) or has_media_disposition(cdisp):
            return FetchStaticResult(None, "", [], {}, None, str(resp.url), [], False, {}, doc_type="video")

        # ODT 체크 (Content Negotiation 및 ODT 우선 정책)
        from .odt import is_odt_bytes

        if (
            "application/vnd.oasis.opendocument.text" in ctype
            or "application/x-vnd.oasis.opendocument.text" in ctype
            or ".odt" in cdisp
            or str(resp.url).lower().split("?", 1)[0].endswith(".odt")
            or is_odt_bytes(resp.content)
        ):
            from .odt import extract_odt_bytes

            fallback = str(resp.url).split("/")[-1].split("?")[0]
            odt_res = extract_odt_bytes(
                resp.content, url=str(resp.url), fallback_title=fallback
            )
            title, text, links, anchors, oerr, images = odt_res[:6]
            parser_info = {"odt_parser_used": "odt"}
            return FetchStaticResult(
                title, text, links, anchors, oerr, str(resp.url), images, False, {}, parser_info=parser_info, doc_type="odt", http_status=int(resp.status_code)
            )

        if (
            "application/pdf" in ctype
            or "application/x-pdf" in ctype
            or "application/vnd.pdf" in ctype
            or "application/acrobat" in ctype
            or "text/pdf" in ctype
            or ".pdf" in cdisp
            or str(resp.url).lower().split("?", 1)[0].endswith(".pdf")
            or resp.content.startswith(b"%PDF-")
        ):
            from .pdf import extract_pdf_bytes

            fallback = str(resp.url).split("/")[-1].split("?")[0]
            pdf_res = extract_pdf_bytes(
                resp.content, url=str(resp.url), fallback_title=fallback
            )
            title, text, links, anchors, perr, images = pdf_res[:6]
            parser_info = {
                "pdf_parser_requested": getattr(pdf_res, "parser_requested", "pypdfium2"),
                "pdf_parser_used": getattr(pdf_res, "parser_used", "pypdfium2"),
                "pdf_parser_fallback": bool(getattr(pdf_res, "parser_fallback", False)),
                "pdf_encoding_flaw_detected": bool(getattr(pdf_res, "encoding_flaw_detected", False)),
                "pdf_encoding_flaws": list(getattr(pdf_res, "encoding_flaws", [])),
                "pdf_is_scanned": bool(getattr(pdf_res, "is_scanned", False)),
            }
            if getattr(pdf_res, "parser_fallback_reason", None):
                parser_info["pdf_parser_fallback_reason"] = getattr(pdf_res, "parser_fallback_reason")
            if getattr(pdf_res, "pdf_metadata", None):
                parser_info["pdf_metadata"] = getattr(pdf_res, "pdf_metadata")
            return FetchStaticResult(title, text, links, anchors, perr, str(resp.url), images, True, {}, parser_info=parser_info, doc_type="pdf", http_status=int(resp.status_code))

        title, text, links, anchors, perr, images = _extract_html(
            resp.text, base_url=str(resp.url))
        if len(text) < MIN_CONTENT:
            iframe_url = _find_primary_iframe_url(resp.text, str(resp.url))
            if iframe_url:
                try:
                    iframe_resp = client.get(iframe_url)
                    if iframe_resp.status_code < 400:
                        iframe_ctype = iframe_resp.headers.get("content-type", "").lower()
                        if not is_media_content_type(iframe_ctype) and (
                            not iframe_ctype or "html" in iframe_ctype or "xhtml" in iframe_ctype or "xml" in iframe_ctype
                        ):
                            i_title, i_text, i_links, i_anchors, i_perr, i_images = _extract_html(
                                iframe_resp.text, base_url=str(iframe_resp.url or iframe_url)
                            )
                            if len(i_text) > len(text):
                                if i_title and (not title or len(i_title) >= len(title)):
                                    title = i_title
                                text, links, anchors, perr, images = i_text, i_links, i_anchors, i_perr, i_images
                except BlockedAddressError:
                    raise
                except Exception:  # noqa: BLE001 - ignore follow-up iframe fetch errors and keep the outer shell result
                    pass
        return FetchStaticResult(title, text, links, anchors, perr, str(resp.url), images, False, {}, doc_type="web", http_status=int(resp.status_code))
    except BlockedAddressError:
        raise
    except Exception as e:  # noqa: BLE001
        return FetchStaticResult(None, "", [], {}, f"fetch failed: {e}", None, [], False, {})


def _extract_html(
    html: str, base_url: str | None = None,
) -> tuple[str | None, str, list[str], dict[str, str], str | None, list[dict]]:
    from lxml import html as lh

    try:
        tree = lh.fromstring(html)
    except Exception as e:  # noqa: BLE001
        return None, "", [], {}, f"parse failed: {e}", []

    # 프레임워크(Next.js, Nuxt, Apollo 등)가 본문을 페이지 데이터에만 두고 브라우저에서 그리면 DOM 에 본문이 없다 — 본문을 DOM 에 넣어 아래 추출이 읽게 한다.
    from .hydration import graft_page_data_body

    graft_page_data_body(tree)

    # 상대경로(href/src)를 절대경로로 — 링크·이미지 url 을 그대로 쓸 수 있게(이미지 보존).
    if base_url:
        try:
            tree.make_links_absolute(base_url)
        except Exception:  # noqa: BLE001
            pass

    # 외부 링크 수집(확장 후보용) + 앵커 텍스트(LLM 선별 신호; url 당 첫 비어있지 않은 텍스트)
    links: list[str] = []
    anchors: dict[str, str] = {}
    seen_l: set[str] = set()
    for a in tree.xpath("//a[@href]"):
        h = (a.get("href") or "").strip()
        if h.startswith("http://") or h.startswith("https://"):
            if h not in seen_l:
                seen_l.add(h)
                links.append(h)
            if not anchors.get(h):
                txt = " ".join(a.text_content().split())[:160]
                if txt:
                    anchors[h] = txt

    from .odt import prioritize_odt_links

    links = prioritize_odt_links(links)

    # title: og:title > <title> > <h1>
    title = None
    og = tree.xpath("//meta[@property='og:title']/@content")
    if og:
        title = og[0].strip()
    if not title:
        t = tree.xpath("//title/text()")
        if t:
            title = t[0].strip()
    if not title:
        h1 = tree.xpath("//h1//text()")
        if h1:
            title = " ".join(x.strip() for x in h1 if x.strip())[:200]

    # og:image(대표 이미지)는 본문 제거 전에 — 보통 <head> 에 있어 본문 정리와 무관.
    og_image = None
    ogi = tree.xpath("//meta[@property='og:image']/@content")
    if ogi and (ogi[0] or "").strip().startswith(("http://", "https://")):
        og_image = ogi[0].strip()

    # 본문: script/style/nav/footer 제거 후 텍스트. 이미지도 본문 영역에서만 모은다
    # (nav/header/footer 의 로고·아이콘은 이 제거로 함께 빠진다).
    for bad in tree.xpath(
        "//script | //style | //noscript | //nav | //footer | //header | "
        "//*[contains(@class, 'sn_wrap')] | //*[contains(@class, 'section_napp_open')] | "
        "//*[contains(@class, 'app_banner')] | //*[contains(@class, 'modal')] | "
        "//*[contains(@class, 'recommend_wrap')] | //*[contains(@class, 'related_videos')]"
    ):
        if bad.getparent() is not None:
            bad.getparent().remove(bad)
    images = _collect_images(tree, og_image)

    # 테이블 요소는 데이터 누락 및 왜곡을 방지하기 위해 마크다운 테이블로 사전 변환하여 보존
    _format_html_tables_to_adoc(tree)

    body_nodes = tree.xpath("//body")
    root_node = body_nodes[0] if body_nodes else tree
    text_pieces = list(root_node.itertext())
    text = "\n\n".join(
        chunk.strip()
        for chunk in "\n".join(t for t in text_pieces if t).split("\n\n")
        if chunk.strip()
    )
    if not text:
        text = " ".join(t.strip() for t in tree.xpath("//text()") if t.strip())
    return (title[:200] if title else None), text, links, anchors, None, images


def _format_html_tables_to_adoc(tree) -> None:
    """HTML <table> 태그들을 AsciiDoc 테이블 텍스트로 변환하여 구조와 데이터를 온전히 보존(RD24: Markdown을 쓰지 않는다).

    테이블 내 미디어 제거 허용 정책에 따라, 표 셀 내부의 이미지·아이콘·동영상 등 미디어 태그는 제거하고 순수 데이터와 텍스트만 보존한다.
    """
    for tbl in list(tree.xpath("//table")):
        # 테이블 내부 미디어 요소(img, svg, video, audio, iframe, canvas, picture 등) 제거 (tail 텍스트 보존)
        for media in list(tbl.xpath(".//img | .//svg | .//video | .//audio | .//iframe | .//canvas | .//picture")):
            parent = media.getparent()
            if parent is not None:
                if media.tail:
                    prev = media.getprevious()
                    if prev is not None:
                        prev.tail = (prev.tail or "") + media.tail
                    else:
                        parent.text = (parent.text or "") + media.tail
                parent.remove(media)

        rows: list[list[str]] = []
        caption_txt = ""
        caps = tbl.xpath(".//caption")
        if caps:
            caption_txt = " ".join(caps[0].text_content().split())

        for tr in tbl.xpath(".//tr"):
            cells = tr.xpath("./th | ./td")
            if not cells:
                continue
            row = [adoc_cell(c.text_content()) for c in cells]
            if any(row):
                rows.append(row)

        table = adoc_table(rows, caption_txt)
        if not table:
            if tbl.getparent() is not None:
                tbl.getparent().remove(tbl)
            continue

        md_table_text = "\n\n" + table + "\n\n"

        parent = tbl.getparent()
        if parent is not None:
            prev = tbl.getprevious()
            if prev is not None:
                prev.tail = (prev.tail or "") + md_table_text
            else:
                parent.text = (parent.text or "") + md_table_text
            parent.remove(tbl)


def _collect_images(tree, og_image: str | None) -> list[dict]:
    """본문 콘텐츠 이미지 후보를 휴리스틱으로 선별 — [{url, alt, caption}].

    명백한 장식/추적/UI 이미지(로고·아이콘·아바타·광고·1x1 픽셀·sprite) 및 테이블(표) 내부 미디어는 여기서 거르고, 최종 '이해에 도움 되는가'는 render_detail 의 LLM 큐레이션이 한 번 더 판단한다. 상대경로는 _extract_html 에서 이미 절대경로화됨. og:image 는 대표 이미지로 합류시킨다.
    """
    out: list[dict] = []
    seen: set[str] = set()

    def _consider(url: str, alt: str, caption: str, *, w=None, h=None,
                  cls: str = "") -> None:
        url = (url or "").strip()
        if not url or not url.startswith(("http://", "https://")):
            return  # data: URI·빈 src 제외(대개 인라인 아이콘)
        base = url.split("?", 1)[0]
        if base in seen:
            return
        # 치수 명시돼 있고 작으면(아이콘/썸네일) 제외
        for d in (w, h):
            try:
                if d is not None and int(str(d).rstrip("px")) < _IMG_MIN_DIM:
                    return
            except (ValueError, TypeError):
                pass
        if _IMG_NOISE_RE.search(base) or _IMG_NOISE_RE.search(cls):
            return
        seen.add(base)
        out.append({"url": url, "alt": (alt or "").strip()[:200],
                    "caption": (caption or "").strip()[:300]})

    # 테이블 내부 이미지는 본문 주요 콘텐츠 이미지 후보에서 제외
    for img in tree.xpath("//img[not(ancestor::table)]"):
        if len(out) >= _MAX_IMAGES:
            break
        # Prefer a real lazy-load URL when src is empty or a placeholder.
        raw_src = (img.get("src") or "").strip()
        src = ""
        if _is_placeholder_img_src(raw_src):
            for attr in ("data-lazy-src", "data-src", "data-original"):
                cand = (img.get(attr) or "").strip()
                if cand.lower().startswith(("http://", "https://")) and not _is_placeholder_img_src(cand):
                    src = cand
                    break
        if not src:
            src = (img.get("src") or img.get("data-src") or img.get("data-original")
                   or img.get("data-lazy-src") or "")
        # <figure><figcaption> 캡션 — 콘텐츠 이미지의 강한 신호이자 LLM 배치 단서.
        caption = ""
        fig = img.xpath("ancestor::figure[1]")
        if fig:
            fc = fig[0].xpath(".//figcaption")
            if fc:
                caption = " ".join(fc[0].text_content().split())
        _consider(src, img.get("alt", ""), caption,
                  w=img.get("width"), h=img.get("height"),
                  cls=f"{img.get('class', '')} {img.get('id', '')}")

    if og_image:
        _consider(og_image, "대표 이미지", "")
    return out[:_MAX_IMAGES]


# Limits of the scrapling step (curl-cffi). The guard checks each redirect hop; the body limit counts decoded bytes.
SCRAPLING_MAX_REDIRECTS = 10
SCRAPLING_TIMEOUT_SECONDS = 30.0


def _curl_get_guarded(url: str) -> tuple[int, dict[str, str], bytes, str]:
    """GET ``url`` with curl-cffi (browser TLS fingerprint and headers) under the private network guard.

    curl does not follow redirects: this function follows them and checks each hop (``http.check_url_safety`` policy). For each hop it resolves the host one time, checks all addresses, and pins curl to a checked address (``CURLOPT_RESOLVE``), so curl does not resolve the name again. The body stops at ``MAX_RESPONSE_BYTES`` decoded bytes; the whole fetch stops at ``SCRAPLING_TIMEOUT_SECONDS``. Returns ``(status, headers, body, final_url)``.
    """
    import ipaddress
    import time
    import urllib.parse

    from curl_cffi import CurlError, requests as curl_requests
    from curl_cffi.const import CurlOpt
    from curl_cffi.curl import CURL_WRITEFUNC_ERROR

    from .http import MAX_RESPONSE_BYTES, BlockedAddressError, ResponseTooLarge, _policy_from_settings, address_policy, system_resolver

    allow_private, allowlist = _policy_from_settings()
    check = address_policy(allow_private=allow_private, allowlist=allowlist)
    deadline = time.monotonic() + SCRAPLING_TIMEOUT_SECONDS
    current = url
    with curl_requests.Session(trust_env=False) as session:
        for _hop in range(SCRAPLING_MAX_REDIRECTS + 1):
            parts = urllib.parse.urlsplit(current)
            host = parts.hostname
            if parts.scheme not in ("http", "https") or not host:
                raise BlockedAddressError(f"SSRF policy violation: the URL {current!r} is not an http(s) URL with a host")
            port = parts.port or (443 if parts.scheme == "https" else 80)
            try:
                ipaddress.ip_address(host)
                is_literal = True
            except ValueError:
                is_literal = False
            resolve_host = ""
            if not is_literal:
                try:
                    resolve_host = host.encode("idna").decode("ascii")
                except UnicodeError as exc:
                    raise BlockedAddressError(f"SSRF policy violation: invalid IDN hostname {host!r}") from exc
            try:
                addresses = system_resolver(host)
            except (OSError, UnicodeError) as exc:
                raise FetchError(f"Failed to resolve host {host}: {exc}") from exc
            if not addresses:
                raise FetchError(f"No IP address resolved for {host}")
            check(host, addresses)
            pinned = addresses[0]
            # curl uses the punycode address for the host and does not resolve it again (no DNS rebinding).
            session.curl_options = {} if is_literal else {CurlOpt.RESOLVE: [f"{resolve_host}:{port}:{'[' + pinned + ']' if ':' in pinned else pinned}"]}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError(f"The scrapling fetch passed its deadline of {SCRAPLING_TIMEOUT_SECONDS} seconds")
            body = bytearray()
            too_large = False

            def _collect(chunk: bytes) -> int:
                nonlocal too_large
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    too_large = True
                    return CURL_WRITEFUNC_ERROR
                return len(chunk)

            try:
                response = session.get(current, impersonate="chrome", allow_redirects=False, timeout=remaining, referer="https://www.google.com/", content_callback=_collect)
            except CurlError as exc:
                if too_large:
                    raise ResponseTooLarge(f"Response too large: more than {MAX_RESPONSE_BYTES} bytes") from exc
                raise FetchError(f"HTTP request failed: {exc}") from exc
            headers = {str(k).lower(): str(v) for k, v in response.headers.items()}
            location = headers.get("location")
            if response.status_code in (301, 302, 303, 307, 308) and location:
                current = urllib.parse.urljoin(current, location)
                continue
            return response.status_code, headers, bytes(body), current
    raise FetchError(f"Too many redirects (more than {SCRAPLING_MAX_REDIRECTS}) for {url}")


def _decode_html(body: bytes, content_type: str) -> str:
    """The text of an HTML body: the charset of ``Content-Type``, else UTF-8 (bytes that do not decode are replaced)."""
    match = re.search(r"charset=[\"']?([A-Za-z0-9._:-]+)", content_type or "")
    if match:
        try:
            return body.decode(match.group(1), errors="replace")
        except LookupError:
            pass
    return body.decode("utf-8", errors="replace")


def _fetch_scrapling(
    url: str,
) -> tuple[str | None, str, list[str], dict[str, str], list[dict], bool]:
    """Scrapling step: curl-cffi with browser TLS fingerprint and headers (``impersonate="chrome"``), without a browser.

    정적 httpx UA 를 403 으로 막는 봇차단(예: openai.com)을, 브라우저 지문에 가까운 헤더/TLS 로 우회. raw HTML 은 _extract_html 로 동일하게 파싱 → title/본문/링크(확장 후보)/앵커/이미지 추출 일관성 유지. 미설치/실패 시 빈 결과. The private network guard checks each redirect hop (``_curl_get_guarded``); a refusal raises ``BlockedAddressError`` and stops the chain.
    """
    from .http import BlockedAddressError

    try:
        status, headers, body, _final_url = _curl_get_guarded(url)
        if status and status >= 400:
            return FetchScraplingResult(None, "", [], {}, [], False, {}, error=f"http {status}", http_status=int(status))

        ctype = headers.get("content-type", "").lower()
        cdisp = headers.get("content-disposition", "").lower()
        from .odt import is_odt_bytes

        if (
            "application/vnd.oasis.opendocument.text" in ctype
            or "application/x-vnd.oasis.opendocument.text" in ctype
            or ".odt" in cdisp
            or (body and is_odt_bytes(body))
            or url.lower().split("?", 1)[0].endswith(".odt")
        ):
            from .odt import extract_odt_bytes

            odt_res = extract_odt_bytes(
                body, url=url, fallback_title=url.split("/")[-1].split("?")[0]
            )
            title, text, links, anchors, _, images = odt_res[:6]
            parser_info = {"odt_parser_used": "odt"}
            return FetchScraplingResult(title, text, links, anchors, images, False, {}, parser_info=parser_info, doc_type="odt", http_status=int(status) if status else None)

        if (
            "application/pdf" in ctype
            or "application/x-pdf" in ctype
            or "application/vnd.pdf" in ctype
            or "application/acrobat" in ctype
            or "text/pdf" in ctype
            or ".pdf" in cdisp
            or (body and body.startswith(b"%PDF-"))
            or url.lower().split("?", 1)[0].endswith(".pdf")
        ):
            from .pdf import extract_pdf_bytes

            pdf_res = extract_pdf_bytes(
                body, url=url, fallback_title=url.split("/")[-1].split("?")[0]
            )
            title, text, links, anchors, _, images = pdf_res[:6]
            parser_info = {
                "pdf_parser_requested": getattr(pdf_res, "parser_requested", "pypdfium2"),
                "pdf_parser_used": getattr(pdf_res, "parser_used", "pypdfium2"),
                "pdf_parser_fallback": bool(getattr(pdf_res, "parser_fallback", False)),
                "pdf_encoding_flaw_detected": bool(getattr(pdf_res, "encoding_flaw_detected", False)),
                "pdf_encoding_flaws": list(getattr(pdf_res, "encoding_flaws", [])),
                "pdf_is_scanned": bool(getattr(pdf_res, "is_scanned", False)),
            }
            if getattr(pdf_res, "parser_fallback_reason", None):
                parser_info["pdf_parser_fallback_reason"] = getattr(pdf_res, "parser_fallback_reason")
            if getattr(pdf_res, "pdf_metadata", None):
                parser_info["pdf_metadata"] = getattr(pdf_res, "pdf_metadata")
            return FetchScraplingResult(title, text, links, anchors, images, True, {}, parser_info=parser_info, doc_type="pdf", http_status=int(status) if status else None)

        html = _decode_html(body, ctype)
        title, text, links, anchors, _, images = _extract_html(html, base_url=url)
        return FetchScraplingResult(title, text, links, anchors, images, False, {}, doc_type="web", http_status=int(status) if status else None)
    except BlockedAddressError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("Scrapling fetch failed for %s: %s: %s", url, type(exc).__name__, exc)
        return FetchScraplingResult(None, "", [], {}, [], False, {}, error=_classify_exception_code(exc))


# Chromium has no network of its own: every request goes to this proxy address, where nothing answers. Only requests that ``_BrowserRequestGuard`` fulfills reach the page.
_NO_NETWORK_PROXY = "http://127.0.0.1:1"
# Limits of one rendering: the decoded bytes of all requests of the page together.
BROWSER_MAX_TOTAL_BYTES = 100 * 1024 * 1024
# Request headers that the guard does not copy from Chromium (the guarded client sets them, or they belong to one connection).
_BROWSER_DROP_REQUEST_HEADERS = frozenset({"host", "content-length", "connection", "accept-encoding", "transfer-encoding", "keep-alive", "upgrade", "proxy-connection", "proxy-authorization"})
# Answer headers that the guard does not give to Chromium (the body is decoded and complete).
_BROWSER_DROP_RESPONSE_HEADERS = frozenset({"content-encoding", "content-length", "transfer-encoding", "connection", "keep-alive"})


class _BrowserRequestGuard:
    """The route handler of Chromium (``page.route("**/*")``): it fetches each request of the page with ``guarded_client`` and gives the answer to Chromium (``route.fulfill``).

    So each request of the page (the navigation, frames, scripts, XHR, images) gets the private network guard, DNS pinning, the redirect check on each hop, a decoded size limit (``MAX_RESPONSE_BYTES`` each, ``BROWSER_MAX_TOTAL_BYTES`` together), and the total deadline of the rendering. The guard follows redirects itself, because Chromium does not give the request of a redirect hop to the route handler. A request that the guard refuses is aborted; the guard keeps the refusal of a navigation of the main frame.
    """

    def __init__(self, *, allow_private: bool, allowlist: list[str], deadline_seconds: float) -> None:
        import time

        self.allow_private = allow_private
        self.allowlist = allowlist
        self.deadline_at = time.monotonic() + deadline_seconds
        self.total_bytes = 0
        self.refusal: Exception | None = None

    def __call__(self, route: Any, request: Any) -> None:
        import time

        import httpx

        from .http import MAX_RESPONSE_BYTES, BlockedAddressError, guarded_client

        url = str(request.url)
        remaining = self.deadline_at - time.monotonic()
        if not url.lower().startswith(("http://", "https://")) or remaining <= 0 or self.total_bytes >= BROWSER_MAX_TOTAL_BYTES:
            route.abort("blockedbyclient")
            return
        headers = {str(k): str(v) for k, v in (request.headers or {}).items() if str(k).lower() not in _BROWSER_DROP_REQUEST_HEADERS}
        try:
            with guarded_client(allow_private_networks=self.allow_private, private_network_allowlist=self.allowlist, follow_redirects=True, timeout=remaining, deadline_seconds=remaining, max_body_bytes=min(MAX_RESPONSE_BYTES, BROWSER_MAX_TOTAL_BYTES - self.total_bytes)) as client:
                response = client.request(str(request.method), url, headers=headers, content=request.post_data_buffer)
        except BlockedAddressError as exc:
            # A refused navigation of the main frame (the URL or a redirect hop of it) stops the chain; a refused subresource or frame is only aborted, as a browser does.
            if self.refusal is None and _is_main_navigation(request):
                self.refusal = exc
            route.abort("blockedbyclient")
            return
        except (FetchError, httpx.HTTPError):
            route.abort("failed")
            return
        body = response.content
        self.total_bytes += len(body)
        answer_headers = {k: v for k, v in response.headers.items() if k.lower() not in _BROWSER_DROP_RESPONSE_HEADERS}
        route.fulfill(status=response.status_code, headers=answer_headers, body=body)


def _is_main_navigation(request: Any) -> bool:
    try:
        return bool(request.is_navigation_request()) and request.frame.parent_frame is None
    except Exception:  # noqa: BLE001 - a request without a frame (for example of a worker) is not the navigation of the page
        return False


def render_html_cdp(
    url: str,
    *,
    wait_seconds: float = 2.5,
    click_tab_label: str | None = None,
    interaction_timeout_seconds: float = 12.0,
    post_click_wait_seconds: float = 1.5,
) -> str:
    """Return final HTML rendered by patchright and system Chromium.

    Handles only HTML acquisition so general web fallback and site-specific structure exploration share the same browser boundary. If ``click_tab_label`` is given, clicks the rendered ``role=tab`` element whose text matches it exactly, then returns the final DOM. Returns an empty string if the browser is missing or rendering fails; the caller decides the success or failure policy.

    Network boundary: Chromium sends every request through ``_NO_NETWORK_PROXY`` (nothing answers there; loopback is not bypassed), and the route handler ``_BrowserRequestGuard`` fetches each request with the guarded client and fulfills it. WebSocket and service workers cannot use the network; WebRTC uses only the (dead) proxy. TLS is checked by the guarded client, so Chromium needs no certificate flags. The URL gets the private network check before Chromium starts: a refusal raises ``BlockedAddressError``, as a refusal of a request of the page does after the rendering.
    """
    from .http import BlockedAddressError, ResponseTooLarge, _policy_from_settings, check_url_safety

    allow_private, allowlist = _policy_from_settings()
    check_url_safety(url, allow_private=allow_private, allowlist=allowlist)
    timeout_ms = max(30_000, int((wait_seconds + interaction_timeout_seconds + post_click_wait_seconds) * 1000))
    guard = _BrowserRequestGuard(allow_private=allow_private, allowlist=allowlist, deadline_seconds=timeout_ms / 1000)
    html = ""
    rendered_html: str | None = None
    try:
        from patchright.sync_api import sync_playwright

        launch_args = [
            # The api container runs with the default seccomp profile of Docker, which refuses the user namespaces that the Chromium sandbox needs; Playwright adds this flag also by default. The network boundary above does not depend on the sandbox.
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            f"--proxy-server={_NO_NETWORK_PROXY}",
            "--proxy-bypass-list=<-loopback>",
            "--dns-prefetch-disable",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--force-webrtc-ip-handling-policy",
        ]
        executable = _system_chromium_executable()
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=executable, args=launch_args) if executable else p.chromium.launch(headless=True, args=launch_args)
            context = None
            try:
                context = browser.new_context(
                    user_agent=BROWSER_USER_AGENT,
                    service_workers="block",
                    ignore_https_errors=False,
                )
                context.route("**/*", guard)
                page = context.new_page()
                page.route("**/*", guard)
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                if wait_seconds > 0:
                    page.wait_for_timeout(int(wait_seconds * 1000))
                if click_tab_label:
                    target = page.get_by_role("tab", name=click_tab_label, exact=True)
                    if target.count() == 0 and hasattr(target, "wait_for"):
                        try:
                            target.wait_for(
                                state="attached",
                                timeout=int(min(interaction_timeout_seconds, 4.0) * 1000),
                            )
                        except Exception:  # noqa: BLE001
                            pass
                    if target.count() > 0:
                        target.click(timeout=int(interaction_timeout_seconds * 1000))
                        if post_click_wait_seconds > 0:
                            page.wait_for_timeout(int(post_click_wait_seconds * 1000))
                rendered_html = page.content()
                if rendered_html is not None:
                    rendered_html = _select_cdp_frame_html(page, rendered_html, url)
            finally:
                if context is not None:
                    try:
                        context.close()
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    browser.close()
                except Exception:  # noqa: BLE001
                    pass
    except (BlockedAddressError, ResponseTooLarge):
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("CDP rendering failed for %s: %s: %s", url, type(exc).__name__, exc)
        _LAST_CDP_ERROR.set(_classify_exception_code(exc))
        rendered_html = None
    if guard.refusal is not None:
        raise guard.refusal
    if rendered_html is not None:
        rendered_bytes = len(rendered_html.encode("utf-8"))
        if rendered_bytes > BROWSER_MAX_TOTAL_BYTES:
            raise ResponseTooLarge(f"Rendered HTML too large: {rendered_bytes} > {BROWSER_MAX_TOTAL_BYTES} bytes")
        html = rendered_html
    return html


def _system_chromium_executable() -> str | None:
    """컨테이너 및 호스트 시스템의 Chromium 계열 브라우저를 찾는다."""
    for command in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        executable = shutil.which(command)
        if executable:
            return executable
    for candidate in (
        Path("/usr/bin/chromium"),
        Path("/usr/bin/chromium-browser"),
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _fetch_cdp(url: str) -> tuple[str | None, str, list[str], dict[str, str], list[dict]]:
    """Control system Chromium with patchright for real rendering (browser required).

    JS SPAs (hash routing, etc., e.g. uniclawbench.github.io) get only an empty shell from static/curl-cffi (no JS). As a last resort that requires real browser execution, this reuses ``patchright`` and the container/system Chromium binary. Returns an empty result if not installed or on failure (no next step in the chain -> thin-guard handles final failure).
    """
    from .http import BlockedAddressError

    token = _LAST_CDP_ERROR.set(None)
    try:
        html = render_html_cdp(url)
        cdp_err = _LAST_CDP_ERROR.get()
        if not html:
            return FetchCdpResult(None, "", [], {}, [], error=cdp_err or "empty_html")
        title, text, links, anchors, _, images = _extract_html(str(html), base_url=url)
        return FetchCdpResult(title, text, links, anchors, images)
    except BlockedAddressError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("CDP fetch failed for %s: %s: %s", url, type(exc).__name__, exc)
        return FetchCdpResult(None, "", [], {}, [], error=_classify_exception_code(exc))
    finally:
        _LAST_CDP_ERROR.reset(token)
