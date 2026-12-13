"""Curation and fork (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 9.7 and 9.8; unit CT-7).

Completion criteria: a fork of a shared knowledge base has the same visible documents and graph without LLM calls; a fork of a personal knowledge base gets 403 ``kb_fork_shared_only``; curation from a public personal knowledge base works and from a private one gives 404.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.test_contributions import EXTRACTION, _contribute, _graph, _personal_document, no_llm, world  # noqa: F401 (fixtures)

from claire.core import ids
from claire.store import db as dbm
from claire.store import kb_collab
from claire.store import themes as themes_store

ANN, BEN, CHO = 2, 3, 4
OTHER = {"summary": "Mars is a planet.", "key_claims": [], "entities": [{"name": "Mars", "type": "Concept", "aliases": [], "worldview": "real", "observations": ["A planet."]}], "relations": []}


def _number(world, account_id: int) -> str:  # noqa: F811
    return ids.format_public_id(world.manager.personal_kb_for(account_id).number)


@pytest.fixture
def theme(world):  # noqa: F811
    """The theme ``Places`` holds ``Cities`` (of ann), ``Towns`` (of cho), and the public personal knowledge base of ben."""
    towns = world.client.post("/kb", json={"label": "Towns", "knowledge_type": "real", "seed_entities": ["Seoul"]}, headers=world.cho).json()["knowledge_base"]
    members = (world.kb["id"], towns["id"], world.manager.personal_kb_for(BEN).id)
    conn = dbm.connect(world.settings.db_file)
    try:
        row = themes_store.create_theme(conn, label="Places", knowledge_type="real")
        for kb_id in members:
            themes_store.add_theme_member(conn, theme_id=row["id"], kb_id=kb_id, source="admin", pinned=True)
        conn.commit()
    finally:
        conn.close()
    return SimpleNamespace(id=row["id"], towns=towns, towns_base=f"/kb/{towns['number']}")


def _contribution_rows(world, kb_id: int) -> list[dict]:  # noqa: F811
    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        return kb_collab.list_contributions(conn, kb_id)
    finally:
        conn.close()


def test_e2e_curation_from_a_public_personal_knowledge_base_and_from_a_shared_one(world, theme, no_llm) -> None:  # noqa: F811
    client = world.client
    document = _personal_document(world.settings, world.manager, BEN, "Seoul and Busan are cities of Korea. " * 3, url="https://example.org/cities", extraction=EXTRACTION)
    ben_kb = world.manager.personal_kb_for(BEN).id
    # ann is the moderator of Cities: she curates the document from the public personal knowledge base of ben.
    made = client.post(f"{world.base}/curations", json={"source": _number(world, BEN), "documents": [document, "doc_missing"]}, headers=world.ann)
    assert made.status_code == 201, made.text
    first, second = made.json()["curations"]
    assert (first["contribution"]["state"], first["contribution"]["origin"], first["contribution"]["approved"]) == ("visible", "curation", True)
    assert first["contribution"]["contributor"]["display_name"] == "Ben" and second == {"document": "doc_missing", "error": "document_not_found"}
    assert no_llm == [] and _graph(world, world.kb["id"])[0].keys() == {"Korea", "Seoul", "Busan"}
    row = _contribution_rows(world, world.kb["id"])[0]
    # The credit is of the owner of the source; the curator is ann; the root is the document itself.
    assert (row["contributor_account_id"], row["curator_account_id"], row["approved_by_account_id"], row["source_kb_id"], row["root_kb_id"], row["root_document_id"]) == (BEN, ANN, ANN, ben_kb, ben_kb, document)
    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        assert [(r["action"], r["actor_account_id"]) for r in kb_collab.list_moderation_log(conn, world.kb["id"]) if r["action"] == "curate"] == [("curate", ANN)]
    finally:
        conn.close()
    # The same document again is a duplicate.
    again = client.post(f"{world.base}/curations", json={"source": _number(world, BEN), "documents": [document]}, headers=world.ann)
    assert again.status_code == 200 and again.json()["curations"][0]["error"] == "contribution_duplicate"

    # cho curates the copy from the shared knowledge base Cities into Towns: the credit and the root come from the contribution in Cities.
    copy_id = row["document_id"]
    into_towns = client.post(f"{theme.towns_base}/curations", json={"source": world.kb["number"], "documents": [copy_id]}, headers=world.cho)
    assert into_towns.status_code == 201, into_towns.text
    town_row = _contribution_rows(world, theme.towns["id"])[0]
    assert (town_row["origin"], town_row["contributor_account_id"], town_row["curator_account_id"], town_row["source_kb_id"], town_row["source_document_id"]) == ("curation", BEN, CHO, world.kb["id"], copy_id)
    assert (town_row["root_kb_id"], town_row["root_document_id"]) == (ben_kb, document)
    assert _graph(world, theme.towns["id"])[0].keys() == {"Korea", "Seoul", "Busan"} and no_llm == []


def test_curation_checks(world, theme) -> None:  # noqa: F811
    client = world.client
    document = _personal_document(world.settings, world.manager, BEN, "Seoul and Busan are cities of Korea. " * 3, extraction=EXTRACTION)
    body = {"source": _number(world, BEN), "documents": [document]}
    # A member is not a reviewer. A scope ``write`` never curates. An anonymous request gets 404.
    assert client.post(f"{world.base}/curations", json=body, headers=world.ben).status_code == 403
    assert client.post(f"{world.base}/curations", json=body, headers=world.bearer("ann", "write")).status_code == 403
    assert client.post(f"{world.base}/curations", json=body).status_code in (401, 404)
    assert client.post(f"{world.base}/curations", json={"source": _number(world, BEN), "documents": []}, headers=world.ann).status_code == 400
    assert client.post(f"{world.base}/curations", json={"source": "1", "documents": [document]}, headers=world.ann).json() == {"error": "source_not_found"}
    assert client.post(f"{world.base}/curations", json={"source": world.kb["number"], "documents": [document]}, headers=world.ann).json() == {"error": "source_invalid"}
    # A knowledge base that shares no theme with Cities is not a source.
    assert client.post(f"{world.base}/curations", json={"source": _number(world, CHO), "documents": [document]}, headers=world.ann).json() == {"error": "source_not_in_theme"}
    # A hidden document of the source is not there.
    conn = dbm.connect(world.settings.db_file)
    try:
        conn.execute("UPDATE documents SET hidden=1 WHERE id=?", (document,))
        conn.commit()
    finally:
        conn.close()
    hidden = client.post(f"{world.base}/curations", json=body, headers=world.ann)
    assert (hidden.status_code, hidden.json()["curations"]) == (200, [{"document": document, "error": "document_not_found"}])
    # A private personal knowledge base gives 404, the same as no knowledge base.
    world.manager.update_kb(world.manager.personal_kb_for(BEN).id, is_public=False)
    private = client.post(f"{world.base}/curations", json=body, headers=world.ann)
    assert (private.status_code, private.json()) == (404, {"error": "source_not_found"})
    assert _contribution_rows(world, world.kb["id"]) == []


def test_kb_fork_routes_are_retired(world) -> None:  # noqa: F811
    client = world.client
    for target in (f"{world.base}/forks", "/@ben/forks"):
        for headers in (world.cho, world.ben, world.ann):
            res = client.post(target, headers=headers)
            assert res.status_code in (404, 405), (target, res.status_code, res.text)
    assert client.post(f"{world.base}/forks").status_code in (404, 405)
    assert [kb.label for kb in world.manager.list_shared_kbs()] == ["Cities"]
