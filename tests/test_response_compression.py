"""The gzip middleware of the web app (``claire.api.compression``): which answers it compresses and which it sends without a change."""

from __future__ import annotations

import gzip

from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from claire.api.compression import MIN_BYTES, CompressionMiddleware

BIG_TEXT = "claire bible knowledge graph " * 400


def _client() -> TestClient:
    async def page(request):
        return Response(BIG_TEXT, media_type="text/html", headers={"ETag": '"abc"', "Vary": "Cookie"})

    async def data(request):
        return JSONResponse({"rows": [BIG_TEXT]})

    async def small(request):
        return PlainTextResponse("x" * (MIN_BYTES - 1))

    async def image(request):
        return Response(b"\x00" * 5000, media_type="image/png")

    async def stream(request):
        async def lines():
            for i in range(200):
                yield f'{{"line": {i}, "text": "{BIG_TEXT[:40]}"}}\n'

        return StreamingResponse(lines(), media_type="application/json")

    async def packed(request):
        return Response(gzip.compress(BIG_TEXT.encode()), media_type="text/html", headers={"Content-Encoding": "gzip"})

    app = Starlette(routes=[Route("/page", page), Route("/data", data), Route("/small", small), Route("/image", image), Route("/stream", stream), Route("/packed", packed)])
    return TestClient(CompressionMiddleware(app))


def _raw(client: TestClient, path: str, accept: str = "gzip, deflate, br") -> tuple[dict[str, str], bytes]:
    """The headers and the body bytes as they are on the connection (the test client does not decode them)."""
    with client.stream("GET", path, headers={"Accept-Encoding": accept}) as response:
        body = b"".join(response.iter_raw())
        return {k.lower(): v for k, v in response.headers.items()}, body


def test_text_answers_with_a_length_are_compressed_and_keep_their_content() -> None:
    client = _client()
    headers, body = _raw(client, "/page")
    assert headers["content-encoding"] == "gzip"
    assert int(headers["content-length"]) == len(body) < len(BIG_TEXT)
    # The tag stays as the route made it; ``Vary`` keeps the two forms apart in a cache.
    # The bytes are not those of the strong tag, and a cache must keep the two forms apart.
    assert headers["etag"] == '"abc"'
    assert headers["vary"] == "Cookie, Accept-Encoding"
    headers, body = _raw(client, "/data")
    assert headers["content-encoding"] == "gzip"
    assert BIG_TEXT in gzip.decompress(body).decode()


def test_answers_that_the_rules_leave_out_go_without_a_change() -> None:
    client = _client()
    # The client does not name gzip, or refuses it.
    for accept in ("identity", "br", "*", "gzip;q=0, identity"):
        headers, body = _raw(client, "/page", accept)
        assert "content-encoding" not in headers
        assert body.decode() == BIG_TEXT
        assert headers["etag"] == '"abc"'
        assert "Accept-Encoding" in headers["vary"]
    # A small answer, a type that is not text, an answer that is compressed already.
    headers, body = _raw(client, "/small")
    assert "content-encoding" not in headers and len(body) == MIN_BYTES - 1
    headers, body = _raw(client, "/image")
    assert "content-encoding" not in headers and len(body) == 5000 and "vary" not in headers
    headers, body = _raw(client, "/packed")
    assert headers["content-encoding"] == "gzip" and gzip.decompress(body).decode() == BIG_TEXT
    # HEAD: no body, the length of the full answer stays.
    response = client.head("/page", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in response.headers
    assert int(response.headers["content-length"]) == len(BIG_TEXT)


def test_a_stream_without_a_length_is_not_kept_and_not_compressed() -> None:
    client = _client()
    headers, body = _raw(client, "/stream")
    assert "content-encoding" not in headers
    assert "content-length" not in headers
    assert body.count(b"\n") == 200
