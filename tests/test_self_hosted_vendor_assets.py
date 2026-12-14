"""DOMPurify and KaTeX come from `src/bible/static/vendor/`, not from a CDN, and the main CSP allows no CDN script and no `eval` (security review 2026-12-14, XSS-4)."""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

import pytest

from claire.api.security import _build_content_security_policy

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "bible" / "static"
TEMPLATES = [
    ROOT / "src" / "bible" / "templates" / "index.html",
    ROOT / "src" / "bible" / "templates" / "share.html",
    ROOT / "src" / "bible" / "templates" / "syndication.html",
    ROOT / "src" / "claire" / "api" / "templates" / "private_profile.html",
]
_VENDOR_TAG_RE = re.compile(r'(?:src|href)="(/static/vendor/[^"]+)" integrity="(sha384-[^"]+)"')


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_templates_load_no_cdn_script(template: Path) -> None:
    text = template.read_text(encoding="utf-8")
    assert "unpkg.com" not in text
    assert "cdn.jsdelivr.net" not in text


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_vendor_integrity_matches_the_file(template: Path) -> None:
    tags = _VENDOR_TAG_RE.findall(template.read_text(encoding="utf-8"))
    assert tags, template
    for path, integrity in tags:
        data = (STATIC / path.removeprefix("/static/")).read_bytes()
        assert integrity == "sha384-" + base64.b64encode(hashlib.sha384(data).digest()).decode("ascii"), path


def test_private_profile_loads_dompurify() -> None:
    text = (ROOT / "src" / "claire" / "api" / "templates" / "private_profile.html").read_text(encoding="utf-8")
    assert text.index("/static/vendor/dompurify/purify.min.js") < text.index("/static/js/user_home_ap.js")


def test_vendor_files_keep_their_licenses() -> None:
    assert (STATIC / "vendor" / "dompurify" / "LICENSE").is_file()
    assert (STATIC / "vendor" / "katex" / "LICENSE").is_file()
    css = (STATIC / "vendor" / "katex" / "katex.min.css").read_text(encoding="utf-8")
    for font in set(re.findall(r"url\((fonts/[^)]+\.woff2)\)", css)):
        assert (STATIC / "vendor" / "katex" / font).is_file(), font


def test_main_csp_has_no_cdn_and_no_eval() -> None:
    for csp in (_build_content_security_policy(), _build_content_security_policy("G-TEST", usercontent_origin="https://uc.example", media_origin="https://media.example")):
        assert "unpkg.com" not in csp
        assert "'unsafe-eval'" not in csp
        script_src = next(part for part in csp.split("; ") if part.startswith("script-src "))
        assert script_src.startswith("script-src 'self' 'unsafe-inline'")
