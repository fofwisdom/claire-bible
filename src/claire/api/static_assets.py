"""The static file handler of the web UI: the files of the static directory and the page bundles.

A page bundle (``bible.web.pages.BUNDLE_ASSETS``) is the CSS or the JS of one page as one answer. Its name has a hash of its content, thus a given address always gives the same bytes: the answer permits a browser to keep it for one year without a new request (``immutable``). After a new release the page names a new address.

Each other static file has an address without a version. For such a file the handler adds nothing: the browser decides with ``ETag`` and ``Last-Modified``, as before.
"""

from __future__ import annotations

from collections.abc import Mapping
import os

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

BUNDLE_DIR = "bundle"
BUNDLE_CACHE_CONTROL = "public, max-age=31536000, immutable"


class BundleStaticFiles(StaticFiles):
    """``StaticFiles`` that also sends the page bundles at ``bundle/<name>`` below its mount path."""

    def __init__(self, *, directory: str, bundles: Mapping[str, tuple[bytes, str]], check_dir: bool = False) -> None:
        super().__init__(directory=directory, check_dir=check_dir)
        self._bundles = bundles

    async def get_response(self, path: str, scope: Scope) -> Response:
        head, _, name = path.partition(os.sep)
        if head != BUNDLE_DIR:
            return await super().get_response(path, scope)
        if scope["method"] not in ("GET", "HEAD"):
            raise HTTPException(status_code=405)
        bundle = self._bundles.get(name)
        if bundle is None:
            raise HTTPException(status_code=404)
        content, media_type = bundle
        return Response(content, media_type=media_type, headers={"Cache-Control": BUNDLE_CACHE_CONTROL})
