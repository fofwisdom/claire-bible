"""Edge service (unit GL3, docs/implementation/FEDERATION.md Section 10.1): the edge listener of Claire, the always-on edge wiring of cb-manuscript, the Compose model, and the edge image.

- The listener tests run a real Claire process and send requests on its Unix socket. They need no Docker.
- The Compose model test calls ``docker compose config`` and is skipped when Docker is not installed.
- The end-to-end test runs the edge image in front of a real Claire process and a real sidecar process. It needs Docker and ``deno`` and runs only with ``CB_EDGE_TEST=1``, as the DrFed tests need their gate. No request goes to another host than the loopback address.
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

from claire.api.edge_listener import EDGE_PEER_HEADER, edge_socket_path
from claire.api.federation_internal import federation_socket_path, service_key_path
from claire.api.federation_routes import read_heartbeat
from claire.store import accounts as accounts_store
from claire.store import db as dbm
from claire.store import permalinks
from ops import cb_manuscript

ROOT = Path(__file__).resolve().parents[1]
SIDECAR_DIR = ROOT / "sidecar" / "fedify"
PROBE_SCRIPT = ROOT / "ops" / "federation_outside_probe.sh"
DOCKER = shutil.which("docker")
DENO = shutil.which("deno")
METADATA = "/.well-known/oauth-protected-resource"


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("CLAIRE_", "CB_"))}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _output(proc: subprocess.Popen) -> str:
    return proc.stdout.read() if proc.stdout is not None else ""


def _stop(proc: subprocess.Popen) -> str:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            return proc.communicate(timeout=30)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
    return proc.communicate()[0]


def _claire_env(tmp_path: Path, *, claire_port: int, authority: str, **extra: str) -> dict[str, str]:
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
        CLAIRE_FQDN=authority,
        CLAIRE_INJECT_TOKEN=secrets.token_urlsafe(32),
        CLAIRE_SECRET_KEY="77" * 32,
        CLAIRE_EDGE_LISTENER="1",
        PYTHONDONTWRITEBYTECODE="1",
        **extra,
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
    return env


def _start_claire(tmp_path: Path, env: dict[str, str]) -> subprocess.Popen:
    claire = subprocess.Popen([sys.executable, "-m", "claire_bible.cli", "serve-api"], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    sock_path = edge_socket_path(tmp_path / "data")
    deadline = time.monotonic() + 60
    # The socket file exists after the bind. The server accepts connections a short time later.
    while True:
        assert claire.poll() is None, _output(claire)
        assert time.monotonic() < deadline, "serve-api did not start in time"
        if sock_path.exists():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                try:
                    probe.connect(str(sock_path))
                    return claire
                except OSError:
                    pass
        time.sleep(0.2)


def test_e2e_edge_listener_gives_each_request_the_peer_address_that_the_edge_saw(tmp_path):
    claire_port = _free_port()
    authority = f"127.0.0.1:{claire_port}"
    # The Cloudflare filter reads the peer address: it shows which address Claire uses for a request of the edge listener.
    env = _claire_env(tmp_path, claire_port=claire_port, authority=authority, CLAIRE_CLOUDFLARE_IPS_ONLY="1")
    claire = _start_claire(tmp_path, env)
    sock_path = edge_socket_path(tmp_path / "data")
    try:
        assert (sock_path.stat().st_mode & 0o777) == 0o660
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock_path)), base_url=f"http://{authority}", timeout=10) as edge:
            # An address of Cloudflare: the request passes, and the answer has the marker of Claire.
            passed = edge.get(METADATA, headers={EDGE_PEER_HEADER: "104.16.0.1"})
            assert (passed.status_code, passed.headers["x-claire-server"], passed.json()["resource"]) == (200, "api", f"http://{authority}/mcp")
            # A public address that is not an address of Cloudflare: the filter refuses it, as for a direct connection from that address.
            refused = edge.get(METADATA, headers={EDGE_PEER_HEADER: "9.9.9.9"})
            assert (refused.status_code, "Direct public IP access" in refused.text) == (403, True)
            # A private address (the external reverse proxy on the LAN) passes.
            assert edge.get(METADATA, headers={EDGE_PEER_HEADER: "192.168.10.1"}).status_code == 200
            # No header, a value that is not an address, and two headers: 400. The listener does not guess an address.
            assert edge.get(METADATA).status_code == 400
            assert edge.get(METADATA, headers={EDGE_PEER_HEADER: "unknown"}).status_code == 400
            assert edge.get(METADATA, headers=[(EDGE_PEER_HEADER, "104.16.0.1"), (EDGE_PEER_HEADER, "9.9.9.9")]).status_code == 400
        # On the TCP listener the header has no meaning: the peer is the loopback address, and a public address in the header does not make the filter refuse the request.
        with httpx.Client(trust_env=False, timeout=10) as client:
            direct = client.get(f"http://{authority}{METADATA}", headers={EDGE_PEER_HEADER: "9.9.9.9"})
        assert direct.status_code == 200
    finally:
        _stop(claire)


def test_e2e_silvercord_page_of_a_private_document_on_the_edge_listener(tmp_path):
    """The Silvercord route gives a request to the workspace path again (``_dispatch_workspace``). On the edge listener that inner request must not go through the edge wrapper, which removed its header from the outer request: else each answer is 400 (support bundle sb_20261214_042935)."""
    claire_port = _free_port()
    authority = f"127.0.0.1:{claire_port}"
    env = _claire_env(tmp_path, claire_port=claire_port, authority=authority)
    conn = dbm.connect_existing(tmp_path / "data" / "claire.db")
    try:
        kb_id = int(conn.execute("SELECT id FROM knowledge_bases WHERE account_id=1 AND is_personal=1").fetchone()[0])
        conn.execute("UPDATE knowledge_bases SET is_public=0 WHERE id=?", (kb_id,))
        conn.execute("INSERT INTO documents (id, kb_id, url, title, raw_text, source_type, hidden, extraction_status) VALUES ('doc_private', ?, NULL, 'Private file', 'Text', 'pdf', 0, 'extracted')", (kb_id,))
        conn.execute("INSERT INTO documents (id, kb_id, url, title, raw_text, source_type, hidden, extraction_status) VALUES ('doc_hidden', ?, NULL, 'Hidden file', 'Text', 'pdf', 1, 'extracted')", (kb_id,))
        private_token = permalinks.ensure_document(conn, "doc_private", kb_id)
        hidden_token = permalinks.ensure_document(conn, "doc_hidden", kb_id)
        owner_session = accounts_store.create_account_session(conn, account_id=1, scope="owner")
        conn.commit()
    finally:
        conn.close()
    claire = _start_claire(tmp_path, env)
    sock_path = edge_socket_path(tmp_path / "data")
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(sock_path)), base_url=f"http://{authority}", timeout=10, follow_redirects=False) as edge:
            peer = {EDGE_PEER_HEADER: "192.168.10.1"}
            owner = {**peer, "Cookie": f"claire_session={owner_session}"}
            # The owner gets the page of the owner: the route of 정리본 추가 is only for the owner of a personal knowledge base.
            page = edge.get(f"/silvercord/{private_token}", headers=owner)
            assert page.status_code == 200, page.text[:200]
            docdata = json.loads(page.text.split('<script id="docdata" type="application/json">', 1)[1].split("</script>", 1)[0])
            assert docdata["silvercord"]["add_rendition_url"] is not None
            # A hidden document is a document of the owner too.
            assert edge.get(f"/silvercord/{hidden_token}", headers=owner).status_code == 200
            # A visitor gets the answer of the workspace path for a visitor (PERMALINKS.md rule 6): here the page of the namespace, without the mark of the item and without the document.
            visitor = edge.get(f"/silvercord/{private_token}", headers=peer)
            assert visitor.status_code == 200
            assert 'name="claire-open-item"' not in visitor.text and "Private file" not in visitor.text
            assert edge.get(f"/silvercord/{hidden_token}", headers=peer).status_code == 404
    finally:
        _stop(claire)


def test_cb_manuscript_edge_is_always_enabled_in_production_and_disabled_in_development(monkeypatch):
    monkeypatch.delenv("CB_EDGE", raising=False)
    validate = cb_manuscript._validate_edge
    assert validate({"CLAIRE_FQDN": "Claire.Example.com"}, environment="production") == "claire.example.com"
    with pytest.raises(cb_manuscript.ManuscriptError):
        validate({"CLAIRE_FQDN": "", "CLAIRE_PUBLIC_URL": "https://Claire.Example.com/"}, environment="production")
    # Legacy CB_EDGE values in an existing .env are ignored.
    assert validate({"CB_EDGE": "0", "CLAIRE_FQDN": "Claire.Example.com"}, environment="production") == "claire.example.com"
    assert validate({"CB_EDGE": "true", "CLAIRE_FQDN": "Claire.Example.com"}, environment="production") == "claire.example.com"
    assert validate({"CB_EDGE": "1", "CLAIRE_FQDN": "127.0.0.1:8766"}, environment="development") == ""
    assert validate({}, environment="development") == ""
    with pytest.raises(cb_manuscript.ManuscriptError):
        validate({"CLAIRE_FQDN": "", "CLAIRE_PUBLIC_URL": ""}, environment="production")


def test_edge_files_have_the_rules_of_the_reverse_proxy():
    routes = (ROOT / "ops" / "edge" / "claire" / "routes.conf").read_text(encoding="utf-8")
    # The five rules of FEDERATION.md Section 10, and no catch-all rule for /.well-known/.
    for rule in ("location = /.well-known/webfinger {", "location = /.well-known/nodeinfo {", "location ^~ /nodeinfo/ {", "location ^~ /ap/ {", "location ^~ /.well-known/apgateway/ {", "location / {"):
        assert rule in routes
    assert "location ^~ /.well-known/ {" not in routes and "location /.well-known/ " not in routes
    federation = (ROOT / "ops" / "edge" / "claire" / "federation_location.conf").read_text(encoding="utf-8")
    api = (ROOT / "ops" / "edge" / "claire" / "api_location.conf").read_text(encoding="utf-8")
    for text in (federation, api):
        # The Host and the path go without a change (no URI part in proxy_pass), and the edge gives the address of its peer.
        assert "proxy_set_header Host $http_host;" in text
        assert f"proxy_set_header {'X-Claire-Edge-Peer'} $remote_addr;" in text
        assert [line for line in text.splitlines() if line.startswith("proxy_pass ")] in (["proxy_pass http://$claire_federation_upstream;"], ["proxy_pass http://$claire_api_upstream;"])
        assert "proxy_cache" not in text and "sub_filter" not in text
    assert "client_max_body_size 1m;" in federation
    # Answers are not buffered (NDJSON, event streams). Each location of routes.conf sets the body limit and the request buffering (security review EDGE-1).
    assert "proxy_buffering off;" in api
    directives = [line for line in api.splitlines() if not line.startswith("#")]
    assert not [line for line in directives if line.startswith(("client_max_body_size", "proxy_request_buffering"))]
    dockerfile = (ROOT / "ops" / "edge" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM nginx:1.30.9-alpine" in dockerfile
    assert 'NGINX_ENVSUBST_FILTER="^CLAIRE_EDGE_"' in dockerfile

    edge_tmpl = (ROOT / "ops" / "edge" / "templates" / "edge.conf.template").read_text(encoding="utf-8")
    assert "${CLAIRE_EDGE_APP_HOST}" in edge_tmpl
    assert "${CLAIRE_EDGE_HANDLE_HOST}" in edge_tmpl
    assert "${CLAIRE_EDGE_AUTH_HOST}" not in edge_tmpl
    assert "${CLAIRE_EDGE_CF_ONLY}" not in edge_tmpl
    assert "cloudflare_ips.conf" not in edge_tmpl
    assert "rauthy_location.conf" not in edge_tmpl
    assert "include claire/routes.conf;" in edge_tmpl
    assert not (ROOT / "ops" / "edge" / "claire" / "rauthy_location.conf").exists()
    assert not (ROOT / "ops" / "edge" / "claire" / "cloudflare_ips.conf").exists()
    assert not (ROOT / "ops" / "edge" / "rauthy_vhost.conf.example").exists()


def _nginx_size_bytes(value: str) -> int:
    units = {"k": 1024, "m": 1024 * 1024}
    return int(value[:-1]) * units[value[-1]] if value[-1] in units else int(value)


def test_edge_body_limits_and_request_buffering_follow_the_limits_of_claire():
    """Security review EDGE-1: the edge reads the whole body before Claire gets the request, except on the upload/ingest paths, and its body limit on each path of Claire is the limit of Claire."""
    import re

    from claire.api import security

    routes = (ROOT / "ops" / "edge" / "claire" / "routes.conf").read_text(encoding="utf-8")
    blocks = {
        (q_path or u_path): body
        for q_path, u_path, body in re.findall(r'location (?:=\s*|~\s*)?(?:"([^"]+)"|([^\s{]+))\s*\{\n(.*?)\n\}', routes, re.S)
    }
    api_blocks = {path: body for path, body in blocks.items() if "include claire/api_location.conf;" in body}
    ingest_prefix_re = r"^/(?:(?:@[A-Za-z0-9._-]+(?:/themes/[1-9][0-9]{0,18})?|themes/[1-9][0-9]{0,18}|kb/[1-9][0-9]{0,18})/)?(?:ingest|ingest-stream|reingest|reingest-stream)$"
    submit_client_re = r"^/api/client-extraction/sources/[^/]+/submit$"
    submit_v1_re = r"^/api/v1/extraction/sources/[^/]+/submit$"
    upload_limits = {
        "/api/federation/media": security.BodyLimitMiddleware._MEDIA_UPLOAD_MAX_BYTES,
        "/api/v1/media": security.BodyLimitMiddleware._MEDIA_UPLOAD_MAX_BYTES,
        "/api/v2/media": security.BodyLimitMiddleware._MEDIA_UPLOAD_MAX_BYTES,
        "/api/account/profile/avatar": security.BodyLimitMiddleware._PROFILE_MEDIA_MAX_BYTES,
        "/api/account/profile/header": security.BodyLimitMiddleware._PROFILE_MEDIA_MAX_BYTES,
        "/api/client-extraction/stage": security.STAGE_MULTIPART_MAX_BYTES,
        "/api/v1/extraction/stage": security.STAGE_MULTIPART_MAX_BYTES,
        ingest_prefix_re: security.INGEST_REQUEST_MAX_BYTES,
        "/api/v1/kbs/personal/ingest": security.INGEST_REQUEST_MAX_BYTES,
        "/api/v1/kbs/personal/ingest/stream": security.INGEST_REQUEST_MAX_BYTES,
        "/mcp": security.INGEST_REQUEST_MAX_BYTES,
        submit_client_re: security.INGEST_REQUEST_MAX_BYTES,
        submit_v1_re: security.INGEST_REQUEST_MAX_BYTES,
    }
    assert set(api_blocks) == {*upload_limits, "/"}
    for path, body in api_blocks.items():
        size = re.search(r"client_max_body_size (\S+);", body)
        assert size is not None, path
        if path == "/":
            assert _nginx_size_bytes(size.group(1)) == security.MAX_REQUEST_BODY
            assert "proxy_request_buffering" not in body  # nginx default: on
        else:
            assert _nginx_size_bytes(size.group(1)) == upload_limits[path], path
            assert "proxy_request_buffering off;" in body, path

    compiled_ingest_re = re.compile(ingest_prefix_re)
    for sample in ("/ingest", "/ingest-stream", "/reingest", "/reingest-stream", "/@alice/ingest-stream", "/themes/1/ingest", "/kb/1/reingest-stream", "/@alice/themes/2/ingest"):
        assert compiled_ingest_re.fullmatch(sample), sample
    assert re.compile(submit_client_re).fullmatch("/api/client-extraction/sources/doc_1/submit")
    assert re.compile(submit_v1_re).fullmatch("/api/v1/extraction/sources/doc_1/submit")

    edge_tmpl = (ROOT / "ops" / "edge" / "templates" / "edge.conf.template").read_text(encoding="utf-8")
    for line in (
        "client_header_timeout 15s;",
        "client_body_timeout 15s;",
        "limit_conn claire_edge_client 32;",
        "limit_conn claire_edge_peer 256;",
        "limit_conn_status 429;",
        "limit_req zone=claire_edge_req burst=60 nodelay;",
        "limit_req zone=claire_edge_peer_req burst=240 nodelay;",
        "limit_req_status 429;",
    ):
        assert line in edge_tmpl
    assert "limit_conn_zone $claire_edge_client zone=claire_edge_client:10m;" in edge_tmpl
    assert "limit_conn_zone $binary_remote_addr zone=claire_edge_peer:10m;" in edge_tmpl
    assert "limit_req_zone $claire_edge_client zone=claire_edge_req:10m rate=20r/s;" in edge_tmpl
    assert "limit_req_zone $binary_remote_addr zone=claire_edge_peer_req:10m rate=120r/s;" in edge_tmpl
    # envsubst replaces only CLAIRE_EDGE_* variables (Dockerfile): the nginx variables of the template have no such name.
    assert not re.findall(r"\$\{?CLAIRE_EDGE_(?!PORT|APP_HOST|HANDLE_HOST|API_SOCKET|FEDIFY|RESOLVER)", edge_tmpl)


@pytest.mark.skipif(DOCKER is None, reason="docker is not installed")
def test_compose_model_of_the_edge_has_one_host_port_and_one_mount():
    env = {**os.environ, "CB_ENV_FILE": ".env.example", "CB_EDGE_APP_HOST": "claire.example.com"}
    for key in ("CB_DATA_DIR", "CB_UID", "CB_GID", "CB_API_BIND", "CB_API_PORT", "CB_FEDIFY_PORT", "CB_IMAGE_TAG", "CB_PROJECT_NAME", "CLAIRE_ENVIRONMENT", "CB_DEV_ENV_FILE"):
        env.pop(key, None)
    base = [str(DOCKER), "compose", "--project-directory", str(ROOT), "--env-file", str(ROOT / ".env.example")]

    def model(*args: str, extra_env: dict[str, str] | None = None) -> dict:
        run_env = env if extra_env is None else {**env, **extra_env}
        result = subprocess.run([*base, *args, "config", "--format", "json"], cwd=ROOT, env=run_env, capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stderr[-4000:]
        return json.loads(result.stdout)["services"]

    # Production starts edge on CB_API_PORT and removes host ports from api and fedify.
    services = model("-f", str(ROOT / "docker-compose.yml"))
    edge = services["edge"]
    assert "profiles" not in edge
    assert [(port["target"], str(port["published"])) for port in edge["ports"]] == [(8080, "8765")]
    assert not services["api"].get("ports") and not services["fedify"].get("ports")
    assert services["api"]["environment"]["CLAIRE_EDGE_LISTENER"] == "1"
    # The edge gets the socket directory, the edge subdirectory of the log directory, the authority of the public origin, and no env file.
    assert [(volume["target"], volume["bind"]["create_host_path"]) for volume in edge["volumes"]] == [("/data/run", False), ("/logs", False)]
    assert edge["volumes"][0]["source"].endswith("/run")
    assert edge["volumes"][1]["source"].endswith("/var/log/edge")
    assert edge["environment"]["TZ"] == "UTC"
    assert edge["tmpfs"] == ["/tmp"]
    assert set(edge["environment"]) == {"TZ", "CLAIRE_EDGE_PORT", "CLAIRE_EDGE_APP_HOST", "CLAIRE_EDGE_HANDLE_HOST", "CLAIRE_EDGE_API_SOCKET", "CLAIRE_EDGE_FEDIFY", "CLAIRE_EDGE_RESOLVER"}
    assert edge["environment"]["CLAIRE_EDGE_APP_HOST"] == "claire.example.com"
    assert edge["environment"]["CLAIRE_EDGE_HANDLE_HOST"] == "claire.example.com"
    assert "rauthy" not in services
    assert "env_file" not in edge and edge["user"] == services["fedify"]["user"]

    # Development keeps direct host ports on api and fedify without starting edge.
    dev_services = model("--env-file", str(ROOT / ".env.dev.example"), "-f", str(ROOT / "docker-compose.yml"), "-f", str(ROOT / "docker-compose.dev.yml"), extra_env={"CB_DEV_ENV_FILE": ".env.dev.example"})
    assert "edge" not in dev_services
    assert "rauthy" not in dev_services
    assert dev_services["api"]["environment"]["CLAIRE_EDGE_LISTENER"] == "0"
    assert len(dev_services["api"]["ports"]) >= 2 and len(dev_services["fedify"]["ports"]) == 1


@pytest.mark.skipif(DOCKER is None or DENO is None or os.environ.get("CB_EDGE_TEST") != "1", reason="needs docker, deno, and CB_EDGE_TEST=1")
def test_e2e_edge_image_passes_the_readiness_checks_with_one_upstream(tmp_path):
    """The edge image in front of a real Claire process and a real sidecar process. The edge is the public origin: one port for all paths."""
    claire_port, sidecar_port, edge_port = _free_port(), _free_port(), _free_port()
    authority = f"127.0.0.1:{edge_port}"
    origin = f"http://{authority}"
    data_dir = tmp_path / "data"
    env = _claire_env(tmp_path, claire_port=claire_port, authority=authority)
    image = f"claire-bible-edge:test-{edge_port}"
    build = subprocess.run([str(DOCKER), "build", "-q", "-t", image, str(ROOT / "ops" / "edge")], capture_output=True, text=True, timeout=600)
    assert build.returncode == 0, build.stderr[-4000:]

    sock_path = federation_socket_path(data_dir)
    sidecar_db = data_dir / "fedify" / "fedify.db"
    sidecar_db.parent.mkdir(parents=True)
    claire = _start_claire(tmp_path, env)
    sidecar = None
    container = f"claire-edge-test-{edge_port}"
    # The edge subdirectory of the log directory: nginx writes /logs/error.log, and the image gives the file a date each UTC day.
    edge_log_dir = tmp_path / "log" / "edge"
    edge_log_dir.mkdir(parents=True)
    try:
        sidecar_env = {**_clean_env(), "NO_COLOR": "1", "CLAIRE_FEDIFY_SOCKET": str(sock_path), "CLAIRE_FEDIFY_SERVICE_KEY_FILE": str(service_key_path(data_dir)), "CLAIRE_FEDIFY_DB": str(sidecar_db), "CLAIRE_FEDIFY_HOST": "127.0.0.1", "CLAIRE_FEDIFY_PORT": str(sidecar_port)}
        command = [
            str(DENO), "run", "--frozen", "--cached-only",
            f"--allow-net=127.0.0.1,claire.internal:80,unix:{sock_path}",
            f"--allow-read={data_dir},{SIDECAR_DIR}",
            f"--allow-write={sidecar_db.parent},{sock_path}",
            "--allow-env=CLAIRE_FEDIFY_SOCKET,CLAIRE_FEDIFY_SERVICE_KEY_FILE,CLAIRE_FEDIFY_DB,CLAIRE_FEDIFY_HOST,CLAIRE_FEDIFY_PORT",
            "src/main.ts",
        ]  # fmt: skip
        # The edge container uses the network of the host, so that it reaches the sidecar process, and the user of the test, so that it can connect to the socket of Claire.
        run = subprocess.run(
            [
                str(DOCKER), "run", "-d", "--rm", "--name", container, "--network", "host", "--user", f"{os.getuid()}:{os.getgid()}", "--tmpfs", "/tmp",
                "-v", f"{data_dir / 'run'}:/data/run", "-v", f"{edge_log_dir}:/logs",
                "-e", f"CLAIRE_EDGE_PORT={edge_port}", "-e", f"CLAIRE_EDGE_APP_HOST={authority}", "-e", "CLAIRE_EDGE_API_SOCKET=/data/run/edge.sock",
                "-e", f"CLAIRE_EDGE_FEDIFY=127.0.0.1:{sidecar_port}", "-e", "CLAIRE_EDGE_RESOLVER=127.0.0.1",
                image,
            ],
            capture_output=True, text=True, timeout=120,
        )  # fmt: skip
        assert run.returncode == 0, run.stderr[-4000:]
        sidecar = subprocess.Popen(command, cwd=SIDECAR_DIR, env=sidecar_env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 120
        while (record := read_heartbeat(data_dir)) is None:
            assert sidecar.poll() is None, _output(sidecar)
            assert time.monotonic() < deadline, "no heartbeat"
            time.sleep(0.2)

        # Each self-check request of the sidecar went through the edge and came back with its path, its Host, and its signature.
        assert record["self_check"]["ok"] is True, record
        assert record["knowledge_self_check"]["failed_paths"] == [] and {form["result"] for form in record["knowledge_self_check"]["signed"].values()} == {"ok"}, record
        check = subprocess.run([sys.executable, "-m", "claire_bible.cli", "server", "check", "--federation", "--json"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90)
        items = {item["id"]: item for item in json.loads(check.stdout)["data"]["items"]}
        # Only the warning GF19 fails: no other server sent a request to this new server.
        assert [item_id for item_id, item in items.items() if not item["passed"]] == ["GF19"], check.stdout
        assert len(items) == 20

        # The federation paths of another host go to Claire, which gives 404: they are paths of the app host only.
        other_host = httpx.get(f"{origin}/ap/actors/server", headers={"Host": "other.example.com"}, timeout=10)
        assert "x-claire-fedify-server" not in other_host.headers and other_host.headers.get("x-claire-server") == "api"
        # A body over 1 MiB on an inbox path stops at the edge.
        assert httpx.post(f"{origin}/ap/inbox", content=b"x" * (1024 * 1024 + 1), headers={"Content-Type": "application/activity+json"}, timeout=30).status_code == 413

        probe = subprocess.run(["sh", str(PROBE_SCRIPT), origin], capture_output=True, text=True, timeout=120, env=_clean_env())
        assert probe.returncode == 0 and probe.stdout.splitlines()[-1] == "outside probe: PASS", probe.stdout + probe.stderr
    finally:
        logs = subprocess.run([str(DOCKER), "logs", container], capture_output=True, text=True, timeout=30)
        subprocess.run([str(DOCKER), "rm", "-f", container], capture_output=True, text=True, timeout=60)
        subprocess.run([str(DOCKER), "image", "rm", "-f", image], capture_output=True, text=True, timeout=60)
        if sidecar is not None:
            _stop(sidecar)
        _stop(claire)
        print(logs.stdout[-2000:], logs.stderr[-2000:])
