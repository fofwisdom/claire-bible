"""Worldview judgement of documents that are not judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14).

The tests use a fake provider: no network call. They cover the interfaces of the judgement: the provider method and its call to the library, the store (the new `extractions` row and the graph rows), the service job, and the HTTP routes.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

import claire.extract.gemini_provider as gp
from claire.collaboration import worldview as worldview_mod
from claire.core.config import Settings
from claire.extract.prompts import (
    WORLDVIEW_ENTITY_RULES,
    WORLDVIEW_EXAMPLES,
    WORLDVIEW_JUDGE_PROMPT_VERSION,
    WORLDVIEW_RELATION_RULE,
    extract_system_prompt,
)
from claire.extract.provider import (
    ExtractedEntity,
    ExtractedRelation,
    ExtractionResult,
    MockProvider,
    WorldviewJudgement,
    WorldviewJudgementEntity,
    WorldviewJudgementError,
    WorldviewJudgementRelation,
    WorldviewJudgementRequest,
    parse_worldview_judgement,
)
from claire.ingest import worldview_judgement as wj
from claire.ingest.pipeline import ingest
from claire.ingest.service import IngestService
from claire.ontology.base import Document
from claire.ontology.registry import ontology_prompt_block
from claire.store import db as dbm
from claire.store import knowledge_base as kb_module
from claire.store.knowledge_base import KnowledgeBaseManager
from claire.store.vectors import VectorStore
from tests.test_api_v1_endpoints import _World, _bearer, _cookie, v1_world  # noqa: F401 - v1_world is a fixture

# An extraction from before `extract-v15`: no unit has a worldview.
_OLD_CONTENT: dict[str, Any] = {
    "summary": "가상의 용이 실제 도시 런던에 산다.",
    "entities": [
        {"name": "런던", "type": "Place", "aliases": [], "observations": ["영국의 수도이다", "불꽃용이 사는 도시이다"]},
        {"name": "불꽃용", "type": "Person", "aliases": [], "observations": ["소설 연대기의 등장인물이다"]},
    ],
    "relations": [{"source": "불꽃용", "target": "런던", "type": "located_in"}],
}

# London is real, and one statement about it is fictional; the dragon is fictional; the relation is fictional.
_FULL_ANSWER: dict[str, Any] = {
    "entities": [
        {"index": 0, "worldview": "real", "fictional_observation_indexes": [1]},
        {"index": 1, "worldview": "fictional", "fictional_observation_indexes": []},
    ],
    "relations": [{"index": 0, "worldview": "fictional"}],
}


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        _env_file=None,
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CLAIRE_PROVIDER="mock",
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_FQDN="http://127.0.0.1:8765",
        kb_id=0,
    )


class _OldExtractor(MockProvider):
    """The extraction of a document before `extract-v15`: the stored extraction and the graph rows have no worldview."""

    def extract(self, doc: Document, ontology_block: str = "", **kwargs: Any) -> ExtractionResult:
        return ExtractionResult(
            summary=_OLD_CONTENT["summary"],
            entities=[ExtractedEntity(name=e["name"], type=e["type"], observations=list(e["observations"])) for e in _OLD_CONTENT["entities"]],
            relations=[ExtractedRelation(source=r["source"], target=r["target"], type=r["type"]) for r in _OLD_CONTENT["relations"]],
            raw_response=json.dumps(_OLD_CONTENT, ensure_ascii=False),
            model="old-model",
            prompt_version="extract-v14",
        )


class _JudgedExtractor(MockProvider):
    """An `extract-v15` extraction: each unit has a worldview."""

    def extract(self, doc: Document, ontology_block: str = "", **kwargs: Any) -> ExtractionResult:
        content = {
            "summary": _OLD_CONTENT["summary"],
            "entities": [
                {"name": "런던", "type": "Place", "worldview": "real", "observations": ["영국의 수도이다"], "fictional_observations": ["불꽃용이 사는 도시이다"]},
                {"name": "불꽃용", "type": "Person", "worldview": "fictional", "observations": ["소설 연대기의 등장인물이다"], "fictional_observations": []},
            ],
            "relations": [{"source": "불꽃용", "target": "런던", "type": "located_in", "worldview": "fictional"}],
        }
        return ExtractionResult(
            summary=content["summary"],
            entities=[ExtractedEntity.model_validate(e) for e in content["entities"]],
            relations=[ExtractedRelation.model_validate(r) for r in content["relations"]],
            raw_response=json.dumps(content, ensure_ascii=False),
            model="new-model",
            prompt_version="extract-v15",
        )


class _JudgeFake:
    """A provider double for `judge_worldview`. It records each request, and answers with the JSON of ``answer`` through the parser of the provider."""

    name = "fake-judge"
    model = "fake-judge-model"

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer
        self.requests: list[WorldviewJudgementRequest] = []

    def judge_worldview(self, request: WorldviewJudgementRequest, *, document_id: str | None = None) -> WorldviewJudgement:
        self.requests.append(request)
        result = parse_worldview_judgement(json.dumps(self.answer, ensure_ascii=False))
        result.model = self.model
        result.prompt_version = WORLDVIEW_JUDGE_PROMPT_VERSION
        return result


def _open(s: Settings):
    conn = dbm.connect(s.db_file)
    dbm.init_db(conn)
    return conn


def _ingest(conn, s: Settings, provider: Any, document_id: str) -> None:
    vstore = VectorStore(conn, "brute", kb_id=0)
    doc = Document(id=document_id, title=f"Dragon Chronicle {document_id}", raw_text="불꽃용은 런던에 산다.", source_type="text", content_hash=f"h_{document_id}")
    rep = ingest("x", conn=conn, provider=provider, vstore=vstore, prefetched=doc, kb_id=0, settings=s)
    assert rep.error is None


def _entities(conn) -> dict[str, tuple[str, str | None]]:
    return {r["name"]: (r["id"], r["worldview"]) for r in conn.execute("SELECT id, name, worldview FROM entities WHERE kb_id=0")}


def _observation_evidence(conn, document_id: str) -> dict[str, str | None]:
    rows = conn.execute(
        "SELECT p.literal_text, pe.worldview FROM propositions p JOIN proposition_evidence pe ON pe.proposition_id = p.id WHERE p.kb_id=0 AND p.predicate='observation' AND pe.document_id=?",
        (document_id,),
    )
    return {r["literal_text"]: r["worldview"] for r in rows}


def _observation_propositions(conn) -> dict[str, str | None]:
    return {r["literal_text"]: r["worldview"] for r in conn.execute("SELECT literal_text, worldview FROM propositions WHERE kb_id=0 AND predicate='observation'")}


def _relation_rows(conn, document_id: str) -> tuple[set[str | None], set[str | None], set[str | None]]:
    """The worldviews of the asserted `located_in` relation: (evidence rows of the document, propositions, relations rows)."""
    evidence = {r[0] for r in conn.execute("SELECT pe.worldview FROM propositions p JOIN proposition_evidence pe ON pe.proposition_id = p.id WHERE p.kb_id=0 AND p.predicate='located_in' AND p.origin='asserted' AND pe.document_id=?", (document_id,))}
    propositions = {r[0] for r in conn.execute("SELECT worldview FROM propositions WHERE kb_id=0 AND predicate='located_in' AND origin='asserted'")}
    relations = {r[0] for r in conn.execute("SELECT worldview FROM relations WHERE kb_id=0 AND type='located_in' AND origin='asserted'")}
    return evidence, propositions, relations


def _latest_extraction(conn, document_id: str):
    return conn.execute("SELECT id, provider, model, prompt_version, raw_response FROM extractions WHERE document_id=? AND kb_id=0 ORDER BY id DESC LIMIT 1", (document_id,)).fetchone()


def test_an_old_document_becomes_judged_with_one_provider_call(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = _open(s)
    _ingest(conn, s, _OldExtractor(), "doc_old_1")
    assert {name: wv for name, (_, wv) in _entities(conn).items()} == {"런던": None, "불꽃용": None}
    assert set(_observation_evidence(conn, "doc_old_1").values()) == {None}
    assert wj.list_unjudged_documents(conn, 0) == ["doc_old_1"]
    old = _latest_extraction(conn, "doc_old_1")

    fake = _JudgeFake(_FULL_ANSWER)
    result = wj.judge_document(conn, kb_id=0, document_id="doc_old_1", provider=fake)

    assert result.status == wj.STATUS_JUDGED, result
    assert (result.entities_judged, result.relations_judged, result.fictional_statements) == (2, 1, 1)
    assert result.not_judged == [] and result.unmapped == [] and result.conflicts == []
    # One provider call with the summary and each unit, with the index of the unit in the stored extraction.
    assert len(fake.requests) == 1
    request = fake.requests[0]
    assert request.summary == _OLD_CONTENT["summary"]
    assert [(e.index, e.name, e.observations) for e in request.entities] == [(0, "런던", ["영국의 수도이다", "불꽃용이 사는 도시이다"]), (1, "불꽃용", ["소설 연대기의 등장인물이다"])]
    assert [(r.index, r.source, r.type, r.target) for r in request.relations] == [(0, "불꽃용", "located_in", "런던")]

    # A new extractions row holds the judged content; the texts do not change, and the old row stays.
    new = _latest_extraction(conn, "doc_old_1")
    assert new["id"] == result.extraction_id and new["id"] != old["id"] and result.based_on_extraction_id == old["id"]
    assert (new["provider"], new["model"], new["prompt_version"]) == ("fake-judge", "fake-judge-model", WORLDVIEW_JUDGE_PROMPT_VERSION)
    judged = json.loads(new["raw_response"])
    assert judged["worldview_judgement"] == {"based_on_extraction_id": old["id"], "prompt_version": WORLDVIEW_JUDGE_PROMPT_VERSION}
    assert judged["summary"] == _OLD_CONTENT["summary"]
    assert judged["entities"][0] == {"name": "런던", "type": "Place", "aliases": [], "worldview": "real", "observations": ["영국의 수도이다"], "fictional_observations": ["불꽃용이 사는 도시이다"]}
    assert judged["entities"][1] == {"name": "불꽃용", "type": "Person", "aliases": [], "worldview": "fictional", "observations": ["소설 연대기의 등장인물이다"], "fictional_observations": []}
    assert judged["relations"] == [{"source": "불꽃용", "target": "런던", "type": "located_in", "worldview": "fictional"}]
    assert conn.execute("SELECT raw_response FROM extractions WHERE id=?", (old["id"],)).fetchone()[0] == old["raw_response"]

    # The graph rows of the document: entities, evidence rows, propositions, relations.
    entities = _entities(conn)
    assert {name: wv for name, (_, wv) in entities.items()} == {"런던": "real", "불꽃용": "fictional"}
    assert _observation_evidence(conn, "doc_old_1") == {"영국의 수도이다": "real", "불꽃용이 사는 도시이다": "fictional", "소설 연대기의 등장인물이다": "real"}
    assert _observation_propositions(conn) == {"영국의 수도이다": "real", "불꽃용이 사는 도시이다": "fictional", "소설 연대기의 등장인물이다": "real"}
    assert _relation_rows(conn, "doc_old_1") == ({"fictional"}, {"fictional"}, {"fictional"})

    # London is real and has an active fictional statement: it is mixed (rule U5).
    london_id = entities["런던"][0]
    assert result.mixed_entity_ids == [london_id]
    assert worldview_mod.mixed_entity_ids(conn, 0) == {london_id}

    # The document is judged now: a new run makes no provider call and changes nothing.
    assert wj.list_unjudged_documents(conn, 0) == []
    again = wj.judge_document(conn, kb_id=0, document_id="doc_old_1", provider=fake)
    assert again.status == wj.STATUS_ALREADY_JUDGED and again.extraction_id is None
    assert len(fake.requests) == 1
    conn.close()


def test_a_partial_answer_leaves_the_missing_units_not_judged(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = _open(s)
    _ingest(conn, s, _OldExtractor(), "doc_old_2")

    # The answer judges London, gives a worldview that is not valid for the dragon, and no relation.
    partial = _JudgeFake({"entities": [{"index": 0, "worldview": "real", "fictional_observation_indexes": [1]}, {"index": 1, "worldview": "unknown", "fictional_observation_indexes": []}], "relations": []})
    result = wj.judge_document(conn, kb_id=0, document_id="doc_old_2", provider=partial)

    assert result.status == wj.STATUS_PARTLY_JUDGED, result
    assert (result.entities_judged, result.relations_judged) == (1, 0)
    assert any(item.startswith("answer: entities[1]: worldview") for item in result.not_judged), result.not_judged
    assert "entities[1]: no answer" in result.not_judged and "relations[0]: no answer" in result.not_judged
    judged = json.loads(_latest_extraction(conn, "doc_old_2")["raw_response"])
    assert judged["entities"][0]["worldview"] == "real"
    assert "worldview" not in judged["entities"][1] and "worldview" not in judged["relations"][0]
    assert {name: wv for name, (_, wv) in _entities(conn).items()} == {"런던": "real", "불꽃용": None}
    assert _observation_evidence(conn, "doc_old_2") == {"영국의 수도이다": "real", "불꽃용이 사는 도시이다": "fictional", "소설 연대기의 등장인물이다": None}
    assert _relation_rows(conn, "doc_old_2") == ({None}, {None}, {None})
    assert wj.list_unjudged_documents(conn, 0) == ["doc_old_2"]

    # The next run sends only the units that stay not judged, with their indexes.
    rest = _JudgeFake({"entities": [{"index": 1, "worldview": "fictional", "fictional_observation_indexes": []}], "relations": [{"index": 0, "worldview": "fictional"}]})
    second = wj.judge_document(conn, kb_id=0, document_id="doc_old_2", provider=rest)
    assert second.status == wj.STATUS_JUDGED, second
    assert [e.index for e in rest.requests[0].entities] == [1] and [r.index for r in rest.requests[0].relations] == [0]
    assert {name: wv for name, (_, wv) in _entities(conn).items()} == {"런던": "real", "불꽃용": "fictional"}
    assert _relation_rows(conn, "doc_old_2") == ({"fictional"}, {"fictional"}, {"fictional"})
    assert wj.list_unjudged_documents(conn, 0) == []
    conn.close()


def test_an_answer_that_is_not_json_stores_nothing(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = _open(s)
    _ingest(conn, s, _OldExtractor(), "doc_old_3")
    before = _latest_extraction(conn, "doc_old_3")["id"]

    class _BrokenJudge(_JudgeFake):
        def judge_worldview(self, request: WorldviewJudgementRequest, *, document_id: str | None = None) -> WorldviewJudgement:
            self.requests.append(request)
            return parse_worldview_judgement("not json")

    result = wj.judge_document(conn, kb_id=0, document_id="doc_old_3", provider=_BrokenJudge({}))
    assert result.status == wj.STATUS_FAILED and result.error and "not JSON" in result.error
    assert _latest_extraction(conn, "doc_old_3")["id"] == before
    assert {name: wv for name, (_, wv) in _entities(conn).items()} == {"런던": None, "불꽃용": None}
    conn.close()


def test_a_shared_knowledge_base_is_refused(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = _open(s)
    shared = KnowledgeBaseManager(s).define_kb("Shared Lore", account_id=1, is_personal=False, knowledge_type="real")
    fake = _JudgeFake(_FULL_ANSWER)
    for call in (
        lambda: wj.judge_document(conn, kb_id=shared.id, document_id="doc_any", provider=fake),
        lambda: wj.list_unjudged_documents(conn, shared.id),
        lambda: wj.judge_documents(conn, kb_id=shared.id, document_ids=["doc_any"], provider=fake),
    ):
        with pytest.raises(wj.WorldviewJudgementRefused) as refused:
            call()
        assert refused.value.code == "worldview_judgement_personal_only"
    assert fake.requests == []
    conn.close()


def test_a_judged_document_gets_no_provider_call(tmp_path: Path) -> None:
    s = _make_settings(tmp_path)
    conn = _open(s)
    _ingest(conn, s, _JudgedExtractor(), "doc_new_1")
    count = conn.execute("SELECT COUNT(*) FROM extractions WHERE document_id='doc_new_1'").fetchone()[0]
    assert wj.list_unjudged_documents(conn, 0) == []

    fake = _JudgeFake(_FULL_ANSWER)
    result = wj.judge_document(conn, kb_id=0, document_id="doc_new_1", provider=fake)
    assert result.status == wj.STATUS_ALREADY_JUDGED, result
    assert fake.requests == []

    # Graph rows without a worldview get the judgement of the judged extraction, also with no provider call.
    conn.execute("UPDATE entities SET worldview=NULL WHERE kb_id=0")
    conn.execute("UPDATE proposition_evidence SET worldview=NULL WHERE document_id='doc_new_1'")
    conn.commit()
    assert wj.list_unjudged_documents(conn, 0) == ["doc_new_1"]
    updated = wj.judge_document(conn, kb_id=0, document_id="doc_new_1", provider=fake)
    assert updated.status == wj.STATUS_GRAPH_UPDATED, updated
    assert fake.requests == []
    assert conn.execute("SELECT COUNT(*) FROM extractions WHERE document_id='doc_new_1'").fetchone()[0] == count
    assert {name: wv for name, (_, wv) in _entities(conn).items()} == {"런던": "real", "불꽃용": "fictional"}
    assert _observation_evidence(conn, "doc_new_1") == {"영국의 수도이다": "real", "불꽃용이 사는 도시이다": "fictional", "소설 연대기의 등장인물이다": "real"}
    assert _relation_rows(conn, "doc_new_1") == ({"fictional"}, {"fictional"}, {"fictional"})
    conn.close()


def test_the_service_job_judges_each_document_with_progress_and_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from claire.ingest import active

    s = _make_settings(tmp_path)
    monkeypatch.setattr(kb_module, "_default_manager", KnowledgeBaseManager(s))
    conn = _open(s)
    _ingest(conn, s, _OldExtractor(), "doc_job_1")
    _ingest(conn, s, _JudgedExtractor(), "doc_job_2")
    _ingest(conn, s, _OldExtractor(), "doc_job_3")
    conn.close()

    fake = _JudgeFake(_FULL_ANSWER)
    svc = IngestService(s, provider=fake, kb_id=0)
    progress: list[tuple[int, int, str]] = []
    result = svc.judge_worldviews(all_unjudged=True, on_progress=lambda position, total, document_id: progress.append((position, total, document_id)))
    assert progress == [(1, 2, "doc_job_1"), (2, 2, "doc_job_3")]
    assert [(d["document_id"], d["status"]) for d in result["documents"]] == [("doc_job_1", "judged"), ("doc_job_3", "judged")]
    assert result["counts"]["judged"] == 2 and result["cancelled"] is False and result["stopped_reason"] is None
    assert len(fake.requests) == 2
    jobs = [j for j in active.get_active_jobs(s.data_dir) if j.get("kind") == "worldview_judgement"]
    assert [(j["stage"], j["msg"]) for j in jobs] == [("done", "2/2")]

    # Nothing is left: the run makes no job and no provider call.
    assert svc.judge_worldviews(all_unjudged=True)["documents"] == []
    with pytest.raises(ValueError):
        svc.judge_worldviews()
    with pytest.raises(LookupError):
        svc.judge_worldviews(document_ids=["doc_missing"])

    # A cancel request stops the run before the next document; the judged documents stay judged.
    conn = _open(s)
    _ingest(conn, s, _OldExtractor(), "doc_job_4")
    _ingest(conn, s, _OldExtractor(), "doc_job_5")
    conn.close()

    def _cancel_after_first(position: int, total: int, document_id: str) -> None:
        if position == 1:
            job = next(j for j in active.get_active_jobs(s.data_dir) if j.get("kind") == "worldview_judgement" and j.get("active"))
            assert active.request_job_cancel(s.data_dir, job["job_id"]) is not None

    cancelled = svc.judge_worldviews(all_unjudged=True, on_progress=_cancel_after_first)
    assert cancelled["cancelled"] is True
    assert [(d["document_id"], d["status"]) for d in cancelled["documents"]] == [("doc_job_4", "judged")]
    conn = _open(s)
    assert wj.list_unjudged_documents(conn, 0) == ["doc_job_5"]
    conn.close()


def test_gemini_judge_worldview_sends_the_shared_rules_in_strict_json_mode() -> None:
    p = gp.GeminiProvider.__new__(gp.GeminiProvider)
    p.model = "gemini-3.1-flash-lite"
    p.embed_model = "gemini-embedding-001"
    p.min_interval = 0.0
    p.max_retries = 1
    p.client = MagicMock()
    answer = {"entities": [{"index": 0, "worldview": "real", "fictional_observation_indexes": [1]}, {"index": 0, "worldview": "fictional", "fictional_observation_indexes": []}, {"index": 2, "worldview": "maybe", "fictional_observation_indexes": []}]}
    p.client.interactions.create.return_value = SimpleNamespace(output_text="```json\n" + json.dumps(answer) + "\n```")
    request = WorldviewJudgementRequest(
        summary="가상의 용이 실제 도시 런던에 산다.",
        entities=[WorldviewJudgementEntity(index=0, name="런던", type="Place", observations=["영국의 수도이다", "불꽃용이 사는 도시이다"])],
        relations=[WorldviewJudgementRelation(index=3, source="불꽃용", target="런던", type="located_in")],
    )

    result = p.judge_worldview(request, document_id="doc_1")

    kwargs = p.client.interactions.create.call_args.kwargs
    assert kwargs["store"] is False and kwargs["generation_config"] == {"temperature": 0.0}
    assert kwargs["response_format"]["mime_type"] == "application/json"
    schema = kwargs["response_format"]["schema"]
    assert set(schema["required"]) == {"entities", "relations"}
    sent = kwargs["input"]
    # The judgement prompt and the extraction prompt have the same worldview rules (rules U3 and U4).
    system_prompt = extract_system_prompt(ontology_prompt_block())
    for rule_text in (WORLDVIEW_ENTITY_RULES, WORLDVIEW_RELATION_RULE, WORLDVIEW_EXAMPLES):
        assert rule_text in sent and rule_text in system_prompt
    assert "불꽃용이 사는 도시이다" in sent and '"index": 3' in sent
    # Each answer item is read alone: the parser keeps the valid items and reports the others; a missing list is reported, never given a default.
    assert [(e.index, e.worldview) for e in result.entities] == [(0, "real"), (0, "fictional")]
    assert result.relations == []
    assert result.rejected_items == ["entities[2]: worldview: Input should be 'real' or 'fictional'", "relations: missing"]
    assert (result.model, result.prompt_version) == ("gemini-3.1-flash-lite", WORLDVIEW_JUDGE_PROMPT_VERSION)

    p.client.interactions.create.return_value = SimpleNamespace(output_text="[]")
    with pytest.raises(WorldviewJudgementError):
        p.judge_worldview(request)


def test_the_routes_call_the_service_for_one_document_and_for_all(v1_world: _World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811 - fixture
    calls: list[dict[str, Any]] = []

    def _judge_worldviews(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        if kwargs.get("document_ids") == ["doc_missing"]:
            raise LookupError("doc_missing")
        item = wj.DocumentJudgementResult(document_id=(kwargs.get("document_ids") or ["doc_000000000001"])[0], status=wj.STATUS_JUDGED, entities_judged=1)
        return wj.JudgementRun(kb_id=0, documents=[item]).to_dict()

    monkeypatch.setattr(v1_world.fake_svc, "judge_worldviews", _judge_worldviews, raising=False)

    # The judgement asks the server provider: an agent client is refused, and a read-only token has no access. (These requests come first: the client keeps the session cookie of a later response, and a request with two credentials gets 404.)
    agent = v1_world.client.post("/api/v1/kbs/personal/worldview-judgement", headers=_bearer(v1_world.alice_oauth_write))
    assert agent.status_code == 403, agent.text
    assert agent.json()["error"]["code"] == "agent_client_provider_refused"
    readonly = v1_world.client.post("/api/v1/kbs/personal/worldview-judgement", headers=_bearer(v1_world.alice_oauth_readonly))
    assert readonly.status_code == 403
    assert calls == []

    owner = {**_cookie(v1_world.alice_session), "Origin": "http://127.0.0.1:8765"}
    one = v1_world.client.post(f"/api/v1/kbs/personal/documents/{v1_world.doc_personal_id}/worldview-judgement", headers=owner)
    assert one.status_code == 200, one.text
    body = one.json()
    assert body["kb_number"] == v1_world.alice_personal_number
    assert [(d["document_id"], d["status"]) for d in body["documents"]] == [(v1_world.doc_personal_id, "judged")]
    assert body["counts"]["judged"] == 1 and body["cancelled"] is False and body["stopped_reason"] is None

    every = v1_world.client.post("/api/v1/kbs/personal/worldview-judgement", headers=owner)
    assert every.status_code == 200, every.text
    assert calls == [{"document_ids": [v1_world.doc_personal_id]}, {"all_unjudged": True}]

    missing = v1_world.client.post("/api/v1/kbs/personal/documents/doc_missing/worldview-judgement", headers=owner)
    assert missing.status_code == 404
    assert len(calls) == 3
