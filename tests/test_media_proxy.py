"""Media proxy of the federation client (FEDERATION_REMOTE_READING_DESIGN.md Sections 7.2 and 9.1, unit FP4-7): the fetch of remote media against a local HTTP server (external interface), the media token, and the cache records in ``client.db`` (I/O)."""

from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

from claire.federation import media_proxy, portable
from claire.federation.media_proxy import MediaFetcher, MediaProxy, create_media_token, verify_media_token
from claire.store import client_db
from claire.store import db as dbm
from claire.store import federation_media
from claire.store.media import LocalMediaStore
from claire.store.secrets import SecretService

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 200


class MediaServer:
    """A local HTTP server with media files. ``hits`` has the paths of the requests, and ``headers`` the headers of the last request."""

    def __init__(self, files: dict[str, tuple[str, bytes]], redirects: dict[str, str] | None = None) -> None:
        self.files, self.redirects, self.hits, self.headers = files, redirects or {}, [], {}
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                owner.hits.append(self.path)
                owner.headers = {k.lower(): v for k, v in self.headers.items()}
                if self.path in owner.redirects:
                    self.send_response(302)
                    self.send_header("Location", owner.redirects[self.path])
                    self.send_header("Set-Cookie", "track=1; Path=/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path not in owner.files:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                media_type, data = owner.files[self.path]
                self.send_response(200)
                self.send_header("Content-Type", media_type)
                if not self.path.startswith("/stream"):
                    self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> "MediaServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


@pytest.fixture
def media_server():
    server = MediaServer(
        {
            "/a.png": ("image/png; charset=binary", PNG),
            "/b.svg": ("image/svg+xml", b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
            "/page.html": ("text/html", b"<html></html>"),
            "/big.png": ("image/png", b"x" * 2000),
            "/stream-big.png": ("image/png", b"x" * 2000),
            "/v.mp4": ("video/mp4", b"v" * 1500),
            "/v.mkv": ("video/x-matroska", b"v" * 10),
            "/s.ogg": ("audio/ogg", b"s" * 10),
        },
        {"/r1": "/r2", "/r2": "/r3", "/r3": "/a.png", "/r0": "/r1"},
    ).start()
    yield server
    server.stop()


def _fetcher(**changes: Any) -> MediaFetcher:
    # The media server of the test is on loopback: only an allowlist entry permits loopback (allow_private does not).
    values: dict[str, Any] = {"image_max_bytes": 1000, "av_max_bytes": 1800, "user_agent": "ClaireBible-MediaProxy/1.0 (+https://claire.example)", "allowlist": ["127.0.0.1"], **changes}
    return MediaFetcher(**values)


def test_fetch_rules_types_and_sizes(media_server):
    base = media_server.base
    ok = _fetcher().fetch(f"{base}/a.png")
    assert (ok.state, ok.media_type, ok.body) == ("stored", "image/png", PNG)
    # The request has the user agent of the server, and no cookie and no credential.
    assert media_server.headers["user-agent"].startswith("ClaireBible-MediaProxy/") and "cookie" not in media_server.headers and "authorization" not in media_server.headers
    # Allowed types: image except SVG, video/mp4, video/webm, audio.
    assert _fetcher().fetch(f"{base}/b.svg").state == "failed" and _fetcher().fetch(f"{base}/b.svg").error == "type_not_allowed"
    assert _fetcher().fetch(f"{base}/page.html").error == "type_not_allowed"
    assert _fetcher().fetch(f"{base}/v.mkv").error == "type_not_allowed"
    assert _fetcher().fetch(f"{base}/v.mp4").state == "stored" and _fetcher().fetch(f"{base}/s.ogg").state == "stored"
    # The size limit of the kind: by the declared length, and by the bytes that arrive when no length is declared.
    assert _fetcher().fetch(f"{base}/big.png").state == "too_large"
    assert _fetcher().fetch(f"{base}/stream-big.png").state == "too_large"
    assert _fetcher(av_max_bytes=1000).fetch(f"{base}/v.mp4").state == "too_large"
    assert _fetcher().fetch(f"{base}/none.png").error == "http_404"
    # Three redirects are followed, and a cookie of a redirect answer does not go to the next request. Four redirects fail.
    media_server.hits.clear()
    assert _fetcher().fetch(f"{base}/r1").state == "stored" and media_server.hits == ["/r1", "/r2", "/r3", "/a.png"] and "cookie" not in media_server.headers
    assert _fetcher().fetch(f"{base}/r0").error == "too_many_redirects"
    # A private address is refused before a request goes out.
    media_server.hits.clear()
    assert _fetcher(allowlist=[]).fetch(f"{base}/a.png").error == "blocked_address" and media_server.hits == []
    assert _fetcher(allowlist=[], allow_private=True).fetch(f"{base}/a.png").error == "blocked_address" and media_server.hits == []


def test_fetch_checks_the_address_of_each_redirect_hop():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://internal.test/secret.png"})

    addresses = {"public.test": {"93.184.216.34"}, "internal.test": {"10.0.0.7"}}
    fetcher = _fetcher(allow_private=False, resolver=lambda host: addresses[host], transport=httpx.MockTransport(handler))
    assert fetcher.fetch("https://public.test/a.png").error == "blocked_address" and requests == ["https://public.test/a.png"]


def test_media_token_binds_account_url_and_time():
    service = SecretService(master_key=b"m" * 32)
    token = create_media_token(7, "a" * 64, secret_service=service, now=1000.0)
    assert verify_media_token(token, "a" * 64, secret_service=service, now=1001.0) == 7
    assert verify_media_token(token, "b" * 64, secret_service=service, now=1001.0) is None
    assert verify_media_token(token, "a" * 64, secret_service=service, now=1000.0 + media_proxy.MEDIA_TOKEN_TTL + 1) is None
    assert verify_media_token(token, "a" * 64, secret_service=SecretService(master_key=b"n" * 32), now=1001.0) is None
    # Another account in the token changes the signature.
    assert verify_media_token("8." + token.split(".", 1)[1], "a" * 64, secret_service=service, now=1001.0) is None
    for bad in ("", "x", "1.2", "a.b.c", token + ".1"):
        assert verify_media_token(bad, "a" * 64, secret_service=service, now=1001.0) is None


def _item(conn, object_iri: str, content_html: str, attachments: str = "[]") -> None:
    conn.execute(
        "INSERT INTO federation_timeline_items (account_id, object_iri, object_type, author_iri, author_json, content_html, attachments_json, received_at) VALUES (1, ?, 'Note', 'https://r.example/u', '{}', ?, ?, 1)",
        (object_iri, content_html, attachments),
    )


def test_cache_records_orphans_and_eviction(tmp_path):
    conn = client_db.connect_client_db(tmp_path / "client.db")
    try:
        assert client_db.stored_client_version(conn) == client_db.CLIENT_SCHEMA_VERSION >= 3
        a, b, c = "https://r.example/a.png?x=1&y=2", "https://r.example/b.mp4", "https://r.example/c.png"
        _item(conn, "https://r.example/1", '<p><img alt="x" src="https://r.example/a.png?x=1&amp;y=2"><img src="data:image/png;base64,AA"><img src=\'javascript:x\'></p>', '[{"url": "https://r.example/b.mp4", "media_type": "video/mp4"}, {"url": "ftp://r.example/z"}]')
        _item(conn, "https://r.example/2", "<p>no media</p>", '[{"url": "https://r.example/b.mp4", "media_type": "video/mp4; codecs=avc1"}]')
        assert federation_media.item_media_urls('<img src="https://r.example/a.png?x=1&amp;y=2">', [{"url": b, "media_type": "video/mp4"}, {"url": b, "media_type": "video/mp4"}, {"url": c, "media_type": "application/pdf"}, {"url": c}]) == [b, a]
        entries = federation_media.register_urls(conn, [a, b, c, "ftp://r.example/z"], now=100.0)
        assert set(entries) == {a, b, c} and all(e.state == "new" and e.last_access_at == 100.0 for e in entries.values())
        # A second registration changes nothing.
        assert federation_media.register_urls(conn, [a], now=900.0)[a].last_access_at == 100.0
        federation_media.set_result(conn, federation_media.url_hash(a), state="stored", media_type="image/png", byte_size=10, now=200.0)
        stored = federation_media.get_entry(conn, federation_media.url_hash(a))
        assert (stored.state, stored.store_key, stored.byte_size, stored.fetched_at) == ("stored", f"remote/{federation_media.url_hash(a)}", 10, 200.0)
        federation_media.set_result(conn, federation_media.url_hash(b), state="too_large", media_type="video/mp4", byte_size=None, now=200.0)
        assert federation_media.get_entry(conn, federation_media.url_hash(b)).store_key is None
        # No item uses c. After the first item goes, a has no item; b stays with the second item.
        assert federation_media.orphan_hashes(conn) == [federation_media.url_hash(c)]
        conn.execute("DELETE FROM federation_timeline_items WHERE object_iri='https://r.example/1'")
        assert federation_media.orphan_hashes(conn) == sorted([federation_media.url_hash(a), federation_media.url_hash(c)])
        # Eviction by the time of the last access.
        assert federation_media.evictable_hashes(conn, before=150.0) == [federation_media.url_hash(c)]
        federation_media.touch(conn, federation_media.url_hash(c), now=300.0)
        assert federation_media.evictable_hashes(conn, before=150.0) == []
        assert federation_media.delete_entries(conn, [federation_media.url_hash(a), "0" * 64]) == [f"remote/{federation_media.url_hash(a)}"]
        assert federation_media.get_entry(conn, federation_media.url_hash(a)) is None
    finally:
        conn.close()


def test_client_db_version_2_gets_the_media_cache_table(tmp_path):
    """A ``client.db`` of version 2 gets the table at the next start, and its rows stay (the migration completes on its own)."""
    path = tmp_path / "client.db"
    conn = client_db.connect_client_db(path)
    _item(conn, "https://r.example/1", "<p>x</p>")
    conn.execute("DROP TABLE federation_media_cache")
    conn.execute("UPDATE client_meta SET value='2' WHERE key='schema_version'")
    conn.commit()
    conn.close()
    conn = client_db.connect_client_db(path)
    try:
        assert client_db.stored_client_version(conn) == client_db.CLIENT_SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM federation_media_cache").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM federation_timeline_items").fetchone()[0] == 1
    finally:
        conn.close()


def test_portable_hashlink_helpers_and_gateway_registration(tmp_path):
    digest = portable.sha256_multibase(PNG)
    decoded = portable.decode_sha256_multibase(digest)
    assert decoded is not None and len(decoded) == 32
    assert portable.decode_sha256_multibase("not-a-multibase") is None
    assert portable.extract_hashlink_digest(f"hl:{digest}") == digest
    assert portable.extract_hashlink_digest(f"https://gw1.example/.well-known/apgateway/hl:{digest}") == digest
    assert portable.extract_hashlink_digest(f"http://127.0.0.1:8080/.well-known/apgateway/hl:{digest}?x=1") == digest
    assert portable.extract_hashlink_digest("https://gw1.example/media/other.png") is None
    assert portable.extract_hashlink_digest("https://gw1.example/.well-known/apgateway/hl:bad") is None
    assert portable.hashlink_gateway_url("https://GW2.EXAMPLE/", digest) == f"https://gw2.example/.well-known/apgateway/hl:{digest}"
    with pytest.raises(ValueError):
        portable.hashlink_gateway_url("ftp://gw2.example", digest)

    conn = client_db.connect_client_db(tmp_path / "client.db")
    try:
        hl_url = f"https://gw1.example/.well-known/apgateway/hl:{digest}"
        first = federation_media.register_urls(
            conn,
            [hl_url],
            now=100.0,
            fallback_gateways_by_url={hl_url: ["https://gw2.example/", "ftp://bad.example", "https://gw3.example"]},
        )
        assert first[hl_url].fallback_gateways == ("https://gw2.example", "https://gw3.example")
        second = federation_media.register_urls(
            conn,
            [hl_url],
            now=110.0,
            fallback_gateways_by_url={hl_url: ["https://gw3.example", "https://gw4.example"]},
        )
        assert second[hl_url].fallback_gateways == ("https://gw2.example", "https://gw3.example", "https://gw4.example")
    finally:
        conn.close()


def test_hashlink_fetcher_verifies_digest_and_fails_over_up_to_4_gateways(tmp_path):
    digest = portable.sha256_multibase(PNG)
    hl_path = f"/.well-known/apgateway/hl:{digest}"
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        host = request.url.host
        if host == "gw1.test":
            return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNGtampered")
        if host == "gw2.test":
            return httpx.Response(502)
        if host == "gw3.test":
            return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)
        return httpx.Response(404)

    dns_map = {f"gw{i}.test": {"93.184.216.34"} for i in range(1, 7)}
    fetcher = _fetcher(resolver=lambda host: dns_map[host], transport=httpx.MockTransport(handler))

    # Failover from tampered gw1 and failing gw2 succeeds on gw3.
    res = fetcher.fetch(
        f"https://gw1.test{hl_path}",
        fallback_gateways=["https://gw2.test", "https://gw3.test", "https://gw4.test", "https://gw5.test"],
    )
    assert res.state == "stored" and res.body == PNG
    assert requested == [f"https://gw1.test{hl_path}", f"https://gw2.test{hl_path}", f"https://gw3.test{hl_path}"]

    # When all candidates tamper or fail, returns hash_mismatch and caps attempts at 4 unique gateway URLs.
    requested.clear()

    def all_tamper(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNGbad")

    bad_fetcher = _fetcher(resolver=lambda host: dns_map[host], transport=httpx.MockTransport(all_tamper))
    failed = bad_fetcher.fetch(
        f"https://gw1.test{hl_path}",
        fallback_gateways=["https://gw1.test", "https://gw2.test", "https://gw3.test", "https://gw4.test", "https://gw5.test"],
    )
    assert failed.state == "failed" and failed.error == "hash_mismatch"
    assert len(requested) == 4 and requested == [f"https://gw{i}.test{hl_path}" for i in range(1, 5)]

    # MediaProxy.serve passes entry.fallback_gateways into MediaFetcher.fetch.
    db_file = tmp_path / "claire.db"
    c_conn = dbm.connect(db_file)
    dbm.init_db(c_conn)
    c_conn.close()
    cl_conn = client_db.connect_client_db(client_db.client_db_path(db_file))
    primary_url = f"https://gw1.test{hl_path}"
    entry = federation_media.register_urls(
        cl_conn,
        [primary_url],
        now=100.0,
        fallback_gateways_by_url={primary_url: ["https://gw3.test"]},
    )[primary_url]
    cl_conn.commit()
    cl_conn.close()

    settings = type("S", (), {"db_file": db_file, "data_dir": tmp_path, "public_url": "https://claire.example"})()
    proxy = MediaProxy(
        settings,
        LocalMediaStore(tmp_path / "media"),
        fetcher_factory=lambda _reading: fetcher,
    )
    ans = asyncio.run(proxy.serve(entry.url_hash))
    assert ans.status == 200 and ans.obj is not None and ans.obj.body == PNG
