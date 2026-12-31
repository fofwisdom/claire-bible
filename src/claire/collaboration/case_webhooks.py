"""Case outbound webhooks: B2 SSRF validation, encrypted secrets, HMAC-SHA256 signing, and retry dispatch."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import sqlite3
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

from ..accounts import kb_access
from ..core import ids
from ..ingest.fetchers import http
from ..ingest.fetchers.base import FetchError
from ..store import db as dbm, kb_cases
from ..store.knowledge_base import KnowledgeBaseInfo
from ..store.secrets import SecretDecryptionError, SecretService, get_secret_service
from . import cases

__all__ = [
    "ALLOWED_WEBHOOK_EVENTS",
    "WEBHOOK_BACKOFF_SECONDS",
    "WEBHOOK_DEADLINE_SECONDS",
    "WEBHOOK_MAX_ATTEMPTS",
    "WEBHOOK_MAX_BODY_BYTES",
    "WEBHOOK_TIMEOUT_SECONDS",
    "WEBHOOK_USER_AGENT",
    "create_webhook",
    "delete_webhook",
    "dispatch_pending_webhook_deliveries",
    "get_webhook",
    "list_webhook_deliveries",
    "list_webhooks",
    "resolve_webhook_secret_service",
    "rotate_webhook_secret",
    "run_webhook_dispatch_once",
    "sign_webhook_payload",
    "update_webhook",
    "validate_webhook_url",
]

logger = logging.getLogger(__name__)

WEBHOOK_BACKOFF_SECONDS: Final[tuple[int, ...]] = (30, 120, 300, 900)
WEBHOOK_MAX_ATTEMPTS: Final[int] = 5
WEBHOOK_MAX_BODY_BYTES: Final[int] = 65_536
WEBHOOK_TIMEOUT_SECONDS: Final[float] = 10.0
WEBHOOK_DEADLINE_SECONDS: Final[float] = 10.0
WEBHOOK_USER_AGENT: Final[str] = "Claire-Bible-Webhook/1.0"
WEBHOOK_URL_MAX_LEN: Final[int] = 2048
WEBHOOK_SECRET_PURPOSE: Final[str] = "case_webhook"
ALLOWED_WEBHOOK_EVENTS: Final[frozenset[str]] = frozenset({"*", *kb_cases.CASE_EVENT_TYPES})


def _resolve_ssrf_policy(settings: Any) -> tuple[bool, list[str]]:
    return http._policy_from_settings(
        getattr(settings, "allow_private_networks", None),
        getattr(settings, "private_network_allowlist", None),
    )


def resolve_webhook_secret_service(settings: Any, secret_service: SecretService | None = None) -> SecretService:
    """Resolve ``SecretService`` using explicit ``data_dir`` or ``db_file`` master key path."""
    if secret_service is not None:
        return secret_service
    data_dir = getattr(settings, "data_dir", None)
    db_file = getattr(settings, "db_file", None)
    key_path: Path | None = None
    if data_dir is not None:
        key_path = Path(data_dir) / "auth" / "master.key"
    elif db_file is not None:
        key_path = Path(db_file).parent / "auth" / "master.key"
    return get_secret_service(key_path=key_path)


def validate_webhook_url(url: str, *, settings: Any) -> str:
    """Validate webhook URL syntax and enforce strict B2 SSRF policy."""
    clean_url = str(url or "").strip()
    if not clean_url or len(clean_url) > WEBHOOK_URL_MAX_LEN:
        raise cases.CaseServiceError(422, "invalid_webhook_url", f"Webhook URL must be 1..{WEBHOOK_URL_MAX_LEN} characters")
    try:
        parsed = urlsplit(clean_url)
        _ = parsed.port
    except ValueError as exc:
        raise cases.CaseServiceError(422, "invalid_webhook_url", "Webhook URL is malformed") from exc

    if parsed.scheme.lower() not in ("http", "https"):
        raise cases.CaseServiceError(422, "invalid_webhook_url", "Webhook URL must use http:// or https://")
    if not parsed.netloc or not parsed.hostname:
        raise cases.CaseServiceError(422, "invalid_webhook_url", "Webhook URL must include a valid hostname")
    if parsed.username is not None or parsed.password is not None:
        raise cases.CaseServiceError(422, "invalid_webhook_url", "Webhook URL must not contain embedded credentials")

    allow_private, allowlist = _resolve_ssrf_policy(settings)
    try:
        http.check_url_safety(clean_url, allow_private=allow_private, allowlist=allowlist)
    except (http.BlockedAddressError, FetchError) as exc:
        raise cases.CaseServiceError(422, "webhook_url_blocked", str(exc)) from exc
    return clean_url


def _validate_webhook_events(events: Sequence[str] | None) -> list[str]:
    if events is None or isinstance(events, (str, bytes)) or not isinstance(events, Sequence):
        raise cases.CaseServiceError(400, "invalid_webhook_events", "events must be a non-empty list of event types")
    cleaned: list[str] = []
    for item in events:
        if not isinstance(item, str):
            raise cases.CaseServiceError(400, "invalid_webhook_events", "Each event name must be a string")
        ev = item.strip()
        if not ev or ev not in ALLOWED_WEBHOOK_EVENTS:
            raise cases.CaseServiceError(400, "invalid_webhook_events", f"Unsupported webhook event: {ev!r}")
        if ev not in cleaned:
            cleaned.append(ev)
    if not cleaned:
        raise cases.CaseServiceError(400, "invalid_webhook_events", "events must be non-empty")
    return cleaned


def _require_webhook_owner(
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    *,
    require_unarchived: bool,
) -> None:
    cases._require_shared_kb(kb)
    if actor.account_id is None:
        raise cases.CaseServiceError(401, "authentication_required", "Authentication required")
    if require_unarchived and kb.state == "archived":
        raise cases.CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")
    if (
        actor.scope != "owner"
        or kb_access.decide(
            is_personal=False,
            owner_account_id=None,
            is_public=True,
            capability="settings",
            actor=actor,
            archived=False,
        )
        != "allow"
    ):
        raise cases.CaseServiceError(403, "kb_capability_required", "Moderator settings capability and owner scope required")


def _format_webhook_view(wh: Mapping[str, Any], *, kb_number: str) -> dict[str, Any]:
    return {
        "webhook_id": str(wh["webhook_id"]),
        "kb_number": kb_number,
        "url": str(wh["url"]),
        "description": str(wh["description"]),
        "events": list(wh["events"]),
        "secret_fingerprint": str(wh["secret_fingerprint"]),
        "active": bool(wh["active"]),
        "consecutive_failures": int(wh["consecutive_failures"]),
        "last_delivery_at": wh["last_delivery_at"],
        "last_status_code": wh["last_status_code"],
        "last_error": str(wh["last_error"]),
        "created_at": float(wh["created_at"]),
        "updated_at": float(wh["updated_at"]),
    }


def _format_delivery_view(delivery: Mapping[str, Any], *, webhook_public_id: str) -> dict[str, Any]:
    return {
        "delivery_id": str(delivery["delivery_id"]),
        "webhook_id": webhook_public_id,
        "event_id": int(delivery["event_id"]),
        "event_type": str(delivery["event_type"]),
        "status": str(delivery["status"]),
        "attempt_count": int(delivery["attempt_count"]),
        "max_attempts": int(delivery["max_attempts"]),
        "next_attempt_at": float(delivery["next_attempt_at"]),
        "http_status": delivery["http_status"],
        "error_code": str(delivery["error_code"]),
        "created_at": float(delivery["created_at"]),
        "updated_at": float(delivery["updated_at"]),
        "delivered_at": delivery["delivered_at"],
    }


def _webhook_aad(kb_id: int, public_id: int) -> str:
    return f"case_webhook|{int(kb_id)}|{int(public_id)}"


def _generate_webhook_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def create_webhook(
    conn: sqlite3.Connection,
    *,
    settings: Any,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    url: str,
    events: Sequence[str] = ("*",),
    description: str = "",
    active: bool = True,
    secret_service: SecretService | None = None,
    now: float | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Register a new outbound webhook after SSRF validation and return the one-time secret."""
    _require_webhook_owner(kb, actor, require_unarchived=True)
    if kb_cases.count_case_webhooks(conn, kb_id=kb.id) >= kb_cases.CASE_WEBHOOKS_MAX_PER_KB:
        raise cases.CaseServiceError(
            409,
            "webhook_limit_reached",
            f"At most {kb_cases.CASE_WEBHOOKS_MAX_PER_KB} webhooks are allowed per knowledge base",
        )

    clean_events = _validate_webhook_events(events)
    clean_desc = str(description or "").strip()
    if len(clean_desc) > 500:
        raise cases.CaseServiceError(400, "invalid_webhook_description", "description must be at most 500 characters")
    clean_url = validate_webhook_url(url, settings=settings)

    svc = resolve_webhook_secret_service(settings, secret_service)
    plaintext_secret = _generate_webhook_secret()
    fingerprint = svc.compute_fingerprint(plaintext_secret, purpose=WEBHOOK_SECRET_PURPOSE)
    ts = time.time() if now is None else float(now)
    salt = dbm.read_id_salt(conn)
    created_holder: dict[str, dict[str, Any]] = {}

    def _insert(number: int) -> None:
        encrypted = svc.encrypt(plaintext_secret, _webhook_aad(kb.id, number))
        created_holder["row"] = kb_cases.create_case_webhook(
            conn,
            kb_id=kb.id,
            created_by_account_id=actor.account_id,
            url=clean_url,
            description=clean_desc,
            events=clean_events,
            secret_ciphertext=encrypted.ciphertext,
            secret_nonce=encrypted.nonce,
            secret_key_version=encrypted.key_version,
            secret_fingerprint=fingerprint,
            public_id=number,
            active=active,
            now=ts,
            now_ms=now_ms,
        )

    if now_ms is not None:
        ids.insert_with_timestamp_id(
            conn,
            table="case_webhooks",
            column="public_id",
            salt=salt,
            insert=_insert,
            now_ms=lambda: int(now_ms),
        )
    else:
        for attempt in range(4):
            try:
                ids.insert_with_timestamp_id(conn, table="case_webhooks", column="public_id", salt=salt, insert=_insert)
                break
            except ids.TimestampIdExhausted:
                if attempt == 3:
                    raise
                time.sleep(0.002)
    view = _format_webhook_view(created_holder["row"], kb_number=cases._kb_number_str(kb))
    view["secret"] = plaintext_secret
    return view


def list_webhooks(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
) -> list[dict[str, Any]]:
    """List KB webhooks without exposing plaintext secrets."""
    _require_webhook_owner(kb, actor, require_unarchived=False)
    kb_number = cases._kb_number_str(kb)
    return [_format_webhook_view(wh, kb_number=kb_number) for wh in kb_cases.list_case_webhooks(conn, kb_id=kb.id)]


def get_webhook(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    webhook_public_id: int,
) -> dict[str, Any]:
    """Fetch a single KB webhook without exposing plaintext secret."""
    _require_webhook_owner(kb, actor, require_unarchived=False)
    wh = kb_cases.get_case_webhook_by_public_id(conn, webhook_public_id, kb_id=kb.id)
    if wh is None:
        raise cases.CaseServiceError(404, "webhook_not_found", "Webhook not found")
    return _format_webhook_view(wh, kb_number=cases._kb_number_str(kb))


def update_webhook(
    conn: sqlite3.Connection,
    *,
    settings: Any,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    webhook_public_id: int,
    url: str | None = None,
    description: str | None = None,
    events: Sequence[str] | None = None,
    active: bool | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Update a webhook, re-validating SSRF when URL changes or activation is requested."""
    _require_webhook_owner(kb, actor, require_unarchived=True)
    existing = kb_cases.get_case_webhook_by_public_id(conn, webhook_public_id, kb_id=kb.id)
    if existing is None:
        raise cases.CaseServiceError(404, "webhook_not_found", "Webhook not found")

    clean_events = _validate_webhook_events(events) if events is not None else None
    clean_desc: str | None = None
    if description is not None:
        clean_desc = str(description).strip()
        if len(clean_desc) > 500:
            raise cases.CaseServiceError(400, "invalid_webhook_description", "description must be at most 500 characters")

    clean_url: str | None = None
    if url is not None:
        clean_url = validate_webhook_url(url, settings=settings)
    elif active is True:
        validate_webhook_url(str(existing["url"]), settings=settings)

    ts = time.time() if now is None else float(now)
    updated = kb_cases.update_case_webhook(
        conn,
        int(existing["id"]),
        url=clean_url,
        description=clean_desc,
        events=clean_events,
        active=active,
        now=ts,
    )
    assert updated is not None
    if active is False:
        kb_cases.cancel_pending_deliveries_for_webhook(conn, int(existing["id"]), now=ts)
    return _format_webhook_view(updated, kb_number=cases._kb_number_str(kb))


def delete_webhook(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    webhook_public_id: int,
) -> bool:
    """Delete a KB webhook and cascade its delivery log."""
    _require_webhook_owner(kb, actor, require_unarchived=True)
    existing = kb_cases.get_case_webhook_by_public_id(conn, webhook_public_id, kb_id=kb.id)
    if existing is None:
        raise cases.CaseServiceError(404, "webhook_not_found", "Webhook not found")
    return kb_cases.delete_case_webhook(conn, int(existing["id"]), kb_id=kb.id)


def rotate_webhook_secret(
    conn: sqlite3.Connection,
    *,
    settings: Any,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    webhook_public_id: int,
    secret_service: SecretService | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Rotate a webhook's signing secret and return the new one-time plaintext secret."""
    _require_webhook_owner(kb, actor, require_unarchived=True)
    existing = kb_cases.get_case_webhook_by_public_id(conn, webhook_public_id, kb_id=kb.id)
    if existing is None:
        raise cases.CaseServiceError(404, "webhook_not_found", "Webhook not found")

    svc = resolve_webhook_secret_service(settings, secret_service)
    plaintext_secret = _generate_webhook_secret()
    fingerprint = svc.compute_fingerprint(plaintext_secret, purpose=WEBHOOK_SECRET_PURPOSE)
    encrypted = svc.encrypt(plaintext_secret, _webhook_aad(kb.id, int(existing["public_id"])))
    ts = time.time() if now is None else float(now)
    updated = kb_cases.rotate_case_webhook_secret(
        conn,
        int(existing["id"]),
        secret_ciphertext=encrypted.ciphertext,
        secret_nonce=encrypted.nonce,
        secret_key_version=encrypted.key_version,
        secret_fingerprint=fingerprint,
        now=ts,
    )
    assert updated is not None
    view = _format_webhook_view(updated, kb_number=cases._kb_number_str(kb))
    view["secret"] = plaintext_secret
    return view


def list_webhook_deliveries(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    webhook_public_id: int,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List recent delivery attempts for a KB webhook without internal PKs."""
    _require_webhook_owner(kb, actor, require_unarchived=False)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise cases.CaseServiceError(400, "invalid_limit", "limit must be between 1 and 200")
    existing = kb_cases.get_case_webhook_by_public_id(conn, webhook_public_id, kb_id=kb.id)
    if existing is None:
        raise cases.CaseServiceError(404, "webhook_not_found", "Webhook not found")
    rows = kb_cases.list_webhook_deliveries(conn, webhook_id=int(existing["id"]), kb_id=kb.id, limit=limit)
    wh_pub = str(existing["webhook_id"])
    return [_format_delivery_view(row, webhook_public_id=wh_pub) for row in rows]


def sign_webhook_payload(
    secret: str | bytes,
    *,
    timestamp: int | str,
    delivery_id: str,
    body_bytes: bytes,
) -> str:
    """Compute the ``X-Claire-Signature-256`` header value for a webhook delivery."""
    secret_bytes = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    signed_bytes = f"{timestamp}.{delivery_id}.".encode("utf-8") + bytes(body_bytes)
    digest = hmac.new(secret_bytes, signed_bytes, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _schedule_retry_or_fail(
    conn: sqlite3.Connection,
    *,
    delivery: Mapping[str, Any],
    webhook: Mapping[str, Any],
    error_code: str,
    last_error: str,
    http_status: int | None,
    ts: float,
) -> str:
    attempts = int(delivery["attempt_count"]) + 1
    max_attempts = int(delivery["max_attempts"])
    if attempts < max_attempts:
        delay = WEBHOOK_BACKOFF_SECONDS[min(attempts - 1, len(WEBHOOK_BACKOFF_SECONDS) - 1)]
        next_status = "retrying"
        next_at = ts + float(delay)
    else:
        next_status = "failed"
        next_at = float(delivery["next_attempt_at"])

    kb_cases.update_webhook_delivery(
        conn,
        str(delivery["delivery_id"]),
        status=next_status,
        attempt_count=attempts,
        next_attempt_at=next_at,
        http_status=http_status,
        error_code=error_code,
        now=ts,
    )
    kb_cases.update_case_webhook_delivery_stats(
        conn,
        int(webhook["id"]),
        consecutive_failures=int(webhook["consecutive_failures"]) + 1,
        last_delivery_at=ts,
        last_status_code=http_status,
        last_error=last_error,
        now=ts,
    )
    return next_status


def dispatch_pending_webhook_deliveries(
    conn: sqlite3.Connection,
    *,
    settings: Any,
    secret_service: SecretService | None = None,
    transport: httpx.BaseTransport | None = None,
    now: float | None = None,
    limit: int = 25,
) -> dict[str, int]:
    """Dispatch due webhook deliveries synchronously via ``http.guarded_client`` (zero redirects)."""
    ts = time.time() if now is None else float(now)
    due = kb_cases.list_due_webhook_deliveries(conn, now=ts, limit=limit)
    summary = {
        "processed": 0,
        "delivered": 0,
        "retrying": 0,
        "failed": 0,
        "ssrf_blocked": 0,
        "cancelled": 0,
    }
    if not due:
        return summary

    svc = resolve_webhook_secret_service(settings, secret_service)
    allow_private, allowlist = _resolve_ssrf_policy(settings)
    client_kwargs: dict[str, Any] = {
        "follow_redirects": False,
        "allow_private_networks": allow_private,
        "private_network_allowlist": allowlist,
        "max_body_bytes": WEBHOOK_MAX_BODY_BYTES,
        "deadline_seconds": WEBHOOK_DEADLINE_SECONDS,
        "timeout": WEBHOOK_TIMEOUT_SECONDS,
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    with http.guarded_client(**client_kwargs) as client:
        for delivery in due:
            summary["processed"] += 1
            delivery_id = str(delivery["delivery_id"])
            wh = kb_cases.get_case_webhook_secret_material(conn, int(delivery["webhook_id"]))
            if wh is None or not wh["active"]:
                kb_cases.update_webhook_delivery(
                    conn,
                    delivery_id,
                    status="cancelled",
                    http_status=None,
                    error_code="webhook_inactive",
                    now=ts,
                )
                summary["cancelled"] += 1
                continue

            try:
                secret_bytes = svc.decrypt(
                    wh["secret_ciphertext"],
                    wh["secret_nonce"],
                    _webhook_aad(int(wh["kb_id"]), int(wh["public_id"])),
                    key_version=int(wh["secret_key_version"]),
                )
            except SecretDecryptionError:
                kb_cases.update_webhook_delivery(
                    conn,
                    delivery_id,
                    status="failed",
                    attempt_count=int(delivery["attempt_count"]) + 1,
                    http_status=None,
                    error_code="secret_decrypt_error",
                    now=ts,
                )
                kb_cases.update_case_webhook_delivery_stats(
                    conn,
                    int(wh["id"]),
                    consecutive_failures=int(wh["consecutive_failures"]) + 1,
                    last_delivery_at=ts,
                    last_status_code=None,
                    last_error="secret_decrypt_error",
                    now=ts,
                )
                summary["failed"] += 1
                continue

            body_bytes = str(delivery["payload_json"]).encode("utf-8")
            ts_header = str(int(ts))
            signature = sign_webhook_payload(
                secret_bytes,
                timestamp=ts_header,
                delivery_id=delivery_id,
                body_bytes=body_bytes,
            )
            headers = {
                "Content-Type": "application/json",
                "User-Agent": WEBHOOK_USER_AGENT,
                "X-Claire-Delivery-Id": delivery_id,
                "X-Claire-Event": str(delivery["event_type"]),
                "X-Claire-Signature-256": signature,
                "X-Claire-Timestamp": ts_header,
            }

            try:
                resp = client.post(str(wh["url"]), content=body_bytes, headers=headers)
            except http.BlockedAddressError as exc:
                kb_cases.update_webhook_delivery(
                    conn,
                    delivery_id,
                    status="ssrf_blocked",
                    attempt_count=int(delivery["attempt_count"]) + 1,
                    http_status=None,
                    error_code="ssrf_blocked",
                    now=ts,
                )
                kb_cases.update_case_webhook_delivery_stats(
                    conn,
                    int(wh["id"]),
                    consecutive_failures=int(wh["consecutive_failures"]) + 1,
                    last_delivery_at=ts,
                    last_status_code=None,
                    last_error=str(exc),
                    now=ts,
                )
                summary["ssrf_blocked"] += 1
                continue
            except httpx.TimeoutException as exc:
                outcome = _schedule_retry_or_fail(
                    conn,
                    delivery=delivery,
                    webhook=wh,
                    error_code="timeout",
                    last_error=str(exc) or "timeout",
                    http_status=None,
                    ts=ts,
                )
                summary[outcome] += 1
                continue
            except (FetchError, httpx.HTTPError, OSError) as exc:
                outcome = _schedule_retry_or_fail(
                    conn,
                    delivery=delivery,
                    webhook=wh,
                    error_code="network_error",
                    last_error=str(exc) or type(exc).__name__,
                    http_status=None,
                    ts=ts,
                )
                summary[outcome] += 1
                continue

            if 200 <= resp.status_code < 300:
                kb_cases.update_webhook_delivery(
                    conn,
                    delivery_id,
                    status="delivered",
                    attempt_count=int(delivery["attempt_count"]) + 1,
                    http_status=resp.status_code,
                    error_code="",
                    delivered_at=ts,
                    now=ts,
                )
                kb_cases.update_case_webhook_delivery_stats(
                    conn,
                    int(wh["id"]),
                    consecutive_failures=0,
                    last_delivery_at=ts,
                    last_status_code=resp.status_code,
                    last_error="",
                    now=ts,
                )
                summary["delivered"] += 1
            elif 300 <= resp.status_code < 400:
                outcome = _schedule_retry_or_fail(
                    conn,
                    delivery=delivery,
                    webhook=wh,
                    error_code="redirect_blocked",
                    last_error=f"redirect_blocked:{resp.status_code}",
                    http_status=resp.status_code,
                    ts=ts,
                )
                summary[outcome] += 1
            else:
                outcome = _schedule_retry_or_fail(
                    conn,
                    delivery=delivery,
                    webhook=wh,
                    error_code=f"http_{resp.status_code}",
                    last_error=f"http_{resp.status_code}",
                    http_status=resp.status_code,
                    ts=ts,
                )
                summary[outcome] += 1

    return summary


async def run_webhook_dispatch_once(
    db_file: Path | str,
    *,
    settings: Any,
    secret_service: SecretService | None = None,
    transport: httpx.BaseTransport | None = None,
    now: float | None = None,
    limit: int = 25,
) -> dict[str, int]:
    """Run one webhook dispatch cycle in ``http.run_outbound`` without blocking the ASGI loop."""

    def _work() -> dict[str, int]:
        conn = dbm.connect_existing(db_file)
        try:
            res = dispatch_pending_webhook_deliveries(
                conn,
                settings=settings,
                secret_service=secret_service,
                transport=transport,
                now=now,
                limit=limit,
            )
            conn.commit()
            return res
        finally:
            conn.close()

    return await http.run_outbound(_work)
