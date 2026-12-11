"""Content negotiation between an HTML page and its ActivityPub object (PERMALINK_UNIFICATION_DESIGN.md decision U11).

A fediverse server sends ActivityPub media types together with ``text/html`` at a low quality value, for example ``application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams", text/html;q=0.1``. The quality values of RFC 9110 Section 12.5.1 decide: the ActivityPub representation is selected only when its best quality value is higher than the one of HTML.
"""

from __future__ import annotations

ACTIVITYPUB_MEDIA_TYPES = frozenset({"application/activity+json", "application/ld+json"})


def _quality(params: list[str]) -> float:
    for param in params:
        name, _, value = param.partition("=")
        if name.strip().lower() == "q":
            try:
                q = float(value.strip())
            except ValueError:
                return 0.0
            return q if 0.0 <= q <= 1.0 else 0.0
    return 1.0


def prefers_activitypub(accept: str) -> bool:
    """True when the ``Accept`` header selects an ActivityPub media type over ``text/html`` (RFC 9110 Section 12.5.1). A wildcard does not select ActivityPub; HTML quality follows specificity (``text/html`` > ``text/*`` > ``*/*``), and an exact ActivityPub type beats a wildcard on equal quality."""
    best_ap = 0.0
    html_exact: float | None = None
    html_type: float | None = None
    html_any: float | None = None
    for item in accept.split(","):
        parts = item.split(";")
        media_type = parts[0].strip().lower()
        if not media_type:
            continue
        q = _quality(parts[1:])
        if media_type in ACTIVITYPUB_MEDIA_TYPES:
            best_ap = max(best_ap, q)
        elif media_type == "text/html":
            html_exact = q if html_exact is None else max(html_exact, q)
        elif media_type == "text/*":
            html_type = q if html_type is None else max(html_type, q)
        elif media_type == "*/*":
            html_any = q if html_any is None else max(html_any, q)
    if best_ap <= 0.0:
        return False
    if html_exact is not None:
        html_q, html_spec = html_exact, 3
    elif html_type is not None:
        html_q, html_spec = html_type, 2
    elif html_any is not None:
        html_q, html_spec = html_any, 1
    else:
        return True
    return best_ap > html_q or (best_ap == html_q and html_spec < 3)
