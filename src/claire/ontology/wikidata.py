"""Opt-in, read-only Wikidata authority lookup and deterministic QuickStatements v1 export.

All network access is strictly opt-in, read-only, fixed to ``https://www.wikidata.org/w/api.php`` (B2 SSRF safe), and requires a descriptive Wikimedia User-Agent with contact information. QuickStatements v1 export enforces invariant I2 by refusing ``fictional`` entities and non-``real`` statements.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal

import httpx

from . import tbox

WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"

FICTIONAL_P31_QIDS: frozenset[str] = frozenset({
    "Q15632617",  # fictional human
    "Q95074",     # fictional character
    "Q3895768",   # fictional location
    "Q14623646",  # fictional organization
    "Q15706911",  # fictional entity
    "Q14897293",  # fictional entity (broad class)
    "Q4271324",   # mythical character
    "Q21070568",  # human who may be fictional
    "Q3658341",   # literary character
})

QUICKSTATEMENTS_RELATION_PROPS: dict[str, str] = {
    "located_in": "P276",
    "member_of": "P463",
    "part_of": "P361",
    "authored_by": "P50",
    "derived_from": "P144",
}

_QID_RE = re.compile(r"^Q[1-9][0-9]{0,11}$")
_WD_QID_RE = re.compile(r"^(?:wd:)?(Q[1-9][0-9]{0,11})$")
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:$|T)")
_GENERIC_UA_PREFIXES = (
    "python-httpx",
    "python-requests",
    "python-urllib",
    "httpx/",
    "requests/",
    "urllib",
    "curl/",
    "wget/",
    "mozilla/",
    "test",
    "agent/",
)


class WikidataRateLimitError(RuntimeError):
    """Raised when Wikidata responds with HTTP 429 and retry is exhausted or exceeds wait budget."""

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class WikidataLookupError(RuntimeError):
    """Raised when a read-only Wikidata API call fails with an HTTP or payload error."""


@dataclass(frozen=True)
class WikidataWorldviewHint:
    """Worldview classification hint derived from Wikidata P31, P1080, and P1441 claims."""

    qid: str
    worldview: Literal["real", "fictional"] | None
    p31_qids: tuple[str, ...] = ()
    narrative_universes: tuple[str, ...] = ()
    present_in_works: tuple[str, ...] = ()
    fictional_signals: tuple[str, ...] = ()
    label: str = ""
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "qid": self.qid,
            "worldview": self.worldview,
            "p31_qids": list(self.p31_qids),
            "narrative_universes": list(self.narrative_universes),
            "present_in_works": list(self.present_in_works),
            "fictional_signals": list(self.fictional_signals),
            "label": self.label,
            "description": self.description,
        }


def normalize_qid(raw: str) -> str:
    """Validate and normalize a Wikidata QID (accepts ``Q...`` or ``wd:Q...``)."""
    if not isinstance(raw, str):
        raise ValueError(f"invalid Wikidata QID: {raw!r}")
    match = _WD_QID_RE.fullmatch(raw.strip())
    if match is None:
        raise ValueError(f"invalid Wikidata QID: {raw!r}")
    return match.group(1)


def validate_wikimedia_user_agent(user_agent: str) -> str:
    """Enforce Wikimedia User-Agent policy: descriptive client name/version with a contact URL or email."""
    ua = user_agent.strip() if isinstance(user_agent, str) else ""
    if not ua:
        raise ValueError("Wikimedia User-Agent is required (format: 'AppName/Version (contact URL or email)')")
    low = ua.casefold()
    has_contact = ("http://" in low) or ("https://" in low) or ("@" in low) or ("mailto:" in low)
    if any(low == prefix.rstrip("/") or low.startswith(prefix) for prefix in _GENERIC_UA_PREFIXES):
        raise ValueError("Generic Wikimedia User-Agent rejected; include a descriptive app name/version and contact URL or email")
    if len(ua) < 8 or not has_contact:
        raise ValueError("Wikimedia User-Agent must be descriptive and include a contact URL or email")
    return ua


def _extract_claim_qids(claims: Mapping[str, Any], prop_id: str) -> list[str]:
    raw_list = claims.get(prop_id)
    if not isinstance(raw_list, list):
        return []
    out: list[str] = []
    for stmt in raw_list:
        if not isinstance(stmt, Mapping) or stmt.get("rank") == "deprecated":
            continue
        mainsnak = stmt.get("mainsnak")
        if not isinstance(mainsnak, Mapping):
            continue
        datavalue = mainsnak.get("datavalue")
        if not isinstance(datavalue, Mapping):
            continue
        value = datavalue.get("value")
        if not isinstance(value, Mapping):
            continue
        qid = value.get("id")
        if isinstance(qid, str) and _QID_RE.fullmatch(qid) and qid not in out:
            out.append(qid)
    return out


def classify_wikidata_claims(claims: Mapping[str, Any]) -> dict[str, Any]:
    """Inspect Wikidata ``P31`` (instance of), ``P1080`` (narrative universe), and ``P1441`` (present in work) claims."""
    if not isinstance(claims, Mapping):
        raise ValueError("claims must be a mapping")
    p31_qids = _extract_claim_qids(claims, "P31")
    p1080_qids = _extract_claim_qids(claims, "P1080")
    p1441_qids = _extract_claim_qids(claims, "P1441")
    fictional_p31 = [qid for qid in p31_qids if qid in FICTIONAL_P31_QIDS]

    signals: list[str] = [f"P31:{q}" for q in fictional_p31]
    signals.extend(f"P1080:{q}" for q in p1080_qids)
    signals.extend(f"P1441:{q}" for q in p1441_qids)

    worldview: Literal["real", "fictional"] | None
    if fictional_p31 or p1080_qids:
        worldview = "fictional"
    elif p1441_qids and "Q5" not in p31_qids:
        worldview = "fictional"
    elif p31_qids:
        worldview = "real"
    else:
        worldview = None

    return {
        "worldview": worldview,
        "is_fictional": worldview == "fictional",
        "p31_qids": p31_qids,
        "fictional_p31_qids": fictional_p31,
        "narrative_universes": p1080_qids,
        "present_in_works": p1441_qids,
        "fictional_signals": signals,
    }


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        return max(0.0, float(cleaned))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(cleaned)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return max(0.0, (dt - datetime.now(UTC)).total_seconds())


def _first_lang_text(entries: Any) -> str:
    if not isinstance(entries, Mapping):
        return ""
    for lang in ("en", "ko"):
        item = entries.get(lang)
        if isinstance(item, Mapping) and isinstance(item.get("value"), str):
            return item["value"].strip()
    for item in entries.values():
        if isinstance(item, Mapping) and isinstance(item.get("value"), str):
            return item["value"].strip()
    return ""


def fetch_entity_worldview_hint(
    qid: str,
    *,
    user_agent: str,
    timeout_s: float = 5.0,
    transport: httpx.BaseTransport | None = None,
    max_retry_wait_s: float = 1.0,
) -> WikidataWorldviewHint:
    """Perform an opt-in, read-only ``wbgetentities`` lookup against ``https://www.wikidata.org/w/api.php``."""
    norm_qid = normalize_qid(qid)
    ua = validate_wikimedia_user_agent(user_agent)
    params = {
        "action": "wbgetentities",
        "ids": norm_qid,
        "props": "claims|labels|descriptions",
        "languages": "en|ko",
        "format": "json",
    }
    headers = {"User-Agent": ua, "Accept": "application/json"}

    with httpx.Client(timeout=float(timeout_s), transport=transport, headers=headers, follow_redirects=False) as client:
        resp = client.get(WIKIDATA_API_URL, params=params)
        if resp.status_code == 429:
            retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
            if retry_after is not None and retry_after <= float(max_retry_wait_s):
                if retry_after > 0:
                    time.sleep(retry_after)
                resp = client.get(WIKIDATA_API_URL, params=params)
            if resp.status_code == 429:
                final_retry = _parse_retry_after(resp.headers.get("Retry-After"))
                raise WikidataRateLimitError(
                    f"Wikidata HTTP 429 rate limited (Retry-After={final_retry})",
                    retry_after_s=final_retry,
                )

    if resp.status_code >= 400:
        raise WikidataLookupError(f"Wikidata API returned HTTP {resp.status_code}")

    try:
        payload = resp.json()
    except ValueError as exc:
        raise WikidataLookupError("Wikidata API returned invalid JSON") from exc

    entities = payload.get("entities") if isinstance(payload, Mapping) else None
    entity_data = entities.get(norm_qid) if isinstance(entities, Mapping) else None
    if not isinstance(entity_data, Mapping) or "missing" in entity_data:
        raise LookupError(f"Wikidata entity {norm_qid} not found")

    classified = classify_wikidata_claims(entity_data.get("claims") or {})
    return WikidataWorldviewHint(
        qid=norm_qid,
        worldview=classified["worldview"],
        p31_qids=tuple(classified["p31_qids"]),
        narrative_universes=tuple(classified["narrative_universes"]),
        present_in_works=tuple(classified["present_in_works"]),
        fictional_signals=tuple(classified["fictional_signals"]),
        label=_first_lang_text(entity_data.get("labels")),
        description=_first_lang_text(entity_data.get("descriptions")),
    )


def _props_mapping(entity: Mapping[str, Any]) -> Mapping[str, Any]:
    raw_props = entity.get("props")
    if isinstance(raw_props, Mapping):
        return raw_props
    if isinstance(raw_props, str) and raw_props.strip():
        try:
            parsed = json.loads(raw_props)
            if isinstance(parsed, Mapping):
                return parsed
        except ValueError:
            return {}
    return {}


def _first_wd_qid(values: Any) -> str | None:
    if isinstance(values, str):
        items = [values]
    elif isinstance(values, Sequence):
        items = list(values)
    else:
        return None
    for item in items:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if cleaned.startswith("wd:"):
            try:
                return normalize_qid(cleaned)
            except ValueError:
                continue
    return None


def _entity_same_as_qid(entity: Mapping[str, Any]) -> str | None:
    props = _props_mapping(entity)
    qid = _first_wd_qid(props.get("same_as"))
    if qid is not None:
        return qid
    return _first_wd_qid(entity.get("same_as"))


def _proposition_target_qid(prop: Mapping[str, Any]) -> str | None:
    for key in ("object_entity", "target_entity"):
        target_ent = prop.get(key)
        if isinstance(target_ent, Mapping):
            if target_ent.get("worldview") != "real":
                return None
            qid = _entity_same_as_qid(target_ent)
            if qid is not None:
                return qid
    for key in ("target_same_as", "object_same_as"):
        qid = _first_wd_qid(prop.get(key))
        if qid is not None:
            return qid
    for key in ("target_qid", "object_qid"):
        raw = prop.get(key)
        if isinstance(raw, str) and raw.strip():
            try:
                return normalize_qid(raw.strip())
            except ValueError:
                continue
    return None


def _format_qs_date(retrieved_date: str | None) -> str:
    if retrieved_date is None:
        date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    else:
        if not isinstance(retrieved_date, str):
            raise ValueError(f"invalid retrieved_date: {retrieved_date!r}")
        match = _DATE_RE.match(retrieved_date.strip())
        if match is None:
            raise ValueError(f"invalid retrieved_date (expected YYYY-MM-DD): {retrieved_date!r}")
        date_str = match.group(1)
    return f"+{date_str}T00:00:00Z/11"


def export_quickstatements(
    entity: Mapping[str, Any],
    propositions: Sequence[Mapping[str, Any]],
    *,
    source_url: str = "",
    retrieved_date: str | None = None,
) -> str:
    """Export supported ``real`` TBox relations of a ``real`` entity as deterministic QuickStatements v1 lines.

    Refuses ``fictional`` or unjudged entities (I2) and entities without a valid ``wd:Q...`` identifier in ``same_as``.
    """
    if entity.get("worldview") != "real":
        raise ValueError("QuickStatements export requires a 'real' entity (invariant I2)")
    subject_qid = _entity_same_as_qid(entity)
    if subject_qid is None:
        raise ValueError("Entity must have a valid wd:Q... identifier in same_as for QuickStatements export")

    qs_date = _format_qs_date(retrieved_date)
    clean_url = str(source_url or "").strip().replace('"', "%22")

    lines: set[str] = set()
    for prop in propositions:
        if not isinstance(prop, Mapping):
            continue
        if prop.get("superseded_at") is not None:
            continue
        if prop.get("worldview") != "real":
            continue
        raw_pred = str(prop.get("predicate") or prop.get("type") or "").strip()
        canon_pred = tbox.canonical_relation_name(raw_pred) or raw_pred
        wd_prop = QUICKSTATEMENTS_RELATION_PROPS.get(canon_pred)
        if wd_prop is None:
            continue
        target_qid = _proposition_target_qid(prop)
        if target_qid is None or target_qid == subject_qid:
            continue
        parts = [subject_qid, wd_prop, target_qid]
        if clean_url:
            parts.extend(["S854", f'"{clean_url}"'])
        parts.extend(["S813", qs_date])
        lines.add("\t".join(parts))

    return "\n".join(sorted(lines))
