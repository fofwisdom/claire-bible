from __future__ import annotations

import hashlib
import json
from typing import Any

import httpx
from google.genai.decisions import CreateDecisionResponse, NoulAnswer

from claire.extract import decisions_prelabel as dp
from claire.extract.same_entity_rule import SAME_ENTITY_FALSE, SAME_ENTITY_RULE_VERSION, SAME_ENTITY_TRUE


def _item(item_id: int, cand: str, *, seq: int = 0, doc: str = "doc_1") -> dict[str, Any]:
    return {
        "id": item_id, "document_id": doc, "seq": seq, "decided_at": 1.0,
        "new_entity": json.dumps({"name": "Antrea CNI", "type": "Tool", "aliases": [], "observations": ["a CNI plugin"]}),
        "candidate": json.dumps({"name": cand, "type": "Framework", "aliases": [], "observations": []}),
    }


def test_one_request_for_each_decision_with_the_one_rule() -> None:
    calls: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> Any:
        calls.append(kwargs)
        answers = {key: NoulAnswer(type="noul", noul=0.93 if i == 0 else 0.04, confidence=0.93 if i == 0 else 0.96) for i, key in enumerate(kwargs["questions"])}
        return CreateDecisionResponse(answers=answers)

    items = [_item(1, "Antrea"), _item(2, "Calico"), _item(3, "Cilium", seq=4)]
    results = dp.prelabel(items, api_key="AIzaTestKey", create=create)
    assert len(calls) == 2
    first = calls[0]
    assert first["model"] == "gemini-decision-1"
    state = json.loads(first["input"])
    assert state["new_entity"]["name"] == "Antrea CNI" and [c["name"] for c in state["candidates"].values()] == ["Antrea", "Calico"]
    question = first["questions"]["c1"]
    assert question["type"] == "noul"
    assert question["criteria"] == {"true_description": SAME_ENTITY_TRUE, "false_description": SAME_ENTITY_FALSE}
    assert results[1] == {"engine": "gemini-decisions", "model": "gemini-decision-1", "status": "ok", "noul": 0.93, "confidence": 0.93}
    assert results[2]["noul"] == 0.04 and results[3]["status"] == "ok"


def test_failures_give_a_status_and_never_raise() -> None:
    items = [_item(1, "Antrea"), _item(2, "Calico", seq=1)]
    assert {r["status"] for r in dp.prelabel(items, api_key="  ").values()} == {"no_key"}

    def broken(**_kwargs: Any) -> Any:
        raise httpx.ReadTimeout("slow")

    assert {r["status"] for r in dp.prelabel(items, api_key="k", create=broken).values()} == {"error:ReadTimeout"}

    def partial(**kwargs: Any) -> Any:
        return CreateDecisionResponse(answers={})

    assert dp.prelabel(items[:1], api_key="k", create=partial)[1]["status"] == "error:no_answer"
    assert dp.prelabel([], api_key="k") == {}


def test_sdk_client_has_the_decisions_resource() -> None:
    create = dp._client_create("AIzaTestKeyWithoutNetwork")
    assert callable(create)


def test_the_create_function_keeps_its_client_open_after_a_garbage_collection() -> None:
    """``genai.Client.__del__`` closes the HTTP client. The pre-label, the alias correction, and the Decisions shadow keep only the ``create`` function, thus it must hold the client. Before the fix each production call failed with RuntimeError "client has been closed" (2026-12-07 to 2026-12-11). A closed port gives a connection error without a request to Google."""
    import gc

    from claire.extract import decisions_shadow as ds

    for create in (dp._client_create("AIzaTestKeyWithoutNetwork", base_url="http://127.0.0.1:9"), ds.decisions_prelabel._client_create("AIzaTestKeyWithoutNetwork", timeout_ms=2000, base_url="http://127.0.0.1:9")):
        gc.collect()
        question = {"type": "noul", "instructions": "x?", "criteria": {"true_description": "a", "false_description": "b"}}
        try:
            create(model=dp.PRELABEL_MODEL, input="{}", questions={"c1": question})
        except RuntimeError as exc:
            raise AssertionError(f"the SDK client was closed: {exc}") from exc
        except Exception as exc:  # noqa: BLE001 - any failure of the connection is the expected result
            assert "closed" not in str(exc).lower(), exc


def test_rule_text_change_needs_a_new_version() -> None:
    pinned = {"2026-11-20": "791d882837aa4b46788a4277d83f7dbc97883d3428f1b8a980ff9b14f2e20f65"}
    assert pinned[SAME_ENTITY_RULE_VERSION] == hashlib.sha256(f"{SAME_ENTITY_TRUE}\n{SAME_ENTITY_FALSE}".encode()).hexdigest()
