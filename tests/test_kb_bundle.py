"""The data bundle of a shared knowledge base (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 13.2: "moderators and the admin").

The route is ``POST /kb/{number}/support/graph-bundle`` with the capability ``settings``. The bundle has the format of each graph bundle (``graph_bundle.py``) and, for a shared knowledge base, only its visible content: the documents that are not hidden and have a ``visible`` contribution, the entities and relations of those documents, and the table ``contributions`` with the public number of the account with the credit.
"""

from __future__ import annotations

import io
import json
import sqlite3
import tarfile
from pathlib import Path

from compression import zstd

from tests.test_contributions import EXTRACTION, _contribute, _personal_document, no_llm, world  # noqa: F401 (fixtures)

from claire.collaboration import contributions
from claire.core import ids
from claire.ops.graph_bundle import GRAPH_BUNDLE_FORMAT_VERSION, create_graph_bundle, list_account_graph_bundles
from claire.store import db as dbm
from claire.store import kb_collab

ANN, BEN, CHO = 2, 3, 4
OTHER = {"summary": "Mars is a planet.", "key_claims": [], "entities": [{"name": "Mars", "type": "Concept", "aliases": [], "observations": ["A planet."]}], "relations": []}
PENDING = {"summary": "Venus is a planet.", "key_claims": [], "entities": [{"name": "Venus", "type": "Concept", "aliases": [], "observations": ["A planet."]}], "relations": []}


def _open_bundle(client, token: str, into: Path) -> tuple[dict, sqlite3.Connection]:
    """Download the bundle with its token and open its manifest and its export database."""
    response = client.get(f"/support/graph-bundle/{token}")
    assert response.status_code == 200, response.text
    into.mkdir(parents=True, exist_ok=True)
    with zstd.ZstdFile(io.BytesIO(response.content), "rb") as reader:
        with tarfile.open(fileobj=reader, mode="r|") as tar:
            tar.extractall(path=into, filter="data")
    manifest = json.loads(next(into.rglob("manifest.json")).read_text(encoding="utf-8"))
    conn = sqlite3.connect(str(next(into.rglob("graph_export.db"))))
    conn.row_factory = sqlite3.Row
    return manifest, conn


def _denied(response) -> tuple[int, dict]:
    return response.status_code, response.json()


def _set_role(world, account_id: int, role: str) -> None:  # noqa: F811
    conn = dbm.connect(world.settings.db_file)
    try:
        kb_collab.update_membership(conn, kb_id=world.kb["id"], account_id=account_id, role=role)
        conn.commit()
    finally:
        conn.close()


def test_e2e_moderator_makes_the_bundle_of_the_visible_content(world, no_llm, tmp_path: Path) -> None:  # noqa: F811
    client, kb_id = world.client, world.kb["id"]
    visible = _personal_document(world.settings, world.manager, BEN, "Seoul and Busan are cities of Korea. " * 3, url="https://example.org/cities", extraction=EXTRACTION)
    hidden = _personal_document(world.settings, world.manager, BEN, "Mars is a planet of the solar system. " * 3, extraction=OTHER)
    pending = _personal_document(world.settings, world.manager, BEN, "Venus is a planet of the solar system. " * 3, extraction=PENDING)
    first = _contribute(world, world.ben, visible).json()["contribution"]
    second = _contribute(world, world.ben, hidden).json()["contribution"]
    assert client.patch(f"{world.base}/contributions/{second['number']}", json={"action": "hide"}, headers=world.ann).status_code == 200
    personal_id = world.manager.personal_kb_for(BEN).id
    conn = dbm.connect(world.settings.db_file)
    try:
        copy_id = contributions.copy_document(conn, source_document_id=pending, source_kb_id=personal_id, target_kb_id=kb_id, hidden=True)
        kb_collab.add_contribution(conn, kb_id=kb_id, document_id=copy_id, origin="direct", state="pending", contributor_account_id=BEN, source_kb_id=personal_id, source_document_id=pending, root_kb_id=personal_id, root_document_id=pending)
        conn.commit()
    finally:
        conn.close()

    # Moderators and the admin (capability ``settings``). A member, a collaborator, and a credential with the scope ``write`` do not get the bundle.
    route = f"{world.base}/support/graph-bundle"
    assert _denied(client.post(route, json={}, headers=world.ben)) == (403, {"error": "kb_capability_required"})
    _set_role(world, BEN, "collaborator")
    assert _denied(client.post(route, json={}, headers=world.ben)) == (403, {"error": "kb_capability_required"})
    assert client.post(route, json={}, headers=world.bearer("ann", "write")).json() == {"error": "scope_insufficient", "scope": "write", "required": "owner"}
    assert client.post(route, json={}).status_code == 404
    assert client.post(route, json={}, headers=world.admin).status_code == 200

    made = client.post(route, json={}, headers=world.ann)
    assert made.status_code == 200, made.text
    info = made.json()
    assert (info["shared"], info["documents_count"], info["entities_count"], info["relations_count"], info["contributions_count"]) == (True, 1, 3, 2, 1)
    # The registry records the moderator that made the bundle: the bundle is in its list of data bundles.
    listed = list_account_graph_bundles(world.settings.data_dir, ANN, public_url="https://kb.example")
    assert [b["bundle_id"] for b in listed] == [info["bundle_id"]]
    assert listed[0]["download_url"] == f"https://kb.example/support/graph-bundle/{info['token']}"

    manifest, export = _open_bundle(client, info["token"], tmp_path / "bundle")
    try:
        assert (manifest["bundle_version"], manifest["shared"], manifest["contributions_count"], manifest["kb_id"]) == (GRAPH_BUNDLE_FORMAT_VERSION, True, 1, kb_id)
        documents = [tuple(r) for r in export.execute("SELECT id, url FROM documents")]
        assert documents == [(first["document"], "https://example.org/cities")]
        # The entities and relations of the hidden copy are not in the bundle; the sources keep only the documents of the bundle.
        entities = {r["name"]: json.loads(r["sources"]) for r in export.execute("SELECT name, sources FROM entities")}
        assert entities == {name: [first["document"]] for name in ("Korea", "Seoul", "Busan")}
        assert export.execute("SELECT COUNT(*) FROM relations").fetchone()[0] == 2
        # The contribution has the public number of the account with the credit, not its internal ID.
        rows = [dict(r) for r in export.execute("SELECT * FROM contributions")]
        assert [(r["number"], r["document_id"], r["origin"], r["contributor_account"], r["remote_credit"]) for r in rows] == [
            (first["number"], first["document"], "direct", ids.format_public_id((1 << 57) + BEN), None)
        ]
        # The review evidence has only the decisions of the documents of the bundle, not those of the hidden copy or of another knowledge base.
        source = dbm.connect_existing(world.settings.db_file, readonly=True)
        try:
            assert "resolution_log" in json.loads(source.execute("SELECT meta FROM documents WHERE id=?", (second["document"],)).fetchone()[0] or "{}")
        finally:
            source.close()
        assert {r[0] for r in export.execute("SELECT DISTINCT document_id FROM review_decisions")} == {first["document"]}
        exported_prop_subjs = {r[0] for r in export.execute("SELECT DISTINCT subject_entity_id FROM propositions")}
        assert exported_prop_subjs == {r["id"] for r in export.execute("SELECT id FROM entities")}
        assert {r[0] for r in export.execute("SELECT DISTINCT document_id FROM proposition_evidence")} <= {first["document"]}
    finally:
        export.close()


def test_bundle_of_a_personal_knowledge_base_has_an_empty_contributions_table(world, tmp_path: Path) -> None:  # noqa: F811
    client = world.client
    _personal_document(world.settings, world.manager, BEN, "Seoul and Busan are cities of Korea. " * 3, extraction=EXTRACTION)
    made = client.post("/@ben/support/graph-bundle", json={}, headers=world.ben)
    assert made.status_code == 200, made.text
    assert (made.json()["shared"], made.json()["contributions_count"], made.json()["documents_count"]) == (False, 0, 1)
    manifest, export = _open_bundle(client, made.json()["token"], tmp_path / "personal")
    try:
        assert (manifest["shared"], export.execute("SELECT COUNT(*) FROM contributions").fetchone()[0]) == (False, 0)
    finally:
        export.close()
    # Another account does not make the bundle of the personal knowledge base of ben.
    assert client.post("/@ben/support/graph-bundle", json={}, headers=world.cho).status_code in (403, 404)


def test_bundle_list_of_a_moderator_names_the_shared_knowledge_base(world) -> None:  # noqa: F811
    """The list of the bundles of an account gives the label of a shared knowledge base, so that the page never shows an internal knowledge base ID."""
    made = world.client.post(f"{world.base}/support/graph-bundle", headers=world.ann)
    assert made.status_code in (200, 201), made.text
    listing = world.client.get("/api/me/data-bundles", headers=world.ann).json()
    labels = {t["kb_id"]: t["label"] for t in listing["themes"]}
    assert any(b["kb_id"] == world.kb["id"] for b in listing["bundles"]) and labels[world.kb["id"]] == "Cities"


def test_the_alias_correction_cases_in_the_bundle_of_a_shared_knowledge_base_keep_only_its_visible_content(world, no_llm, tmp_path: Path) -> None:  # noqa: F811
    """ALIAS_CORRECTION_DESIGN.md Section 12.1 with the rule of the other review tables: the evidence keeps only the documents of the bundle, and ``other_ids`` and the snapshot keep only its entities."""
    from claire.store import alias_correction as ac_store

    client, kb_id = world.client, world.kb["id"]
    visible = _personal_document(world.settings, world.manager, BEN, "Seoul and Busan are cities of Korea. " * 3, url="https://example.org/cities", extraction=EXTRACTION)
    hidden = _personal_document(world.settings, world.manager, BEN, "Mars is a planet of the solar system. " * 3, extraction=OTHER)
    first = _contribute(world, world.ben, visible).json()["contribution"]
    second = _contribute(world, world.ben, hidden).json()["contribution"]
    assert client.patch(f"{world.base}/contributions/{second['number']}", json={"action": "hide"}, headers=world.ann).status_code == 200
    conn = dbm.connect(world.settings.db_file)
    try:
        by_name = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM entities WHERE kb_id=?", (kb_id,))}
        seoul, busan, mars = by_name["Seoul"], by_name["Busan"], by_name["Mars"]
        case_id = ac_store.create_case(conn, kb_id=kb_id, entity_id=seoul, alias="Hub", norm_alias="hub", alias_present=True, case_class="shared_alias", other_ids=[busan, mars], detector_version="t1")
        assert case_id
        keys = {"other_1": busan, "other_2": mars}
        snapshot = {"holder": {"name": "Seoul"}, "others": {"other_1": {"name": "Busan"}, "other_2": {"name": "Mars"}}, "other_keys": keys, "fingerprint": {seoul: {"name": "Seoul"}, busan: {"name": "Busan"}, mars: {"name": "Mars"}}}
        evidence = [
            {"document_id": first["document"], "title": "Cities", "extracted": {"name": "Seoul"}, "windows": ["Seoul is a Hub."]},
            {"document_id": second["document"], "title": "HIDDEN TITLE", "extracted": {"name": "Seoul"}, "windows": ["hidden window"]},
        ]
        ac_store.set_case_build(conn, case_id, snapshot=snapshot, evidence=evidence, rule_version="r1")
        # A move to an entity outside the bundle: its name, aliases, and sources must not go into the bundle.
        before = {"aliases": {seoul: ["Hub"], mars: ["Red planet"]}, "names": {seoul: "Seoul", mars: "Mars"}, "sources": {seoul: [first["document"], second["document"]], mars: [second["document"]]}}
        after = {"aliases": {seoul: [], mars: ["Red planet", "Hub"]}, "removed": ["Hub"], "added": {mars: "Hub"}, "exclusion": True}
        ac_store.insert_action(conn, case_id=case_id, kb_id=kb_id, action="move_alias", entity_id=seoul, target_entity_id=mars, alias="Hub", before=before, after=after, actor="account:1", now=1.0)
        # A case whose holder is not in the bundle is not exported.
        assert ac_store.create_case(conn, kb_id=kb_id, entity_id=mars, alias="Red", norm_alias="red", alias_present=True, case_class="shared_alias", other_ids=[busan], detector_version="t1")
        conn.commit()
    finally:
        conn.close()

    made = client.post(f"{world.base}/support/graph-bundle", json={}, headers=world.ann)
    assert made.status_code == 200, made.text
    _manifest, export = _open_bundle(client, made.json()["token"], tmp_path / "bundle")
    try:
        rows = export.execute("SELECT entity_id, other_ids, snapshot, evidence FROM review_alias_correction_cases").fetchall()
        assert [r["entity_id"] for r in rows] == [seoul]
        row = rows[0]
        assert json.loads(row["other_ids"]) == [busan]
        snap = json.loads(row["snapshot"])
        assert snap["other_keys"] == {"other_1": busan} and set(snap["others"]) == {"other_1"} and set(snap["fingerprint"]) == {seoul, busan}
        assert [e["document_id"] for e in json.loads(row["evidence"])] == [first["document"]]
        actions = export.execute('SELECT target_entity_id, "before", "after" FROM review_alias_correction_actions').fetchall()
        assert len(actions) == 1 and actions[0]["target_entity_id"] is None
        assert json.loads(actions[0]["before"])["sources"] == {seoul: [first["document"]]}
        assert json.loads(actions[0]["after"])["removed"] == ["Hub"]
        blob = json.dumps([list(r) for r in rows] + [list(a) for a in actions], ensure_ascii=False)
        assert mars not in blob and "Mars" not in blob and "Red planet" not in blob and "HIDDEN TITLE" not in blob and second["document"] not in blob
    finally:
        export.close()


def test_fictional_shared_kb_bundle_exports_from_unified_db_even_with_stale_db_path(world, no_llm, tmp_path: Path) -> None:  # noqa: F401
    """A fictional shared KB with a legacy per-theme ``db_path`` still exports from the unified ``settings.db_file``."""
    client = world.client
    created_kb = client.post("/kb", json={"label": "Reverse: 1999", "knowledge_type": "fictional"}, headers=world.ann)
    assert created_kb.status_code == 201, created_kb.text
    fictional_kb = created_kb.json()["knowledge_base"]

    doc_id = _personal_document(world.settings, world.manager, ANN, "Seoul and Busan are cities of Korea. " * 3, url="https://example.org/reverse", extraction=EXTRACTION)
    contrib = client.post(f"/kb/{fictional_kb['number']}/contributions", json={"document": doc_id}, headers=world.ann)
    assert contrib.status_code == 201, contrib.text
    assert contrib.json()["contribution"]["state"] == "visible"

    conn = dbm.connect(world.settings.db_file)
    try:
        conn.execute("UPDATE knowledge_bases SET db_path=? WHERE id=?", ("/nonexistent/data/themes/2/claire.db", fictional_kb["id"]))
        conn.commit()
    finally:
        conn.close()

    made = client.post(f"/kb/{fictional_kb['number']}/support/graph-bundle", json={}, headers=world.ann)
    assert made.status_code == 200, made.text
    info = made.json()
    assert (info["shared"], info["documents_count"], info["entities_count"], info["relations_count"], info["contributions_count"]) == (True, 1, 3, 2, 1)

    manifest, export = _open_bundle(client, info["token"], tmp_path / "fictional_bundle")
    try:
        assert (manifest["shared"], manifest["contributions_count"], manifest["kb_id"]) == (True, 1, fictional_kb["id"])
        assert export.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
        assert export.execute("SELECT COUNT(*) FROM contributions").fetchone()[0] == 1
    finally:
        export.close()

    direct = create_graph_bundle(world.settings, kb_id=fictional_kb["id"], account_id=ANN)
    assert (direct.shared, direct.documents_count, direct.contributions_count) == (True, 1, 1)


def test_tier5_shared_kb_bundle_excludes_hidden_observations_and_hidden_relation_bounds(world, no_llm, tmp_path: Path) -> None:  # noqa: F811
    from claire.ontology.base import Document, Entity, Relation
    from claire.ops.graph_bundle import import_graph_bundle

    kb_id = world.kb["id"]
    conn = dbm.connect(world.settings.db_file)
    try:
        d_vis = Document(id="d-f11-vis", url="https://example.com/f11-vis", title="F11 Vis", raw_text="Vis body")
        d_hid = Document(id="d-f11-hid", url="https://example.com/f11-hid", title="F11 Hid", raw_text="Hid body")
        dbm.insert_document(conn, d_vis, kb_id=kb_id)
        dbm.insert_document(conn, d_hid, kb_id=kb_id)
        conn.execute("UPDATE documents SET hidden = 1 WHERE id = ?", (d_hid.id,))

        kb_collab.add_contribution(conn, kb_id=kb_id, document_id=d_vis.id, origin="direct", state="visible", contributor_account_id=BEN, source_kb_id=kb_id, source_document_id=d_vis.id, root_kb_id=kb_id, root_document_id=d_vis.id)
        kb_collab.add_contribution(conn, kb_id=kb_id, document_id=d_hid.id, origin="direct", state="hidden", contributor_account_id=BEN, source_kb_id=kb_id, source_document_id=d_hid.id, root_kb_id=kb_id, root_document_id=d_hid.id)

        dbm.upsert_entity(conn, Entity(id="ea-f11", type="Tool", name="EA11", observations=["vis obs", "secret hidden obs"], sources=[d_vis.id, d_hid.id]), kb_id=kb_id)
        dbm.upsert_entity(conn, Entity(id="eb-f11", type="Tool", name="EB11", observations=["eb vis"], sources=[d_vis.id]), kb_id=kb_id)

        p_vis = dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id="ea-f11", predicate="observation", literal_text="vis obs")
        dbm.add_proposition_evidence(conn, proposition_id=p_vis["id"], kb_id=kb_id, document_id=d_vis.id, quote="vis obs")
        p_hid = dbm.upsert_proposition(conn, kb_id=kb_id, subject_entity_id="ea-f11", predicate="observation", literal_text="secret hidden obs")
        dbm.add_proposition_evidence(conn, proposition_id=p_hid["id"], kb_id=kb_id, document_id=d_hid.id, quote="secret hidden obs")

        dbm.upsert_relation(conn, Relation(id="rel-f11-vis", type="part_of", source_id="ea-f11", target_id="eb-f11", sources=[d_vis.id]), kb_id=kb_id, valid_from="2020-01-01", valid_to="2021-01-01", evidence=[{"document_id": d_vis.id, "quote": "vis rel"}])
        dbm.upsert_relation(conn, Relation(id="rel-f11-hid", type="part_of", source_id="ea-f11", target_id="eb-f11", sources=[d_hid.id]), kb_id=kb_id, valid_from="2022-01-01", valid_to="2023-01-01", evidence=[{"document_id": d_hid.id, "quote": "hid rel"}])
        conn.commit()
    finally:
        conn.close()

    bundle_info = create_graph_bundle(world.settings, kb_id=kb_id, account_id=ANN, output_path=tmp_path / "f11_bundle.tar.zst")
    export_dir = tmp_path / "f11_export"
    export_dir.mkdir(parents=True, exist_ok=True)
    with zstd.ZstdFile(io.BytesIO(bundle_info.filepath.read_bytes()), "rb") as reader:
        with tarfile.open(fileobj=reader, mode="r|") as tar:
            tar.extractall(path=export_dir, filter="data")
    exp_conn = sqlite3.connect(str(next(export_dir.rglob("graph_export.db"))))
    exp_conn.row_factory = sqlite3.Row
    try:
        ea_row = exp_conn.execute("SELECT observations, sources FROM entities WHERE id = 'ea-f11'").fetchone()
        assert ea_row is not None
        assert json.loads(ea_row["observations"]) == ["vis obs"]
        assert json.loads(ea_row["sources"]) == [d_vis.id]
        exp_props = [r["literal_text"] for r in exp_conn.execute("SELECT literal_text FROM propositions WHERE subject_entity_id = 'ea-f11' AND predicate = 'observation'").fetchall()]
        assert exp_props == ["vis obs"]
        exp_rel = exp_conn.execute("SELECT valid_from, valid_to, sources FROM relations WHERE source_id = 'ea-f11' AND target_id = 'eb-f11'").fetchone()
        assert exp_rel is not None
        assert exp_rel["valid_from"] == "2020-01-01T00:00:00Z"
        assert exp_rel["valid_to"] == "2021-01-01T00:00:00Z"
        assert json.loads(exp_rel["sources"]) == [d_vis.id]
    finally:
        exp_conn.close()

    fresh_db = tmp_path / "f11_imported.db"
    import_graph_bundle(fresh_db, bundle_info.filepath, target_kb_id=kb_id)
    imp_conn = dbm.connect(fresh_db)
    try:
        imp_ea = imp_conn.execute("SELECT observations FROM entities WHERE kb_id = ? AND id = 'ea-f11'", (kb_id,)).fetchone()
        assert imp_ea is not None and json.loads(imp_ea["observations"]) == ["vis obs"]
        imp_obs_props = [r["literal_text"] for r in imp_conn.execute("SELECT literal_text FROM propositions WHERE kb_id = ? AND subject_entity_id = 'ea-f11' AND predicate = 'observation'", (kb_id,)).fetchall()]
        assert imp_obs_props == ["vis obs"]
        imp_rel = imp_conn.execute("SELECT valid_from, valid_to FROM relations WHERE kb_id = ? AND source_id = 'ea-f11' AND target_id = 'eb-f11'", (kb_id,)).fetchone()
        assert imp_rel is not None
        assert imp_rel["valid_from"] == "2020-01-01T00:00:00Z"
        assert imp_rel["valid_to"] == "2021-01-01T00:00:00Z"
    finally:
        imp_conn.close()


def test_tier5_fork_copy_recomputes_relation_envelope_from_visible_propositions(world, no_llm, tmp_path: Path) -> None:  # noqa: F811
    from claire.ontology.base import Document, Entity, Relation
    from claire.store import inference as tbox_inference

    kb_id = world.kb["id"]
    fork_kb = world.manager.define_kb("Cities Fork F12", knowledge_type="real", is_public=True, account_id=ANN)
    conn = dbm.connect(world.settings.db_file)
    try:
        d_vis_rev = Document(id="d-f12-vis-rev", url="https://example.com/f12-vis", title="F12 Vis", raw_text="EB integrates_with EA")
        d_hid = Document(id="d-f12-hid", url="https://example.com/f12-hid", title="F12 Hid", raw_text="EA integrates_with EB")
        dbm.insert_document(conn, d_vis_rev, kb_id=kb_id)
        dbm.insert_document(conn, d_hid, kb_id=kb_id)
        conn.execute("UPDATE documents SET hidden = 1 WHERE id = ?", (d_hid.id,))

        dbm.log_extraction(conn, document_id=d_vis_rev.id, provider="mock", model="mock", prompt_version="extract-v10", raw_response=json.dumps({"summary": "vis"}), kb_id=kb_id)
        dbm.log_extraction(conn, document_id=d_hid.id, provider="mock", model="mock", prompt_version="extract-v10", raw_response=json.dumps({"summary": "hid"}), kb_id=kb_id)

        kb_collab.add_contribution(conn, kb_id=kb_id, document_id=d_vis_rev.id, origin="direct", state="visible", contributor_account_id=BEN, source_kb_id=kb_id, source_document_id=d_vis_rev.id, root_kb_id=kb_id, root_document_id=d_vis_rev.id)
        kb_collab.add_contribution(conn, kb_id=kb_id, document_id=d_hid.id, origin="direct", state="hidden", contributor_account_id=BEN, source_kb_id=kb_id, source_document_id=d_hid.id, root_kb_id=kb_id, root_document_id=d_hid.id)

        dbm.upsert_entity(conn, Entity(id="ea-f12", type="Tool", name="EA12", observations=["ea vis"], sources=[d_vis_rev.id, d_hid.id]), kb_id=kb_id)
        dbm.upsert_entity(conn, Entity(id="eb-f12", type="Tool", name="EB12", observations=["eb vis"], sources=[d_vis_rev.id, d_hid.id]), kb_id=kb_id)

        dbm.upsert_relation(conn, Relation(id="rel-f12-rev", type="integrates_with", source_id="eb-f12", target_id="ea-f12", sources=[d_vis_rev.id]), kb_id=kb_id, origin="asserted", valid_from="2020-01-01", valid_to="2021-01-01", evidence=[{"document_id": d_vis_rev.id, "quote": "EB integrates_with EA"}])
        tbox_inference.materialize_symmetry_for_edge(conn, kb_id=kb_id, source_id="eb-f12", target_id="ea-f12", rel_type="integrates_with", valid_from="2020-01-01", valid_to="2021-01-01", sources=[d_vis_rev.id], commit=False)
        dbm.upsert_relation(conn, Relation(id="rel-f12-hid", type="integrates_with", source_id="ea-f12", target_id="eb-f12", sources=[d_hid.id], props={"valid_from": "2022-01-01T00:00:00Z", "valid_to": "2023-01-01T00:00:00Z"}), kb_id=kb_id, origin="asserted", valid_from="2022-01-01", valid_to="2023-01-01", evidence=[{"document_id": d_hid.id, "quote": "EA integrates_with EB"}])

        # Also seed a hidden-only relation whose relations.sources still has a stale visible doc ID while active proposition evidence is exclusively d_hid.
        dbm.upsert_relation(conn, Relation(id="rel-f12-stale-src", type="uses", source_id="ea-f12", target_id="eb-f12", sources=[d_vis_rev.id, d_hid.id]), kb_id=kb_id, origin="asserted", valid_from="2022-01-01", valid_to="2023-01-01", evidence=[{"document_id": d_hid.id, "quote": "hidden uses"}])
        conn.execute("DELETE FROM proposition_evidence WHERE document_id = ? AND proposition_id = ?", (d_vis_rev.id, dbm.deterministic_proposition_id(kb_id=kb_id, subject_entity_id="ea-f12", predicate="uses", object_entity_id="eb-f12", literal_text=None, valid_from="2022-01-01T00:00:00Z", valid_to="2023-01-01T00:00:00Z", origin="asserted")))
        conn.commit()

        fork_res = contributions.fork_copy(conn, Path(world.settings.data_dir), source_kb_id=kb_id, target_kb_id=fork_kb.id, account_id=ANN)
        assert fork_res["documents"] == 1
        assert fork_res["relations"] == 2

        fork_entities = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM entities WHERE kb_id = ?", (fork_kb.id,)).fetchall()}
        fork_ea = fork_entities["EA12"]
        fork_eb = fork_entities["EB12"]

        fork_rel = conn.execute("SELECT origin, rule_id, valid_from, valid_to, props FROM relations WHERE kb_id = ? AND type = 'integrates_with' AND source_id = ? AND target_id = ?", (fork_kb.id, fork_ea, fork_eb)).fetchone()
        assert fork_rel is not None
        assert fork_rel["origin"] == "rule_inferred"
        assert fork_rel["rule_id"] == "RULE_SYMMETRY"
        assert fork_rel["valid_from"] == "2020-01-01T00:00:00Z"
        assert fork_rel["valid_to"] == "2021-01-01T00:00:00Z"
        fork_props = json.loads(fork_rel["props"] or "{}")
        assert fork_props.get("valid_to") in (None, "2021-01-01T00:00:00Z")

        assert conn.execute("SELECT 1 FROM relations WHERE kb_id = ? AND type = 'uses'", (fork_kb.id,)).fetchone() is None
    finally:
        conn.close()


def test_tier5_reconcile_kb_preserves_symmetry_evidence_and_isolates_cross_visibility_transitive(world, no_llm, tmp_path: Path) -> None:  # noqa: F811
    from claire.ontology.base import Document, Entity, Relation
    from claire.store import inference as tbox_inference
    from claire.store.queries import active_relations, node_detail

    kb_id = world.kb["id"]
    fork_kb = world.manager.define_kb("Cities Fork F15", knowledge_type="real", is_public=True, account_id=ANN)
    conn = dbm.connect(world.settings.db_file)
    try:
        d_vis = Document(id="d-f15-vis", url="https://example.com/f15-vis", title="F15 Vis", raw_text="EB integrates_with EA; EA part_of EB")
        d_vis2 = Document(id="d-f15-vis2", url="https://example.com/f15-vis2", title="F15 Vis2", raw_text="EC is visible")
        d_hid = Document(id="d-f15-hid", url="https://example.com/f15-hid", title="F15 Hid", raw_text="EA integrates_with EB; EB part_of EC")
        for doc in (d_vis, d_vis2, d_hid):
            dbm.insert_document(conn, doc, kb_id=kb_id)
            dbm.log_extraction(conn, document_id=doc.id, provider="mock", model="mock", prompt_version="extract-v10", raw_response=json.dumps({"summary": doc.title}), kb_id=kb_id)
        conn.execute("UPDATE documents SET hidden = 1 WHERE id = ?", (d_hid.id,))

        kb_collab.add_contribution(conn, kb_id=kb_id, document_id=d_vis.id, origin="direct", state="visible", contributor_account_id=BEN, source_kb_id=kb_id, source_document_id=d_vis.id, root_kb_id=kb_id, root_document_id=d_vis.id)
        kb_collab.add_contribution(conn, kb_id=kb_id, document_id=d_vis2.id, origin="direct", state="visible", contributor_account_id=BEN, source_kb_id=kb_id, source_document_id=d_vis2.id, root_kb_id=kb_id, root_document_id=d_vis2.id)
        kb_collab.add_contribution(conn, kb_id=kb_id, document_id=d_hid.id, origin="direct", state="hidden", contributor_account_id=BEN, source_kb_id=kb_id, source_document_id=d_hid.id, root_kb_id=kb_id, root_document_id=d_hid.id)

        dbm.upsert_entity(conn, Entity(id="ea-f15", type="Tool", name="EA15", observations=["ea vis"], sources=[d_vis.id, d_hid.id]), kb_id=kb_id)
        dbm.upsert_entity(conn, Entity(id="eb-f15", type="Tool", name="EB15", observations=["eb vis"], sources=[d_vis.id, d_hid.id]), kb_id=kb_id)
        dbm.upsert_entity(conn, Entity(id="ec-f15", type="Tool", name="EC15", observations=["ec vis"], sources=[d_vis2.id, d_hid.id]), kb_id=kb_id)

        dbm.upsert_relation(conn, Relation(id="rel-f15-vis-sym", type="integrates_with", source_id="eb-f15", target_id="ea-f15", sources=[d_vis.id]), kb_id=kb_id, origin="asserted", valid_from="2020-01-01", valid_to="2021-01-01", evidence=[{"document_id": d_vis.id, "quote": "EB integrates_with EA"}])
        tbox_inference.materialize_symmetry_for_edge(conn, kb_id=kb_id, source_id="eb-f15", target_id="ea-f15", rel_type="integrates_with", valid_from="2020-01-01", valid_to="2021-01-01", sources=[d_vis.id], commit=False)
        dbm.upsert_relation(conn, Relation(id="rel-f15-hid-sym", type="integrates_with", source_id="ea-f15", target_id="eb-f15", sources=[d_hid.id]), kb_id=kb_id, origin="asserted", valid_from="2022-01-01", valid_to="2023-01-01", evidence=[{"document_id": d_hid.id, "quote": "EA integrates_with EB"}])

        dbm.upsert_relation(conn, Relation(id="rel-f15-ab", type="part_of", source_id="ea-f15", target_id="eb-f15", sources=[d_vis.id]), kb_id=kb_id, origin="asserted", evidence=[{"document_id": d_vis.id, "quote": "EA part_of EB"}])
        dbm.upsert_relation(conn, Relation(id="rel-f15-bc", type="part_of", source_id="eb-f15", target_id="ec-f15", sources=[d_hid.id]), kb_id=kb_id, origin="asserted", evidence=[{"document_id": d_hid.id, "quote": "EB part_of EC"}])
        conn.commit()

        tbox_inference.reconcile_kb(conn, kb_id=kb_id, dry_run=False, max_hops=2)
        conn.commit()

        sym_hid_prop = conn.execute("SELECT id FROM propositions WHERE kb_id = ? AND subject_entity_id = 'eb-f15' AND predicate = 'integrates_with' AND object_entity_id = 'ea-f15' AND origin = 'rule_inferred' AND rule_id = 'RULE_SYMMETRY' AND valid_to = '2023-01-01T00:00:00Z'", (kb_id,)).fetchone()
        assert sym_hid_prop is not None
        sym_ev_docs = [r[0] for r in conn.execute("SELECT document_id FROM proposition_evidence WHERE kb_id = ? AND proposition_id = ?", (kb_id, sym_hid_prop["id"])).fetchall()]
        assert sym_ev_docs == [d_hid.id]

        vis_rels = active_relations(conn, kb_id=kb_id, include_hidden=False)
        eb_ea_vis = next(r for r in vis_rels if r["source_id"] == "eb-f15" and r["target_id"] == "ea-f15" and r["type"] == "integrates_with")
        assert eb_ea_vis["valid_to"] == "2021-01-01T00:00:00Z"
        assert not any(r["source_id"] == "ea-f15" and r["target_id"] == "ec-f15" and r["type"] == "part_of" for r in vis_rels)

        nd_ea = node_detail(conn, "ea-f15", include_hidden=False, kb_id=kb_id)
        assert nd_ea is not None
        assert not any(p.get("rule_id") == "RULE_TRANSITIVE_2HOP" and p.get("object_entity_id") == "ec-f15" for p in nd_ea["propositions"])

        bundle_info = create_graph_bundle(world.settings, kb_id=kb_id, account_id=ANN, output_path=tmp_path / "f15_bundle.tar.zst")
        export_dir = tmp_path / "f15_export"
        export_dir.mkdir(parents=True, exist_ok=True)
        with zstd.ZstdFile(io.BytesIO(bundle_info.filepath.read_bytes()), "rb") as reader:
            with tarfile.open(fileobj=reader, mode="r|") as tar:
                tar.extractall(path=export_dir, filter="data")
        exp_conn = sqlite3.connect(str(next(export_dir.rglob("graph_export.db"))))
        exp_conn.row_factory = sqlite3.Row
        try:
            exp_eb_ea = exp_conn.execute("SELECT valid_to, origin FROM relations WHERE source_id = 'eb-f15' AND target_id = 'ea-f15' AND type = 'integrates_with'").fetchone()
            assert exp_eb_ea is not None and exp_eb_ea["valid_to"] == "2021-01-01T00:00:00Z"
            assert exp_conn.execute("SELECT 1 FROM relations WHERE source_id = 'ea-f15' AND target_id = 'ec-f15' AND type = 'part_of'").fetchone() is None
            assert exp_conn.execute("SELECT 1 FROM propositions WHERE subject_entity_id = 'ea-f15' AND object_entity_id = 'ec-f15' AND predicate = 'part_of'").fetchone() is None
        finally:
            exp_conn.close()

        fork_res = contributions.fork_copy(conn, Path(world.settings.data_dir), source_kb_id=kb_id, target_kb_id=fork_kb.id, account_id=ANN)
        assert fork_res["documents"] == 2
        assert fork_res["relations"] == 3
        fork_entities = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM entities WHERE kb_id = ?", (fork_kb.id,)).fetchall()}
        fork_ea, fork_eb, fork_ec = fork_entities["EA15"], fork_entities["EB15"], fork_entities["EC15"]
        fork_eb_ea = conn.execute("SELECT origin, valid_to FROM relations WHERE kb_id = ? AND source_id = ? AND target_id = ? AND type = 'integrates_with'", (fork_kb.id, fork_eb, fork_ea)).fetchone()
        assert fork_eb_ea is not None and fork_eb_ea["origin"] == "asserted" and fork_eb_ea["valid_to"] == "2021-01-01T00:00:00Z"
        assert conn.execute("SELECT 1 FROM relations WHERE kb_id = ? AND source_id = ? AND target_id = ? AND type = 'part_of'", (fork_kb.id, fork_ea, fork_ec)).fetchone() is None
        assert conn.execute("SELECT 1 FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND object_entity_id = ? AND predicate = 'part_of'", (fork_kb.id, fork_ea, fork_ec)).fetchone() is None
    finally:
        conn.close()
