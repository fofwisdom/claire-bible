"""`PT4` (EXTRACTION_PATH_PARITY_DESIGN.md Section 9.4, unit `PP6`): the E2E test of the judgement requests of the agent path.

An agent client uses the MCP tools as in production: `extract_stage`, `extract_claim`, `extract_read`, `extract_submit` with `dry_run=True` until no request is open, then `extract_submit` with `dry_run=False`. The server code is not mocked; the embedding provider is the mock provider of the `claire_factory` fixture. The HTTP status of a refused commit is checked on the v1 route (`/api/v1/extraction/sources/{id}/submit`).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any

import pytest

from claire.extract.prompts import classify_watch_prompt, judge_relationship_prompt, judge_same_entity_prompt, watch_prompt_body
from claire.extract.provider import MergeCandidate, RelationCandidate
from claire.ingest import client_extraction as ce
from claire.store import db as dbm
from claire.store.knowledge_base import KnowledgeBaseManager
from tests.e2e_agent_extraction.conftest import ClaireTestEnv, SeededAccount, issue_agent_oauth_token, mcp_call

pytestmark = [pytest.mark.ae5, pytest.mark.tier4]

# A bound of the test harness for this scenario (it converges in 2 rounds); the extractor template has no round limit, and the loop ends when no request is open.
MAX_DRY_RUN_ROUNDS = 3
MODEL_NAME = "test-model"

# The body of the seed document and of its near copy: the document merge candidate check (`D8`) finds the pair with MinHash (threshold 0.80, minimum 100 characters).
SEED_BODY = "".join(f"Acme Corporation builds industrial robot arms in plant number {i} for the northern logistics market.\n" for i in range(40))
NEAR_COPY_BODY = SEED_BODY + "The RoboArm Controller is the new control unit of these robot arms.\n"
OTHER_BODY = "".join(f"Acme Robotics opened a research lab number {i} for warehouse automation pilots.\n" for i in range(12))

ACME_CORP_OBSERVATIONS = ["Announced the RoboArm Controller"]
UNKNOWN_RELATION_TYPE = "manufactures_part_for"


def _mcp_json(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        if "structuredContent" in result and isinstance(result["structuredContent"], dict):
            return result["structuredContent"]
        content = result.get("content")
        if isinstance(content, list) and content:
            text = content[0].get("text", "")
            if text:
                return json.loads(text)
    assert isinstance(result, dict), f"Unexpected MCP result shape: {result!r}"
    return result


def _adoc(title: str, body: str) -> str:
    return f"= {title}\n\n== Summary\n\n{body}\n"


def _kb_db(env: ClaireTestEnv, account: SeededAccount) -> str:
    assert account.personal_kb_id is not None
    return str(KnowledgeBaseManager(env.settings).get_settings_for_kb(account.personal_kb_id, env.settings).db_file)


class _Agent:
    """One agent client of one account: the MCP calls of the extractor procedure."""

    def __init__(self, env: ClaireTestEnv, account: SeededAccount) -> None:
        self.env = env
        self.account = account
        _, self.token = issue_agent_oauth_token(env, account, client_name="PT4 Agent", scope="write")

    def stage_and_claim(self, text: str, *, title: str) -> tuple[str, str, str]:
        _, staged_res = mcp_call(self.env.client, self.token, "extract_stage", {"text": text, "title": title, "full_content": True})
        staged = _mcp_json(staged_res)
        assert staged["ok"] is True and staged["extraction_status"] == "pending", staged
        doc_id = staged["document_id"]
        _, claim_res = mcp_call(self.env.client, self.token, "extract_claim", {"document_id": doc_id, "lease_seconds": 600})
        claim = _mcp_json(claim_res)
        assert claim.get("error") is None and claim["claim_token"], claim
        _, read_res = mcp_call(self.env.client, self.token, "extract_read", {"document_id": doc_id, "claim_token": claim["claim_token"]})
        read = _mcp_json(read_res)
        assert read.get("error") is None and read["expected_content_hash"] == staged["content_hash"], read
        return doc_id, claim["claim_token"], staged["content_hash"]

    def submit(self, doc_id: str, claim_token: str, content_hash: str, payload: dict[str, Any], *, dry_run: bool) -> dict[str, Any]:
        _, res = mcp_call(self.env.client, self.token, "extract_submit", {"document_id": doc_id, "claim_token": claim_token, "expected_content_hash": content_hash, "payload": payload, "dry_run": dry_run})
        return _mcp_json(res)

    def submit_v1(self, doc_id: str, claim_token: str, content_hash: str, payload: dict[str, Any], *, dry_run: bool) -> Any:
        return self.env.client.post(f"/api/v1/extraction/sources/{doc_id}/submit", json={"claim_token": claim_token, "expected_content_hash": content_hash, "payload": payload, "dry_run": dry_run}, headers={"Authorization": f"Bearer {self.token}"})

    def answer_until_no_open_request(self, doc_id: str, claim_token: str, content_hash: str, payload: dict[str, Any], answer: Callable[[dict[str, Any]], dict[str, Any] | None]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The judgement procedure of the extractor: dry run, answer each open request with ``answer`` (None: no answer), and run the dry run again until no request is open. Return the dry-run results of all rounds and the answers."""
        judgements: dict[str, Any] = {}
        rounds: list[dict[str, Any]] = []
        for _ in range(MAX_DRY_RUN_ROUNDS):
            dry = self.submit(doc_id, claim_token, content_hash, {**payload, "judgements": judgements}, dry_run=True)
            assert dry["ok"] is True and dry["errors"] == [], dry
            rounds.append(dry)
            new_answers = {r["request_id"]: given for r in dry["judgement_requests"] if r["status"] == "open" and (given := answer(r)) is not None}
            if not new_answers:
                break
            judgements = {**judgements, **new_answers}
        return rounds, judgements


def _payload(*, summary: str, title: str, body: str, entities: list[dict[str, Any]], relations: list[dict[str, Any]], judgements: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"schema_version": ce.CLIENT_EXTRACTION_SCHEMA_VERSION, "model": MODEL_NAME, "summary": summary, "detail": _adoc(title, body), "key_claims": [summary], "entities": entities, "relations": relations}
    if judgements is not None:
        payload["judgements"] = judgements
    return payload


def _seed_payload() -> dict[str, Any]:
    return _payload(
        summary="Acme Corporation builds industrial robot arms for the northern logistics market.",
        title="Acme plants",
        body="Acme Corporation builds industrial robot arms.",
        entities=[{"name": "Acme Corporation", "type": "Org", "worldview": "real", "aliases": [], "observations": ["Builds industrial robot arms"]}],
        relations=[],
    )


def _near_copy_payload(judgements: dict[str, Any] | None = None) -> dict[str, Any]:
    return _payload(
        summary="Acme Corp announced the RoboArm Controller for its industrial robot arms.",
        title="Acme RoboArm Controller",
        body="Acme Corp announced the *RoboArm Controller*.",
        entities=[
            {"name": "Acme Corp", "type": "Org", "worldview": "real", "aliases": [], "observations": ACME_CORP_OBSERVATIONS},
            {"name": "RoboArm Controller", "type": "Tool", "worldview": "real", "aliases": [], "observations": ["Control unit of industrial robot arms"]},
        ],
        relations=[
            {"source": "Acme Corp", "target": "RoboArm Controller", "type": "uses", "worldview": "real"},
            {"source": "Acme Corp", "target": "RoboArm Controller", "type": UNKNOWN_RELATION_TYPE, "worldview": "real"},
        ],
        judgements=judgements,
    )


def _other_payload(judgements: dict[str, Any] | None = None) -> dict[str, Any]:
    return _payload(
        summary="Acme Robotics opened research labs for warehouse automation pilots.",
        title="Acme Robotics labs",
        body="Acme Robotics opened research labs.",
        entities=[{"name": "Acme Robotics", "type": "Org", "worldview": "real", "aliases": [], "observations": ["Opened warehouse automation labs"]}],
        relations=[],
        judgements=judgements,
    )


def _commit_seed(agent: _Agent) -> str:
    """The first extraction of the knowledge base: it stores the entity "Acme Corporation" and the MinHash bands of its document."""
    doc_id, claim_token, content_hash = agent.stage_and_claim(SEED_BODY, title="Acme plants")
    committed = agent.submit(doc_id, claim_token, content_hash, _seed_payload(), dry_run=False)
    assert committed["ok"] is True and committed["committed"] is True and committed["entities_created"] == 1, committed
    return doc_id


def _stored_entity_by_name(db_file: str, kb_id: int, name: str) -> sqlite3.Row:
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        row = conn.execute("SELECT id, type, name, aliases, observations, sources FROM entities WHERE kb_id=? AND name=?", (kb_id, name)).fetchone()
        assert row is not None, name
        return row
    finally:
        conn.close()


def _document_row(db_file: str, kb_id: int, doc_id: str) -> sqlite3.Row:
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        row = conn.execute("SELECT extraction_status, watch_enabled, watch_interval, watch_reason, meta FROM documents WHERE id=? AND kb_id=?", (doc_id, kb_id)).fetchone()
        assert row is not None, doc_id
        return row
    finally:
        conn.close()


def _by_kind(requests: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for request in requests:
        out.setdefault(request["kind"], []).append(request)
    return out


def test_e2e_pt4_dry_run_requests_and_commit_with_answers_and_without_answers(claire_factory) -> None:
    env: ClaireTestEnv = claire_factory()
    alice = env.alice
    assert alice is not None and alice.personal_kb_id is not None
    kb_id = alice.personal_kb_id
    db_file = _kb_db(env, alice)
    agent = _Agent(env, alice)

    seed_doc_id = _commit_seed(agent)
    stored = _stored_entity_by_name(db_file, kb_id, "Acme Corporation")

    # 1. The first dry run of the near copy: the stored "Acme Corporation" is a borderline (FTS) candidate of the payload entity "Acme Corp".
    doc_id, claim_token, content_hash = agent.stage_and_claim(NEAR_COPY_BODY, title="Acme RoboArm Controller")
    first = agent.submit(doc_id, claim_token, content_hash, _near_copy_payload(), dry_run=True)
    assert first["ok"] is True and first["committed"] is False and first["errors"] == [], first
    kinds = _by_kind(first["judgement_requests"])
    acme_requests = [r for r in kinds.get("same_entity", []) if r["entity_name"] == "Acme Corp" and r["candidate_entity_id"] == stored["id"]]
    assert len(acme_requests) == 1, first["judgement_requests"]
    same = acme_requests[0]
    assert same["status"] == "open" and same["request_id"].startswith("m_") and same["entity_index"] == 0 and same["worldview"] == "real"
    # The question is the exact server prompt of the API path for the candidate: the expected candidate comes from the payload and the stored row, and the server builder makes the prompt.
    expected_candidate = MergeCandidate(new_name="Acme Corp", new_type="Org", new_aliases=[], new_observations=ACME_CORP_OBSERVATIONS, cand_name=stored["name"], cand_type=stored["type"], cand_aliases=json.loads(stored["aliases"]), cand_observations=json.loads(stored["observations"]))
    assert MergeCandidate(**same["candidate"]) == expected_candidate
    assert same["prompt"] == judge_same_entity_prompt(expected_candidate, worldview="real")

    # With no answer the same-entity request has the flow of DIFFERENT, thus the pair is a cross-link candidate: one relationship request for the pair.
    pair_requests = [r for r in kinds.get("relationship", []) if {r["entity_name"], r["candidate_name"]} == {"Acme Corp", "Acme Corporation"}]
    assert len(pair_requests) == 1, kinds.get("relationship")
    cross = pair_requests[0]
    assert cross["status"] == "open" and cross["request_id"].startswith("r_") and stored["id"] in cross["candidate_key"]
    # The candidate data comes from the server; the worldview and the pair names are checked against the scenario, not against the server output.
    assert cross["worldview"] == "real" and {cross["candidate"]["entity_a_name"], cross["candidate"]["entity_b_name"]} == {"Acme Corp", "Acme Corporation"}
    assert cross["prompt"] == judge_relationship_prompt(RelationCandidate(**cross["candidate"]), worldview=cross["worldview"])

    [watch] = kinds["watch"]
    assert watch["status"] == "open" and watch["request_id"].startswith("w_") and watch["document_id"] == doc_id
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        stored_doc = dbm.get_document(conn, doc_id, kb_id=kb_id)
        assert stored_doc is not None
        assert watch["prompt"] == classify_watch_prompt(watch_prompt_body(stored_doc))
        # The dry run kept no write: the document is still pending, and the KB has only the seed entity.
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE kb_id=?", (kb_id,)).fetchone()[0] == 1
    finally:
        conn.close()

    # The relation type that is not a seed type gives the warning; the commit stores the relation as provisional.
    unknown_type_warnings = [w for w in first["warnings"] if w["code"] == "unknown_relation_type"]
    assert [w["field"] for w in unknown_type_warnings] == ["relations[1].type"]

    # 2. The agent answers: SAME for "Acme Corp" and "Acme Corporation", watch every 7 days, no relation for each other pair, DIFFERENT for each other same-entity request.
    def _answer(request: dict[str, Any]) -> dict[str, Any] | None:
        if request["kind"] == "same_entity":
            return {"same_entity": request["request_id"] == same["request_id"]}
        if request["kind"] == "relationship":
            return {"relation_type": None, "reason": "No direct relation."}
        return {"watch_enabled": True, "watch_interval_days": 7, "watch_reason": "The product page changes with each release"}

    rounds, answers = agent.answer_until_no_open_request(doc_id, claim_token, content_hash, _near_copy_payload(), _answer)
    assert rounds[0]["judgement_requests"] == first["judgement_requests"]
    last = rounds[-1]
    assert [r for r in last["judgement_requests"] if r["status"] == "open"] == []
    last_ids = {r["request_id"]: r["status"] for r in last["judgement_requests"]}
    assert last_ids[same["request_id"]] == "answered" and last_ids[watch["request_id"]] == "answered"
    # The SAME answer merges the entity: the cross-link question of the pair is not asked again, and its answer has no effect.
    assert cross["request_id"] not in last_ids
    assert {"field": f"judgements.{cross['request_id']}", "code": "agent_unused"} in [{"field": w["field"], "code": w["code"]} for w in last["warnings"]]

    committed = agent.submit(doc_id, claim_token, content_hash, _near_copy_payload(answers), dry_run=False)
    assert committed["ok"] is True and committed["committed"] is True and committed["extraction_status"] == "extracted", committed
    assert committed["entities_linked"] == 1 and committed["entities_created"] == 1
    judgements = committed["judgements"]
    assert sorted(judgements["answered"]) == sorted(rid for rid, status in last_ids.items() if status in ("answered", "answered_by_entity_id"))
    assert {same["request_id"], watch["request_id"]} <= set(judgements["answered"])
    assert judgements["unanswered"] == [] and cross["request_id"] in judgements["unused"] and judgements["watch"] == "answered"

    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        # The merge: "Acme Corp" is an alias of the stored entity, and the document is a source of it.
        merged = dbm.get_entity(conn, stored["id"], kb_id=kb_id)
        assert merged is not None and "Acme Corp" in merged.aliases and doc_id in merged.sources
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE kb_id=? AND name='Acme Corp'", (kb_id,)).fetchone()[0] == 0
        controller = _stored_entity_by_name(db_file, kb_id, "RoboArm Controller")
        rels = {r["type"]: r for r in conn.execute("SELECT type, confidence, provisional, origin FROM relations WHERE kb_id=? AND source_id=? AND target_id=?", (kb_id, stored["id"], controller["id"])).fetchall()}
        # The asserted relations have the confidence of the API path (1.0); the relation type that is not a seed type is stored as provisional.
        assert set(rels) == {"uses", UNKNOWN_RELATION_TYPE}
        assert all(r["origin"] == "asserted" and r["confidence"] == 1.0 for r in rels.values())
        assert (rels["uses"]["provisional"], rels[UNKNOWN_RELATION_TYPE]["provisional"]) == (0, 1)
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=? AND origin='cross_linked'", (kb_id,)).fetchone()[0] == 0
        # The document merge candidate check (`D8`) found the seed document and its near copy.
        candidates = [json.loads(r["member_ids"]) for r in conn.execute("SELECT member_ids FROM document_merge_candidates WHERE kb_id=? AND status='open'", (kb_id,)).fetchall()]
        assert any({seed_doc_id, doc_id} <= set(members) for members in candidates), candidates
    finally:
        conn.close()

    row = _document_row(db_file, kb_id, doc_id)
    assert row["extraction_status"] == "extracted"
    assert (row["watch_enabled"], row["watch_interval"]) == (1, 604800)
    assert row["watch_reason"] == "llm: The product page changes with each release"
    meta = json.loads(row["meta"])
    assert meta["extraction_origin"] == "agent_client" and meta["client_extraction"]["judgements"] == judgements
    acme_decisions = [d for d in meta["resolution_log"] if d.get("target_entity_id") == stored["id"]]
    assert len(acme_decisions) == 1
    assert [(c["id"], c["outcome"]) for c in acme_decisions[0]["candidates"] if c["id"] == stored["id"]] == [(stored["id"], "judge_same")]

    # 3. A second document with no answers: the safe default (no merge, no cross-link, no watch) and the record `agent_unanswered`.
    other_id, other_claim, other_hash = agent.stage_and_claim(OTHER_BODY, title="Acme Robotics labs")
    other_dry = agent.submit(other_id, other_claim, other_hash, _other_payload(), dry_run=True)
    assert other_dry["ok"] is True, other_dry
    other_kinds = _by_kind(other_dry["judgement_requests"])
    assert any(r["entity_name"] == "Acme Robotics" and r["candidate_entity_id"] == stored["id"] and r["status"] == "open" for r in other_kinds.get("same_entity", []))
    assert [r["status"] for r in other_kinds["watch"]] == ["open"]

    other_committed = agent.submit(other_id, other_claim, other_hash, _other_payload(), dry_run=False)
    assert other_committed["ok"] is True and other_committed["committed"] is True, other_committed
    assert other_committed["entities_created"] == 1 and other_committed["entities_linked"] == 0
    other_judgements = other_committed["judgements"]
    assert other_judgements["answered"] == [] and other_judgements["unused"] == [] and other_judgements["watch"] == "agent_unanswered"
    assert set(other_judgements["unanswered"]) == {r["request_id"] for r in other_dry["judgement_requests"] if r["status"] == "open"}

    robotics = _stored_entity_by_name(db_file, kb_id, "Acme Robotics")
    assert robotics["id"] != stored["id"]
    other_row = _document_row(db_file, kb_id, other_id)
    assert (other_row["watch_enabled"], other_row["watch_interval"], other_row["watch_reason"]) == (None, None, None)
    other_meta = json.loads(other_row["meta"])
    assert other_meta["client_extraction"]["judgements"] == other_judgements
    [robotics_decision] = [d for d in other_meta["resolution_log"] if d.get("entity") == "Acme Robotics"]
    assert (stored["id"], "agent_unanswered") in [(c["id"], c["outcome"]) for c in robotics_decision["candidates"]]
    robotics_links = [entry for entry in other_meta.get("relation_log", []) if {entry["a_id"], entry["b_id"]} == {robotics["id"], stored["id"]}]
    assert len(robotics_links) == 1 and (robotics_links[0]["judge"]["status"], robotics_links[0]["edge_added"]) == ("agent_unanswered", False)
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM relations WHERE kb_id=? AND origin='cross_linked'", (kb_id,)).fetchone()[0] == 0
    finally:
        conn.close()


def test_e2e_pt4_refused_answers_and_refused_schema_version(claire_factory) -> None:
    env: ClaireTestEnv = claire_factory()
    alice = env.alice
    assert alice is not None and alice.personal_kb_id is not None
    kb_id = alice.personal_kb_id
    db_file = _kb_db(env, alice)
    agent = _Agent(env, alice)
    _commit_seed(agent)

    doc_id, claim_token, content_hash = agent.stage_and_claim(NEAR_COPY_BODY, title="Acme RoboArm Controller")

    # The old protocol version: the dry run and the commit refuse it.
    old_payload = {**_near_copy_payload(), "schema_version": "agent-extract-v3"}
    old_dry = agent.submit(doc_id, claim_token, content_hash, old_payload, dry_run=True)
    assert old_dry["ok"] is False and [e["code"] for e in old_dry["errors"]] == ["unsupported_schema_version"]
    old_commit = agent.submit_v1(doc_id, claim_token, content_hash, old_payload, dry_run=False)
    assert old_commit.status_code == 422 and [e["code"] for e in old_commit.json()["errors"]] == ["unsupported_schema_version"]

    # The dry run issues the request ids of this claim (owner decision `PO9` option C).
    dry = agent.submit(doc_id, claim_token, content_hash, _near_copy_payload(), dry_run=True)
    assert dry["ok"] is True, dry
    kinds = _by_kind(dry["judgement_requests"])
    same = next(r for r in kinds["same_entity"] if r["entity_name"] == "Acme Corp")
    [watch] = kinds["watch"]

    # A malformed answer: the answer of a same-entity request for the watch request.
    mismatch_payload = _near_copy_payload({watch["request_id"]: {"same_entity": True}})
    mismatch_dry = agent.submit(doc_id, claim_token, content_hash, mismatch_payload, dry_run=True)
    assert mismatch_dry["ok"] is False and [(e["field"], e["code"]) for e in mismatch_dry["errors"]] == [(f"judgements.{watch['request_id']}", "judgement_kind_mismatch")]
    mismatch_commit = agent.submit_v1(doc_id, claim_token, content_hash, mismatch_payload, dry_run=False)
    assert mismatch_commit.status_code == 422 and [e["code"] for e in mismatch_commit.json()["errors"]] == ["judgement_kind_mismatch"]

    # An answer that has no answer model of any kind is a schema error of the payload.
    shapeless = agent.submit(doc_id, claim_token, content_hash, _near_copy_payload({same["request_id"]: {"merge": "yes"}}), dry_run=True)
    assert shapeless["ok"] is False and shapeless["errors"] and all(e["code"] == "schema_validation_error" for e in shapeless["errors"])

    # An id that the server never issued for this claim: a well-formed id, and the id of the same request of another claim.
    never_issued = "m_" + "0" * 32
    unknown_commit = agent.submit_v1(doc_id, claim_token, content_hash, _near_copy_payload({never_issued: {"same_entity": True}}), dry_run=False)
    assert unknown_commit.status_code == 422 and [(e["field"], e["code"]) for e in unknown_commit.json()["errors"]] == [(f"judgements.{never_issued}", "unknown_judgement_request")]

    other_id, other_claim, other_hash = agent.stage_and_claim(OTHER_BODY, title="Acme Robotics labs")
    foreign_commit = agent.submit_v1(other_id, other_claim, other_hash, _other_payload({same["request_id"]: {"same_entity": True}}), dry_run=False)
    assert foreign_commit.status_code == 422 and [e["code"] for e in foreign_commit.json()["errors"]] == ["unknown_judgement_request"]
    foreign_mcp = agent.submit(other_id, other_claim, other_hash, _other_payload({same["request_id"]: {"same_entity": True}}), dry_run=False)
    assert foreign_mcp["ok"] is False and foreign_mcp["committed"] is False and [e["code"] for e in foreign_mcp["errors"]] == ["unknown_judgement_request"]

    # The refused commits wrote nothing: both documents are still pending with their claims, and the KB has only the seed entity.
    for pending_id in (doc_id, other_id):
        assert _document_row(db_file, kb_id, pending_id)["extraction_status"] == "pending"
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        assert [r[0] for r in conn.execute("SELECT name FROM entities WHERE kb_id=?", (kb_id,)).fetchall()] == ["Acme Corporation"]
    finally:
        conn.close()

    # The claim is still valid: the correct answers commit.
    committed = agent.submit(doc_id, claim_token, content_hash, _near_copy_payload({same["request_id"]: {"same_entity": True}}), dry_run=False)
    assert committed["ok"] is True and committed["committed"] is True and same["request_id"] in committed["judgements"]["answered"], committed
