"""Unit and integration tests for Phase RC2 Rauthy sidecar, Compose, edge header stripping, and Hiqlite backup/restore."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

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
def test_compose_wires_always_on_rauthy_sidecar_for_prod_and_dev():
    assert DOCKER is not None
    env = {**os.environ, "CB_ENV_FILE": ".env.example", "CB_EDGE_APP_HOST": "claire.example.com"}
    for key in ("CB_DATA_DIR", "CB_UID", "CB_GID", "CB_API_BIND", "CB_API_PORT", "CB_FEDIFY_PORT", "CB_IMAGE_TAG", "CB_PROJECT_NAME", "CLAIRE_ENVIRONMENT", "CB_DEV_ENV_FILE", "CB_RAUTHY_PORT"):
        env.pop(key, None)

    prod_res = subprocess.run(
        [DOCKER, "compose", "--project-directory", str(REPO_ROOT), "--env-file", str(REPO_ROOT / ".env.example"), "config", "--format", "json"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert prod_res.returncode == 0, prod_res.stderr[-4000:]
    prod_rauthy = json.loads(prod_res.stdout)["services"]["rauthy"]
    assert prod_rauthy["image"] == "ghcr.io/sebadob/rauthy:0.37.2"
    assert "profiles" not in prod_rauthy
    assert not prod_rauthy.get("ports")
    assert "env_file" not in prod_rauthy
    mounts = {vol["target"]: vol for vol in prod_rauthy["volumes"]}
    # /app/logs: the rauthy subdirectory of the log directory (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8).
    assert set(mounts) == {"/app/data", "/app/config", "/app/logs"}
    assert mounts["/app/data"]["bind"]["create_host_path"] is False
    assert mounts["/app/config"]["bind"]["create_host_path"] is False
    assert mounts["/app/config"]["read_only"] is True
    assert mounts["/app/logs"]["bind"]["create_host_path"] is False
    assert mounts["/app/logs"]["source"].endswith("/var/log/rauthy")
    assert prod_rauthy["environment"]["TZ"] == "UTC"

    dev_env = {**env, "CB_DEV_ENV_FILE": ".env.dev.example"}
    dev_res = subprocess.run(
        [DOCKER, "compose", "--project-directory", str(REPO_ROOT), "--env-file", str(REPO_ROOT / ".env.example"), "--env-file", str(REPO_ROOT / ".env.dev.example"), "-f", str(REPO_ROOT / "docker-compose.yml"), "-f", str(REPO_ROOT / "docker-compose.dev.yml"), "config", "--format", "json"],
        cwd=REPO_ROOT,
        env=dev_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert dev_res.returncode == 0, dev_res.stderr[-4000:]
    dev_rauthy = json.loads(dev_res.stdout)["services"]["rauthy"]
    assert "profiles" not in dev_rauthy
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
        "CB_LOG_DIR=./var/log",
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

    # Legacy CB_RAUTHY=0 in .env is tolerated and Rauthy remains always-on without Compose profiles.
    runtime = _write_minimal_runtime_layout(tmp_path, rauthy=False)
    assert runtime.rauthy_enabled is True
    assert "--profile" not in runtime.compose_argv("up")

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


def test_bootstrap_rauthy_oidc_is_idempotent_and_updates_env(tmp_path: Path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from claire.accounts import rauthy_ops
    from claire.store import auth_db
    from claire.store.secrets import get_secret_service

    state: dict[str, Any] = {
        "scopes": [{"name": "openid"}, {"name": "email"}, {"name": "profile"}, {"name": "groups"}],
        "groups": [{"name": "user"}],
        "users": [{"id": "usr-admin", "email": "owner@example.test", "given_name": "Claire", "family_name": "Owner", "language": "en", "roles": ["user"], "groups": ["user"], "enabled": True, "email_verified": True}],
        "clients": [],
        "secret": None,
        "secret_rotations": 0,
        "client_puts": 0,
        "password_policy": None,
        "themes": {},
        "logos": {},
    }

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, code: int, payload: object) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _raw_body(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0") or "0")
            return self.rfile.read(length) if length else b""

        def _body(self) -> dict[str, object]:
            raw = self._raw_body()
            return json.loads(raw.decode("utf-8")) if raw else {}

        def do_GET(self) -> None:
            if self.path == "/auth/v1/.well-known/openid-configuration":
                self._send(200, {"issuer": f"http://127.0.0.1:{server.server_port}/auth/v1"})
                return
            assert self.headers.get("Authorization") == "API-Key claire-ops$boot-secret-123"
            if self.path == "/auth/v1/scopes":
                self._send(200, state["scopes"])
            elif self.path == "/auth/v1/groups":
                self._send(200, state["groups"])
            elif self.path == "/auth/v1/users":
                self._send(200, state["users"])
            elif self.path == "/auth/v1/users/usr-admin":
                self._send(200, state["users"][0])
            elif self.path == "/auth/v1/clients":
                self._send(200, state["clients"])
            elif self.path == "/auth/v1/clients/claire/secret":
                if state["secret"] is None:
                    self._send(404, {"error": "not_found"})
                else:
                    self._send(200, {"id": "claire", "confidential": True, "secret": state["secret"]})
            elif self.path == "/auth/v1/password_policy":
                self._send(200, state["password_policy"] or {"length_min": 14, "length_max": 128})
            else:
                self._send(404, {"error": "unknown"})

        def do_POST(self) -> None:
            assert self.headers.get("Authorization") == "API-Key claire-ops$boot-secret-123"
            body = self._body()
            if self.path == "/auth/v1/scopes":
                cast_scopes = state["scopes"]
                assert isinstance(cast_scopes, list)
                cast_scopes.append({"name": body["scope"]})
                self._send(201, {"name": body["scope"]})
            elif self.path == "/auth/v1/groups":
                cast_groups = state["groups"]
                assert isinstance(cast_groups, list)
                cast_groups.append({"name": body["group"]})
                self._send(201, {"name": body["group"]})
            elif self.path == "/auth/v1/clients":
                cast_clients = state["clients"]
                assert isinstance(cast_clients, list)
                cast_clients.append({"id": body["id"], "name": body["name"], "confidential": body["confidential"]})
                self._send(201, body)
            elif self.path == "/auth/v1/theme":
                state["themes"][str(body.get("client_id"))] = body
                self._send(200, body)
            else:
                self._send(404, {"error": "unknown"})

        def do_PUT(self) -> None:
            assert self.headers.get("Authorization") == "API-Key claire-ops$boot-secret-123"
            if self.path.startswith("/auth/v1/clients/") and (self.path.endswith("/logo") or self.path.endswith("/favicon")):
                raw = self._raw_body()
                state["logos"][self.path] = len(raw)
                self._send(200, {"ok": True})
                return
            body = self._body()
            if self.path == "/auth/v1/users/usr-admin":
                cast_users = state["users"]
                assert isinstance(cast_users, list)
                cast_users[0] = {"id": "usr-admin", **body}
                self._send(200, cast_users[0])
            elif self.path == "/auth/v1/clients/claire":
                state["client_puts"] = int(state["client_puts"]) + 1  # type: ignore[arg-type]
                self._send(200, body)
            elif self.path == "/auth/v1/clients/claire/secret":
                count = int(state["secret_rotations"]) + 1  # type: ignore[arg-type]
                state["secret_rotations"] = count
                state["secret"] = f"rauthy-client-secret-{count}"
                self._send(200, {"id": "claire", "confidential": True, "secret": state["secret"]})
            elif self.path == "/auth/v1/password_policy":
                state["password_policy"] = body
                self._send(200, body)
            elif self.path.startswith("/auth/v1/theme/"):
                cid = self.path.rsplit("/", 1)[-1]
                state["themes"][cid] = body
                self._send(200, body)
            else:
                self._send(404, {"error": "unknown"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        data_dir = tmp_path / "data"
        rauthy_auth = data_dir / "auth" / "rauthy"
        rauthy_auth.mkdir(parents=True, exist_ok=True)
        rauthy_url = f"http://127.0.0.1:{server.server_port}"
        (rauthy_auth / "admin_bootstrap.json").write_text(
            json.dumps({"admin_email": "owner@example.test", "api_key_name": "claire-ops", "api_key_secret": "boot-secret-123", "pub_url": rauthy_url}),
            encoding="utf-8",
        )
        env_file = tmp_path / ".env"
        env_file.write_text("# Keep comment\nCLAIRE_ENVIRONMENT=production\nCLAIRE_OAUTH_ISSUER=http://old.invalid\n", encoding="utf-8")

        first = rauthy_ops.bootstrap_rauthy_oidc(
            data_dir=data_dir,
            rauthy_url=rauthy_url,
            public_url="https://claire.example.test",
            wait_seconds=3,
            write_env=env_file,
        )
        assert first["issuer"] == f"{rauthy_url}/auth/v1"
        assert first["admin_email"] == "owner@example.test"
        assert state["secret_rotations"] == 1
        assert {s["name"] for s in state["scopes"]} >= {"offline_access", "readonly", "write"}  # type: ignore[index]
        assert "claire-admins" in state["users"][0]["groups"]  # type: ignore[index]

        second = rauthy_ops.bootstrap_rauthy_oidc(
            data_dir=data_dir,
            rauthy_url=rauthy_url,
            public_url="https://claire.example.test",
            write_env=env_file,
        )
        assert second["issuer"] == first["issuer"]
        assert state["secret_rotations"] == 1

        rotated = rauthy_ops.bootstrap_rauthy_oidc(
            data_dir=data_dir,
            rauthy_url=rauthy_url,
            public_url="https://claire.example.test",
            rotate_secret=True,
        )
        assert rotated["client_id"] == "claire"
        assert state["secret_rotations"] == 2

        providers = auth_db.load_idp_providers(data_dir)
        assert [p.id for p in providers] == ["rauthy"]
        assert providers[0].issuer == f"{rauthy_url}/auth/v1"
        conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            stored_secret = auth_db.get_idp_client_secret(conn, "rauthy", secret_service=get_secret_service(data_dir / "auth" / "master.key", reload=True))
            assert stored_secret == "rauthy-client-secret-2"
        finally:
            conn.close()

        env_text = env_file.read_text(encoding="utf-8")
        assert "# Keep comment" in env_text
        assert "CLAIRE_AUTH_OIDC_ONLY=1" in env_text
        assert f"CLAIRE_OAUTH_ISSUER={rauthy_url}/auth/v1" in env_text
        assert "CLAIRE_ADMIN_BOOTSTRAP_CLAIM=groups" in env_text
        assert "CLAIRE_ADMIN_BOOTSTRAP_GROUP=claire-admins" in env_text
    finally:
        server.shutdown()
        server.server_close()


def test_reconcile_legacy_rauthy_config_inserts_trusted_proxies_and_fixes_scheme_and_port(tmp_path: Path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)

    ops_rauthy = tmp_path / "ops" / "rauthy"
    ops_rauthy.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "config.toml.template", ops_rauthy / "config.toml.template")
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "secrets.toml.template", ops_rauthy / "secrets.toml.template")
    (tmp_path / "docker-compose.yml").write_text("services:\n  api:\n    image: test\n", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "CLAIRE_ENVIRONMENT=production\nCB_API_BIND=127.0.0.1\nCB_API_PORT=8765\nCB_LOG_DIR=./var/log\nCLAIRE_FQDN=claire.test\n",
        encoding="utf-8",
    )

    runtime = cb.load_runtime(cb.Layout(tmp_path))
    rauthy_auth = tmp_path / "data" / "auth" / "rauthy"
    rauthy_auth.mkdir(parents=True, exist_ok=True)
    legacy_config = rauthy_auth / "config.toml"
    legacy_config.write_text(
        "[ephemeral_clients]\nallowed_scopes = ['openid']\nallowed_resources = ['https://old.test/mcp']\n\n[server]\nlisten_address = '0.0.0.0'\nport_http = 8080\nscheme = 'https'\npub_url = 'auth.claire.test'\nproxy_mode = true\nswagger_ui_enable = false\n\n[webauthn]\nrp_id = 'auth.claire.test'\nrp_origin = 'https://auth.claire.test'\n",
        encoding="utf-8",
    )

    _rauthy_dir, changed = cb._reconcile_and_prepare_rauthy_mounts(runtime)
    assert changed is True
    text = legacy_config.read_text(encoding="utf-8")
    assert "scheme = 'http'\n" in text
    assert "trusted_proxies = ['10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8']\n" in text
    assert "rp_origin = 'https://auth.claire.test:443'\n" in text
    assert text.index("trusted_proxies =") < text.index("[webauthn]")

    _rauthy_dir2, changed2 = cb._reconcile_and_prepare_rauthy_mounts(runtime)
    assert changed2 is False


def test_align_host_ownership_chowns_rauthy_files_when_running_as_root(tmp_path: Path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)

    ops_rauthy = tmp_path / "ops" / "rauthy"
    ops_rauthy.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "config.toml.template", ops_rauthy / "config.toml.template")
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "secrets.toml.template", ops_rauthy / "secrets.toml.template")
    (tmp_path / "docker-compose.yml").write_text("services:\n  api:\n    image: test\n", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "CLAIRE_ENVIRONMENT=production\nCB_API_BIND=127.0.0.1\nCB_API_PORT=8765\nCB_LOG_DIR=./var/log\nCLAIRE_FQDN=claire.test\nCB_UID=1001\nCB_GID=1002\n",
        encoding="utf-8",
    )

    chowned: list[tuple[Path, int, int]] = []
    monkeypatch.setattr(cb.os, "geteuid", lambda: 0)
    monkeypatch.setattr(cb.os, "chown", lambda path, uid, gid: chowned.append((Path(path), uid, gid)))

    runtime = cb.load_runtime(cb.Layout(tmp_path))
    cb._prepare_rauthy_mounts(runtime)
    chowned_map = {p: (u, g) for p, u, g in chowned}
    assert chowned_map[tmp_path / "data" / "auth" / "rauthy" / "config.toml"] == (1001, 1002)
    assert chowned_map[tmp_path / "data" / "auth" / "rauthy" / "secrets.toml"] == (1001, 1002)
    assert chowned_map[tmp_path / "data" / "rauthy"] == (1001, 1002)


def test_auth_cutover_recreates_rauthy_on_reconcile_and_reports_diagnostics_on_failure(tmp_path: Path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)

    ops_rauthy = tmp_path / "ops" / "rauthy"
    ops_rauthy.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "config.toml.template", ops_rauthy / "config.toml.template")
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "secrets.toml.template", ops_rauthy / "secrets.toml.template")
    (tmp_path / "docker-compose.yml").write_text("services:\n  api:\n    image: test\n", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "CLAIRE_ENVIRONMENT=production\nCB_API_BIND=127.0.0.1\nCB_API_PORT=8765\nCB_LOG_DIR=./var/log\nCLAIRE_FQDN=claire.test\n",
        encoding="utf-8",
    )

    calls: list[tuple[str, ...]] = []

    def fake_run(argv, **_kwargs):
        cmd = tuple(str(x) for x in argv)
        calls.append(cmd)
        if "internal-auth-cutover" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout='{"error": "Rauthy discovery failed"}', stderr="")
        if "ps" in cmd and "rauthy" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="NAME  STATUS\nrauthy  Restarting (139)", stderr="")
        if "logs" in cmd and "rauthy" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="panicked at rauthy_config.rs", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cb, "_verify_public_oidc_discovery", lambda _issuer: None)
    monkeypatch.setattr(cb.subprocess, "run", fake_run)
    runtime = cb.load_runtime(cb.Layout(tmp_path))
    with pytest.raises(cb.ManuscriptError) as exc_info:
        cb.command_auth_cutover(runtime)

    msg = str(exc_info.value)
    assert "Rauthy discovery failed" in msg
    assert "Restarting (139)" in msg
    assert "panicked at rauthy_config.rs" in msg
    assert "./cb-manuscript logs --tail 50 rauthy" in msg
    assert any("up" in c and "--force-recreate" in c and "rauthy" in c for c in calls)


def test_rauthy_admin_edge_gate_and_hide_admin_button_templates(tmp_path: Path, monkeypatch):
    import re
    import tomllib

    edge_template = (REPO_ROOT / "ops" / "edge" / "templates" / "edge.conf.template").read_text(encoding="utf-8")
    assert "$claire_rauthy_path_kind" in edge_template
    assert "$claire_rauthy_route" in edge_template
    assert '~^/_claire_gate/check$ "gate_check";' in edge_template
    assert "location = /_claire_gate/check {" in edge_template
    assert "proxy_pass http://claire_api/_claire_gate/check;" in edge_template
    assert "proxy_method GET;" in edge_template
    assert 'proxy_set_header Origin "";' in edge_template
    assert 'proxy_set_header Authorization "";' in edge_template
    assert "location @rauthy_gate_enter {" in edge_template
    assert "location @rauthy_admin {" in edge_template
    assert "recursive_error_pages on;" in edge_template
    # The auth_request subrequest shares the cached variables of the main request: the two route maps must be volatile (tests/test_edge_rauthy_gate_nginx.py runs the real Nginx).
    assert edge_template.count("    volatile;\n") == 2
    assert "auth_request /_claire_gate/check;" in edge_template
    assert "error_page 401 403 =404 @rauthy_gate_denied;" in edge_template
    assert "location @rauthy_gate_denied {\n        return 404;" in edge_template

    rauthy_tpl = (REPO_ROOT / "ops" / "rauthy" / "config.toml.template").read_text(encoding="utf-8")
    tpl_sanitized = re.sub(r"@([A-Z0-9_]+)@", "true", rauthy_tpl)
    tpl_parsed = tomllib.loads(tpl_sanitized)
    assert tpl_parsed["access"]["admin_button_hide"] is True
    assert "admin_button_hide" not in tpl_parsed["server"]

    for key in list(os.environ):
        if key.startswith(("CLAIRE_", "CB_")):
            monkeypatch.delenv(key, raising=False)
    ops_rauthy = tmp_path / "ops" / "rauthy"
    ops_rauthy.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "config.toml.template", ops_rauthy / "config.toml.template")
    shutil.copy2(REPO_ROOT / "ops" / "rauthy" / "secrets.toml.template", ops_rauthy / "secrets.toml.template")
    (tmp_path / "docker-compose.yml").write_text("services:\n  api:\n    image: test\n", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "CLAIRE_ENVIRONMENT=production\nCB_API_BIND=127.0.0.1\nCB_API_PORT=8765\nCB_LOG_DIR=./var/log\nCLAIRE_FQDN=claire.test\n",
        encoding="utf-8",
    )
    existing_cfg = tmp_path / "data" / "auth" / "rauthy" / "config.toml"
    existing_cfg.parent.mkdir(parents=True, exist_ok=True)
    existing_cfg.write_text("[access]\nuserinfo_strict = true\n\n[server]\nadmin_button_hide = true\n", encoding="utf-8")
    runtime = cb.load_runtime(cb.Layout(tmp_path))
    cb._prepare_rauthy_mounts(runtime)
    parsed_with_access = tomllib.loads(existing_cfg.read_text(encoding="utf-8"))
    assert "admin_button_hide" not in parsed_with_access["server"]
    assert parsed_with_access["access"]["admin_button_hide"] is True

    # Also heals legacy files that lacked [access] while removing misplaced [server].admin_button_hide.
    existing_cfg.write_text("[server]\nadmin_button_hide = true\n", encoding="utf-8")
    cb._prepare_rauthy_mounts(runtime)
    parsed_without_access = tomllib.loads(existing_cfg.read_text(encoding="utf-8"))
    assert "admin_button_hide" not in parsed_without_access["server"]
    assert parsed_without_access["access"]["admin_button_hide"] is True
