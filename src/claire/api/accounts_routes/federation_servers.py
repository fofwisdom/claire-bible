"""Admin routes of the federated servers (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 8, 9, 10, and 11; unit FS7).

The routes are for the admin only. Other principals get the same 404 as for the other admin routes. The tab "Known servers" of the console section ``/admin/federation`` (``console_admin.js``) reads them.

- ``GET /api/admin/federation/servers?filter=&q=&cursor=``: one page of the known servers and of the domains that have a moderation rule and no known server, with the number of servers of each filter.
- ``GET /api/admin/federation/servers/{domain}``: one server with its moderation rule, the numbers of its data, and, for a Claire server, the data of the knowledge federation.
- ``POST /api/admin/federation/servers``: the admin adds a domain.
- ``PUT`` and ``DELETE /api/admin/federation/servers/{domain}/moderation``: set and remove the moderation rule of a domain.
- ``POST /api/admin/federation/servers/{domain}/delivery-restart``: end the state ``unavailable``.
- ``POST /api/admin/federation/servers/{domain}/read``: ask for a read of the server now.
- ``POST /api/admin/federation/servers/{domain}/purge``: delete all data that this server keeps about the server.

A change requires the same origin and a recent authentication, and writes an ``admin_audit`` row. The media files are deleted after the commits (``federation.server_purge``). ``PUT .../moderation`` commits the rule first; then the cleanup changes ``client.db`` and commits it, and then makes its short changes of ``claire.db`` and commits them.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
import unicodedata
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...federation import known_servers, server_purge
from ...federation.knowledge import remote_kbs
from ...store import auth_db
from ...store import federation as federation_store
from ..principal import Principal, request_principal
from ..security import read_json_body
from .admin import is_admin
from .common import AccountsContext, json_error, not_found, open_auth_db, open_client_db, open_db, require_recent_auth, same_origin

__all__ = [
    "ADMIN_SERVERS_API_PATH",
    "AUDIT_SERVER_ADD",
    "AUDIT_SERVER_DELIVERY_RESTART",
    "AUDIT_SERVER_MODERATION_REMOVE",
    "AUDIT_SERVER_MODERATION_SET",
    "AUDIT_SERVER_PURGE",
    "AUDIT_SERVER_READ_REQUEST",
    "MODERATION_FIELDS",
    "NOTE_MAX_LENGTH",
    "SERVERS_PAGE_SIZE",
    "SERVER_FILTERS",
    "knowledge_view",
    "routes",
    "rule_view",
    "server_entry",
]

ADMIN_SERVERS_API_PATH = "/api/admin/federation/servers"
AUDIT_SERVER_ADD = "federation.server_add"
AUDIT_SERVER_MODERATION_SET = "federation.server_moderation_set"
AUDIT_SERVER_MODERATION_REMOVE = "federation.server_moderation_remove"
AUDIT_SERVER_DELIVERY_RESTART = "federation.server_delivery_restart"
AUDIT_SERVER_READ_REQUEST = "federation.server_read_request"
AUDIT_SERVER_PURGE = "federation.server_purge"
# The filters of the list (design Section 10). The answer has the number of servers of each one.
SERVER_FILTERS: tuple[str, ...] = ("all", "claire", "failing", "unavailable", "limit", "suspend", "unverified")
# The number of servers of one page of the list.
SERVERS_PAGE_SIZE = 100
# The fields of the body of ``PUT .../moderation``. Each one is necessary.
MODERATION_FIELDS: frozenset[str] = frozenset({"severity", "reject_media", "reject_reports", "obfuscate", "note", "public_comment"})
# The largest length of the private note of a moderation rule.
NOTE_MAX_LENGTH = 200
_MAX_DOMAIN_LENGTH = 253

_NO_STORE = {"Cache-Control": "no-store"}


def _clean_text(value: Any, max_length: int) -> str | None:
    """Return the text without spaces at its ends, or ``None`` when the value is not a string of ``max_length`` characters at most without control characters."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) > max_length or any(unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"} for ch in text):
        return None
    return text


def rule_view(rule: federation_store.ModerationRule) -> dict[str, Any]:
    """Return the API form of one moderation rule. ``obfuscated_domain`` is the form of the domain for a public list when the rule has the option ``obfuscate``, else ``None``. The accounts that made and changed the rule are not in the result."""
    return {
        "domain": rule.domain,
        "severity": rule.severity,
        "reject_media": rule.reject_media,
        "reject_reports": rule.reject_reports,
        "obfuscate": rule.obfuscate,
        "obfuscated_domain": federation_store.obfuscated_domain(rule.domain) if rule.obfuscate else None,
        "note": rule.note,
        "public_comment": rule.public_comment,
        "created_at": rule.created_at,
        "updated_at": rule.updated_at,
    }


def _applied_moderation(conn: sqlite3.Connection, domain: str) -> dict[str, Any] | None:
    """Return the rule that applies to ``domain`` (it can be the rule of a parent domain), or ``None``. ``rejects_media`` and ``rejects_reports`` tell if an option of one of the rules that apply has an effect now: the options add up, and they have no effect with ``suspend`` (design Section 8.2)."""
    rule = federation_store.moderation_rule(conn, domain)
    if rule is None:
        return None
    return {**rule_view(rule), "rejects_media": federation_store.rejects_media(conn, domain), "rejects_reports": federation_store.rejects_reports(conn, domain)}


def server_entry(conn: sqlite3.Connection, domain: str, server: known_servers.KnownServer | None) -> dict[str, Any]:
    """Return one entry of the list of servers.

    - A known server: ``known`` is true, the fields of ``known_servers.server_view``, and ``moderation`` (the rule that applies, or ``None``).
    - A domain that has a moderation rule and no known server (``server`` is ``None``): only ``domain``, ``known`` (false), and ``moderation``. A purge keeps the rule of a server, and a block from before ``claire.db`` version 76 made no known server; the admin must see each rule.
    """
    moderation = _applied_moderation(conn, domain)
    if server is None:
        return {"domain": domain, "known": False, "moderation": moderation}
    return {**known_servers.server_view(conn, server), "known": True, "moderation": moderation}


def knowledge_view(conn: sqlite3.Connection, server: known_servers.KnownServer) -> dict[str, Any]:
    """Return the data of the knowledge federation of one Claire server, from the store of remote knowledge bases.

    - ``kbs``: the records of the shared knowledge bases of the server, in the order of the label.
    - ``kb_count``: the number of these records after a complete read of the ``/kb`` collection; before that read, the number that the read of the server gave (it can be ``None``).
    - ``kb_read``: the state of the reads of the ``/kb`` collection, or ``None`` when no read started.
    """
    records = remote_kbs.list_of_domain(conn, server.domain)
    state = remote_kbs.read_state(conn, server.domain)
    return {
        "kbs": [remote_kbs.view(kb) for kb in records],
        "kb_count": len(records) if state is not None and state.last_read_at is not None else server.shared_kb_count,
        "kb_read": None if state is None else {"last_read_at": state.last_read_at, "stored": state.stored_count, "refused": state.refused_count, "refused_code": state.refused_code, "error_count": state.error_count, "last_error": state.last_error, "last_error_at": state.last_error_at},
    }


def _matches(name: str, server: known_servers.KnownServer | None, severity: str) -> bool:
    """Tell if one row of the list is in the filter ``name``. A domain without a known server is in ``all`` and in the filter of the severity of its rule only."""
    if name == "all":
        return True
    if name in ("limit", "suspend"):
        return severity == name
    if server is None:
        return False
    if name == "claire":
        return known_servers.is_claire(server)
    if name == "unverified":
        return server.verified_at is None
    return known_servers.availability(server) == name


def _list_page(conn: sqlite3.Connection, *, name: str, query: str, cursor: str | None) -> dict[str, Any]:
    """Return the answer of the list route: the page of the filter ``name`` after ``cursor`` (a domain), and the number of servers of each filter. ``query`` (lowercase) selects the rows whose domain or software name contains it; the numbers of the filters do not depend on it."""
    servers = known_servers.list_servers(conn)
    rules = federation_store.list_moderation_rules(conn)
    rows: list[tuple[str, known_servers.KnownServer | None]] = [(server.domain, server) for server in servers]
    known = {server.domain for server in servers}
    rows += [(rule.domain, None) for rule in rules if rule.domain not in known]
    rows.sort(key=lambda row: row[0])

    def _severity(domain: str) -> str:
        # Without a rule in the table, no rule applies to a domain: the query is not necessary.
        if not rules:
            return "none"
        rule = federation_store.moderation_rule(conn, domain)
        return "none" if rule is None else rule.severity

    counts = dict.fromkeys(SERVER_FILTERS, 0)
    selected: list[tuple[str, known_servers.KnownServer | None]] = []
    for domain, server in rows:
        severity = _severity(domain)
        for candidate in SERVER_FILTERS:
            if _matches(candidate, server, severity):
                counts[candidate] += 1
        if not _matches(name, server, severity):
            continue
        if query and query not in domain and (server is None or query not in (server.software_name or "").lower()):
            continue
        if cursor is not None and domain <= cursor:
            continue
        selected.append((domain, server))
    page = selected[:SERVERS_PAGE_SIZE]
    return {
        "servers": [server_entry(conn, domain, server) for domain, server in page],
        "counts": counts,
        "filter": name,
        # The cursor of the next page (the last domain of this page), or null when this page is the last one.
        "next_cursor": page[-1][0] if len(selected) > SERVERS_PAGE_SIZE else None,
    }


def _path_domain(request: Request) -> str | None:
    """Return the normalized domain of the path, or ``None`` when the value is not a host name."""
    try:
        return federation_store.normalize_domain(request.path_params["domain"])
    except ValueError:
        return None


def _audit(ctx: AccountsContext, admin_id: int, action: str, detail: dict[str, Any]) -> None:
    auth_conn = open_auth_db(ctx)
    try:
        auth_db.record_admin_audit(auth_conn, actor_account_id=admin_id, action=action, detail=detail)
    finally:
        auth_conn.close()


def _rule_audit(rule: federation_store.ModerationRule | None) -> dict[str, Any] | None:
    """The values of a rule for the audit row. The private note and the public comment are not in the audit row."""
    return None if rule is None else {"severity": rule.severity, "reject_media": rule.reject_media, "reject_reports": rule.reject_reports, "obfuscate": rule.obfuscate}


def routes(ctx: AccountsContext) -> list[Route]:
    own_host = federation_store.iri_host(ctx.config.public_origin)

    def _admin_change_denied(request: Request, principal: Principal) -> Response | None:
        """Guards of an admin change: admin, same origin, recent authentication, in this sequence."""
        if not is_admin(principal):
            return not_found()
        if not same_origin(request):
            return json_error(403, "forbidden")
        return require_recent_auth(principal)

    async def _empty_body_denied(request: Request) -> Response | None:
        """Sealed body of an action without data: an empty object."""
        body = await read_json_body(request)
        return json_error(400, "invalid_request", fields=[]) if body else None

    # --- List and one server (design Section 10) ---

    async def servers_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()
        params = request.query_params
        # Sealed query: ``filter`` is necessary, and an unknown filter is an error, not the filter ``all``.
        if not set(params.keys()) <= {"filter", "q", "cursor"} or any(len(params.getlist(key)) != 1 for key in params.keys()):
            return json_error(400, "invalid_request", fields=["filter", "q", "cursor"])
        name = params.get("filter")
        if name is None or name not in SERVER_FILTERS:
            return json_error(400, "invalid_filter", filters=list(SERVER_FILTERS))
        filter_name: str = name
        query = (params.get("q") or "").strip().lower()
        if len(query) > _MAX_DOMAIN_LENGTH:
            return json_error(400, "invalid_q")
        cursor: str | None = None
        if "cursor" in params:
            try:
                cursor = federation_store.normalize_domain(params["cursor"])
            except ValueError:
                cursor = None
            if cursor is None or cursor != params["cursor"]:
                return json_error(400, "invalid_cursor")

        def _fetch() -> dict[str, Any]:
            conn = open_db(ctx)
            try:
                return _list_page(conn, name=filter_name, query=query, cursor=cursor)
            finally:
                conn.close()

        return JSONResponse(await asyncio.to_thread(_fetch), headers=_NO_STORE)

    async def server_get(request: Request) -> Response:
        if not is_admin(request_principal(request)):
            return not_found()
        domain = _path_domain(request)
        if domain is None:
            return json_error(400, "invalid_domain")

        def _fetch() -> dict[str, Any] | None:
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                server = known_servers.get_server(conn, domain)
                rule = federation_store.get_moderation_rule(conn, domain)
                if server is None and rule is None:
                    return None
                return {
                    "server": server_entry(conn, domain, server),
                    # The rule that is stored for this domain: the form of the console changes this one. ``server.moderation`` is the rule that applies; it can be the rule of a parent domain.
                    "rule": None if rule is None else rule_view(rule),
                    "obfuscated_domain": federation_store.obfuscated_domain(domain),
                    # The two counts only read: no write transaction is open. ``counts`` is the scope of a purge (the exact host); ``suspend_counts`` is the scope of a cleanup of ``suspend`` (the domain and each subdomain).
                    "counts": server_purge.server_counts(conn, client, domain),
                    "suspend_counts": server_purge.suspend_counts(conn, client, domain),
                    # Only a Claire server takes part in the knowledge federation.
                    "knowledge": knowledge_view(conn, server) if server is not None and known_servers.is_claire(server) else None,
                }
            finally:
                client.close()
                conn.close()

        data = await asyncio.to_thread(_fetch)
        if data is None:
            return json_error(404, "known_server_not_found")
        return JSONResponse(data, headers=_NO_STORE)

    async def servers_post(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id

        body = await read_json_body(request)
        # Sealed body: one field.
        if set(body) != {"domain"}:
            return json_error(400, "invalid_request", fields=["domain"])
        try:
            domain = federation_store.normalize_domain(body["domain"])
        except ValueError:
            return json_error(400, "invalid_domain")
        # This server is not a known server of itself.
        if domain == own_host:
            return json_error(400, "own_domain")

        def _execute() -> tuple[dict[str, Any], bool]:
            conn = open_db(ctx)
            try:
                server, made = known_servers.note_contact(conn, domain, source="admin", added_by=admin_id, now=time.time(), inbound=False)
                conn.commit()
                entry = server_entry(conn, domain, server)
            finally:
                conn.close()
            if made:
                _audit(ctx, admin_id, AUDIT_SERVER_ADD, {"domain": domain})
            return entry, made

        entry, made = await asyncio.to_thread(_execute)
        # A server that is known does not change: how it became known stays.
        return JSONResponse({"server": entry, "created": made}, status_code=201 if made else 200, headers=_NO_STORE)

    # --- Moderation rule (design Section 8) ---

    async def moderation_put(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id
        domain = _path_domain(request)
        if domain is None:
            return json_error(400, "invalid_domain")
        # A rule covers its domain and each subdomain: a rule for the host of this server or for a parent domain of it would apply to the accounts of this server.
        if own_host is not None and (domain == own_host or own_host.endswith("." + domain)):
            return json_error(400, "own_domain")

        body = await read_json_body(request)
        # Sealed body: each field is necessary, and no field has a default.
        if set(body) != MODERATION_FIELDS or not all(isinstance(body[key], bool) for key in ("reject_media", "reject_reports", "obfuscate")):
            return json_error(400, "invalid_request", fields=sorted(MODERATION_FIELDS))
        severity = body["severity"]
        if severity not in federation_store.SEVERITIES:
            return json_error(400, "invalid_severity", severities=list(federation_store.SEVERITIES))
        note = _clean_text(body["note"], NOTE_MAX_LENGTH)
        if note is None:
            return json_error(400, "invalid_note")
        public_comment = _clean_text(body["public_comment"], federation_store.PUBLIC_COMMENT_MAX_LENGTH)
        if public_comment is None:
            return json_error(400, "invalid_public_comment")

        def _execute() -> dict[str, Any]:
            now = time.time()
            cleanup: server_purge.PurgeResult | None = None
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                before, after = federation_store.set_moderation_rule(conn, domain, severity=severity, reject_media=body["reject_media"], reject_reports=body["reject_reports"], obfuscate=body["obfuscate"], note=note, public_comment=public_comment, by=admin_id, now=now)
                # A domain that gets a rule and is not a known server becomes one (design Section 10). A server that is known does not change: its source and its verification stay.
                if after is not None and known_servers.get_server(conn, domain) is None:
                    known_servers.note_contact(conn, domain, source="admin", added_by=admin_id, now=now, inbound=False)
                # The rule first, in a short transaction: from this commit the rule refuses new data of the domain, and the cleanup below holds no write lock of ``claire.db`` during its scans of ``client.db``.
                conn.commit()
                if after is not None and after.severity == "suspend":
                    # A rule with ``suspend`` deletes the data of the accounts of the domain (design Section 8.3). Each save of such a rule runs the cleanup, also when the rule had ``suspend`` before: a cleanup that stopped in the middle then completes, and a second run deletes nothing.
                    cleanup = server_purge.suspend_cleanup(conn, client, domain, now=now)
                elif after is not None and after.reject_media and not (before is not None and before.reject_media):
                    # The option "reject media files" starts: the stored media entries of the domain go (design Section 8.4).
                    cleanup = server_purge.reject_media_cleanup(client, domain)
                # ``client.db`` first, then the short deletions of ``claire.db``. When a commit fails, the admin saves the rule again and the cleanup completes.
                client.commit()
                conn.commit()
                entry = server_entry(conn, domain, known_servers.get_server(conn, domain))
            finally:
                client.close()
                conn.close()
            deleted = None if cleanup is None else dict(cleanup.deleted)
            if before != after:
                _audit(ctx, admin_id, AUDIT_SERVER_MODERATION_SET, {"domain": domain, "before": _rule_audit(before), "after": _rule_audit(after), "deleted": deleted})
            # The files of the media go after the two commits.
            files = 0 if cleanup is None else server_purge.delete_media_files(ctx.settings, cleanup.media_store_keys)
            return {"domain": domain, "before": None if before is None else rule_view(before), "after": None if after is None else rule_view(after), "deleted": deleted, "media_files_deleted": files, "server": entry}

        return JSONResponse(await asyncio.to_thread(_execute), headers=_NO_STORE)

    async def moderation_delete(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id
        domain = _path_domain(request)
        if domain is None:
            return json_error(400, "invalid_domain")

        def _execute() -> federation_store.ModerationRule | None:
            conn = open_db(ctx)
            try:
                before = federation_store.get_moderation_rule(conn, domain)
                if before is None:
                    return None
                federation_store.remove_moderation_rule(conn, domain)
                conn.commit()
            finally:
                conn.close()
            _audit(ctx, admin_id, AUDIT_SERVER_MODERATION_REMOVE, {"domain": domain, "before": _rule_audit(before)})
            return before

        before = await asyncio.to_thread(_execute)
        if before is None:
            return json_error(404, "moderation_rule_not_found")
        # No data that a ``suspend`` deleted comes back.
        return JSONResponse({"removed": True, "domain": domain, "before": rule_view(before)}, headers=_NO_STORE)

    # --- Availability and read (design Sections 6.4 and 7.1) ---

    async def delivery_restart_post(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id
        domain = _path_domain(request)
        if domain is None:
            return json_error(400, "invalid_domain")
        invalid = await _empty_body_denied(request)
        if invalid is not None:
            return invalid

        def _execute() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            try:
                if known_servers.get_server(conn, domain) is None:
                    return 404, {"error": "known_server_not_found"}
                if not known_servers.restart_delivery(conn, domain, by=f"admin:{admin_id}", now=time.time()):
                    return 409, {"error": "not_unavailable"}
                conn.commit()
                entry = server_entry(conn, domain, known_servers.get_server(conn, domain))
            finally:
                conn.close()
            _audit(ctx, admin_id, AUDIT_SERVER_DELIVERY_RESTART, {"domain": domain})
            return 200, {"server": entry}

        status_code, data = await asyncio.to_thread(_execute)
        return JSONResponse(data, status_code=status_code, headers=_NO_STORE)

    async def read_post(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id
        domain = _path_domain(request)
        if domain is None:
            return json_error(400, "invalid_domain")
        invalid = await _empty_body_denied(request)
        if invalid is not None:
            return invalid

        def _execute() -> tuple[int, dict[str, Any]]:
            conn = open_db(ctx)
            try:
                server = known_servers.get_server(conn, domain)
                if server is None:
                    return 404, {"error": "known_server_not_found"}
                # The sidecar reads no server that is suspended or ``unavailable`` (design Section 6.4 item 1): a request for such a server would wait with no end.
                if federation_store.blocking_domain(conn, domain) is not None:
                    return 409, {"error": "read_not_possible", "reason": "suspended"}
                if known_servers.availability(server) == "unavailable":
                    return 409, {"error": "read_not_possible", "reason": "unavailable"}
                known_servers.request_read(conn, domain, now=time.time())
                conn.commit()
                entry = server_entry(conn, domain, known_servers.get_server(conn, domain))
            finally:
                conn.close()
            _audit(ctx, admin_id, AUDIT_SERVER_READ_REQUEST, {"domain": domain})
            return 200, {"server": entry}

        status_code, data = await asyncio.to_thread(_execute)
        return JSONResponse(data, status_code=status_code, headers=_NO_STORE)

    # --- Purge (design Section 9) ---

    async def purge_post(request: Request) -> Response:
        principal = request_principal(request)
        denied = _admin_change_denied(request, principal)
        if denied is not None:
            return denied
        assert principal.account_id is not None
        admin_id = principal.account_id
        domain = _path_domain(request)
        if domain is None:
            return json_error(400, "invalid_domain")

        body = await read_json_body(request)
        # Sealed body: one field.
        if set(body) != {"confirm"}:
            return json_error(400, "invalid_request", fields=["confirm"])
        # The confirmation must be the domain.
        if body["confirm"] != domain:
            return json_error(400, "confirm_mismatch")
        # The host of this server is not another server: a purge of it would delete the data of the accounts of this server.
        if domain == own_host:
            return json_error(400, "own_domain")

        def _execute() -> dict[str, Any] | None:
            now = time.time()
            conn = open_db(ctx)
            client = open_client_db(ctx)
            try:
                rule = federation_store.get_moderation_rule(conn, domain)
                # A domain that has only a rule can have data from before the rule (a block of an older version deleted nothing): the purge is permitted for each domain of the list.
                if known_servers.get_server(conn, domain) is None and rule is None:
                    return None
                result = server_purge.purge_server(conn, client, domain, now=now)
                # ``client.db`` first: when the second commit fails, the server stays in the list, and the admin can start the purge again; it then completes (design Section 9 rule 4).
                client.commit()
                conn.commit()
            finally:
                client.close()
                conn.close()
            deleted = dict(result.deleted)
            _audit(ctx, admin_id, AUDIT_SERVER_PURGE, {"domain": domain, "deleted": deleted})
            # The files of the media go after the two commits.
            files = server_purge.delete_media_files(ctx.settings, result.media_store_keys)
            # The moderation rule of the domain stays (design Section 9 rule 1).
            return {"purged": True, "domain": domain, "deleted": deleted, "media_files_deleted": files, "rule": None if rule is None else rule_view(rule)}

        data = await asyncio.to_thread(_execute)
        if data is None:
            return json_error(404, "known_server_not_found")
        return JSONResponse(data, headers=_NO_STORE)

    server_path = ADMIN_SERVERS_API_PATH + "/{domain}"
    return [
        Route(ADMIN_SERVERS_API_PATH, servers_get, methods=["GET"]),
        Route(ADMIN_SERVERS_API_PATH, servers_post, methods=["POST"]),
        Route(server_path, server_get, methods=["GET"]),
        Route(server_path + "/moderation", moderation_put, methods=["PUT"]),
        Route(server_path + "/moderation", moderation_delete, methods=["DELETE"]),
        Route(server_path + "/delivery-restart", delivery_restart_post, methods=["POST"]),
        Route(server_path + "/read", read_post, methods=["POST"]),
        Route(server_path + "/purge", purge_post, methods=["POST"]),
    ]
