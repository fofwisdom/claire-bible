"""The resolver interface of the alias correction (ALIAS_CORRECTION_DESIGN.md Sections 9.3 and 15): an excluded alias does not match and is not added, a collision alias is refused, the decision record lists both, and the document rollback works with the new payload keys."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import claire.extract.resolver as resolver_mod
from claire.extract.decision import Provenance, attach_resolution_meta, rollback_resolution
from claire.extract.resolver import resolve_or_create
from claire.ontology.base import Document, Entity
from claire.store import alias_correction as store
from claire.store import db as dbm
from claire.store.vectors import VectorStore

def _entity(conn: sqlite3.Connection, entity_id: str) -> Entity:
    ent = dbm.get_entity(conn, entity_id, kb_id=dbm.ANY_KB)
    assert ent is not None
    return ent


def _case_row(conn: sqlite3.Connection, case_id: int) -> dict:
    case = store.get_case(conn, case_id)
    assert case is not None
    return case


def _action_row(conn: sqlite3.Connection, action_id: int) -> dict:
    action = store.get_action(conn, action_id)
    assert action is not None
    return action



@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = dbm.connect(tmp_path / "claire.db")
    dbm.init_db(c)
    return c


def _put(conn: sqlite3.Connection, name: str, etype: str, aliases: list[str] | None = None) -> Entity:
    ent = Entity(type=etype, name=name, aliases=aliases or [], observations=[f"about {name}"], sources=["d0"])
    dbm.upsert_entity(conn, ent)
    return ent


def _resolve(conn: sqlite3.Connection, name: str, etype: str, aliases: list[str], document_id: str = "d1"):
    return resolve_or_create(conn, VectorStore(conn, "brute"), name=name, etype=etype, aliases=aliases, observations=[f"{name} in {document_id}"], document_id=document_id)


def test_an_excluded_alias_does_not_match_and_a_merge_does_not_add_it(conn: sqlite3.Connection) -> None:
    broadcom = _put(conn, "Broadcom", "Org", ["VMware"])
    store.add_exclusion(conn, kb_id=0, entity_id=broadcom.id, norm_alias="vmware", alias="VMware", action_id=None)
    conn.commit()

    # Gate 1a does not match Broadcom through the excluded alias.
    res = _resolve(conn, "VMware", "Org", [])
    assert res.created and res.entity.id != broadcom.id

    # A match by the name stays; the excluded alias is not added, and the record lists it.
    conn.execute("UPDATE entities SET aliases='[]' WHERE id=?", (broadcom.id,))
    conn.commit()
    res = _resolve(conn, "broadcom", "Org", ["AVGO", "vmware"], document_id="d2")
    assert not res.created and res.entity.id == broadcom.id
    got = _entity(conn, broadcom.id)
    assert "AVGO" in got.aliases and all(a.casefold() != "vmware" for a in got.aliases)
    payload = res.decision.rollback_payload
    assert payload["excluded_aliases"] == ["vmware"]
    assert "refused_aliases" not in payload
    assert set(payload["added_aliases"]) == {"AVGO", "broadcom"}


def test_a_merge_refuses_an_alias_that_is_the_name_of_another_entity(conn: sqlite3.Connection) -> None:
    vmware = _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org")
    res = _resolve(conn, "Broadcom", "Org", ["VMware Cloud Foundation", "VMware"])
    assert res.entity.id == broadcom.id and res.decision.stage == "exact_match"
    got = _entity(conn, broadcom.id)
    assert got.aliases == ["VMware Cloud Foundation"]
    payload = res.decision.rollback_payload
    assert payload["refused_aliases"] == [{"alias": "VMware", "other_id": vmware.id}]
    assert payload["added_aliases"] == ["VMware Cloud Foundation"]
    assert "excluded_aliases" not in payload
    # The existing keys stay.
    assert {"target_entity_id", "added_aliases", "added_observations", "added_source", "prev_type"} <= set(payload)


def test_an_excluded_alias_goes_to_excluded_and_never_to_refused(conn: sqlite3.Connection) -> None:
    _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org")
    store.add_exclusion(conn, kb_id=0, entity_id=broadcom.id, norm_alias="vmware", alias="VMware", action_id=None)
    conn.commit()
    res = _resolve(conn, "Broadcom", "Org", ["VMware"])
    payload = res.decision.rollback_payload
    assert payload["excluded_aliases"] == ["VMware"] and "refused_aliases" not in payload


def test_the_create_step_refuses_a_collision_alias_and_keeps_its_own_name(conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    vmware = _put(conn, "VMware", "Org")
    # Gate 1 always merges an alias that is a name of the knowledge base; only a create that comes past Gate 1 reaches this check.
    monkeypatch.setattr(resolver_mod.dbm, "find_entities_by_name_or_alias", lambda *a, **k: [])
    res = _resolve(conn, "VMware Cloud Foundation", "Tool", ["VCF", "VMware", "vmware cloud foundation"])
    assert res.created
    assert res.entity.aliases == ["VCF", "vmware cloud foundation"]
    assert _entity(conn, res.entity.id).aliases == ["VCF", "vmware cloud foundation"]
    assert res.decision.rollback_payload == {"refused_aliases": [{"alias": "VMware", "other_id": vmware.id}]}


def test_a_create_without_a_collision_keeps_no_payload(conn: sqlite3.Connection) -> None:
    res = _resolve(conn, "Kubernetes", "Tool", ["k8s"])
    assert res.created and res.entity.aliases == ["k8s"] and res.decision.rollback_payload is None


def test_gate_1b_does_not_match_through_a_collision_alias(conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    vmware = _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org", ["VMware"])
    real_find = dbm.find_entities_by_name_or_alias
    # The name holder comes first in the real query and merges first; leave it out, to see that Broadcom is not matched through the alias.
    monkeypatch.setattr(resolver_mod.dbm, "find_entities_by_name_or_alias", lambda c, norm, *, kb_id: [e for e in real_find(c, norm, kb_id=kb_id) if e.id != vmware.id])
    res = _resolve(conn, "VMW Corp", "Org", ["VMware"])
    assert res.entity.id != broadcom.id


def test_the_document_rollback_works_with_the_new_keys_and_provenance_leaves_out_refused_aliases(conn: sqlite3.Connection) -> None:
    vmware = _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org")
    doc = Document(title="Doc", raw_text="Broadcom bought VMware.")
    dbm.insert_document(conn, doc, kb_id=0)
    res = _resolve(conn, "Broadcom", "Org", ["VMware Cloud Foundation", "VMware"], document_id=doc.id)
    attach_resolution_meta(doc, [res.decision])
    dbm.update_document_meta(conn, doc.id, doc.meta, kb_id=0)
    extraction = {"entities": [{"name": "Broadcom", "type": "Org", "aliases": ["VMware Cloud Foundation", "VMware"], "observations": ["Broadcom in " + doc.id]}]}
    dbm.log_extraction(conn, document_id=doc.id, provider="mock", model="m", prompt_version="v", raw_response=json.dumps(extraction), kb_id=0)
    conn.commit()

    given = Provenance(conn, 0).given(doc.id)
    assert given is not None
    assert given[broadcom.id][1] == {"Broadcom", "VMware Cloud Foundation"}

    assert rollback_resolution(conn, res.decision, kb_id=0, document_id=doc.id)
    got = _entity(conn, broadcom.id)
    assert got.aliases == [] and got.sources == ["d0"]
    assert _entity(conn, vmware.id).aliases == []
