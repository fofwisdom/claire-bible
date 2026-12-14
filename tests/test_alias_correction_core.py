"""Detect, the actions, the rollback, and the verify step of the alias correction (ALIAS_CORRECTION_DESIGN.md Sections 6, 7, 9, 15), the interface between the CLI and these modules, and one end-to-end flow through the ingest pipeline."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from claire import cli
from claire.extract import alias_correction as ac
from claire.extract.decision import attach_resolution_meta
from claire.extract.provider import ExtractedEntity, ExtractionResult, MockProvider
from claire.extract.resolver import resolve_or_create
from claire.ingest.pipeline import ingest
from claire.ontology.base import Document, Entity
from claire.store import alias_correction as store
from claire.store import db as dbm
from claire.store.vectors import VectorStore

ACTOR = "account:1"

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


def _put(conn: sqlite3.Connection, name: str, etype: str, aliases: list[str] | None = None, sources: list[str] | None = None) -> Entity:
    ent = Entity(type=etype, name=name, aliases=aliases or [], observations=[f"about {name}"], sources=sources or ["d0"])
    dbm.upsert_entity(conn, ent)
    return ent


def _ingest_doc(conn: sqlite3.Connection, entities: list[dict]) -> tuple[Document, list]:
    """Store a document with its extraction and its resolution log, as the pipeline does."""
    doc = Document(title="Doc", raw_text="text " + " ".join(e["name"] for e in entities))
    dbm.insert_document(conn, doc, kb_id=0)
    vstore = VectorStore(conn, "brute")
    decisions = []
    for e in entities:
        res = resolve_or_create(conn, vstore, name=e["name"], etype=e["type"], aliases=e.get("aliases", []), observations=e.get("observations", []), document_id=doc.id)
        assert res.decision is not None
        decisions.append(res.decision)
    attach_resolution_meta(doc, decisions)
    dbm.update_document_meta(conn, doc.id, doc.meta, kb_id=0)
    dbm.log_extraction(conn, document_id=doc.id, provider="mock", model="m", prompt_version="v", raw_response=json.dumps({"entities": entities}), kb_id=0)
    conn.commit()
    return doc, decisions


def test_detect_finds_the_three_classes_and_skips_an_open_case(conn: sqlite3.Connection) -> None:
    vmware = _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org", ["VMware", "VCF", "Broadcom Inc."])
    vcf = _put(conn, "VMware Cloud Foundation", "Tool", ["VCF", "VCF 9.0", "broadcom"])
    result = ac.detect(conn, 0)
    found = {(s.entity_id, s.norm_alias): s for s in result.suspects}
    assert found[(broadcom.id, "vmware")].case_class == "name_collision" and found[(broadcom.id, "vmware")].other_ids == (vmware.id,)
    assert found[(broadcom.id, "vcf")].case_class == "shared_alias" and found[(broadcom.id, "vcf")].other_ids == (vcf.id,)
    assert found[(vcf.id, "vcf")].other_ids == (broadcom.id,)
    assert found[(vcf.id, "vcf 9.0")].case_class == "version_alias"
    assert found[(vcf.id, "broadcom")].case_class == "name_collision"
    assert (broadcom.id, "broadcom inc.") not in found
    assert result.counts() == {"name_collision": 2, "shared_alias": 2, "version_alias": 1}
    assert len(result.created) == 5
    again = ac.detect(conn, 0)
    assert again.created == [] and again.skipped == 5
    cases = store.list_cases(conn, kb_ids=[0])
    assert all(c["alias_present"] and c["status"] == "open" for c in cases)


def test_detect_on_a_set_finds_the_holder_of_its_name(conn: sqlite3.Connection) -> None:
    broadcom = _put(conn, "Broadcom", "Org", ["VMware Cloud Foundation"])
    vcf = _put(conn, "VMware Cloud Foundation", "Tool")
    result = ac.detect(conn, 0, [vcf.id], make_cases=False)
    assert [(s.entity_id, s.case_class, s.other_ids) for s in result.suspects] == [(broadcom.id, "name_collision", (vcf.id,))]
    assert result.created == [] and store.list_cases(conn) == []


def test_detect_after_ingest_makes_a_case_for_a_refused_alias(conn: sqlite3.Connection) -> None:
    vmware = _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org")
    _doc, decisions = _ingest_doc(conn, [{"name": "Broadcom", "type": "Org", "aliases": ["VMware"], "observations": ["bought VMware"]}])
    result = ac.detect_after_ingest(conn, 0, decisions)
    assert len(result.created) == 1
    case = _case_row(conn, result.created[0])
    assert case["entity_id"] == broadcom.id and case["alias"] == "VMware" and not case["alias_present"]
    assert case["case_class"] == "name_collision" and case["other_ids"] == [vmware.id]
    # A second document with the same refused alias makes no second case.
    _doc2, decisions2 = _ingest_doc(conn, [{"name": "Broadcom", "type": "Org", "aliases": ["VMware"]}])
    assert ac.detect_after_ingest(conn, 0, decisions2).created == []


def test_remove_and_its_rollback_give_the_aliases_of_before(conn: sqlite3.Connection) -> None:
    _put(conn, "VMware", "Org")
    doc, _ = _ingest_doc(conn, [{"name": "Broadcom", "type": "Org", "aliases": ["AVGO"]}])
    broadcom = dbm.find_entities_by_norm(conn, "broadcom", kb_id=0)[0]
    # The polluted alias came with the creation, before the admission check (as the 42 old cases of Section 1.1).
    broadcom.aliases = ["AVGO", "VMware", "vmware"]
    dbm.upsert_entity(conn, broadcom)
    extraction = {"entities": [{"name": "Broadcom", "type": "Org", "aliases": ["AVGO", "VMware"]}]}
    conn.execute("UPDATE extractions SET raw_response=? WHERE document_id=?", (json.dumps(extraction), doc.id))
    conn.commit()
    case_id = ac.detect(conn, 0, [broadcom.id]).created[0]

    res = ac.apply_case(conn, case_id, action="remove", actor=ACTOR, account_id=1)
    assert res.status == "applied" and res.action == "remove_alias" and res.embedding_synced is None
    assert _entity(conn, broadcom.id).aliases == ["AVGO"]
    assert store.excluded_norms(conn, 0, broadcom.id) == {"vmware"}
    assert _case_row(conn, case_id)["status"] == "applied"
    assert store.verdicts_of_case(conn, case_id)[0]["verdict"] == "apply"
    # The exclusion holds at the next ingest: no match through the alias, and no add.
    _doc2, decisions2 = _ingest_doc(conn, [{"name": "Broadcom", "type": "Org", "aliases": ["VMware"]}])
    assert _entity(conn, broadcom.id).aliases == ["AVGO"]
    assert decisions2[0].rollback_payload["excluded_aliases"] == ["VMware"]

    rb = ac.rollback_action(conn, res.action_id, by=ACTOR)
    assert rb.restored and rb.reason == "restored"
    assert sorted(_entity(conn, broadcom.id).aliases) == sorted(["AVGO", "VMware", "vmware"])
    assert store.excluded_norms(conn, 0, broadcom.id) == set()
    assert _case_row(conn, case_id)["status"] == "rolled_back"
    with pytest.raises(ac.AliasCorrectionError):
        ac.rollback_action(conn, res.action_id, by=ACTOR)
    # A rolled back case is decided: Detect does not ask again.
    assert ac.detect(conn, 0, [broadcom.id]).created == []


def test_the_rollback_does_not_add_an_alias_that_no_remaining_source_gave(conn: sqlite3.Connection) -> None:
    _put(conn, "VMware", "Org")
    _doc, _ = _ingest_doc(conn, [{"name": "Broadcom", "type": "Org", "aliases": ["AVGO"]}])
    broadcom = dbm.find_entities_by_norm(conn, "broadcom", kb_id=0)[0]
    broadcom.aliases = ["AVGO", "VMware"]
    dbm.upsert_entity(conn, broadcom)
    conn.commit()
    case_id = ac.detect(conn, 0, [broadcom.id]).created[0]
    res = ac.apply_case(conn, case_id, action="remove", actor=ACTOR, account_id=1)
    rb = ac.rollback_action(conn, res.action_id, by=ACTOR)
    assert not rb.restored and rb.reason == "no_source"
    assert _entity(conn, broadcom.id).aliases == ["AVGO"]
    assert store.excluded_norms(conn, 0, broadcom.id) == set()


def test_the_rollback_adds_the_alias_back_when_a_source_does_not_name_the_entity(conn: sqlite3.Connection) -> None:
    # A source whose resolution log does not name the entity (an agent client named it by its ID): what it gave is not known, thus the alias comes back.
    _put(conn, "VMware", "Org")
    _doc, _ = _ingest_doc(conn, [{"name": "Broadcom", "type": "Org", "aliases": ["AVGO"]}])
    other_doc, _ = _ingest_doc(conn, [{"name": "Pure Storage", "type": "Org"}])
    broadcom = dbm.find_entities_by_norm(conn, "broadcom", kb_id=0)[0]
    broadcom.aliases = ["AVGO", "VMware"]
    broadcom.sources = [*broadcom.sources, other_doc.id]
    dbm.upsert_entity(conn, broadcom)
    conn.commit()
    case_id = ac.detect(conn, 0, [broadcom.id]).created[0]
    res = ac.apply_case(conn, case_id, action="remove", actor=ACTOR, account_id=1)
    rb = ac.rollback_action(conn, res.action_id, by=ACTOR)
    assert rb.restored and rb.reason == "restored"
    assert sorted(_entity(conn, broadcom.id).aliases) == ["AVGO", "VMware"]


def test_move_adds_the_alias_to_the_target_and_the_rollback_takes_it_back(conn: sqlite3.Connection) -> None:
    broadcom = _put(conn, "Broadcom", "Org", ["VCF"])
    vcf = _put(conn, "VMware Cloud Foundation", "Tool")
    case_id = store.create_case(conn, kb_id=0, entity_id=broadcom.id, alias="VCF", norm_alias="vcf", alias_present=True, case_class="version_alias", other_ids=[], detector_version="t")
    assert case_id is not None
    conn.commit()
    with pytest.raises(ac.AliasCorrectionError):
        ac.apply_case(conn, case_id, action="move", actor=ACTOR, account_id=1)
    res = ac.apply_case(conn, case_id, action="move", target_entity_id=vcf.id, actor=ACTOR, account_id=1)
    assert res.status == "applied" and res.action == "move_alias"
    assert _entity(conn, broadcom.id).aliases == [] and _entity(conn, vcf.id).aliases == ["VCF"]
    rb = ac.rollback_action(conn, res.action_id, by=ACTOR)
    assert rb.reason == "restored"  # the source d0 of Broadcom has no known provenance
    assert _entity(conn, broadcom.id).aliases == ["VCF"] and _entity(conn, vcf.id).aliases == []


def test_verify_rolls_back_a_move_that_makes_a_new_case(conn: sqlite3.Connection) -> None:
    broadcom = _put(conn, "Broadcom", "Org", ["VCF"])
    vcf = _put(conn, "VMware Cloud Foundation", "Tool")
    _put(conn, "VMware Cloud Director", "Tool", ["vcf"])
    case_id = store.create_case(conn, kb_id=0, entity_id=broadcom.id, alias="VCF", norm_alias="vcf", alias_present=True, case_class="shared_alias", other_ids=[], detector_version="t")
    assert case_id is not None
    conn.commit()
    res = ac.apply_case(conn, case_id, action="move", target_entity_id=vcf.id, actor=ACTOR, account_id=1)
    assert res.status == "verify_failed" and res.verify_problems
    assert _entity(conn, broadcom.id).aliases == ["VCF"] and _entity(conn, vcf.id).aliases == []
    assert _case_row(conn, case_id)["status"] == "verify_failed"
    assert _action_row(conn, res.action_id)["rolled_back_by"] == "verify"
    assert store.excluded_norms(conn, 0, broadcom.id) == set()


def test_verify_restores_a_hand_added_alias_exactly(conn: sqlite3.Connection) -> None:
    _doc, _ = _ingest_doc(conn, [{"name": "Broadcom", "type": "Org", "aliases": ["AVGO"]}])
    broadcom = dbm.find_entities_by_norm(conn, "broadcom", kb_id=0)[0]
    # A person added "VCF" by hand: no source gave it, thus the provenance rule of a rollback by a person would not add it again.
    broadcom.aliases = ["AVGO", "VCF"]
    dbm.upsert_entity(conn, broadcom)
    vcf = _put(conn, "VMware Cloud Foundation", "Tool")
    _put(conn, "VMware Cloud Director", "Tool", ["vcf"])
    case_id = store.create_case(conn, kb_id=0, entity_id=broadcom.id, alias="VCF", norm_alias="vcf", alias_present=True, case_class="shared_alias", other_ids=[], detector_version="t")
    assert case_id is not None
    conn.commit()
    res = ac.apply_case(conn, case_id, action="move", target_entity_id=vcf.id, actor=ACTOR, account_id=1)
    assert res.status == "verify_failed"
    assert _entity(conn, broadcom.id).aliases == ["AVGO", "VCF"] and _entity(conn, vcf.id).aliases == []
    assert store.excluded_norms(conn, 0, broadcom.id) == set()
    assert _action_row(conn, res.action_id)["rolled_back_by"] == "verify"


def test_verify_accepts_a_move_when_the_target_already_shares_the_alias(conn: sqlite3.Connection) -> None:
    broadcom = _put(conn, "Broadcom", "Org", ["VCF"])
    vcf = _put(conn, "VMware Cloud Foundation", "Tool", ["VCF"])
    _put(conn, "VMware Cloud Director", "Tool", ["VCF"])
    case_id = ac.detect(conn, 0, [broadcom.id]).created[0]
    assert _case_row(conn, case_id)["entity_id"] == broadcom.id
    res = ac.apply_case(conn, case_id, action="move", target_entity_id=vcf.id, actor=ACTOR, account_id=1)
    # The shared alias of the target with the third entity was there before the move: Verify does not count it.
    assert res.status == "applied" and res.verify_problems == []
    assert _entity(conn, broadcom.id).aliases == [] and _entity(conn, vcf.id).aliases == ["VCF"]


def test_verify_accepts_a_move_when_the_old_shared_alias_of_the_target_becomes_a_version_alias(conn: sqlite3.Connection) -> None:
    broadcom = _put(conn, "Broadcom", "Org", ["VCF 9.0"])
    vcf = _put(conn, "VMware Cloud Foundation", "Tool", ["VCF 9.0"])
    case_id = ac.detect(conn, 0, [broadcom.id]).created[0]
    case = _case_row(conn, case_id)
    assert (case["entity_id"], case["case_class"], case["other_ids"]) == (broadcom.id, "shared_alias", [vcf.id])
    lookup = ac._DbLookup(conn, 0)
    before = ac._alias_suspect(_entity(conn, vcf.id), "vcf 9.0", lookup)
    assert before is not None and before.case_class == "shared_alias"
    res = ac.apply_case(conn, case_id, action="move", target_entity_id=vcf.id, actor=ACTOR, account_id=1)
    # The move removes the other holder: the old suspect of the target shows as a version alias (9.0 is not in its name), with no new other entity.
    after = ac._alias_suspect(_entity(conn, vcf.id), "vcf 9.0", lookup)
    assert after is not None and after.case_class == "version_alias" and after.other_ids == ()
    assert res.status == "applied" and res.verify_problems == []
    assert _entity(conn, broadcom.id).aliases == [] and _entity(conn, vcf.id).aliases == ["VCF 9.0"]


def test_the_rollback_of_a_move_keeps_an_alias_that_a_later_source_gave_to_the_target(conn: sqlite3.Connection) -> None:
    broadcom = _put(conn, "Broadcom", "Org", ["VCF"])
    vcf = _put(conn, "VMware Cloud Foundation", "Tool")
    case_id = store.create_case(conn, kb_id=0, entity_id=broadcom.id, alias="VCF", norm_alias="vcf", alias_present=True, case_class="version_alias", other_ids=[], detector_version="t")
    assert case_id is not None
    conn.commit()
    res = ac.apply_case(conn, case_id, action="move", target_entity_id=vcf.id, actor=ACTOR, account_id=1)
    assert res.status == "applied"
    # A later document gives the target the same alias.
    _ingest_doc(conn, [{"name": "VMware Cloud Foundation", "type": "Tool", "aliases": ["VCF"], "observations": ["a private cloud platform"]}])
    assert _entity(conn, vcf.id).aliases == ["VCF"] and len(_entity(conn, vcf.id).sources) == 2
    rb = ac.rollback_action(conn, res.action_id, by=ACTOR)
    assert rb.restored and rb.reason == "restored" and rb.kept_added == [vcf.id]
    assert _entity(conn, broadcom.id).aliases == ["VCF"] and _entity(conn, vcf.id).aliases == ["VCF"]


def test_an_action_holds_the_write_lock_from_the_read_to_the_write(conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org", ["VMware"])
    case_id = ac.detect(conn, 0, [broadcom.id]).created[0]
    other = dbm.connect(tmp_path / "claire.db")
    other.execute("PRAGMA busy_timeout=50")
    blocked: list[str] = []
    real_insert_action = store.insert_action

    def insert_action(c: sqlite3.Connection, **kw):
        # Another writer tries to change X after the action read X and before the action writes X.
        try:
            other.execute("UPDATE entities SET observations=? WHERE id=?", (json.dumps(["changed by another writer"]), broadcom.id))
            other.commit()
        except sqlite3.OperationalError as exc:
            blocked.append(str(exc))
            other.rollback()
        return real_insert_action(c, **kw)

    monkeypatch.setattr(ac.store, "insert_action", insert_action)
    try:
        res = ac.apply_case(conn, case_id, action="remove", actor=ACTOR, account_id=1)
        assert res.status == "applied"
        assert blocked and "locked" in blocked[0]
        # After the commit, the other writer reads the new row and its change stays together with the action.
        ent = dbm.get_entity(other, broadcom.id, kb_id=dbm.ANY_KB)
        assert ent is not None and ent.aliases == []
        ent.observations.append("a later observation")
        dbm.upsert_entity(other, ent)
    finally:
        other.close()
    final = _entity(conn, broadcom.id)
    assert final.aliases == [] and "a later observation" in final.observations
    with pytest.raises(RuntimeError):
        conn.execute("UPDATE alias_correction_cases SET updated_at=updated_at")
        ac.rollback_action(conn, res.action_id, by=ACTOR)
    conn.rollback()


def test_a_refused_alias_can_be_excluded_or_admitted(conn: sqlite3.Connection) -> None:
    _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org")
    _doc, decisions = _ingest_doc(conn, [{"name": "Broadcom", "type": "Org", "aliases": ["VMware"]}])
    case_id = ac.detect_after_ingest(conn, 0, decisions).created[0]
    res = ac.apply_case(conn, case_id, action="remove", actor=ACTOR, account_id=1)
    assert res.action == "exclude_alias" and res.status == "applied"
    assert _entity(conn, broadcom.id).aliases == [] and store.excluded_norms(conn, 0, broadcom.id) == {"vmware"}
    rb = ac.rollback_action(conn, res.action_id, by=ACTOR)
    assert rb.reason == "exclusion_removed" and store.excluded_norms(conn, 0, broadcom.id) == set()

    store.set_case_status(conn, case_id, "proposed", proposal="admit")
    conn.commit()
    admitted = ac.apply_case(conn, case_id, action="admit", actor=ACTOR, account_id=1)
    # The admitted alias is a name collision with the others of its case by definition: Verify accepts it.
    assert admitted.status == "applied" and admitted.action == "admit_alias"
    assert _entity(conn, broadcom.id).aliases == ["VMware"]
    assert ac.detect(conn, 0, [broadcom.id]).created == []
    rb2 = ac.rollback_action(conn, admitted.action_id, by=ACTOR)
    assert rb2.reason == "alias_removed" and _entity(conn, broadcom.id).aliases == []


def test_a_present_alias_refuses_exclude_and_admit_and_reject_closes_the_case(conn: sqlite3.Connection) -> None:
    _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org", ["VMware"])
    case_id = ac.detect(conn, 0, [broadcom.id]).created[0]
    for action in ("exclude", "admit"):
        with pytest.raises(ac.AliasCorrectionError):
            ac.apply_case(conn, case_id, action=action, actor=ACTOR, account_id=1)
    ac.reject_case(conn, case_id, account_id=1)
    assert _case_row(conn, case_id)["status"] == "rejected"
    with pytest.raises(ac.AliasCorrectionError):
        ac.apply_case(conn, case_id, action="remove", actor=ACTOR, account_id=1)
    assert ac.detect(conn, 0, [broadcom.id]).created == []


def test_confirm_records_a_verdict_of_another_account_only(conn: sqlite3.Connection) -> None:
    _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org", ["VMware"])
    case_id = ac.detect(conn, 0, [broadcom.id]).created[0]
    res = ac.apply_case(conn, case_id, action="remove", actor="engine:auto", account_id=None)
    with pytest.raises(ac.AliasCorrectionError):
        ac.confirm_action(conn, res.action_id + 99, account_id=1)
    ac.confirm_action(conn, res.action_id, account_id=1)
    verdict = store.verdicts_of_case(conn, case_id)[0]
    assert verdict["verdict"] == "confirm" and verdict["action"] == "remove_alias" and verdict["account_id"] == 1
    ac.rollback_action(conn, res.action_id, by="account:1")
    with pytest.raises(ac.AliasCorrectionError):
        ac.confirm_action(conn, res.action_id, account_id=2)


def test_an_action_writes_the_embeddings_only_when_the_knowledge_base_has_a_target_space(conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org", ["VMware"])
    case_id = ac.detect(conn, 0, [broadcom.id]).created[0]
    calls: list[str] = []
    monkeypatch.setattr(ac, "read_kb_embedding_spaces", lambda c, kb: ("space_a", "space_b"))
    monkeypatch.setattr(ac, "sync_entity_space_embeddings", lambda c, vs, prov, ent, **kw: calls.append(ent.id))
    no_provider = ac.apply_case(conn, case_id, action="remove", actor=ACTOR, account_id=1)
    assert no_provider.embedding_synced is False and calls == []
    rb = ac.rollback_action(conn, no_provider.action_id, by=ACTOR, vstore=object(), provider=object())
    assert rb.embedding_synced is True and calls == [broadcom.id]


def test_cli_scan_list_show_apply_rollback(conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _put(conn, "VMware", "Org")
    broadcom = _put(conn, "Broadcom", "Org", ["VMware"])
    conn.close()
    settings = SimpleNamespace(db_file=tmp_path / "claire.db")
    monkeypatch.setattr(cli, "get_effective_settings", lambda args, doc_target=None: (settings, None))

    def run(*argv: str) -> dict:
        assert cli.main(["alias-correction", *argv, "--json"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["status"] == "success", out
        return out["data"]

    # scan without --record counts only (Section 12.3: no change).
    count = run("scan")
    assert count["record"] is False and count["knowledge_bases"][0]["suspects"]["name_collision"] == 1 and count["knowledge_bases"][0]["cases_made"] == 0
    assert run("list") == []
    scan = run("scan", "--record")
    assert scan["knowledge_bases"][0]["cases_made"] == 1
    cases = run("list", "--status", "open")
    assert len(cases) == 1 and cases[0]["entity_id"] == broadcom.id
    shown = run("show", str(cases[0]["id"]))
    assert shown["holder"].startswith("Broadcom") and shown["others"][0].startswith("VMware")
    applied = run("apply", str(cases[0]["id"]), "--action", "remove")
    assert applied["status"] == "applied" and applied["action"] == "remove_alias"
    rolled = run("rollback", str(applied["action_id"]))
    assert rolled["reason"] == "restored"
    assert cli.main(["alias-correction", "confirm", str(applied["action_id"])]) == 1
    capsys.readouterr()
    check = dbm.connect(settings.db_file)
    try:
        assert _entity(check, broadcom.id).aliases == ["VMware"]
        assert _case_row(check, cases[0]["id"])["status"] == "rolled_back"
    finally:
        check.close()


def test_e2e_ingest_refuses_a_collision_alias_and_the_case_is_corrected(conn: sqlite3.Connection) -> None:
    """End to end: the pipeline ingests the documents, the admission check refuses an alias, Detect after the ingest makes a case, and the exclusion holds."""
    vstore = VectorStore(conn, "brute")

    class P(MockProvider):
        def __init__(self, ents: list[dict]) -> None:
            self._ents = ents

        def extract(self, doc, ontology_block=None, **kwargs):
            return ExtractionResult(summary="s", entities=[ExtractedEntity(**e) for e in self._ents], relations=[])

    def fetch(title: str, text: str):
        return lambda *a, **k: Document(title=title, raw_text=text, source_type="text", content_hash=title)

    ingest("x", conn=conn, provider=P([{"name": "VMware", "type": "Org", "observations": ["a vendor of virtualization"]}]), vstore=vstore, fetch_fn=fetch("d1", "VMware makes vSphere."))
    ingest("x", conn=conn, provider=P([{"name": "Broadcom", "type": "Org", "observations": ["a chip vendor"]}]), vstore=vstore, fetch_fn=fetch("d2", "Broadcom makes chips."))
    report = ingest("x", conn=conn, provider=P([{"name": "Broadcom", "type": "Org", "aliases": ["VMware", "AVGO"], "observations": ["bought VMware"]}]), vstore=vstore, fetch_fn=fetch("d3", "Broadcom bought VMware."))
    assert report.entities_linked == 1 and report.entities_created == 0
    broadcom = dbm.find_entities_by_norm(conn, "broadcom", kb_id=0)[0]
    vmware = dbm.find_entities_by_norm(conn, "vmware", kb_id=0)[0]
    assert broadcom.aliases == ["AVGO"]
    cases = store.list_cases(conn, kb_ids=[0])
    assert [(c["entity_id"], c["alias"], c["alias_present"], c["other_ids"]) for c in cases] == [(broadcom.id, "VMware", False, [vmware.id])]

    res = ac.apply_case(conn, cases[0]["id"], action="remove", actor=ACTOR, account_id=1)
    assert res.action == "exclude_alias" and res.status == "applied"
    # A fourth document with the same pair: no add, and no new case.
    ingest("x", conn=conn, provider=P([{"name": "Broadcom", "type": "Org", "aliases": ["VMware"], "observations": ["a network vendor"]}]), vstore=vstore, fetch_fn=fetch("d4", "Broadcom sells network chips."))
    assert _entity(conn, broadcom.id).aliases == ["AVGO"]
    assert len(store.list_cases(conn, kb_ids=[0])) == 1
