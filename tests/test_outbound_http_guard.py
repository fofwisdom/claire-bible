"""The shared outbound HTTP guard (``claire.ingest.fetchers.http``): DNS pinning, decoded body limit, total deadline, the outbound thread pool, and the guard of the web fallback chain (curl-cffi scrapling step, patchright Chromium).

All servers are local (127.0.0.1). A test that needs a name uses a patched ``socket.getaddrinfo``; no request leaves the host.
"""

from __future__ import annotations

import asyncio
import gzip
import socket
import threading
import time
import tracemalloc
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from claire.ingest.fetchers import http as http_mod
from claire.ingest.fetchers import web
from claire.ingest.fetchers.base import FetchError
from claire.ingest.fetchers.http import BlockedAddressError, ResponseTooLarge, SafeHttpClient, guarded_client

_REAL_GETADDRINFO = socket.getaddrinfo
BOMB = gzip.compress(b"\0" * (105 * 1024 * 1024))
PAGE = ("<html><head><title>Local page</title></head><body><p>" + "word " * 200 + "</p></body></html>").encode()


class _Server:
    """A local HTTP server. ``hits`` has the path and the Host header of each request."""

    def __init__(self) -> None:
        self.hits: list[tuple[str, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _send(self, status: int, headers: dict[str, str], body: bytes = b"") -> None:
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def _chunked(self, headers: dict[str, str], chunks: Iterator[bytes], delay: float = 0.0) -> None:
                self.send_response(200)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    for chunk in chunks:
                        self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                        self.wfile.flush()
                        if delay:
                            time.sleep(delay)
                    self.wfile.write(b"0\r\n\r\n")
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_GET(self) -> None:  # noqa: N802
                outer.hits.append((self.path, self.headers.get("Host", "")))
                if self.path == "/page":
                    self._send(200, {"Content-Type": "text/html; charset=utf-8"}, PAGE)
                elif self.path == "/bomb":
                    # A gzip body without Content-Length (chunked): 105 MB when decoded (> MAX_RESPONSE_BYTES = 100 MiB).
                    self._chunked({"Content-Type": "text/html", "Content-Encoding": "gzip"}, iter([BOMB[i:i + 8192] for i in range(0, len(BOMB), 8192)]))
                elif self.path == "/chunked":
                    self._chunked({"Content-Type": "text/plain"}, iter([b"x" * 65536] * 64))
                elif self.path == "/drip":
                    self._chunked({"Content-Type": "text/plain"}, iter([b"."] * 100), delay=0.1)
                elif self.path == "/slow-head":
                    # The status line, then one header byte at a time: the deadline must stop it before the head is complete.
                    try:
                        self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                        for _ in range(100):
                            self.wfile.write(b"X")
                            self.wfile.flush()
                            time.sleep(0.1)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                elif self.path == "/redirect-bomb":
                    self.send_response(302)
                    self.send_header("Location", "/page")
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Content-Length", str(len(BOMB)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(BOMB)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                elif self.path == "/to-metadata":
                    self._send(302, {"Location": "http://169.254.169.254/latest/meta-data/"})
                elif self.path == "/to-internal":
                    self._send(302, {"Location": "http://internal.test/secret"})
                elif self.path.startswith("/to-pinned"):
                    self._send(302, {"Location": f"http://pinned.test:{outer.port}/page"})
                else:
                    self._send(404, {"Content-Type": "text/plain"}, b"none")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def srv() -> Iterator[_Server]:
    server = _Server()
    yield server
    server.close()


def _names(answers: dict[str, list[str]], calls: list[str] | None = None):
    """A ``getaddrinfo`` that gives ``answers[host]`` (a list: one answer for each call, the last one stays) and records the names."""

    def fake(host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        if isinstance(host, str) and host in answers:
            if calls is not None:
                calls.append(host)
            queue = answers[host]
            address = queue.pop(0) if len(queue) > 1 else queue[0]
            family = socket.AF_INET6 if ":" in address else socket.AF_INET
            return [(family, socket.SOCK_STREAM, 6, "", (address, port or 0))]
        return _REAL_GETADDRINFO(host, port, *args, **kwargs)

    return fake


# --- PinnedTransport (SSRF-2) -----------------------------------------------------------------------


def test_pinned_transport_connects_to_the_checked_address_and_keeps_the_host(srv: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(socket, "getaddrinfo", _names({"pinned.test": ["127.0.0.1"]}, calls))
    with guarded_client(allow_private_networks=False, private_network_allowlist=["127.0.0.1"]) as client:
        response = client.get(f"http://pinned.test:{srv.port}/page")
    assert response.status_code == 200 and response.content == PAGE
    # The request went to the checked address with the Host header of the URL. The name was resolved by the guard (hook and connect), never by the connection itself.
    assert srv.hits == [("/page", f"pinned.test:{srv.port}")]
    assert calls == ["pinned.test", "pinned.test"]


def test_pinned_transport_refuses_a_changed_dns_answer_at_connect_time(srv: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    # DNS rebinding: the check before the request sees a public address, the connection would see loopback.
    calls: list[str] = []
    monkeypatch.setattr(socket, "getaddrinfo", _names({"rebind.test": ["93.184.216.34", "127.0.0.1"]}, calls))
    with guarded_client(allow_private_networks=True, private_network_allowlist=[]) as client, pytest.raises(BlockedAddressError, match="SSRF policy violation"):
        client.get(f"http://rebind.test:{srv.port}/page")
    assert calls == ["rebind.test", "rebind.test"]
    assert srv.hits == []


def test_feed_fetcher_refuses_a_changed_dns_answer_at_connect_time(srv: _Server) -> None:
    from claire.feeds.fetch import FeedFetcher

    answers = [{"93.184.216.34"}, {"127.0.0.1"}]
    fetcher = FeedFetcher(resolver=lambda _host: answers.pop(0) if len(answers) > 1 else answers[0])
    result = fetcher.fetch(f"http://feed.test:{srv.port}/page")
    assert (result.status, result.error) == (0, "blocked_address")
    assert srv.hits == []


def test_media_fetcher_refuses_a_changed_dns_answer_at_connect_time(srv: _Server) -> None:
    from claire.federation.media_proxy import MediaFetcher

    answers = [{"93.184.216.34"}, {"169.254.169.254"}]
    fetcher = MediaFetcher(image_max_bytes=1024, av_max_bytes=1024, user_agent="test", allow_private=True, resolver=lambda _host: answers.pop(0) if len(answers) > 1 else answers[0])
    result = fetcher.fetch(f"http://media.test:{srv.port}/a.png")
    assert (result.state, result.error) == ("failed", "blocked_address")
    assert srv.hits == []


# --- Decoded body limit (FILE-2) ----------------------------------------------------------------------


def test_safe_http_client_stops_a_gzip_bomb_at_the_decoded_limit(srv: _Server) -> None:
    client = SafeHttpClient(max_size=1024 * 1024, private_network_allowlist=["127.0.0.1"])
    tracemalloc.start()
    try:
        with pytest.raises(ResponseTooLarge, match="Response too large"):
            client.get(f"{srv.base}/bomb")
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # 105 MB of decoded data, but the read stopped near the limit of 1 MiB.
    assert peak < 8 * 1024 * 1024, peak


def test_chunked_body_without_length_stops_at_the_limit(srv: _Server) -> None:
    # 4 MiB in chunks, no Content-Length: SafeHttpClient and a plain request of guarded_client both stop.
    with pytest.raises(ResponseTooLarge):
        SafeHttpClient(max_size=1024 * 1024, private_network_allowlist=["127.0.0.1"]).get(f"{srv.base}/chunked")
    with guarded_client(private_network_allowlist=["127.0.0.1"], max_body_bytes=1024 * 1024) as client, pytest.raises(ResponseTooLarge):
        client.get(f"{srv.base}/chunked")
    with guarded_client(private_network_allowlist=["127.0.0.1"], max_body_bytes=8 * 1024 * 1024) as client:
        assert len(client.get(f"{srv.base}/chunked").content) == 4 * 1024 * 1024


def test_the_body_of_a_redirect_answer_has_the_limit(srv: _Server) -> None:
    # httpx reads the body of each redirect answer before it follows it; the guarded client reads it with the limit.
    with guarded_client(private_network_allowlist=["127.0.0.1"], max_body_bytes=1024 * 1024, follow_redirects=True) as client, pytest.raises(ResponseTooLarge):
        client.get(f"{srv.base}/redirect-bomb")


def test_read_limited_refuses_an_unknown_content_coding() -> None:
    class _Stream(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield b"abc"

    response = httpx.Response(200, headers={"content-encoding": "br"}, stream=_Stream())
    with pytest.raises(FetchError, match="Unsupported content encoding"):
        http_mod.read_limited(response, 1024)


# --- Total deadline (SSRF-3) --------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/drip", "/slow-head"])
def test_the_total_deadline_stops_a_slow_server(srv: _Server, path: str) -> None:
    client = SafeHttpClient(timeout=5.0, deadline=1.0, private_network_allowlist=["127.0.0.1"])
    start = time.monotonic()
    with pytest.raises(FetchError, match="deadline"):
        client.get(f"{srv.base}{path}")
    # Each read had 5 seconds, but the request as a whole stopped at its deadline of 1 second.
    assert time.monotonic() - start < 3.0


def test_run_outbound_uses_its_own_bounded_pool() -> None:
    running = 0
    peak = 0
    names: set[str] = set()
    lock = threading.Lock()

    def work() -> None:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
            names.add(threading.current_thread().name)
        time.sleep(0.05)
        with lock:
            running -= 1

    async def main() -> None:
        await asyncio.gather(*(http_mod.run_outbound(work) for _ in range(3 * http_mod.OUTBOUND_FETCH_WORKERS)))

    asyncio.run(main())
    assert peak <= http_mod.OUTBOUND_FETCH_WORKERS
    assert names and all(name.startswith("claire-outbound") for name in names)


# --- The web fallback chain (SSRF-1) --------------------------------------------------------------------


def _empty_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    from claire.ingest.registry import registry

    monkeypatch.setattr(registry, "_core", [])
    monkeypatch.setattr(registry, "_plugin_entries_fn", lambda: [])


def test_a_refusal_of_the_guard_stops_the_fetch_chain(srv: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    # The static step follows a redirect to an internal address: the guard refuses the hop, and neither scrapling nor Chromium runs.
    _empty_registry(monkeypatch)
    monkeypatch.setattr(http_mod, "_policy_from_settings", lambda *_a, **_k: (False, ["public.test"]))
    monkeypatch.setattr(socket, "getaddrinfo", _names({"public.test": ["127.0.0.1"], "internal.test": ["10.0.0.7"]}))
    fallbacks: list[str] = []
    monkeypatch.setattr(web, "_fetch_scrapling", lambda url: fallbacks.append("scrapling"))
    monkeypatch.setattr(web, "_fetch_cdp", lambda url: fallbacks.append("cdp"))
    with pytest.raises(BlockedAddressError, match="SSRF policy violation"):
        web.fetch_web(f"http://public.test:{srv.port}/to-internal")
    assert fallbacks == []
    assert [path for path, _host in srv.hits] == ["/to-internal"]
    # A URL that the guard refuses at once does not start any step.
    with pytest.raises(BlockedAddressError):
        web.fetch_web("http://169.254.169.254/latest/meta-data/")
    assert fallbacks == []


def test_scrapling_step_checks_and_pins_each_redirect_hop(srv: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("curl_cffi")
    monkeypatch.setattr(http_mod, "_policy_from_settings", lambda *_a, **_k: (False, ["127.0.0.1", "pinned.test"]))
    monkeypatch.setattr(socket, "getaddrinfo", _names({"pinned.test": ["127.0.0.1"]}))
    # curl resolves names itself; it can reach pinned.test (no real DNS name) only through the pinned address.
    result = web._fetch_scrapling(f"{srv.base}/to-pinned")
    assert result[0] == "Local page"
    assert srv.hits[-1] == ("/page", f"pinned.test:{srv.port}")
    with pytest.raises(BlockedAddressError, match="strictly denied"):
        web._fetch_scrapling(f"{srv.base}/to-metadata")
    with pytest.raises(ResponseTooLarge):
        web._curl_get_guarded(f"{srv.base}/bomb")


class _FakeRequest:
    def __init__(self, url: str, *, navigation: bool) -> None:
        self.url = url
        self.method = "GET"
        self.headers = {"user-agent": "test", "accept-encoding": "br"}
        self.post_data_buffer = None
        self._navigation = navigation
        self.frame = SimpleNamespace(parent_frame=None)

    def is_navigation_request(self) -> bool:
        return self._navigation


class _FakeRoute:
    def __init__(self) -> None:
        self.result: tuple[str, Any] | None = None

    def abort(self, reason: str = "") -> None:
        self.result = ("abort", reason)

    def fulfill(self, *, status: int, headers: dict[str, str], body: bytes) -> None:
        self.result = ("fulfill", (status, headers, body))


def _fake_sync_playwright(monkeypatch: pytest.MonkeyPatch, requests: list[_FakeRequest], seen: dict[str, Any], *, html: str = "<html><body>rendered</body></html>") -> None:
    patchright_sync = pytest.importorskip("patchright.sync_api")

    class _FakePage:
        def __init__(self) -> None:
            self.routes: list[tuple[str, Any]] = []

        def route(self, pattern: str, handler: Any) -> None:
            self.routes.append((pattern, handler))
            seen.setdefault("page_routes", []).append(pattern)

        def goto(self, url: str, **kwargs: Any) -> None:
            seen["goto"] = (url, kwargs)
            seen["routes"] = []
            handler = seen["context_handlers"][0]
            for request in requests:
                route = _FakeRoute()
                handler(route, request)
                seen["routes"].append(route.result)

        def wait_for_timeout(self, _ms: int) -> None:
            return None

        def content(self) -> str:
            return html

    class _FakeContext:
        def route(self, pattern: str, handler: Any) -> None:
            seen.setdefault("context_routes", []).append(pattern)
            seen.setdefault("context_handlers", []).append(handler)

        def new_page(self) -> _FakePage:
            return _FakePage()

        def close(self) -> None:
            seen["context_closed"] = True

    class _FakeBrowser:
        def new_context(self, **kwargs: Any) -> _FakeContext:
            seen["context_kwargs"] = kwargs
            return _FakeContext()

        def close(self) -> None:
            seen["browser_closed"] = True

    class _FakeChromium:
        def launch(self, **kwargs: Any) -> _FakeBrowser:
            seen["launch_kwargs"] = kwargs
            return _FakeBrowser()

    class _FakePlaywrightCtx:
        def __enter__(self) -> Any:
            return SimpleNamespace(chromium=_FakeChromium())

        def __exit__(self, *_args: Any) -> bool:
            return False

    monkeypatch.setattr(patchright_sync, "sync_playwright", lambda: _FakePlaywrightCtx())


def test_chromium_has_no_network_of_its_own_and_each_request_gets_the_guard(srv: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_mod, "_policy_from_settings", lambda *_a, **_k: (False, ["127.0.0.1"]))
    monkeypatch.setattr(web, "_system_chromium_executable", lambda: None)
    requests = [_FakeRequest(f"{srv.base}/page", navigation=True), _FakeRequest("http://10.1.2.3/x.png", navigation=False), _FakeRequest(f"{srv.base}/chunked", navigation=False)]
    seen: dict[str, Any] = {}
    _fake_sync_playwright(monkeypatch, requests, seen)
    assert web.render_html_cdp(f"{srv.base}/page", wait_seconds=0) == "<html><body>rendered</body></html>"
    launch_kwargs = seen["launch_kwargs"]
    assert launch_kwargs["headless"] is True and "executable_path" not in launch_kwargs
    flags = launch_kwargs["args"]
    expected_flags = {
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        f"--proxy-server={web._NO_NETWORK_PROXY}",
        "--proxy-bypass-list=<-loopback>",
        "--dns-prefetch-disable",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        "--webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--force-webrtc-ip-handling-policy",
    }
    assert expected_flags.issubset(set(flags))
    assert not any(flag.startswith(("--ignore-certificate-errors", "--ignore-ssl-errors", "--allow-insecure-localhost")) for flag in flags)
    assert seen["context_kwargs"] == {"user_agent": web.BROWSER_USER_AGENT, "service_workers": "block", "ignore_https_errors": False}
    assert seen["context_closed"] is True and seen["browser_closed"] is True
    main, internal, chunked = seen["routes"]
    assert main[0] == "fulfill" and main[1][0] == 200 and main[1][2] == PAGE
    assert "content-length" not in {k.lower() for k in main[1][1]}
    # A refused subresource is aborted; the page renders without it.
    assert internal == ("abort", "blockedbyclient")
    assert chunked[0] == "fulfill" and len(chunked[1][2]) == 4 * 1024 * 1024


def test_chromium_refusal_of_the_navigation_stops_the_chain(srv: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_mod, "_policy_from_settings", lambda *_a, **_k: (False, ["127.0.0.1"]))
    seen: dict[str, Any] = {}
    _fake_sync_playwright(monkeypatch, [_FakeRequest(f"{srv.base}/to-metadata", navigation=True)], seen)
    with pytest.raises(BlockedAddressError, match="strictly denied"):
        web._fetch_cdp(f"{srv.base}/to-metadata")
    assert seen["routes"] == [("abort", "blockedbyclient")]
    assert seen["context_closed"] is True and seen["browser_closed"] is True
    # The URL itself is checked before Chromium starts.
    seen.clear()
    with pytest.raises(BlockedAddressError):
        web.render_html_cdp("http://169.254.169.254/")
    assert seen == {}


def test_chromium_registers_context_route_and_caps_final_html_size_and_import_fallback(srv: _Server, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.setattr(http_mod, "_policy_from_settings", lambda *_a, **_k: (False, ["127.0.0.1"]))
    monkeypatch.setattr(web, "_system_chromium_executable", lambda: "/usr/bin/chromium")
    seen: dict[str, Any] = {}
    _fake_sync_playwright(monkeypatch, [], seen, html="x" * 100)
    assert web.render_html_cdp(f"{srv.base}/page", wait_seconds=0) == "x" * 100
    assert seen["launch_kwargs"]["executable_path"] == "/usr/bin/chromium"
    assert seen["context_routes"] == ["**/*"]
    assert seen["page_routes"] == ["**/*"]

    monkeypatch.setattr(web, "BROWSER_MAX_TOTAL_BYTES", 50)
    with pytest.raises(ResponseTooLarge, match="Rendered HTML too large"):
        web.render_html_cdp(f"{srv.base}/page", wait_seconds=0)

    monkeypatch.setitem(sys.modules, "patchright.sync_api", None)
    assert web.render_html_cdp(f"{srv.base}/page", wait_seconds=0) == ""


def test_curl_get_guarded_encodes_idn_for_curlopt_resolve(monkeypatch: pytest.MonkeyPatch) -> None:
    curl_requests = pytest.importorskip("curl_cffi.requests")
    from curl_cffi.const import CurlOpt

    monkeypatch.setattr(http_mod, "_policy_from_settings", lambda *_a, **_k: (False, ["93.184.216.34"]))
    monkeypatch.setattr(socket, "getaddrinfo", _names({"bücher.example": ["93.184.216.34"]}))
    recorded: list[dict[Any, Any]] = []

    class _FakeSession:
        def __init__(self, **_kwargs: Any) -> None:
            self.curl_options: dict[Any, Any] = {}

        def __enter__(self):
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

        def get(self, _url: str, **_kwargs: Any) -> Any:
            recorded.append(dict(self.curl_options))
            return SimpleNamespace(status_code=200, headers={"content-type": "text/plain"})

    monkeypatch.setattr(curl_requests, "Session", _FakeSession)
    status, _headers, _body, _final = web._curl_get_guarded("https://bücher.example/doc")
    assert status == 200
    assert recorded == [{CurlOpt.RESOLVE: ["xn--bcher-kva.example:443:93.184.216.34"]}]

    long_label = "a" * 70 + ".example"
    with pytest.raises(BlockedAddressError, match="invalid IDN hostname"):
        web._curl_get_guarded(f"https://{long_label}/doc")


def test_read_limited_wire_cap_and_multimember_gzip() -> None:
    class _Stream(httpx.SyncByteStream):
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = chunks

        def __iter__(self) -> Iterator[bytes]:
            yield from self._chunks

    # RFC 1952 multi-member gzip across chunks.
    m1 = gzip.compress(b"hello ")
    m2 = gzip.compress(b"world")
    resp = httpx.Response(200, headers={"content-encoding": "gzip"}, stream=_Stream([m1 + m2[:3], m2[3:]]))
    assert http_mod.read_limited(resp, 1024) == b"hello world"

    # Raw wire byte cap exceeded even when decoded bytes stay tiny.
    wire_cap = http_mod._raw_wire_limit(64)
    huge_raw = b"a" * (wire_cap + 1)
    resp_raw = httpx.Response(200, headers={"content-encoding": "gzip"}, stream=_Stream([huge_raw]))
    with pytest.raises(ResponseTooLarge, match="raw body exceeds"):
        http_mod.read_limited(resp_raw, 64)


def test_clients_disable_trust_env_and_cap_redirect_and_safe_client_sizes(monkeypatch: pytest.MonkeyPatch) -> None:
    from claire.feeds.fetch import FeedFetcher
    from claire.federation.media_proxy import MediaFetcher

    with guarded_client(private_network_allowlist=["127.0.0.1"]) as gc:
        assert gc.trust_env is False

    seen_trust_env: list[bool] = []
    real_client = httpx.Client

    class _InspectClient(real_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            seen_trust_env.append(kwargs.get("trust_env", True))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("claire.feeds.fetch.httpx.Client", _InspectClient)
    FeedFetcher(resolver=lambda _h: {"93.184.216.34"}, transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="ok"))).fetch("https://feed.example/rss.xml")
    assert seen_trust_env == [False]

    seen_trust_env.clear()
    monkeypatch.setattr("claire.federation.media_proxy.httpx.Client", _InspectClient)
    MediaFetcher(image_max_bytes=1024, av_max_bytes=1024, user_agent="t", resolver=lambda _h: {"93.184.216.34"}, transport=httpx.MockTransport(lambda _r: httpx.Response(200, headers={"content-type": "image/png"}, content=b"png"))).fetch("https://media.example/a.png")
    assert seen_trust_env == [False]

    # SafeHttpClient.get forwards max_size as max_body_bytes, and redirect body cap is tightly bounded at 64 KiB.
    captured: dict[str, Any] = {}
    with guarded_client(private_network_allowlist=["127.0.0.1"], max_body_bytes=1024 * 1024) as gc:
        redirect_resp = httpx.Response(302, headers={"location": "https://example.com/next"}, stream=httpx.ByteStream(b"x" * (http_mod.MAX_REDIRECT_BODY_BYTES + 1)))
        with pytest.raises(ResponseTooLarge):
            getattr(gc, "_limit_redirect_body")(redirect_resp)

    monkeypatch.setattr(socket, "getaddrinfo", _names({"public.example": ["93.184.216.34"]}))
    real_guarded_client = http_mod.guarded_client

    def _spy_guarded_client(**kwargs: Any):
        captured.update(kwargs)
        return real_guarded_client(**kwargs)

    monkeypatch.setattr(http_mod, "guarded_client", _spy_guarded_client)
    SafeHttpClient(max_size=12345).get("https://public.example/ok", transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="ok")))
    assert captured["max_body_bytes"] == 12345
