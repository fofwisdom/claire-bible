"""Sanitized, prose-free DOM outline builder for failure diagnostics (AED9).

The outline exposes only structural HTML metadata (sanitized tag/id/class skeletons, iframe origin/path/query-key metadata, script markers, meta keys, table/image flags, and lazy-load attribute names). It emits zero raw prose, text nodes, HTML comments, title text, alt text, data attribute values, script body text, or query parameter values.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

_SAFE_TAG_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")
_SAFE_META_KEY_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,48}$")
_SAFE_SCRIPT_TYPE_RE = re.compile(r"^[A-Za-z0-9_./+-]{1,48}$")
_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,128}$")
_SAFE_PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,48}$")
_SKIP_TAGS = frozenset({"script", "style", "noscript", "svg"})
_MAX_CLASSES_PER_NODE = 4
_MAX_PATH_SEGMENTS = 8
_KNOWN_LAZY_IMG_ATTRS = frozenset({
    "data-lazy-src",
    "data-src",
    "data-original",
    "data-original-src",
    "data-lazy",
    "data-linkdata",
    "data-srcset",
    "data-lazy-srcset",
    "data-url",
    "data-hi-res-src",
    "data-actualsrc",
})


def _empty_outline() -> dict[str, Any]:
    return {
        "tag_outline": "",
        "iframes": [],
        "script_markers": [],
        "meta_properties": [],
        "has_tables": False,
        "img_count": 0,
        "lazy_img_attr_names": [],
    }


def _sanitize_ident(value: str | None) -> str | None:
    s = (value or "").strip()
    if s and _SAFE_IDENT_RE.fullmatch(s):
        return s
    return None


def _sanitize_url_parts(raw_src: str, base_url: str | None) -> tuple[str | None, str | None, list[str]]:
    src = (raw_src or "").strip()
    if not src:
        return None, None, []
    resolved = urllib.parse.urljoin(base_url, src) if base_url else src
    try:
        parts = urllib.parse.urlsplit(resolved)
    except ValueError:
        return None, None, []
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return None, None, []
    host = (parts.hostname or "").lower()
    if not host or not _SAFE_HOST_RE.fullmatch(host):
        src_origin = None
    else:
        try:
            port = parts.port
        except ValueError:
            port = None
        if port is not None and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
            src_origin = f"{scheme}://{host}:{port}"
        else:
            src_origin = f"{scheme}://{host}"

    raw_segments = parts.path.split("/")
    safe_segments: list[str] = []
    for seg in raw_segments:
        if not seg:
            continue
        safe_segments.append(seg if _SAFE_PATH_SEGMENT_RE.fullmatch(seg) else "*")
        if len(safe_segments) >= _MAX_PATH_SEGMENTS:
            break
    src_path = "/" + "/".join(safe_segments) if safe_segments else "/"

    query_keys: set[str] = set()
    for key, _val in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        safe_key = _sanitize_ident(key)
        if safe_key:
            query_keys.add(safe_key)
    return src_origin, src_path, sorted(query_keys)


def _node_signature(el: Any) -> str | None:
    tag = getattr(el, "tag", None)
    if not isinstance(tag, str):
        return None
    tag_name = tag.lower()
    if tag_name in _SKIP_TAGS or not _SAFE_TAG_RE.fullmatch(tag_name):
        return None
    parts = [tag_name]
    safe_id = _sanitize_ident(el.get("id"))
    if safe_id:
        parts.append(f"#{safe_id}")
    classes_raw = (el.get("class") or "").split()
    kept_classes: list[str] = []
    for tok in classes_raw:
        safe_tok = _sanitize_ident(tok)
        if safe_tok:
            kept_classes.append(safe_tok)
            if len(kept_classes) >= _MAX_CLASSES_PER_NODE:
                break
    for tok in kept_classes:
        parts.append(f".{tok}")
    return "".join(parts)


def _build_tag_outline(root: Any, *, max_chars: int, max_depth: int, max_children_per_node: int) -> str:
    if max_chars <= 0 or max_depth < 0 or max_children_per_node <= 0:
        return ""
    lines: list[str] = []
    used_chars = 0
    truncated = False

    def _emit(line: str) -> bool:
        nonlocal used_chars, truncated
        add_len = len(line) + (1 if lines else 0)
        if used_chars + add_len > max_chars:
            truncated = True
            return False
        lines.append(line)
        used_chars += add_len
        return True

    def _walk(node: Any, depth: int) -> None:
        if truncated or depth >= max_depth:
            return
        groups: list[tuple[str, Any, int]] = []
        for child in node:
            sig = _node_signature(child)
            if sig is None:
                continue
            if groups and groups[-1][0] == sig:
                prev_sig, prev_el, prev_count = groups[-1]
                groups[-1] = (prev_sig, prev_el, prev_count + 1)
            else:
                if len(groups) >= max_children_per_node:
                    break
                groups.append((sig, child, 1))

        indent = "  " * (depth + 1)
        for sig, rep_el, count in groups:
            if truncated:
                return
            suffix = f" ×{count}" if count > 1 else ""
            if not _emit(f"{indent}{sig}{suffix}"):
                return
            _walk(rep_el, depth + 1)

    root_sig = _node_signature(root)
    if root_sig is not None:
        if not _emit(root_sig):
            return root_sig[:max_chars]
    _walk(root, 0)
    return "\n".join(lines)[:max_chars]


def build_sanitized_dom_outline(
    html: str,
    *,
    base_url: str | None = None,
    max_chars: int = 4096,
    max_depth: int = 6,
    max_children_per_node: int = 12,
) -> dict[str, Any]:
    """Build a prose-free structural DOM outline from HTML.

    Only emits sanitized structural identifiers, iframe origins/paths/query keys, script id/type markers, meta property/name keys, table presence, image count, and known lazy-load attribute names.
    """
    from lxml import html as lh

    if not html or not html.strip():
        return _empty_outline()
    try:
        tree = lh.fromstring(html)
    except Exception:  # noqa: BLE001
        return _empty_outline()

    body_nodes = tree.xpath("//body")
    outline_root = body_nodes[0] if body_nodes else tree
    tag_outline = _build_tag_outline(
        outline_root,
        max_chars=max_chars,
        max_depth=max_depth,
        max_children_per_node=max_children_per_node,
    )

    iframes: list[dict[str, Any]] = []
    for iframe in tree.xpath("//iframe"):
        src_origin, src_path, query_keys = _sanitize_url_parts(iframe.get("src") or "", base_url)
        iframes.append({
            "id": _sanitize_ident(iframe.get("id")),
            "name": _sanitize_ident(iframe.get("name")),
            "src_origin": src_origin,
            "src_path": src_path,
            "query_keys": query_keys,
        })

    script_markers: set[str] = set()
    for script in tree.xpath("//script"):
        safe_id = _sanitize_ident(script.get("id"))
        if safe_id:
            script_markers.add(safe_id)
        raw_type = (script.get("type") or "").strip().split(";", 1)[0].strip()
        if raw_type and _SAFE_SCRIPT_TYPE_RE.fullmatch(raw_type):
            script_markers.add(raw_type)

    meta_properties: set[str] = set()
    for meta in tree.xpath("//meta"):
        for attr in ("property", "name"):
            raw_key = (meta.get(attr) or "").strip()
            if raw_key and _SAFE_META_KEY_RE.fullmatch(raw_key):
                meta_properties.add(raw_key)

    has_tables = bool(tree.xpath("//table"))
    img_nodes = tree.xpath("//img")
    lazy_attrs: set[str] = set()
    for img in img_nodes:
        for attr_name in img.attrib:
            low_name = str(attr_name).lower()
            if low_name in _KNOWN_LAZY_IMG_ATTRS:
                lazy_attrs.add(low_name)

    return {
        "tag_outline": tag_outline,
        "iframes": iframes,
        "script_markers": sorted(script_markers),
        "meta_properties": sorted(meta_properties),
        "has_tables": has_tables,
        "img_count": len(img_nodes),
        "lazy_img_attr_names": sorted(lazy_attrs),
    }


def probe_sanitized_dom_outline(url: str) -> dict[str, Any] | None:
    """Fetch ``url`` with a bounded static HTTP client and return a sanitized DOM outline.

    Does not trigger CDP or any browser fallback. Re-raises ``BlockedAddressError`` so callers never hide SSRF policy refusals. Returns ``None`` on HTTP errors, non-HTML responses, or other fetch failures.
    """
    from .fetchers.base import FetchError
    from .fetchers.http import BlockedAddressError, SafeHttpClient

    try:
        client = SafeHttpClient(timeout=10, max_size=2 * 1024 * 1024)
        resp = client.get(url)
    except BlockedAddressError:
        raise
    except FetchError:
        return None
    except Exception:  # noqa: BLE001
        return None

    if resp.status_code >= 400:
        return None
    ctype = resp.headers.get("content-type", "").lower()
    if ctype and "html" not in ctype and "xhtml" not in ctype and "xml" not in ctype:
        return None
    return build_sanitized_dom_outline(resp.text, base_url=str(resp.url or url))
