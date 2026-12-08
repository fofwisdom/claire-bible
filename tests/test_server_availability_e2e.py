"""End to end: the availability of another server with a real Claire process and the real sidecar code (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 7, unit FS4).

The other server ``dead.example`` is in the Deno process (``sidecar/fedify/e2e/availability_e2e.ts``), as in the follow test of ``tests/test_fedify_sidecar.py``: Fedify refuses the loopback address of a second development server. The test runs the Deno file one time for each phase and checks the rows of Claire between the phases:

1. ``fail``: a delivery to ``dead.example`` fails, the report of the sidecar reaches Claire, and the server becomes ``failing``.
2. ``days``: reports of failed deliveries on the six later UTC days make the server ``unavailable``. The sidecar gives no recipient on that server, and Claire rejects a client task for it with ``server_unavailable``.
3. ``recover``: a verified inbound request from the server ends the state, and its reply is a good delivery.

The test needs the ``deno`` program and its dependency cache. It is skipped when ``deno`` is not installed.
"""

from __future__ import annotations

import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from claire.api.federation_internal import federation_socket_path, service_key_path
from claire.federation import known_servers
from claire.store import accounts as accounts_store
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation as federation_store

SIDECAR_DIR = Path(__file__).resolve().parents[1] / "sidecar" / "fedify"
DENO = shutil.which("deno")
pytestmark = pytest.mark.skipif(DENO is None, reason="deno is not installed")
ALICE_PUBLIC_ID = 116412345678901234
DEAD = "dead.example"


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("CLAIRE_", "CB_"))}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _stop(proc: subprocess.Popen) -> str:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            return proc.communicate(timeout=30)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
    if proc.stdout is not None and proc.stdout.closed:
        return ""
    return proc.communicate()[0]


def _add_reject_task(db_file: Path, task_id: int, account_id: int, target: str) -> None:
    """A client task of alice: the removal of a follower, a ``Reject`` to the actor ``target``."""
    client = client_db.connect_client_db(client_db.client_db_path(db_file))
    try:
        client.execute("INSERT INTO federation_client_outbox (id, account_id, kind, target_iri, ref_id, status, created_at) VALUES (?, ?, 'reject_follow', ?, NULL, 'pending', ?)", (task_id, account_id, target, time.time()))
        client.commit()
    finally:
        client.close()


def _task(db_file: Path, task_id: int) -> tuple:
    client = client_db.connect_client_existing(client_db.client_db_path(db_file), readonly=True)
    try:
        return tuple(client.execute("SELECT status, error_code FROM federation_client_outbox WHERE id=?", (task_id,)).fetchone())
    finally:
        client.close()


def _server(db_file: Path) -> known_servers.KnownServer:
    conn = dbm.connect_existing(db_file, readonly=True)
    try:
        server = known_servers.get_server(conn, DEAD)
    finally:
        conn.close()
    assert server is not None
    return server


def test_e2e_failed_deliveries_on_seven_days_stop_the_deliveries_until_the_server_sends_a_verified_request(tmp_path):
    claire_port = _free_port()
    data_dir = tmp_path / "data"
    db_file = data_dir / "claire.db"
    env = _clean_env()
    env.update(
        CLAIRE_APP_ROOT=str(tmp_path),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(db_file),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="127.0.0.1",
        CLAIRE_INJECT_PORT=str(claire_port),
        CLAIRE_FQDN=f"127.0.0.1:{claire_port}",
        CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
        PYTHONDONTWRITEBYTECODE="1",
    )
    migrate = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    conn = dbm.connect_existing(db_file)
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
        conn.execute("INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, 'alice', 'member', 'active', 'Alice Kim', 1, 0, 1800000100.5, 0)", (ALICE_PUBLIC_ID,))
        account = store.find_by_username("alice")
        assert account is not None
        alice = account.id
        # Two followers of alice: one on dead.example, one on another server.
        for actor in (f"https://{DEAD}/users/carl", "https://remote.example/users/bob"):
            host = actor.split("/")[2]
            federation_store.upsert_follower(conn, account_id=alice, actor_iri=actor, inbox_iri=f"{actor}/inbox", shared_inbox_iri=f"https://{host}/inbox", salt=store.id_salt(), now=time.time())
        conn.commit()
    finally:
        conn.close()
    _add_reject_task(db_file, 1, alice, f"https://{DEAD}/users/dan")

    sock_path = federation_socket_path(data_dir)
    claire = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 60
        while True:
            assert claire.poll() is None, claire.stdout.read() if claire.stdout is not None else ""
            try:
                if httpx.get(f"http://127.0.0.1:{claire_port}/health", timeout=2).status_code == 200 and sock_path.exists():
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "serve-api did not start in time"
            time.sleep(0.2)

        assert DENO is not None
        deno_env = {**_clean_env(), "CLAIRE_FEDIFY_SOCKET": str(sock_path), "CLAIRE_FEDIFY_SERVICE_KEY_FILE": str(service_key_path(data_dir)), "E2E_ACTOR": str(ALICE_PUBLIC_ID)}
        command = [DENO, "test", "--frozen", f"--allow-net=claire.internal:80,unix:{sock_path}", "--allow-env", f"--allow-read={SIDECAR_DIR},{data_dir}", f"--allow-write={sock_path}", "e2e/availability_e2e.ts"]

        def phase(name: str) -> None:
            run = subprocess.run(command, cwd=SIDECAR_DIR, env={**deno_env, "E2E_PHASE": name}, capture_output=True, text=True, timeout=300)
            assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-4000:]

        # 1. The failed delivery reaches Claire: the server is failing on one day. (The start of Claire made it a known server from its follower: source ``existing_data``.)
        assert (_server(db_file).source, known_servers.availability(_server(db_file))) == ("existing_data", "available")
        phase("fail")
        server = _server(db_file)
        assert (known_servers.availability(server), server.delivery_failure_days, server.delivery_last_error) == ("failing", 1, "401")

        # 2. Seven different UTC days with a failure: the server is unavailable. A new client task for it is rejected, and the sidecar makes no request to it.
        _add_reject_task(db_file, 2, alice, f"https://{DEAD}/users/erin")
        phase("days")
        server = _server(db_file)
        assert (known_servers.availability(server), server.delivery_failure_days) == ("unavailable", known_servers.UNAVAILABLE_FAILURE_DAYS)
        assert _task(db_file, 2) == ("rejected", "server_unavailable")

        # 3. A verified inbound request ends the state; the reply to it is a good delivery. The follower on dead.example stayed a follower all the time (Section 7.3 item 5).
        phase("recover")
        server = _server(db_file)
        assert (known_servers.availability(server), server.delivery_restarted_by, server.delivery_failure_days) == ("available", "inbound", 0)
        assert server.last_contact_at is not None and server.delivery_last_success_at is not None and server.delivery_restarted_at is not None and server.delivery_last_success_at >= server.delivery_restarted_at
        conn = dbm.connect_existing(db_file, readonly=True)
        try:
            followers = sorted(str(row[0]) for row in conn.execute("SELECT actor_iri FROM federation_followers"))
        finally:
            conn.close()
        assert followers == [f"https://{DEAD}/users/carl", f"https://{DEAD}/users/dan", "https://remote.example/users/bob"]
    except BaseException:
        print("claire output:", _stop(claire)[-3000:])
        raise
    finally:
        _stop(claire)
