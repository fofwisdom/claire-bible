"""Asciidoctor reveal.js compiler process wrapper.

Executes asciidoctor with revealjs backend using stdin pipe, concurrency limiting,
timeouts, and in-flight request deduplication.
"""

from __future__ import annotations

import asyncio
import functools
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import nh3

from .preprocessor import validate_presentation_style


_SEMAPHORE = asyncio.Semaphore(2)
_IN_FLIGHT: dict[str, asyncio.Future[Path]] = {}
_IN_FLIGHT_LOCK = asyncio.Lock()

_LOCKED_ASCIIDOCTOR_ATTRIBUTES: tuple[str, ...] = (
    "revealjsdir=/static/vendor/reveal.js",
    "customcss=/static/css/reveal-claire.css",
    "allow-uri-read!",
    "docinfo!",
    "docinfosubs!",
    "stem!",
    "stylesheet!",
    "highlightjsdir!",
    "revealjs_plugins!",
    "revealjs_plugins_configuration!",
    "revealjs_customtheme!",
    "revealjs_autoslide!",
    "revealjs_width=1280",
    "revealjs_height=720",
    "revealjs_margin=0.04",
    "revealjs_center=false",
    "revealjs_pdfseparatefragments=false",
    "revealjs_pdfmaxpagesperslide=1",
)

_ALLOWED_SLIDE_TAGS: frozenset[str] = frozenset({
    "section", "div", "span", "p", "br", "hr",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "dl", "dt", "dd",
    "pre", "code", "blockquote",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "colgroup", "col", "caption",
    "figure", "figcaption", "img", "a",
    "strong", "em", "b", "i", "u", "s", "del", "ins", "sub", "sup", "mark", "small", "abbr", "cite", "kbd", "q",
    "audio", "video", "source", "aside",
})
_CLEAN_CONTENT_SLIDE_TAGS: frozenset[str] = frozenset({
    "script", "style", "iframe", "object", "embed", "svg", "math",
})
_ALLOWED_SLIDE_ATTRIBUTES: dict[str, set[str]] = {
    tag: set(attrs)
    for tag, attrs in nh3.ALLOWED_ATTRIBUTES.items()
    if tag in _ALLOWED_SLIDE_TAGS
}
_ALLOWED_SLIDE_ATTRIBUTES["*"] = {"class", "id", "title", "role", "aria-label", "aria-hidden", "lang", "dir"}
_ALLOWED_SLIDE_ATTRIBUTES["a"] = set(_ALLOWED_SLIDE_ATTRIBUTES.get("a", set())) | {"target"}
_ALLOWED_SLIDE_ATTRIBUTES["img"] = set(_ALLOWED_SLIDE_ATTRIBUTES.get("img", set())) | {"loading", "decoding"}
_ALLOWED_SLIDE_ATTRIBUTES["ol"] = set(_ALLOWED_SLIDE_ATTRIBUTES.get("ol", set())) | {"type", "reversed"}
_ALLOWED_SLIDE_ATTRIBUTES["li"] = {"value"}
_ALLOWED_SLIDE_ATTRIBUTES["audio"] = {"src", "controls", "preload", "loop", "muted"}
_ALLOWED_SLIDE_ATTRIBUTES["video"] = {"src", "controls", "preload", "loop", "muted", "poster", "width", "height", "playsinline"}
_ALLOWED_SLIDE_ATTRIBUTES["source"] = {"src", "type", "media"}

_SLIDES_DIV_OPEN_RE = re.compile(
    r"""<div\b[^>]*\bclass\s*=\s*(?:"[^"]*\bslides\b[^"]*"|'[^']*\bslides\b[^']*')[^>]*>""",
    re.IGNORECASE,
)
_SLIDES_SCAN_RE = re.compile(
    r"<!--.*?-->|<script\b[^>]*>.*?</script>|<style\b[^>]*>.*?</style>|<(/?)div\b[^>]*>",
    re.IGNORECASE | re.DOTALL,
)


def _find_slides_region(html: str) -> tuple[int, int] | None:
    """Return ``(open_end, close_start)`` for the ``<div class="slides">...</div>`` content region, or ``None`` if absent."""
    lowered = html.lower()
    body_idx = lowered.find("<body")
    search_from = body_idx if body_idx >= 0 else 0
    open_match = _SLIDES_DIV_OPEN_RE.search(html, search_from)
    if open_match is None:
        return None
    open_end = open_match.end()
    depth = 1
    close_start: int | None = None
    for token in _SLIDES_SCAN_RE.finditer(html, open_end):
        slash = token.group(1)
        if slash is None:
            continue
        if slash == "/":
            depth -= 1
            if depth == 0:
                close_start = token.start()
                break
        else:
            depth += 1
    last_section_idx = lowered.rfind("</section>")
    if close_start is None or (last_section_idx >= 0 and close_start < last_section_idx):
        # Unbalanced </div> inside slides or breakout attempt: extend through the last </section> (or </body>).
        if last_section_idx >= open_end:
            after_last_section = last_section_idx + len("</section>")
            next_div_close = re.search(r"</div>", html[after_last_section:], re.IGNORECASE)
            close_start = after_last_section + next_div_close.start() if next_div_close else after_last_section
        else:
            tail_body = lowered.rfind("</body>")
            close_start = tail_body if tail_body >= open_end else len(html)
    return open_end, close_start


def sanitize_compiled_deck_slides(html: str) -> str:
    """Sanitize only the compiled slide contents inside ``<div class="slides">...</div>`` with ``nh3``."""
    region = _find_slides_region(html)
    if region is None:
        return html
    open_end, close_start = region
    cleaned = nh3.clean(
        html[open_end:close_start],
        tags=_ALLOWED_SLIDE_TAGS,
        clean_content_tags=_CLEAN_CONTENT_SLIDE_TAGS,
        attributes=_ALLOWED_SLIDE_ATTRIBUTES,
        generic_attribute_prefixes={"data-"},
        url_schemes={"http", "https"},
    )
    return f"{html[:open_end]}{cleaned}{html[close_start:]}"


@functools.lru_cache(maxsize=8)
def _is_runnable_asciidoctor(cmd: tuple[str, ...]) -> bool:
    """Verify that the candidate command runs on this host with the revealjs backend."""
    if not cmd or "/windowsapps/" in cmd[0].replace("\\", "/").lower():
        return False
    try:
        proc = subprocess.run([*cmd, "-S", "secure", "-o", "-", "-"], input=b"= Probe\n", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def find_asciidoctor_executable() -> list[str] | None:
    """Find available asciidoctor executable with revealjs backend."""
    # 1. Direct asciidoctor-revealjs CLI
    cli = shutil.which("asciidoctor-revealjs")
    if cli:
        cmd = (cli,)
        if _is_runnable_asciidoctor(cmd):
            return list(cmd)

    # 2. General asciidoctor with gem
    asc = shutil.which("asciidoctor")
    if asc:
        cmd = (asc, "-r", "asciidoctor-revealjs", "-b", "revealjs")
        if _is_runnable_asciidoctor(cmd):
            return list(cmd)

    # 3. Known Homebrew / Linuxbrew / host paths
    candidates = [
        "/home/linuxbrew/.linuxbrew/bin/asciidoctor",
        "/usr/local/bin/asciidoctor",
        "/usr/bin/asciidoctor",
    ]
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            cmd = (c, "-r", "asciidoctor-revealjs", "-b", "revealjs")
            if _is_runnable_asciidoctor(cmd):
                return list(cmd)

    return None


async def compile_presentation_html(
    adoc_content: str,
    output_path: Path,
    *,
    timeout_sec: float = 30.0,
    doc_id: str | None = None,
    theme: str | None = None,
    transition: str | None = None,
) -> tuple[Path, int]:
    """Compile AsciiDoc string to reveal.js HTML presentation file.

    Returns:
        (output_path, compile_duration_ms)
    """
    if theme is not None or transition is not None:
        validate_presentation_style(theme if theme is not None else "night", transition if transition is not None else "slide")

    key = doc_id or str(output_path)

    # In-flight deduplication
    async with _IN_FLIGHT_LOCK:
        if key in _IN_FLIGHT:
            future = _IN_FLIGHT[key]
            # Wait for the in-flight compilation to complete
            path = await future
            return path, 0
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        _IN_FLIGHT[key] = future

    try:
        duration_ms = await _do_compile(
            adoc_content,
            output_path,
            timeout_sec=timeout_sec,
            theme=theme,
            transition=transition,
        )
        future.set_result(output_path)
        return output_path, duration_ms
    except Exception as exc:
        future.set_exception(exc)
        raise
    finally:
        async with _IN_FLIGHT_LOCK:
            _IN_FLIGHT.pop(key, None)


async def _do_compile(
    adoc_content: str,
    output_path: Path,
    *,
    timeout_sec: float = 30.0,
    theme: str | None = None,
    transition: str | None = None,
) -> int:
    if theme is not None or transition is not None:
        validate_presentation_style(theme if theme is not None else "night", transition if transition is not None else "slide")

    cmd_base = find_asciidoctor_executable()
    if not cmd_base:
        raise RuntimeError("asciidoctor-revealjs executable not found in system")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_output = output_path.with_suffix(".tmp")

    attr_args: list[str] = []
    for attr in _LOCKED_ASCIIDOCTOR_ATTRIBUTES:
        attr_args.extend(["-a", attr])
    if theme is not None:
        attr_args.extend(["-a", f"revealjs_theme={theme}"])
    if transition is not None:
        attr_args.extend(["-a", f"revealjs_transition={transition}"])

    cmd = (
        list(cmd_base)
        + ["-S", "secure"]
        + attr_args
        + ["-o", str(temp_output), "-"]
    )

    safe_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": os.environ.get("HOME", "/tmp"),
        "TMPDIR": tempfile.gettempdir(),
    }
    for k in ("GEM_HOME", "GEM_PATH", "RUBYLIB"):
        if k in os.environ:
            safe_env[k] = os.environ[k]

    async with _SEMAPHORE:
        start_time = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=tempfile.gettempdir(),
            env=safe_env,
        )

        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=adoc_content.encode("utf-8")),
                timeout=timeout_sec,
            )
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            if temp_output.exists():
                temp_output.unlink(missing_ok=True)
            raise TimeoutError(f"asciidoctor compilation timed out after {timeout_sec}s")

        duration_ms = int((time.monotonic() - start_time) * 1000)

        if proc.returncode != 0:
            if temp_output.exists():
                temp_output.unlink(missing_ok=True)
            err_msg = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"asciidoctor compilation failed (exit {proc.returncode}): {err_msg}")

        # Sanitize compiled slides and inject Claire Bible HUD toolbar into generated HTML
        from .hud import inject_hud_toolbar

        try:
            raw_html = temp_output.read_text(encoding="utf-8")
            sanitized_html = sanitize_compiled_deck_slides(raw_html)
            injected = inject_hud_toolbar(sanitized_html)
            temp_output.write_text(injected, encoding="utf-8")
        except Exception:
            if temp_output.exists():
                temp_output.unlink(missing_ok=True)
            raise

        # Atomic move to final output path
        temp_output.replace(output_path)
        return duration_ms
