"""Unit and E2E tests for S1 yt-dlp SSRF isolation (``ytdlp_guarded_proxy``)."""

from __future__ import annotations

import base64
import http.server
import socket
import sys
import threading
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from claire.core.config import Settings
from claire.ingest.fetchers import http as http_mod
from claire.ingest.fetchers import video as video_mod
from claire.ingest.fetchers import ytdlp_proxy as proxy_mod
from claire.ingest.fetchers.ytdlp_proxy import ytdlp_guarded_proxy
from claire.laboratory import stt_hints
from claire.plugin_sdk.testing import load_plugin


def _make_settings(*, allow_private: bool = False, allowlist: str = "", **extra: Any) -> Settings:
    return Settings(
        _env_file=None,
        allow_private_networks=allow_private,
        private_network_allowlist=allowlist,
        ytdlp_extractor_args="",
        enable_video_transcription=True,
        **extra,
    )


def _proxy_parts(proxy_url: str) -> tuple[str, int, str]:
    parsed = urllib.parse.urlsplit(proxy_url)
    assert parsed.scheme == "http"
    assert parsed.hostname == "127.0.0.1"
    assert parsed.port is not None
    assert parsed.username == "claire"
    assert parsed.password
    creds = f"{parsed.username}:{parsed.password}".encode("utf-8")
    auth_header = "Basic " + base64.b64encode(creds).decode("ascii")
    return parsed.hostname, parsed.port, auth_header


def _raw_exchange(host: str, port: int, payload: bytes, *, timeout: float = 5.0) -> bytes:
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks)


def _start_http_server(handler_cls: type[http.server.BaseHTTPRequestHandler]) -> tuple[http.server.ThreadingHTTPServer, int]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _start_echo_server() -> tuple[socket.socket, int, threading.Event, threading.Thread]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(0.5)
    port = int(srv.getsockname()[1])
    stop = threading.Event()

    def _run() -> None:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(2.0)
                while True:
                    try:
                        data = conn.recv(4096)
                    except OSError:
                        break
                    if not data:
                        break
                    conn.sendall(b"echo:" + data)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return srv, port, stop, thread


def _stop_echo_server(srv: socket.socket, stop: threading.Event, thread: threading.Thread) -> None:
    stop.set()
    srv.close()
    thread.join(timeout=2.0)


# --- Auth and protocol hardening ---


def test_proxy_binds_loopback_with_ephemeral_secret_and_enforces_407() -> None:
    settings = _make_settings()
    with ytdlp_guarded_proxy(settings) as proxy_url_1, ytdlp_guarded_proxy(settings) as proxy_url_2:
        host1, port1, auth1 = _proxy_parts(proxy_url_1)
        _, port2, auth2 = _proxy_parts(proxy_url_2)
        assert auth1 != auth2
        assert port1 != port2

        missing_auth = _raw_exchange(host1, port1, b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
        assert missing_auth.startswith(b"HTTP/1.1 407 Proxy Authentication Required\r\n")
        assert b"Proxy-Authenticate: Basic" in missing_auth

        wrong_token = "Basic " + base64.b64encode(b"claire:wrong-secret").decode("ascii")
        wrong_auth = _raw_exchange(
            host1,
            port1,
            f"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nProxy-Authorization: {wrong_token}\r\n\r\n".encode("ascii"),
        )
        assert wrong_auth.startswith(b"HTTP/1.1 407 Proxy Authentication Required\r\n")

        dup_auth = _raw_exchange(
            host1,
            port1,
            f"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nProxy-Authorization: {auth1}\r\nProxy-Authorization: {auth1}\r\n\r\n".encode("ascii"),
        )
        assert dup_auth.startswith(b"HTTP/1.1 407 Proxy Authentication Required\r\n")

        digest_auth = _raw_exchange(
            host1,
            port1,
            b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nProxy-Authorization: Digest foo=bar\r\n\r\n",
        )
        assert digest_auth.startswith(b"HTTP/1.1 407 Proxy Authentication Required\r\n")


def test_proxy_rejects_smuggling_and_malformed_requests() -> None:
    settings = _make_settings()
    with ytdlp_guarded_proxy(settings) as proxy_url:
        host, port, auth = _proxy_parts(proxy_url)

        # Space before header colon
        bad_header = _raw_exchange(
            host,
            port,
            f"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nProxy-Authorization : {auth}\r\n\r\n".encode("ascii"),
        )
        assert bad_header.startswith(b"HTTP/1.1 400 Bad Request\r\n")

        # Conflicting Transfer-Encoding and Content-Length
        cl_te = _raw_exchange(
            host,
            port,
            (
                f"POST http://93.184.216.34/ HTTP/1.1\r\n"
                f"Host: 93.184.216.34\r\n"
                f"Proxy-Authorization: {auth}\r\n"
                f"Transfer-Encoding: chunked\r\n"
                f"Content-Length: 5\r\n\r\n"
                f"0\r\n\r\n"
            ).encode("ascii"),
        )
        assert cl_te.startswith(b"HTTP/1.1 400 Bad Request\r\n")

        # Conflicting duplicate Content-Length
        dup_cl = _raw_exchange(
            host,
            port,
            (
                f"POST http://93.184.216.34/ HTTP/1.1\r\n"
                f"Host: 93.184.216.34\r\n"
                f"Proxy-Authorization: {auth}\r\n"
                f"Content-Length: 5\r\n"
                f"Content-Length: 10\r\n\r\n"
                f"hello"
            ).encode("ascii"),
        )
        assert dup_cl.startswith(b"HTTP/1.1 400 Bad Request\r\n")


# --- SSRF blocking for HTTP and CONNECT ---


@pytest.mark.parametrize(
    "target_url",
    [
        "http://127.0.0.1:80/",
        "http://[::1]:80/",
        "http://[::ffff:127.0.0.1]:80/",
        "http://[::ffff:169.254.169.254]:80/",
        "http://10.0.0.1/",
        "http://192.168.1.10/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "file:///etc/passwd",
        "ftp://example.com/file.mp4",
        "gopher://127.0.0.1:6379/_INFO",
    ],
)
def test_http_blocks_private_loopback_mapped_imds_and_schemes(target_url: str) -> None:
    settings = _make_settings(allow_private=False)
    with ytdlp_guarded_proxy(settings) as proxy_url:
        host, port, auth = _proxy_parts(proxy_url)
        resp = _raw_exchange(
            host,
            port,
            f"GET {target_url} HTTP/1.1\r\nHost: blocked.test\r\nProxy-Authorization: {auth}\r\n\r\n".encode("ascii"),
        )
        assert resp.startswith(b"HTTP/1.1 403 Forbidden\r\n"), resp


@pytest.mark.parametrize(
    "imds_url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
    ],
)
def test_imds_stays_blocked_even_with_allow_private_and_allowlist(imds_url: str) -> None:
    settings = _make_settings(
        allow_private=True,
        allowlist="169.254.0.0/16,fd00:ec2::254,100.100.100.200",
    )
    with ytdlp_guarded_proxy(settings) as proxy_url:
        host, port, auth = _proxy_parts(proxy_url)
        resp = _raw_exchange(
            host,
            port,
            f"GET {imds_url} HTTP/1.1\r\nHost: imds.test\r\nProxy-Authorization: {auth}\r\n\r\n".encode("ascii"),
        )
        assert resp.startswith(b"HTTP/1.1 403 Forbidden\r\n"), resp


@pytest.mark.parametrize(
    ("connect_target", "allow_private", "expected_status"),
    [
        ("127.0.0.1:443", True, b"403 Forbidden"),
        ("[::1]:443", True, b"403 Forbidden"),
        ("[::ffff:127.0.0.1]:443", True, b"403 Forbidden"),
        ("[::ffff:169.254.169.254]:443", True, b"403 Forbidden"),
        ("169.254.169.254:443", True, b"403 Forbidden"),
        ("[fd00:ec2::254]:443", True, b"403 Forbidden"),
        ("100.100.100.200:443", True, b"403 Forbidden"),
        ("10.1.2.3:443", False, b"403 Forbidden"),
        ("[fe80::1%eth0]:443", True, b"403 Forbidden"),
        ("example.com:0", True, b"400 Bad Request"),
        ("example.com:70000", True, b"400 Bad Request"),
        ("example.com:abc", True, b"400 Bad Request"),
        ("[::1:443", True, b"400 Bad Request"),
    ],
)
def test_connect_blocks_unsafe_targets_and_bad_ports(
    connect_target: str,
    allow_private: bool,
    expected_status: bytes,
) -> None:
    settings = _make_settings(allow_private=allow_private, allowlist="169.254.169.254")
    with ytdlp_guarded_proxy(settings) as proxy_url:
        host, port, auth = _proxy_parts(proxy_url)
        resp = _raw_exchange(
            host,
            port,
            f"CONNECT {connect_target} HTTP/1.1\r\nHost: {connect_target}\r\nProxy-Authorization: {auth}\r\n\r\n".encode("ascii"),
        )
        assert expected_status in resp.split(b"\r\n", 1)[0], resp


# --- DNS pinning, allowlist honoring, header stripping, CONNECT tunneling ---


def test_http_resolves_once_pins_ip_and_strips_proxy_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    received_headers: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            received_headers.clear()
            for key, value in self.headers.items():
                received_headers[key.lower()] = value
            body = b"pinned-ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Proxy-Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server, upstream_port = _start_http_server(Handler)
    resolve_calls: list[str] = []

    def fake_resolver(hostname: str) -> list[str]:
        resolve_calls.append(hostname)
        if len(resolve_calls) == 1:
            return ["127.0.0.1"]
        return ["169.254.169.254"]

    monkeypatch.setattr(http_mod, "system_resolver", fake_resolver)
    settings = _make_settings(allow_private=False, allowlist="pinned.local")
    try:
        with ytdlp_guarded_proxy(settings) as proxy_url:
            host, port, auth = _proxy_parts(proxy_url)
            req = (
                f"GET http://pinned.local:{upstream_port}/hello?x=1 HTTP/1.1\r\n"
                f"Host: pinned.local:{upstream_port}\r\n"
                f"Proxy-Authorization: {auth}\r\n"
                f"Proxy-Connection: keep-alive\r\n"
                f"Connection: X-Hop-Secret\r\n"
                f"X-Hop-Secret: do-not-forward\r\n"
                f"X-Keep: yes\r\n\r\n"
            ).encode("ascii")
            resp = _raw_exchange(host, port, req)
    finally:
        server.shutdown()
        server.server_close()

    assert resolve_calls == ["pinned.local"]
    assert resp.startswith(b"HTTP/1.0 200 OK\r\n") or resp.startswith(b"HTTP/1.1 200 OK\r\n")
    assert resp.endswith(b"pinned-ok")
    assert "proxy-authorization" not in received_headers
    assert "proxy-connection" not in received_headers
    assert "x-hop-secret" not in received_headers
    assert received_headers.get("x-keep") == "yes"
    assert received_headers.get("host") == f"pinned.local:{upstream_port}"
    assert received_headers.get("connection") == "close"
    assert b"proxy-connection" not in resp.split(b"\r\n\r\n", 1)[0].lower()


def test_multi_record_dns_with_any_unsafe_ip_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    connected: list[tuple[str, int]] = []

    def fake_resolver(_hostname: str) -> list[str]:
        return ["93.184.216.34", "127.0.0.1"]

    def fake_connect(pinned_ip: str, port: int, timeout: float) -> socket.socket:
        connected.append((pinned_ip, port))
        raise AssertionError("Must not connect when any resolved IP fails policy")

    monkeypatch.setattr(http_mod, "system_resolver", fake_resolver)
    monkeypatch.setattr(proxy_mod, "_connect_pinned_ip", fake_connect)

    settings = _make_settings(allow_private=False)
    with ytdlp_guarded_proxy(settings) as proxy_url:
        host, port, auth = _proxy_parts(proxy_url)
        http_resp = _raw_exchange(
            host,
            port,
            f"GET http://rebind.example/ HTTP/1.1\r\nHost: rebind.example\r\nProxy-Authorization: {auth}\r\n\r\n".encode("ascii"),
        )
        conn_resp = _raw_exchange(
            host,
            port,
            f"CONNECT rebind.example:443 HTTP/1.1\r\nHost: rebind.example:443\r\nProxy-Authorization: {auth}\r\n\r\n".encode("ascii"),
        )

    assert http_resp.startswith(b"HTTP/1.1 403 Forbidden\r\n")
    assert conn_resp.startswith(b"HTTP/1.1 403 Forbidden\r\n")
    assert connected == []


def test_connect_tunnels_bidirectionally_and_pins_resolved_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    echo_srv, echo_port, echo_stop, echo_thread = _start_echo_server()
    resolve_calls: list[str] = []

    def fake_resolver(hostname: str) -> list[str]:
        resolve_calls.append(hostname)
        if len(resolve_calls) == 1:
            return ["127.0.0.1"]
        return ["169.254.169.254"]

    monkeypatch.setattr(http_mod, "system_resolver", fake_resolver)
    settings = _make_settings(allow_private=False, allowlist="tunnel.local")
    try:
        with ytdlp_guarded_proxy(settings) as proxy_url:
            host, port, auth = _proxy_parts(proxy_url)
            with socket.create_connection((host, port), timeout=5.0) as client:
                client.settimeout(5.0)
                # Include pipelined payload after CONNECT headers to verify leftover forwarding.
                req = (
                    f"CONNECT tunnel.local:{echo_port} HTTP/1.1\r\n"
                    f"Host: tunnel.local:{echo_port}\r\n"
                    f"Proxy-Authorization: {auth}\r\n\r\n"
                    f"first"
                ).encode("ascii")
                client.sendall(req)
                buf = b""
                while b"\r\n\r\n" not in buf:
                    buf += client.recv(4096)
                head, rest = buf.split(b"\r\n\r\n", 1)
                assert head == b"HTTP/1.1 200 Connection Established"
                first_reply = rest
                while len(first_reply) < len(b"echo:first"):
                    first_reply += client.recv(4096)
                assert first_reply == b"echo:first"
                client.sendall(b"second")
                second_reply = client.recv(4096)
                assert second_reply == b"echo:second"
                client.shutdown(socket.SHUT_WR)
    finally:
        _stop_echo_server(echo_srv, echo_stop, echo_thread)

    assert resolve_calls == ["tunnel.local"]


def test_clean_shutdown_closes_socket_and_joins_threads() -> None:
    settings = _make_settings()
    with ytdlp_guarded_proxy(settings) as proxy_url:
        host, port, _ = _proxy_parts(proxy_url)
        with socket.create_connection((host, port), timeout=2.0):
            pass

    proxy_threads = [t for t in threading.enumerate() if t.name.startswith("claire-ytdlp-proxy-") and t.is_alive()]
    assert proxy_threads == []
    with pytest.raises(OSError):
        with socket.create_connection((host, port), timeout=1.0):
            pass


def test_connection_limit_returns_503() -> None:
    settings = _make_settings(allow_private=False)
    server = proxy_mod._GuardedProxyServer(settings, max_connections=1)
    server.start()
    try:
        host, port, _ = _proxy_parts(server.proxy_url)
        blocker = socket.create_connection((host, port), timeout=2.0)
        try:
            # Give accept thread a moment to occupy the single slot.
            busy_resp = b""
            for _ in range(10):
                resp = _raw_exchange(host, port, b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
                if resp.startswith(b"HTTP/1.1 503 "):
                    busy_resp = resp
                    break
            assert busy_resp.startswith(b"HTTP/1.1 503 Service Unavailable\r\n")
        finally:
            blocker.close()
    finally:
        server.close()


# --- E2E: real HTTP client and yt_dlp.YoutubeDL through live loopback proxy ---


def test_e2e_httpx_and_ytdlp_through_live_proxy_and_redirect_ssrf_block(monkeypatch: pytest.MonkeyPatch) -> None:
    secret_hits: list[str] = []
    seen_auth_headers: list[str | None] = []

    class MockHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen_auth_headers.append(self.headers.get("Proxy-Authorization"))
            if self.path == "/ok":
                body = b"hello-from-allowed-origin"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/redirect-to-imds":
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path == "/redirect-to-secret":
                self.send_response(302)
                self.send_header("Location", f"http://secret.blocked:{upstream_port}/secret")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path == "/secret":
                secret_hits.append(self.path)
                body = b"top-secret"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server, upstream_port = _start_http_server(MockHandler)

    def fake_resolver(hostname: str) -> list[str]:
        if hostname in ("allowed.local", "secret.blocked"):
            return ["127.0.0.1"]
        raise OSError(f"unexpected host: {hostname}")

    monkeypatch.setattr(http_mod, "system_resolver", fake_resolver)
    settings = _make_settings(allow_private=False, allowlist="allowed.local")
    try:
        with ytdlp_guarded_proxy(settings) as proxy_url:
            with httpx.Client(proxy=proxy_url, follow_redirects=True, trust_env=False, timeout=5.0) as client:
                ok_resp = client.get(f"http://allowed.local:{upstream_port}/ok")
                assert ok_resp.status_code == 200
                assert ok_resp.text == "hello-from-allowed-origin"

                imds_redirect = client.get(f"http://allowed.local:{upstream_port}/redirect-to-imds")
                assert imds_redirect.status_code == 403

                secret_redirect = client.get(f"http://allowed.local:{upstream_port}/redirect-to-secret")
                assert secret_redirect.status_code == 403

            import yt_dlp
            from yt_dlp.networking import Request
            from yt_dlp.networking.exceptions import HTTPError as YtdlpHTTPError

            with yt_dlp.YoutubeDL({"proxy": proxy_url, "quiet": True, "no_warnings": True}) as ydl:
                ok_ytdlp = ydl.urlopen(Request(f"http://allowed.local:{upstream_port}/ok")).read()
                assert ok_ytdlp == b"hello-from-allowed-origin"

                with pytest.raises(YtdlpHTTPError) as exc_info:
                    ydl.urlopen(Request(f"http://allowed.local:{upstream_port}/redirect-to-secret"))
                assert exc_info.value.status == 403
    finally:
        server.shutdown()
        server.server_close()

    assert secret_hits == []
    assert seen_auth_headers
    assert all(header is None for header in seen_auth_headers)


# --- Call-site wiring verification ---


def test_video_fetch_wires_proxy_to_metadata_and_audio_downloads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("claire.ingest.fetchers.http.check_url_safety", lambda *_a, **_k: None)
    monkeypatch.setattr("claire.ingest.fetchers.video.find_ffmpeg_executable", lambda _n: "/usr/bin/ffmpeg")
    monkeypatch.setattr("claire.ingest.fetchers.video.get_transcript_provider", lambda *_a, **_k: SimpleNamespace(transcribe=lambda *_a, **_k: SimpleNamespace(full_text="ok", segments=[], duration_sec=5.0)))

    seen_proxies: list[str | None] = []

    class RecordingYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts
            seen_proxies.append(opts.get("proxy"))

        def __enter__(self) -> RecordingYDL:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
            return {"title": "Video", "duration": 10.0}

        def download(self, _urls: list[str]) -> None:
            if "ba[protocol!*=dash]" in self.opts.get("format", ""):
                raise RuntimeError("trigger fallback")
            outtmpl = Path(self.opts["outtmpl"])
            (outtmpl.parent / "audio.mp4").write_bytes(b"audio")

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=RecordingYDL))
    settings = _make_settings(CLAIRE_DB_PATH=str(tmp_path / "claire.db"))
    doc = video_mod.fetch_video("https://video.example.test/talk.mp4", settings=settings)

    assert doc.meta["is_stt"] is True
    assert len(seen_proxies) == 3  # metadata + primary audio + fallback audio
    assert all(p and p.startswith("http://claire:") and "@127.0.0.1:" in p for p in seen_proxies)
    assert seen_proxies[1] == seen_proxies[2]


def test_stt_hints_download_audio_wires_proxy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("claire.ingest.fetchers.http.check_url_safety", lambda *_a, **_k: None)
    monkeypatch.setattr("claire.core.config.find_ffmpeg_executable", lambda _n: "/usr/bin/ffmpeg")

    seen_proxies: list[str | None] = []

    class RecordingYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts
            seen_proxies.append(opts.get("proxy"))

        def __enter__(self) -> RecordingYDL:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
            return {"duration": 12.0}

        def download(self, _urls: list[str]) -> None:
            outtmpl = Path(self.opts["outtmpl"])
            (outtmpl.parent / "audio.mp4").write_bytes(b"audio")

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=RecordingYDL))
    settings = _make_settings(CLAIRE_DB_PATH=str(tmp_path / "claire.db"))
    audio_path, duration = stt_hints.download_audio("https://video.example.test/talk.mp4", settings, tmp_path)

    assert audio_path.is_file()
    assert duration == 12.0
    assert len(seen_proxies) == 2
    assert all(p and p.startswith("http://claire:") and "@127.0.0.1:" in p for p in seen_proxies)
    assert seen_proxies[0] == seen_proxies[1]


def test_youtube_plugin_wires_proxy_to_metadata_and_audio_downloads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin_dir = Path(__file__).resolve().parents[1] / "plugins" / "ingest_adapter" / "claire.youtube"
    loaded = load_plugin(plugin_dir)
    loaded.install(monkeypatch)
    adapter = loaded.module("adapter")

    monkeypatch.setattr(adapter, "find_ffmpeg_executable", lambda _n: "/usr/bin/ffmpeg")
    monkeypatch.setattr(
        adapter,
        "get_transcript_provider",
        lambda *_a, **_k: SimpleNamespace(transcribe=lambda *_a, **_k: SimpleNamespace(full_text="yt ok", segments=[], duration_sec=8.0)),
    )

    seen_proxies: list[str | None] = []

    class RecordingYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts
            seen_proxies.append(opts.get("proxy"))

        def __enter__(self) -> RecordingYDL:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
            return {"title": "YT Video", "duration": 8.0}

        def download(self, _urls: list[str]) -> None:
            if "ba[protocol!*=dash]" in self.opts.get("format", ""):
                raise RuntimeError("trigger fallback")
            outtmpl = Path(self.opts["outtmpl"])
            (outtmpl.parent / "audio.mp4").write_bytes(b"audio")

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=RecordingYDL))
    settings = _make_settings(CLAIRE_DB_PATH=str(tmp_path / "claire.db"))
    info, _ = adapter.extract_youtube_ytdlp("https://www.youtube.com/watch?v=ti9FHqP1i-w", ["en"], settings)
    transcript, *_ = adapter.transcribe_youtube_audio(
        "https://www.youtube.com/watch?v=ti9FHqP1i-w",
        "https://youtube.com/watch?v=ti9FHqP1i-w",
        target_langs=["en"],
        settings=settings,
    )

    assert info["title"] == "YT Video"
    assert transcript == "yt ok"
    assert len(seen_proxies) == 3  # metadata + primary audio + fallback audio
    assert all(p and p.startswith("http://claire:") and "@127.0.0.1:" in p for p in seen_proxies)
    assert seen_proxies[1] == seen_proxies[2]


# --- Regressions: NO_PROXY bypass and upstream EOF/malformed 502 ---


def test_no_proxy_env_cannot_bypass_requests_curlcffi_or_urllib(monkeypatch: pytest.MonkeyPatch) -> None:
    import yt_dlp
    from yt_dlp.networking import Request
    from yt_dlp.networking.exceptions import HTTPError as YtdlpHTTPError
    from yt_dlp.networking.impersonate import ImpersonateTarget

    secret_hits: list[str] = []

    class SecretHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            secret_hits.append(self.path)
            body = b"secret"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server, upstream_port = _start_http_server(SecretHandler)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,*")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost,*")
    settings = _make_settings(allow_private=False, allowlist="")
    try:
        with ytdlp_guarded_proxy(settings) as proxy_url:
            # 1. Requests backend
            with yt_dlp.YoutubeDL({"proxy": proxy_url, "quiet": True, "no_warnings": True}) as ydl:
                proxy_mod.harden_ytdlp_proxy(ydl, proxy_url)
                with pytest.raises(YtdlpHTTPError) as exc_req:
                    ydl.urlopen(Request(f"http://127.0.0.1:{upstream_port}/secret"))
                assert exc_req.value.status == 403

            # 2. CurlCFFI impersonate backend
            with yt_dlp.YoutubeDL({"proxy": proxy_url, "quiet": True, "no_warnings": True}) as ydl:
                proxy_mod.harden_ytdlp_proxy(ydl, proxy_url)
                with pytest.raises(YtdlpHTTPError) as exc_curl:
                    ydl.urlopen(
                        Request(
                            f"http://127.0.0.1:{upstream_port}/secret",
                            extensions={"impersonate": ImpersonateTarget()},
                        )
                    )
                assert exc_curl.value.status == 403

            # 3. Urllib legacy backend
            with yt_dlp.YoutubeDL(
                {"proxy": proxy_url, "quiet": True, "no_warnings": True, "compat_opts": {"prefer-legacy-http-handler"}}
            ) as ydl:
                proxy_mod.harden_ytdlp_proxy(ydl, proxy_url)
                with pytest.raises(YtdlpHTTPError) as exc_urllib:
                    ydl.urlopen(Request(f"http://127.0.0.1:{upstream_port}/secret"))
                assert exc_urllib.value.status == 403
    finally:
        server.shutdown()
        server.server_close()

    assert secret_hits == []


def test_upstream_eof_and_malformed_response_return_502(monkeypatch: pytest.MonkeyPatch) -> None:
    def _start_raw_server(reply: bytes | None) -> tuple[socket.socket, int, threading.Event, threading.Thread]:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        srv.settimeout(0.5)
        port = int(srv.getsockname()[1])
        stop = threading.Event()

        def _run() -> None:
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                with conn:
                    conn.settimeout(1.0)
                    if reply is not None:
                        try:
                            conn.recv(4096)
                            conn.sendall(reply)
                        except OSError:
                            pass

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        return srv, port, stop, thread

    eof_srv, eof_port, eof_stop, eof_thread = _start_raw_server(None)
    bad_srv, bad_port, bad_stop, bad_thread = _start_raw_server(
        b"HTTP/1.1 200 OK\r\nBad Header : val\r\n\r\n"
    )
    monkeypatch.setattr(http_mod, "system_resolver", lambda _h: ["127.0.0.1"])
    settings = _make_settings(allow_private=False, allowlist="quirky.local")
    try:
        with ytdlp_guarded_proxy(settings) as proxy_url:
            host, port, auth = _proxy_parts(proxy_url)
            eof_resp = _raw_exchange(
                host,
                port,
                f"GET http://quirky.local:{eof_port}/ HTTP/1.1\r\nHost: quirky.local:{eof_port}\r\nProxy-Authorization: {auth}\r\n\r\n".encode("ascii"),
            )
            bad_resp = _raw_exchange(
                host,
                port,
                f"GET http://quirky.local:{bad_port}/ HTTP/1.1\r\nHost: quirky.local:{bad_port}\r\nProxy-Authorization: {auth}\r\n\r\n".encode("ascii"),
            )
    finally:
        _stop_echo_server(eof_srv, eof_stop, eof_thread)
        _stop_echo_server(bad_srv, bad_stop, bad_thread)

    assert eof_resp.startswith(b"HTTP/1.1 502 Bad Gateway\r\n"), eof_resp
    assert bad_resp.startswith(b"HTTP/1.1 502 Bad Gateway\r\n"), bad_resp
