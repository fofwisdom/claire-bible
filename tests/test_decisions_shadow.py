"""Gemini Decisions shadow for the entity judgement and the relation judgement (docs/design/DECISIONS_SHADOW_DESIGN.md)."""

from __future__ import annotations

import concurrent.futures
import json
import sqlite3
from typing import Any

import httpx
import pytest
from google.genai.decisions import ChoiceAnswer, ChoiceQuestion, CreateDecisionResponse, NoulAnswer, NoulQuestion

from claire.core.config import Settings
from claire.extract import decisions_prelabel
from claire.extract import decisions_shadow as ds
from claire.extract.provider import ExtractedEntity, ExtractionResult, RelationJudgement
from claire.extract.resolver import resolve_or_create
from claire.ontology.base import Document, Entity
from claire.store import db as dbm
from claire.store import pair_review
from claire.store.vectors import VectorStore

SERVER_KEY = "AIzaServerKeyForDecisionsShadow012345"
MEMBER_KEY = "AIzaMemberKeyForDecisionsShadow012345"


class _InlineExecutor(concurrent.futures.Executor):
    """Runs each call at submit, so that a test reads the result without threads."""

    def submit(self, fn, /, *args, **kwargs):
        future: concurrent.futures.Future = concurrent.futures.Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as exc:  # noqa: BLE001
            future.set_exception(exc)
        return future


def _answering(calls: list[dict[str, Any]], *, noul: float = 0.9, context_noul: float = 0.2):
    """A ``create`` function that answers each question: ``noul`` for a request without ``source_document``, ``context_noul`` with it, and the first option of each choice."""

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        has_context = "source_document" in json.loads(kwargs["input"])
        answers: dict[str, Any] = {}
        for key, question in kwargs["questions"].items():
            if question["type"] == "noul":
                value = context_noul if has_context else noul
                answers[key] = NoulAnswer(type="noul", noul=value, confidence=max(value, 1 - value))
            else:
                first = sorted(question["criteria"])[0]
                answers[key] = ChoiceAnswer(type="choice", choice=first, confidence=0.6, probabilities={k: (0.6 if k == first else 0.4 / max(1, len(question["criteria"]) - 1)) for k in question["criteria"]})
        return CreateDecisionResponse(answers=answers)

    return create


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    dbm.init_db(conn)
    return conn


def _snap(name: str, etype: str = "Tool") -> dict[str, Any]:
    return {"name": name, "type": etype, "aliases": [], "observations": [f"about {name}"]}


# --- Requests -----------------------------------------------------------------


def test_plain_request_is_the_prelabel_request_and_context_adds_the_source_document() -> None:
    new_entity = _snap("GenAI SDK", "Framework")
    candidates = [("ent_a", _snap("Google Gen AI SDK", "Framework")), ("ent_b", _snap("ADK", "Framework"))]
    source = ds.source_document_context("A2UI guide", "Call the GenAI SDK from the agent. The GenAI SDK is the Google Gen AI SDK.", ["GenAI SDK"])
    keys, plain, context = ds.build_entity_requests(new_entity, candidates, source_document=source)

    assert keys == {"c1": "ent_a", "c2": "ent_b"}
    items = [
        {"id": n, "document_id": "d", "seq": 0, "decided_at": 1.0, "new_entity": json.dumps(new_entity), "candidate": json.dumps(snap)}
        for n, (_, snap) in enumerate(candidates, 1)
    ]
    prelabel_request = decisions_prelabel.build_request(items)
    assert plain is not None and (plain.input_text, plain.questions) == (prelabel_request.input_text, prelabel_request.questions)
    assert context is not None
    state = json.loads(context.input_text)
    assert state["source_document"]["title"] == "A2UI guide" and 1 <= len(state["source_document"]["windows"]) <= ds.CONTEXT_MAX_WINDOWS
    assert context.questions["c1"]["instructions"].endswith(ds.CONTEXT_INSTRUCTIONS)
    for question in [*plain.questions.values(), *context.questions.values()]:
        NoulQuestion.model_validate(question)

    assert ds.source_document_context("t", "no occurrence here", ["GenAI SDK"]) is None
    assert ds.build_entity_requests(new_entity, [], source_document=source) == ({}, None, None)


def test_relation_request_takes_its_types_from_the_tbox() -> None:
    from claire.ontology import tbox

    pairs = [(_snap("AlphaTool", "Tool"), _snap("BetaLib", "Tool")), (_snap("Ada", "Person"), _snap("Grace", "Person"))]
    keys, request = ds.build_relation_request(pairs, context="문서: Text Note", worldview="fictional")

    assert keys == ["p1", "p2"] and request is not None
    shared = json.loads(request.input_text)
    assert shared["context"] == "문서: Text Note" and ds.RELATION_WORLDVIEW["fictional"] in shared["task"]
    assert shared["pairs"]["p1"]["a"]["name"] == "AlphaTool" and shared["pairs"]["p1"]["b"]["type"] == "Tool"
    NoulQuestion.model_validate(request.questions["p1_rel"])
    type_options = request.questions["p1_type"]["criteria"]
    assert "related_to" not in type_options and type_options["uses"] == tbox.RELATIONS["uses"].description
    assert all(tbox.validate_relation(name, "Tool", "Tool").ok for name in type_options)
    ChoiceQuestion.model_validate(request.questions["p1_type"])
    assert set(request.questions["p1_dir"]["criteria"]) == {"forward", "backward", "bidirectional"}
    person_types = ds.relation_type_options("Person", "Person")
    assert ("p2_type" in request.questions) == (len(person_types) >= 2)
    assert ds.build_relation_request([], context="", worldview="real") == ([], None)


# --- Evaluator: failures, circuit -----------------------------------------------


def test_failures_give_a_status_open_the_circuit_and_never_raise() -> None:
    request = ds.ShadowRequest("{}", {"c1": {"type": "noul", "instructions": "?", "criteria": {}}, "c2": {"type": "noul", "instructions": "?", "criteria": {}}})

    class _Http(Exception):
        def __init__(self, status_code: int, body: str = "") -> None:
            super().__init__(str(status_code))
            self.status_code, self.body = status_code, body

    def status_of(create: Any, shadow: ds.DecisionsShadow | None = None) -> str:
        evaluator = shadow or ds.DecisionsShadow(create, executor=_InlineExecutor())
        return evaluator.collect(evaluator.submit(request)).meta["status"]

    def raising(exc: Exception):
        def create(**_kwargs: Any) -> Any:
            raise exc

        return create

    assert status_of(raising(httpx.ReadTimeout("slow"))) == "error:ReadTimeout"
    timed_out = ds.DecisionsShadow(raising(RuntimeError("Cannot send a request, as the client has been closed.")), executor=_InlineExecutor())
    assert timed_out.collect(timed_out.submit(request)).meta["error"] == "Cannot send a request, as the client has been closed."
    assert status_of(raising(_Http(429))) == "http_429"
    assert status_of(raising(_Http(400, json.dumps({"error": {"code": "safety"}})))) == "blocked:safety"
    assert status_of(lambda **_k: CreateDecisionResponse(answers={})) == "error:no_answer"
    partial = ds.DecisionsShadow(lambda **_k: CreateDecisionResponse(answers={"c1": NoulAnswer(type="noul", noul=0.4, confidence=0.6)}), executor=_InlineExecutor())
    answer = partial.collect(partial.submit(request))
    assert answer.meta["status"] == "partial" and answer.meta["answered"] == 1 and answer.answers["c1"]["noul"] == 0.4

    now = [0.0]
    breaker = ds.DecisionsShadow(raising(_Http(429)), executor=_InlineExecutor(), clock=lambda: now[0])
    assert [status_of(None, breaker) for _ in range(4)] == ["http_429", "http_429", "http_429", "circuit_open"]
    now[0] = ds.CIRCUIT_COOLDOWN_S + 1
    assert status_of(None, breaker) == "http_429"

    blocked = ds.DecisionsShadow(raising(_Http(400, json.dumps({"error": {"code": "safety"}}))), executor=_InlineExecutor())
    assert [status_of(None, blocked) for _ in range(4)] == ["blocked:safety"] * 4
    assert breaker.collect(breaker.submit(None)).meta == {"status": "no_questions", "questions": 0}


# --- Gate: switch, key, accounts ----------------------------------------------------


def test_the_evaluator_is_for_all_accounts_with_the_server_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from claire.accounts import provider_policy as pp
    from claire.accounts.server_tier import ServerTier

    made_with: list[str] = []
    monkeypatch.setattr(ds, "_client_create", lambda api_key: made_with.append(api_key) or (lambda **_k: None))
    monkeypatch.setattr(ds, "_shadow_cache", {})
    conn = _memory_db()
    base = Settings(_env_file=None, gemini_api_key=SERVER_KEY)
    member_ctx = pp.ProviderContext(
        account_id=7, is_admin=False, source="byok", provider="gemini", model="gemini-test", embed_model="embed-test", effort="medium",
        credential_key="byok:abcd1234", tier=ServerTier(), api_key=MEMBER_KEY,
    )
    admin, member = pp.settings_for_context(base, pp.admin_context(base)), pp.settings_for_context(base, member_ctx)
    assert member.gemini_api_key == MEMBER_KEY and member.server_gemini_api_key == SERVER_KEY and admin.server_gemini_api_key == SERVER_KEY

    assert ds.read_enabled(conn) is False
    assert ds.make_decisions_shadow(conn, admin) is None and ds.make_decisions_shadow(conn, member) is None
    ds.write_enabled(conn, True, updated_by=1)
    assert ds.make_decisions_shadow(conn, admin) is not None
    assert ds.make_decisions_shadow(conn, member) is ds.make_decisions_shadow(conn, admin)
    assert made_with == [SERVER_KEY]
    assert ds.make_decisions_shadow(conn, pp.settings_for_context(Settings(_env_file=None, gemini_api_key=""), member_ctx)) is None
    ds.write_enabled(conn, False, updated_by=1)
    assert ds.make_decisions_shadow(conn, member) is None
    conn.close()


# --- Resolver -----------------------------------------------------------------


def _fixed_thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    import claire.extract.resolver as resolver_mod

    monkeypatch.setattr(resolver_mod, "_get_tier_thresholds", lambda: (0.93, 0.72, 0.70, 0.55, False))


def _decision(res: Any) -> Any:
    assert res.decision is not None
    return res.decision


def _seed(conn: sqlite3.Connection, vstore: VectorStore, ent: Entity, vec: list[float]) -> Entity:
    dbm.upsert_entity(conn, ent)
    vstore.put(ent.id, vec, "claire")
    return ent


@pytest.mark.parametrize("noul", [0.02, 0.98])
def test_the_shadow_records_its_answers_and_changes_no_decision(monkeypatch: pytest.MonkeyPatch, noul: float) -> None:
    _fixed_thresholds(monkeypatch)
    conn = _memory_db()
    vstore = VectorStore(conn, "brute")
    letta = _seed(conn, vstore, Entity(type="Framework", name="Letta", observations=["memory"], sources=["doc_1"]), [0.85, 0.5268, 0.0])
    org = _seed(conn, vstore, Entity(type="Org", name="Letta Inc", sources=["doc_1"]), [0.9, 0.4359, 0.0])
    calls: list[dict[str, Any]] = []
    shadow = ds.DecisionsShadow(_answering(calls, noul=noul, context_noul=1 - noul), executor=_InlineExecutor())
    contexts: list[tuple[str, list[str]]] = []

    def context_fn(name: str, aliases: list[str]) -> dict[str, Any] | None:
        contexts.append((name, aliases))
        return {"title": "Doc", "windows": ["Agent Memory Server is a new server."]}

    res = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=["AMS"], observations=["a server"], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=lambda nm, et, obs, cand, aliases=None: False, decisions_shadow=shadow, context_fn=context_fn,
    )

    assert res.created is True and _decision(res).decision == "CREATE_NEW"
    by_id = {c["id"]: c for c in _decision(res).candidates}
    assert by_id[letta.id]["outcome"] == "judge_different" and by_id[org.id]["outcome"] == "invariant_reject"
    assert by_id[letta.id]["decisions_noul"] == noul and by_id[letta.id]["decisions_noul_context"] == pytest.approx(1 - noul)
    assert by_id[org.id]["decisions_noul"] == noul
    record = _decision(res).decisions_shadow
    assert record["engine"] == "gemini-decisions" and record["role"] == "shadow" and record["model"] == "gemini-decision-1"
    assert record["plain"]["status"] == "ok" and record["plain"]["questions"] == 2 and record["plain"]["answered"] == 2
    assert record["context"]["status"] == "ok" and record["context"]["windows"] == 1
    assert contexts == [("Agent Memory Server", ["AMS"])]
    assert len(calls) == 2 and json.loads(calls[0]["input"])["candidates"]["c1"]["observations"] in (["memory"], [])
    restored = type(_decision(res)).from_dict(_decision(res).to_dict())
    assert restored.decisions_shadow == record
    conn.close()


def test_no_context_request_without_an_occurrence_and_no_call_for_gate_1(monkeypatch: pytest.MonkeyPatch) -> None:
    _fixed_thresholds(monkeypatch)
    conn = _memory_db()
    vstore = VectorStore(conn, "brute")
    _seed(conn, vstore, Entity(type="Framework", name="Letta", sources=["doc_1"]), [0.85, 0.5268, 0.0])
    calls: list[dict[str, Any]] = []
    shadow = ds.DecisionsShadow(_answering(calls), executor=_InlineExecutor())

    res = resolve_or_create(
        conn, vstore, name="Agent Memory Server", etype="Framework", aliases=[], observations=[], document_id="doc_2",
        embed_fn=lambda: [1.0, 0.0, 0.0], judge_fn=lambda nm, et, obs, cand, aliases=None: False, decisions_shadow=shadow, context_fn=lambda name, aliases: None,
    )
    assert _decision(res).decisions_shadow["context"]["status"] == "no_context" and _decision(res).decisions_shadow["plain"]["status"] == "ok"
    assert "decisions_noul_context" not in _decision(res).candidates[0] and len(calls) == 1

    exact = resolve_or_create(
        conn, vstore, name="Letta", etype="Framework", aliases=[], observations=[], document_id="doc_3",
        embed_fn=lambda: [1.0, 0.0, 0.0], decisions_shadow=shadow, context_fn=lambda name, aliases: None,
    )
    assert _decision(exact).stage == "exact_match" and _decision(exact).decisions_shadow is None and len(calls) == 1
    conn.close()


# --- End to end: the ingest of a member ------------------------------------------


class _Provider:
    name = "gemini"
    model = "gemini-test"
    embed_model = "gemini-embedding-001"
    effort = "medium"

    def __init__(self, *, relation_type: str = "uses", fail_relation: bool = False) -> None:
        self.relation_type, self.fail_relation = relation_type, fail_relation

    def has_embed_capability(self) -> bool:
        return True

    def classify_watch(self, doc: Document) -> dict:
        return {"watch": False, "interval_days": 30, "reason": "static"}

    def extract(self, doc: Document, ontology_block: str = "", *, effort: str | None = None) -> ExtractionResult:
        return ExtractionResult(summary="Full summary", entities=[ExtractedEntity(name="AlphaTool Variant", type="Tool", observations=["improved version"])], relations=[], model=self.model)

    def render_detail(self, doc: Document, format: str = "adoc", focus: str | None = None, *, template: str, effort: str | None = None) -> str:
        return "= Detail\n\nRendered content"

    def embed(self, text: str, *, task_type: str | None = None, title: str | None = None) -> list[float]:
        return [1.0, 0.0, 0.0]

    def judge_same_entity(self, mc, *, document_id: str | None = None) -> bool:
        return False

    def judge_relationship(self, rc, *, document_id: str | None = None) -> RelationJudgement:
        if self.fail_relation:
            raise RuntimeError("judge down")
        return RelationJudgement(has_relation=True, relation_type=self.relation_type, direction="forward", confidence=0.9, reason="AlphaTool Variant는 AlphaTool을 사용한다.")


def _member_settings() -> Settings:
    from claire.accounts import provider_policy as pp
    from claire.accounts.server_tier import ServerTier

    base = Settings(_env_file=None, CLAIRE_PROVIDER="gemini", GEMINI_API_KEY=SERVER_KEY, gemini_model="gemini-test", CLAIRE_ENVIRONMENT="development")
    ctx = pp.ProviderContext(
        account_id=7, is_admin=False, source="byok", provider="gemini", model="gemini-test", embed_model="gemini-embedding-001", effort="medium",
        credential_key="byok:abcd1234", tier=ServerTier(), api_key=MEMBER_KEY,
    )
    return pp.settings_for_context(base, ctx)


def _ingest_one(monkeypatch: pytest.MonkeyPatch, provider: Any, *, enabled: bool = True) -> tuple[sqlite3.Connection, Document, list[dict[str, Any]], list[str]]:
    from claire.ingest.pipeline import ingest

    _fixed_thresholds(monkeypatch)
    calls: list[dict[str, Any]] = []
    keys: list[str] = []
    monkeypatch.setattr(ds, "_client_create", lambda api_key: keys.append(api_key) or _answering(calls, noul=0.9, context_noul=0.2))
    monkeypatch.setattr(ds, "_shadow_cache", {})
    conn = _memory_db()
    ds.write_enabled(conn, enabled, updated_by=1)
    vstore = VectorStore(conn, "brute")
    existing = Entity(type="Tool", name="AlphaTool", observations=["existing tool"], sources=["d0"])
    rel_cand = Entity(type="Tool", name="BetaLib", observations=["related library"], sources=["d0"])
    for ent, vec in ((existing, [0.80, 0.60, 0.0]), (rel_cand, [0.58, 0.81, 0.0])):
        dbm.upsert_entity(conn, ent)
        vstore.put(ent.id, vec, "gemini-embedding-001")
    doc = Document(id="doc_full", title="Text Note", raw_text="Body text: the AlphaTool Variant comes after AlphaTool.", source_type="text", content_hash="h_d2")
    report = ingest("d2", conn=conn, provider=provider, vstore=vstore, prefetched=doc, settings=_member_settings())
    assert report.error is None
    stored = dbm.get_document(conn, doc.id, kb_id=dbm.ANY_KB)
    assert stored is not None
    return conn, stored, calls, keys


def test_e2e_member_ingest_records_the_entity_shadow_the_relation_log_and_the_prelabel(monkeypatch: pytest.MonkeyPatch) -> None:
    conn, stored, calls, keys = _ingest_one(monkeypatch, _Provider())

    assert keys == [SERVER_KEY]
    decision = stored.meta["resolution_log"][0]
    assert decision["decision"] == "CREATE_NEW"
    record = decision["decisions_shadow"]
    assert record["plain"]["status"] == "ok" and record["context"]["status"] == "ok" and record["context"]["windows"] >= 1
    judged = next(c for c in decision["candidates"] if c["outcome"] == "judge_different")
    assert judged["decisions_noul"] == 0.9 and judged["decisions_noul_context"] == 0.2 and "jev_noul" not in judged
    assert stored.meta["model_lineage"]["decisions_shadow"] == {"enabled": True, "role": "shadow", "evaluated": 1, "status": "ok", "model": "gemini-decision-1"}

    relation_log = stored.meta["relation_log"]
    assert len(relation_log) == 1
    entry = relation_log[0]
    assert (entry["a_name"], entry["b_name"], entry["a_type"], entry["b_type"]) == ("AlphaTool Variant", "AlphaTool", "Tool", "Tool")
    assert entry["judge"]["status"] == "ok" and entry["judge"]["has_relation"] is True and entry["judge"]["relation_class"] == "uses"
    assert entry["judge"]["reason"].startswith("AlphaTool Variant") and entry["judge"]["judge_ms"] >= 0.0
    assert entry["edge_added"] is True and "edge_reject" not in entry
    assert entry["shadow"]["rel_noul"] == 0.9 and entry["shadow"]["direction"] == "backward" and "type" in entry["shadow"]
    assert stored.meta["relation_shadow"]["status"] == "ok" and stored.meta["relation_shadow"]["questions"] == 3
    relation_request = next(c for c in calls if "pairs" in json.loads(c["input"]))
    assert json.loads(relation_request["input"])["context"].startswith("문서: Text Note")

    items = [dict(r) for r in conn.execute("SELECT * FROM pair_review_items").fetchall()]
    item = next(i for i in items if json.loads(i["candidate"])["name"] == "AlphaTool")
    assert "disagree" in json.loads(item["reasons"]) and "near_variant" in json.loads(item["reasons"])
    assert (item["prelabel_status"], item["prelabel_engine"], item["prelabel_model"], item["prelabel_noul"]) == ("ok", "gemini-decisions", "gemini-decision-1", 0.9)
    assert item["decisions_noul_context"] == 0.2 and item["jev_noul"] is None
    assert pair_review.items_without_prelabel([item]) == []
    report = pair_review.report(conn)
    assert report["decisions_context"]["items"] >= 1 and report["decisions_context"]["agreement_with_judge"] == 1.0

    from claire.ops.graph_bundle_review import REVIEW_SCHEMA_VERSION, export_review_evidence

    export = sqlite3.connect(":memory:")
    export.row_factory = sqlite3.Row
    entity_ids = {r[0] for r in conn.execute("SELECT id FROM entities")}
    summary = export_review_evidence(conn, export, settings=_member_settings(), data_dir=None, entity_ids=entity_ids, document_ids={stored.id}, now_epoch=1.0)
    assert REVIEW_SCHEMA_VERSION == 6 and summary["schema_version"] == 6
    assert summary["decisions_shadow_decisions"] == 1 and summary["relation_judgements"] == 1
    pair_row = dict(export.execute("SELECT * FROM review_decisions_pairs WHERE outcome='judge_different'").fetchone())
    assert (pair_row["decisions_noul"], pair_row["decisions_noul_context"], pair_row["plain_status"], pair_row["context_status"], pair_row["jev_noul"]) == (0.9, 0.2, "ok", "ok", None)
    relation_row = dict(export.execute("SELECT * FROM review_relation_judgements").fetchone())
    assert (relation_row["judge_status"], relation_row["has_relation"], relation_row["relation_class"], relation_row["edge_added"], relation_row["edge_reject"]) == ("ok", 1, "uses", 1, None)
    assert relation_row["shadow_rel_noul"] == 0.9 and relation_row["shadow_status"] == "ok"
    assert "reason" not in relation_row
    meta = {r["key"]: json.loads(r["value"]) for r in export.execute("SELECT key, value FROM review_meta")}
    assert meta["pipeline"]["decisions_shadow_enabled"] is True
    assert meta["decisions_shadow"]["plain"]["agreement_with_llm_judge"]["0.5"] == {"decisions_same_llm_different": 1}
    assert meta["decisions_shadow"]["context"]["agreement_with_llm_judge"]["0.5"] == {"both_different": 1}
    assert meta["relation_judge"]["judge"]["by_class"] == {"uses": 1} and meta["relation_judge"]["shadow"]["presence_agreement_at_0.5"] == {"both_same": 1}
    assert export.execute("SELECT decisions_noul_context FROM review_pair_items").fetchone()[0] == 0.2
    export.close()
    conn.close()


def test_relation_log_keeps_a_judge_error_and_a_tbox_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    conn, stored, _calls, _keys = _ingest_one(monkeypatch, _Provider(fail_relation=True), enabled=False)
    entry = stored.meta["relation_log"][0]
    assert entry["judge"]["status"] == "error" and set(entry["judge"]) == {"status", "judge_ms"} and entry["edge_added"] is False
    assert "shadow" not in entry and "relation_shadow" not in stored.meta and "decisions_shadow" not in stored.meta["model_lineage"]
    assert stored.meta["resolution_log"][0]["decisions_shadow"] is None
    assert conn.execute("SELECT COUNT(*) FROM pair_review_items").fetchone()[0] == 0
    conn.close()

    conn, stored, _calls, _keys = _ingest_one(monkeypatch, _Provider(relation_type="authored_by"), enabled=False)
    entry = stored.meta["relation_log"][0]
    assert entry["judge"]["status"] == "ok" and entry["judge"]["relation_class"] == "authored_by"
    assert entry["edge_added"] is False and entry["edge_reject"] == "tbox_domain_violation"
    assert conn.execute("SELECT COUNT(*) FROM relations WHERE origin='cross_linked'").fetchone()[0] == 0
    conn.close()
