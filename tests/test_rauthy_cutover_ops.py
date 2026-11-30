"""Unit and integration tests for Phase RC2 Rauthy sidecar, Compose, edge header stripping, and Hiqlite backup/restore."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from claire.store import db as dbm
from ops import cb_manuscript as cb

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKER = shutil.which("docker")


def test_edge_nginx_locations_strip_internal_headers_and_keep_authorization():
    api_conf = (REPO_ROOT / "ops" / "edge" / "claire" / "api_location.conf").read_text(encoding="utf-8")
    fed_conf = (REPO_ROOT / "ops" / "edge" / "claire" / "federation_location.conf").read_text(encoding="utf-8")
    rauthy_conf = (REPO_ROOT / "ops" / "edge" / "rauthy_vhost.conf.example").read_text(encoding="utf-8")

    for conf in (api_conf, fed_conf, rauthy_conf):
        for header in ("X-Session", "X-User-Id", "X-Account-Id", "X-Remote-User", "X-Forwarded-User"):
            assert f'proxy_set_header {header} "";' in conf
        assert 'proxy_set_header Authorization "";' not in conf

    for conf in (api_conf, fed_conf):
        assert "proxy_cache" not in conf
    assert "proxy_no_cache 1;" in api_conf


@pytest.mark.skipif(DOCKER is None, reason="docker is not installed")
def test_compose_auth_profile_wires_rauthy_sidecar_for_prod_and_dev():
    assert DOCKER is not None
    env = {**os.environ, "CB_ENV_FILE": ".env.example", "CB_EDGE_APP_HOST": "claire.example.com"}
    for key in ("CB_DATA_DIR", "CB_UID", "CB_GID", "CB_API_BIND", "CB_API_PORT", "CB_FEDIFY_PORT", "CB_IMAGE_TAG", "CB_PROJECT_NAME", "CLAIRE_ENVIRONMENT", "CB_DEV_ENV_FILE", "CB_RAUTHY_PORT"):
        env.pop(key, None)

    prod_res = subprocess.run(
        [DOCKER, "compose", "--project-directory", str(REPO_ROOT), "--env-file", str(REPO_ROOT / ".env.example"), "--profile", "auth", "config", "--format", "json"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert prod_res.returncode == 0, prod_res.stderr[-4000:]
    prod_rauthy = json.loads(prod_res.stdout)["services"]["rauthy"]
    assert prod_rauthy["image"] == "ghcr.io/sebadob/rauthy:0.37.2"
    assert prod_rauthy["profiles"] == ["auth"]
    assert not prod_rauthy.get("ports")
    assert "env_file" not in prod_rauthy
    mounts = {vol["target"]: vol for vol in prod_rauthy["volumes"]}
    assert set(mounts) == {"/app/data", "/app/config"}
    assert mounts["/app/data"]["bind"]["create_host_path"] is False
    assert mounts["/app/config"]["bind"]["create_host_path"] is False
    assert mounts["/app/config"]["read_only"] is True

    dev_env = {**env, "CB_DEV_ENV_FILE": ".env.dev.example"}
    dev_res = subprocess.run(
        [DOCKER, "compose", "--project-directory", str(REPO_ROOT), "--env-file", str(REPO_ROOT / ".env.example"), "--env-file", str(REPO_ROOT / ".env.dev.example"), "-f", str(REPO_ROOT / "docker-compose.yml"), "-f", str(REPO_ROOT / "docker-compose.dev.yml"), "--profile", "auth", "config", "--format", "json"],
        cwd=REPO_ROOT,
        env=dev_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert dev_res.returncode == 0, dev_res.stderr[-4000:]
    dev_rauthy = json.loads(dev_res.stdout)["services"]["rauthy"]
    assert [(p["host_ip"], str(p["published"]), p["target"]) for p in dev_rauthy["ports"]] == [("127.0.0.1", "8081", 8080)]


def _write_minimal_runtime_layout(root: Path, *, rauthy: bool = True) -> cb.Runtime:
    root.mkdir(parents=True, exist_ok=True)
    ops_rauthy = root / "ops" / "rauthy"
    ops_rauthy.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "config.toml.template", ops_rauthy / "config.toml.template")
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "secrets.toml.template", ops_rauthy / "secrets.toml.template")

    schema_src = root / "src" / "claire" / "store" / "db.py"
    schema_src.parent.mkdir(parents=True, exist_ok=True)
    schema_src.write_text(f"SCHEMA_VERSION = {dbm.SCHEMA_VERSION}\nSCHEMA_LINEAGE = {dbm.SCHEMA_LINEAGE!r}\n", encoding="utf-8")

    env_lines = [
        "CLAIRE_ENVIRONMENT=development",
        "CB_PROJECT_NAME=claire-rauthy-test",
        "CB_WAIT_TIMEOUT=30",
        "CB_API_BIND=127.0.0.1",
        "CB_API_PORT=8766",
        "CB_DATA_DIR=./data",
        "CB_PLUGINS_DIR=./var/plugins",
        "CLAIRE_DB_PATH=data/claire.db",
        "CLAIRE_FQDN=127.0.0.1:8766",
        f"CB_RAUTHY={'1' if rauthy else '0'}",
        "CB_RAUTHY_PORT=8081",
        "",
    ]
    (root / ".env").write_text("\n".join(env_lines), encoding="utf-8")
    (root / ".env.dev").write_text("CLAIRE_ENVIRONMENT=development\n", encoding="utf-8")
    (root / "docker-compose.yml").write_text("services:\n  api:\n    image: test\n", encoding="utf-8")
    (root / "docker-compose.dev.yml").write_text("services:\n  api: {}\n", encoding="utf-8")
    (root / "var" / "plugins").mkdir(parents=True, exist_ok=True)
    return cb.load_runtime(cb.Layout(root), legacy_dev=True)


def test_prepare_rauthy_mounts_and_hiqlite_backup_restore_round_trip(tmp_path: Path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)

    runtime = _write_minimal_runtime_layout(tmp_path, rauthy=True)
    assert runtime.rauthy_enabled is True
    assert "--profile" in runtime.compose_argv("up") and "auth" in runtime.compose_argv("up")

    rauthy_data = cb._prepare_rauthy_mounts(runtime)
    rauthy_auth = tmp_path / "data" / "auth" / "rauthy"
    assert (rauthy_data.stat().st_mode & 0o777) == 0o700
    assert (rauthy_auth.stat().st_mode & 0o777) == 0o700
    assert ((rauthy_auth / "secrets.toml").stat().st_mode & 0o777) == 0o600
    assert ((rauthy_auth / "config.toml").stat().st_mode & 0o777) == 0o600
    assert ((rauthy_auth / "bootstrap" / "api_keys.json").stat().st_mode & 0o777) == 0o600
    assert ((rauthy_auth / "admin_bootstrap.json").stat().st_mode & 0o777) == 0o600

    # Initialize Claire DB + sample Rauthy Hiqlite DB.
    storage = cb.resolve_storage(runtime)
    conn = dbm.connect(storage.database)
    dbm.init_db(conn)
    conn.close()

    hiqlite_dir = rauthy_data / "state_machine"
    hiqlite_dir.mkdir(parents=True, exist_ok=True)
    hiqlite_db = hiqlite_dir / "hiqlite.db"
    h_conn = sqlite3.connect(str(hiqlite_db))
    h_conn.execute("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL)")
    h_conn.execute("INSERT INTO users (id, email) VALUES ('u1', 'alice@example.test')")
    h_conn.commit()
    h_conn.close()

    staging = tmp_path / "backup-staging"
    manifest = cb._build_backup_staging(runtime, storage, ("data", "plugins"), staging, "cb-20261130-090000")
    rauthy_meta = manifest.get("rauthy")
    assert isinstance(rauthy_meta, dict)
    assert rauthy_meta["snapshot"] == "rauthy/hiqlite-backup.sqlite"
    entries_raw = manifest.get("entries")
    assert isinstance(entries_raw, list)
    entry_paths = {item["path"] for item in entries_raw if isinstance(item, dict)}
    assert "data/rauthy/hiqlite-backup.sqlite" in entry_paths
    assert not any(path.startswith("data/auth/rauthy") for path in entry_paths)

    # Restore staging places verified snapshot into data/rauthy/restore/ and clears stale Raft logs.
    stale_log = rauthy_data / "logs" / "raft.log"
    stale_log.parent.mkdir(parents=True, exist_ok=True)
    stale_log.write_text("stale", encoding="utf-8")
    staged_restore = cb._restore_rauthy_hiqlite(staging, manifest, storage)
    assert staged_restore is not None and staged_restore.is_file()
    assert not stale_log.exists()
    with sqlite3.connect(str(staged_restore)) as restored_conn:
        row = restored_conn.execute("SELECT email FROM users WHERE id = 'u1'").fetchone()
        assert row == ("alice@example.test",)

    # Tampered snapshot hash fails fail-closed.
    bad_manifest = json.loads(json.dumps(manifest))
    bad_manifest["rauthy"]["sha256"] = "0" * 64
    with pytest.raises(cb.ManuscriptError, match="hash verification failed"):
        cb._restore_rauthy_hiqlite(staging, bad_manifest, storage)

    # Corrupt Hiqlite DB is rejected during snapshot backup.
    hiqlite_dir.mkdir(parents=True, exist_ok=True)
    hiqlite_db.write_bytes(b"not-a-sqlite-file")
    with pytest.raises(cb.ManuscriptError):
        cb._build_backup_staging(runtime, storage, ("data",), tmp_path / "bad-staging", "cb-20261130-090001")
