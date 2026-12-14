"""The sweep of the alias correction (ALIAS_CORRECTION_DESIGN.md Sections 7, 8, 9.4, 10, 12.4): the Decisions client (request shape, parse, both error shapes, no key), the route table, the streak rules, the sweep with a fake engine (circuit breaker, run cap, stale case, duplicate judgement), the refresh-loop hook, the CLI commands sweep and report, and one end-to-end flow through the ingest pipeline."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from google.genai._gaos.errors import GenAiError
from google.genai.decisions import ChoiceAnswer, CreateDecisionResponse, NoulAnswer, PromptFeedback

from claire import cli
from claire.extract import alias_correction as ac
from claire.extract import alias_correction_engine as eng
from claire.extract import alias_correction_sweep as acs
from claire.extract.decision import ResolutionDecision, attach_resolution_meta
from claire.extract.provider import ExtractedEntity, ExtractionResult, MockProvider
from claire.extract.same_entity_rule import SAME_ENTITY_FALSE, SAME_ENTITY_TRUE
from claire.ingest.pipeline import ingest
from claire.ontology.base import Document, Entity
from claire.store import alias_correction as store
from claire.store import db as dbm
from claire.store import pair_review
from claire.store.vectors import VectorStore

P = store.SETTINGS_PREFIX


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(c)
    return c


def _put(conn: sqlite3.Connection, name: str, etype: str, aliases: list[str] | None = None, sources: list[str] | None = None) -> Entity:
    ent = Entity(type=etype, name=name, aliases=aliases or [], observations=[f"about {name}"], sources=sources or [])
    dbm.upsert_entity(conn, ent)
    conn.commit()
    return ent


def _source(conn: sqlite3.Connection, ent: Entity, *, title: str, raw_text: str, aliases: list[str], fetched_at: float, refused: list[dict] | None = None) -> str:
    """A document that merged into ``ent`` and gave it ``aliases`` (resolution log and extraction, as the pipeline stores them)."""
    doc = Document(title=title, raw_text=raw_text, fetched_at=fetched_at, content_hash=title)
    dbm.insert_document(conn, doc, kb_id=0)
    payload = {"refused_aliases": refused} if refused else None
    attach_resolution_meta(doc, [ResolutionDecision(entity=ent.name, stage="exact_match", decision="MERGE", target_entity_id=ent.id, rollback_payload=payload)])
    dbm.update_document_meta(conn, doc.id, doc.meta, kb_id=0)
    dbm.log_extraction(conn, document_id=doc.id, provider="mock", model="m", prompt_version="v", raw_response=json.dumps({"entities": [{"name": ent.name, "type": ent.type, "aliases": aliases}]}), kb_id=0)
    ent.sources = [*ent.sources, doc.id]
    dbm.upsert_entity(conn, ent)
    conn.commit()
    return doc.id


def _case(conn: sqlite3.Connection, case_id: int) -> dict:
    case = store.get_case(conn, case_id)
    assert case is not None
    return case


def _ent(conn: sqlite3.Connection, entity_id: str) -> Entity:
    ent = dbm.get_entity(conn, entity_id, kb_id=dbm.ANY_KB)
    assert ent is not None
    return ent


def _id(value: int | None) -> int:
    assert value is not None
    return value


def _thresholds(conn: sqlite3.Connection, t_same: float = 0.8, t_keep: float = 0.7, t_drop: float = 0.3, t_c: float = 0.6) -> None:
    for key, value in (("t_same", t_same), ("t_keep", t_keep), ("t_drop", t_drop), ("t_c", t_c)):
        store.write_setting(conn, P + key, value, updated_by=None)


def _fake(calls: list[dict], *, p_h: float = 0.1, choice: str = "unlisted", conf: float = 0.9, same: float = 0.1, tokens: int = 1200) -> Any:
    def create(**kw: Any) -> Any:
        calls.append(kw)
        answers: dict[str, Any] = {}
        for key, q in kw["questions"].items():
            if q["type"] == "noul":
                p = p_h if key == eng.Q_NAMES_HOLDER else same
                answers[key] = NoulAnswer(type="noul", noul=p, confidence=max(p, 1 - p))
            else:
                opts = list(q["criteria"])
                ch = choice if choice in opts else opts[0]
                probs = {o: (conf if o == ch else (1 - conf) / (len(opts) - 1)) for o in opts}
                answers[key] = ChoiceAnswer(type="choice", choice=ch, confidence=conf, probabilities=probs)
        return CreateDecisionResponse(answers=answers, usage={"total_input_tokens": tokens})

    return create


def _no_wait() -> acs.RateLimiter:
    return acs.RateLimiter(clock=lambda: 0.0, sleep=lambda _s: None, per_minute=10**6)


def _sweep(conn: sqlite3.Connection, create: Any, **kw: Any) -> acs.SweepResult:
    kw.setdefault("circuit", acs.Circuit())
    kw.setdefault("limiter", _no_wait())
    kw.setdefault("api_key", "k")
    return acs.run_sweep(conn, trigger="cli", kb_ids=[0], create=create, **kw)


# --- Decisions client --------------------------------------------------------


def test_the_request_has_the_shared_input_the_questions_and_the_evidence(conn: sqlite3.Connection) -> None:
    vmware = _put(conn, "VMware", "Org")
    vcf = _put(conn, "VMware Cloud Foundation", "Tool")
    broadcom = _put(conn, "Broadcom", "Org", ["VMware", "AVGO"])
    text = "브로드컴 소개. " + "x" * 600 + " Broadcom bought VMware in 2023. " + "y" * 600 + " VMware is now a unit. " + "z" * 600 + " vmware again."
    _source(conn, broadcom, title="old", raw_text="VMware old", aliases=["VMware"], fetched_at=1.0)
    for i in range(3):
        _source(conn, broadcom, title=f"새 문서 {i}", raw_text=text, aliases=["VMware"], fetched_at=10.0 + i)
    _source(conn, broadcom, title="no alias", raw_text="AVGO", aliases=["AVGO"], fetched_at=99.0)
    case_id = _id(store.create_case(conn, kb_id=0, entity_id=broadcom.id, alias="VMware", norm_alias="vmware", alias_present=True, case_class="name_collision", other_ids=[vmware.id, vcf.id], detector_version="t"))
    conn.commit()
    case = _case(conn, case_id)
    built = eng.build_case(conn, case)
    request = eng.build_request(case, built)

    shared = json.loads(request.input_text)
    assert "새 문서" in request.input_text  # ensure_ascii=False
    assert shared["alias"] == "VMware" and shared["rule"] == {"same_entity_true": SAME_ENTITY_TRUE, "same_entity_false": SAME_ENTITY_FALSE}
    assert shared["holder"]["name"] == "Broadcom" and "VMware" not in shared["holder"]["aliases"]
    assert list(shared["others"]) == ["other_1", "other_2"]
    assert [e["title"] for e in shared["evidence"]] == ["새 문서 2", "새 문서 1", "새 문서 0"]
    assert shared["evidence"][0]["extracted"] == {"name": "Broadcom", "type": "Org", "aliases": ["VMware"]}
    windows = shared["evidence"][0]["windows"]
    assert len(windows) == 2 and all(len(w) <= 400 and "vmware" in w.lower() for w in windows)
    assert list(request.questions) == ["alias_names_holder", "alias_owner", "same_other_1", "same_other_2"]
    assert list(request.questions["alias_owner"]["criteria"]) == ["holder", "other_1", "other_2", "unlisted"]
    assert request.questions["alias_owner"]["type"] == "choice"
    assert request.questions["same_other_2"]["criteria"] == {"true_description": SAME_ENTITY_TRUE, "false_description": SAME_ENTITY_FALSE}
    assert request.other_keys == dict(zip(["other_1", "other_2"], sorted([vmware.id, vcf.id])))  # create_case sorts the other IDs

    calls: list[dict] = []
    res = eng.ask(request, create=_fake(calls, p_h=0.2, choice="other_1", conf=0.85, same=0.3, tokens=2345))
    assert calls[0]["model"] == "gemini-decision-1" and calls[0]["input"] == request.input_text
    assert res.status == "ok" and res.input_tokens == 2345 and res.latency_ms is not None
    assert res.answers is not None and res.answers["alias_owner"]["choice"] == "other_1" and res.answers["alias_names_holder"]["noul"] == 0.2


def test_a_version_alias_has_no_other_keys(conn: sqlite3.Connection) -> None:
    vcf = _put(conn, "VMware Cloud Foundation", "Tool", ["VCF 9.0"])
    case_id = _id(store.create_case(conn, kb_id=0, entity_id=vcf.id, alias="VCF 9.0", norm_alias="vcf 9.0", alias_present=True, case_class="version_alias", other_ids=[], detector_version="t"))
    case = _case(conn, case_id)
    request = eng.build_request(case, eng.build_case(conn, case))
    assert list(request.questions) == ["alias_names_holder", "alias_owner"]
    assert list(request.questions["alias_owner"]["criteria"]) == ["holder", "unlisted"]
    assert json.loads(request.input_text)["evidence"] == []


def test_both_error_shapes_and_a_missing_answer_give_a_status() -> None:
    request = eng.CaseRequest("{}", {"alias_names_holder": {"type": "noul"}, "alias_owner": {"type": "choice", "criteria": {"holder": "", "unlisted": ""}}}, {})
    body = json.dumps({"error": {"code": 400, "status": "INVALID_ARGUMENT", "details": [{"reason": "SAFETY"}]}})

    def http_400(**_kw: Any) -> Any:
        raise GenAiError("blocked", httpx.Response(400, text=body, request=httpx.Request("POST", "https://example.invalid")))

    assert eng.ask(request, create=http_400).status == "blocked:safety"

    def http_500(**_kw: Any) -> Any:
        raise GenAiError("server", httpx.Response(500, text="{}", request=httpx.Request("POST", "https://example.invalid")))

    assert eng.ask(request, create=http_500).status == "error:GenAiError"

    def feedback(**_kw: Any) -> Any:
        return CreateDecisionResponse(answers={}, prompt_feedback=PromptFeedback(block_reason="prohibited_content"))

    assert eng.ask(request, create=feedback).status == "blocked:prohibited_content"

    def timeout(**_kw: Any) -> Any:
        raise httpx.ReadTimeout("slow")

    res = eng.ask(request, create=timeout)
    assert res.status == "error:ReadTimeout" and res.is_error

    def partial(**_kw: Any) -> Any:
        return CreateDecisionResponse(answers={"alias_names_holder": NoulAnswer(type="noul", noul=0.5, confidence=0.5)})

    assert eng.ask(request, create=partial).status == "error:no_answer"


# --- Route -------------------------------------------------------------------


def _answers(p_h: float, choice: str, c: float, same: list[float] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"alias_names_holder": {"type": "noul", "noul": p_h}, "alias_owner": {"type": "choice", "choice": choice, "confidence": c}}
    for n, p in enumerate(same or [], 1):
        out[f"same_other_{n}"] = {"type": "noul", "noul": p}
    return out


def test_the_route_table() -> None:
    settings = {P + "t_same": 0.8, P + "t_keep": 0.7, P + "t_drop": 0.3, P + "t_c": 0.6}
    keys = {"other_1": "y1", "other_2": "y2"}
    c1 = {"case_class": "name_collision", "alias_present": True}
    c3 = {"case_class": "version_alias", "alias_present": True}
    absent = {"case_class": "name_collision", "alias_present": False}
    unset = dict(settings, **{P + "t_c": None})
    r = eng.route(c1, _answers(0.1, "unlisted", 0.9, [0.1, 0.1]), keys, unset)
    assert (r.proposal, r.rule, r.thresholds_set) == ("unsure", 0, False)
    assert (eng.route(c1, _answers(0.9, "holder", 0.9, [0.85, 0.95]), keys, settings).proposal, eng.route(c1, _answers(0.9, "holder", 0.9, [0.85, 0.95]), keys, settings).target_entity_id) == ("duplicate", "y2")
    assert eng.route(c1, _answers(0.9, "holder", 0.9, [0.1, 0.1]), keys, settings).proposal == "keep_ambiguous"
    assert eng.route(c3, _answers(0.9, "holder", 0.9), {}, settings).proposal == "keep"
    assert eng.route(absent, _answers(0.9, "holder", 0.9, [0.1, 0.1]), keys, settings).proposal == "admit"
    move = eng.route(c1, _answers(0.2, "other_2", 0.7, [0.1, 0.1]), keys, settings)
    assert (move.proposal, move.target_entity_id, move.rule) == ("move", "y2", 3)
    assert eng.route(c1, _answers(0.2, "unlisted", 0.7, [0.1, 0.1]), keys, settings).proposal == "remove"
    assert eng.route(absent, _answers(0.2, "unlisted", 0.7, [0.1, 0.1]), keys, settings).proposal == "remove"
    assert eng.route(c1, _answers(0.2, "unlisted", 0.5, [0.1, 0.1]), keys, settings).proposal == "unsure"
    assert eng.route(c1, _answers(0.5, "holder", 0.9, [0.1, 0.1]), keys, settings).rule == 5


# --- sweep -------------------------------------------------------------------


def _c1(conn: sqlite3.Connection, n: int = 1, prefix: str = "") -> list[Entity]:
    """``n`` holders, each with the name of another entity as an alias (C1)."""
    holders = []
    for i in range(n):
        other = _put(conn, f"{prefix}Product {i}", "Tool")
        holders.append(_put(conn, f"{prefix}Vendor {i}", "Org", [other.name]))
    return holders


def test_a_sweep_records_the_query_and_the_proposal_and_does_not_change_the_graph(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    [holder] = _c1(conn)
    calls: list[dict] = []
    res = _sweep(conn, _fake(calls))
    assert res.detected == 1 and res.requests == 1 and res.cases_asked == 1 and res.input_tokens == 1200 and res.auto_applied == 0
    [case] = store.list_cases(conn, kb_ids=[0])
    assert (case["status"], case["proposal"]) == ("proposed", "remove")
    assert case["snapshot"]["route"]["rule"] == 4 and case["rule_version"]
    [query] = store.queries_of_case(conn, case["id"])
    assert (query["engine"], query["model"], query["status"], query["input_tokens"], query["sweep_id"]) == ("gemini-decisions", "gemini-decision-1", "ok", 1200, res.sweep_id)
    sweep_row = store.last_sweep(conn)
    assert sweep_row is not None and (sweep_row["trigger"], sweep_row["kb_scope"], sweep_row["requests"], sweep_row["finished_at"] is not None) == ("cli", "0", 1, True)
    assert _ent(conn, holder.id).aliases == ["Product 0"]
    # A proposed case is not asked again.
    assert _sweep(conn, _fake(calls)).requests == 0 and len(calls) == 1


def test_no_key_gives_engine_error_without_a_request_and_the_next_sweep_asks_again(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    _c1(conn)
    calls: list[dict] = []
    res = _sweep(conn, _fake(calls), api_key="  ")
    assert res.no_key and res.requests == 0 and res.errors == 1 and calls == []
    [case] = store.list_cases(conn, kb_ids=[0])
    assert case["status"] == "engine_error:no_key" and store.queries_of_case(conn, case["id"]) == []
    assert _sweep(conn, _fake(calls)).requests == 1
    assert _case(conn, case["id"])["status"] == "proposed"


def test_unset_thresholds_give_unsure_and_a_later_sweep_routes_the_stored_answers(conn: sqlite3.Connection) -> None:
    _c1(conn)
    calls: list[dict] = []
    _sweep(conn, _fake(calls))
    [case] = store.list_cases(conn, kb_ids=[0])
    assert (case["status"], case["proposal"]) == ("asked", "unsure")
    _thresholds(conn)
    assert _sweep(conn, _fake(calls)).requests == 0 and len(calls) == 1
    assert (_case(conn, case["id"])["status"], _case(conn, case["id"])["proposal"]) == ("proposed", "remove")


def test_three_errors_in_a_row_open_the_circuit_and_the_cases_stay_open(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    _c1(conn, 5)
    calls: list[dict] = []

    def broken(**kw: Any) -> Any:
        calls.append(kw)
        raise httpx.ConnectError("down")

    clock = [0.0]
    circuit = acs.Circuit(clock=lambda: clock[0])
    res = _sweep(conn, broken, circuit=circuit)
    assert res.requests == 3 and res.errors == 3 and res.circuit_open and len(calls) == 3
    statuses = sorted(c["status"] for c in store.list_cases(conn, kb_ids=[0]))
    assert statuses == ["engine_error:ConnectError"] * 3 + ["open"] * 2
    # No retry while the circuit is open; after 600 s the next sweep asks the error cases and the open cases again.
    assert _sweep(conn, broken, circuit=circuit).requests == 0
    clock[0] = 601.0
    res = _sweep(conn, _fake(calls), circuit=circuit)
    assert res.requests == 5 and {c["status"] for c in store.list_cases(conn, kb_ids=[0])} == {"proposed"}


def test_more_than_eight_others_is_unsure_without_a_request(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    for i in range(9):
        _put(conn, "Gizmo", "Tool" if i % 2 else "Product", sources=[f"x{i}"])
    holder = _put(conn, "Vendor", "Org", ["Gizmo"])
    calls: list[dict] = []
    res = _sweep(conn, _fake(calls))
    case = next(c for c in store.list_cases(conn, kb_ids=[0]) if c["entity_id"] == holder.id)
    assert (case["status"], case["proposal"]) == ("proposed", "unsure") and res.requests == 0 and calls == []
    route = case["snapshot"]["route"]
    assert (route["rule"], route["reason"]) == (0, "too_many_others") and isinstance(route["rule"], int)


def test_a_changed_holder_makes_the_case_stale_and_detect_makes_a_new_case(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    [holder] = _c1(conn)
    calls: list[dict] = []
    _sweep(conn, _fake(calls))
    [old] = store.list_cases(conn, kb_ids=[0])
    ent = _ent(conn, holder.id)
    ent.aliases.append("Vendor Zero Inc.")
    dbm.upsert_entity(conn, ent)
    conn.commit()
    res = _sweep(conn, _fake(calls))
    assert res.stale == 1 and res.requests == 1
    assert _case(conn, old["id"])["status"] == "stale"
    new = [c for c in store.list_cases(conn, kb_ids=[0]) if c["id"] != old["id"]]
    assert len(new) == 1 and new[0]["status"] == "proposed" and new[0]["norm_alias"] == "product 0"


def test_a_duplicate_proposal_makes_a_pair_review_item_and_the_case_reads_its_label(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    mcp = _put(conn, "MCP", "Framework", ["Model Context Protocol"])
    full = _put(conn, "Model Context Protocol", "Framework")
    _source(conn, mcp, title="older", raw_text="MCP", aliases=["Model Context Protocol"], fetched_at=1.0)
    latest = _source(conn, mcp, title="newer", raw_text="MCP is the Model Context Protocol", aliases=["Model Context Protocol"], fetched_at=5.0)
    calls: list[dict] = []
    res = _sweep(conn, _fake(calls, p_h=0.9, choice="holder", same=0.95))
    case = next(c for c in store.list_cases(conn, kb_ids=[0]) if c["entity_id"] == mcp.id)
    assert case["proposal"] == "duplicate" and case["snapshot"]["route"]["target_entity_id"] == full.id
    assert len(res.duplicate_items) >= 1
    judgement = acs.duplicate_judgement(conn, case["id"])
    assert judgement is not None and judgement["consensus"] is None and judgement["document_id"] == latest and judgement["candidate_id"] == full.id
    item = pair_review.get_item(conn, judgement["item_id"])
    assert item is not None
    assert json.loads(item["reasons"]) == ["alias_collision"] and item["snapshot_source"] == "current" and item["seq"] == -case["id"]
    for account in (1, 2):
        pair_review.set_verdict(conn, item_id=judgement["item_id"], account_id=account, verdict="same")
    again = acs.duplicate_judgement(conn, case["id"])
    assert again is not None and again["consensus"] == "same"
    # No merge: both entities stay.
    assert _ent(conn, mcp.id) is not None and _ent(conn, full.id) is not None


def _deciding(db: Path, decide: Any, inner: Any) -> Any:
    """A fake engine: a person decides the case on a second connection while the request runs."""

    def create(**kw: Any) -> Any:
        other = dbm.connect(db)
        try:
            decide(other)
        finally:
            other.close()
        return inner(**kw)

    return create


def test_a_rejection_during_the_request_stays_and_no_route_or_pair_review_item_is_written(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _thresholds(conn)
    mcp = _put(conn, "MCP", "Framework", ["Model Context Protocol"])
    _put(conn, "Model Context Protocol", "Framework")
    _source(conn, mcp, title="doc", raw_text="MCP is the Model Context Protocol", aliases=["Model Context Protocol"], fetched_at=1.0)
    [case] = [store.get_case(conn, i) for i in ac.detect(conn, 0, [mcp.id]).created]
    assert case is not None
    calls: list[dict] = []
    res = _sweep(conn, _deciding(tmp_path / "claire.db", lambda c: ac.reject_case(c, case["id"], account_id=1), _fake(calls, p_h=0.9, choice="holder", same=0.95)))
    assert res.requests == 1 and res.changed_meanwhile == 1 and res.duplicate_items == [] and not res.proposals
    after = _case(conn, case["id"])
    assert (after["status"], after["proposal"]) == ("rejected", None) and "route" not in (after["snapshot"] or {})
    assert acs.duplicate_judgement(conn, case["id"]) is None
    # The query of the request is recorded.
    assert [q["status"] for q in store.queries_of_case(conn, case["id"])] == ["ok"]


def test_an_apply_during_the_request_stays_and_auto_does_not_act(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _thresholds(conn)
    [holder] = _c1(conn)
    [case_id] = ac.detect(conn, 0, [holder.id]).created
    store.write_setting(conn, P + "role.remove", "auto", updated_by=None)
    store.write_setting(conn, P + "required_streak.remove", 1, updated_by=None)
    store.write_setting(conn, P + "run_cap.remove", 5, updated_by=None)
    calls: list[dict] = []
    res = _sweep(conn, _deciding(tmp_path / "claire.db", lambda c: ac.apply_case(c, case_id, action="remove", actor="account:1", account_id=1), _fake(calls)))
    assert res.requests == 1 and res.changed_meanwhile == 1 and res.auto_applied == 0 and res.auto_verify_failed == 0
    assert _case(conn, case_id)["status"] == "applied"
    assert [a["actor"] for a in store.actions_of_case(conn, case_id)] == ["account:1"]


def test_an_engine_error_does_not_overwrite_a_decision_during_the_request(conn: sqlite3.Connection, tmp_path: Path) -> None:
    _thresholds(conn)
    [holder] = _c1(conn)
    [case_id] = ac.detect(conn, 0, [holder.id]).created

    def broken(**_kw: Any) -> Any:
        raise httpx.ConnectError("down")

    res = _sweep(conn, _deciding(tmp_path / "claire.db", lambda c: ac.reject_case(c, case_id, account_id=1), broken))
    assert res.errors == 1 and res.changed_meanwhile == 1
    assert _case(conn, case_id)["status"] == "rejected"
    assert [q["status"] for q in store.queries_of_case(conn, case_id)] == ["error:ConnectError"]


def test_a_duplicate_without_a_source_document_waits_and_a_later_sweep_makes_the_item(conn: sqlite3.Connection, caplog: pytest.LogCaptureFixture) -> None:
    _thresholds(conn)
    mcp = _put(conn, "MCP", "Framework", ["Model Context Protocol"])
    full = _put(conn, "Model Context Protocol", "Framework")
    calls: list[dict] = []
    fake = _fake(calls, p_h=0.9, choice="holder", same=0.95)
    with caplog.at_level("WARNING", logger=acs.__name__):
        res = _sweep(conn, fake)
        case = next(c for c in store.list_cases(conn, kb_ids=[0]) if c["entity_id"] == mcp.id)
        assert (case["status"], case["proposal"]) == ("proposed", "duplicate") and res.duplicate_items == []
        assert case["snapshot"]["route"]["duplicate_item"] == "no_document" and acs.duplicate_judgement(conn, case["id"]) is None
        _sweep(conn, fake)
    assert sum("no stored source document" in r.getMessage() for r in caplog.records) == 1
    doc = _source(conn, mcp, title="doc", raw_text="MCP is the Model Context Protocol", aliases=["Model Context Protocol"], fetched_at=1.0)
    res = _sweep(conn, fake)
    assert res.requests == 0 and len(res.duplicate_items) == 1
    after = _case(conn, case["id"])
    judgement = acs.duplicate_judgement(conn, case["id"])
    assert judgement is not None and judgement["document_id"] == doc and judgement["candidate_id"] == full.id
    assert after["status"] == "proposed" and after["snapshot"]["route"]["duplicate_item"] == judgement["item_id"]
    # The item is made once: a further sweep does not try again.
    assert _sweep(conn, fake).duplicate_items == []


def test_alias_collision_items_do_not_change_the_jev_numbers_of_the_pair_review_report(conn: sqlite3.Connection) -> None:
    def log_item(entity: str, cand_id: str, cand: str, outcome: str, noul: float, ts: float) -> dict:
        return {
            "entity": entity, "stage": "no_match", "decision": "CREATE_NEW", "target_entity_id": None, "timestamp": ts,
            "input_snapshot": {"name": entity, "type": "Tool", "aliases": [], "observations": ["obs"]},
            "candidates": [{"id": cand_id, "name": cand, "type": "Tool", "outcome": outcome, "jev_noul": noul}],
            "shadow": {"engine": "jev", "role": "shadow", "status": "ok", "model": "jev-1.14.0", "latency_ms": 200.0},
        }

    doc = Document(title="Doc", raw_text="text", meta={"has_decision_stream": True, "resolution_log": [
        log_item("Antrea CNI", "e1", "Antrea", "invariant_reject", 0.97, 1.0),
        log_item("Data Center Investment", "e2", "Data Center", "judge_different", 0.65, 2.0),
    ]})
    dbm.insert_document(conn, doc, kb_id=0)
    conn.execute("DELETE FROM pair_review_items")
    pair_review.backfill_from_records(conn)
    ids = [int(r[0]) for r in conn.execute("SELECT id FROM pair_review_items ORDER BY id")]
    assert len(ids) == 2
    for account in (1, 2):
        pair_review.set_verdict(conn, item_id=ids[0], account_id=account, verdict="same")
        pair_review.set_verdict(conn, item_id=ids[1], account_id=account, verdict="different")
    pair_review.store_prelabels(conn, {ids[0]: {"engine": "gemini-decisions", "model": "gemini-decision-1", "status": "ok", "noul": 0.9, "confidence": 0.9}})
    conn.commit()
    jev_keys = ("judge", "pipeline_merges", "prelabel", "gate", "jev_by_model")
    item_keys = ("total", "with_consensus", "positives", "without_consensus", "with_prelabel")
    before = pair_review.report(conn)
    assert before["alias_collision"] == {"total": 0, "with_consensus": 0, "positives": 0}

    holder = _put(conn, "MCP", "Framework", ["Model Context Protocol"])
    other = _put(conn, "Model Context Protocol", "Framework")
    item_id = pair_review.insert_alias_collision_item(conn, kb_id=0, case_id=7, document_id=doc.id, decided_at=5.0, holder=holder, other=other)
    assert item_id is not None
    for account in (1, 2, 3):
        pair_review.set_verdict(conn, item_id=item_id, account_id=account, verdict="same")
    pair_review.store_prelabels(conn, {item_id: {"engine": "gemini-decisions", "model": "gemini-decision-1", "status": "ok", "noul": 0.1, "confidence": 0.9}})
    conn.commit()
    after = pair_review.report(conn)
    assert {k: after[k] for k in jev_keys} == {k: before[k] for k in jev_keys}
    assert {k: after["items"][k] for k in item_keys} == {k: before["items"][k] for k in item_keys}
    assert after["items"]["by_reason"]["alias_collision"] == 1 and "alias_collision" not in before["items"]["by_reason"]
    assert after["alias_collision"] == {"total": 1, "with_consensus": 1, "positives": 1}


# --- labels, streak, auto, run cap ------------------------------------------


def _propose(conn: sqlite3.Connection, n: int, calls: list[dict], prefix: str = "") -> list[dict]:
    _c1(conn, n, prefix)
    _sweep(conn, _fake(calls))
    return [c for c in store.list_cases(conn, kb_ids=[0]) if c["status"] == "proposed"]


def test_the_streak_counts_the_latest_correct_labels_of_one_class_and_model(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    calls: list[dict] = []
    cases = sorted(_propose(conn, 4, calls), key=lambda c: c["id"])
    ac.apply_case(conn, cases[0]["id"], action="remove", actor="account:1", account_id=1)
    ac.reject_case(conn, cases[1]["id"], account_id=1)
    assert acs.streak(conn, "remove") == 0
    ac.apply_case(conn, cases[2]["id"], action="remove", actor="account:1", account_id=1)
    ac.apply_case(conn, cases[3]["id"], action="remove", actor="account:1", account_id=1)
    assert acs.streak(conn, "remove") == 2 and acs.streak(conn, "move") == 0
    # A new model starts a new streak.
    assert acs.streak(conn, "remove", model="gemini-decision-2") == 0
    # An unsure verdict is no label.
    store.set_verdict(conn, case_id=cases[3]["id"], account_id=2, verdict="unsure")
    conn.commit()
    assert acs.streak(conn, "remove") == 2


def test_auto_applies_while_the_streak_holds_within_the_run_cap_and_a_rollback_stops_it(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    calls: list[dict] = []
    for case in _propose(conn, 2, calls):
        ac.apply_case(conn, case["id"], action="remove", actor="account:1", account_id=1)
    assert acs.streak(conn, "remove") == 2
    store.write_setting(conn, P + "role.remove", "auto", updated_by=None)
    store.write_setting(conn, P + "required_streak.remove", 2, updated_by=None)
    # No run cap: auto applies nothing.
    _c1(conn, 1, "B ")
    assert _sweep(conn, _fake(calls)).auto_applied == 0
    store.write_setting(conn, P + "run_cap.remove", 1, updated_by=None)
    for case in store.list_cases(conn, kb_ids=[0], status="proposed"):
        ac.reject_case(conn, case["id"], account_id=1)
    for case in _propose(conn, 2, calls, "C "):
        ac.apply_case(conn, case["id"], action="remove", actor="account:1", account_id=1)
    assert acs.streak(conn, "remove") == 2
    _c1(conn, 2, "D ")
    res = _sweep(conn, _fake(calls))
    assert res.auto_applied == 1 and res.proposals["remove"] == 2
    [auto] = [a for c in store.list_cases(conn, kb_ids=[0]) for a in store.actions_of_case(conn, c["id"]) if a["actor"] == "engine:auto"]
    assert _case(conn, auto["case_id"])["status"] == "applied"
    assert store.get_exclusion(conn, kb_id=0, entity_id=auto["entity_id"], norm_alias=_case(conn, auto["case_id"])["norm_alias"]) is not None
    # A confirm gives a correct label; a rollback of the automatic action gives a wrong label.
    ac.confirm_action(conn, auto["id"], account_id=1)
    assert acs.streak(conn, "remove") == 3
    ac.rollback_action(conn, auto["id"], by="account:1")
    assert acs.streak(conn, "remove") == 0
    # A raised N stops auto as well.
    store.write_setting(conn, P + "required_streak.remove", 50, updated_by=None)
    allowed, reason = acs.auto_decision(conn, store.read_settings(conn), "remove", model=eng.MODEL, applied_in_run=0, circuit_open=False)
    assert (allowed, reason) == (False, "streak_short")


def test_a_wrong_label_during_the_sweep_stops_auto_before_the_next_action(conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    _thresholds(conn)
    calls: list[dict] = []
    cases = sorted(_propose(conn, 3, calls), key=lambda c: c["id"])
    for case in cases[:2]:
        ac.apply_case(conn, case["id"], action="remove", actor="account:1", account_id=1)
    assert acs.streak(conn, "remove") == 2
    store.write_setting(conn, P + "role.remove", "auto", updated_by=None)
    store.write_setting(conn, P + "required_streak.remove", 2, updated_by=None)
    store.write_setting(conn, P + "run_cap.remove", 5, updated_by=None)
    conn.commit()
    real_labels = acs.labels
    seen: list[int] = []

    def labels_then_a_wrong_label(c: sqlite3.Connection):
        result = real_labels(c)
        if not seen:
            # A person rejects a proposal after the sweep read the labels: the read result is now stale.
            ac.reject_case(conn, cases[2]["id"], account_id=2)
        seen.append(1)
        return result

    monkeypatch.setattr(acs, "labels", labels_then_a_wrong_label)
    _c1(conn, 1, "D ")
    res = _sweep(conn, _fake(calls))
    assert res.auto_applied == 0
    assert real_labels(conn)[-1].correct is False


def test_a_removal_is_a_correct_label_of_a_move_proposal_of_a_name_collision(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    calls: list[dict] = []
    _c1(conn, 2)
    _sweep(conn, _fake(calls, p_h=0.1, choice="other_1", conf=0.9))
    cases = sorted((c for c in store.list_cases(conn, kb_ids=[0]) if c["proposal"] == "move"), key=lambda c: c["id"])
    assert len(cases) == 2 and all(c["case_class"] == "name_collision" for c in cases)
    # The move of a name collision removes the alias from X only: a removal by a person has the same effect.
    ac.apply_case(conn, cases[0]["id"], action="remove", actor="account:1", account_id=1)
    ac.apply_case(conn, cases[1]["id"], action="move", target_entity_id=cases[1]["other_ids"][0], actor="account:1", account_id=1)
    assert [label.correct for label in acs.labels(conn)] == [True, True] and acs.streak(conn, "move") == 2


def test_labels_read_a_fixed_number_of_queries(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    calls: list[dict] = []

    def statements() -> int:
        seen: list[str] = []
        conn.set_trace_callback(seen.append)
        try:
            acs.labels(conn)
        finally:
            conn.set_trace_callback(None)
        return len(seen)

    for case in _propose(conn, 2, calls):
        ac.apply_case(conn, case["id"], action="remove", actor="account:1", account_id=1)
    few = statements()
    for case in _propose(conn, 5, calls, "B "):
        ac.apply_case(conn, case["id"], action="remove", actor="account:1", account_id=1)
    assert statements() == few and acs.streak(conn, "remove") == 7


def test_the_report_counts_labels_proposals_engine_status_and_tokens(conn: sqlite3.Connection) -> None:
    _thresholds(conn)
    calls: list[dict] = []
    cases = _propose(conn, 3, calls)
    ac.apply_case(conn, cases[0]["id"], action="remove", actor="account:1", account_id=1)
    ac.apply_case(conn, cases[1]["id"], action="remove", actor="account:1", account_id=1)
    ac.reject_case(conn, cases[2]["id"], account_id=1)
    rep = acs.report(conn)
    m = rep["classes"]["remove"]["models"]["gemini-decision-1"]
    assert (m["labels"], m["correct"], m["wrong"], m["streak"], m["required_streak"]) == (3, 2, 1, 0, 10)
    assert m["precision"] == round(2 / 3, 4) and m["precision_low95"] == pair_review.wilson_low(2, 3)
    assert m["required_streak_low95"] == pytest.approx(0.7225, abs=1e-3)
    assert rep["classes"]["move"]["models"]["gemini-decision-1"]["labels"] == 0
    assert rep["proposals"] == {"remove": 3} and rep["unsure"] == 0
    assert rep["engine"]["gemini-decisions/gemini-decision-1"] == {"engine": "gemini-decisions", "model": "gemini-decision-1", "requests": 3, "input_tokens": 3600, "status": {"ok": 3}}
    assert rep["input_tokens"] == 3600 and rep["last_sweep"]["requests"] == 3


def test_the_rate_limit_waits_when_the_window_is_full() -> None:
    now = [0.0]
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    limiter = acs.RateLimiter(per_minute=2, clock=lambda: now[0], sleep=sleep)
    limiter.wait()
    now[0] = 10.0
    limiter.wait()
    limiter.wait()
    assert slept == [50.0]


# --- refresh loop and CLI ----------------------------------------------------


def test_the_refresh_loop_runs_one_sweep_when_due_and_a_failure_does_not_stop_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    db = tmp_path / "claire.db"
    c = dbm.connect(db)
    dbm.init_db(c)
    settings = SimpleNamespace(db_file=db, data_dir=tmp_path, gemini_api_key="k")
    runs: list[dict] = []

    def fake_run(conn: Any, **kw: Any) -> Any:
        runs.append(kw)
        return SimpleNamespace(to_dict=lambda: {"sweep_id": 1, "kb_scope": "all", "detected": 0, "stale": 0, "requests": 0, "input_tokens": 0, "errors": 0, "auto_applied": 0, "proposals": {}, "duplicate_items": [], "auto_verify_failed": 0, "no_key": False, "circuit_open": False, "limit_reached": False})

    monkeypatch.setattr(acs, "run_sweep", fake_run)
    assert cli._scheduled_alias_correction_sweep(settings) is None  # sweep_enabled is off
    store.write_setting(c, P + "sweep_enabled", True, updated_by=None)
    cli._refresh_loop_alias_correction(settings)
    assert len(runs) == 1 and runs[0]["trigger"] == "schedule" and runs[0]["kb_ids"] is None and runs[0]["api_key"] == "k"
    assert "Alias correction sweep #1" in capsys.readouterr().out
    # The last sweep is new: no sweep is due.
    store.start_sweep(c, trigger="cli", kb_scope="all")
    c.commit()
    assert cli._scheduled_alias_correction_sweep(settings) is None and len(runs) == 1

    def boom(_settings: Any) -> Any:
        raise RuntimeError("database is gone")

    monkeypatch.setattr(cli, "_scheduled_alias_correction_sweep", boom)
    cli._refresh_loop_alias_correction(settings)
    assert "Alias correction sweep error" in capsys.readouterr().out
    c.close()


def test_a_sweep_of_one_knowledge_base_does_not_push_back_the_scheduled_sweep(conn: sqlite3.Connection) -> None:
    store.write_setting(conn, P + "sweep_enabled", True, updated_by=None)
    assert acs.sweep_due(conn) == (True, "due")
    store.start_sweep(conn, trigger="cli", kb_scope="0")
    conn.commit()
    assert acs.sweep_due(conn) == (True, "due")
    store.start_sweep(conn, trigger="schedule", kb_scope="all")
    conn.commit()
    assert acs.sweep_due(conn) == (False, "not_due")


def test_the_refresh_hook_does_not_make_a_missing_database(tmp_path: Path) -> None:
    db = tmp_path / "none" / "claire.db"
    db.parent.mkdir()
    settings = SimpleNamespace(db_file=db, data_dir=tmp_path, gemini_api_key="k")
    assert cli._scheduled_alias_correction_sweep(settings) is None
    assert not db.exists() and list(db.parent.iterdir()) == []


def test_cli_sweep_refuses_a_limit_below_one(conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    conn.close()
    settings = SimpleNamespace(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    monkeypatch.setattr(cli, "get_effective_settings", lambda args, doc_target=None: (settings, None))
    monkeypatch.setattr(cli, "_alias_correction_server_key", lambda: "")
    for value in ("0", "-3"):
        assert cli.main(["alias-correction", "sweep", "--all", "--limit", value]) == 1
        captured = capsys.readouterr()
        assert "--limit must be 1 or more" in captured.err and "Traceback" not in captured.err + captured.out
    check = dbm.connect(tmp_path / "claire.db")
    assert store.last_sweep(check) is None
    check.close()


def test_cli_sweep_and_report(conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _c1(conn)
    conn.close()
    settings = SimpleNamespace(db_file=tmp_path / "claire.db", data_dir=tmp_path)
    monkeypatch.setattr(cli, "get_effective_settings", lambda args, doc_target=None: (settings, None))
    monkeypatch.setattr(cli, "_alias_correction_server_key", lambda: "")

    def run(*argv: str) -> dict:
        assert cli.main(["alias-correction", *argv, "--json"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["status"] == "success", out
        return out["data"]

    swept = run("sweep", "--all", "--limit", "5")
    assert swept["no_key"] is True and swept["requests"] == 0 and swept["kb_scope"] == "all" and swept["detected"] == 1
    rep = run("report")
    assert rep["case_status"] == {"engine_error:no_key": 1} and rep["last_sweep"]["trigger"] == "cli"
    assert cli.main(["alias-correction", "sweep", "--all"]) == 0
    text = capsys.readouterr().out
    assert "Alias correction sweep #2" in text and "no Gemini key" in text
    assert cli.main(["alias-correction", "report"]) == 0
    assert "action class remove" in capsys.readouterr().out


# --- end to end --------------------------------------------------------------


def test_e2e_ingest_sweep_and_correction_of_a_version_alias(conn: sqlite3.Connection) -> None:
    """End to end: the pipeline ingests a document that gives a version alias, a sweep with a fake engine proposes its removal with the document as evidence, a person applies it, and a later document does not add the alias again."""
    _thresholds(conn)
    vstore = VectorStore(conn, "brute")

    class Prov(MockProvider):
        def __init__(self, ents: list[dict]) -> None:
            self._ents = ents

        def extract(self, doc, ontology_block=None, **kwargs):
            # The raw response is the source of Provenance (the evidence of the sweep).
            return ExtractionResult(summary="s", entities=[ExtractedEntity(**e) for e in self._ents], relations=[], raw_response=json.dumps({"entities": self._ents}))

    def fetch(title: str, text: str):
        return lambda *a, **k: Document(title=title, raw_text=text, source_type="text", content_hash=title)

    ent = {"name": "VMware Cloud Foundation", "type": "Tool", "aliases": ["VCF 9.0"], "observations": ["a private cloud stack"]}
    ingest("x", conn=conn, provider=Prov([ent]), vstore=vstore, fetch_fn=fetch("release", "VMware Cloud Foundation (VCF 9.0) is out."))
    vcf = dbm.find_entities_by_norm(conn, "vmware cloud foundation", kb_id=0)[0]
    assert vcf.aliases == ["VCF 9.0"]
    calls: list[dict] = []
    res = _sweep(conn, _fake(calls, p_h=0.05, choice="unlisted", conf=0.95))
    assert res.requests == 1
    shared = json.loads(calls[0]["input"])
    assert shared["evidence"][0]["title"] == "release" and "VCF 9.0" in shared["evidence"][0]["windows"][0]
    assert list(calls[0]["questions"]) == ["alias_names_holder", "alias_owner"]
    [case] = store.list_cases(conn, kb_ids=[0])
    assert (case["case_class"], case["proposal"], case["status"]) == ("version_alias", "remove", "proposed")
    applied = ac.apply_case(conn, case["id"], action="remove", actor="account:1", account_id=1)
    assert applied.status == "applied" and acs.streak(conn, "remove") == 1
    ingest("x", conn=conn, provider=Prov([dict(ent, observations=["a stack"])]), vstore=vstore, fetch_fn=fetch("again", "VCF 9.0 again."))
    assert _ent(conn, vcf.id).aliases == []
