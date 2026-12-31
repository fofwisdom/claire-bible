import json
import os
from pathlib import Path
import subprocess
import sys
import pytest
from pydantic import ValidationError

from claire.api.agent import AgentOutput


def test_agent_output_schema_strictly_sealed():
    # extra="forbid" verification
    with pytest.raises(ValidationError):
        AgentOutput(
            status="success",
            exit_code=0,
            hallucinated_speculative_field="should fail",
        )

    # valid output
    out = AgentOutput(
        status="success",
        exit_code=0,
        data={"some_key": "some_val"},
    )
    assert out.status == "success"
    assert out.exit_code == 0
    assert out.data == {"some_key": "some_val"}


def test_cli_json_flag_returns_single_valid_json():
    # Run `claire repo --json` as a subprocess
    res = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "repo", "--json"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    # stdout should parse cleanly as AgentOutput
    parsed = json.loads(res.stdout)
    agent_out = AgentOutput.model_validate(parsed)
    assert agent_out.status == "success"
    assert agent_out.exit_code == 0
    # Human readable text should go to stderr
    assert "Repository :" in res.stderr
    assert "Source URL :" in res.stderr


def test_cli_queue_json_contains_data(tmp_path: Path):
    from claire.store import db as dbm

    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    res = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "queue", "--json"],
        env={**os.environ, "CLAIRE_DB_PATH": str(db_file)},
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    parsed = json.loads(res.stdout)
    agent_out = AgentOutput.model_validate(parsed)
    assert agent_out.status == "success"
    assert agent_out.exit_code == 0
    assert isinstance(agent_out.data, dict)
    assert "inbox" in agent_out.data


def test_cli_unified_audit(tmp_path: Path):
    from claire.store import db as dbm

    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    # Test unified audit --check all --json
    res = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "audit", "--check", "all", "--json"],
        env={**os.environ, "CLAIRE_DB_PATH": str(db_file)},
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    parsed = json.loads(res.stdout)
    agent_out = AgentOutput.model_validate(parsed)
    assert agent_out.status == "success"
    assert "graph" in agent_out.data
    assert "residuals" in agent_out.data


def test_cli_unified_reprocess_dry_run(tmp_path: Path):
    from claire.store import db as dbm

    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    # Test unified reprocess --dry-run --json
    res = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "reprocess", "--dry-run", "--json"],
        env={**os.environ, "CLAIRE_DB_PATH": str(db_file)},
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    parsed = json.loads(res.stdout)
    agent_out = AgentOutput.model_validate(parsed)
    assert agent_out.status == "success"
    assert "dry_run" in agent_out.data


def test_cli_auth_share_doc(tmp_path: Path):
    from claire.store import db as dbm

    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    row = conn.execute("SELECT id FROM documents LIMIT 1").fetchone()
    if row:
        doc_id = row[0]
    else:
        doc_id = "doc_ea88a62a"
        conn.execute(
            "INSERT OR IGNORE INTO documents (id, title, url, fetched_at) VALUES (?, ?, ?, ?)",
            (doc_id, "Test Doc", "https://example.com/test", 1000.0),
        )
        conn.commit()
    conn.close()

    sub_env = {**os.environ, "CLAIRE_DB_PATH": str(db_file)}

    # 1. Verify retired auth subcommand fails cleanly with exit code 2
    res_auth = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "auth", "--scope", "readonly", "--json"],
        env=sub_env,
        capture_output=True,
        text=True,
    )
    assert res_auth.returncode == 2

    # 2. Test share with valid document
    res = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "share", doc_id, "--json"],
        env=sub_env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    agent_out = AgentOutput.model_validate(json.loads(res.stdout))
    assert agent_out.status == "success"
    assert "share_token" in agent_out.data
    assert "share_url" in agent_out.data

    # 3. Test doc pin / unpin
    res = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "doc", doc_id, "--pin", "--json"],
        env=sub_env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    agent_out = AgentOutput.model_validate(json.loads(res.stdout))
    assert agent_out.status == "success"
    assert agent_out.data["pinned"] is True

    # restore unpin
    res = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "doc", doc_id, "--unpin", "--json"],
        env=sub_env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    agent_out = AgentOutput.model_validate(json.loads(res.stdout))
    assert agent_out.status == "success"
    assert agent_out.data["pinned"] is False


def test_cli_unrecognized_argument_fails():
    """알 수 없거나 오타가 발생한 옵션(-no-tombstone 등) 입력 시 즉시 2번 코드로 실패하고 중단되는지 검증."""
    res = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "purge", "-no-tombstone", "https://example.com/test"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 2
    assert "unrecognized arguments: -no-tombstone" in res.stderr
    assert "claire purge: [Dry-Run]" not in res.stdout


def test_cli_tbox_reconcile_dry_run_surface_aware_and_json_contract(tmp_path: Path):
    """Verify tbox-reconcile dry-run hints adapt to CLAIRE_EXECUTION_SURFACE without altering JSON output."""
    from claire.store import db as dbm

    db_file = tmp_path / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    base_env = {k: v for k, v in os.environ.items() if k != "CLAIRE_EXECUTION_SURFACE"}
    base_env["CLAIRE_DB_PATH"] = str(db_file)

    res_local = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "tbox-reconcile", "--migrate-legacy", "--dry-run"],
        env=base_env,
        capture_output=True,
        text=True,
    )
    assert res_local.returncode == 0
    assert "claire tbox-reconcile --migrate-legacy --apply" in res_local.stdout

    host_env = {**base_env, "CLAIRE_EXECUTION_SURFACE": "cb-manuscript-app"}
    res_host = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "tbox-reconcile", "--migrate-legacy", "--dry-run"],
        env=host_env,
        capture_output=True,
        text=True,
    )
    assert res_host.returncode == 0
    assert "./cb-manuscript app --advanced tbox-reconcile --migrate-legacy --apply" in res_host.stdout

    dev_env = {**base_env, "CLAIRE_EXECUTION_SURFACE": "cb-manuscript-dev-app"}
    res_dev = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "tbox-reconcile", "--migrate-legacy", "--dry-run"],
        env=dev_env,
        capture_output=True,
        text=True,
    )
    assert res_dev.returncode == 0
    assert "./cb-manuscript dev app --advanced tbox-reconcile --migrate-legacy --apply" in res_dev.stdout

    res_json = subprocess.run(
        [sys.executable, "-m", "claire_bible.cli", "tbox-reconcile", "--migrate-legacy", "--dry-run", "--json"],
        env=host_env,
        capture_output=True,
        text=True,
    )
    assert res_json.returncode == 0
    agent_out = AgentOutput.model_validate(json.loads(res_json.stdout))
    assert agent_out.status == "success"
    assert agent_out.exit_code == 0
    assert isinstance(agent_out.data, dict)
    assert agent_out.data["dry_run"] is True
    assert "cb-manuscript" not in res_json.stdout
    assert res_json.stderr == ""




