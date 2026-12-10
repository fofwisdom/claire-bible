"""Fedify sidecar (unit FP1-5): the Deno tests of ``sidecar/fedify`` and one end-to-end run with a real Claire process.

The tests need the ``deno`` program and its dependency cache. They are skipped when ``deno`` is not installed.
"""

from __future__ import annotations

import json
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
from claire.api import federation_routes
from claire.api.federation_routes import read_heartbeat
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import federation as federation_store

SIDECAR_DIR = Path(__file__).resolve().parents[1] / "sidecar" / "fedify"
DENO = shutil.which("deno")
pytestmark = pytest.mark.skipif(DENO is None, reason="deno is not installed")
ALICE_PUBLIC_ID = 116412345678901234


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("CLAIRE_", "CB_"))}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_sidecar_source_layout():
    assert not (SIDECAR_DIR / "spike").exists()
    for name in ("deno.json", "deno.lock", "Dockerfile", "src/main.ts", "src/sidecar.ts", "src/internal_api.ts"):
        assert (SIDECAR_DIR / name).is_file(), name
    # The Fedify minor version is pinned (design Section 13, FS11).
    imports = json.loads((SIDECAR_DIR / "deno.json").read_text())["imports"]
    assert imports["@fedify/fedify"].startswith("jsr:@fedify/fedify@~") and imports["@fedify/sqlite"].startswith("jsr:@fedify/sqlite@~")


def test_sidecar_deno_tests_pass():
    result = subprocess.run([DENO, "task", "test"], cwd=SIDECAR_DIR, env={**_clean_env(), "NO_COLOR": "1"}, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]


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


def test_e2e_sidecar_resolves_a_handle_through_a_real_claire(tmp_path):
    claire_port, sidecar_port = _free_port(), _free_port()
    data_dir = tmp_path / "data"
    origin = f"http://127.0.0.1:{claire_port}"
    env = _clean_env()
    env.update(
        CLAIRE_APP_ROOT=str(tmp_path),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="127.0.0.1",
        CLAIRE_INJECT_PORT=str(claire_port),
        CLAIRE_FQDN=f"127.0.0.1:{claire_port}",
        CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
        PYTHONDONTWRITEBYTECODE="1",
    )
    migrate = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr

    def seed(*, mode: str) -> None:
        conn = dbm.connect_existing(data_dir / "claire.db")
        try:
            store = accounts_store.AccountStore(conn)
            store.set_setting("mode", mode, updated_by=1)
        finally:
            conn.close()

    conn = dbm.connect_existing(data_dir / "claire.db")
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        # The admin is a federation actor in each server mode, with a public profile and with a private profile (FEDERATION_GO_LIVE_DESIGN.md decision GD5).
        store.update_profile_public(1, 1)
        admin_public_id = store.get(1).public_id
        conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, 'alice', 'member', 'active', 'Alice Kim', 1, 0, 1800000100.5, 0)",
            (ALICE_PUBLIC_ID,),
        )
        conn.execute(
            "INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (216412345678901234, 'private_bob', 'member', 'active', 'Bob', 0, 0, 0, 0)"
        )
        conn.commit()
    finally:
        conn.close()
    seed(mode="network")

    sock_path = federation_socket_path(data_dir)
    sidecar_db = data_dir / "fedify" / "fedify.db"
    sidecar_db.parent.mkdir(parents=True)
    claire = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    sidecar = None
    sidecar_out = ""
    try:
        deadline = time.monotonic() + 60
        while not sock_path.exists():
            assert claire.poll() is None, claire.stdout.read()
            assert time.monotonic() < deadline, "serve-api did not start in time"
            time.sleep(0.2)

        sidecar_env = {
            **_clean_env(),
            "NO_COLOR": "1",
            "CLAIRE_FEDIFY_SOCKET": str(sock_path),
            "CLAIRE_FEDIFY_SERVICE_KEY_FILE": str(service_key_path(data_dir)),
            "CLAIRE_FEDIFY_DB": str(sidecar_db),
            "CLAIRE_FEDIFY_HOST": "127.0.0.1",
            "CLAIRE_FEDIFY_PORT": str(sidecar_port),
        }
        command = [
            DENO, "run", "--frozen", "--cached-only",
            f"--allow-net=127.0.0.1,claire.internal:80,unix:{sock_path}",
            f"--allow-read={data_dir},{SIDECAR_DIR}",
            f"--allow-write={sidecar_db.parent},{sock_path}",
            "--allow-env=CLAIRE_FEDIFY_SOCKET,CLAIRE_FEDIFY_SERVICE_KEY_FILE,CLAIRE_FEDIFY_DB,CLAIRE_FEDIFY_HOST,CLAIRE_FEDIFY_PORT",
            "src/main.ts",
        ]  # fmt: skip
        sidecar = subprocess.Popen(command, cwd=SIDECAR_DIR, env=sidecar_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        base = f"http://127.0.0.1:{sidecar_port}"
        finger_url = f"{base}/.well-known/webfinger"
        deadline = time.monotonic() + 120
        while True:
            assert sidecar.poll() is None, sidecar.stdout.read()
            try:
                httpx.get(f"{base}/", timeout=2)
                break
            except httpx.HTTPError:
                assert time.monotonic() < deadline, "the sidecar did not start in time"
                time.sleep(0.2)

        # A handle resolves to an actor document with the canonical Compatible Identifier of Claire, not the address of the sidecar.
        from claire.federation import portable

        finger = httpx.get(finger_url, params={"resource": f"acct:alice@127.0.0.1:{claire_port}"}, headers={"Accept": "application/jrd+json"}, timeout=10)
        assert finger.status_code == 200, finger.text
        links = {link["rel"]: link["href"] for link in finger.json()["links"] if "href" in link}
        actor_url = links["self"]
        actor_parts = portable.parse_portable_uri(actor_url)
        assert actor_parts is not None and actor_parts.did.startswith("did:key:z6Mk") and actor_parts.path == f"/ap/actors/{ALICE_PUBLIC_ID}" and actor_parts.gateway_origin == origin
        assert links["http://webfinger.net/rel/profile-page"] == f"{origin}/@alice/"

        actor = httpx.get(f"{base}/ap/actors/{ALICE_PUBLIC_ID}", headers={"Accept": "application/activity+json"}, timeout=10)
        assert actor.status_code == 200, actor.text
        doc = actor.json()
        assert (doc["id"], doc["type"], doc["preferredUsername"], doc["name"]) == (actor_url, "Person", "alice", "Alice Kim")
        assert doc["discoverable"] is True
        assert doc["inbox"] == f"{actor_url}/inbox"
        assert doc["publicKey"]["publicKeyPem"].startswith("-----BEGIN PUBLIC KEY-----")
        assert str(sidecar_port) not in actor.text + finger.text
        gw_actor = httpx.get(f"{base}/.well-known/apgateway/{actor_parts.did}/ap/actors/{ALICE_PUBLIC_ID}", headers={"Accept": "application/activity+json"}, timeout=10)
        assert gw_actor.status_code == 200 and gw_actor.json()["id"] == actor_url

        # The key of the actor document is the key that Claire keeps.
        import sqlite3

        auth = sqlite3.connect(data_dir / "auth" / "auth.db")
        try:
            owners = [tuple(r) for r in auth.execute("SELECT account_id, alg FROM actor_keys ORDER BY account_id, alg")]
        finally:
            auth.close()
        assert (2, "ed25519") in owners and (2, "rsa2048") in owners and (2, "portable_ed25519") in owners

        # Outbox poller of the process (unit FP3-3): the sidecar takes a ready task and acknowledges it. The actor has no follower at this time, so no delivery starts.
        conn = dbm.connect_existing(data_dir / "claire.db")
        try:
            polled_task = federation_store.add_outbox_task(conn, account_id=accounts_store.AccountStore(conn).find_by_username("alice").id, kind="delete", object_public_id=816412345678901239, now=time.time())
            conn.commit()
        finally:
            conn.close()
        deadline = time.monotonic() + 60
        while True:
            conn = dbm.connect_existing(data_dir / "claire.db", readonly=True)
            try:
                polled_status = federation_store.get_outbox_task(conn, polled_task.id).status
            finally:
                conn.close()
            if polled_status == "handed_off":
                break
            assert sidecar.poll() is None, sidecar.stdout.read()
            assert time.monotonic() < deadline, f"the sidecar did not take the outbox task: {polled_status}"
            time.sleep(0.5)

        server = httpx.get(f"{base}/ap/actors/server", headers={"Accept": "application/activity+json"}, timeout=10)
        assert server.status_code == 200 and server.json()["type"] == "Application"
        nodeinfo = httpx.get(f"{base}/nodeinfo/2.1", timeout=10).json()
        # Each active account with a USERNAME is an actor: the admin, alice, and the account with a private profile.
        assert nodeinfo["software"]["name"] == "claire-bible" and nodeinfo["usage"]["users"]["total"] == 3
        assert isinstance(nodeinfo["usage"]["localPosts"], int) and isinstance(nodeinfo["usage"]["localComments"], int)

        # FNU1 discovery and native collection surfaces: FEP-3b86 + OStatus links, /@alice alias mapping, /featured, /tags, and signed /internal/webfinger.
        rels = {entry.get("rel"): entry.get("template") for entry in finger.json().get("links", [])}
        assert rels.get("https://w3id.org/fep/3b86/Follow", "").startswith(f"http://127.0.0.1:{claire_port}/syndication?")
        assert rels.get("http://ostatus.org/schema/1.0/subscribe", "").startswith(f"http://127.0.0.1:{claire_port}/syndication?")
        alias_finger = httpx.get(finger_url, params={"resource": f"http://127.0.0.1:{claire_port}/@alice"}, timeout=10)
        assert alias_finger.status_code == 200 and alias_finger.json().get("subject") == f"acct:alice@127.0.0.1:{claire_port}" and actor_url in alias_finger.json().get("aliases", [])
        featured_resp = httpx.get(f"{base}/ap/actors/{ALICE_PUBLIC_ID}/featured", headers={"Accept": "application/activity+json"}, timeout=10)
        assert featured_resp.status_code == 200 and featured_resp.json()["type"] == "OrderedCollection"
        tags_resp = httpx.get(f"{base}/ap/actors/{ALICE_PUBLIC_ID}/tags", headers={"Accept": "application/activity+json"}, timeout=10)
        assert tags_resp.status_code == 200 and tags_resp.json()["type"] == "OrderedCollection"
        from claire.api import federation_internal

        assert httpx.get(f"{base}/internal/webfinger", params={"resource": f"acct:alice@127.0.0.1:{claire_port}"}, timeout=10).status_code == 401
        wf_target = f"/internal/webfinger?resource=acct%3Aalice%40127.0.0.1%3A{claire_port}"
        wf_ts = str(int(time.time()))
        wf_sig = federation_internal.sign_request(service_key_path(data_dir).read_bytes(), "GET", wf_target, wf_ts, b"")
        wf_internal = httpx.get(f"{base}{wf_target}", headers={federation_internal.TIMESTAMP_HEADER: wf_ts, federation_internal.SIGNATURE_HEADER: wf_sig}, timeout=10)
        assert wf_internal.status_code == 404

        admin_finger = httpx.get(finger_url, params={"resource": f"acct:admin_kim@127.0.0.1:{claire_port}"}, timeout=10)
        assert admin_finger.status_code == 200 and "admin_kim" in admin_finger.text

        # An account with a private profile is an actor (decision GD5): another server finds it, and its collections show no content.
        bob_url = f"{base}/ap/actors/216412345678901234"
        bob_finger = httpx.get(finger_url, params={"resource": f"acct:private_bob@127.0.0.1:{claire_port}"}, timeout=10)
        assert bob_finger.status_code == 200 and "/ap/actors/216412345678901234" in bob_finger.text
        bob_links = {link["rel"]: link["href"] for link in bob_finger.json()["links"] if "href" in link}
        bob_parts = portable.parse_portable_uri(bob_links["self"])
        assert bob_parts is not None and bob_parts.path == "/ap/actors/216412345678901234"
        bob_doc = httpx.get(bob_url, headers={"Accept": "application/activity+json"}, timeout=10)
        assert bob_doc.status_code == 200 and (bob_doc.json()["type"], bob_doc.json()["preferredUsername"], bob_doc.json()["discoverable"]) == ("Person", "private_bob", False)
        for collection in ("followers", "outbox"):
            listed = httpx.get(f"{bob_url}/{collection}", headers={"Accept": "application/activity+json"}, timeout=10)
            assert listed.status_code == 200 and listed.json()["totalItems"] == 0, (collection, listed.text)
        # An account that is not there, and a path of Claire.
        assert httpx.get(finger_url, params={"resource": f"acct:nobody@127.0.0.1:{claire_port}"}, timeout=10).status_code == 404
        assert httpx.get(f"{base}/api/me", timeout=10).status_code == 404

        # Followers collection (unit FP2-3): the total comes from Claire, and no follower is shown.
        assert doc["followers"] == f"{actor_url}/followers"
        conn = dbm.connect_existing(data_dir / "claire.db")
        try:
            store = accounts_store.AccountStore(conn)
            for name in ("u1", "u2"):
                federation_store.upsert_follower(conn, account_id=store.find_by_username("alice").id, actor_iri=f"https://remote.example/users/{name}", inbox_iri=f"https://remote.example/users/{name}/inbox", shared_inbox_iri=None, salt=store.id_salt(), now=time.time())
            conn.commit()
        finally:
            conn.close()
        followers = httpx.get(f"{base}/ap/actors/{ALICE_PUBLIC_ID}/followers", headers={"Accept": "application/activity+json"}, timeout=10)
        assert followers.status_code == 200, followers.text
        assert followers.json()["id"] in (f"{actor_url}/followers", f"{origin}/ap/actors/{ALICE_PUBLIC_ID}/followers") and followers.json()["totalItems"] == 2
        assert "remote.example" not in followers.text
        assert httpx.get(f"{base}/ap/actors/999999999999999999/followers", headers={"Accept": "application/activity+json"}, timeout=10).status_code == 404

        # Inbox (unit FP2-3): POST only, an activity without a signature gets 401, and a body above the limit of Claire gets 413. Claire stores nothing.
        follow = {"@context": "https://www.w3.org/ns/activitystreams", "id": "https://remote.example/activities/1", "type": "Follow", "actor": "https://remote.example/users/mallory", "object": actor_url}
        activity_headers = {"Content-Type": "application/activity+json"}
        for inbox_path in (f"/ap/actors/{ALICE_PUBLIC_ID}/inbox", "/ap/inbox"):
            assert httpx.get(f"{base}{inbox_path}", timeout=10).status_code == 405
            assert httpx.post(f"{base}{inbox_path}", json=follow, headers=activity_headers, timeout=10).status_code == 401
            assert httpx.post(f"{base}{inbox_path}", json={**follow, "summary": "x" * (1024 * 1024)}, headers=activity_headers, timeout=10).status_code == 413
        # The inbox of the account with a private profile is there: an activity without a signature gets 401. An account that is not there has no inbox.
        assert httpx.post(f"{base}/ap/actors/216412345678901234/inbox", json=follow, headers=activity_headers, timeout=10).status_code == 401
        assert httpx.post(f"{base}/ap/actors/999999999999999999/inbox", json=follow, headers=activity_headers, timeout=10).status_code == 404
        conn = dbm.connect_existing(data_dir / "claire.db", readonly=True)
        try:
            assert conn.execute("SELECT COUNT(*) FROM federation_followers").fetchone()[0] == 2
        finally:
            conn.close()

        # The heartbeat got to Claire through the signed socket.
        deadline = time.monotonic() + 30
        while (record := read_heartbeat(data_dir)) is None:
            assert time.monotonic() < deadline, "no heartbeat"
            time.sleep(0.2)
        assert record["contract_version"] == federation_routes.CONTRACT_VERSION and record["queue_depth"] == 0
        # The sidecar database is a secret store (design Section 7 item 5).
        assert (sidecar_db.stat().st_mode & 0o777) == 0o600

        # Single mode (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 5, KD2): federation has no switch, and the actors work with the same rules. An account with a private profile is an actor in this mode too.
        seed(mode="single")
        conn = dbm.connect_existing(data_dir / "claire.db")
        try:
            accounts_store.AccountStore(conn).update_profile_public(1, 0)
        finally:
            conn.close()
        private = httpx.get(finger_url, params={"resource": f"acct:admin_kim@127.0.0.1:{claire_port}"}, timeout=10)
        assert private.status_code == 200 and "admin_kim" in private.text
        assert httpx.get(f"{base}/ap/actors/{admin_public_id}", headers={"Accept": "application/activity+json"}, timeout=10).status_code == 200
        still = httpx.get(finger_url, params={"resource": f"acct:alice@127.0.0.1:{claire_port}"}, timeout=10)
        assert still.status_code == 200
        assert httpx.get(f"{base}/ap/actors/server", headers={"Accept": "application/activity+json"}, timeout=10).status_code == 200
    except BaseException:
        if sidecar is not None:
            print("sidecar output:", _stop(sidecar)[-3000:])
        print("claire output:", _stop(claire)[-3000:])
        raise
    finally:
        if sidecar is not None:
            sidecar_out = _stop(sidecar)
        claire_out = _stop(claire)
    # No private key field is in the sidecar log.
    assert '"d"' not in sidecar_out and "private_jwk" not in sidecar_out, sidecar_out[-2000:]
    assert claire.returncode in (0, -signal.SIGTERM), claire_out[-2000:]


def test_e2e_self_check_passes_on_a_new_server(tmp_path):
    """The self-checks of the sidecar pass on a server without an actor and without a shared knowledge base.

    The public origin of this server is the address of the sidecar. This stands for a reverse proxy that sends the federation paths to the sidecar.
    """
    claire_port, sidecar_port = _free_port(), _free_port()
    data_dir = tmp_path / "data"
    env = _clean_env()
    env.update(
        CLAIRE_APP_ROOT=str(tmp_path),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="127.0.0.1",
        CLAIRE_INJECT_PORT=str(claire_port),
        CLAIRE_FQDN=f"127.0.0.1:{sidecar_port}",
        CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
        CLAIRE_SECRET_KEY="55" * 32,
        PYTHONDONTWRITEBYTECODE="1",
    )
    migrate = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    conn = dbm.connect_existing(data_dir / "claire.db")
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
    finally:
        conn.close()

    sock_path = federation_socket_path(data_dir)
    sidecar_db = data_dir / "fedify" / "fedify.db"
    sidecar_db.parent.mkdir(parents=True)
    claire = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    sidecar = None
    try:
        deadline = time.monotonic() + 60
        while not sock_path.exists():
            assert claire.poll() is None, claire.stdout.read()
            assert time.monotonic() < deadline, "serve-api did not start in time"
            time.sleep(0.2)
        sidecar_env = {
            **_clean_env(),
            "NO_COLOR": "1",
            "CLAIRE_FEDIFY_SOCKET": str(sock_path),
            "CLAIRE_FEDIFY_SERVICE_KEY_FILE": str(service_key_path(data_dir)),
            "CLAIRE_FEDIFY_DB": str(sidecar_db),
            "CLAIRE_FEDIFY_HOST": "127.0.0.1",
            "CLAIRE_FEDIFY_PORT": str(sidecar_port),
        }
        command = [
            DENO, "run", "--frozen", "--cached-only",
            f"--allow-net=127.0.0.1,claire.internal:80,unix:{sock_path}",
            f"--allow-read={data_dir},{SIDECAR_DIR}",
            f"--allow-write={sidecar_db.parent},{sock_path}",
            "--allow-env=CLAIRE_FEDIFY_SOCKET,CLAIRE_FEDIFY_SERVICE_KEY_FILE,CLAIRE_FEDIFY_DB,CLAIRE_FEDIFY_HOST,CLAIRE_FEDIFY_PORT",
            "src/main.ts",
        ]  # fmt: skip
        sidecar = subprocess.Popen(command, cwd=SIDECAR_DIR, env=sidecar_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        deadline = time.monotonic() + 120
        while (record := read_heartbeat(data_dir)) is None:
            assert sidecar.poll() is None, sidecar.stdout.read()
            assert time.monotonic() < deadline, "no heartbeat"
            time.sleep(0.2)
        assert record["self_check"]["ok"] is True, record

        # The readiness checks that depend on the sidecar pass. GF7 and GF17 fail here only because this test has no reverse proxy that sends /ns and /.well-known/oauth-protected-resource to Claire, and the warning GF19 fails because no other server sent a request: the report tells that the sidecar answered these paths.
        check = subprocess.run([sys.executable, "-m", "claire_bible.cli", "server", "check", "--federation", "--json"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        report = json.loads(check.stdout)
        items = {item["id"]: item["passed"] for item in report["data"]["items"]}
        assert items == {f"GF{i}": (i not in (7, 17, 19)) for i in range(1, 21)}, check.stdout
        codes = {item["id"]: item["code"] for item in report["data"]["items"]}
        assert (codes["GF7"], codes["GF17"]) == ("answered_by_sidecar", "answered_by_sidecar"), check.stdout
    finally:
        if sidecar is not None:
            _stop(sidecar)
        _stop(claire)


def test_e2e_remote_server_follows_an_actor_of_a_real_claire(tmp_path):
    """Phase FP2 end to end: a signed ``Follow`` goes through the sidecar code to a real Claire process, and the follower is in ``claire.db``.

    The remote server is in the Deno process (``sidecar/fedify/e2e/follow_e2e.ts``). Claire has no function that sends a ``Follow``, and Fedify refuses the loopback address of a second development server (FS1).
    """
    claire_port = _free_port()
    data_dir = tmp_path / "data"
    env = _clean_env()
    env.update(
        CLAIRE_APP_ROOT=str(tmp_path),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="127.0.0.1",
        CLAIRE_INJECT_PORT=str(claire_port),
        CLAIRE_FQDN=f"127.0.0.1:{claire_port}",
        CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
        PYTHONDONTWRITEBYTECODE="1",
    )
    migrate = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    conn = dbm.connect_existing(data_dir / "claire.db")
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
        conn.execute("INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at) VALUES (?, 'alice', 'member', 'active', 'Alice Kim', 1, 0, 1800000100.5, 0)", (ALICE_PUBLIC_ID,))
        federation_store.set_moderation_rule(conn, "blocked.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=time.time())
        conn.commit()
        alice = store.find_by_username("alice").id
    finally:
        conn.close()

    sock_path = federation_socket_path(data_dir)
    claire = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 60
        while True:
            assert claire.poll() is None, claire.stdout.read()
            try:
                if httpx.get(f"http://127.0.0.1:{claire_port}/health", timeout=2).status_code == 200 and sock_path.exists():
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "serve-api did not start in time"
            time.sleep(0.2)

        deno_env = {**_clean_env(), "CLAIRE_FEDIFY_SOCKET": str(sock_path), "CLAIRE_FEDIFY_SERVICE_KEY_FILE": str(service_key_path(data_dir)), "E2E_ACTOR": str(ALICE_PUBLIC_ID)}
        command = [DENO, "test", "--frozen", f"--allow-net=claire.internal:80,unix:{sock_path}", "--allow-env", f"--allow-read={SIDECAR_DIR},{data_dir}", f"--allow-write={sock_path}", "e2e/follow_e2e.ts"]
        run = subprocess.run(command, cwd=SIDECAR_DIR, env=deno_env, capture_output=True, text=True, timeout=300)
        assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-4000:]

        # The canonical data is in Claire: bob left, dan stays, and the blocked actor was never stored.
        conn = dbm.connect_existing(data_dir / "claire.db", readonly=True)
        try:
            rows = [tuple(r) for r in conn.execute("SELECT account_id, actor_iri, inbox_iri, shared_inbox_iri FROM federation_followers")]
        finally:
            conn.close()
        assert rows == [(alice, "https://remote.example/users/dan", "https://remote.example/users/dan/inbox", "https://remote.example/inbox")]
    except BaseException:
        print("claire output:", _stop(claire)[-3000:])
        raise
    finally:
        _stop(claire)


def test_e2e_published_document_arrives_at_a_test_inbox(tmp_path):
    """Unit FP3-3 end to end: a document that is published through the public API of a real Claire process arrives at a test inbox with a valid signature.

    The sidecar code and the test inbox are in the Deno process (``sidecar/fedify/e2e/publish_e2e.ts``), for the same reason as in the follow test.
    """
    claire_port = _free_port()
    data_dir = tmp_path / "data"
    origin = f"http://127.0.0.1:{claire_port}"
    env = _clean_env()
    env.update(
        CLAIRE_APP_ROOT=str(tmp_path),
        CLAIRE_ENVIRONMENT="development",
        CLAIRE_PROVIDER="mock",
        CLAIRE_DB_PATH=str(data_dir / "claire.db"),
        CB_DATA_DIR=str(data_dir),
        CLAIRE_INJECT_HOST="127.0.0.1",
        CLAIRE_INJECT_PORT=str(claire_port),
        CLAIRE_FQDN=f"127.0.0.1:{claire_port}",
        CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
        PYTHONDONTWRITEBYTECODE="1",
    )
    migrate = subprocess.run([sys.executable, "-m", "claire_bible.cli", "migrate"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert migrate.returncode == 0, migrate.stdout + migrate.stderr
    theme_number = 516412345678901234
    conn = dbm.connect_existing(data_dir / "claire.db")
    try:
        store = accounts_store.AccountStore(conn)
        store.complete_setup(1, username="admin_kim", display_name="Admin Kim")
        store.set_setting("mode", "network", updated_by=1)
        # The account reads Korean: the title of its withdrawn publication is the Korean catalog text.
        conn.execute("INSERT INTO accounts (public_id, username, role, status, display_name, profile_public, created_at, activated_at, updated_at, preferred_languages) VALUES (?, 'alice', 'member', 'active', 'Alice Kim', 1, 0, 1800000100.5, 0, 'ko')", (ALICE_PUBLIC_ID,))
        alice = store.find_by_username("alice").id
        conn.execute("INSERT INTO knowledge_bases (id, seq, label, is_personal, is_public, created_at, updated_at, account_id, number) VALUES (31, 31, 'alice public', 1, 1, 1, 1, ?, ?)", (alice, theme_number))
        for doc_id, title in (("doc-1", "First Post"), ("doc-2", "Second Post"), ("doc-3", "Third Post")):
            # The body has Markdown marks and a script; RD21 keeps both out of the object.
            conn.execute("INSERT INTO documents (id, kb_id, title, detail, detail_format, detail_html, hidden, fetched_at) VALUES (?, 31, ?, ?, 'md', ?, 0, 1)", (doc_id, title, "Hello **world**\n\n<script>alert(1)</script>", "<p>Hello <strong>world</strong></p><script>alert(1)</script>"))
        # The first document has a rendition "concise": its publication makes the rendition object (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md phase E4b).
        conn.execute("INSERT INTO document_renditions (document_id, kb_id, template, template_version, detail, detail_html, model_lineage, created_at, updated_at) VALUES ('doc-1', 31, 'concise', 'concise-v1', '= Short\n\nA short body.', '<p>A short body.</p>', '{}', 1, 1)")
        federation_store.set_moderation_rule(conn, "blocked.example", severity="suspend", reject_media=False, reject_reports=False, obfuscate=False, note="", public_comment="", by=1, now=time.time())
        for host in ("remote.example", "blocked.example"):
            federation_store.upsert_follower(conn, account_id=alice, actor_iri=f"https://{host}/users/bob", inbox_iri=f"https://{host}/users/bob/inbox", shared_inbox_iri=f"https://{host}/inbox", salt=store.id_salt(), now=time.time())
        conn.commit()
        session = accounts_store.create_account_session(conn, account_id=alice, scope="owner", now=time.time())
    finally:
        conn.close()

    sock_path = federation_socket_path(data_dir)
    claire = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 60
        while True:
            assert claire.poll() is None, claire.stdout.read()
            try:
                if httpx.get(f"{origin}/health", timeout=2).status_code == 200 and sock_path.exists():
                    break
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "serve-api did not start in time"
            time.sleep(0.2)

        def public(path: str, body: dict) -> httpx.Response:
            return httpx.post(f"{origin}{path}", json=body, headers={"Cookie": f"claire_session={session}", "Origin": origin}, timeout=10)

        first = public("/api/federation/publish", {"kb": str(theme_number), "document_id": "doc-1"})
        second = public("/api/federation/publish", {"kb": str(theme_number), "document_id": "doc-2"})
        assert (first.status_code, second.status_code) == (202, 202), first.text + second.text
        object_id, gone_id = first.json()["object"]["id"], second.json()["object"]["id"]
        # A retract is the removal of a privacy trigger (FEDERATION.md Section 8.5); no public route does it for one object, so the test calls the store function of the triggers.
        conn = dbm.connect_existing(data_dir / "claire.db")
        try:
            gone_object = federation_store.get_object(conn, int(gone_id))
            assert gone_object is not None
            federation_store.retract_object(conn, gone_object, now=time.time())
            conn.commit()
        finally:
            conn.close()
        # The owner publishes the third document and withdraws it (발행 취소, PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7): the object stays, and the followers get an Update.
        third = public("/api/federation/publish", {"kb": str(theme_number), "document_id": "doc-3"})
        assert third.status_code == 202, third.text
        withdrawn_id = third.json()["object"]["id"]
        withdrawn = public("/api/federation/withdraw", {"object_id": withdrawn_id})
        assert (withdrawn.status_code, withdrawn.json()["task"]["kind"]) == (202, "update"), withdrawn.text

        deno_env = {**_clean_env(), "CLAIRE_FEDIFY_SOCKET": str(sock_path), "CLAIRE_FEDIFY_SERVICE_KEY_FILE": str(service_key_path(data_dir)), "E2E_ACTOR": str(ALICE_PUBLIC_ID), "E2E_OBJECT": object_id, "E2E_GONE": gone_id, "E2E_WITHDRAWN": withdrawn_id}
        command = [DENO, "test", "--frozen", f"--allow-net=claire.internal:80,unix:{sock_path}", "--allow-env", f"--allow-read={SIDECAR_DIR},{data_dir}", f"--allow-write={sock_path}", "e2e/publish_e2e.ts"]
        run = subprocess.run(command, cwd=SIDECAR_DIR, env=deno_env, capture_output=True, text=True, timeout=300)
        assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-4000:]

        # The canonical record of the handoff is in Claire.
        conn = dbm.connect_existing(data_dir / "claire.db", readonly=True)
        try:
            rows = [tuple(r) for r in conn.execute("SELECT kind, object_public_id, status, error_code FROM federation_outbox ORDER BY id")]
        finally:
            conn.close()
        assert rows == [("create", int(object_id), "handed_off", None), ("create", int(gone_id), "rejected", "object_gone"), ("delete", int(gone_id), "handed_off", None), ("create", int(withdrawn_id), "handed_off", None), ("update", int(withdrawn_id), "handed_off", None)]

        # Unit FP3-4: the owner makes the theme private and changes the display name. The sidecar sends Delete for the published object and for the withdrawn object (a privacy trigger removes each object), and Update(Person).
        cookie = {"Cookie": f"claire_session={session}", "Origin": origin}
        private = httpx.patch(f"{origin}/@alice/", json={"is_public": False}, headers=cookie, timeout=10)
        assert private.status_code == 200, private.text
        renamed = httpx.patch(f"{origin}/api/me", json={"display_name": "Alice Park"}, headers=cookie, timeout=10)
        assert renamed.status_code == 200, renamed.text
        command[-1] = "e2e/lifecycle_e2e.ts"
        run = subprocess.run(command, cwd=SIDECAR_DIR, env={**deno_env, "E2E_NAME": "Alice Park"}, capture_output=True, text=True, timeout=300)
        assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-4000:]
        conn = dbm.connect_existing(data_dir / "claire.db", readonly=True)
        try:
            rows = [tuple(r) for r in conn.execute("SELECT kind, object_public_id, status FROM federation_outbox ORDER BY id")][5:]
            assert conn.execute("SELECT is_public FROM knowledge_bases WHERE id=31").fetchone()[0] == 0
        finally:
            conn.close()
        assert rows == [("delete", int(object_id), "handed_off"), ("delete", int(withdrawn_id), "handed_off"), ("update_actor", None, "handed_off")]
    except BaseException:
        print("claire output:", _stop(claire)[-3000:])
        raise
    finally:
        _stop(claire)
