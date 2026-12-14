"""Security review AUTH-3 / SEC-1: a capability token in a request path goes neither into the access log nor into the log tail of a support bundle."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from claire.api import security
from claire.api.namespace import PARSED_PREFIX_STATE_KEY, ParsedPrefix
from claire.ops import support_bundle

SECRET = "sb3_Zq9SECRETvalue"


def _fill(template: str) -> str:
    """A path of ``template``: the secret parameters get ``SECRET``, the other parameters a plain value."""
    return re.sub(r"\{([a-z_]+)(?::[a-z]+)?\}", lambda m: SECRET if m.group(1) in security.SECRET_PATH_PARAMETERS else "x1", template)


def test_the_secret_templates_cover_the_capability_routes() -> None:
    for template in ("/support/bundle/{token}", "/support/graph-bundle/{token}", "/invite/{code}", "/silvercord/{token}", "/silvercord/{token}/graph", "/entity/{token}"):
        assert template in security.SECRET_PATH_TEMPLATES


@pytest.mark.parametrize("template", security.SECRET_PATH_TEMPLATES)
def test_log_path_has_no_secret_for_each_secret_route(template: str) -> None:
    path = _fill(template)
    for method in ("GET", "HEAD", "POST", "OPTIONS"):
        logged = security._safe_log_path(path, method=method, inner_path=None)
        assert SECRET not in logged, (method, logged)
        logged = security._safe_log_path("/@alice" + path, method=method, inner_path=path)
        assert SECRET not in logged and logged.startswith("/@alice/"), (method, logged)
    # The log tail of a support bundle hides the token of a line from before the template change.
    assert SECRET not in support_bundle.redact_path_tokens(f"method=GET path={path} status=200")


def test_log_path_uses_the_route_template_and_keeps_other_paths() -> None:
    assert security._safe_log_path(f"/support/bundle/{SECRET}", method="GET", inner_path=None) == "/support/bundle/{token}"
    assert security._safe_log_path(f"/@alice/silvercord/{SECRET}/graph", method="GET", inner_path=f"/silvercord/{SECRET}/graph") == "/@alice/silvercord/{token}/graph"
    # No route takes this path: the route part up to the token is a template, the rest stays.
    assert security._safe_log_path(f"/invite/{SECRET}/x", method="GET", inner_path=None) == "/invite/{code}/x"
    assert security._safe_log_path("/api/v1/kbs/12/documents/abc", method="GET", inner_path=None) == "/api/v1/kbs/12/documents/abc"
    assert security._safe_log_path("/entities/abc/share", method="POST", inner_path=None) == "/entities/abc/share"


def test_access_log_line_of_a_support_bundle_download_has_the_template(caplog: pytest.LogCaptureFixture) -> None:
    async def inner(scope, receive, send):
        if scope["path"].startswith("/@alice/"):
            scope["state"][PARSED_PREFIX_STATE_KEY] = ParsedPrefix(prefix="/@alice", username="alice", theme_number=None, inner_path=scope["path"].removeprefix("/@alice"))
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    client = TestClient(security.SafeAccessLogMiddleware(inner, None))
    with caplog.at_level(logging.INFO, logger="claire.api.access"):
        client.get(f"/support/bundle/{SECRET}")
        client.get(f"/@alice/silvercord/{SECRET}")
    lines = [record.getMessage() for record in caplog.records if record.name == "claire.api.access"]
    assert len(lines) == 2
    assert " path=/support/bundle/{token} status=404 " in lines[0]
    assert " path=/@alice/silvercord/{token} status=404 " in lines[1]
    assert all(SECRET not in line for line in lines)


def test_collect_log_files_hides_path_tokens_of_old_lines(tmp_path: Path) -> None:
    claire_dir = tmp_path / "claire"
    claire_dir.mkdir()
    (claire_dir / "api.log").write_text(
        "\n".join(
            [
                f"2026-12-01T00:00:00.000Z INFO  [claire.api.access] request id=1 method=GET path=/support/bundle/{SECRET} status=200 duration_ms=1.0",
                f"2026-12-01T00:00:01.000Z INFO  [claire.api.access] request id=2 method=GET path=/@alice/silvercord/{SECRET}/graph status=200 duration_ms=1.0",
                f"2026-12-01T00:00:02.000Z INFO  [claire.api.access] request id=3 method=POST path=/invite/{SECRET} status=303 duration_ms=1.0",
                "2026-12-01T00:00:03.000Z INFO  [claire.api.access] request id=4 method=GET path=/entity/{token} status=200 duration_ms=1.0",
                "2026-12-01T00:00:04.000Z INFO  [claire.api.access] request id=5 method=GET path=/api/v1/kbs/12/entities/e1 status=200 duration_ms=1.0",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "edge").mkdir()
    (tmp_path / "edge" / "error.log").write_text(f'2026/12/01 00:00:05 [error] 7#7: *1 upstream timed out, request: "GET /support/graph-bundle/{SECRET} HTTP/1.1"\n', encoding="utf-8")
    logs = dict(support_bundle.collect_log_files(tmp_path))
    text = logs["claire/api.log"] + logs["edge/error.log"]
    assert SECRET not in text
    assert "path=/support/bundle/***REDACTED*** " in text
    assert "path=/@alice/silvercord/***REDACTED***/graph " in text
    assert "GET /support/graph-bundle/***REDACTED*** HTTP/1.1" in text
    # A line of the new form keeps its template, and another path stays.
    assert "path=/entity/{token} " in text
    assert "path=/api/v1/kbs/12/entities/e1 " in text


@pytest.mark.parametrize(
    ("raw_path", "expected_prefix"),
    [
        (f"/@alice/support/bundle/{SECRET}", "/@alice/support/bundle/{token}"),
        (f"/KB/3/invite/{SECRET}", "/KB/3/invite/{code}"),
        (f"/@Alice/kb/12/silvercord/{SECRET}/graph", "/@Alice/kb/12/silvercord/{token}/graph"),
        (f"/@alice/support/graph-bundle/{SECRET}", "/@alice/support/graph-bundle/{token}"),
        (f"/kb/9/entity/{SECRET}", "/kb/9/entity/{token}"),
    ],
)
def test_log_path_redacts_namespaced_secret_paths_before_prefix_parser(raw_path: str, expected_prefix: str) -> None:
    logged = security._safe_log_path(raw_path, method="GET", inner_path=None)
    assert SECRET not in logged
    assert logged == expected_prefix


def test_sanitize_sensitive_data_redacts_capability_t_param_and_path_tokens() -> None:
    payload = {
        "url": f"https://uc.example.test/p/presentation?id=doc_1234&t={SECRET}&embed=true",
        "alt_url": f"https://uc.example.test/p/presentation?t={SECRET}",
        "log_line": f"308 GET /@alice/kb/3/support/bundle/{SECRET} -> /support/bundle/{SECRET}",
        "nested": [f"GET /invite/{SECRET}"],
    }
    sanitized = support_bundle.sanitize_sensitive_data(payload)
    serialized = repr(sanitized)
    assert SECRET not in serialized
    assert sanitized["url"] == "https://uc.example.test/p/presentation?id=doc_1234&t=***REDACTED***&embed=true"
    assert sanitized["alt_url"] == "https://uc.example.test/p/presentation?t=***REDACTED***"
    assert sanitized["log_line"] == "308 GET /@alice/kb/3/support/bundle/***REDACTED*** -> /support/bundle/***REDACTED***"
    assert sanitized["nested"] == ["GET /invite/***REDACTED***"]
