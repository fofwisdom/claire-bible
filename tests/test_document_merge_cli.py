"""CLI tests for Wave 2 DM5/DM7 `claire doc-merge` commands and retired `dedup-*` commands."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from claire import cli
from claire.core.config import ProviderUnavailableError, get_settings
from claire.ontology.base import Document
from claire.store import db as dbm, document_merge as dm_store


@pytest.fixture
def cli_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True)
    db_file = data_dir / "claire.db"
    monkeypatch.setenv("CLAIRE_DB_PATH", str(db_file))
    monkeypatch.setenv("CLAIRE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("CLAIRE_PROVIDER", "mock")
    monkeypatch.setenv("CLAIRE_ENVIRONMENT", "development")
    get_settings.cache_clear()

    conn = dbm.connect(db_file)
    try:
        dbm.init_db(conn)
        dbm.insert_document(conn, Document(id="doc_c1", url="https://example.org/1", title="Doc 1", raw_text="First doc text.", fetched_at=1.0, content_hash="h1"), kb_id=0)
        dbm.insert_document(conn, Document(id="doc_c2", url="https://example.org/2", title="Doc 2", raw_text="Second doc text.", fetched_at=2.0, content_hash="h2"), kb_id=0)
        cand_id = dm_store.create_candidate(conn, kb_id=0, member_ids=["doc_c1", "doc_c2"], signals={"kind": "duplicate", "signals": ["minhash"]})
        assert cand_id is not None
        prop_id = dm_store.create_proposal(
            conn,
            kb_id=0,
            candidate_id=cand_id,
            kind="duplicate",
            member_ids=["doc_c1", "doc_c2"],
            member_content_hashes={"doc_c1": "h1", "doc_c2": "h2"},
            judgement={"relation": "duplicate", "confidence": 0.9, "rationale": "Same article", "evidence": []},
            provider="mock",
            model="mock-v1",
            prompt_version="dm-v1",
        )
        dm_store.set_candidate_status(conn, cand_id, "judged", expect="open")
        dm_store.apply_merge(conn, proposal_id=prop_id, actor_account_id=1)
        # Add two eligible open candidates (one open-merge expansion and one unmerged pair) for dry-run sweep counting.
        dbm.insert_document(conn, Document(id="doc_c3", url="https://example.org/3", title="Doc 3", raw_text="Third doc text.", fetched_at=3.0, content_hash="h3"), kb_id=0)
        dbm.insert_document(conn, Document(id="doc_c4", url="https://example.org/4", title="Doc 4", raw_text="Fourth doc text.", fetched_at=4.0, content_hash="h4"), kb_id=0)
        dbm.insert_document(conn, Document(id="doc_c5", url="https://example.org/5", title="Doc 5", raw_text="Fifth doc text.", fetched_at=5.0, content_hash="h5"), kb_id=0)
        dm_store.create_candidate(conn, kb_id=0, member_ids=["doc_c1", "doc_c2", "doc_c3"], signals={"kind": "duplicate", "signals": ["title_author"]})
        dm_store.create_candidate(conn, kb_id=0, member_ids=["doc_c4", "doc_c5"], signals={"kind": "duplicate", "signals": ["minhash"]})
        conn.commit()
    finally:
        conn.close()
    return db_file


def test_doc_merge_parser_excludes_verdicts_splits_and_retired_dedup() -> None:
    parser = cli.build_parser()
    cmd_action = next(a for a in parser._actions if a.dest == "cmd")
    choices = cmd_action.choices
    assert isinstance(choices, dict)
    assert "doc-merge" in choices
    assert "dedup-scan" not in choices
    assert "dedup-merge" not in choices

    dm_parser = choices["doc-merge"]
    dm_sub = next(a for a in dm_parser._actions if a.dest == "dm_action")
    dm_choices = dm_sub.choices
    assert isinstance(dm_choices, dict)
    assert set(dm_choices) == {"candidates", "sweep", "proposals", "merges"}


def test_doc_merge_candidates_proposals_merges_and_dry_run_sweep_json(cli_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    del cli_db
    assert cli.main(["doc-merge", "candidates", "--json"]) == 0
    cand_out = json.loads(capsys.readouterr().out)
    assert cand_out["status"] == "success" and cand_out["exit_code"] == 0
    assert len(cand_out["data"]["candidates"]) == 2

    assert cli.main(["doc-merge", "proposals", "--status", "applied", "--json"]) == 0
    prop_out = json.loads(capsys.readouterr().out)
    assert prop_out["status"] == "success"
    assert len(prop_out["data"]["proposals"]) == 1

    assert cli.main(["doc-merge", "merges", "--state", "open", "--json"]) == 0
    merge_out = json.loads(capsys.readouterr().out)
    assert merge_out["status"] == "success"
    assert len(merge_out["data"]["merges"]) == 1

    assert cli.main(["doc-merge", "sweep", "--dry-run", "--json"]) == 0
    sweep_out = json.loads(capsys.readouterr().out)
    assert sweep_out["status"] == "success" and sweep_out["exit_code"] == 0
    assert sweep_out["data"]["dry_run"] is True
    assert sweep_out["data"]["open_candidates"] == 2
    assert sweep_out["data"]["estimated_calls"] == 2


def test_doc_merge_cli_exit_codes_and_sweep_errors(tmp_path: Path, cli_db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    del cli_db
    # Invalid limit -> exit code 2 in --json mode.
    assert cli.main(["doc-merge", "candidates", "--limit", "-1", "--json"]) == 2
    bad_out = json.loads(capsys.readouterr().out)
    assert bad_out["status"] == "error" and bad_out["exit_code"] == 2

    # Missing database -> exit code 4 in --json mode.
    monkeypatch.setenv("CLAIRE_DB_PATH", str(tmp_path / "missing.db"))
    get_settings.cache_clear()
    assert cli.main(["doc-merge", "merges", "--json"]) == 4
    missing_out = json.loads(capsys.readouterr().out)
    assert missing_out["status"] == "error" and missing_out["exit_code"] == 4

    # ProviderUnavailableError (RuntimeError) during sweep -> exit code 4 in --json mode.
    monkeypatch.setenv("CLAIRE_DB_PATH", str(tmp_path / "data" / "claire.db"))
    get_settings.cache_clear()
    stub_sweep: Any = ModuleType("claire.extract.document_merge_sweep")

    def _fail_unavail(*_a: Any, **_kw: Any) -> Any:
        raise ProviderUnavailableError("server key missing")

    stub_sweep.run_sweep = _fail_unavail
    monkeypatch.setitem(sys.modules, "claire.extract.document_merge_sweep", stub_sweep)
    assert cli.main(["doc-merge", "sweep", "--yes", "--json"]) == 4
    unavail_out = json.loads(capsys.readouterr().out)
    assert unavail_out["status"] == "error" and unavail_out["exit_code"] == 4
    assert "server key missing" in unavail_out["error"]

    # Unexpected internal error -> exit code 5 in --json mode.
    def _fail_internal(*_a: Any, **_kw: Any) -> Any:
        raise OSError("unexpected sweep failure")

    stub_sweep.run_sweep = _fail_internal
    assert cli.main(["doc-merge", "sweep", "--yes", "--json"]) == 5
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["status"] == "error" and err_out["exit_code"] == 5
    assert "OSError" in err_out["error"]
