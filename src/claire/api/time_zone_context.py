"""Time zone of the signed-in person for the HTML pages (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.7).

``I18nMiddleware`` sets the value for each request from the principal. The page renderers put it on the root element:

- ``data-time-zone``: the zone that the person selected. Not present when the account is automatic. ``ClaireTime`` (``time.js``) formats each time in this zone, else in the browser zone.
- ``data-time-zone-seen``: the zone that a browser of the account reported last (empty when none). The attribute is present only for a signed-in person; ``ClaireTime`` reports the browser zone when it is different.

A visitor without an account, and a public route where the principal is anonymous, get no attribute: ``ClaireTime`` then uses the browser zone and reports nothing.
"""

from __future__ import annotations

import re
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from html import escape
from typing import Any

from ..core.timefmt import valid_zone_name

__all__ = ["PageTimeZone", "current_page_time_zone", "root_time_zone_attrs", "use_page_time_zone", "with_root_time_zone"]


@dataclass(frozen=True, slots=True)
class PageTimeZone:
    selected: str | None
    seen: str | None


_current: ContextVar[PageTimeZone | None] = ContextVar("claire_page_time_zone", default=None)
_HTML_TAG_RE = re.compile(r"<html(?=[\s>])[^>]*", re.IGNORECASE)


def page_time_zone_for(principal: Any) -> PageTimeZone | None:
    """The value of a principal of an account, else None (anonymous)."""
    if principal is None or getattr(principal, "account_id", None) is None:
        return None
    return PageTimeZone(selected=valid_zone_name(getattr(principal, "time_zone", None)), seen=valid_zone_name(getattr(principal, "time_zone_seen", None)))


@contextmanager
def use_page_time_zone(principal: Any) -> Generator[None]:
    token = _current.set(page_time_zone_for(principal))
    try:
        yield
    finally:
        _current.reset(token)


def current_page_time_zone() -> PageTimeZone | None:
    return _current.get()


def root_time_zone_attrs() -> str:
    """The attributes of the root element for the current request, with a leading space, or an empty text."""
    value = _current.get()
    if value is None:
        return ""
    selected = f' data-time-zone="{escape(value.selected, quote=True)}"' if value.selected else ""
    return f'{selected} data-time-zone-seen="{escape(value.seen or "", quote=True)}"'


def with_root_time_zone(page_html: str) -> str:
    """Put ``root_time_zone_attrs`` at the end of the first ``<html`` tag of a page, after ``lang``. A page without it does not change."""
    attrs = root_time_zone_attrs()
    if not attrs:
        return page_html
    return _HTML_TAG_RE.sub(lambda m: m.group(0) + attrs, page_html, count=1)
