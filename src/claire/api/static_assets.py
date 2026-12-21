"""The static file handler of the web UI: the files of the static directory and the page bundles.

A page bundle (``bible.web.pages.BUNDLE_ASSETS``) is the CSS or the JS of one page as one answer. Its name has a hash of its content, thus a given address always gives the same bytes: the answer permits a browser to keep it for one year without a new request (``immutable``). After a new release the page names a new address.

Each other static file has an address without a version. For such a file the handler adds nothing: the browser decides with ``ETag`` and ``Last-Modified``, as before.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import os

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

BUNDLE_DIR = "bundle"
BUNDLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
THEME_CSS_PATH = "css/theme.css"
STYLE_OVERRIDE_PREFIX = "css/styles/"
THEME_CSS_CACHE_CONTROL = "public, max-age=0, must-revalidate"
THEME_CSS_MEDIA_TYPE = "text/css; charset=utf-8"


def _if_none_match_matches(scope: Scope, etag: str) -> bool:
    """Return True when the request ``If-None-Match`` header matches ``etag``."""
    raw_values = [value.decode("latin-1") for name, value in scope.get("headers", ()) if name.lower() == b"if-none-match"]
    if not raw_values:
        return False
    target = etag.removeprefix("W/").strip()
    for header_value in raw_values:
        for candidate in header_value.split(","):
            token = candidate.strip()
            if token == "*":
                return True
            if token.removeprefix("W/").strip() == target:
                return True
    return False


class BundleStaticFiles(StaticFiles):
    """``StaticFiles`` that also sends page bundles and dynamic composed ``css/theme.css``."""

    def __init__(
        self,
        *,
        directory: str,
        bundles: Mapping[str, tuple[bytes, str]],
        check_dir: bool = False,
        theme_css_provider: Callable[[], bytes] | None = None,
    ) -> None:
        super().__init__(directory=directory, check_dir=check_dir)
        self._bundles = bundles
        self._theme_css_provider = theme_css_provider

    async def get_response(self, path: str, scope: Scope) -> Response:
        normalized = path.replace(os.sep, "/").replace("\\", "/").lstrip("/")
        if self._theme_css_provider is not None and normalized == THEME_CSS_PATH:
            if scope["method"] not in ("GET", "HEAD"):
                raise HTTPException(status_code=405)
            content = self._theme_css_provider()
            etag = f'"{hashlib.sha256(content).hexdigest()[:20]}"'
            headers = {"Cache-Control": THEME_CSS_CACHE_CONTROL, "ETag": etag}
            if _if_none_match_matches(scope, etag):
                return Response(status_code=304, headers=headers)
            if scope["method"] == "HEAD":
                return Response(b"", media_type=THEME_CSS_MEDIA_TYPE, headers={**headers, "Content-Length": str(len(content))})
            return Response(content, media_type=THEME_CSS_MEDIA_TYPE, headers=headers)

        head, _, name = path.partition(os.sep)
        if head != BUNDLE_DIR:
            response = await super().get_response(path, scope)
            if normalized.startswith(STYLE_OVERRIDE_PREFIX) and normalized.endswith(".css"):
                response.headers.setdefault("Cache-Control", THEME_CSS_CACHE_CONTROL)
            return response
        if scope["method"] not in ("GET", "HEAD"):
            raise HTTPException(status_code=405)
        bundle = self._bundles.get(name)
        if bundle is None:
            raise HTTPException(status_code=404)
        content, media_type = bundle
        return Response(content, media_type=media_type, headers={"Cache-Control": BUNDLE_CACHE_CONTROL})
