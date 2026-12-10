"""Collectors of the Support Bundles for ActivityPub federation state (docs/implementation/TELEMETRY.md).

Both server-wide and account-scope Support Bundles use these helpers to include sidecar self-check results, traffic counters, outbox task errors, note and reaction counts, and quote states without exposing private content, remote actor addresses, or secrets.

The diagnostic records of the heartbeat (contract 1.26: the delivery journal, the inbound signature rejections, and the inbound decisions) go into the account bundle by these rules: a delivery only when the actor of its activity is the account; a rejection host only when it is a host of a follower or of a followed account (the other hosts are a total); a decision only when its recipient or its object is the account or an object of the account. A remote server is its host only.

All database reads use read-only connections and never create absent files.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..core.timefmt import utc_text
from ..store import db as dbm

__all__ = ["collect_account_federation", "key_address_finding", "object_deliveries", "sidecar_findings"]

_HEARTBEAT_STALE_SECONDS = 120.0
_RECENT_LIMIT = 20
_DELIVERIES_LIMIT = 100
_FOLLOWER_ITEMS_LIMIT = 100
_DECISIONS_LIMIT = 50
_DIAGNOSTIC_LISTS = ("deliveries", "inbound_rejections", "inbound_rejected_by", "inbound_decisions")
# The reason of a rejection whose key host the address check of the sidecar refused (sidecar/fedify/src/diagnostics.ts).
_KEY_ADDRESS_REFUSED = "key_address_refused"


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return utc_text(float(value))


def _finding(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


def _connect(path: Path) -> sqlite3.Connection:
    return dbm.connect_existing(path, readonly=True)


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _origin_and_authority(settings: Any) -> tuple[str | None, str | None]:
    try:
        from ..api.security import WebRuntimeConfig

        cfg = WebRuntimeConfig.from_settings(settings)
        return cfg.public_origin, cfg.handle_host
    except Exception:  # noqa: BLE001
        raw = getattr(settings, "public_url", None)
        if not isinstance(raw, str) or not raw.strip():
            return None, None
        parsed = urlsplit(raw.strip().rstrip("/"))
        if not parsed.scheme or not parsed.netloc:
            return None, None
        return f"{parsed.scheme}://{parsed.netloc}", parsed.netloc


def _diagnostics(heartbeat: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]] | None:
    """The diagnostic records of a heartbeat (contract 1.26), or ``None`` for a heartbeat without them (an older sidecar)."""
    raw = _as_dict(heartbeat).get("diagnostics") if isinstance(heartbeat, dict) else None
    if not isinstance(raw, dict):
        return None
    return {key: [r for r in raw.get(key) or [] if isinstance(r, dict)] for key in _DIAGNOSTIC_LISTS}


def _url_host(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


_GATEWAY_PREFIX = "/.well-known/apgateway/"


def _url_path(url: Any) -> tuple[str, str] | None:
    """The path and the fragment of an address of this server, or ``None``. A FEP-ef61 Compatible Identifier (``/.well-known/apgateway/{did}{path}``) gives the path after the DID, so a portable actor and its objects match their ``/ap/...`` paths."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    path = parts.path
    if path.startswith(_GATEWAY_PREFIX):
        rest = path[len(_GATEWAY_PREFIX):]
        slash = rest.find("/")
        path = rest[slash:] if rest.startswith("did:") and slash > 0 else path
    return path, parts.fragment


def _delivery_item(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "at": _iso(record.get("at")),
        "host": record.get("host"),
        "inbox": record.get("inbox"),
        "kind": record.get("kind"),
        "type": record.get("type"),
        "activity_id": record.get("activity_id"),
        "object_id": record.get("object_id"),
        "signature": record.get("signature"),
        "status": record.get("status"),
        "error": record.get("error"),
        "knock": record.get("knock"),
        "attempt": record.get("attempt"),
    }


def _delivered(record: dict[str, Any]) -> bool:
    status = record.get("status")
    return isinstance(status, int) and 200 <= status < 300


def object_deliveries(heartbeat: dict[str, Any] | None, object_public_id: str) -> list[dict[str, Any]] | None:
    """The journal records of the activities of one published object (``{object}#create``, ``{object}#updates/…``, ``{object}#delete``), newest first. ``None`` when the heartbeat has no journal."""
    diagnostics = _diagnostics(heartbeat)
    if diagnostics is None:
        return None
    path = f"/ap/objects/{object_public_id}"
    out: list[dict[str, Any]] = []
    for record in diagnostics["deliveries"]:
        parts = _url_path(record.get("activity_id"))
        if parts is not None and parts[0] == path and (parts[1] in ("create", "delete") or parts[1].startswith("updates/")):
            out.append(_delivery_item(record))
    return out[:_DELIVERIES_LIMIT]


def key_address_finding(heartbeat: dict[str, Any] | None, *, visible_hosts: set[str] | None = None) -> dict[str, str] | None:
    """``INBOUND_KEY_ADDRESS_REFUSED`` for the rejections whose key host the address check refused, or ``None``. ``visible_hosts`` limits the host names in the text (the account bundle); ``None`` names each host (the server bundle)."""
    diagnostics = _diagnostics(heartbeat)
    if diagnostics is None:
        return None
    named: dict[str, int] = {}
    others = 0
    for count in diagnostics["inbound_rejected_by"]:
        if count.get("reason") != _KEY_ADDRESS_REFUSED:
            continue
        host = count.get("host")
        number = int(count.get("count") or 0)
        if isinstance(host, str) and (visible_hosts is None or host in visible_hosts):
            named[host] = named.get(host, 0) + number
        else:
            others += number
    if not named and not others:
        return None
    parts = [f"{host} ({number})" for host, number in sorted(named.items())]
    if others:
        parts.append(f"other hosts ({others})")
    return _finding(
        "INBOUND_KEY_ADDRESS_REFUSED",
        f"The address check of the sidecar refused the key host of signed inbox requests in the last 24 hours: {', '.join(parts)}. The sidecar cannot read the key, so each request of such a host gets 401. Probably the DNS of this server gives a private address for the name of the other server (split-horizon DNS): see docs/implementation/EXTERNAL_ACCESS.md.",
    )


# A Delete whose key is gone (410): a remote account deleted itself and its server sends the Delete to every server it knows. The key cannot be read any more, so the check fails; this is normal traffic of the fediverse.
_GONE_ACTOR_DELETE = ("Delete", "key_fetch_failed:410")


def _rejection_findings(rejected_count: int, diagnostics: dict[str, list[dict[str, Any]]] | None, *, name_hosts: bool) -> list[dict[str, str]]:
    """The findings of the inbound signature rejections: the total without the Deletes of gone accounts, and each rejected Follow by reason (a follower stays 'requested' on its server). ``name_hosts``: the server bundle names the host of each Follow; an account bundle does not, because the host can be of another account."""
    counts = diagnostics["inbound_rejected_by"] if diagnostics is not None else []
    gone_deletes = sum(int(c.get("count") or 0) for c in counts if (c.get("type"), c.get("reason")) == _GONE_ACTOR_DELETE)
    other = max(rejected_count - gone_deletes, 0)
    findings: list[dict[str, str]] = []
    if other > 0:
        reasons: dict[str, int] = {}
        for c in counts:
            if (c.get("type"), c.get("reason")) != _GONE_ACTOR_DELETE:
                reason = f"{c.get('type') or 'unknown type'} {c.get('reason') or 'unknown'}"
                reasons[reason] = reasons.get(reason, 0) + int(c.get("count") or 0)
        detail = f" (type and reason: {', '.join(f'{reason} {number}' for reason, number in sorted(reasons.items()))})" if reasons else ""
        gone = f" {gone_deletes} Deletes of gone remote accounts (key 410) are not in this number." if gone_deletes else ""
        findings.append(_finding("INBOUND_SIGNATURES_REJECTED", f"{other} inbound signed requests failed verification in the last 24 hours{detail}.{gone}"))
    follows: dict[str, dict[str, int]] = {}
    for c in counts:
        if c.get("type") == "Follow":
            host = str(c.get("host") or "other hosts") if name_hosts else "all hosts"
            reasons = follows.setdefault(host, {})
            reason = str(c.get("reason") or "unknown")
            reasons[reason] = reasons.get(reason, 0) + int(c.get("count") or 0)
    if follows:
        detail = "; ".join(f"{host}: " + ", ".join(f"{reason} {number}" for reason, number in sorted(reasons.items())) for host, reasons in sorted(follows.items()))
        findings.append(_finding("INBOUND_FOLLOW_REJECTED", f"Follow requests failed the signature check in the last 24 hours (host: reason count): {detail}. The remote account stays 'requested' until its server sends the Follow again and the check passes."))
    return findings


def sidecar_findings(heartbeat: dict[str, Any] | None, *, now: float, name_hosts: bool) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Summarize the Fedify sidecar heartbeat without secrets and return diagnostic findings. ``name_hosts`` is false for an account bundle (see ``_rejection_findings``)."""
    findings: list[dict[str, str]] = []
    if not isinstance(heartbeat, dict):
        findings.append(_finding("SIDECAR_HEARTBEAT_ABSENT", "The Fedify sidecar has not written a heartbeat record."))
        return {"state": "absent"}, findings

    received_raw = heartbeat.get("received_at")
    age_seconds = (now - float(received_raw)) if isinstance(received_raw, (int, float)) else None
    state = "stale" if age_seconds is None or age_seconds > _HEARTBEAT_STALE_SECONDS else "recent"
    if state == "stale":
        age_text = f"{int(age_seconds)} s" if isinstance(age_seconds, (int, float)) else "unknown"
        findings.append(_finding("SIDECAR_HEARTBEAT_STALE", f"The latest sidecar heartbeat is stale (age {age_text})."))

    self_check = _as_dict(heartbeat.get("self_check"))
    self_check_ok_raw = self_check.get("ok")
    self_check_ok = self_check_ok_raw if isinstance(self_check_ok_raw, bool) else None

    knowledge = _as_dict(heartbeat.get("knowledge_self_check"))
    failed_paths_raw = knowledge.get("failed_paths")
    failed_paths = [str(p) for p in failed_paths_raw] if isinstance(failed_paths_raw, list) else []

    if self_check_ok is False or failed_paths:
        parts: list[str] = []
        if self_check_ok is False:
            ans = _as_dict(self_check.get("answer"))
            parts.append(f"webfinger ({ans.get('problem') or 'failed'})")
        if failed_paths:
            parts.append(f"knowledge paths {failed_paths}")
        findings.append(_finding("SIDECAR_SELF_CHECK_FAILED", f"Sidecar public path self-check failed: {'; '.join(parts)}."))

    signed_raw = _as_dict(knowledge.get("signed"))
    signed_checks: dict[str, dict[str, Any]] = {}
    failed_forms: list[str] = []
    for form in ("draft_cavage", "rfc9421"):
        entry = signed_raw.get(form)
        if not isinstance(entry, dict):
            continue
        result = entry.get("result")
        answer = _as_dict(entry.get("answer"))
        problem = answer.get("problem")
        status = answer.get("status")
        signed_checks[form] = {"result": result, "problem": problem, "status": status}
        if result not in (None, "ok"):
            detail = f"{form} ({problem or result})"
            failed_forms.append(detail)
    if failed_forms:
        findings.append(_finding("SIDECAR_SIGNED_CHECK_FAILED", f"Signed self-check failed through the public origin: {', '.join(failed_forms)}."))

    traffic_raw = heartbeat.get("traffic")
    traffic: dict[str, Any] | None = None
    if isinstance(traffic_raw, dict):
        iv = _as_dict(traffic_raw.get("inbound_verified"))
        ir = _as_dict(traffic_raw.get("inbound_rejected"))
        dl = _as_dict(traffic_raw.get("deliveries"))
        failed_map = _as_dict(dl.get("failed"))
        failed_total = sum(int(v or 0) for v in failed_map.values())
        rejected_count = int(ir.get("count") or 0)
        traffic = {
            "window_seconds": traffic_raw.get("window_seconds"),
            "inbound_verified_count": int(iv.get("count") or 0),
            "inbound_verified_hosts": int(iv.get("hosts") or 0),
            "inbound_rejected_count": rejected_count,
            "deliveries_succeeded": int(dl.get("succeeded") or 0),
            "deliveries_failed_total": failed_total,
            "deliveries_failed_by_class": {str(k): int(v or 0) for k, v in failed_map.items() if int(v or 0) > 0},
        }
        if rejected_count > 0:
            findings.extend(_rejection_findings(rejected_count, _diagnostics(heartbeat), name_hosts=name_hosts))
        if failed_total > 0:
            findings.append(_finding("DELIVERIES_FAILED", f"{failed_total} outbound federation delivery attempts failed in the last 24 hours."))

    summary = {
        "state": state,
        "received_at": _iso(received_raw),
        "age_seconds": round(float(age_seconds), 1) if isinstance(age_seconds, (int, float)) else None,
        "contract_version": heartbeat.get("contract_version"),
        "sidecar_version": heartbeat.get("sidecar_version"),
        "queue_depth": heartbeat.get("queue_depth"),
        "self_check_ok": self_check_ok,
        "knowledge_self_check_failed_paths": failed_paths,
        "signed_checks": signed_checks,
        "traffic": traffic,
    }
    return summary, findings


def _group_status(conn: sqlite3.Connection, table: str, account_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT kind, status, COUNT(*), MAX(created_at) FROM {table} WHERE account_id=? GROUP BY kind, status ORDER BY kind, status",
        (account_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        group: dict[str, Any] = {"kind": str(r[0]), "status": str(r[1]), "count": int(r[2]), "newest_at": _iso(r[3])}
        if group["status"] == "rejected":
            # The error code of the newest refusal of the group: it tells the cause of now, also when the refusal is older than the period of the bundle.
            newest = conn.execute(f"SELECT error_code FROM {table} WHERE account_id=? AND kind=? AND status='rejected' ORDER BY created_at DESC, id DESC LIMIT 1", (account_id, r[0])).fetchone()
            group["newest_error_code"] = newest[0] if newest is not None else None
        out.append(group)
    return out


def _account_diagnostics(report: dict[str, Any], heartbeat: dict[str, Any] | None, *, public_id: str | None, follower_rows: list[tuple[Any, ...]], follower_hosts: set[str], following_hosts: set[str], account_objects: set[str]) -> list[dict[str, str]]:
    """Adds the diagnostic records of the account (contract 1.26) to ``report`` and gives the findings. See the module text for the rules."""
    diagnostics = _diagnostics(heartbeat)
    sidecar = report["sidecar"]
    items: list[dict[str, Any]] = [{"host": _url_host(r[0]), "inbox": "shared" if r[2] else "personal", "created_at": _iso(r[3]), "accept": "unknown"} for r in follower_rows]
    report["followers"]["items"] = items
    if diagnostics is None or public_id is None:
        if isinstance(heartbeat, dict):
            sidecar["diagnostics"] = "absent"
        return []
    sidecar["diagnostics"] = "present"
    findings: list[dict[str, str]] = []
    actor_path = f"/ap/actors/{public_id}"
    own = [r for r in diagnostics["deliveries"] if (_url_path(r.get("actor")) or ("", ""))[0] == actor_path]
    sidecar["deliveries_recent"] = [_delivery_item(r) for r in own[:_DELIVERIES_LIMIT]]

    # The newest result of the Accept of this account to each host (``{actor}#accepts/{hash}``). The journal has no follower address, so all followers on one host get the same result.
    accepts: dict[str, dict[str, Any]] = {}
    for record in own:
        parts = _url_path(record.get("activity_id"))
        host = record.get("host")
        if record.get("type") == "Accept" and parts is not None and parts[1].startswith("accepts/") and isinstance(host, str) and host not in accepts:
            accepts[host] = {"at": _iso(record.get("at")), "status": record.get("status"), "error": record.get("error"), "signature": record.get("signature"), "knock": record.get("knock"), "attempt": record.get("attempt"), "delivered": _delivered(record)}
    for item in items:
        if item["host"] in accepts:
            item["accept"] = accepts[item["host"]]
    failed = sorted(host for host, result in accepts.items() if host in follower_hosts and not result["delivered"])
    if failed:
        detail = ", ".join(f"{host} ({accepts[host]['status'] if accepts[host]['status'] is not None else accepts[host]['error']}, {accepts[host]['signature'] or 'unsigned'})" for host in failed)
        findings.append(_finding("ACCEPT_NOT_DELIVERED", f"The newest Accept of a follow request did not get a 2xx answer from: {detail}. The follower can stay in the state 'requested'."))

    visible = follower_hosts | following_hosts
    by_host: list[dict[str, Any]] = []
    other_count = 0
    other_reasons: dict[str, int] = {}
    from_followers: dict[str, dict[str, int]] = {}
    for count in diagnostics["inbound_rejected_by"]:
        host = count.get("host")
        reason = str(count.get("reason") or "unknown")
        number = int(count.get("count") or 0)
        if isinstance(host, str) and host in visible:
            by_host.append({"host": host, "reason": reason, "type": count.get("type"), "count": number, "last_at": _iso(count.get("last_at"))})
            if host in follower_hosts:
                reasons = from_followers.setdefault(host, {})
                reasons[reason] = reasons.get(reason, 0) + number
        else:
            other_count += number
            other_reasons[reason] = other_reasons.get(reason, 0) + number
    traffic = sidecar.get("traffic") if isinstance(sidecar.get("traffic"), dict) else {}
    traffic["inbound_rejected_by"] = {"hosts": by_host, "other_hosts": {"count": other_count, "by_reason": dict(sorted(other_reasons.items()))}}
    sidecar["traffic"] = traffic
    if from_followers:
        detail = "; ".join(f"{host}: " + ", ".join(f"{reason} {number}" for reason, number in sorted(reasons.items())) for host, reasons in sorted(from_followers.items()))
        findings.append(_finding("INBOUND_REJECTED_FROM_FOLLOWER_HOST", f"Signed inbox requests from the host of a follower failed the signature check in the last 24 hours (reason and count): {detail}."))
    key_address = key_address_finding(heartbeat, visible_hosts=visible)
    if key_address is not None:
        findings.append(key_address)

    decisions: list[dict[str, Any]] = []
    for record in diagnostics["inbound_decisions"]:
        parts = _url_path(record.get("object_id"))
        path = parts[0] if parts is not None else None
        if record.get("recipient") == public_id or path == actor_path or (path is not None and path.startswith("/ap/objects/") and path.rsplit("/", 1)[1] in account_objects):
            decisions.append({"at": _iso(record.get("at")), "host": record.get("host"), "inbox": record.get("inbox"), "type": record.get("type"), "decision": record.get("decision"), "reason": record.get("reason"), "object_id": record.get("object_id")})
    sidecar["inbound_decisions_recent"] = decisions[:_DECISIONS_LIMIT]
    return findings


def _decision_object_ids(heartbeat: dict[str, Any] | None) -> list[int]:
    """The numbers of the objects of this server in the inbound decisions: the account part checks which of them are objects of the account."""
    diagnostics = _diagnostics(heartbeat) or {"inbound_decisions": []}
    out: list[int] = []
    for record in diagnostics["inbound_decisions"]:
        parts = _url_path(record.get("object_id"))
        if parts is not None and parts[0].startswith("/ap/objects/") and parts[0].rsplit("/", 1)[1].isdigit():
            out.append(int(parts[0].rsplit("/", 1)[1]))
    return sorted(set(out))[:200]


def _owned_object_ids(conn: sqlite3.Connection, table: str, account_id: int, numbers: list[int]) -> set[str]:
    if not numbers:
        return set()
    marks = ",".join("?" for _ in numbers)
    return {str(r[0]) for r in conn.execute(f"SELECT public_id FROM {table} WHERE account_id=? AND public_id IN ({marks})", (account_id, *numbers))}


def _recent_errors(conn: sqlite3.Connection, table: str, account_id: int, since: float) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"SELECT kind, error_code, COUNT(*), MAX(created_at) FROM {table} WHERE account_id=? AND status='rejected' AND created_at>=? GROUP BY kind, error_code ORDER BY MAX(created_at) DESC LIMIT ?",
        (account_id, since, _RECENT_LIMIT),
    ).fetchall()
    return [{"kind": str(r[0]), "error_code": r[1], "count": int(r[2]), "last_at": _iso(r[3])} for r in rows]


def collect_account_federation(settings: Any, *, account_id: int, now: float, since: float) -> dict[str, Any]:
    """Collect ActivityPub actor, sidecar health, outbox errors, and note/reaction counts for one account."""
    from ..api.accounts_routes.console_federation_panels import actor_state
    from ..api.federation_routes import read_heartbeat
    from ..core import ids
    from ..store import accounts as accounts_store
    from ..store import federation_client as client_store
    from ..store import federation_quotes as quotes_store
    from ..store.client_db import client_db_path

    data_dir = Path(settings.data_dir)
    heartbeat = read_heartbeat(data_dir)
    sidecar_summary, findings = sidecar_findings(heartbeat, now=now, name_hosts=False)
    decision_objects = _decision_object_ids(heartbeat)
    follower_rows: list[tuple[Any, ...]] = []
    follower_hosts: set[str] = set()
    following_hosts: set[str] = set()
    account_objects: set[str] = set()
    origin, authority = _origin_and_authority(settings)

    report: dict[str, Any] = {
        "findings": findings,
        "actor": {},
        "sidecar": sidecar_summary,
        "followers": {"total": 0},
        "published_objects": {"total": 0, "withdrawn": 0},
        "outbox_tasks": {"by_kind_status": [], "recent_errors": []},
        "client_db": "absent",
    }

    claire = _connect(Path(settings.db_file))
    try:
        account = accounts_store.AccountStore(claire).get(account_id)
        a_state = actor_state(account)
        is_actor = a_state == "active"
        public_id = str(account.public_id) if account.public_id is not None else None
        actor_id = f"{origin}/ap/actors/{public_id}" if (origin and public_id) else None
        handle = f"@{account.username}@{authority}" if (account.username and authority) else None
        report["actor"] = {
            "public_id": public_id,
            "is_actor": is_actor,
            "actor_state": a_state,
            "discoverable": bool(account.profile_public),
            "handle": handle,
            "actor_id": actor_id,
        }
        if not is_actor:
            findings.append(_finding("ACCOUNT_NOT_ACTOR", f"Account is not an active federation actor (state: {a_state})."))

        tables = _tables(claire)
        if "federation_followers" in tables:
            report["followers"] = {"total": int(claire.execute("SELECT COUNT(*) FROM federation_followers WHERE account_id=?", (account_id,)).fetchone()[0])}
            # Only the host of each follower goes into the bundle, never its actor or inbox address.
            follower_hosts = {h for (iri,) in claire.execute("SELECT actor_iri FROM federation_followers WHERE account_id=?", (account_id,)) if (h := _url_host(iri))}
            follower_rows = claire.execute("SELECT actor_iri, inbox_iri, shared_inbox_iri, created_at FROM federation_followers WHERE account_id=? ORDER BY created_at DESC LIMIT ?", (account_id, _FOLLOWER_ITEMS_LIMIT)).fetchall()
        if "federation_objects" in tables:
            # ``total`` has each object row; ``withdrawn`` has the rows of a withdrawn publication (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7), which no list of published documents shows. A database from before version 67 has no such column.
            has_withdrawn = any(row[1] == "withdrawn_at" for row in claire.execute("PRAGMA table_info(federation_objects)"))
            total, withdrawn = claire.execute(f"SELECT COUNT(*), {'COUNT(withdrawn_at)' if has_withdrawn else '0'} FROM federation_objects WHERE account_id=?", (account_id,)).fetchone()
            report["published_objects"] = {"total": int(total), "withdrawn": int(withdrawn)}
            account_objects |= _owned_object_ids(claire, "federation_objects", account_id, decision_objects)
        if "federation_outbox" in tables:
            report["outbox_tasks"] = {
                "by_kind_status": _group_status(claire, "federation_outbox", account_id),
                "recent_errors": _recent_errors(claire, "federation_outbox", account_id, since),
            }
            # The finding counts the period of the bundle only, as `recent_errors` does: an old refusal stays in `by_kind_status` and is not a problem of now.
            rejected_outbox = int(claire.execute("SELECT COUNT(*) FROM federation_outbox WHERE account_id=? AND status='rejected' AND created_at>=?", (account_id, since)).fetchone()[0])
            if rejected_outbox > 0:
                findings.append(_finding("OUTBOX_TASKS_REJECTED", f"{rejected_outbox} account outbox tasks were rejected in the period of the bundle."))
    finally:
        claire.close()

    def _with_diagnostics() -> dict[str, Any]:
        findings.extend(_account_diagnostics(report, heartbeat, public_id=report["actor"].get("public_id"), follower_rows=follower_rows, follower_hosts=follower_hosts, following_hosts=following_hosts, account_objects=account_objects))
        return report

    cpath = client_db_path(settings.db_file)
    if not cpath.is_file():
        return _with_diagnostics()

    client = _connect(cpath)
    try:
        ctables = _tables(client)
        if not ({"federation_following", "federation_client_outbox", "federation_timeline_items"} & ctables):
            report["client_db"] = "no_federation_tables"
            return _with_diagnostics()
        report["client_db"] = "present"

        if "federation_following" in ctables:
            frows = client.execute("SELECT state, COUNT(*) FROM federation_following WHERE account_id=? GROUP BY state ORDER BY state", (account_id,)).fetchall()
            report["following"] = {"by_state": {str(r[0]): int(r[1]) for r in frows}}
            following_hosts = {h for (iri,) in client.execute("SELECT actor_iri FROM federation_following WHERE account_id=? AND actor_iri IS NOT NULL", (account_id,)) if (h := _url_host(iri))}
        if "federation_notes" in ctables:
            account_objects |= _owned_object_ids(client, "federation_notes", account_id, decision_objects)

        if "federation_client_outbox" in ctables:
            report["client_outbox_tasks"] = {
                "by_kind_status": _group_status(client, "federation_client_outbox", account_id),
                "recent_errors": _recent_errors(client, "federation_client_outbox", account_id, since),
            }
            rejected_client = int(client.execute("SELECT COUNT(*) FROM federation_client_outbox WHERE account_id=? AND status='rejected' AND created_at>=?", (account_id, since)).fetchone()[0])
            if rejected_client > 0:
                findings.append(_finding("CLIENT_OUTBOX_TASKS_REJECTED", f"{rejected_client} client outbox tasks were rejected in the period of the bundle."))

        if "federation_timeline_items" in ctables:
            trow = client.execute(
                "SELECT COUNT(*), SUM(CASE WHEN received_at>=? THEN 1 ELSE 0 END), SUM(mention) FROM federation_timeline_items WHERE account_id=?",
                (since, account_id),
            ).fetchone()
            report["timeline"] = {"total": int(trow[0]), "received_in_period": int(trow[1] or 0), "mentions": int(trow[2] or 0)}

        if "federation_notes" in ctables:
            nrow = client.execute(
                "SELECT COUNT(*), SUM(CASE WHEN deleted_at IS NULL THEN 1 ELSE 0 END), SUM(CASE WHEN deleted_at IS NOT NULL THEN 1 ELSE 0 END), SUM(CASE WHEN published_at>=? THEN 1 ELSE 0 END) FROM federation_notes WHERE account_id=?",
                (since, account_id),
            ).fetchone()
            recent_rows = client.execute(
                "SELECT public_id, published_at, updated_at, edited_at, deleted_at, quote_policy FROM federation_notes WHERE account_id=? ORDER BY published_at DESC, public_id DESC LIMIT ?",
                (account_id, _RECENT_LIMIT),
            ).fetchall()
            note_ids = [int(r[0]) for r in recent_rows]
            reactions = client_store.count_object_reactions(client, note_ids) if "federation_object_reactions" in ctables else {}
            quotes = quotes_store.count_approved_quotes(client, note_ids) if "federation_quote_authorizations" in ctables else {}
            report["notes"] = {
                "total": int(nrow[0]),
                "active": int(nrow[1] or 0),
                "deleted": int(nrow[2] or 0),
                "published_in_period": int(nrow[3] or 0),
                "recent": [
                    {
                        "public_id": ids.format_public_id(int(r[0])),
                        "published_at": _iso(r[1]),
                        "updated_at": _iso(r[2]),
                        "edited_at": _iso(r[3]),
                        "deleted_at": _iso(r[4]),
                        "quote_policy": str(r[5]),
                        "likes": int((reactions.get(int(r[0])) or {}).get("like", 0)),
                        "announces": int((reactions.get(int(r[0])) or {}).get("announce", 0)),
                        "quotes": int(quotes.get(int(r[0]), 0)),
                    }
                    for r in recent_rows
                ],
            }

        if "federation_object_reactions" in ctables:
            rrows = client.execute("SELECT kind, COUNT(*), MAX(received_at) FROM federation_object_reactions WHERE account_id=? GROUP BY kind ORDER BY kind", (account_id,)).fetchall()
            rin = client.execute("SELECT COUNT(*), MAX(received_at) FROM federation_object_reactions WHERE account_id=? AND received_at>=?", (account_id, since)).fetchone()
            report["reactions"] = {
                "by_kind": {str(r[0]): int(r[1]) for r in rrows},
                "received_in_period": int(rin[0]),
                "newest_at": _iso(rin[1]),
            }

        if "federation_quote_authorizations" in ctables:
            qrows = client.execute("SELECT state, COUNT(*) FROM federation_quote_authorizations WHERE account_id=? GROUP BY state ORDER BY state", (account_id,)).fetchall()
            report["quotes"] = {"by_state": {str(r[0]): int(r[1]) for r in qrows}}
    finally:
        client.close()
    return _with_diagnostics()
