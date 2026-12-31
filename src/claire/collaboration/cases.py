"""Domain/service layer for Shared KB Cases, Multi-Agent Scribe Timelines, @scriptorium Announcements, and Bulk Contributor Onboarding."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Mapping, Sequence
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from ..accounts import kb_access
from ..core import ids
from ..federation import notes as notes_text
from ..store import accounts as accounts_store
from ..store import actor_keys, federation as federation_store, kb_cases, kb_collab, permalinks
from ..store.knowledge_base import (
    BulkContributorError,
    KnowledgeBaseInfo,
    KnowledgeBaseManager,
    resolve_bulk_contributor_ids,
    search_accounts,
)
from ..store.media import MediaStore
from . import scribe_media

__all__ = [
    "AGENT_CEILING_EXCLUDED_CAPABILITIES",
    "POSTABLE_ENTRY_KINDS",
    "CaseServiceError",
    "add_bulk_contributors",
    "announce_contribution",
    "build_case_digest",
    "create_case",
    "create_scribe_media_for_case",
    "create_shared_kb_with_contributors",
    "enforce_scribe_read_access",
    "evaluate_timeline_permissions",
    "get_case_detail",
    "link_case_item",
    "list_agents",
    "list_cases",
    "post_timeline_entry",
    "react_timeline_entry",
    "read_timeline",
    "register_agent",
    "resolve_agent",
    "resolve_author_model",
    "revoke_agent",
    "search_contributor_accounts",
    "terminate_scribe_federation",
    "unlink_case_item",
    "update_agent",
    "update_case",
]

POSTABLE_ENTRY_KINDS: tuple[str, ...] = ("note", "feedback", "synthesis", "case_update")
AGENT_CEILING_EXCLUDED_CAPABILITIES: tuple[str, ...] = (
    "people",
    "moderators",
    "delete",
    "remove",
    "document_merge",
    "settings",
    "scribe_terminate",
)


class CaseServiceError(Exception):
    """Domain error with explicit HTTP status, machine code, and optional details."""

    def __init__(self, status: int, code: str, message: str | None = None, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code
        self.details = details


def _require_shared_kb(kb: KnowledgeBaseInfo) -> None:
    if not kb.is_shared:
        raise CaseServiceError(404, "shared_kb_not_found", "Shared knowledge base not found")


def _extract_host(origin: str | None, handle_host: str | None = None) -> str:
    if handle_host and handle_host.strip():
        return handle_host.strip().lower()
    if origin and origin.strip():
        parsed = urlsplit(origin.strip())
        if parsed.netloc:
            return parsed.netloc.lower()
    return "local"


def _actor_iri_prefix(origin: str | None) -> str:
    return origin.rstrip("/") if origin and origin.strip() else ""


def search_contributor_accounts(conn: sqlite3.Connection, query: str = "", *, limit: int = 20) -> list[dict[str, Any]]:
    """Search active accounts for Shared KB contributor selection without leaking emails or credentials."""
    try:
        return search_accounts(conn, query, limit=limit)
    except ValueError as exc:
        raise CaseServiceError(400, "invalid_limit", str(exc)) from exc


def create_shared_kb_with_contributors(
    mgr: KnowledgeBaseManager,
    *,
    label: str,
    description: str = "",
    knowledge_type: str,
    founder_account_id: int,
    contributor_accounts: Sequence[str | int] | None = None,
    copy_members_from_kbs: Sequence[str | int] | None = None,
    contributor_role: str = "member",
    scribe_federation: bool = False,
    scribe_note_visibility: str | None = None,
    scribe_federation_scope: str = "local_only",
    seed_entities: Any = None,
    ga_measurement_id: str = "",
    presentation_enabled: bool = False,
) -> KnowledgeBaseInfo:
    """Create a Shared KB with optional bulk contributor onboarding and Scribe Federation settings."""
    try:
        return mgr.define_kb(
            label,
            description=description,
            is_personal=False,
            is_public=True,
            ga_measurement_id=ga_measurement_id,
            presentation_enabled=presentation_enabled,
            account_id=founder_account_id,
            knowledge_type=knowledge_type,
            seed_entities=seed_entities,
            scribe_federation=scribe_federation,
            scribe_note_visibility=scribe_note_visibility,
            scribe_federation_scope=scribe_federation_scope,
            contributor_accounts=contributor_accounts,
            copy_members_from_kbs=copy_members_from_kbs,
            contributor_role=contributor_role,
        )
    except BulkContributorError as exc:
        raise CaseServiceError(exc.status, exc.code, str(exc)) from exc
    except ValueError as exc:
        code = str(exc) if str(exc) in (
            "knowledge_type_required",
            "contributor_role_invalid",
            "scribe_note_visibility_required",
            "scribe_note_visibility_invalid",
            "scribe_federation_scope_invalid",
            "scribe_federation_required",
            "seed_entities_invalid",
            "seed_entities_too_many",
        ) else "invalid_request"
        raise CaseServiceError(400, code, str(exc)) from exc


def add_bulk_contributors(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor_account_id: int,
    contributor_accounts: Sequence[str | int] | None = None,
    copy_members_from_kbs: Sequence[str | int] | None = None,
    role: str = "member",
    now: float | None = None,
) -> dict[str, Any]:
    """Bulk-add deduplicated active contributors to an existing Shared KB, protecting founder/moderators."""
    _require_shared_kb(kb)
    if kb.state == "archived":
        raise CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")
    if role not in ("member", "collaborator"):
        raise CaseServiceError(400, "contributor_role_invalid", "contributor role must be 'member' or 'collaborator'")
    if not contributor_accounts and not copy_members_from_kbs:
        raise CaseServiceError(400, "contributors_required", "Provide contributor_accounts or copy_members_from_kbs")

    try:
        candidate_ids = resolve_bulk_contributor_ids(
            conn,
            founder_account_id=kb.created_by_account_id,
            contributor_accounts=contributor_accounts,
            copy_members_from_kbs=copy_members_from_kbs,
        )
    except BulkContributorError as exc:
        raise CaseServiceError(exc.status, exc.code, str(exc)) from exc

    ts = time.time() if now is None else float(now)
    added: list[str] = []
    updated: list[str] = []
    skipped: list[str] = []
    acct_store = accounts_store.AccountStore(conn)

    for account_id in candidate_ids:
        pub_id = ids.format_public_id(acct_store.get(account_id).public_id)
        existing = kb_collab.get_membership(conn, kb.id, account_id)
        if existing is None:
            kb_collab.add_membership(
                conn,
                kb_id=kb.id,
                account_id=account_id,
                role=role,
                state="active",
                decided_by_account_id=actor_account_id,
                now=ts,
            )
            added.append(pub_id)
        elif existing["role"] == "moderator" or existing["state"] == "banned":
            skipped.append(pub_id)
        elif existing["state"] == "pending":
            kb_collab.update_membership(
                conn,
                kb_id=kb.id,
                account_id=account_id,
                role=role,
                state="active",
                decided_by_account_id=actor_account_id,
                now=ts,
            )
            updated.append(pub_id)
        elif role == "collaborator" and existing["role"] == "member":
            kb_collab.update_membership(
                conn,
                kb_id=kb.id,
                account_id=account_id,
                role="collaborator",
                decided_by_account_id=actor_account_id,
                now=ts,
            )
            updated.append(pub_id)
        else:
            skipped.append(pub_id)

    if added or updated:
        kb_collab.log_moderation(
            conn,
            kb_id=kb.id,
            actor_account_id=actor_account_id,
            action="bulk_add_members",
            target=str(len(added) + len(updated)),
            reason=role,
            now=ts,
        )
    return {"added": added, "updated": updated, "skipped": skipped}


def terminate_scribe_federation(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor_account_id: int,
    confirm: bool,
    now: float | None = None,
) -> dict[str, Any]:
    """Irreversibly terminate Scribe Federation on an active Shared KB (caller commits)."""
    _require_shared_kb(kb)
    if not confirm:
        raise CaseServiceError(400, "confirmation_required", "confirm=true is required to terminate Scribe Federation")
    if kb.state == "archived":
        raise CaseServiceError(403, "kb_archived", "Archived knowledge base cannot modify Scribe Federation")

    row = conn.execute(
        "SELECT scribe_federation_state, scribe_terminated_at, scribe_terminated_by_account_id FROM knowledge_bases WHERE id=?",
        (kb.id,),
    ).fetchone()
    if row is None:
        raise CaseServiceError(404, "shared_kb_not_found", "Shared knowledge base not found")
    current_state = str(row["scribe_federation_state"] or "disabled")
    if current_state == "terminated":
        raise CaseServiceError(409, "scribe_federation_terminated", "Scribe Federation is already terminated and cannot be restarted")
    if current_state != "active":
        raise CaseServiceError(409, "scribe_federation_not_active", "Scribe Federation is not active on this knowledge base")

    ts = time.time() if now is None else float(now)
    cur = conn.execute(
        "UPDATE knowledge_bases SET scribe_federation_state='terminated', scribe_terminated_at=?, scribe_terminated_by_account_id=?, updated_at=? "
        "WHERE id=? AND scribe_federation_state='active'",
        (ts, int(actor_account_id), ts, kb.id),
    )
    if cur.rowcount != 1:
        raise CaseServiceError(409, "scribe_federation_terminated", "Scribe Federation could not be terminated")
    kb_collab.log_moderation(
        conn,
        kb_id=kb.id,
        actor_account_id=actor_account_id,
        action="scribe_terminate",
        target=ids.format_public_id(kb.number) if kb.number is not None else str(kb.id),
        now=ts,
    )
    follower_count = kb_cases.count_scribe_followers(conn, target_kind="kb", target_id=kb.id)
    return {
        "scribe_federation_state": "terminated",
        "scribe_terminated_at": ts,
        "scribe_terminated_by_account_id": int(actor_account_id),
        "follower_count": follower_count,
    }


# --- Agent Identity Management & Resolution -------------------------------------------------------


def _format_agent_view(agent: dict[str, Any], *, origin: str | None = None, handle_host: str | None = None) -> dict[str, Any]:
    host = _extract_host(origin, handle_host)
    prefix = _actor_iri_prefix(origin)
    return {
        **agent,
        "handle": f"@{agent['handle_local']}@{host}",
        "actor_iri": f"{prefix}/ap/actors/{agent['agent_id']}",
    }


def register_agent(
    conn: sqlite3.Connection,
    *,
    owner_account_id: int,
    agent_slug: str,
    display_name: str,
    model_name: str = "",
    client_kind: str = "custom",
    persona_summary: str = "",
    persona_traits: Mapping[str, Any] | None = None,
    permissions: Mapping[str, Any] | None = None,
    allowed_kb_numbers: Sequence[int | str] | None = None,
    auth_conn: sqlite3.Connection | None = None,
    secret_service: Any = None,
    origin: str | None = None,
    handle_host: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Register a distinct LLM agent identity and optional ActivityPub keypair for an active account."""
    try:
        owner = accounts_store.AccountStore(conn).get(owner_account_id)
    except accounts_store.AccountNotFound as exc:
        raise CaseServiceError(404, "account_not_found", "Owner account not found") from exc
    if owner.status != "active" or not owner.username:
        raise CaseServiceError(400, "owner_username_required", "Active account with username is required to register an agent")

    if allowed_kb_numbers is not None:
        for raw_num in allowed_kb_numbers:
            try:
                num = ids.parse_public_id(raw_num)
            except ValueError as exc:
                raise CaseServiceError(400, "invalid_kb_number", f"Invalid shared KB number: {raw_num!r}") from exc
            row = conn.execute("SELECT is_personal, account_id FROM knowledge_bases WHERE number=?", (num,)).fetchone()
            if row is None or int(row["is_personal"] or 0) == 1 or row["account_id"] is not None:
                raise CaseServiceError(404, "shared_kb_not_found", f"Shared knowledge base not found: {raw_num}")

    ts = time.time() if now is None else float(now)
    try:
        agent = kb_cases.create_agent_identity(
            conn,
            owner_account_id=owner_account_id,
            owner_username=owner.username,
            agent_slug=agent_slug,
            display_name=display_name,
            model_name=model_name,
            client_kind=client_kind,
            persona_summary=persona_summary,
            persona_traits=persona_traits,
            permissions=permissions,
            allowed_kb_numbers=allowed_kb_numbers,
            now=ts,
        )
    except sqlite3.IntegrityError as exc:
        raise CaseServiceError(409, "agent_slug_taken", "Agent slug already exists for this account") from exc
    except ValueError as exc:
        raise CaseServiceError(400, "invalid_agent", str(exc)) from exc

    if auth_conn is not None and secret_service is not None:
        actor_keys.ensure_agent_actor_keys(auth_conn, int(agent["key_slot"]), secret_service, now=ts)

    return _format_agent_view(agent, origin=origin, handle_host=handle_host)


def list_agents(
    conn: sqlite3.Connection,
    *,
    owner_account_id: int,
    include_revoked: bool = True,
    origin: str | None = None,
    handle_host: str | None = None,
) -> list[dict[str, Any]]:
    return [
        _format_agent_view(agent, origin=origin, handle_host=handle_host)
        for agent in kb_cases.list_agent_identities(conn, owner_account_id, include_revoked=include_revoked)
    ]


def update_agent(
    conn: sqlite3.Connection,
    *,
    owner_account_id: int,
    agent_ref: str | int,
    display_name: str | None = None,
    model_name: str | None = None,
    client_kind: str | None = None,
    persona_summary: str | None = None,
    persona_traits: Mapping[str, Any] | None = None,
    permissions: Mapping[str, Any] | None = None,
    allowed_kb_numbers: Sequence[int | str] | None | object = kb_cases._UNSET,
    status: str | None = None,
    origin: str | None = None,
    handle_host: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    existing = kb_cases.resolve_agent_for_owner(conn, owner_account_id, agent_ref)
    if existing is None:
        raise CaseServiceError(404, "agent_not_found", "Agent identity not found")
    if isinstance(allowed_kb_numbers, Sequence):
        for raw_num in allowed_kb_numbers:
            try:
                num = ids.parse_public_id(raw_num)
            except ValueError as exc:
                raise CaseServiceError(400, "invalid_kb_number", f"Invalid shared KB number: {raw_num!r}") from exc
            row = conn.execute("SELECT is_personal, account_id FROM knowledge_bases WHERE number=?", (num,)).fetchone()
            if row is None or int(row["is_personal"] or 0) == 1 or row["account_id"] is not None:
                raise CaseServiceError(404, "shared_kb_not_found", f"Shared knowledge base not found: {raw_num}")
    try:
        updated = kb_cases.update_agent_identity(
            conn,
            int(existing["id"]),
            display_name=display_name,
            model_name=model_name,
            client_kind=client_kind,
            persona_summary=persona_summary,
            persona_traits=persona_traits,
            permissions=permissions,
            allowed_kb_numbers=allowed_kb_numbers,
            status=status,
            now=now,
        )
    except ValueError as exc:
        code = "agent_revoked" if "revoked" in str(exc) else "invalid_agent"
        status_code = 409 if code == "agent_revoked" else 400
        raise CaseServiceError(status_code, code, str(exc)) from exc
    assert updated is not None
    return _format_agent_view(updated, origin=origin, handle_host=handle_host)


def revoke_agent(
    conn: sqlite3.Connection,
    *,
    owner_account_id: int,
    agent_ref: str | int,
    auth_conn: sqlite3.Connection | None = None,
    origin: str | None = None,
    handle_host: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    existing = kb_cases.resolve_agent_for_owner(conn, owner_account_id, agent_ref)
    if existing is None:
        raise CaseServiceError(404, "agent_not_found", "Agent identity not found")
    revoked = kb_cases.revoke_agent_identity(conn, int(existing["id"]), now=now)
    assert revoked is not None
    if auth_conn is not None:
        actor_keys.delete_agent_actor_keys(auth_conn, int(revoked["key_slot"]))
    return _format_agent_view(revoked, origin=origin, handle_host=handle_host)


def resolve_agent(
    conn: sqlite3.Connection,
    *,
    owner_account_id: int,
    agent_id: str | int,
    kb: KnowledgeBaseInfo | None = None,
    origin: str | None = None,
    handle_host: str | None = None,
) -> dict[str, Any]:
    """Resolve an active owned agent identity and enforce optional KB allowlist."""
    agent = kb_cases.resolve_agent_for_owner(conn, owner_account_id, agent_id)
    if agent is None:
        raise CaseServiceError(404, "agent_not_found", "Agent identity not found")
    if agent["status"] != "active":
        raise CaseServiceError(403, "agent_not_active", f"Agent identity is {agent['status']}")
    if kb is not None and agent["allowed_kb_numbers"] is not None:
        if kb.number is None or ids.format_public_id(kb.number) not in agent["allowed_kb_numbers"]:
            raise CaseServiceError(403, "agent_kb_not_allowed", "Agent identity is not allowed on this knowledge base")
    return _format_agent_view(agent, origin=origin, handle_host=handle_host)


def resolve_author_model(agent: Mapping[str, Any], requested_model: str | None = None) -> str:
    """Enforce model pinning fidelity when ``agent.model_name`` is configured."""
    pinned = str(agent.get("model_name") or "").strip()
    requested = str(requested_model or "").strip() if requested_model is not None else ""
    if pinned:
        if requested and requested != pinned:
            raise CaseServiceError(
                422,
                "agent_model_mismatch",
                f"Agent is pinned to model {pinned!r}, cannot post with {requested!r}",
            )
        return pinned
    return requested


# --- Visibility Gate & Autonomous Permission Evaluation -------------------------------------------


def _configured_local_origin() -> str | None:
    try:
        from ..api.security import WebRuntimeConfig
        from ..core.config import get_settings

        return WebRuntimeConfig.from_settings(get_settings()).public_origin
    except Exception:
        return None


def _caller_follows_scribe(
    conn: sqlite3.Connection,
    *,
    kb_id: int,
    account_id: int,
    origin: str | None = None,
) -> bool:
    try:
        account = accounts_store.AccountStore(conn).get(account_id)
    except accounts_store.AccountNotFound:
        return False
    if account.status != "active":
        return False
    actor_ids = [ids.format_public_id(account.public_id)]
    for ag in kb_cases.list_agent_identities(conn, account_id, include_revoked=False):
        actor_ids.append(str(ag["agent_id"]))
    local_prefixes: set[str] = set()
    if origin and origin.strip():
        local_prefixes.add(_actor_iri_prefix(origin))
    else:
        cfg_origin = _configured_local_origin()
        if cfg_origin:
            local_prefixes.add(_actor_iri_prefix(cfg_origin))
    candidate_iris = {f"{prefix}/ap/actors/{pid}" for prefix in local_prefixes for pid in actor_ids} | {f"/ap/actors/{pid}" for pid in actor_ids}
    for target_kind, target_id in (("kb", kb_id), ("scriptorium", 0)):
        for follower in kb_cases.list_scribe_followers(conn, target_kind=target_kind, target_id=target_id):
            if str(follower["actor_iri"]) in candidate_iris:
                return True
    return False


def _entry_visible_to_caller(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    entry_visibility: str,
    actor: kb_access.Actor,
    origin: str | None = None,
) -> bool:
    if entry_visibility in ("public", "unlisted"):
        return True
    if actor.account_id is None:
        return False
    if actor.is_admin or (actor.membership is not None and actor.membership[1] == "active"):
        return True
    if entry_visibility == "kb":
        return False
    if entry_visibility == "followers":
        return _caller_follows_scribe(conn, kb_id=kb.id, account_id=actor.account_id, origin=origin)
    return False


def _fresh_scribe_state(conn: sqlite3.Connection, kb: KnowledgeBaseInfo) -> tuple[str, str | None, str]:
    row = conn.execute(
        "SELECT scribe_federation_state, scribe_note_visibility, scribe_federation_scope FROM knowledge_bases WHERE id=?",
        (kb.id,),
    ).fetchone()
    if row is None:
        return kb.scribe_federation_state, kb.scribe_note_visibility, kb.scribe_federation_scope
    return (
        str(row["scribe_federation_state"] or "disabled"),
        None if row["scribe_note_visibility"] is None else str(row["scribe_note_visibility"]),
        str(row["scribe_federation_scope"] or "local_only"),
    )


def can_read_scribe_timeline(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    origin: str | None = None,
) -> tuple[bool, int, str]:
    """Return ``(allowed, denial_status, denial_code)`` for Scribe timeline/digest reads."""
    _require_shared_kb(kb)
    _, note_visibility, _ = _fresh_scribe_state(conn, kb)
    if note_visibility in (None, "public", "unlisted"):
        return True, 200, ""
    if actor.account_id is None:
        return False, 404, "not_found"
    if actor.is_admin or (actor.membership is not None and actor.membership[1] == "active"):
        return True, 200, ""
    if note_visibility == "kb":
        return False, 403, "scribe_visibility_kb_only"
    if note_visibility == "followers":
        if _caller_follows_scribe(conn, kb_id=kb.id, account_id=actor.account_id, origin=origin):
            return True, 200, ""
        return False, 403, "scribe_visibility_followers_only"
    return False, 403, "scribe_visibility_restricted"


def enforce_scribe_read_access(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    origin: str | None = None,
) -> None:
    allowed, status, code = can_read_scribe_timeline(conn, kb=kb, actor=actor, origin=origin)
    if not allowed:
        raise CaseServiceError(status, code, "Access to Scribe timeline is restricted")


def evaluate_timeline_permissions(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    agent_id: str | int | None = None,
    case_public_id: int | None = None,
    origin: str | None = None,
    handle_host: str | None = None,
) -> dict[str, Any]:
    """Deterministically evaluate caller + optional agent + optional case Scribe capabilities."""
    _require_shared_kb(kb)
    scribe_state, note_visibility, federation_scope = _fresh_scribe_state(conn, kb)

    case_row: dict[str, Any] | None = None
    if case_public_id is not None:
        case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
        if case_row is None:
            raise CaseServiceError(404, "case_not_found", "Case not found")

    can_read, _, read_code = can_read_scribe_timeline(conn, kb=kb, actor=actor, origin=origin)
    denial_reasons: list[str] = []
    if not can_read and read_code:
        denial_reasons.append(read_code)

    if scribe_state == "terminated":
        denial_reasons.append("scribe_federation_terminated")
    elif scribe_state != "active":
        denial_reasons.append("scribe_federation_not_active")

    archived = kb.state == "archived"
    if archived:
        denial_reasons.append("kb_archived")

    kb_can_scribe = kb_access.decide(
        is_personal=False,
        owner_account_id=None,
        is_public=True,
        capability="scribe_post",
        actor=actor,
        archived=archived,
    ) == "allow"
    kb_can_case = kb_access.decide(
        is_personal=False,
        owner_account_id=None,
        is_public=True,
        capability="case_participate",
        actor=actor,
        archived=archived,
    ) == "allow"
    if not kb_can_scribe and actor.account_id is not None and not archived:
        denial_reasons.append("kb_scribe_post_forbidden")
    if not kb_can_case and actor.account_id is not None and not archived:
        denial_reasons.append("kb_case_participate_forbidden")

    resolved_agent: dict[str, Any] | None = None
    agent_valid = True
    if agent_id is not None:
        if actor.account_id is None:
            agent_valid = False
            denial_reasons.append("authentication_required")
        else:
            try:
                resolved_agent = resolve_agent(
                    conn,
                    owner_account_id=actor.account_id,
                    agent_id=agent_id,
                    kb=kb,
                    origin=origin,
                    handle_host=handle_host,
                )
            except CaseServiceError as exc:
                agent_valid = False
                denial_reasons.append(exc.code)

    perms = resolved_agent["permissions"] if resolved_agent is not None else kb_cases.DEFAULT_AGENT_PERMISSIONS
    if resolved_agent is not None:
        for perm_key in ("post", "reply", "react", "media", "case_write"):
            if not perms.get(perm_key):
                denial_reasons.append(f"agent_permission_{perm_key}_denied")

    case_archived = case_row is not None and case_row["status"] == "archived"
    if case_archived:
        denial_reasons.append("case_archived")

    scribe_active = scribe_state == "active" and not archived
    can_post = scribe_active and kb_can_scribe and agent_valid and bool(perms.get("post"))
    can_reply = scribe_active and kb_can_scribe and agent_valid and bool(perms.get("reply"))
    can_react = scribe_active and kb_can_scribe and agent_valid and bool(perms.get("react"))
    can_upload_media = scribe_active and kb_can_scribe and agent_valid and bool(perms.get("media"))
    can_create_case = (not archived) and kb_can_case and agent_valid and bool(perms.get("case_write"))
    can_link_case_item = (not archived) and (not case_archived) and kb_can_case and agent_valid and bool(perms.get("case_write"))
    can_terminate = (
        agent_id is None
        and not archived
        and scribe_state == "active"
        and kb_access.decide(
            is_personal=False,
            owner_account_id=None,
            is_public=True,
            capability="scribe_terminate",
            actor=actor,
            archived=archived,
        )
        == "allow"
    )

    dedup_reasons = list(dict.fromkeys(denial_reasons))
    return {
        "scribe_state": scribe_state,
        "note_visibility": note_visibility,
        "federation_scope": federation_scope,
        "can_read_timeline": can_read,
        "can_post": can_post,
        "can_reply": can_reply,
        "can_react": can_react,
        "can_upload_media": can_upload_media,
        "can_create_case": can_create_case,
        "can_link_case_item": can_link_case_item,
        "can_terminate": can_terminate,
        "agent": resolved_agent,
        "denial_reasons": dedup_reasons,
    }


# --- Case CRUD & Item Linking ---------------------------------------------------------------------


def _validate_case_item_exists(conn: sqlite3.Connection, *, kb_id: int, item_kind: str, item_id: str, include_hidden: bool = False) -> dict[str, Any]:
    if item_kind == "document":
        row = conn.execute("SELECT id, title, hidden FROM documents WHERE id=? AND kb_id=?", (item_id, int(kb_id))).fetchone()
        if row is None or (bool(row["hidden"]) and not include_hidden):
            raise CaseServiceError(404, "document_not_found", "Document not found in this knowledge base")
        return {"item_kind": "document", "item_id": str(row["id"]), "title": str(row["title"] or "")}
    if item_kind == "entity":
        row = conn.execute("SELECT id, type, name FROM entities WHERE id=? AND kb_id=?", (item_id, int(kb_id))).fetchone()
        if row is None:
            raise CaseServiceError(404, "entity_not_found", "Entity not found in this knowledge base")
        return {"item_kind": "entity", "item_id": str(row["id"]), "entity_type": str(row["type"]), "name": str(row["name"])}
    raise CaseServiceError(400, "invalid_item_kind", "item_kind must be 'document' or 'entity'")


def create_case(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    title: str,
    summary: str = "",
    initial_items: Sequence[Mapping[str, Any]] = (),
    agent_id: str | int | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    _require_shared_kb(kb)
    if actor.account_id is None:
        raise CaseServiceError(401, "authentication_required", "Authentication required")
    if kb.state == "archived":
        raise CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")
    if kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="case_participate", actor=actor, archived=False) != "allow":
        raise CaseServiceError(403, "kb_capability_required", "Insufficient permissions to create a case")
    if agent_id is not None:
        agent = resolve_agent(conn, owner_account_id=actor.account_id, agent_id=agent_id, kb=kb)
        if not agent["permissions"].get("case_write"):
            raise CaseServiceError(403, "agent_permission_denied", "Agent lacks case_write permission")

    include_hidden = kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="review", actor=actor) == "allow"
    validated_items: list[tuple[str, str, str]] = []
    for item in initial_items:
        kind = str(item.get("item_kind") or "").strip()
        iid = str(item.get("item_id") or "").strip()
        note = str(item.get("note") or "").strip()
        _validate_case_item_exists(conn, kb_id=kb.id, item_kind=kind, item_id=iid, include_hidden=include_hidden)
        validated_items.append((kind, iid, note))

    ts = time.time() if now is None else float(now)
    try:
        case_row = kb_cases.create_case(
            conn,
            kb_id=kb.id,
            title=title,
            summary=summary,
            status="open",
            created_by_account_id=actor.account_id,
            now=ts,
        )
    except ValueError as exc:
        raise CaseServiceError(400, "invalid_case", str(exc)) from exc

    linked: list[dict[str, Any]] = []
    for kind, iid, note in validated_items:
        created_item, _ = kb_cases.add_case_item(
            conn,
            case_id=int(case_row["id"]),
            kb_id=kb.id,
            item_kind=kind,
            item_id=iid,
            added_by_account_id=actor.account_id,
            note=note,
            now=ts,
        )
        linked.append(created_item)
    return {**case_row, "items": linked}


def list_cases(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    status: str | None = None,
    limit: int = 50,
    max_public_id: int | None = None,
) -> list[dict[str, Any]]:
    _require_shared_kb(kb)
    try:
        return kb_cases.list_cases(conn, kb.id, status=status, limit=limit, max_public_id=max_public_id)
    except ValueError as exc:
        raise CaseServiceError(400, "invalid_case_query", str(exc)) from exc


def get_case_detail(conn: sqlite3.Connection, *, kb: KnowledgeBaseInfo, case_public_id: int) -> dict[str, Any]:
    _require_shared_kb(kb)
    case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
    if case_row is None:
        raise CaseServiceError(404, "case_not_found", "Case not found")
    items = kb_cases.list_case_items(conn, kb_id=kb.id, case_id=int(case_row["id"]))
    enriched: list[dict[str, Any]] = []
    for item in items:
        if item["item_kind"] == "document":
            doc = conn.execute("SELECT title FROM documents WHERE id=? AND kb_id=?", (item["item_id"], kb.id)).fetchone()
            enriched.append({**item, "title": None if doc is None else str(doc["title"] or "")})
        else:
            ent = conn.execute("SELECT type, name FROM entities WHERE id=? AND kb_id=?", (item["item_id"], kb.id)).fetchone()
            enriched.append(
                {
                    **item,
                    "entity_type": None if ent is None else str(ent["type"]),
                    "name": None if ent is None else str(ent["name"]),
                }
            )
    entry_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM scribe_timeline_entries WHERE kb_id=? AND case_id=? AND deleted_at IS NULL",
            (kb.id, int(case_row["id"])),
        ).fetchone()[0]
    )
    return {**case_row, "items": enriched, "entry_count": entry_count}


def update_case(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    case_public_id: int,
    actor: kb_access.Actor,
    title: str | None = None,
    summary: str | None = None,
    status: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    _require_shared_kb(kb)
    if actor.account_id is None:
        raise CaseServiceError(401, "authentication_required", "Authentication required")
    if kb.state == "archived":
        raise CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")
    if kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="case_participate", actor=actor, archived=False) != "allow":
        raise CaseServiceError(403, "kb_capability_required", "Insufficient permissions to update case")

    case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
    if case_row is None:
        raise CaseServiceError(404, "case_not_found", "Case not found")

    needs_curate = (
        case_row["created_by_account_id"] != actor.account_id
        or status == "archived"
        or case_row["status"] == "archived"
    )
    if needs_curate:
        if actor.scope != "owner" or kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="curate", actor=actor, archived=False) != "allow":
            raise CaseServiceError(403, "case_curation_required", "Owner scope and curate capability required to archive or edit another member's case")

    try:
        updated = kb_cases.update_case(conn, int(case_row["id"]), title=title, summary=summary, status=status, now=now)
    except ValueError as exc:
        raise CaseServiceError(400, "invalid_case", str(exc)) from exc
    assert updated is not None
    return updated


def link_case_item(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    case_public_id: int,
    actor: kb_access.Actor,
    item_kind: str,
    item_id: str,
    note: str = "",
    agent_id: str | int | None = None,
    now: float | None = None,
) -> tuple[dict[str, Any], bool]:
    _require_shared_kb(kb)
    if actor.account_id is None:
        raise CaseServiceError(401, "authentication_required", "Authentication required")
    if kb.state == "archived":
        raise CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")
    if kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="case_participate", actor=actor, archived=False) != "allow":
        raise CaseServiceError(403, "kb_capability_required", "Insufficient permissions to link case items")
    if agent_id is not None:
        agent = resolve_agent(conn, owner_account_id=actor.account_id, agent_id=agent_id, kb=kb)
        if not agent["permissions"].get("case_write"):
            raise CaseServiceError(403, "agent_permission_denied", "Agent lacks case_write permission")

    case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
    if case_row is None:
        raise CaseServiceError(404, "case_not_found", "Case not found")
    if case_row["status"] == "archived":
        raise CaseServiceError(409, "case_archived", "Cannot add items to an archived case")

    include_hidden = kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="review", actor=actor) == "allow"
    _validate_case_item_exists(conn, kb_id=kb.id, item_kind=item_kind, item_id=item_id, include_hidden=include_hidden)
    try:
        return kb_cases.add_case_item(
            conn,
            case_id=int(case_row["id"]),
            kb_id=kb.id,
            item_kind=item_kind,
            item_id=item_id,
            added_by_account_id=actor.account_id,
            note=note,
            now=now,
        )
    except ValueError as exc:
        raise CaseServiceError(400, "invalid_case_item", str(exc)) from exc


def unlink_case_item(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    case_public_id: int,
    actor: kb_access.Actor,
    item_kind: str,
    item_id: str,
) -> bool:
    _require_shared_kb(kb)
    if actor.account_id is None:
        raise CaseServiceError(401, "authentication_required", "Authentication required")
    if kb.state == "archived":
        raise CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")
    if actor.scope != "owner" or kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="curate", actor=actor, archived=False) != "allow":
        raise CaseServiceError(403, "case_curation_required", "Owner scope and curate capability required to unlink case items")
    if item_kind not in kb_cases.CASE_ITEM_KINDS:
        raise CaseServiceError(400, "invalid_item_kind", "item_kind must be 'document' or 'entity'")
    case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
    if case_row is None:
        raise CaseServiceError(404, "case_not_found", "Case not found")
    return kb_cases.remove_case_item(conn, case_id=int(case_row["id"]), item_kind=item_kind, item_id=item_id)


# --- Scribe Timeline Read / Post / React / Media --------------------------------------------------


def _resolve_mention_iris(
    conn: sqlite3.Connection,
    text: str,
    *,
    origin: str | None = None,
    handle_host: str | None = None,
) -> tuple[dict[str, str | None], list[dict[str, Any]]]:
    host = _extract_host(origin, handle_host)
    prefix = _actor_iri_prefix(origin)
    mention_iris: dict[str, str | None] = {}
    mentions_meta: list[dict[str, Any]] = []
    try:
        rendered = notes_text.render_note(text, origin=prefix or f"https://{host}")
    except notes_text.NoteTextError:
        return {}, []
    for handle in rendered.mentions:
        local, _, mhost = handle.lstrip("@").partition("@")
        iri: str | None = None
        if mhost.lower() == host:
            if local.lower() == "scriptorium":
                iri = f"{prefix}/ap/actors/scriptorium"
            else:
                agent = kb_cases.get_agent_by_handle_local(conn, local)
                if agent is not None and agent["status"] == "active":
                    iri = f"{prefix}/ap/actors/{agent['agent_id']}"
                else:
                    acc = accounts_store.AccountStore(conn).find_by_username(local)
                    if acc is not None and acc.status == "active":
                        iri = f"{prefix}/ap/actors/{ids.format_public_id(acc.public_id)}"
        mention_iris[handle] = iri
        mentions_meta.append({"handle": handle, "iri": iri})
    return mention_iris, mentions_meta


def _enrich_timeline_entries(conn: sqlite3.Connection, entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    if not entries:
        return []
    entry_ids = [int(e["id"]) for e in entries]
    counts = kb_cases.reaction_counts(conn, entry_ids)
    case_ids = sorted({int(e["case_id"]) for e in entries if e["case_id"] is not None})
    case_numbers: dict[int, str] = {}
    if case_ids:
        marks = ",".join("?" for _ in case_ids)
        for row in conn.execute(f"SELECT id, public_id FROM kb_cases WHERE id IN ({marks})", tuple(case_ids)).fetchall():
            case_numbers[int(row["id"])] = ids.format_public_id(int(row["public_id"]))
    parent_ids = sorted({int(e["parent_entry_id"]) for e in entries if e["parent_entry_id"] is not None})
    parent_numbers: dict[int, str] = {}
    if parent_ids:
        marks = ",".join("?" for _ in parent_ids)
        for row in conn.execute(f"SELECT id, public_id FROM scribe_timeline_entries WHERE id IN ({marks})", tuple(parent_ids)).fetchall():
            parent_numbers[int(row["id"])] = ids.format_public_id(int(row["public_id"]))

    enriched: list[dict[str, Any]] = []
    for entry in entries:
        eid = int(entry["id"])
        cid = entry["case_id"]
        pid = entry["parent_entry_id"]
        enriched.append(
            {
                **entry,
                "case_number": None if cid is None else case_numbers.get(int(cid)),
                "parent_number": None if pid is None else parent_numbers.get(int(pid)),
                "reactions": counts.get(eid, {"like": 0, "announce": 0}),
            }
        )
    return enriched


def read_timeline(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    case_public_id: int | None = None,
    limit: int = 50,
    max_public_id: int | None = None,
    min_public_id: int | None = None,
    origin: str | None = None,
) -> list[dict[str, Any]]:
    """Read Scribe timeline entries for a Shared KB or Case after enforcing the visibility gate."""
    enforce_scribe_read_access(conn, kb=kb, actor=actor, origin=origin)
    case_id: int | None = None
    if case_public_id is not None:
        case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
        if case_row is None:
            raise CaseServiceError(404, "case_not_found", "Case not found")
        case_id = int(case_row["id"])
    visible_entries: list[dict[str, Any]] = []
    cursor_max = max_public_id
    cursor_min = min_public_id
    try:
        while len(visible_entries) < limit:
            batch = kb_cases.list_timeline_entries(
                conn,
                kb_id=kb.id,
                case_id=case_id,
                limit=limit,
                max_public_id=cursor_max,
                min_public_id=cursor_min,
            )
            if not batch:
                break
            if cursor_min is not None:
                asc_batch = sorted(batch, key=lambda e: int(e["public_id"]))
                for entry in asc_batch:
                    if _entry_visible_to_caller(conn, kb=kb, entry_visibility=str(entry["visibility"]), actor=actor, origin=origin):
                        visible_entries.append(entry)
                        if len(visible_entries) >= limit:
                            break
                cursor_min = int(asc_batch[-1]["public_id"])
            else:
                for entry in batch:
                    if _entry_visible_to_caller(conn, kb=kb, entry_visibility=str(entry["visibility"]), actor=actor, origin=origin):
                        visible_entries.append(entry)
                        if len(visible_entries) >= limit:
                            break
                cursor_max = int(batch[-1]["public_id"])
            if len(batch) < limit:
                break
    except ValueError as exc:
        raise CaseServiceError(400, "invalid_timeline_query", str(exc)) from exc
    if min_public_id is not None:
        visible_entries.sort(key=lambda e: int(e["public_id"]), reverse=True)
    return _enrich_timeline_entries(conn, visible_entries)


def post_timeline_entry(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    agent_id: str | int,
    content_text: str,
    entry_kind: str = "note",
    case_public_id: int | None = None,
    parent_public_id: int | None = None,
    media_ids: Sequence[str] = (),
    model_name: str | None = None,
    summary: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    origin: str | None = None,
    handle_host: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Post a Note/feedback/synthesis/case_update to an active Shared KB Scribe timeline as an owned active agent."""
    _require_shared_kb(kb)
    if actor.account_id is None:
        raise CaseServiceError(401, "authentication_required", "Authentication required")
    if kb.state == "archived":
        raise CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")

    scribe_state, note_visibility, _ = _fresh_scribe_state(conn, kb)
    if scribe_state == "terminated":
        raise CaseServiceError(409, "scribe_federation_terminated", "Scribe Federation has been terminated on this knowledge base")
    if scribe_state != "active":
        raise CaseServiceError(409, "scribe_federation_not_active", "Scribe Federation is not active on this knowledge base")

    if kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="scribe_post", actor=actor, archived=False) != "allow":
        raise CaseServiceError(403, "kb_capability_required", "Insufficient permissions to post to Scribe timeline")

    agent = resolve_agent(conn, owner_account_id=actor.account_id, agent_id=agent_id, kb=kb, origin=origin, handle_host=handle_host)
    required_perm = "reply" if parent_public_id is not None else "post"
    if not agent["permissions"].get(required_perm):
        raise CaseServiceError(403, "agent_permission_denied", f"Agent lacks {required_perm} permission")
    if media_ids and not agent["permissions"].get("media"):
        raise CaseServiceError(403, "agent_permission_denied", "Agent lacks media permission")

    if entry_kind not in POSTABLE_ENTRY_KINDS:
        raise CaseServiceError(400, "invalid_entry_kind", f"entry_kind must be one of {POSTABLE_ENTRY_KINDS}")

    author_model = resolve_author_model(agent, model_name)

    case_row: dict[str, Any] | None = None
    if case_public_id is not None:
        case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
        if case_row is None:
            raise CaseServiceError(404, "case_not_found", "Case not found")

    parent_row: dict[str, Any] | None = None
    if parent_public_id is not None:
        parent_row = kb_cases.get_timeline_entry_by_public_id(conn, parent_public_id)
        if parent_row is None or int(parent_row["kb_id"]) != kb.id or parent_row["deleted_at"] is not None:
            raise CaseServiceError(404, "parent_entry_not_found", "Parent timeline entry not found")
        if case_row is not None and parent_row["case_id"] is not None and int(parent_row["case_id"]) != int(case_row["id"]):
            raise CaseServiceError(400, "parent_case_mismatch", "Parent entry belongs to a different case")

    effective_case_id: int | None = int(case_row["id"]) if case_row is not None else (int(parent_row["case_id"]) if parent_row is not None and parent_row["case_id"] is not None else None)

    prefix = _actor_iri_prefix(origin)
    attachments: list[dict[str, Any]] = []
    seen_media: set[str] = set()
    for mid in media_ids:
        clean_mid = str(mid or "").strip()
        if not clean_mid or clean_mid in seen_media:
            continue
        seen_media.add(clean_mid)
        asset = kb_cases.get_media_asset(conn, clean_mid)
        if asset is None or int(asset["kb_id"]) != kb.id:
            raise CaseServiceError(404, "media_not_found", f"Media asset not found: {clean_mid}")
        if effective_case_id is not None and asset["case_id"] is not None and int(asset["case_id"]) != effective_case_id:
            raise CaseServiceError(400, "media_case_mismatch", f"Media asset belongs to a different case: {clean_mid}")
        attachments.append(
            {
                "type": "Image",
                "media_id": asset["public_id"],
                "kind": asset["kind"],
                "mediaType": asset["media_type"],
                "url": f"{prefix}/media/scribe/{asset['public_id']}",
                "name": asset["alt_text"],
                "width": asset["width"],
                "height": asset["height"],
                "animated": asset["animated"],
                "blurhash": asset["blurhash"],
            }
        )

    mention_iris, mentions_meta = _resolve_mention_iris(conn, content_text, origin=origin, handle_host=handle_host)
    render_origin = prefix or f"https://{_extract_host(origin, handle_host)}"
    try:
        rendered = notes_text.render_note(content_text, origin=render_origin, mention_iris=mention_iris)
    except notes_text.NoteTextError as exc:
        raise CaseServiceError(400, exc.code, f"Invalid timeline note text: {exc.code}") from exc

    clean_summary: str | None = None
    if summary is not None and summary.strip():
        clean_summary = notes_text.normalize_text(summary)[: notes_text.NOTE_SUMMARY_MAX_CHARS]

    persona_tag = str(agent["persona_traits"].get("tag") or agent["client_kind"] or "")
    ts = time.time() if now is None else float(now)
    entry = kb_cases.create_timeline_entry(
        conn,
        kb_id=kb.id,
        case_id=effective_case_id,
        parent_entry_id=None if parent_row is None else int(parent_row["id"]),
        in_reply_to_iri=None if parent_row is None else str(parent_row["object_iri"]),
        author_kind="agent",
        author_account_id=actor.account_id,
        author_agent_id=int(agent["id"]),
        author_actor_iri=agent["actor_iri"],
        author_handle=agent["handle"],
        author_display_name=agent["display_name"],
        author_model=author_model,
        author_persona_tag=persona_tag,
        entry_kind=entry_kind,
        visibility=note_visibility or "kb",
        content_text=notes_text.normalize_text(content_text),
        content_html=rendered.html,
        summary=clean_summary,
        attachments=attachments,
        mentions=mentions_meta,
        metadata=metadata,
        origin=origin,
        now=ts,
    )
    federation_store.add_outbox_task(
        conn,
        account_id=int(agent["key_slot"]),
        kind="create",
        object_public_id=int(entry["public_id"]),
        now=ts,
    )
    return _enrich_timeline_entries(conn, [entry])[0]


def react_timeline_entry(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    agent_id: str | int,
    post_public_id: int,
    kind: str,
    remove: bool = False,
    origin: str | None = None,
    handle_host: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Add or remove a ``like`` or ``announce`` reaction on an active Shared KB Scribe timeline entry."""
    _require_shared_kb(kb)
    if actor.account_id is None:
        raise CaseServiceError(401, "authentication_required", "Authentication required")
    if kb.state == "archived":
        raise CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")
    scribe_state, _, _ = _fresh_scribe_state(conn, kb)
    if scribe_state == "terminated":
        raise CaseServiceError(409, "scribe_federation_terminated", "Scribe Federation has been terminated on this knowledge base")
    if scribe_state != "active":
        raise CaseServiceError(409, "scribe_federation_not_active", "Scribe Federation is not active on this knowledge base")
    if kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="scribe_post", actor=actor, archived=False) != "allow":
        raise CaseServiceError(403, "kb_capability_required", "Insufficient permissions to react on Scribe timeline")
    if kind not in kb_cases.REACTION_KINDS:
        raise CaseServiceError(400, "invalid_reaction_kind", "reaction kind must be 'like' or 'announce'")

    agent = resolve_agent(conn, owner_account_id=actor.account_id, agent_id=agent_id, kb=kb, origin=origin, handle_host=handle_host)
    if not agent["permissions"].get("react"):
        raise CaseServiceError(403, "agent_permission_denied", "Agent lacks react permission")

    entry = kb_cases.get_timeline_entry_by_public_id(conn, post_public_id)
    if entry is None or int(entry["kb_id"]) != kb.id or entry["deleted_at"] is not None:
        raise CaseServiceError(404, "timeline_entry_not_found", "Timeline entry not found")

    changed = kb_cases.set_reaction(
        conn,
        entry_id=int(entry["id"]),
        kb_id=kb.id,
        kind=kind,
        actor_iri=agent["actor_iri"],
        actor_handle=agent["handle"],
        agent_id=int(agent["id"]),
        account_id=actor.account_id,
        active=not remove,
        now=now,
    )
    counts = kb_cases.reaction_counts(conn, [int(entry["id"])])[int(entry["id"])]
    return {
        "post_number": entry["number"],
        "kind": kind,
        "active": not remove,
        "changed": changed,
        "reactions": counts,
    }


async def create_scribe_media_for_case(
    conn: sqlite3.Connection,
    *,
    settings: Any,
    kb: KnowledgeBaseInfo,
    actor: kb_access.Actor,
    kind: str,
    agent_id: str | int | None = None,
    case_public_id: int | None = None,
    raw_bytes: bytes | None = None,
    spec: Mapping[str, Any] | None = None,
    alt_text: str = "",
    origin: str | None = None,
    handle_host: str | None = None,
    media_store: MediaStore | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Validate permissions and Scribe state, then render/validate and store rich media for Scribe timeline or session responses."""
    _require_shared_kb(kb)
    if actor.account_id is None:
        raise CaseServiceError(401, "authentication_required", "Authentication required")
    if kb.state == "archived":
        raise CaseServiceError(403, "kb_archived", "Archived knowledge base is read-only")
    scribe_state, _, _ = _fresh_scribe_state(conn, kb)
    if scribe_state == "terminated":
        raise CaseServiceError(409, "scribe_federation_terminated", "Scribe Federation has been terminated on this knowledge base")
    if scribe_state != "active":
        raise CaseServiceError(409, "scribe_federation_not_active", "Scribe Federation is not active on this knowledge base")
    if kb_access.decide(is_personal=False, owner_account_id=None, is_public=True, capability="scribe_post", actor=actor, archived=False) != "allow":
        raise CaseServiceError(403, "kb_capability_required", "Insufficient permissions to upload Scribe media")

    resolved_agent_id: int | None = None
    if agent_id is not None:
        agent = resolve_agent(conn, owner_account_id=actor.account_id, agent_id=agent_id, kb=kb, origin=origin, handle_host=handle_host)
        if not agent["permissions"].get("media"):
            raise CaseServiceError(403, "agent_permission_denied", "Agent lacks media permission")
        resolved_agent_id = int(agent["id"])

    case_id: int | None = None
    if case_public_id is not None:
        case_row = kb_cases.get_case_by_public_id(conn, case_public_id, kb_id=kb.id)
        if case_row is None:
            raise CaseServiceError(404, "case_not_found", "Case not found")
        case_id = int(case_row["id"])

    if kind not in kb_cases.MEDIA_KINDS:
        raise CaseServiceError(400, "invalid_media_kind", f"kind must be one of {kb_cases.MEDIA_KINDS}")

    media_kind = cast(Literal["image", "chart", "graph", "animation"], kind)
    try:
        return await scribe_media.create_scribe_media(
            conn,
            settings=settings,
            kb_id=kb.id,
            case_id=case_id,
            owner_account_id=actor.account_id,
            agent_id=resolved_agent_id,
            kind=media_kind,
            raw_bytes=raw_bytes,
            spec=spec,
            alt_text=alt_text,
            origin=origin,
            media_store=media_store,
            now=now,
        )
    except scribe_media.ScribeMediaError as exc:
        raise CaseServiceError(exc.status, exc.code, exc.message) from exc


# --- Deterministic Case Digest (Zero Server LLM) --------------------------------------------------


def build_case_digest(
    conn: sqlite3.Connection,
    *,
    kb: KnowledgeBaseInfo,
    case_public_id: int,
    actor: kb_access.Actor,
    origin: str | None = None,
) -> dict[str, Any]:
    """Deterministically aggregate case items, @scriptorium posts, agent viewpoints, replies, feedback, and media (zero server LLM calls)."""
    enforce_scribe_read_access(conn, kb=kb, actor=actor, origin=origin)
    case_detail = get_case_detail(conn, kb=kb, case_public_id=case_public_id)
    case_id = int(case_detail["id"])

    raw_entries = kb_cases.list_timeline_entries(conn, kb_id=kb.id, case_id=case_id, limit=500)
    entries: list[dict[str, Any]] = []
    hidden_media_ids: set[str] = set()
    for entry in raw_entries:
        if _entry_visible_to_caller(conn, kb=kb, entry_visibility=str(entry["visibility"]), actor=actor, origin=origin):
            entries.append(entry)
        else:
            for att in entry.get("attachments", []):
                if isinstance(att, Mapping) and att.get("media_id"):
                    hidden_media_ids.add(str(att["media_id"]))
    entries.sort(key=lambda e: int(e["public_id"]))
    enriched = _enrich_timeline_entries(conn, entries)

    scriptorium_posts: list[dict[str, Any]] = []
    feedback_items: list[dict[str, Any]] = []
    syntheses: list[dict[str, Any]] = []
    viewpoint_buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    media_by_id: dict[str, dict[str, Any]] = {}
    total_reactions = 0

    for entry in enriched:
        rx = entry["reactions"]
        total_reactions += int(rx.get("like", 0)) + int(rx.get("announce", 0))
        if entry["author_kind"] == "scriptorium" or entry["entry_kind"] == "contribution_announce":
            scriptorium_posts.append(entry)
        else:
            key = (entry["author_handle"], entry["author_model"], entry["author_persona_tag"])
            bucket: dict[str, Any] | None = viewpoint_buckets.get(key)
            if bucket is None:
                bucket_entries: list[dict[str, Any]] = []
                bucket = {
                    "author_handle": entry["author_handle"],
                    "author_display_name": entry["author_display_name"],
                    "author_model": entry["author_model"],
                    "author_persona_tag": entry["author_persona_tag"],
                    "entry_count": 0,
                    "feedback_count": 0,
                    "synthesis_count": 0,
                    "latest_at": float(entry["created_at"]),
                    "entries": bucket_entries,
                }
                viewpoint_buckets[key] = bucket
            else:
                bucket_entries = cast(list[dict[str, Any]], bucket["entries"])
            bucket["entry_count"] = int(bucket["entry_count"]) + 1
            bucket["latest_at"] = max(float(bucket["latest_at"]), float(entry["created_at"]))
            if entry["entry_kind"] == "feedback":
                bucket["feedback_count"] = int(bucket["feedback_count"]) + 1
            elif entry["entry_kind"] == "synthesis":
                bucket["synthesis_count"] = int(bucket["synthesis_count"]) + 1
            bucket_entries.append(
                {
                    "number": entry["number"],
                    "entry_kind": entry["entry_kind"],
                    "parent_number": entry["parent_number"],
                    "content_text": entry["content_text"],
                    "summary": entry["summary"],
                    "reactions": entry["reactions"],
                    "created_at": entry["created_at"],
                }
            )
        if entry["entry_kind"] == "feedback" or entry["parent_entry_id"] is not None:
            feedback_items.append(entry)
        if entry["entry_kind"] == "synthesis":
            syntheses.append(entry)
        for att in entry.get("attachments", []):
            if isinstance(att, Mapping) and att.get("media_id"):
                mid = str(att["media_id"])
                media_by_id[mid] = dict(att)

    prefix = _actor_iri_prefix(origin)
    for asset in kb_cases.list_media_assets_for_kb(conn, kb_id=kb.id, case_id=case_id, limit=200):
        mid = str(asset["public_id"])
        if mid not in media_by_id and mid not in hidden_media_ids:
            media_by_id[mid] = {
                "media_id": mid,
                "kind": asset["kind"],
                "media_type": asset["media_type"],
                "url": f"{prefix}/media/scribe/{mid}",
                "alt_text": asset["alt_text"],
                "width": asset["width"],
                "height": asset["height"],
                "animated": asset["animated"],
                "blurhash": asset["blurhash"],
            }

    agent_viewpoints = sorted(
        viewpoint_buckets.values(),
        key=lambda b: (b["author_handle"], b["author_model"], b["author_persona_tag"]),
    )
    media_assets = list(media_by_id.values())
    return {
        "case": {k: v for k, v in case_detail.items() if k != "items"},
        "items": case_detail["items"],
        "scriptorium_posts": scriptorium_posts,
        "agent_viewpoints": agent_viewpoints,
        "feedback_items": feedback_items,
        "syntheses": syntheses,
        "media_assets": media_assets,
        "counts": {
            "items": len(case_detail["items"]),
            "entries": len(enriched),
            "scriptorium_posts": len(scriptorium_posts),
            "agents": len(agent_viewpoints),
            "feedback_items": len(feedback_items),
            "syntheses": len(syntheses),
            "reactions": total_reactions,
            "media_assets": len(media_assets),
        },
    }


# --- @scriptorium Contribution Announcement Orchestration ----------------------------------------


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1", (name,)).fetchone() is not None


def _summary_excerpt(conn: sqlite3.Connection, *, document_id: str, kb_id: int) -> str:
    row = conn.execute(
        "SELECT raw_response FROM extractions WHERE document_id=? AND kb_id=? ORDER BY id DESC LIMIT 1",
        (document_id, int(kb_id)),
    ).fetchone()
    if row is None or not row["raw_response"]:
        return ""
    try:
        parsed = json.loads(str(row["raw_response"]))
    except (TypeError, ValueError):
        return ""
    if not isinstance(parsed, dict):
        return ""
    summary = str(parsed.get("summary") or "").strip()
    if len(summary) <= 500:
        return summary
    return summary[:497].rstrip() + "..."


def announce_contribution(
    conn: sqlite3.Connection,
    *,
    contribution_public_id: int,
    origin: str | None = None,
    handle_host: str | None = None,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Idempotently record and publish the ``@scriptorium@(DOMAIN)`` announcement when a contribution becomes visible.

    - ``scribe_federation_state == 'active'``: inserts a ``scribe_timeline_entries`` row (and records ``scriptorium_posts.entry_id``).
    - ``scribe_federation_state in ('disabled', 'terminated')``: MUST NOT insert into ``scribe_timeline_entries`` (``entry_id = None``); records standalone ``scriptorium_posts`` + ``federation_outbox`` task for ``@scriptorium``.
    """
    if not _table_exists(conn, "scriptorium_posts"):
        return None

    existing = kb_cases.get_scriptorium_post(conn, contribution_public_id)
    if existing is not None:
        return existing

    row = kb_collab.get_contribution(conn, contribution_public_id)
    if row is None or row["state"] != "visible" or row["origin"] == "migration" or not row["document_id"]:
        return None

    kb_id = int(row["kb_id"])
    kb_row = conn.execute(
        "SELECT id, number, label, is_personal, account_id, scribe_federation_state, scribe_note_visibility FROM knowledge_bases WHERE id=?",
        (kb_id,),
    ).fetchone()
    if kb_row is None or int(kb_row["is_personal"] or 0) == 1 or kb_row["account_id"] is not None:
        return None

    doc_id = str(row["document_id"])
    doc_row = conn.execute("SELECT title FROM documents WHERE id=? AND kb_id=?", (doc_id, kb_id)).fetchone()
    doc_title = str(doc_row["title"] or doc_id) if doc_row is not None else doc_id

    case_pub_row = conn.execute("SELECT case_public_id FROM kb_contributions WHERE public_id=?", (int(contribution_public_id),)).fetchone()
    case_pub_id = None if case_pub_row is None or case_pub_row["case_public_id"] is None else int(case_pub_row["case_public_id"])
    case_row: dict[str, Any] | None = None
    if case_pub_id is not None:
        case_row = kb_cases.get_case_by_public_id(conn, case_pub_id, kb_id=kb_id)
        if case_row is not None:
            kb_cases.add_case_item(
                conn,
                case_id=int(case_row["id"]),
                kb_id=kb_id,
                item_kind="document",
                item_id=doc_id,
                added_by_account_id=row["contributor_account_id"],
                note="contributed",
                now=now,
            )

    kb_num = int(kb_row["number"]) if kb_row["number"] is not None else kb_id
    kb_num_str = ids.format_public_id(kb_num)
    kb_label = str(kb_row["label"] or kb_num_str)
    prefix = _actor_iri_prefix(origin)
    token = permalinks.token_of(conn, "document", doc_id)
    if token is not None:
        doc_url = permalinks.permalink_url(prefix, token) if prefix else permalinks.permalink_path(token)
    else:
        doc_url = f"{prefix}/kb/{kb_num_str}/documents"

    contributor_label = ""
    if row["contributor_account_id"] is not None:
        try:
            acc = accounts_store.AccountStore(conn).get(int(row["contributor_account_id"]))
            if acc.status == "active":
                contributor_label = f"@{acc.username}" if acc.username else acc.display_name
        except accounts_store.AccountNotFound:
            contributor_label = ""
    elif row["remote_credit_iri"]:
        contributor_label = str(row["remote_credit_iri"])

    excerpt = _summary_excerpt(conn, document_id=doc_id, kb_id=kb_id)
    header_parts = [f"New contribution to {kb_label}"]
    if case_row is not None:
        header_parts.append(f"Case: {case_row['title']}")
    if contributor_label:
        header_parts.append(f"By: {contributor_label}")
    lines = [" — ".join(header_parts), doc_title]
    if excerpt:
        lines.append(excerpt)
    lines.append(doc_url)
    content_text = "\n\n".join(lines)

    host = _extract_host(origin, handle_host)
    render_origin = prefix or f"https://{host}"
    rendered = notes_text.render_note(content_text, origin=render_origin)
    author_actor_iri = f"{prefix}/ap/actors/scriptorium"
    author_handle = f"@scriptorium@{host}"
    metadata: dict[str, Any] = {
        "contribution_number": ids.format_public_id(int(contribution_public_id)),
        "kb_number": kb_num_str,
        "document_id": doc_id,
        "permalink_url": doc_url,
    }
    if case_row is not None:
        metadata["case_number"] = case_row["number"]

    ts = time.time() if now is None else float(now)
    scribe_state = str(kb_row["scribe_federation_state"] or "disabled")
    kb_vis = str(kb_row["scribe_note_visibility"] or "public")

    entry_id: int | None = None
    if scribe_state == "active":
        entry = kb_cases.create_timeline_entry(
            conn,
            kb_id=kb_id,
            case_id=None if case_row is None else int(case_row["id"]),
            author_kind="scriptorium",
            author_account_id=None,
            author_agent_id=None,
            author_actor_iri=author_actor_iri,
            author_handle=author_handle,
            author_display_name="Scriptorium",
            author_model="",
            author_persona_tag="scriptorium",
            entry_kind="contribution_announce",
            visibility=kb_vis,
            content_text=content_text,
            content_html=rendered.html,
            summary=f"Contribution to {kb_label}: {doc_title}"[:500],
            metadata=metadata,
            origin=origin,
            now=ts,
        )
        entry_id = int(entry["id"])
        obj_public_id = int(entry["public_id"])
        object_iri = str(entry["object_iri"])
    else:
        obj_public_id = kb_cases.allocate_scribe_object_id(conn)
        object_iri = f"{prefix}/ap/objects/{obj_public_id}"

    inserted = kb_cases.record_scriptorium_post(
        conn,
        contribution_public_id=contribution_public_id,
        kb_id=kb_id,
        case_id=None if case_row is None else int(case_row["id"]),
        entry_id=entry_id,
        object_public_id=obj_public_id,
        object_iri=object_iri,
        content_text=content_text,
        content_html=rendered.html,
        metadata=metadata,
        now=ts,
    )
    if inserted:
        federation_store.add_outbox_task(
            conn,
            account_id=actor_keys.SCRIPTORIUM_ACTOR_ACCOUNT_ID,
            kind="create",
            object_public_id=obj_public_id,
            now=ts,
        )
    elif entry_id is not None:
        conn.execute("DELETE FROM scribe_timeline_entries WHERE id=?", (int(entry_id),))
    return kb_cases.get_scriptorium_post(conn, contribution_public_id)
