"""Tests for opt-in read-only Wikidata lookup and deterministic QuickStatements v1 export."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from claire.ontology.wikidata import (
    FICTIONAL_P31_QIDS,
    WIKIDATA_API_URL,
    WikidataRateLimitError,
    classify_wikidata_claims,
    export_quickstatements,
    fetch_entity_worldview_hint,
)


def _claim(qid: str, *, rank: str = "normal") -> dict[str, Any]:
    return {
        "rank": rank,
        "mainsnak": {
            "snaktype": "value",
            "datavalue": {"type": "wikibase-entityid", "value": {"entity-type": "item", "id": qid}},
        },
    }


def test_fictional_p31_qids_and_classify_claims() -> None:
    assert FICTIONAL_P31_QIDS == {
        "Q15632617",
        "Q95074",
        "Q3895768",
        "Q14623646",
        "Q15706911",
        "Q14897293",
        "Q4271324",
        "Q21070568",
        "Q3658341",
    }

    assert classify_wikidata_claims({"P31": [_claim("Q15632617")]})["worldview"] == "fictional"
    assert classify_wikidata_claims({"P1080": [_claim("Q773558")]})["worldview"] == "fictional"
    assert classify_wikidata_claims({"P1441": [_claim("Q8337")]})["worldview"] == "fictional"
    assert classify_wikidata_claims({"P31": [_claim("Q5")], "P1441": [_claim("Q8337")]})["worldview"] == "real"
    assert classify_wikidata_claims({"P31": [_claim("Q5")]})["worldview"] == "real"
    assert classify_wikidata_claims({"P31": [_claim("Q15632617", rank="deprecated")]})["worldview"] is None
    assert classify_wikidata_claims({})["worldview"] is None


def test_fetch_entity_worldview_hint_user_agent_and_transport() -> None:
    for bad_ua in ("", "   ", "python-httpx/0.27.0", "curl/8.0", "Mozilla/5.0", "ClaireBible/1.0"):
        with pytest.raises(ValueError, match="User-Agent"):
            fetch_entity_worldview_hint("Q42", user_agent=bad_ua)

    captured_requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if len(captured_requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        body = {
            "entities": {
                "Q42": {
                    "id": "Q42",
                    "labels": {"en": {"value": "Douglas Adams"}},
                    "descriptions": {"en": {"value": "English writer"}},
                    "claims": {"P31": [_claim("Q5")]},
                }
            }
        }
        return httpx.Response(200, json=body)

    ua = "ClaireBibleTest/0.1 (https://example.org/claire)"
    hint = fetch_entity_worldview_hint("wd:Q42", user_agent=ua, transport=httpx.MockTransport(_handler))
    assert len(captured_requests) == 2
    assert str(captured_requests[0].url).startswith(WIKIDATA_API_URL)
    assert captured_requests[0].url.params["action"] == "wbgetentities"
    assert captured_requests[0].url.params["ids"] == "Q42"
    assert captured_requests[0].headers["User-Agent"] == ua
    assert hint.qid == "Q42"
    assert hint.worldview == "real"
    assert hint.label == "Douglas Adams"

    def _always_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "120"})

    with pytest.raises(WikidataRateLimitError) as exc_info:
        fetch_entity_worldview_hint("Q42", user_agent=ua, transport=httpx.MockTransport(_always_429))
    assert exc_info.value.retry_after_s == 120.0

    def _missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"entities": {"Q999999": {"id": "Q999999", "missing": ""}}})

    with pytest.raises(LookupError):
        fetch_entity_worldview_hint("Q999999", user_agent=ua, transport=httpx.MockTransport(_missing))


def test_export_quickstatements_deterministic_and_i2_enforced() -> None:
    fictional_ent = {"id": "e_f", "worldview": "fictional", "props": {"same_as": ["wd:Q42"]}}
    with pytest.raises(ValueError, match="real"):
        export_quickstatements(fictional_ent, [])

    unjudged_ent = {"id": "e_u", "worldview": None, "props": {"same_as": ["wd:Q42"]}}
    with pytest.raises(ValueError, match="real"):
        export_quickstatements(unjudged_ent, [])

    no_qid_ent = {"id": "e_n", "worldview": "real", "props": {"same_as": ["isbn:9780140449266"]}}
    with pytest.raises(ValueError, match="wd:Q"):
        export_quickstatements(no_qid_ent, [])

    real_ent = {"id": "e_book", "worldview": "real", "props": json.dumps({"same_as": ["wd:Q100"]})}
    props = [
        {"predicate": "authored_by", "worldview": "real", "object_entity": {"worldview": "real", "props": {"same_as": ["wd:Q42"]}}},
        {"predicate": "located_in", "worldview": "real", "target_same_as": ["wd:Q84"]},
        {"predicate": "member_of", "worldview": "real", "target_qid": "wd:Q200"},
        {"predicate": "part_of", "worldview": "real", "object_qid": "Q300"},
        {"predicate": "derived_from", "worldview": "real", "target_same_as": ["wd:Q400"]},
        # Must be skipped: fictional statement, superseded, unsupported predicate, fictional target.
        {"predicate": "located_in", "worldview": "fictional", "target_qid": "Q999"},
        {"predicate": "located_in", "worldview": "real", "superseded_at": 10.0, "target_qid": "Q888"},
        {"predicate": "related_to", "worldview": "real", "target_qid": "Q777"},
        {"predicate": "authored_by", "worldview": "real", "object_entity": {"worldview": "fictional", "props": {"same_as": ["wd:Q666"]}}},
    ]
    out = export_quickstatements(real_ent, props, source_url="https://example.com/ref", retrieved_date="2026-12-14")
    assert out.splitlines() == [
        'Q100\tP144\tQ400\tS854\t"https://example.com/ref"\tS813\t+2026-12-14T00:00:00Z/11',
        'Q100\tP276\tQ84\tS854\t"https://example.com/ref"\tS813\t+2026-12-14T00:00:00Z/11',
        'Q100\tP361\tQ300\tS854\t"https://example.com/ref"\tS813\t+2026-12-14T00:00:00Z/11',
        'Q100\tP463\tQ200\tS854\t"https://example.com/ref"\tS813\t+2026-12-14T00:00:00Z/11',
        'Q100\tP50\tQ42\tS854\t"https://example.com/ref"\tS813\t+2026-12-14T00:00:00Z/11',
    ]
