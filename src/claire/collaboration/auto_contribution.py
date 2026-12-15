"""Automatic contribution and mutual collaboration (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 9.9 and 9.10, CT31, CT37; unit CT-13).

An account sets one rule. The rule sends the documents of the personal knowledge base that fit a target shared knowledge base to that knowledge base, as contributions with the origin ``auto``. The server makes no LLM call for the selection: the score is the document match of Section 8.5.

- The function works only while the server switch ``kb_auto_contribution`` is ``on`` (the default is ``off``).
- Targets of a rule: the shared knowledge bases where the account is an active member (``memberships``), the ones that a mutual collaborator founded (``mutual``), and the ones of the themes of the rule (``themes``).
- A run makes the contributions and their merge jobs. The caller runs the merge jobs.

Targets on other servers (KNOWLEDGE_FEDERATION_DESIGN.md Section 12.3, unit KF5). The rule can include shared knowledge bases of other servers; each one is a record of ``knowledge_federation.remote_kbs``:

- ``themes``: the remote knowledge bases that are members (not excluded) of a theme of the rule.
- ``memberships``: the remote knowledge bases that gave the account the role collaborator with a grant in its term (federation design Section 12.2). A remote account is never a member, so the grant is its membership.
- ``mutual``: no remote target. A mutual collaboration between accounts of two servers needs an agreement of the two accounts, and the vocabulary has no activity for it (federation design Section 9.3).

A candidate for a remote target has a score with the signature of the record (else with the signature of the local theme that has the record as a member); the duplicate and tombstone checks are on the other server. A run sends one ``Offer`` with ``claire:automatic`` for each candidate (``knowledge_federation.offers.send``), with the limits of a local target: ``auto_run_documents`` for each run and target, the reputation level of the account on this server, and the pending limit of the level (the offers that wait for an answer). A target whose record says that its server accepts no automatic contributions now gets no offer (mode ``closed``). The sender needs the switch ``kb_auto_contribution`` (``switch_on``), the switch ``federation``, the canonical origin of this server, and an account that is a federation actor.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Mapping
from typing import Any

from . import contributions, reputation, theme_judgement, worldview
from .worldview import Worldview
from ..core import ids
from ..ontology.base import normalize_name
from ..store import db as dbm
from ..store import kb_collab
from ..store import themes as themes_store

log = logging.getLogger("claire.auto_contribution")

SWITCH_KEY = "kb_auto_contribution"
# Admin settings in ``server_settings``. ``auto_match_threshold`` is not calibrated (see ``theme_judgement``).
SETTINGS: dict[str, float] = {"auto_match_threshold": 0.5, "auto_run_documents": 50}
# ``documents.source_type`` of a pasted text. Such a document never goes by the rule.
PASTED_TEXT = "text"
# Document → knowledge type → the keys of the document for the targets of that type (``personal_document_keys``).
DocumentKeys = dict[str, dict[str, set[tuple[str, str]]]]
# Can a rule have targets on other servers now (``remote_state``)? ``on``, or the reason that it cannot.
REMOTE_STATES = ("on", "no_origin", "not_a_federation_actor")
# The modes of a target (rule 3): ``approved`` (a collaborator or a moderator; on another server, an account with a grant in its term, and the other server decides at the end), ``direct`` (a member), ``pending``; and ``closed`` for a target on a server that accepts no automatic contributions now.
MODES = ("approved", "direct", "pending", "closed")


def switch_on(conn: sqlite3.Connection) -> bool:
    """The server switch. No row is ``off`` (the default of the design); a value that is not ``on`` or ``off`` is a defect of the data: ``RuntimeError``."""
    row = conn.execute("SELECT value FROM server_settings WHERE key=?", (SWITCH_KEY,)).fetchone()
    if row is None:
        return False
    if row[0] not in ("on", "off"):
        raise RuntimeError(f"server_settings.{SWITCH_KEY} is not valid: {row[0]!r}")
    return row[0] == "on"


def set_switch(conn: sqlite3.Connection, on: bool, *, updated_by: int | None) -> None:
    _write(conn, SWITCH_KEY, "on" if on else "off", updated_by)


def _write(conn: sqlite3.Connection, key: str, value: str, updated_by: int | None) -> None:
    conn.execute(
        "INSERT INTO server_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        (key, value, time.time(), updated_by),
    )


def _checked(key: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    if key == "auto_match_threshold":
        if not 0.0 <= float(value) <= 1.0:
            raise ValueError(f"{key} must be a number from 0 to 1")
        return float(value)
    if float(value) != int(value) or int(value) < 1:
        raise ValueError(f"{key} must be an integer of 1 or more")
    return int(value)


def read_settings(conn: sqlite3.Connection) -> dict[str, float]:
    values = dict(SETTINGS)
    for key in SETTINGS:
        row = conn.execute("SELECT value FROM server_settings WHERE key=?", (key,)).fetchone()
        if row is None:
            continue
        try:
            values[key] = _checked(key, float(row[0]))
        except (TypeError, ValueError):
            raise RuntimeError(f"server_settings.{key} is not valid: {row[0]!r}") from None
    return values


def write_setting(conn: sqlite3.Connection, key: str, value: Any, *, updated_by: int | None) -> None:
    if key not in SETTINGS:
        raise ValueError(f"unknown automatic contribution setting: {key!r}")
    _write(conn, key, repr(_checked(key, value)), updated_by)


# --- targets and candidates ------------------------------------------------------------------------------------------


def _shared_kb(conn: sqlite3.Connection, kb_id: int) -> sqlite3.Row | None:
    row = conn.execute("SELECT id, state, seed_entities, created_by_account_id FROM knowledge_bases WHERE id=? AND COALESCE(is_personal, 0)=0 AND account_id IS NULL", (int(kb_id),)).fetchone()
    return row if row is not None and row["state"] == "active" else None


def targets(conn: sqlite3.Connection, account_id: int, rule: dict[str, Any]) -> list[int]:
    """The active shared knowledge bases that the rule selects (Section 9.9 rule 1). A knowledge base where the account is banned is no target."""
    found: set[int] = set()
    if rule["to_memberships"]:
        found.update(kb_collab.account_memberships(conn, account_id, state="active"))
    if rule["to_mutual"]:
        for other in kb_collab.mutual_collaborators(conn, account_id):
            found.update(int(r[0]) for r in conn.execute("SELECT id FROM knowledge_bases WHERE created_by_account_id=? AND COALESCE(is_personal, 0)=0 AND account_id IS NULL", (other,)))
    for theme_id in {_live_theme(conn, int(t)) for t in rule["theme_ids"]} - {None}:
        found.update(int(m["kb_id"]) for m in themes_store.theme_members(conn, theme_id))
    banned = set(kb_collab.account_memberships(conn, account_id, state="banned"))
    denied = kb_collab.denied_kb_ids_for_account(conn, account_id)
    excluded = {int(x) for x in (rule.get("excluded_kb_ids") or ())}
    return sorted(kb_id for kb_id in found if kb_id not in banned and kb_id not in denied and kb_id not in excluded and _shared_kb(conn, kb_id) is not None)


def _live_theme(conn: sqlite3.Connection, theme_id: int) -> int | None:
    """The active theme that a theme of a rule means now: the theme itself, or the target of its merges (design Section 11.2: "a merged theme is replaced by its target at each run"). None when there is no active theme at the end, or when the merges make a loop."""
    seen: set[int] = set()
    while theme_id not in seen:
        seen.add(theme_id)
        theme = themes_store.get_theme(conn, theme_id)
        if theme is None:
            return None
        if theme["state"] == "active":
            return theme_id
        if theme["state"] != "merged" or theme["merged_into_theme_id"] is None:
            return None
        theme_id = int(theme["merged_into_theme_id"])
    return None


def _signature_keys(raw: Any) -> set[tuple[str, str]]:
    import json

    try:
        entries = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return set()
    return {(str(e[0]), str(e[1])) for e in entries if isinstance(e, list) and len(e) >= 2}


def _scorer(conn: sqlite3.Connection, matcher: theme_judgement.DocumentMatcher, kb_id: int):
    """The score function of a target K (Section 8.5): the signature of K, else the signature of a theme of K, else the seed entities of K. None when K has none of them."""
    signature = next((sig for sig in themes_store.load_signatures(conn) if int(sig["kb_id"]) == int(kb_id)), None)
    keys = _signature_keys(signature["entities"]) if signature is not None else set()
    if keys:
        return lambda document_keys: matcher.score(document_keys, keys)
    theme_keys = [theme["keys"] for theme in matcher.themes if theme["id"] in set(themes_store.themes_of_kb(conn, kb_id))]
    if theme_keys:
        return lambda document_keys: max(matcher.score(document_keys, k) for k in theme_keys)
    kb = _shared_kb(conn, kb_id)
    seeds = _seed_names(kb["seed_entities"]) if kb is not None else []
    if seeds:
        return lambda document_keys: matcher.seed_score(document_keys, seeds)
    return None


def _seed_names(raw: Any) -> list[str]:
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for item in items:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, Mapping):
            name = str(item.get("name") or "").strip()
            if name:
                out.append(name)
    return out


def _stored_seed_dicts(raw: Any) -> list[dict[str, Any]]:
    try:
        items = json.loads(raw or "[]") if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if not isinstance(item, Mapping):
            continue
        etype = str(item.get("type") or "").strip()
        name = str(item.get("name") or "").strip()
        norm = normalize_name(str(item.get("norm_name") or name))
        if not etype or not name or not norm:
            continue
        key = (etype, norm)
        if key in seen:
            continue
        seen.add(key)
        aliases = [str(a).strip() for a in (item.get("aliases") or ()) if isinstance(a, str) and str(a).strip()]
        out.append({"type": etype, "name": name, "norm_name": norm, "aliases": aliases})
    return out


def seed_terms(seed: Mapping[str, Any]) -> set[str]:
    """Return all normalized lookup terms for a seed entity (name, norm_name, and aliases)."""
    terms: set[str] = set()
    name_norm = normalize_name(str(seed.get("name") or ""))
    if name_norm:
        terms.add(name_norm)
    norm = normalize_name(str(seed.get("norm_name") or ""))
    if norm:
        terms.add(norm)
    for alias in seed.get("aliases") or ():
        anorm = normalize_name(str(alias))
        if anorm:
            terms.add(anorm)
    return terms


def seed_match_kind(user_seed: Mapping[str, Any], kb_seed: Mapping[str, Any]) -> str | None:
    """Return ``'exact'`` or ``'alias'`` when two structured seed entities match under same-type bilateral matching, else None."""
    if str(user_seed.get("type") or "") != str(kb_seed.get("type") or ""):
        return None
    u_norm = normalize_name(str(user_seed.get("norm_name") or user_seed.get("name") or ""))
    k_norm = normalize_name(str(kb_seed.get("norm_name") or kb_seed.get("name") or ""))
    if not u_norm or not k_norm:
        return None
    if u_norm == k_norm:
        return "exact"
    if seed_terms(user_seed) & seed_terms(kb_seed):
        return "alias"
    return None


def _parse_aliases_json(raw: Any) -> list[str]:
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    return [str(a).strip() for a in items if isinstance(a, str) and str(a).strip()]


def _merge_aliases(existing: list[str], extra: list[str], *, canonical_norm: str) -> list[str]:
    out = list(existing)
    seen = {canonical_norm} | {normalize_name(a) for a in out if normalize_name(a)}
    for alias in extra:
        anorm = normalize_name(alias)
        if anorm and anorm not in seen:
            seen.add(anorm)
            out.append(alias)
    return out


def _matches_entity_query(entity: Mapping[str, Any], q_lower: str, q_norm: str) -> bool:
    if not q_lower and not q_norm:
        return True
    name = str(entity.get("name") or "")
    norm = str(entity.get("norm_name") or "")
    if q_lower and q_lower in name.casefold():
        return True
    if q_norm and q_norm in norm:
        return True
    for alias in entity.get("aliases") or ():
        if q_lower and q_lower in alias.casefold():
            return True
        anorm = normalize_name(alias)
        if q_norm and anorm and q_norm in anorm:
            return True
    return False


def _entity_match_rank(entity: Mapping[str, Any], q_lower: str, q_norm: str) -> int:
    if not q_lower and not q_norm:
        return 0
    name_cf = str(entity.get("name") or "").casefold()
    norm = str(entity.get("norm_name") or "")
    if (q_lower and name_cf == q_lower) or (q_norm and norm == q_norm):
        return 0
    if (q_lower and name_cf.startswith(q_lower)) or (q_norm and norm.startswith(q_norm)):
        return 1
    if (q_lower and q_lower in name_cf) or (q_norm and q_norm in norm):
        return 2
    return 3


def search_seed_entities(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    scope: str,
    query: str = "",
    kb_id: int | None = None,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Search canonical entities in the allowed DB pool for ``scope`` (``personal`` or ``shared``).

    When ``scope == 'personal'``, ``matching_kb_count`` counts active, non-banned, non-denied shared KBs with a same-type exact or alias seed match (denied KBs are silently skipped).
    """
    if scope not in ("personal", "shared"):
        raise ValueError("scope_invalid")
    q_stripped = str(query or "").strip()
    q_lower = q_stripped.casefold()
    q_norm = normalize_name(q_stripped)
    cap = max(1, min(50, int(limit)))

    personal_row = conn.execute("SELECT id FROM knowledge_bases WHERE is_personal=1 AND account_id=?", (int(account_id),)).fetchone()
    personal_kb_id = None if personal_row is None else int(personal_row[0])

    if scope == "personal":
        if personal_kb_id is None:
            return []
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        doc_counts: dict[tuple[str, str], int] = {}
        for row in conn.execute("SELECT type, name, norm_name, aliases, sources FROM entities WHERE kb_id=?", (personal_kb_id,)).fetchall():
            etype = str(row["type"] or "").strip()
            name = str(row["name"] or "").strip()
            norm = str(row["norm_name"] or "").strip() or normalize_name(name)
            if not etype or not name or not norm:
                continue
            aliases = _parse_aliases_json(row["aliases"])
            try:
                src_list = json.loads(row["sources"] or "[]")
                src_count = len(src_list) if isinstance(src_list, list) else 0
            except (TypeError, ValueError):
                src_count = 0
            key = (etype, norm)
            if key not in merged:
                merged[key] = {"type": etype, "name": name, "norm_name": norm, "aliases": _merge_aliases([], aliases, canonical_norm=norm), "source": "personal_kb"}
                doc_counts[key] = src_count
            else:
                merged[key]["aliases"] = _merge_aliases(merged[key]["aliases"], aliases, canonical_norm=norm)
                doc_counts[key] = max(doc_counts[key], src_count)

        filtered = [(key, item) for key, item in merged.items() if _matches_entity_query(item, q_lower, q_norm)]
        if not filtered:
            return []

        banned = set(kb_collab.account_memberships(conn, account_id, state="banned"))
        denied = kb_collab.denied_kb_ids_for_account(conn, account_id)
        shared_seed_lists: list[list[dict[str, Any]]] = []
        for kb_row in conn.execute("SELECT id, seed_entities FROM knowledge_bases WHERE COALESCE(is_personal, 0)=0 AND account_id IS NULL AND is_public=1 AND state='active' ORDER BY id").fetchall():
            kid = int(kb_row["id"])
            if kid in banned or kid in denied:
                continue
            seeds = _stored_seed_dicts(kb_row["seed_entities"])
            if seeds:
                shared_seed_lists.append(seeds)

        results: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        for key, item in filtered:
            match_count = sum(1 for kb_seeds in shared_seed_lists if any(seed_match_kind(item, kb_seed) is not None for kb_seed in kb_seeds))
            rank = (_entity_match_rank(item, q_lower, q_norm), -match_count, -doc_counts[key], item["name"].casefold(), item["type"], item["norm_name"])
            results.append((rank, {**item, "matching_kb_count": match_count}))
        results.sort(key=lambda pair: pair[0])
        return [entry for _, entry in results[:cap]]

    # scope == "shared"
    pools: list[tuple[int, str, int]] = []  # (kb_id, source_label, priority)
    seen_kbs: set[int] = set()
    if kb_id is not None:
        valid_shared = conn.execute("SELECT id FROM knowledge_bases WHERE id=? AND COALESCE(is_personal, 0)=0 AND account_id IS NULL", (int(kb_id),)).fetchone()
        if valid_shared is not None:
            pools.append((int(kb_id), "shared_kb", 0))
            seen_kbs.add(int(kb_id))
    if personal_kb_id is not None and personal_kb_id not in seen_kbs:
        pools.append((personal_kb_id, "personal_kb", 1))
        seen_kbs.add(personal_kb_id)
    for row in conn.execute("SELECT id FROM knowledge_bases WHERE COALESCE(is_personal, 0)=0 AND account_id IS NULL AND is_public=1 AND state='active' ORDER BY id").fetchall():
        kid = int(row[0])
        if kid not in seen_kbs:
            pools.append((kid, "public_kb", 2))
            seen_kbs.add(kid)

    merged_shared: dict[tuple[str, str], dict[str, Any]] = {}
    priorities: dict[tuple[str, str], int] = {}
    doc_counts_shared: dict[tuple[str, str], int] = {}
    for kid, source_label, prio in pools:
        for row in conn.execute("SELECT type, name, norm_name, aliases, sources FROM entities WHERE kb_id=?", (kid,)).fetchall():
            etype = str(row["type"] or "").strip()
            name = str(row["name"] or "").strip()
            norm = str(row["norm_name"] or "").strip() or normalize_name(name)
            if not etype or not name or not norm:
                continue
            aliases = _parse_aliases_json(row["aliases"])
            try:
                src_list = json.loads(row["sources"] or "[]")
                src_count = len(src_list) if isinstance(src_list, list) else 0
            except (TypeError, ValueError):
                src_count = 0
            key = (etype, norm)
            if key not in merged_shared:
                merged_shared[key] = {"type": etype, "name": name, "norm_name": norm, "aliases": _merge_aliases([], aliases, canonical_norm=norm), "source": source_label, "matching_kb_count": None}
                priorities[key] = prio
                doc_counts_shared[key] = src_count
            else:
                merged_shared[key]["aliases"] = _merge_aliases(merged_shared[key]["aliases"], aliases, canonical_norm=norm)
                doc_counts_shared[key] = max(doc_counts_shared[key], src_count)

    results_shared: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    for key, item in merged_shared.items():
        if not _matches_entity_query(item, q_lower, q_norm):
            continue
        rank = (_entity_match_rank(item, q_lower, q_norm), priorities[key], -doc_counts_shared[key], item["name"].casefold(), item["type"], item["norm_name"])
        results_shared.append((rank, item))
    results_shared.sort(key=lambda pair: pair[0])
    return [entry for _, entry in results_shared[:cap]]


def personal_document_keys(conn: sqlite3.Connection, personal_kb_id: int) -> DocumentKeys:
    """The keys of each visible document of the personal knowledge base for each knowledge type (``theme_judgement.visible_document_keys_by_type``), from one read of its entities. A run computes this one time and uses it for each target: a target reads the keys of its own knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10)."""
    return theme_judgement.visible_document_keys_by_type(conn, int(personal_kb_id))


def candidates(conn: sqlite3.Connection, *, account_id: int, personal_kb_id: int, kb_id: int, include_uploads: bool, documents: list[str] | None = None, matcher: theme_judgement.DocumentMatcher | None = None, settings: dict[str, float] | None = None, document_keys: DocumentKeys | None = None) -> list[dict[str, Any]]:
    """The documents of the personal knowledge base that fit K, with the highest score first (Section 9.9 rule 2): ``{"document", "title", "score", "refusal", "kept_statements", "dropped_statements"}``.

    ``refusal`` and the two counts are the result of the firewall of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9 for the knowledge type of K (``contributions.transfer_preview``): a document that the projection refuses is in the list with the code, so that a view can show it; ``plan`` sends only the documents without a refusal.
    Not candidates: a hidden document; a document with the flag "never contribute"; a pasted text; an uploaded file unless ``include_uploads``; a document without a readable extraction; a document with a contribution in K in any state; a document with a duplicate or a tombstone in K.
    ``documents``: only these documents are checked (after the extraction of a new document).
    ``document_keys``: the result of ``personal_document_keys`` for this personal knowledge base, when the caller has it (a run with more than one target); else this call reads it. The score comes first; the checks that read the database for each document (extraction, firewall, duplicate, tombstone) run only for a document at or over the threshold.
    A K without a valid knowledge type has no candidates (the firewall fails closed).
    """
    matcher = matcher or theme_judgement.DocumentMatcher.load(conn)
    settings = settings or read_settings(conn)
    score = _scorer(conn, matcher, kb_id)
    if score is None:
        return []
    try:
        target_type = worldview.kb_knowledge_type(conn, int(kb_id))
    except (LookupError, ValueError):
        return []
    if document_keys is None:
        document_keys = personal_document_keys(conn, personal_kb_id)
    done = kb_collab.documents_contributed_to(conn, kb_id, account_id)
    out: list[dict[str, Any]] = []
    for row, value, preview in _over_threshold(conn, account_id=account_id, personal_kb_id=personal_kb_id, done=done, include_uploads=include_uploads, documents=documents, score=score, settings=settings, document_keys=document_keys, target_type=target_type):
        if contributions.find_duplicate(conn, kb_id, canonical_url=row["canonical_url"], content_hash=row["content_hash"]) is not None:
            continue
        by_url = bool(row["canonical_url"])
        if dbm.is_tombstoned(conn, canonical_url=row["canonical_url"] if by_url else None, content_hash=None if by_url else row["content_hash"], kb_id=int(kb_id)):
            continue
        out.append({"document": str(row["id"]), "title": row["title"], "score": value, **preview})
    out.sort(key=lambda c: (-c["score"], c["document"]))
    return out


def _over_threshold(conn: sqlite3.Connection, *, account_id: int, personal_kb_id: int, done: set[str], include_uploads: bool, documents: list[str] | None, score: Any, settings: dict[str, float], document_keys: DocumentKeys, target_type: Worldview | None) -> list[tuple[sqlite3.Row, float, dict[str, Any]]]:
    """The visible documents of the personal knowledge base with a score at or over ``auto_match_threshold`` and a readable stored extraction, without the documents of ``done``, the documents with the flag "never contribute", the pasted texts, and (unless ``include_uploads``) the uploaded files. Each one has the result of ``contributions.transfer_preview`` for a target of the knowledge type ``target_type``. The other checks of the target come after this step."""
    blocked = kb_collab.contribution_blocks(conn, account_id)
    sql = "SELECT id, title, url, canonical_url, content_hash, source_type FROM documents WHERE kb_id=? AND hidden=0 AND coalesce(extraction_status, 'extracted') != 'pending'"
    args: list[Any] = [int(personal_kb_id)]
    if documents is not None:
        if not documents:
            return []
        sql += f" AND id IN ({', '.join('?' for _ in documents)})"
        args.extend(documents)
    out: list[tuple[sqlite3.Row, float, dict[str, Any]]] = []
    for row in conn.execute(sql, args).fetchall():
        document_id = str(row["id"])
        if document_id in blocked or document_id in done or row["source_type"] == PASTED_TEXT:
            continue
        if not str(row["url"] or "").strip() and not include_uploads:
            continue  # a document with no URL comes from an uploaded file
        # The keys of the units of the document for the knowledge type of the target (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 10).
        value = score(document_keys.get(document_id, {}).get(str(target_type), set()))
        if value < settings["auto_match_threshold"]:
            continue
        try:
            preview = contributions.transfer_preview(conn, source_kb_id=int(personal_kb_id), source_document_id=document_id, target_type=target_type)
        except contributions.ContributionError:
            continue  # no extraction, or an extraction that the firewall cannot read
        out.append((row, value, preview))
    return out


# --- targets on other servers (federation design Section 12.3, unit KF5) ------------------------------------------


def remote_state(conn: sqlite3.Connection, account_id: int, origin: str | None) -> str:
    """``on`` when the rule of the account can have targets on other servers now, else the reason (one of ``REMOTE_STATES``): this server has no canonical origin (``no_origin``), or the account has no actor that can sign an ``Offer`` (``not_a_federation_actor``: the account is not ``active`` or has no USERNAME, federation design Section 12.1 rule 2)."""
    from ..federation.knowledge import actors

    if origin is None:
        return "no_origin"
    if actors.account_actor_iri(conn, account_id, origin) is None:
        return "not_a_federation_actor"
    return "on"


def remote_targets(conn: sqlite3.Connection, account_id: int, rule: dict[str, Any], *, now: float) -> list[Any]:
    """The records of the remote knowledge bases that the rule selects (federation design Section 12.3 rule 2), by the number of the record: with ``memberships`` the ones that gave the account a grant in its term, and the members (not excluded) of the themes of the rule. A record of a blocked domain is no target. The caller checks ``remote_state`` first."""
    from ..federation.knowledge import grants, remote_kbs
    from ..store import federation as federation_store

    found: dict[int, Any] = {}
    if rule["to_memberships"]:
        for iri in grants.kb_iris_in_effect(conn, account_id=account_id, now=now):
            record = remote_kbs.get_by_iri(conn, iri)
            if record is not None:
                found[record.id] = record
    for theme_id in {_live_theme(conn, int(t)) for t in rule["theme_ids"]} - {None}:
        for member in themes_store.remote_members(conn, theme_id=theme_id):
            if int(member["remote_kb_id"]) not in found:
                record = remote_kbs.get(conn, int(member["remote_kb_id"]))
                if record is not None:
                    found[record.id] = record
    return [found[key] for key in sorted(found) if federation_store.blocking_domain(conn, found[key].domain) is None and not getattr(found[key], "firewall_blocked", False)]


def _remote_scorer(conn: sqlite3.Connection, matcher: theme_judgement.DocumentMatcher, record: Any):
    """The score function of a remote target: the signature of the record (federation design Section 12.3 rule 2), else the signature of a local theme that has the record as a member (Section 8.5). None when it has none of them: the seed entities of a remote knowledge base do not come to this server."""
    from ..federation.knowledge import remote_kbs

    keys = {(etype, norm) for etype, norm, _weight in remote_kbs.signature_rows(record)}
    if keys:
        return lambda document_keys: matcher.score(document_keys, keys)
    theme_ids = {int(m["theme_id"]) for m in themes_store.remote_members(conn) if int(m["remote_kb_id"]) == int(record.id)}
    theme_keys = [theme["keys"] for theme in matcher.themes if theme["id"] in theme_ids]
    if theme_keys:
        return lambda document_keys: max(matcher.score(document_keys, k) for k in theme_keys)
    return None


def remote_candidates(conn: sqlite3.Connection, *, account_id: int, personal_kb_id: int, record: Any, include_uploads: bool, documents: list[str] | None = None, matcher: theme_judgement.DocumentMatcher | None = None, settings: dict[str, float] | None = None, document_keys: DocumentKeys | None = None) -> list[dict[str, Any]]:
    """The documents of the personal knowledge base that fit a remote knowledge base, with the highest score first: ``{"document", "title", "score", "refusal", "kept_statements", "dropped_statements"}`` (federation design Section 12.3 rule 2, shared knowledge base design Section 9.9 rule 2). The firewall result is for the knowledge type of the record, as in ``candidates`` (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Sections 9 and 13).

    Not candidates: the documents of ``candidates`` that are not candidates (hidden, "never contribute", pasted text, uploaded file unless ``include_uploads``, no readable extraction), and each document with a row of ``kf_outbound_offers`` for that knowledge base (``offers.automatic_offered``: offered, accepted, rejected, removed, or skipped for a reason of the document). The duplicate and tombstone checks are on the other server: it rejects such an offer with ``duplicate``.
    """
    from ..federation.knowledge import offers

    if getattr(record, "firewall_blocked", False):
        return []
    matcher = matcher or theme_judgement.DocumentMatcher.load(conn)
    settings = settings or read_settings(conn)
    score = _remote_scorer(conn, matcher, record)
    if score is None:
        return []
    if document_keys is None:
        document_keys = personal_document_keys(conn, personal_kb_id)
    done = offers.automatic_offered(conn, account_id=account_id, kb_iri=record.iri)
    out = [{"document": str(row["id"]), "title": row["title"], "score": value, **preview} for row, value, preview in _over_threshold(conn, account_id=account_id, personal_kb_id=personal_kb_id, done=done, include_uploads=include_uploads, documents=documents, score=score, settings=settings, document_keys=document_keys, target_type=record.knowledge_type)]
    out.sort(key=lambda c: (-c["score"], c["document"]))
    return out


# --- run -------------------------------------------------------------------------------------------------------------


def _passing(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The candidates that the firewall does not refuse."""
    return [candidate for candidate in found if candidate["refusal"] is None]


def _any_document_passes(conn: sqlite3.Connection, personal_kb_id: int, target_type: Worldview) -> bool:
    """True when a minimum of one visible extracted document of the personal knowledge base passes the firewall for a target of the knowledge type ``target_type``."""
    for row in conn.execute("SELECT id FROM documents WHERE kb_id=? AND hidden=0 AND coalesce(extraction_status, 'extracted') != 'pending' ORDER BY id", (int(personal_kb_id),)).fetchall():
        try:
            if contributions.transfer_preview(conn, source_kb_id=int(personal_kb_id), source_document_id=str(row[0]), target_type=target_type)["refusal"] is None:
                return True
        except contributions.ContributionError:
            continue
    return False


def _personal_entity_aliases(conn: sqlite3.Connection, personal_kb_id: int) -> dict[tuple[str, str], set[str]]:
    """Map ``(entity_type, norm_name)`` of entities in the personal KB to normalized alias terms."""
    out: dict[tuple[str, str], set[str]] = {}
    for row in conn.execute("SELECT type, norm_name, aliases FROM entities WHERE kb_id=?", (int(personal_kb_id),)).fetchall():
        key = (str(row["type"]), str(row["norm_name"]))
        terms = out.setdefault(key, set())
        for alias in _parse_aliases_json(row["aliases"]):
            anorm = normalize_name(alias)
            if anorm:
                terms.add(anorm)
    return out


def _normalize_user_seeds(raw_seeds: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_seeds or ():
        if not isinstance(item, Mapping):
            continue
        etype = str(item.get("type") or "").strip()
        name = str(item.get("name") or "").strip()
        norm = normalize_name(str(item.get("norm_name") or name))
        if not etype or not name or not norm:
            continue
        key = (etype, norm)
        if key in seen:
            continue
        seen.add(key)
        aliases = [str(a).strip() for a in (item.get("aliases") or ()) if isinstance(a, str) and str(a).strip()]
        out.append({"type": etype, "name": name, "norm_name": norm, "aliases": aliases})
    return out


def _bilateral_plan(
    conn: sqlite3.Connection,
    account_id: int,
    rule: Mapping[str, Any],
    *,
    documents: list[str] | None = None,
    now: float | None = None,
    document_keys: DocumentKeys | None = None,
) -> dict[str, Any]:
    """Compute bilateral seed matching graph, matched KBs, eligible candidates, and executable local plan targets."""
    user_seeds = _normalize_user_seeds(rule.get("seed_entities"))
    if not user_seeds:
        return {"edges": [], "matched_kbs": [], "candidates": [], "plan_targets": []}

    personal = conn.execute("SELECT id FROM knowledge_bases WHERE is_personal=1 AND account_id=?", (int(account_id),)).fetchone()
    personal_kb_id = None if personal is None else int(personal[0])
    excluded_kb_ids = {int(x) for x in (rule.get("excluded_kb_ids") or ())}
    denied_kb_ids = kb_collab.denied_kb_ids_for_account(conn, account_id)
    banned_kb_ids = set(kb_collab.account_memberships(conn, account_id, state="banned"))
    include_uploads = bool(rule.get("include_uploads"))

    edges: list[dict[str, Any]] = []
    matched_kb_entries: list[dict[str, Any]] = []
    kb_meta: dict[int, dict[str, Any]] = {}

    kb_rows = conn.execute(
        "SELECT id, number, label, knowledge_type, effective_knowledge_type, seed_entities FROM knowledge_bases "
        "WHERE COALESCE(is_personal, 0)=0 AND account_id IS NULL AND is_public=1 AND state='active' ORDER BY id"
    ).fetchall()
    for kb_row in kb_rows:
        kb_id = int(kb_row["id"])
        if kb_id in banned_kb_ids or kb_id in denied_kb_ids or kb_row["number"] is None:
            continue
        target_type = kb_row["effective_knowledge_type"] if kb_row["effective_knowledge_type"] in ("real", "fictional") else kb_row["knowledge_type"]
        if target_type not in ("real", "fictional"):
            continue
        kb_seeds = _stored_seed_dicts(kb_row["seed_entities"])
        if not kb_seeds:
            continue
        kb_number = ids.format_public_id(int(kb_row["number"]))
        kb_label = str(kb_row["label"])
        is_excluded = kb_id in excluded_kb_ids

        matched_user_pairs: list[tuple[dict[str, Any], str]] = []
        matched_kb_seeds_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for u_seed in user_seeds:
            for k_seed in kb_seeds:
                kind = seed_match_kind(u_seed, k_seed)
                if kind is None:
                    continue
                edges.append(
                    {
                        "user_type": u_seed["type"],
                        "user_name": u_seed["name"],
                        "user_norm_name": u_seed["norm_name"],
                        "kb_number": kb_number,
                        "kb_label": kb_label,
                        "kb_seed_type": k_seed["type"],
                        "kb_seed_name": k_seed["name"],
                        "kb_seed_norm_name": k_seed["norm_name"],
                        "match_kind": kind,
                        "excluded": is_excluded,
                    }
                )
                matched_user_pairs.append((u_seed, kind))
                k_key = (k_seed["type"], k_seed["norm_name"])
                prev = matched_kb_seeds_by_key.get(k_key)
                if prev is None or (prev["match_kind"] != "exact" and kind == "exact"):
                    matched_kb_seeds_by_key[k_key] = {
                        "type": k_seed["type"],
                        "name": k_seed["name"],
                        "norm_name": k_seed["norm_name"],
                        "match_kind": kind,
                    }

        if not matched_user_pairs:
            continue

        membership = kb_collab.get_membership(conn, kb_id, account_id)
        active_mem = membership is not None and membership["state"] == "active"
        mode = "approved" if active_mem and membership["role"] in ("collaborator", "moderator") else ("direct" if active_mem else "pending")
        entry = {
            "number": kb_number,
            "label": kb_label,
            "knowledge_type": str(target_type),
            "mode": mode,
            "excluded": is_excluded,
            "candidate_count": 0,
            "matched_seeds": list(matched_kb_seeds_by_key.values()),
        }
        matched_kb_entries.append(entry)
        if not is_excluded:
            kb_meta[kb_id] = {
                "entry": entry,
                "kb_number": kb_number,
                "kb_label": kb_label,
                "target_type": str(target_type),
                "mode": mode,
                "matched_user_pairs": matched_user_pairs,
            }

    all_candidates: list[dict[str, Any]] = []
    plan_targets: list[dict[str, Any]] = []
    if not kb_meta or personal_kb_id is None:
        return {"edges": edges, "matched_kbs": matched_kb_entries, "candidates": all_candidates, "plan_targets": plan_targets}

    level = reputation.level(conn, account_id, now=now)
    reputation_settings = reputation.read_settings(conn)
    limit = reputation.auto_contribution_limit(reputation_settings, level)
    settings = read_settings(conn)
    run_limit = int(settings["auto_run_documents"]) if limit is None else min(int(settings["auto_run_documents"]), limit)
    if run_limit <= 0:
        return {"edges": edges, "matched_kbs": matched_kb_entries, "candidates": all_candidates, "plan_targets": plan_targets}

    if document_keys is None:
        document_keys = personal_document_keys(conn, personal_kb_id)
    entity_aliases = _personal_entity_aliases(conn, personal_kb_id)
    blocked = kb_collab.contribution_blocks(conn, account_id)

    sql = "SELECT id, title, url, canonical_url, content_hash, source_type FROM documents WHERE kb_id=? AND hidden=0 AND coalesce(extraction_status, 'extracted') != 'pending'"
    args: list[Any] = [personal_kb_id]
    if documents is not None:
        if not documents:
            return {"edges": edges, "matched_kbs": matched_kb_entries, "candidates": all_candidates, "plan_targets": plan_targets}
        sql += f" AND id IN ({', '.join('?' for _ in documents)})"
        args.extend(documents)
    doc_rows = conn.execute(sql, args).fetchall()

    eligible_rows: list[sqlite3.Row] = []
    for row in doc_rows:
        doc_id = str(row["id"])
        if doc_id in blocked or row["source_type"] == PASTED_TEXT:
            continue
        if not str(row["url"] or "").strip() and not include_uploads:
            continue
        eligible_rows.append(row)

    for kb_id, meta in kb_meta.items():
        target_type = meta["target_type"]
        done = kb_collab.documents_contributed_to(conn, kb_id, account_id)
        matched_user_pairs = meta["matched_user_pairs"]
        user_seed_terms = [(u_seed, kind, seed_terms(u_seed)) for u_seed, kind in matched_user_pairs]

        kb_docs: list[tuple[tuple[int, str], dict[str, Any], dict[str, Any]]] = []
        for row in eligible_rows:
            doc_id = str(row["id"])
            if doc_id in done:
                continue
            doc_keys = document_keys.get(doc_id, {}).get(target_type, set())
            if not doc_keys:
                continue
            doc_matched_by_key: dict[tuple[str, str], dict[str, Any]] = {}
            for u_seed, kind, u_terms in user_seed_terms:
                u_type = u_seed["type"]
                u_norm = u_seed["norm_name"]
                hit_kind: str | None = None
                for etype, enorm in doc_keys:
                    if etype != u_type:
                        continue
                    if enorm == u_norm:
                        hit_kind = kind
                        break
                    eterms = {enorm} | entity_aliases.get((etype, enorm), set())
                    if eterms & u_terms:
                        hit_kind = "alias"
                if hit_kind is not None:
                    u_key = (u_type, u_norm)
                    prev = doc_matched_by_key.get(u_key)
                    if prev is None or (prev["match_kind"] != "exact" and hit_kind == "exact"):
                        doc_matched_by_key[u_key] = {
                            "type": u_type,
                            "name": u_seed["name"],
                            "norm_name": u_norm,
                            "match_kind": hit_kind,
                        }
            if not doc_matched_by_key:
                continue
            if contributions.find_duplicate(conn, kb_id, canonical_url=row["canonical_url"], content_hash=row["content_hash"]) is not None:
                continue
            by_url = bool(row["canonical_url"])
            if dbm.is_tombstoned(conn, canonical_url=row["canonical_url"] if by_url else None, content_hash=None if by_url else row["content_hash"], kb_id=kb_id):
                continue
            try:
                preview = contributions.transfer_preview(conn, source_kb_id=personal_kb_id, source_document_id=doc_id, target_type=target_type)
            except contributions.ContributionError:
                continue
            if preview["refusal"] is not None:
                continue
            has_exact = any(m["match_kind"] == "exact" for m in doc_matched_by_key.values())
            score_val = 1.0 if has_exact else 0.5
            plan_doc = {"document": doc_id, "title": row["title"], "score": score_val, **preview}
            cand_doc = {
                "document": doc_id,
                "title": row["title"],
                "kb_number": meta["kb_number"],
                "kb_label": meta["kb_label"],
                "knowledge_type": target_type,
                "mode": meta["mode"],
                "matched_seeds": list(doc_matched_by_key.values()),
                "kept_statements": int(preview["kept_statements"]),
                "dropped_statements": int(preview["dropped_statements"]),
            }
            kb_docs.append(((0 if has_exact else 1, doc_id), plan_doc, cand_doc))

        kb_docs.sort(key=lambda item: item[0])
        selected = kb_docs[:run_limit]
        if meta["mode"] == "pending":
            room = reputation.pending_limit(reputation_settings, level) - kb_collab.pending_count(conn, kb_id=kb_id, account_id=account_id)
            selected = selected[: max(room, 0)]
        meta["entry"]["candidate_count"] = len(selected)
        if selected:
            plan_targets.append({"kb_id": kb_id, "mode": meta["mode"], "documents": [p for _, p, _ in selected]})
            all_candidates.extend(c for _, _, c in selected)

    return {"edges": edges, "matched_kbs": matched_kb_entries, "candidates": all_candidates, "plan_targets": plan_targets}


def bilateral_matches(
    conn: sqlite3.Connection,
    account_id: int,
    rule: Mapping[str, Any] | None,
    *,
    documents: list[str] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Return ``{"edges", "matched_kbs", "candidates"}`` for bilateral seed matching of ``account_id``."""
    if rule is None:
        return {"edges": [], "matched_kbs": [], "candidates": []}
    result = _bilateral_plan(conn, account_id, rule, documents=documents, now=now)
    return {"edges": result["edges"], "matched_kbs": result["matched_kbs"], "candidates": result["candidates"]}


def plan(conn: sqlite3.Connection, account_id: int, rule: dict[str, Any], *, origin: str | None, documents: list[str] | None = None, now: float | None = None) -> list[dict[str, Any]]:
    """What a run of the rule sends now (also the dry run of Section 9.9 rule 6). It writes nothing.

    Local targets use bilateral seed matching (and do NOT check ``server_settings.kb_auto_contribution``). Remote targets on other servers (federation design Section 12.3) still use theme/membership rules.
    """
    personal = conn.execute("SELECT id FROM knowledge_bases WHERE is_personal=1 AND account_id=?", (int(account_id),)).fetchone()
    if personal is None:
        return []
    level = reputation.level(conn, account_id, now=now)
    reputation_settings = reputation.read_settings(conn)
    limit = reputation.auto_contribution_limit(reputation_settings, level)
    settings = read_settings(conn)
    run_limit = int(settings["auto_run_documents"]) if limit is None else min(int(settings["auto_run_documents"]), limit)
    if run_limit <= 0:
        return []
    document_keys: DocumentKeys | None = None
    out: list[dict[str, Any]] = []
    if _normalize_user_seeds(rule.get("seed_entities")):
        document_keys = personal_document_keys(conn, int(personal[0]))
        out.extend(_bilateral_plan(conn, account_id, rule, documents=documents, now=now, document_keys=document_keys)["plan_targets"])
    elif switch_on(conn) and (rule.get("to_memberships") or rule.get("to_mutual") or rule.get("theme_ids")):
        matcher = theme_judgement.DocumentMatcher.load(conn)
        for kb_id in targets(conn, account_id, rule):
            if document_keys is None:
                document_keys = personal_document_keys(conn, int(personal[0]))
            membership = kb_collab.get_membership(conn, kb_id, account_id)
            active = membership is not None and membership["state"] == "active"
            mode = "approved" if active and membership["role"] in ("collaborator", "moderator") else ("direct" if active else "pending")
            found = _passing(candidates(conn, account_id=account_id, personal_kb_id=int(personal[0]), kb_id=kb_id, include_uploads=bool(rule["include_uploads"]), documents=documents, matcher=matcher, settings=settings, document_keys=document_keys))[:run_limit]
            if mode == "pending":
                room = reputation.pending_limit(reputation_settings, level) - kb_collab.pending_count(conn, kb_id=kb_id, account_id=account_id)
                found = found[: max(room, 0)]
            if found:
                out.append({"kb_id": kb_id, "mode": mode, "documents": found})
    if remote_state(conn, account_id, origin) != "on":
        return out
    from ..federation.knowledge import grants, offers, remote_kbs

    matcher = theme_judgement.DocumentMatcher.load(conn)
    ts = time.time() if now is None else now
    for record in remote_targets(conn, account_id, rule, now=ts):
        if getattr(record, "firewall_blocked", False):
            continue
        target = {"remote_id": record.id, "kb_iri": record.iri, "server": record.domain, "label": record.label, "url": record.url}
        if remote_kbs.accepts_automatic(record) is False:
            if record.knowledge_type == "real" and not _any_document_passes(conn, int(personal[0]), "real"):
                continue
            out.append({**target, "mode": "closed", "documents": []})
            continue
        if document_keys is None:
            document_keys = personal_document_keys(conn, int(personal[0]))
        mode = "approved" if grants.capability_for(conn, account_id=account_id, kb_iri=record.iri, now=ts) is not None else "pending"
        found = _passing(remote_candidates(conn, account_id=account_id, personal_kb_id=int(personal[0]), record=record, include_uploads=bool(rule["include_uploads"]), documents=documents, matcher=matcher, settings=settings, document_keys=document_keys))[:run_limit]
        if mode == "pending":
            room = reputation.pending_limit(reputation_settings, level) - offers.pending_outbound(conn, account_id=account_id, kb_iri=record.iri)
            found = found[: max(room, 0)]
        if found:
            out.append({**target, "mode": mode, "documents": found})
    return out


def run_account(conn: sqlite3.Connection, account_id: int, *, origin: str | None, documents: list[str] | None = None, now: float | None = None) -> int:
    """One run of the rule of an account. Return the count of new contributions and of the offers that went to other servers.

    Local bilateral seed auto-contribution runs regardless of ``server_settings.kb_auto_contribution``. Remote federated offers still require ``switch_on(conn)``.
    """
    rule = kb_collab.get_auto_rule(conn, account_id)
    if rule is None or rule["state"] != "active":
        return 0
    status = conn.execute("SELECT status FROM accounts WHERE id=?", (int(account_id),)).fetchone()
    if status is None or status[0] != "active":
        return 0
    ts = time.time() if now is None else now
    personal = conn.execute("SELECT id FROM knowledge_bases WHERE is_personal=1 AND account_id=?", (int(account_id),)).fetchone()
    remote_enabled = switch_on(conn)
    made = 0
    for target in plan(conn, account_id, rule, origin=origin, documents=documents, now=ts):
        if "remote_id" in target:
            if remote_enabled:
                made += _send_remote(conn, account_id=int(account_id), personal_kb_id=int(personal[0]), target=target, origin=origin, now=ts)
            continue
        for candidate in target["documents"]:
            try:
                contributions.contribute_direct(
                    conn, kb_id=target["kb_id"], source_kb_id=int(personal[0]), source_document_id=candidate["document"], contributor_account_id=int(account_id),
                    approved=target["mode"] == "approved", pending=target["mode"] == "pending", origin="auto", now=ts,
                )
                conn.commit()
                made += 1
            except contributions.ContributionError as exc:
                conn.rollback()
                log.info("automatic contribution of %s to knowledge base %s did not go: %s", candidate["document"], target["kb_id"], exc.code)
    return made


def _send_remote(conn: sqlite3.Connection, *, account_id: int, personal_kb_id: int, target: dict[str, Any], origin: str | None, now: float) -> int:
    """Send the ``Offer`` of each document of one remote target of ``plan``. Return the number of offers that went to the outbox. A target that was skipped (``offers.send`` checks the account, the domain, the pending limit, and the limits of one document again) is a row with its reason."""
    from ..federation.knowledge import offers, remote_kbs

    if target["mode"] == "closed" or origin is None:
        return 0
    record = remote_kbs.get(conn, int(target["remote_id"]))
    if record is None:
        return 0
    pending_limit = reputation.pending_limit(reputation.read_settings(conn), reputation.level(conn, account_id, now=now))
    sent = 0
    for candidate in target["documents"]:
        try:
            row = offers.send(conn, account_id=account_id, source_kb_id=personal_kb_id, source_document_id=candidate["document"], remote_kb=record, submission_item_id=None, pending_limit=pending_limit, automatic=True, origin=origin, now=now)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        if row["state"] == "pending":
            sent += 1
        else:
            log.info("automatic offer of %s to %s did not go: %s", candidate["document"], record.iri, row["reason_code"])
    return sent


def run_all(conn: sqlite3.Connection, *, origin: str | None, now: float | None = None) -> int:
    """A run for each account with an active rule (after a judgement run, and when a shared knowledge base gets seed entities). A failure of one account does not stop the others. ``origin`` as in ``run_account``."""
    made = 0
    for account_id in kb_collab.accounts_with_active_rule(conn):
        try:
            made += run_account(conn, account_id, origin=origin, now=now)
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            log.warning("automatic contribution of account %s failed: %s", account_id, type(exc).__name__)
    return made


# --- mutual collaboration (Section 9.10) -----------------------------------------------------------------------------


def grant_mutual_collaborators(conn: sqlite3.Connection, *, kb_id: int, founder_account_id: int, now: float | None = None) -> list[int]:
    """A founded the shared knowledge base: each mutual collaborator of A becomes a collaborator in it at once (Section 9.10 rule 2). Return the accounts. No commit.

    The role is ``collaborator`` only: a mutual collaboration never gives ``people``, ``settings``, ``remove``, or ``moderator`` (rule 4). A membership that is there (also a banned one) stays as it is.
    """
    ts = time.time() if now is None else now
    granted = []
    for other in kb_collab.mutual_collaborators(conn, founder_account_id):
        if kb_collab.get_membership(conn, kb_id, other) is not None:
            continue
        kb_collab.add_membership(conn, kb_id=kb_id, account_id=other, role="collaborator", state="active", decided_by_account_id=founder_account_id, now=ts)
        public_id = conn.execute("SELECT public_id FROM accounts WHERE id=?", (other,)).fetchone()[0]
        kb_collab.log_moderation(conn, kb_id=kb_id, actor_account_id=founder_account_id, action="grant_collaborator", target=ids.format_public_id(int(public_id)), reason="mutual_collaboration", now=ts)
        granted.append(other)
    return granted
