"""Discovery, validation, contrast checking, and composition for built-in UI styles."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Literal

DEFAULT_UI_STYLE = "default"
_PACKAGE_DIR = Path(__file__).resolve().parent.parent
_BASE_THEME_CSS = _PACKAGE_DIR / "static" / "css" / "theme.css"
_DEFAULT_STYLES_DIR = _PACKAGE_DIR / "static" / "css" / "styles"

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_CSS_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_HEADER_TAG_RE = re.compile(r"@style-(name|description|author|version)\b\s*:?\s*(.+)", re.IGNORECASE)
_CUSTOM_PROP_RE = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;{}]+)")
_HEX_SHORT_RE = re.compile(r"^#([0-9a-fA-F]{3})$")
_HEX_LONG_RE = re.compile(r"^#([0-9a-fA-F]{6})$")
_VAR_RE = re.compile(r"^var\(\s*(--[a-zA-Z0-9_-]+)(?:\s*,\s*(.+))?\)$", re.IGNORECASE)

_FORBIDDEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"</style", re.IGNORECASE), "Style CSS must not contain '</style'."),
    (re.compile(r"<script", re.IGNORECASE), "Style CSS must not contain '<script'."),
    (re.compile(r"@import\b", re.IGNORECASE), "Style CSS must not contain '@import'."),
    (re.compile(r"javascript\s*:", re.IGNORECASE), "Style CSS must not contain 'javascript:'."),
    (re.compile(r"expression\s*\(", re.IGNORECASE), "Style CSS must not contain 'expression('."),
    (re.compile(r"var\s*\(\s*--error\b", re.IGNORECASE), "Style CSS must not use 'var(--error)'."),
    (re.compile(r"color-mix\s*\(\s*in\s+oklch\b", re.IGNORECASE), "Style CSS must not use 'color-mix(in oklch'."),
)

_DARK_SELECTOR_RE = re.compile(r"""\[data-color-scheme\s*=\s*["']?dark["']?\]""", re.IGNORECASE)
_CONTRAST_PAIRS: tuple[tuple[str, str], ...] = (
    ("--fg", "--bg"),
    ("--fg", "--card-bg"),
    ("--fg", "--panel-bg"),
    ("--btn-fg", "--btn-bg"),
)
_MIN_WCAG_AA_RATIO = 4.5

StyleSource = Literal["builtin"]
# Cache override CSS ETags by resolved path -> (mtime_ns, size, etag_hex).
_OVERRIDE_ETAG_CACHE: dict[Path, tuple[int, int, str]] = {}

__all__ = [
    "DEFAULT_UI_STYLE",
    "StyleMetadata",
    "StyleSource",
    "active_style_etag",
    "check_style_contrast",
    "compose_style_css",
    "get_ui_style",
    "is_valid_ui_style_id",
    "list_ui_styles",
    "parse_style_metadata",
    "read_style_override_css",
    "style_override_etag",
    "validate_style_css",
]


@dataclass(frozen=True)
class StyleMetadata:
    """Metadata for one built-in UI style CSS file."""

    id: str
    name: str
    description: str
    author: str
    version: str
    path: Path
    source: StyleSource


def _default_style_metadata(base_theme_path: Path | None = None) -> StyleMetadata:
    return StyleMetadata(
        id=DEFAULT_UI_STYLE,
        name="Default",
        description="Built-in Claire Bible style.",
        author="Claire Bible",
        version="1",
        path=(base_theme_path or _BASE_THEME_CSS).resolve(),
        source="builtin",
    )


def parse_style_metadata(css_text: str, *, style_id: str, path: Path, source: StyleSource) -> StyleMetadata:
    """Parse ``@style-*`` header metadata from CSS comments."""
    fields: dict[str, str] = {}
    for match in _CSS_COMMENT_RE.finditer(css_text):
        block = match.group(0)[2:-2]
        for raw_line in block.splitlines():
            line = raw_line.strip().lstrip("*").strip()
            tag_match = _HEADER_TAG_RE.match(line)
            if not tag_match:
                continue
            key = tag_match.group(1).lower()
            value = tag_match.group(2).strip()
            if value and key not in fields:
                fields[key] = value
    return StyleMetadata(
        id=style_id,
        name=fields.get("name", style_id),
        description=fields.get("description", ""),
        author=fields.get("author", ""),
        version=fields.get("version", ""),
        path=path,
        source=source,
    )


def validate_style_css(css_text: str, *, slug: str | None = None) -> list[str]:
    """Validate style slug format and reject forbidden CSS or HTML constructs."""
    errors: list[str] = []
    if slug is not None and _SLUG_RE.match(slug) is None:
        errors.append(f"Invalid style slug {slug!r}. Use 1 to 48 lowercase letters, digits, hyphens, or underscores, starting with a letter or digit.")
    for pattern, message in _FORBIDDEN_PATTERNS:
        if pattern.search(css_text):
            errors.append(message)
    return errors


def _iter_top_level_rules(css_text: str) -> list[tuple[str, str]]:
    """Return top-level ``(selector, body)`` pairs from CSS text after comment removal."""
    cleaned = _CSS_COMMENT_RE.sub("", css_text)
    rules: list[tuple[str, str]] = []
    idx = 0
    length = len(cleaned)
    while idx < length:
        brace_open = cleaned.find("{", idx)
        if brace_open == -1:
            break
        selector = cleaned[idx:brace_open].strip()
        depth = 1
        pos = brace_open + 1
        while pos < length and depth > 0:
            ch = cleaned[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            pos += 1
        body = cleaned[brace_open + 1 : pos - 1] if depth == 0 else cleaned[brace_open + 1 :]
        if selector and not selector.startswith("@"):
            rules.append((selector, body))
        idx = pos
    return rules


def _extract_mode_tokens(css_text: str) -> tuple[dict[str, str], dict[str, str]]:
    """Extract custom property maps for top-level ``:root`` and ``[data-color-scheme="dark"]`` blocks."""
    light_tokens: dict[str, str] = {}
    dark_tokens: dict[str, str] = {}
    for selector_group, body in _iter_top_level_rules(css_text):
        props = {m.group(1).strip(): m.group(2).strip() for m in _CUSTOM_PROP_RE.finditer(body)}
        if not props:
            continue
        selectors = [part.strip() for part in selector_group.split(",") if part.strip()]
        is_light = any(":root" in sel and ":not(" not in sel.lower() for sel in selectors)
        is_dark = any(_DARK_SELECTOR_RE.search(sel) for sel in selectors)
        if is_light:
            light_tokens.update(props)
        if is_dark:
            dark_tokens.update(props)
    return light_tokens, dark_tokens


def _split_top_level_comma(text: str) -> tuple[str, str] | None:
    """Split a function argument string on the first top-level comma."""
    depth = 0
    for idx, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            return text[:idx].strip(), text[idx + 1 :].strip()
    return None


def _resolve_color_value(raw: str, tokens: Mapping[str, str], mode: Literal["light", "dark"], *, _allow_var: bool = True) -> str:
    """Resolve ``light-dark()`` and single-level ``var()`` references to a color string."""
    value = raw.strip()
    if value.lower().startswith("light-dark(") and value.endswith(")"):
        inner = value[len("light-dark(") : -1]
        parts = _split_top_level_comma(inner)
        if parts is not None:
            value = parts[0] if mode == "light" else parts[1]
    if _allow_var:
        var_match = _VAR_RE.match(value)
        if var_match is not None:
            ref_name = var_match.group(1)
            fallback = var_match.group(2)
            if ref_name in tokens:
                return _resolve_color_value(tokens[ref_name], tokens, mode, _allow_var=False)
            if fallback is not None:
                return _resolve_color_value(fallback, tokens, mode, _allow_var=False)
    return value.strip()


def _parse_hex_rgb(color: str) -> tuple[int, int, int] | None:
    """Parse ``#rgb`` or ``#rrggbb`` into an RGB tuple."""
    short = _HEX_SHORT_RE.match(color)
    if short:
        digits = short.group(1)
        return (int(digits[0] * 2, 16), int(digits[1] * 2, 16), int(digits[2] * 2, 16))
    long = _HEX_LONG_RE.match(color)
    if long:
        digits = long.group(1)
        return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))
    return None


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    """Compute WCAG 2.1 relative luminance for an sRGB tuple."""
    channels = []
    for channel in rgb:
        srgb = channel / 255.0
        channels.append(srgb / 12.92 if srgb <= 0.04045 else ((srgb + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    """Compute WCAG 2.1 contrast ratio between two sRGB tuples."""
    lum_a = _relative_luminance(fg)
    lum_b = _relative_luminance(bg)
    lighter = max(lum_a, lum_b)
    darker = min(lum_a, lum_b)
    return (lighter + 0.05) / (darker + 0.05)


def check_style_contrast(css_text: str, *, base_css_text: str | None = None) -> list[str]:
    """Check WCAG 2.1 AA contrast for core foreground/background token pairs in light and dark modes."""
    base_css = _BASE_THEME_CSS.read_text(encoding="utf-8") if base_css_text is None else base_css_text
    base_light, base_dark = _extract_mode_tokens(base_css)
    style_light, style_dark = _extract_mode_tokens(css_text)

    mode_tokens: dict[Literal["light", "dark"], dict[str, str]] = {
        "light": {**base_light, **style_light},
        # Match actual CSS cascade when style overrides load after theme.css.
        "dark": {**base_light, **base_dark, **style_light, **style_dark},
    }

    violations: list[str] = []
    for mode in ("light", "dark"):
        tokens = mode_tokens[mode]
        for fg_token, bg_token in _CONTRAST_PAIRS:
            raw_fg = tokens.get(fg_token)
            raw_bg = tokens.get(bg_token)
            if raw_fg is None or raw_bg is None:
                violations.append(f"[{mode}] Missing required token pair {fg_token} / {bg_token}.")
                continue
            fg_resolved = _resolve_color_value(raw_fg, tokens, mode)
            bg_resolved = _resolve_color_value(raw_bg, tokens, mode)
            fg_rgb = _parse_hex_rgb(fg_resolved)
            bg_rgb = _parse_hex_rgb(bg_resolved)
            if fg_rgb is None or bg_rgb is None:
                violations.append(f"[{mode}] Unsupported color value for {fg_token} ({fg_resolved!r}) on {bg_token} ({bg_resolved!r}).")
                continue
            ratio = _contrast_ratio(fg_rgb, bg_rgb)
            if ratio < _MIN_WCAG_AA_RATIO:
                violations.append(f"[{mode}] Low contrast {ratio:.2f}:1 for {fg_token} ({fg_resolved}) on {bg_token} ({bg_resolved}); requires >= {_MIN_WCAG_AA_RATIO:.1f}:1.")
    return violations


def _scan_styles_dir(directory: Path) -> list[StyleMetadata]:
    if not directory.is_dir():
        return []
    root_resolved = directory.resolve()
    discovered: list[StyleMetadata] = []
    for entry in sorted(directory.iterdir(), key=lambda p: p.name):
        if entry.suffix.lower() != ".css" or entry.name.startswith("_"):
            continue
        slug = entry.stem
        if slug == DEFAULT_UI_STYLE or _SLUG_RE.match(slug) is None:
            continue
        resolved = entry.resolve()
        if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
            continue
        css_text = resolved.read_text(encoding="utf-8")
        discovered.append(parse_style_metadata(css_text, style_id=slug, path=resolved, source="builtin"))
    return discovered


def list_ui_styles(styles_dir: Path | None = None) -> list[StyleMetadata]:
    """List the built-in default style and valid style CSS files from the built-in styles directory."""
    builtin_dir = _DEFAULT_STYLES_DIR if styles_dir is None else styles_dir
    by_id: dict[str, StyleMetadata] = {DEFAULT_UI_STYLE: _default_style_metadata()}
    for meta in _scan_styles_dir(builtin_dir):
        by_id[meta.id] = meta
    return list(by_id.values())


def get_ui_style(style_id: str, *, styles_dir: Path | None = None) -> StyleMetadata | None:
    """Return metadata for a built-in UI style ID, or None if invalid or not found."""
    if not isinstance(style_id, str):
        return None
    if style_id == DEFAULT_UI_STYLE:
        return _default_style_metadata()
    if _SLUG_RE.match(style_id) is None:
        return None
    builtin_dir = _DEFAULT_STYLES_DIR if styles_dir is None else styles_dir
    if not builtin_dir.is_dir():
        return None
    root_resolved = builtin_dir.resolve()
    candidate = builtin_dir / f"{style_id}.css"
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root_resolved) or not resolved.is_file():
        return None
    css_text = resolved.read_text(encoding="utf-8")
    return parse_style_metadata(css_text, style_id=style_id, path=resolved, source="builtin")


def is_valid_ui_style_id(style_id: str, *, styles_dir: Path | None = None) -> bool:
    """Return True when ``style_id`` is ``default`` or an installed built-in style slug."""
    return get_ui_style(style_id, styles_dir=styles_dir) is not None


def read_style_override_css(style_id: str, *, styles_dir: Path | None = None) -> str:
    """Return override CSS text for ``style_id``, or ``""`` for ``default``. Raises ``ValueError`` for invalid or unknown style IDs."""
    if not isinstance(style_id, str):
        raise ValueError(f"Invalid UI style slug: {style_id!r}")
    if style_id == DEFAULT_UI_STYLE:
        return ""
    if _SLUG_RE.match(style_id) is None:
        raise ValueError(f"Invalid UI style slug: {style_id!r}")
    meta = get_ui_style(style_id, styles_dir=styles_dir)
    if meta is None:
        raise ValueError(f"Unknown UI style: {style_id!r}")
    css_text = meta.path.read_text(encoding="utf-8")
    errors = validate_style_css(css_text, slug=meta.id)
    if errors:
        raise ValueError(f"Invalid UI style {meta.id!r}: {'; '.join(errors)}")
    return css_text


def style_override_etag(style_id: str, *, styles_dir: Path | None = None) -> str:
    """Return ``""`` for ``default``, or the 20-char SHA-256 hex prefix of the validated override CSS bytes."""
    if not isinstance(style_id, str):
        raise ValueError(f"Invalid UI style slug: {style_id!r}")
    if style_id == DEFAULT_UI_STYLE:
        return ""
    meta = get_ui_style(style_id, styles_dir=styles_dir)
    if meta is None:
        if _SLUG_RE.match(style_id) is None:
            raise ValueError(f"Invalid UI style slug: {style_id!r}")
        raise ValueError(f"Unknown UI style: {style_id!r}")
    stat = meta.path.stat()
    cached = _OVERRIDE_ETAG_CACHE.get(meta.path)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    css_text = meta.path.read_text(encoding="utf-8")
    errors = validate_style_css(css_text, slug=meta.id)
    if errors:
        raise ValueError(f"Invalid UI style {meta.id!r}: {'; '.join(errors)}")
    digest = hashlib.sha256(css_text.encode("utf-8")).hexdigest()[:20]
    _OVERRIDE_ETAG_CACHE[meta.path] = (stat.st_mtime_ns, stat.st_size, digest)
    return digest


def compose_style_css(style_id: str = DEFAULT_UI_STYLE, *, base_theme_path: Path | None = None, styles_dir: Path | None = None) -> str:
    """Return base ``theme.css`` verbatim for ``default``, or with the specified style overrides appended."""
    base_path = _BASE_THEME_CSS if base_theme_path is None else base_theme_path
    base_css = base_path.read_text(encoding="utf-8")
    override_css = read_style_override_css(style_id, styles_dir=styles_dir)
    if style_id == DEFAULT_UI_STYLE or not override_css:
        return base_css
    return f"{base_css}\n/* Active UI Style: {style_id} */\n{override_css}"


def active_style_etag(style_id: str = DEFAULT_UI_STYLE, *, base_theme_path: Path | None = None, styles_dir: Path | None = None) -> str:
    """Return the quoted SHA-256 hex digest prefix ETag for the composed style CSS."""
    css_bytes = compose_style_css(style_id, base_theme_path=base_theme_path, styles_dir=styles_dir).encode("utf-8")
    return f'"{hashlib.sha256(css_bytes).hexdigest()[:20]}"'
