"""Unit tests for SSRF-safe OAuth 2.1 CIMD validation, fetch, and caching."""

from __future__ import annotations

import json
import socket
from typing import Any

import httpx
import pytest

from claire.api import oauth_cimd


@pytest.fixture(autouse=True)
def _reset_cimd_cache() -> None:
    oauth_cimd.clear_cimd_cache()


def test_is_cimd_client_id() -> None:
    assert oauth_cimd.is_cimd_client_id("https://client.example/oauth/metadata.json") is True
    assert oauth_cimd.is_cimd_client_id("http://client.example/oauth/metadata.json") is False
    assert oauth_cimd.is_cimd_client_id("http://client.example/oauth/metadata.json", allow_http_for_tests=True) is True
    assert oauth_cimd.is_cimd_client_id("cb_dcr_0123456789abcdef") is False


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "http://client.example/meta.json",
        "https://client.example",
        "https://client.example/",
        "https://127.0.0.1/meta.json",
        "https://10.0.0.1/meta.json",
        "https://[::1]/meta.json",
        "https://localhost/meta.json",
        "https://app.localhost/meta.json",
        "https://printer.local/meta.json",
        "https://service.internal/meta.json",
        "https://user:pass@client.example/meta.json",
        "https://user@client.example/meta.json",
        "https://client.example/meta.json#frag",
        "https://client.example/a/../meta.json",
        "https://client.example/a/%2e%2e/meta.json",
        "https://client.example/a/./meta.json",
        "https://client.example/meta.json ",
        "https://client.example/" + ("a" * 2040),
    ],
)
def test_validate_cimd_url_rejects_unsafe_urls(bad_id: str) -> None:
    with pytest.raises(oauth_cimd.CimdError) as exc_info:
        oauth_cimd.validate_cimd_url(bad_id)
    assert exc_info.value.error == "invalid_client"


def test_validate_cimd_url_accepts_valid_https_and_test_http() -> None:
    url = "https://client.example/oauth/client-metadata.json"
    assert oauth_cimd.validate_cimd_url(url) == url
    http_url = "http://client.example/oauth/client-metadata.json"
    assert oauth_cimd.validate_cimd_url(http_url, allow_http_for_tests=True) == http_url


@pytest.mark.asyncio
async def test_fetch_cimd_metadata_blocks_private_and_imds_dns_ips(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_getaddrinfo(host: str, port: Any, **kwargs: Any):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443)),
        ]

    monkeypatch.setattr(oauth_cimd.socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(oauth_cimd.CimdError, match="SSRF policy"):
        await oauth_cimd.fetch_cimd_metadata("https://rebind.example/oauth/meta.json")


@pytest.mark.asyncio
async def test_fetch_cimd_metadata_pins_ip_with_host_and_sni(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_getaddrinfo(host: str, port: Any, **kwargs: Any):
        assert host == "client.example"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    seen: dict[str, Any] = {}

    class _FakeResponse:
        status_code = 200
        headers = {"content-type": "application/json", "cache-control": "public, max-age=600"}

        def __init__(self, body: bytes) -> None:
            self._body = body

        async def aiter_bytes(self):
            yield self._body

    class _FakeStreamCtx:
        def __init__(self, body: bytes) -> None:
            self._resp = _FakeResponse(body)

        async def __aenter__(self):
            return self._resp

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            seen["client_kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def build_request(self, method: str, url: str, *, headers: dict[str, str], extensions: dict[str, Any]):
            seen["method"] = method
            seen["pinned_url"] = url
            seen["headers"] = dict(headers)
            seen["extensions"] = dict(extensions)
            return httpx.Request(method, url, headers=headers, extensions=extensions)

        def stream(self, method: str, url: Any, **kwargs: Any):
            payload = json.dumps(
                {
                    "client_id": "https://client.example/oauth/meta.json",
                    "client_name": "Example\x00 MCP\n Client",
                    "redirect_uris": ["http://127.0.0.1:4000/callback", "https://client.example/cb"],
                    "token_endpoint_auth_method": "none",
                }
            ).encode("utf-8")
            return _FakeStreamCtx(payload)

    monkeypatch.setattr(oauth_cimd.socket, "getaddrinfo", _fake_getaddrinfo)
    monkeypatch.setattr(oauth_cimd.httpx, "AsyncClient", _FakeAsyncClient)

    meta = await oauth_cimd.fetch_cimd_metadata("https://client.example/oauth/meta.json")
    assert seen["client_kwargs"]["follow_redirects"] is False
    assert seen["client_kwargs"]["trust_env"] is False
    assert str(seen["pinned_url"]) == "https://93.184.216.34/oauth/meta.json"
    assert seen["headers"]["Host"] == "client.example"
    assert seen["extensions"]["sni_hostname"] == "client.example"
    assert meta.client_name == "Example MCP Client"
    assert meta.origin == "https://client.example"
    assert oauth_cimd.verify_cimd_redirect_uri(meta, "http://127.0.0.1:51234/callback") is True
    assert oauth_cimd.verify_cimd_redirect_uri(meta, "http://127.0.0.1:51234/other") is False
    assert oauth_cimd.verify_cimd_redirect_uri(meta, "https://client.example/cb") is True
    assert oauth_cimd.verify_cimd_redirect_uri(meta, "https://evil.example/cb") is False


@pytest.mark.asyncio
async def test_fetch_cimd_metadata_rejects_bad_responses() -> None:
    url = "https://client.example/oauth/meta.json"

    async def _redirect_fetcher(_u: str):
        return 302, {"location": "https://127.0.0.1/secret", "content-type": "application/json"}, b"{}"

    with pytest.raises(oauth_cimd.CimdError):
        await oauth_cimd.fetch_cimd_metadata(url, fetcher=_redirect_fetcher)

    oauth_cimd.clear_cimd_cache()

    async def _oversize_fetcher(_u: str):
        return 200, {"content-type": "application/json"}, b"{" + (b" " * 65536) + b"}"

    with pytest.raises(oauth_cimd.CimdError, match="64 KiB"):
        await oauth_cimd.fetch_cimd_metadata(url, fetcher=_oversize_fetcher)

    oauth_cimd.clear_cimd_cache()

    async def _wrong_ctype_fetcher(_u: str):
        return 200, {"content-type": "text/html"}, json.dumps({"client_id": url, "redirect_uris": ["https://client.example/cb"]}).encode()

    with pytest.raises(oauth_cimd.CimdError, match="Content-Type"):
        await oauth_cimd.fetch_cimd_metadata(url, fetcher=_wrong_ctype_fetcher)

    oauth_cimd.clear_cimd_cache()

    async def _mismatch_id_fetcher(_u: str):
        return 200, {"content-type": "application/json"}, json.dumps({"client_id": "https://other.example/meta.json", "redirect_uris": ["https://client.example/cb"]}).encode()

    with pytest.raises(oauth_cimd.CimdError, match="does not match"):
        await oauth_cimd.fetch_cimd_metadata(url, fetcher=_mismatch_id_fetcher)

    oauth_cimd.clear_cimd_cache()

    async def _symmetric_auth_fetcher(_u: str):
        return 200, {"content-type": "application/json"}, json.dumps({"client_id": url, "redirect_uris": ["https://client.example/cb"], "token_endpoint_auth_method": "client_secret_basic"}).encode()

    with pytest.raises(oauth_cimd.CimdError, match="symmetric"):
        await oauth_cimd.fetch_cimd_metadata(url, fetcher=_symmetric_auth_fetcher)

    oauth_cimd.clear_cimd_cache()

    async def _unsafe_redirect_fetcher(_u: str):
        return 200, {"content-type": "application/json"}, json.dumps({"client_id": url, "redirect_uris": ["javascript:alert(1)"]}).encode()

    with pytest.raises(oauth_cimd.CimdError, match="redirect_uri"):
        await oauth_cimd.fetch_cimd_metadata(url, fetcher=_unsafe_redirect_fetcher)


@pytest.mark.asyncio
async def test_cimd_caching_negative_cache_and_rate_limit() -> None:
    url = "https://cached.example/oauth/meta.json"
    calls = 0

    async def _ok_fetcher(u: str):
        nonlocal calls
        calls += 1
        return 200, {"content-type": "application/oauth-client-metadata+json", "cache-control": "max-age=60"}, json.dumps({"client_id": u, "redirect_uris": ["https://cached.example/cb"]}).encode()

    first = await oauth_cimd.fetch_cimd_metadata(url, client_ip="203.0.113.10", fetcher=_ok_fetcher)
    second = await oauth_cimd.fetch_cimd_metadata(url, client_ip="203.0.113.10", fetcher=_ok_fetcher)
    assert calls == 1
    assert first == second
    assert first.client_name == "cached.example"

    neg_url = "https://broken.example/oauth/meta.json"
    neg_calls = 0

    async def _fail_fetcher(_u: str):
        nonlocal neg_calls
        neg_calls += 1
        return 500, {"content-type": "text/plain"}, b"error"

    with pytest.raises(oauth_cimd.CimdError):
        await oauth_cimd.fetch_cimd_metadata(neg_url, client_ip="203.0.113.10", fetcher=_fail_fetcher)
    with pytest.raises(oauth_cimd.CimdError):
        await oauth_cimd.fetch_cimd_metadata(neg_url, client_ip="203.0.113.10", fetcher=_fail_fetcher)
    assert neg_calls == 1

    oauth_cimd.clear_cimd_cache()

    for idx in range(oauth_cimd.CIMD_RATE_LIMIT_MAX_FETCHES):
        await oauth_cimd.fetch_cimd_metadata(f"https://app{idx}.example/meta.json", client_ip="198.51.100.5", fetcher=_ok_fetcher)

    with pytest.raises(oauth_cimd.CimdError) as rate_exc:
        await oauth_cimd.fetch_cimd_metadata("https://app999.example/meta.json", client_ip="198.51.100.5", fetcher=_ok_fetcher)
    assert rate_exc.value.status_code == 429


# The redirect_uris of https://claude.ai/oauth/claude-code-client-metadata (Claude Code and Claude Desktop). The client listens on a free port of the same host.
_CLAUDE_CODE_REDIRECT_URIS = ("http://localhost/callback", "http://127.0.0.1/callback")


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        ("http://localhost:54321/callback", True),
        ("http://127.0.0.1:54321/callback", True),
        ("http://localhost/callback", True),
        ("http://localhost:54321/other", False),
        ("http://localhost:54321/callback?x=1", False),
        ("https://localhost:54321/callback", False),
        ("http://localhost.evil.example:54321/callback", False),
        ("http://[::1]:54321/callback", False),
    ],
)
def test_loopback_redirect_uri_with_a_free_port_matches_the_registered_host(requested: str, expected: bool) -> None:
    meta = oauth_cimd.CimdClientMetadata(client_id="https://claude.ai/oauth/claude-code-client-metadata", client_name="Claude Code", redirect_uris=_CLAUDE_CODE_REDIRECT_URIS, token_endpoint_auth_method="none", origin="https://claude.ai")
    assert oauth_cimd.verify_cimd_redirect_uri(meta, requested) is expected


def test_loopback_host_of_the_request_must_be_the_registered_host() -> None:
    assert oauth_cimd._redirect_uri_matches("http://localhost/callback", "http://127.0.0.1:54321/callback") is False
    assert oauth_cimd._redirect_uri_matches("http://127.0.0.1/callback", "http://localhost:54321/callback") is False


@pytest.mark.parametrize(
    ("redirect_uri", "expected"),
    [
        ("http://localhost:54321/callback", "http://localhost:54321"),
        ("http://127.0.0.1:54321/callback", "http://127.0.0.1:54321"),
        ("http://localhost/callback", "http://localhost"),
        ("http://[::1]:54321/callback", "http:"),
        ("https://claude.ai/api/mcp/auth_callback", None),
        ("http://evil.example/callback", None),
        ("javascript:alert(1)", None),
    ],
)
def test_loopback_form_action_source(redirect_uri: str, expected: str | None) -> None:
    assert oauth_cimd.loopback_form_action_source(redirect_uri) == expected


def test_claude_connector_metadata_document_is_valid() -> None:
    """The document of https://claude.ai/oauth/mcp-oauth-client-metadata (Claude connectors): an https callback and one more grant type that this server does not offer."""
    client_id = "https://claude.ai/oauth/mcp-oauth-client-metadata"
    body = {"client_id": client_id, "client_name": "Claude", "client_uri": "https://claude.ai", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"], "grant_types": ["authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:jwt-bearer"], "response_types": ["code"], "token_endpoint_auth_method": "none"}
    meta = oauth_cimd._validate_cimd_response(client_id, 200, {"content-type": "application/json"}, json.dumps(body).encode("utf-8"))
    assert oauth_cimd.verify_cimd_redirect_uri(meta, "https://claude.ai/api/mcp/auth_callback") is True
    assert oauth_cimd.loopback_form_action_source("https://claude.ai/api/mcp/auth_callback") is None


@pytest.mark.asyncio
async def test_default_ssrf_safe_fetch_sends_accept_encoding_and_rejects_gzip_bomb(monkeypatch: pytest.MonkeyPatch) -> None:
    import gzip

    def _fake_getaddrinfo(host: str, port: Any, **kwargs: Any):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    bomb = gzip.compress(b"{" + (b" " * (oauth_cimd.MAX_CIMD_RESPONSE_BYTES + 1024)) + b"}")
    seen_headers: dict[str, str] = {}

    class _RawStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield bomb

    class _FakeAsyncClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: Any) -> bool:
            return False

        def build_request(self, method: str, url: str, *, headers: dict[str, str], extensions: dict[str, Any]):
            seen_headers.update(headers)
            return httpx.Request(method, url, headers=headers, extensions=extensions)

        def stream(self, _method: str, _url: Any, **_kwargs: Any):
            resp = httpx.Response(200, headers={"content-type": "application/json", "content-encoding": "gzip"}, stream=_RawStream())

            class _Ctx:
                async def __aenter__(self_inner):
                    return resp

                async def __aexit__(self_inner, *_args: Any) -> bool:
                    return False

            return _Ctx()

    monkeypatch.setattr(oauth_cimd.socket, "getaddrinfo", _fake_getaddrinfo)
    monkeypatch.setattr(oauth_cimd.httpx, "AsyncClient", _FakeAsyncClient)
    with pytest.raises(oauth_cimd.CimdError, match="64 KiB"):
        await oauth_cimd._default_ssrf_safe_fetch("https://bomb.example/oauth/meta.json")
    assert seen_headers.get("Accept-Encoding") == "gzip, deflate"


def test_fetch_rate_limit_groups_ipv6_slash_64_and_caps_lru(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two different addresses in the same IPv6 /64 share one bucket.
    for idx in range(oauth_cimd.CIMD_RATE_LIMIT_MAX_FETCHES):
        oauth_cimd._enforce_fetch_rate_limit(f"2001:db8:abcd:1::{idx + 1}", 1000.0)
    with pytest.raises(oauth_cimd.CimdError) as exc_info:
        oauth_cimd._enforce_fetch_rate_limit("2001:db8:abcd:1::9999", 1000.0)
    assert exc_info.value.status_code == 429

    # Expiry sweep and LRU eviction keep _FETCH_RATE_WINDOWS bounded at CIMD_RATE_LIMIT_MAX_KEYS.
    oauth_cimd.clear_cimd_cache()
    monkeypatch.setattr(oauth_cimd, "CIMD_RATE_LIMIT_MAX_KEYS", 3)
    oauth_cimd._enforce_fetch_rate_limit("203.0.113.1", 100.0)
    oauth_cimd._enforce_fetch_rate_limit("203.0.113.2", 115.0)
    oauth_cimd._enforce_fetch_rate_limit("203.0.113.3", 115.0)
    # Expired key (100.0 <= 170.0 - 60.0) is swept when a new key arrives.
    oauth_cimd._enforce_fetch_rate_limit("203.0.113.4", 170.0)
    assert "203.0.113.1" not in oauth_cimd._FETCH_RATE_WINDOWS
    assert len(oauth_cimd._FETCH_RATE_WINDOWS) == 3

    # Touch 203.0.113.2 so 203.0.113.3 becomes oldest LRU, then insert 203.0.113.5 within window.
    oauth_cimd._enforce_fetch_rate_limit("203.0.113.2", 171.0)
    oauth_cimd._enforce_fetch_rate_limit("203.0.113.5", 172.0)
    assert list(oauth_cimd._FETCH_RATE_WINDOWS.keys()) == ["203.0.113.4", "203.0.113.2", "203.0.113.5"]
