"""No write transaction of ``claire.db`` stays open across a provider call (interface between the store and the provider).

SQLite has one writer. A provider call can wait for a long time (network, the call throttle of a credential, a retry). When a connection calls the provider with an open write transaction, each other writer of the database waits for that call. Thus the ingest, the merge job of a contribution, and a revision commit their writes before each provider call.

The check: each call of the mock provider tries ``BEGIN IMMEDIATE`` on a second connection with no wait. A failure means that a connection has the write lock during the provider call.
"""

from __future__ import annotations

import functools
import json
import sqlite3

import pytest

from tests.kb_paths import seed
from tests.test_contributions import EXTRACTION, _contribute, _new_version, _personal_document, world  # noqa: F401 (fixture)

from claire.extract import provider as provider_module
from claire.store import db as dbm

PROVIDER_CALLS = ("extract", "embed", "judge_same_entity", "judge_relationship", "summarize_document", "render_detail", "render_document_detail")


@pytest.fixture
def provider_calls(world, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:  # noqa: F811
    """Each call of the mock provider as (function, True when the write lock of ``claire.db`` was not free during the call)."""
    calls: list[tuple[str, bool]] = []

    def _probe(name: str, original):
        @functools.wraps(original)  # the pipeline reads the signature of the provider functions
        def _call(self, *args, **kwargs):
            probe = sqlite3.connect(str(world.settings.db_file), timeout=0)
            try:
                try:
                    probe.execute("BEGIN IMMEDIATE")
                    probe.execute("ROLLBACK")
                    locked = False
                except sqlite3.OperationalError:
                    locked = True
            finally:
                probe.close()
            calls.append((name, locked))
            return original(self, *args, **kwargs)

        return _call

    for name in PROVIDER_CALLS:
        if hasattr(provider_module.MockProvider, name):
            monkeypatch.setattr(provider_module.MockProvider, name, _probe(name, getattr(provider_module.MockProvider, name)))
    return calls


def _with_lock(calls: list[tuple[str, bool]]) -> list[str]:
    return sorted({name for name, locked in calls if locked})


def _give_images_list(world, document_id: str) -> None:  # noqa: F811
    """The web fetcher gives each web document ``meta["images"]`` (a list, also an empty one). ``copy_document_files`` then writes the meta of the copy."""
    conn = dbm.connect(world.settings.db_file)
    try:
        meta = json.loads(conn.execute("SELECT meta FROM documents WHERE id=?", (document_id,)).fetchone()[0] or "{}")
        meta["images"] = []
        conn.execute("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta), document_id))
        conn.commit()
    finally:
        conn.close()


def test_e2e_ingest_calls_the_provider_without_the_write_lock(world, provider_calls) -> None:  # noqa: F811
    # The second document has entities of the first one: the ingest embeds, judges, and merges.
    for text in ("Seoul and Busan are cities of Korea. Seoul is the capital of Korea. " * 3, "Busan is a port city of Korea. Incheon is a city near Seoul. " * 3):
        report = seed(world.settings, 0, text)
        assert report.error is None, report.error
    names = {name for name, _ in provider_calls}
    assert {"extract", "render_detail", "embed"} <= names, names
    assert _with_lock(provider_calls) == []


def test_e2e_merge_job_and_revision_call_the_provider_without_the_write_lock(world, provider_calls) -> None:  # noqa: F811
    personal = world.manager.personal_kb_for(3)
    document = _personal_document(world.settings, world.manager, 3, "Seoul and Busan are cities of Korea. " * 3, url="https://example.org/cities", extraction=EXTRACTION)
    _give_images_list(world, document)
    provider_calls.clear()

    # The merge job of a direct contribution: one embedding for each entity of the extraction.
    made = _contribute(world, world.ben, document)
    assert made.status_code == 201, made.text
    assert made.json()["contribution"]["state"] == "visible"
    assert [name for name, _ in provider_calls] == ["embed"] * 3
    assert _with_lock(provider_calls) == []
    provider_calls.clear()

    # A revision: the new version of the root document has a new entity, which the merge job of the revision embeds.
    revised = {**EXTRACTION, "entities": [EXTRACTION["entities"][0], {"name": "Incheon", "type": "Concept", "aliases": [], "worldview": "real", "observations": ["A port city."]}], "relations": [{"source": "Incheon", "target": "Korea", "type": "part_of", "worldview": "real"}]}
    _new_version(world, document, personal.id, "The second version of a page about the cities of Korea. " * 3, revised)
    conn = dbm.connect_existing(world.settings.db_file, readonly=True)
    try:
        assert [r[0] for r in conn.execute("SELECT state FROM kb_contribution_revisions")] == ["done"]
    finally:
        conn.close()
    assert "embed" in {name for name, _ in provider_calls}
    assert _with_lock(provider_calls) == []
