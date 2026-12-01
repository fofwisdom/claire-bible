"""The Rauthy admin gate of the edge (``ops/edge/templates/edge.conf.template``) in a real Nginx.

The test runs the edge image base (``nginx:1.30.7-alpine``) with the files of ``ops/edge`` and one stub process in a second container. The stub is Claire on the Unix socket of the edge and Rauthy on ``rauthy:8080``; it writes each request that it gets to a log. A text check of the template cannot find faults of the Nginx run time: the ``auth_request`` subrequest shares the cached variables of the main request, and the ``error_page`` of a named location needs ``recursive_error_pages`` on the level of the first redirect. Both faults gave a template with the correct text.

Needs Docker and the local images ``nginx:1.30.7-alpine`` and ``python:3.15.2-slim``. Runs only with ``CB_EDGE_TEST=1``, as the other edge tests. No request goes to another host than the loopback address.
"""

from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
EDGE_DIR = ROOT / "ops" / "edge"
DOCKER = shutil.which("docker")
NGINX_IMAGE = "nginx:1.30.7-alpine"
STUB_IMAGE = "python:3.15.2-slim"
APP_HOST = "claire.test"
AUTH_HOST = "auth.claire.test"
GOOD_COOKIE = "__Host-claire_rauthy_gate=good"

pytestmark = pytest.mark.skipif(DOCKER is None or os.environ.get("CB_EDGE_TEST") != "1", reason="needs docker and CB_EDGE_TEST=1")

_STUB = r'''
import os, socketserver, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
LOG = "/run/stub/requests.log"
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        who = self.server.who
        with open(LOG, "a") as f:
            f.write(f"{who} {self.command} {self.path} host={self.headers.get('Host')}\n")
        if who == "claire" and self.path.startswith("/_claire_gate/check"):
            ok = "__Host-claire_rauthy_gate=good" in (self.headers.get("Cookie") or "")
            self.send_response(204 if ok else 401); self.send_header("Content-Length", "0"); self.end_headers(); return
        body = f"{who} {self.path}\n".encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    do_POST = do_GET
    do_PUT = do_GET
    def log_message(self, *a): pass
class U(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    def get_request(self):
        r, _ = super().get_request(); return r, ("unix", 0)
class T(socketserver.ThreadingMixIn, HTTPServer): pass
p = "/run/stub/claire.sock"
if os.path.exists(p): os.unlink(p)
u = U(p, H); u.who = "claire"; os.chmod(p, 0o777)
t = T(("0.0.0.0", 8080), H); t.who = "rauthy"
threading.Thread(target=u.serve_forever, daemon=True).start()
t.serve_forever()
'''


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check, timeout=120)


@pytest.fixture
def edge(tmp_path: Path):
    run_dir = tmp_path / "stub"
    run_dir.mkdir()
    run_dir.chmod(0o777)
    # nginx.conf writes the error log also to /logs/error.log (the edge subdirectory of the log directory).
    log_dir = tmp_path / "edge-log"
    log_dir.mkdir()
    log_dir.chmod(0o777)
    (run_dir / "stub.py").write_text(_STUB, encoding="utf-8")
    suffix = secrets.token_hex(4)
    network = f"cb-edge-gate-{suffix}"
    stub_name = f"cb-edge-gate-stub-{suffix}"
    edge_name = f"cb-edge-gate-edge-{suffix}"
    port = _free_port()
    _docker("network", "create", network)
    try:
        _docker("run", "-d", "--name", stub_name, "--network", network, "--network-alias", "rauthy", "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{run_dir}:/run/stub", STUB_IMAGE, "python", "/run/stub/stub.py")
        _docker(
            "run", "-d", "--name", edge_name, "--network", network, "-p", f"127.0.0.1:{port}:8080",
            "-v", f"{run_dir}:/run/stub",
            "-v", f"{log_dir}:/logs",
            "-v", f"{EDGE_DIR / 'nginx.conf'}:/etc/nginx/nginx.conf:ro",
            "-v", f"{EDGE_DIR / 'claire'}:/etc/nginx/claire:ro",
            "-v", f"{EDGE_DIR / 'templates'}:/etc/nginx/templates:ro",
            "-e", "NGINX_ENVSUBST_OUTPUT_DIR=/tmp", "-e", "NGINX_ENVSUBST_FILTER=^CLAIRE_EDGE_",
            "-e", "CLAIRE_EDGE_PORT=8080", "-e", f"CLAIRE_EDGE_APP_HOST={APP_HOST}", "-e", f"CLAIRE_EDGE_AUTH_HOST={AUTH_HOST}", "-e", "CLAIRE_EDGE_CF_ONLY=0",
            "-e", "CLAIRE_EDGE_API_SOCKET=/run/stub/claire.sock", "-e", "CLAIRE_EDGE_FEDIFY=rauthy:8080", "-e", "CLAIRE_EDGE_RESOLVER=127.0.0.11",
            NGINX_IMAGE,
        )
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 30
        while True:
            try:
                if httpx.get(f"{base}/auth/v1/health", headers={"Host": AUTH_HOST}, timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                pytest.fail("the edge did not start:\n" + _docker("logs", edge_name, check=False).stderr[-2000:])
            time.sleep(0.3)
        (run_dir / "requests.log").write_text("", encoding="utf-8")
        yield base, run_dir / "requests.log", edge_name
    finally:
        _docker("rm", "-f", edge_name, stub_name, check=False)
        _docker("network", "rm", network, check=False)


def _get(base: str, path: str, *, host: str = AUTH_HOST, cookie: str | None = None) -> int:
    headers = {"Host": host}
    if cookie:
        headers["Cookie"] = cookie
    return httpx.get(f"{base}{path}", headers=headers, timeout=10, follow_redirects=False).status_code


def _take_log(log: Path) -> list[str]:
    lines = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
    log.write_text("", encoding="utf-8")
    return lines


ADMIN_PATHS = ("/auth/v1/admin", "/auth/v1/admin/users", "/auth/v1/users", "/auth/v1/clients", "/auth/v1/roles", "/auth/v1/sessions")


def test_edge_gates_rauthy_admin_paths_with_the_check_of_claire(edge) -> None:
    base, log, edge_name = edge

    # Without a gate cookie, and with a cookie that Claire refuses: 404, and the check goes to Claire, not to Rauthy.
    for cookie in (None, "__Host-claire_rauthy_gate=bad"):
        for path in ADMIN_PATHS:
            assert _get(base, path, cookie=cookie) == 404, (path, cookie)
            assert _take_log(log) == [f"claire GET /_claire_gate/check host={APP_HOST}"], (path, cookie)

    # With a gate cookie that Claire accepts: the request goes to Rauthy after the check.
    for path in ADMIN_PATHS:
        assert _get(base, path, cookie=GOOD_COOKIE) == 200, path
        assert _take_log(log) == [f"claire GET /_claire_gate/check host={APP_HOST}", f"rauthy GET {path} host={AUTH_HOST}"], path

    # The public OIDC and account paths of Rauthy need no gate and no check.
    for path in ("/auth/v1/.well-known/openid-configuration", "/auth/v1/oidc/authorize", "/auth/v1/account", "/auth/v1/users/usr-1"):
        assert _get(base, path) == 200, path
        assert _take_log(log) == [f"rauthy GET {path} host={AUTH_HOST}"], path

    # The handoff goes to Claire with the app host. The check path is internal: a client gets 404 and nothing goes upstream.
    assert _get(base, "/_claire_gate/enter?token=t") == 200
    assert _take_log(log) == [f"claire GET /_claire_gate/enter?token=t host={APP_HOST}"]
    assert _get(base, "/_claire_gate/check", cookie=GOOD_COOKIE) == 404
    assert _take_log(log) == []

    # The app host has no Rauthy routes: the admin path goes to Claire.
    assert _get(base, "/auth/v1/admin", host=APP_HOST) == 200
    assert _take_log(log) == [f"claire GET /auth/v1/admin host={APP_HOST}"]

    errors = [line for line in _docker("logs", edge_name, check=False).stderr.splitlines() if "[error]" in line or "[emerg]" in line]
    assert errors == []
