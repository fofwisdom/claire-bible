"""Document merge sweep runner, schedule helpers, circuit breaker, notifications, and label report (docs/design/DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Sections 6.3, 6.4, 7.4, 10.3, 13, 19 DM4/DM8).

A sweep never runs inside an ingest. ProviderUnavailableError fails without fallback (PRINCIPLES C2).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core import ids
from ..store import document_merge as store_dm
from ..store import pair_review
from ..store.knowledge_base import kb_label
from . import document_merge as dm
from .document_merge_engine import (
    DOCUMENT_MERGE_PROMPT_VERSION,
    MERGE_RELATIONS,
    DocumentMergeCandidateDoc,
    DocumentMergeValidationResult,
    evaluate_document_merge,
)
from .provider import get_provider

logger = logging.getLogger(__name__)


class SweepRunning(RuntimeError):
    """A document merge sweep is already running in this process."""


_SWEEP_LOCK = threading.Lock()


def sweep_is_running() -> bool:
    """Return True while a document merge sweep runs or is reserved in this process."""
    return _SWEEP_LOCK.locked()


def reserve_sweep() -> bool:
    """Acquire the process sweep lock without blocking. Return False if already held."""
    return _SWEEP_LOCK.acquire(blocking=False)


def release_reserved_sweep() -> None:
    """Release a sweep lock acquired by ``reserve_sweep`` when a scheduled run aborts before starting."""
    _SWEEP_LOCK.release()


@dataclass
class SweepResult:
    """Structured result of a document merge sweep or dry run."""

    run_id: int
    trigger: str
    kb_scope: str
    kb_ids: list[int]
    dry_run: bool = False
    detected: int = 0
    evaluated: int = 0
    model_calls: int = 0
    proposals_created: int = 0
    split_proposals_created: int = 0
    non_merge_judgements: int = 0
    invalid_judgements: int = 0
    deferred: int = 0
    closed: int = 0
    errors: int = 0
    circuit_open: bool = False
    limit_reached: bool = False
    estimated_calls: int = 0
    open_candidates: int = 0
    created_proposal_ids: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "trigger": self.trigger,
            "kb_scope": self.kb_scope,
            "kb_ids": list(self.kb_ids),
            "dry_run": self.dry_run,
            "detected": self.detected,
            "evaluated": self.evaluated,
            "model_calls": self.model_calls,
            "proposals_created": self.proposals_created,
            "split_proposals_created": self.split_proposals_created,
            "non_merge_judgements": self.non_merge_judgements,
            "invalid_judgements": self.invalid_judgements,
            "deferred": self.deferred,
            "closed": self.closed,
            "errors": self.errors,
            "circuit_open": self.circuit_open,
            "limit_reached": self.limit_reached,
            "estimated_calls": self.estimated_calls,
            "open_candidates": self.open_candidates,
            "created_proposal_ids": list(self.created_proposal_ids),
        }


def _all_kb_ids(conn: sqlite3.Connection) -> list[int]:
    return [int(r[0]) for r in conn.execute("SELECT id FROM knowledge_bases ORDER BY id ASC").fetchall()]


def _db_file_path(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA database_list").fetchone()
    if row is None or len(row) < 3:
        return ""
    return str(row[2] or "")


def notify_proposals_created(conn: sqlite3.Connection, *, kb_id: int, proposal_ids: Sequence[int]) -> None:
    """Emit ``document_merge_proposed`` after commit. Personal KBs notify only the owner; shared KBs notify ``kb_people_managers``."""
    if not proposal_ids:
        return
    try:
        db_file = _db_file_path(conn)
        if not db_file:
            return
        row = conn.execute("SELECT label, number, is_personal, account_id FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
        if row is None:
            return
        is_personal = bool(row["is_personal"])
        label = kb_label(str(row["label"] or ""), is_personal=is_personal)
        latest_pid = int(proposal_ids[-1])
        from .. import notifications

        if is_personal:
            owner_id = row["account_id"]
            if owner_id is None:
                return
            recipients = [int(owner_id)]
            target = f"/settings/kb?tab=personal&proposal={latest_pid}"
        else:
            if row["number"] is None:
                return
            number = ids.format_public_id(int(row["number"]))
            recipients = notifications.kb_people_managers(conn, int(kb_id))
            target = f"/syndication?stage=contribute&tab=kb_manage&kb={number}&subtab=merge&proposal={latest_pid}"

        notifications.emit(
            db_file,
            kind="document_merge_proposed",
            account_ids=recipients,
            target=target,
            params={"kb": label},
            group=f"kb:{int(kb_id)}",
            events=len(proposal_ids),
        )
    except Exception:  # noqa: BLE001 - notification failure never stops the sweep
        logger.warning("document merge notification failed for kb_id=%s", kb_id, exc_info=True)


def _fetch_candidate_docs(conn: sqlite3.Connection, kb_id: int, member_ids: Sequence[str]) -> tuple[list[DocumentMergeCandidateDoc], dict[str, str], dict[str, dict[str, Any]]]:
    if not member_ids:
        return [], {}, {}
    ph = ",".join("?" for _ in member_ids)
    rows = conn.execute(
        f"SELECT id, kb_id, url, canonical_url, title, author, published_at, fetched_at, raw_text, source_type, content_hash, meta, hidden, extraction_status "
        f"FROM documents WHERE kb_id=? AND id IN ({ph})",
        (int(kb_id), *member_ids),
    ).fetchall()
    by_id: dict[str, dict[str, Any]] = {}
    for r in rows:
        item = {k: r[k] for k in r.keys()}
        by_id[str(item["id"])] = item

    docs: list[DocumentMergeCandidateDoc] = []
    hashes: dict[str, str] = {}
    for did in member_ids:
        item = by_id.get(str(did))
        if item is None:
            continue
        meta_dict: dict[str, Any] = {}
        if item.get("meta"):
            try:
                parsed = json.loads(item["meta"])
                if isinstance(parsed, dict):
                    meta_dict = parsed
            except (TypeError, ValueError):
                pass
        raw_text = str(item.get("raw_text") or "")
        ch = str(item.get("content_hash") or "")
        hashes[str(did)] = ch
        docs.append(
            DocumentMergeCandidateDoc(
                document_id=str(did),
                title=str(item.get("title") or ""),
                url=str(item.get("canonical_url") or item.get("url") or ""),
                source_type=str(item.get("source_type") or ""),
                author=str(item.get("author") or ""),
                published_at=str(item.get("published_at") or ""),
                fetched_at=item.get("fetched_at"),
                content_hash=ch,
                raw_text=raw_text,
                raw_length=len(raw_text),
                summary=str(meta_dict.get("summary") or ""),
            )
        )
    return docs, hashes, by_id


def _active_exclusions_for_members(conn: sqlite3.Connection, *, kb_id: int, member_ids: Sequence[str], current_hashes: dict[str, str]) -> list[list[str]]:
    member_set = set(member_ids)
    out: list[list[str]] = []
    for excl in store_dm.list_exclusions(conn, kb_id=kb_id):
        e_members = [str(m) for m in excl.get("member_ids") or []]
        if not e_members or not set(e_members).issubset(member_set):
            continue
        e_hashes = excl.get("content_hashes") or {}
        if all(str(e_hashes.get(m) or "") == current_hashes.get(m, "") for m in e_members):
            out.append(e_members)
    return out


def _judgement_payload(validation: DocumentMergeValidationResult, *, non_merge: bool = False, below_threshold: bool = False) -> dict[str, Any]:
    if validation.judgement is None:
        return {
            "valid": False,
            "failure_reasons": list(validation.failure_reasons),
            "rationale": validation.sanitized_rationale,
        }
    j = validation.judgement
    return {
        "valid": True,
        "relation": j.relation,
        "confidence": j.confidence,
        "members": list(j.members),
        "order": list(j.order) if j.order is not None else None,
        "title": validation.sanitized_title,
        "source_document_id": j.source_document_id,
        "target_document_id": j.target_document_id,
        "directional_relation": j.directional_relation,
        "rationale": validation.sanitized_rationale,
        "verified_quotes": dict(validation.verified_quotes),
        "non_merge": non_merge,
        "below_threshold": below_threshold,
    }


def _provider_identity(provider: Any) -> tuple[str, str]:
    prov_name = str(getattr(provider, "name", "unknown") or "unknown")
    model_name = str(getattr(provider, "model", "") or "")
    return prov_name, model_name


def _previous_error_streak(conn: sqlite3.Connection, scope: str) -> int:
    row = conn.execute(
        "SELECT consecutive_errors FROM document_merge_runs WHERE kb_scope=? AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1",
        (scope,),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def _circuit_open_for_scope(conn: sqlite3.Connection, scope: str, now: float) -> bool:
    if store_dm.is_circuit_breaker_open(conn, kb_scope=scope, now=now)[0]:
        return True
    if scope != "all" and store_dm.is_circuit_breaker_open(conn, kb_scope="all", now=now)[0]:
        return True
    return False


def _dry_run_sweep(conn: sqlite3.Connection, *, ids: list[int], trigger: str, scope: str, max_calls: int) -> SweepResult:
    result = SweepResult(run_id=0, trigger=trigger, kb_scope=scope, kb_ids=ids, dry_run=True)
    eligible = 0
    for kb_id in ids:
        candidates = store_dm.list_candidates(conn, kb_id=kb_id, open_only=True)
        result.open_candidates += len(candidates)
        for cand in candidates:
            signals = cand.get("signals")
            if isinstance(signals, dict) and signals.get("reverify_merge_id") is not None:
                eligible += 1
                continue
            cand_kind = str(signals.get("kind") or "duplicate") if isinstance(signals, dict) else "duplicate"
            if cand_kind not in store_dm.MERGE_KINDS:
                cand_kind = "duplicate"
            inv_status, _reason, _ = dm.check_candidate_invariants(conn, kb_id=kb_id, kind=cand_kind, member_ids=cand["member_ids"], allow_supersede=True, is_followup=cand.get("parent_proposal_id") is not None)
            if inv_status == "wait":
                result.deferred += 1
            elif inv_status == "close":
                result.closed += 1
            else:
                eligible += 1
    result.estimated_calls = min(eligible, max_calls)
    return result


def run_sweep(
    conn: sqlite3.Connection,
    *,
    trigger: str = "manual",
    kb_ids: Sequence[int] | None = None,
    provider: Any | None = None,
    settings: Any | None = None,
    limit: int | None = None,
    data_dir: Path | str | None = None,
    detect_first: bool = True,
    dry_run: bool = False,
    reserved: bool = False,
    now: float | None = None,
) -> SweepResult:
    """Run one document merge sweep across all or selected knowledge bases.

    Acquires the in-process sweep lock (unless ``reserved=True``). Checks Section 6.2 invariants before calling ``provider.judge_document_merge``.
    Raises ``ProviderUnavailableError`` / ``ProviderPolicyError`` without fallback (PRINCIPLES C2).
    """
    if not reserved and not _SWEEP_LOCK.acquire(blocking=False):
        raise SweepRunning("A document merge sweep is already running in this process.")
    try:
        if trigger not in store_dm.RUN_TRIGGERS:
            raise ValueError(f"unknown run trigger: {trigger!r}")
        if limit is not None and limit < 0:
            raise ValueError("limit must be 0 or more")

        ts = time.time() if now is None else float(now)
        dm_settings = dm.read_settings(conn)
        ids = _all_kb_ids(conn) if kb_ids is None else [int(k) for k in dict.fromkeys(kb_ids)]
        scope = "all" if kb_ids is None else ",".join(str(k) for k in ids)
        max_calls = int(limit) if limit is not None else int(dm_settings[dm.KEY_MAX_CALLS_PER_RUN])
        conf_threshold = float(dm_settings[dm.KEY_CONFIDENCE_THRESHOLD])

        if dry_run:
            return _dry_run_sweep(conn, ids=ids, trigger=trigger, scope=scope, max_calls=max_calls)

        if _circuit_open_for_scope(conn, scope, ts):
            return SweepResult(run_id=0, trigger=trigger, kb_scope=scope, kb_ids=ids, circuit_open=True)

        from ..accounts.provider_policy import ProviderPolicyError
        from ..core.config import ProviderUnavailableError

        eff_settings = settings
        if eff_settings is None and provider is None:
            from ..core.config import get_settings

            eff_settings = get_settings()
        eff_provider = provider if provider is not None else get_provider(eff_settings)
        eff_data_dir = data_dir if data_dir is not None else getattr(eff_settings, "data_dir", None)
        prov_name, model_name = _provider_identity(eff_provider)

        streak = _previous_error_streak(conn, scope)
        run_id = store_dm.start_run(conn, trigger=trigger, kb_scope=scope, now=ts)
        conn.commit()
        result = SweepResult(run_id=run_id, trigger=trigger, kb_scope=scope, kb_ids=ids)
        run_closed = False

        try:
            if detect_first:
                for kb_id in ids:
                    det = dm.detect_candidates_for_kb(conn, kb_id, now=ts)
                    result.detected += len(det.created)

            for kb_id in ids:
                if result.circuit_open or result.limit_reached:
                    break
                open_cands = list(reversed(store_dm.list_candidates(conn, kb_id=kb_id, open_only=True)))
                result.open_candidates += len(open_cands)
                kb_proposal_ids: list[int] = []

                for cand in open_cands:
                    if result.model_calls >= max_calls:
                        result.limit_reached = True
                        break
                    if result.circuit_open:
                        break

                    signals = cand.get("signals")
                    is_reverify = isinstance(signals, dict) and signals.get("reverify_merge_id") is not None
                    member_ids = [str(m) for m in cand["member_ids"]]
                    cand_kind = str(signals.get("kind") or "duplicate") if isinstance(signals, dict) else "duplicate"
                    if cand_kind not in store_dm.MERGE_KINDS:
                        cand_kind = "duplicate"

                    if is_reverify:
                        assert isinstance(signals, dict)
                        merge_id = int(signals["reverify_merge_id"])
                        merge = store_dm.get_merge(conn, merge_id)
                        if merge is None or merge["split_at"] is not None:
                            store_dm.set_candidate_status(conn, cand["id"], "closed", close_reason="merge_already_split", expect="open", now=ts)
                            conn.commit()
                            result.closed += 1
                            continue
                        docs, current_hashes, raw_rows = _fetch_candidate_docs(conn, kb_id, member_ids)
                        if len(docs) != len(member_ids):
                            store_dm.set_candidate_status(conn, cand["id"], "closed", close_reason="document_not_found", expect="open", now=ts)
                            conn.commit()
                            result.closed += 1
                            continue
                        if any(str(raw_rows[d].get("extraction_status") or "extracted") == "pending" for d in member_ids):
                            result.deferred += 1
                            continue
                        rejected_ids = None
                        rejected_note = None
                        active_excls: list[list[str]] = []
                    else:
                        is_followup = cand.get("parent_proposal_id") is not None
                        inv_status, fail_reason, _ = dm.check_candidate_invariants(conn, kb_id=kb_id, kind=cand_kind, member_ids=member_ids, allow_supersede=True, is_followup=is_followup)
                        if inv_status == "wait":
                            result.deferred += 1
                            continue
                        if inv_status == "close":
                            store_dm.set_candidate_status(conn, cand["id"], "closed", close_reason=fail_reason, expect="open", now=ts)
                            conn.commit()
                            result.closed += 1
                            continue
                        docs, current_hashes, _ = _fetch_candidate_docs(conn, kb_id, member_ids)
                        if len(docs) != len(member_ids):
                            store_dm.set_candidate_status(conn, cand["id"], "closed", close_reason="document_not_found", expect="open", now=ts)
                            conn.commit()
                            result.closed += 1
                            continue
                        rejected_ids = None
                        rejected_note = None
                        if cand.get("parent_proposal_id") is not None:
                            parent = store_dm.get_proposal(conn, int(cand["parent_proposal_id"]))
                            if parent is not None:
                                rejected_ids = list(parent["member_ids"])
                            elif isinstance(signals, dict) and isinstance(signals.get("rejected_members"), list):
                                rejected_ids = [str(x) for x in signals["rejected_members"]]
                            if isinstance(signals, dict) and signals.get("verdict_note"):
                                rejected_note = str(signals["verdict_note"])
                        active_excls = _active_exclusions_for_members(conn, kb_id=kb_id, member_ids=member_ids, current_hashes=current_hashes)

                    result.evaluated += 1
                    result.model_calls += 1
                    try:
                        validation = evaluate_document_merge(
                            eff_provider,
                            docs,
                            data_dir=eff_data_dir,
                            kb_id=kb_id,
                            candidate_id=int(cand["id"]),
                            candidate_kind=cand_kind,
                            signals=signals if isinstance(signals, (dict, list)) else None,
                            rejected_member_ids=rejected_ids,
                            rejected_note=rejected_note,
                            active_exclusions=active_excls or None,
                        )
                    except (ProviderUnavailableError, ProviderPolicyError):
                        result.errors += 1
                        streak += 1
                        if streak >= store_dm.CIRCUIT_BREAKER_THRESHOLD:
                            result.circuit_open = True
                            store_dm.finish_run(conn, run_id, status="cooldown", consecutive_errors=streak, cooldown_until=ts + store_dm.CIRCUIT_BREAKER_COOLDOWN_SECONDS, now=ts)
                        else:
                            store_dm.finish_run(conn, run_id, status="error", consecutive_errors=streak, cooldown_until=None, now=ts)
                        conn.commit()
                        run_closed = True
                        raise
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("document merge evaluation error on candidate %s: %s: %s", cand["id"], type(exc).__name__, exc)
                        result.errors += 1
                        streak += 1
                        if streak >= store_dm.CIRCUIT_BREAKER_THRESHOLD:
                            result.circuit_open = True
                            break
                        continue

                    streak = 0
                    if is_reverify:
                        assert isinstance(signals, dict)
                        merge_id = int(signals["reverify_merge_id"])
                        if not validation.valid or validation.judgement is None:
                            store_dm.create_proposal(
                                conn,
                                kb_id=kb_id,
                                candidate_id=int(cand["id"]),
                                kind="split",
                                member_ids=member_ids,
                                member_content_hashes=current_hashes,
                                merge_id=merge_id,
                                judgement=_judgement_payload(validation),
                                provider=prov_name,
                                model=model_name,
                                prompt_version=DOCUMENT_MERGE_PROMPT_VERSION,
                                status="invalid",
                                now=ts,
                            )
                            store_dm.set_candidate_status(conn, cand["id"], "judged", close_reason="invalid", expect="open", now=ts)
                            conn.commit()
                            result.invalid_judgements += 1
                            continue
                        j = validation.judgement
                        cohesive = j.relation == cand_kind and set(j.members) == set(member_ids) and j.confidence >= conf_threshold
                        if cohesive:
                            store_dm.set_candidate_status(conn, cand["id"], "judged", close_reason="reverify_cohesive", expect="open", now=ts)
                            conn.commit()
                            continue
                        pid = store_dm.create_proposal(
                            conn,
                            kb_id=kb_id,
                            candidate_id=int(cand["id"]),
                            kind="split",
                            member_ids=member_ids,
                            member_content_hashes=current_hashes,
                            merge_id=merge_id,
                            judgement=_judgement_payload(validation),
                            directional_relation=j.directional_relation,
                            provider=prov_name,
                            model=model_name,
                            prompt_version=DOCUMENT_MERGE_PROMPT_VERSION,
                            status="open",
                            now=ts,
                        )
                        store_dm.set_candidate_status(conn, cand["id"], "judged", close_reason="proposed:split", expect="open", now=ts)
                        conn.commit()
                        result.proposals_created += 1
                        result.split_proposals_created += 1
                        result.created_proposal_ids.append(pid)
                        kb_proposal_ids.append(pid)
                        continue

                    if not validation.valid or validation.judgement is None:
                        store_dm.create_proposal(
                            conn,
                            kb_id=kb_id,
                            candidate_id=int(cand["id"]),
                            kind=cand_kind,
                            member_ids=member_ids,
                            member_content_hashes=current_hashes,
                            judgement=_judgement_payload(validation),
                            provider=prov_name,
                            model=model_name,
                            prompt_version=DOCUMENT_MERGE_PROMPT_VERSION,
                            status="invalid",
                            now=ts,
                        )
                        store_dm.set_candidate_status(conn, cand["id"], "judged", close_reason="invalid", expect="open", now=ts)
                        conn.commit()
                        result.invalid_judgements += 1
                        continue

                    j = validation.judgement
                    if j.relation in MERGE_RELATIONS and j.confidence >= conf_threshold:
                        prop_hashes = {did: current_hashes[did] for did in j.members}
                        order_list = list(j.order) if j.relation == "compilation" and j.order else None
                        pid = store_dm.create_proposal(
                            conn,
                            kb_id=kb_id,
                            candidate_id=int(cand["id"]),
                            kind=j.relation,
                            member_ids=j.members,
                            member_content_hashes=prop_hashes,
                            order=order_list,
                            title=validation.sanitized_title,
                            judgement=_judgement_payload(validation),
                            directional_relation=j.directional_relation,
                            provider=prov_name,
                            model=model_name,
                            prompt_version=DOCUMENT_MERGE_PROMPT_VERSION,
                            status="open",
                            now=ts,
                        )
                        store_dm.set_candidate_status(conn, cand["id"], "judged", close_reason=f"proposed:{j.relation}", expect="open", now=ts)
                        conn.commit()
                        result.proposals_created += 1
                        result.created_proposal_ids.append(pid)
                        kb_proposal_ids.append(pid)
                    else:
                        is_non_merge = j.relation not in MERGE_RELATIONS
                        below_thresh = j.relation in MERGE_RELATIONS and j.confidence < conf_threshold
                        prop_hashes = {did: current_hashes[did] for did in j.members}
                        store_dm.create_proposal(
                            conn,
                            kb_id=kb_id,
                            candidate_id=int(cand["id"]),
                            kind=cand_kind,
                            member_ids=j.members,
                            member_content_hashes=prop_hashes,
                            judgement=_judgement_payload(validation, non_merge=is_non_merge, below_threshold=below_thresh),
                            directional_relation=j.directional_relation,
                            provider=prov_name,
                            model=model_name,
                            prompt_version=DOCUMENT_MERGE_PROMPT_VERSION,
                            status="expired",
                            now=ts,
                        )
                        close_reason = f"judgement:{j.relation}" if is_non_merge else "below_threshold"
                        store_dm.set_candidate_status(conn, cand["id"], "judged", close_reason=close_reason, expect="open", now=ts)
                        conn.commit()
                        result.non_merge_judgements += 1

                if kb_proposal_ids:
                    notify_proposals_created(conn, kb_id=kb_id, proposal_ids=kb_proposal_ids)
        finally:
            if not run_closed:
                if conn.in_transaction:
                    conn.rollback()
                if result.circuit_open or streak >= store_dm.CIRCUIT_BREAKER_THRESHOLD:
                    store_dm.finish_run(conn, run_id, status="cooldown", consecutive_errors=streak, cooldown_until=ts + store_dm.CIRCUIT_BREAKER_COOLDOWN_SECONDS, now=ts)
                elif streak > 0:
                    store_dm.finish_run(conn, run_id, status="error", consecutive_errors=streak, cooldown_until=None, now=ts)
                else:
                    store_dm.finish_run(conn, run_id, status="done", consecutive_errors=0, cooldown_until=None, now=ts)
                conn.commit()

        return result
    finally:
        _SWEEP_LOCK.release()


def sweep_due(conn: sqlite3.Connection, *, now: float | None = None) -> tuple[bool, str]:
    """Return ``(due, reason)`` for the scheduled document merge sweep (off by default)."""
    settings = dm.read_settings(conn)
    if not settings[dm.KEY_SWEEP_ENABLED]:
        return False, "sweep_disabled"
    ts = time.time() if now is None else float(now)
    if _circuit_open_for_scope(conn, "all", ts):
        return False, "circuit_open"
    hours = float(settings[dm.KEY_SWEEP_INTERVAL_HOURS])
    last = store_dm.latest_run(conn, kb_scope="all")
    if last is not None and ts - float(last["started_at"]) < hours * 3600.0:
        return False, "not_due"
    return True, "due"


def report(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return per-kind proposal precision labels, status counts, run status, and circuit state (Section 13, DM8)."""
    proposals = conn.execute("SELECT id, kind, status FROM document_merge_proposals ORDER BY id ASC").fetchall()
    bad_split_proposals = {
        int(r[0])
        for r in conn.execute(
            "SELECT DISTINCT proposal_id FROM document_merges WHERE proposal_id IS NOT NULL AND split_reason IN ('person', 'proposal')"
        ).fetchall()
    }
    by_kind: dict[str, dict[str, int]] = {
        kind: {"apply": 0, "reject": 0, "split_wrong": 0, "open": 0, "invalid": 0, "expired": 0}
        for kind in store_dm.PROPOSAL_KINDS
    }
    status_counts: Counter[str] = Counter()
    for row in proposals:
        pid = int(row["id"])
        kind = str(row["kind"])
        status = str(row["status"])
        status_counts[status] += 1
        bucket = by_kind.setdefault(kind, {"apply": 0, "reject": 0, "split_wrong": 0, "open": 0, "invalid": 0, "expired": 0})
        if status == "applied":
            if pid in bad_split_proposals:
                bucket["split_wrong"] += 1
            else:
                bucket["apply"] += 1
        elif status == "rejected":
            bucket["reject"] += 1
        elif status in bucket:
            bucket[status] += 1

    classes: dict[str, Any] = {}
    for kind, counts in by_kind.items():
        correct = counts["apply"]
        wrong = counts["reject"] + counts["split_wrong"]
        total = correct + wrong
        classes[kind] = {
            "labels": total,
            "correct": correct,
            "wrong": wrong,
            "by_outcome": {"apply": counts["apply"], "reject": counts["reject"], "split": counts["split_wrong"]},
            "precision": round(correct / total, 4) if total > 0 else None,
            "precision_low95": pair_review.wilson_low(correct, total) if total > 0 else None,
            "open": counts["open"],
            "invalid": counts["invalid"],
            "non_merge_or_expired": counts["expired"],
        }

    cand_counts = dict(sorted(Counter(str(r[0]) for r in conn.execute("SELECT status FROM document_merge_candidates").fetchall()).items()))
    open_merges = int(conn.execute("SELECT COUNT(*) FROM document_merges WHERE split_at IS NULL").fetchone()[0])
    split_merges = int(conn.execute("SELECT COUNT(*) FROM document_merges WHERE split_at IS NOT NULL").fetchone()[0])
    last_run = store_dm.latest_run(conn)
    circuit_open, cooldown_until = store_dm.is_circuit_breaker_open(conn)

    return {
        "kinds": classes,
        "proposal_status": dict(sorted(status_counts.items())),
        "candidate_status": cand_counts,
        "merges": {"open": open_merges, "split": split_merges},
        "last_run": last_run,
        "circuit": {"open": circuit_open, "cooldown_until": cooldown_until},
    }
