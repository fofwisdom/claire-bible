"""``POST /api/interaction-timing`` (docs/implementation/TELEMETRY.md Section 3.9): the route writes one line of the logger ``claire.web.interaction`` for each valid record, and ``request_latency.parse_interaction_line`` reads the line back. Invalid records and requests without an account write nothing.

All state is in ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.testclient import TestClient

from claire.api import server
from claire.api.routes.interaction_timing import MAX_BODY_BYTES, MAX_RECORDS
from claire.core.timefmt import UtcFormatter
from claire.ops.request_latency import NO_ROUTE_LABEL, parse_interaction_line
from claire.store import accounts as accounts_store
from claire.store import db as dbm

OWNER_TOKEN = "owner-" + "o" * 32
PUBLIC_URL = "http://127.0.0.1:8765"
PATH = "/api/interaction-timing"
LOGGER = "claire.web.interaction"


@dataclass
class _Settings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = PUBLIC_URL
    inject_token: str = OWNER_TOKEN
    cors_allowed_origins: str = ""
    ui_lang: str = ""


@pytest.fixture
def settings(tmp_path: Path) -> _Settings:
    return _Settings(db_file=tmp_path / "claire.db", data_dir=tmp_path)


@pytest.fixture
def client(settings: _Settings):
    # The test settings have only the fields that this route reads.
    app = server.create_app(cast(Any, settings), SimpleNamespace(provider=SimpleNamespace(name="stub")))
    with TestClient(app, base_url=PUBLIC_URL) as tc:
        yield tc


def _session(settings: _Settings) -> str:
    conn = dbm.connect_existing(settings.db_file)
    try:
        accounts_store.AccountStore(conn).complete_setup(1, username="kim_lee", display_name="Admin")
        return accounts_store.create_account_session(conn, account_id=1, scope="owner", now=time.time())
    finally:
        conn.close()


def _post(client: TestClient, body: Any, *, session: str | None, origin: str | None = PUBLIC_URL, content_type: str = "application/json"):
    headers = {"Content-Type": content_type}
    if session is not None:
        headers["Cookie"] = f"claire_session={session}"
    if origin is not None:
        headers["Origin"] = origin
    client.cookies.clear()
    content = body if isinstance(body, (bytes, str)) else json.dumps(body)
    response = client.post(PATH, content=content, headers=headers, follow_redirects=False)
    client.cookies.clear()
    return response


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines of the logger in the form of the API log file."""
    formatter = UtcFormatter()
    return [formatter.format(record) for record in caplog.records if record.name == LOGGER]


def _record(**over: Any) -> dict[str, Any]:
    return {"kind": "click", "page": "/@kim_lee/", "control": "button#doc-refresh", "ack_ms": 12, "duration_ms": 180.44, "requests": 2, "slowest_method": "GET", "slowest_path": "/@kim_lee/documents", "slowest_ms": 150.2, **over}


def test_route_writes_lines_that_the_parser_reads_back(client: TestClient, settings: _Settings, caplog: pytest.LogCaptureFixture) -> None:
    session = _session(settings)
    records = [
        _record(),
        # A page load without a control: the paths have a token and a number, the labels have none.
        _record(kind="navigation", page="/silvercord/AbCdEf0123456789", control="-", ack_ms=80.0, duration_ms=420.0, requests=1, slowest_method="GET", slowest_path="/kb/12/graph", slowest_ms=80.0),
        # No request: no slowest request.
        _record(control="input[name=mode]", ack_ms=16.7, duration_ms=16.7, requests=0, slowest_method=None, slowest_path=None, slowest_ms=0),
        # A path that has no route.
        _record(page="/no/such/page", slowest_method="POST", slowest_path="/no/such/api"),
    ]
    with caplog.at_level(logging.INFO, logger=LOGGER):
        response = _post(client, {"records": records}, session=session)
    assert response.status_code == 200
    assert response.json() == {"accepted": 4, "dropped": 0}
    lines = _lines(caplog)
    assert len(lines) == 4
    assert lines[0].endswith(" INFO  [claire.web.interaction] interaction kind=click page=/@{username}/ control=button#doc-refresh ack_ms=12.0 duration_ms=180.4 requests=2 slowest=GET:/@{username}/documents slowest_ms=150.2")
    parsed = [parse_interaction_line(line + "\n") for line in lines]
    assert all(item is not None for item in parsed)
    assert [(p.kind, p.page, p.control, p.ack_ms, p.duration_ms, p.requests, p.slowest, p.slowest_ms) for p in parsed if p is not None] == [
        ("click", "/@{username}/", "button#doc-refresh", 12.0, 180.4, 2, "GET:/@{username}/documents", 150.2),
        ("navigation", "/silvercord/{token}", "-", 80.0, 420.0, 1, "GET:/kb/{number}/graph", 80.0),
        ("click", "/@{username}/", "input[name=mode]", 16.7, 16.7, 0, "-", 0.0),
        ("click", NO_ROUTE_LABEL, "button#doc-refresh", 12.0, 180.4, 2, f"POST:{NO_ROUTE_LABEL}", 150.2),
    ]
    # No raw path and no user name in the log.
    assert not any("kim_lee" in line or "AbCdEf" in line or "/no/such" in line for line in lines)


@pytest.mark.parametrize(
    "bad",
    [
        _record(kind="hover"),
        _record(kind=1),
        _record(page="@kim_lee/"),
        _record(page="/" + "a" * 512),
        _record(control="button#x y"),
        _record(control="button#x\nINFO [claire.api.access] request id=1"),
        _record(control="버튼"),
        _record(control="b" * 81),
        _record(control=""),
        _record(ack_ms=-1),
        _record(ack_ms="12"),
        _record(ack_ms=True),
        _record(duration_ms=600_000.1),
        _record(duration_ms=None),
        _record(requests=-1),
        _record(requests=1001),
        _record(requests=1.5),
        _record(requests=True),
        _record(slowest_method="TRACE"),
        _record(slowest_method="GET /x"),
        _record(slowest_path="documents"),
        _record(slowest_path=None),
        _record(slowest_ms=float("inf")),
        _record(requests=0),
        _record(requests=0, slowest_method=None, slowest_path=None, slowest_ms=5),
        _record(extra="x"),
        "not an object",
        None,
    ],
)
def test_invalid_record_is_dropped_and_writes_nothing(client: TestClient, settings: _Settings, caplog: pytest.LogCaptureFixture, bad: Any) -> None:
    session = _session(settings)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        # ``allow_nan`` of ``json.dumps`` writes ``Infinity``, which ``json.loads`` of the server reads as a float.
        response = _post(client, {"records": [bad, _record(control="a.ok")]}, session=session)
    assert response.status_code == 200
    assert response.json() == {"accepted": 1, "dropped": 1}
    lines = _lines(caplog)
    assert len(lines) == 1 and " control=a.ok " in lines[0]
    assert all("\n" not in line for line in lines)


def test_invalid_body_is_refused_and_writes_nothing(client: TestClient, settings: _Settings, caplog: pytest.LogCaptureFixture) -> None:
    session = _session(settings)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert _post(client, {"records": [_record()] * (MAX_RECORDS + 1)}, session=session).status_code == 400
        assert _post(client, {"records": {"0": _record()}}, session=session).status_code == 400
        assert _post(client, {"records": [_record()], "other": 1}, session=session).status_code == 400
        assert _post(client, {}, session=session).status_code == 400
        assert _post(client, [_record()], session=session).status_code == 400
        assert _post(client, "{", session=session).status_code == 400
        # A beacon with a text body has the type text/plain: the JSON reader of the server refuses it.
        assert _post(client, {"records": [_record()]}, session=session, content_type="text/plain;charset=UTF-8").status_code == 400
        assert _post(client, json.dumps({"records": [], "pad": "x" * MAX_BODY_BYTES}), session=session).status_code == 413
        # The limit of 50 records is accepted.
        assert _post(client, {"records": [_record(slowest_path="/documents", page="/")] * MAX_RECORDS}, session=session).json() == {"accepted": MAX_RECORDS, "dropped": 0}
    assert len(_lines(caplog)) == MAX_RECORDS


def test_request_without_account_writes_nothing(client: TestClient, settings: _Settings, caplog: pytest.LogCaptureFixture) -> None:
    session = _session(settings)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        # No credential: the answer has no content and no record is written.
        anonymous = _post(client, {"records": [_record()]}, session=None)
        assert anonymous.status_code == 204 and anonymous.content == b""
        # A session cookie that is not valid is the same as no credential.
        assert _post(client, {"records": [_record()]}, session="s" * 43).status_code == 204
        # The same-origin rule of each cookie POST stays: no origin, or another origin, is refused before the handler.
        assert _post(client, {"records": [_record()]}, session=session, origin=None).status_code == 403
        assert _post(client, {"records": [_record()]}, session=session, origin="https://evil.example").status_code == 403
    assert _lines(caplog) == []
    # The route is at the root only: under a user prefix there is no such route.
    client.cookies.clear()
    assert client.post("/@kim_lee" + PATH, content=json.dumps({"records": [_record()]}), headers={"Content-Type": "application/json", "Cookie": f"claire_session={session}", "Origin": PUBLIC_URL}).status_code == 404
