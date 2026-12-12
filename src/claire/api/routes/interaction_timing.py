"""``POST /api/interaction-timing``: the response times of the controls of a page, measured in the browser (docs/implementation/TELEMETRY.md Section 3.9).

The recorder ``src/bible/static/js/interaction_timing.js`` sends ``{"records": [...]}`` with ``navigator.sendBeacon``. This route writes one line for each valid record with the logger ``claire.web.interaction``. The logger has no handler of its own, thus the line goes to the handlers of the root logger (standard error and ``<CLAIRE_LOG_DIR>/claire/api.log``), as the access line of ``SafeAccessLogMiddleware`` does. ``claire.ops.request_latency.parse_interaction_line`` reads the line. The route writes no database.

Privacy: a raw path never goes into the line. The route changes each path into its route label (``request_latency.route_label``). The control label passes only when it matches ``CONTROL_RE``, thus the line has no text of the page and no line break from the browser.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...ops.request_latency import route_label
from ..principal import request_principal
from ..security import read_json_body

__all__ = ["CONTROL_RE", "INTERACTION_TIMING_PATH", "MAX_BODY_BYTES", "MAX_RECORDS", "build_interaction_timing_routes", "interaction_message"]

INTERACTION_TIMING_PATH = "/api/interaction-timing"
MAX_BODY_BYTES = 16 * 1024
MAX_RECORDS = 50
MAX_TIME_MS = 600_000.0
MAX_REQUESTS = 1000
MAX_PATH_CHARS = 512
KINDS = frozenset({"click", "navigation"})
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
# The control label that the recorder makes: a tag name with an id, an attribute, or a class. ``-`` is the label of a page load without a control.
CONTROL_RE = re.compile(r"[A-Za-z0-9#._\-\[\]=]{1,80}")
_RECORD_KEYS = frozenset({"kind", "page", "control", "ack_ms", "duration_ms", "requests", "slowest_method", "slowest_path", "slowest_ms"})

log = logging.getLogger("claire.web.interaction")


def _time_ms(value: Any) -> float | None:
    """A time in milliseconds from 0 to ``MAX_TIME_MS``, or ``None``. ``bool`` is not a number here."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0.0 or number > MAX_TIME_MS:
        return None
    return number


def _path(value: Any) -> str | None:
    if not isinstance(value, str) or not value.startswith("/") or len(value) > MAX_PATH_CHARS:
        return None
    return value


def interaction_message(record: Any) -> str | None:
    """The log message of one record of the browser, or ``None`` when a field has a wrong type or a value out of its range.

    The message has the form that ``parse_interaction_line`` reads: ``interaction kind=… page=… control=… ack_ms=… duration_ms=… requests=… slowest=… slowest_ms=…``. ``page`` and the path in ``slowest`` are route labels. With ``requests`` 0, ``slowest`` is ``-`` and ``slowest_ms`` is ``0.0``.
    """
    if not isinstance(record, dict) or not set(record) <= _RECORD_KEYS:
        return None
    kind = record.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        return None
    page = _path(record.get("page"))
    control = record.get("control")
    if page is None or not isinstance(control, str) or CONTROL_RE.fullmatch(control) is None:
        return None
    ack_ms = _time_ms(record.get("ack_ms"))
    duration_ms = _time_ms(record.get("duration_ms"))
    slowest_ms = _time_ms(record.get("slowest_ms"))
    requests = record.get("requests")
    if ack_ms is None or duration_ms is None or slowest_ms is None or isinstance(requests, bool) or not isinstance(requests, int) or not 0 <= requests <= MAX_REQUESTS:
        return None
    method = record.get("slowest_method")
    slowest_path = record.get("slowest_path")
    if requests == 0:
        if method is not None or slowest_path is not None or slowest_ms != 0.0:
            return None
        slowest = "-"
    else:
        checked_path = _path(slowest_path)
        if not isinstance(method, str) or method not in METHODS or checked_path is None:
            return None
        slowest = f"{method}:{route_label(method, checked_path)}"
    return f"interaction kind={kind} page={route_label('GET', page)} control={control} ack_ms={ack_ms:.1f} duration_ms={duration_ms:.1f} requests={requests} slowest={slowest} slowest_ms={slowest_ms:.1f}"


def build_interaction_timing_routes() -> list[Route]:
    """Build the route ``POST /api/interaction-timing``."""

    async def interaction_timing_route(request: Request) -> Response:
        # The records of a request without a signed-in account are dropped. The body is not read.
        if request_principal(request).account_id is None:
            return Response(status_code=204)
        body = await read_json_body(request, max_bytes=MAX_BODY_BYTES)
        records = body.get("records")
        if set(body) != {"records"} or not isinstance(records, list) or len(records) > MAX_RECORDS:
            raise HTTPException(status_code=400, detail="invalid_request")
        accepted = 0
        for record in records:
            message = interaction_message(record)
            if message is None:
                continue
            log.info(message)
            accepted += 1
        return JSONResponse({"accepted": accepted, "dropped": len(records) - accepted})

    return [Route(INTERACTION_TIMING_PATH, interaction_timing_route, methods=["POST"])]
