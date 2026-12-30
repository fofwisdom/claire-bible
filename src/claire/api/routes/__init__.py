"""Shared helpers and modular BFF route builders extracted from `claire.api.server`."""

from __future__ import annotations

from collections.abc import Callable
import logging
from typing import Any

from starlette.exceptions import HTTPException
from starlette.requests import Request

from ..security import MAX_REQUEST_BODY, read_json_body, request_id


async def read_json_object(request: Request, *, max_bytes: int = MAX_REQUEST_BODY) -> dict[str, Any]:
    """Read and validate a JSON object request body."""
    body = await read_json_body(request, max_bytes=max_bytes)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="json object required")
    return body


def log_operation_failure(logger: logging.Logger, request: Request, operation: str, exc: Exception) -> None:
    """Log safe failure trace fields without leaking secrets."""
    logger.warning(
        "%s failed request_id=%s error_type=%s",
        operation,
        request_id(request),
        type(exc).__name__,
    )


from .client_extraction import build_client_extraction_routes  # noqa: E402
from .interaction_timing import build_interaction_timing_routes  # noqa: E402
from .providers_limits import build_providers_limits_routes  # noqa: E402
from .public_about import build_public_about_routes  # noqa: E402
from .public_site import FONTS, build_public_site_routes  # noqa: E402
from .reference import build_reference_routes  # noqa: E402

__all__ = [
    "FONTS",
    "build_client_extraction_routes",
    "build_interaction_timing_routes",
    "build_providers_limits_routes",
    "build_public_about_routes",
    "build_public_site_routes",
    "build_reference_routes",
    "log_operation_failure",
    "read_json_object",
]
