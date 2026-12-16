"""The summary of the HTTP response times from the API access log (src/claire/ops/request_latency.py, docs/implementation/TELEMETRY.md Section 3.9).

I/O tests: log files in a temporary log directory (the current file, dated files, a ``.gz`` file, lines of other loggers, lines before the cutoff) and the summary that ``collect_request_latency`` makes from them.
Interface tests: the route labels (prefix parser of ``claire.api.namespace`` and route table of ``claire.api.security``), the member of the server-wide Support Bundle, and the command ``claire request-latency``. The command test is the end-to-end test of the function: real log files, the real settings, the real parser, and the printed result.
"""

from __future__ import annotations

import json
import logging
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from compression import zstd

from claire import cli
from claire.api import security
from claire.core.config import get_settings
from claire.core.timefmt import UtcFormatter, parse_instant
from claire.ops import request_latency
from claire.ops.support_bundle import create_support_bundle
from claire.store import db as dbm

NOW = parse_instant("2026-12-12T12:00:00.000Z")
KB_PATH = "/kb/116412345678901234"


def _line(at: float, logger: str, message: str) -> str:
    """One log line in the form that the API process writes (``UtcFormatter``), with the time ``at``."""
    record = logging.LogRecord(logger, logging.INFO, __file__, 0, message, None, None)
    record.created = at
    return UtcFormatter().format(record) + "\n"


def _access(at: float, method: str, path: str, duration_ms: float, *, status: int = 200, suffix: str = "") -> str:
    """An access line with the message form of ``SafeAccessLogMiddleware``."""
    return _line(at, "claire.api.access", "request id=%s method=%s path=%s status=%d duration_ms=%.1f%s" % ("7b94553b7f94c962", method, path, status, duration_ms, suffix))


def _interaction(at: float, kind: str, page: str, control: str, ack_ms: float, duration_ms: float, requests: int, slowest: str, slowest_ms: float) -> str:
    return _line(at, "claire.web.interaction", f"interaction kind={kind} page={page} control={control} ack_ms={ack_ms:.1f} duration_ms={duration_ms:.1f} requests={requests} slowest={slowest} slowest_ms={slowest_ms:.1f}")


def _page_view(start: float) -> str:
    """Six requests of one page view: they overlap or follow each other in less than 500 ms, and three of them have the same route."""
    return "".join([
        _access(start + 0.050, "GET", "/@alice/", 50.0),
        _access(start + 0.080, "GET", "/static/js/a.js", 20.0),
        _access(start + 0.100, "GET", "/static/js/b.js", 30.0),
        _access(start + 0.120, "GET", "/static/css/c.css", 10.0),
        _access(start + 0.500, "GET", f"{KB_PATH}/graph", 300.0),
        _access(start + 0.950, "GET", "/silvercord/ny6fe2avcppkn5tg", 400.0, suffix=" accept=activitypub-first agent_server=remote.example"),
    ])


def _write_logs(log_dir: Path, now: float) -> None:
    """Log files for a period of two days before ``now`` (``now`` is 12:00 UTC of its day in the fixed-time tests)."""
    directory = log_dir / "claire"
    directory.mkdir(parents=True)
    day = 86400.0

    def name(offset_days: int) -> str:
        return "api.log." + time.strftime("%Y-%m-%d", time.gmtime(now - offset_days * day))

    # Three days before: the file is not in the period.
    (directory / name(3)).write_text(_access(now - 3 * day, "GET", "/health", 9999.0), encoding="utf-8")
    # The day of the cutoff: one line before the cutoff, then the page view.
    (directory / name(2)).write_text(_access(now - 2 * day - 4 * 3600, "GET", "/health", 8888.0) + _page_view(now - 2 * day + 8 * 3600), encoding="utf-8")
    # A compressed file of the period is not read. It has plain text here, thus a read shows in the numbers.
    (directory / (name(1) + ".gz")).write_text(_access(now - day, "GET", "/health", 7777.0), encoding="utf-8")
    # A different log with the same line form is not read.
    (directory / "api-stall.log").write_text(_access(now - 3600, "GET", "/health", 6666.0), encoding="utf-8")
    current = [
        _line(now - 7300, "claire.api.server", "API started"),
        _line(now - 7250, "uvicorn.error", "Application startup complete."),
        "Traceback (most recent call last):\n",
        '  File "server.py", line 1, in handler\n',
        _access(now - 7200, "GET", "/nope", 5.0, status=404),
        _access(now - 7190, "GET", "/api/v1/kbs/12/graph", 100.0),
        _interaction(now - 7100, "click", "/@{username}/", "button#doc-refresh", 12.0, 180.4, 2, "GET:/@{username}/documents", 150.2),
        _interaction(now - 7090, "click", "/@{username}/", "button#doc-refresh", 300.0, 900.0, 3, "GET:/@{username}/documents", 700.0),
        _interaction(now - 7080, "click", "/@{username}/", "button#doc-refresh", 10.0, 260.0, 0, "-", 0.0),
        _interaction(now - 7070, "click", "/@{username}/", "button#doc-refresh", 20.0, 400.0, 1, "GET:/@{username}/documents", 390.0),
        _interaction(now - 7060, "navigation", "(no route)", "a#home", 5.0, 20.0, 0, "-", 0.0),
    ]
    (directory / "api.log").write_text("".join(current), encoding="utf-8")


def test_collect_reads_the_log_files_of_the_period_and_summarizes_them(tmp_path: Path):
    _write_logs(tmp_path, NOW)
    report = request_latency.collect_request_latency(tmp_path, cutoff_timestamp=NOW - 2 * 86400.0, budget_ms=250.0)
    json.dumps(report)

    assert report["state"] == "present" and report["budget_ms"] == 250.0
    assert report["files"] == {"read": ["api.log.2026-12-10", "api.log"], "compressed_not_read": ["api.log.2026-12-11.gz"], "unreadable": []}
    assert report["period"] == {"from": "2026-12-10T20:00:00.050Z", "to": "2026-12-12T10:02:20.000Z", "access_lines": 8, "interaction_lines": 5, "cutoff": "2026-12-10T12:00:00.000Z"}
    # The durations 5, 10, 20, 30, 50, 100, 300, 400: the lines of 9999 (file before the period), 8888 (before the cutoff), 7777 (.gz), and 6666 (other log) are not in them.
    assert report["requests"] == {"count": 8, "over_budget": 2, "p50_ms": 30.0, "p95_ms": 400.0, "p99_ms": 400.0, "max_ms": 400.0}
    assert report["requests_excl_health"] == report["requests"]
    assert report["by_day"] == [
        {
            "date": "2026-12-10",
            "requests": {"count": 6, "over_budget": 2, "p50_ms": 30.0, "p95_ms": 400.0, "p99_ms": 400.0, "max_ms": 400.0},
            "requests_excl_health": {"count": 6, "over_budget": 2, "p50_ms": 30.0, "p95_ms": 400.0, "p99_ms": 400.0, "max_ms": 400.0},
            "interactions": {"count": 0, "over_budget": 0, "ack_over_budget": 0},
        },
        {
            "date": "2026-12-12",
            "requests": {"count": 2, "over_budget": 0, "p50_ms": 5.0, "p95_ms": 100.0, "p99_ms": 100.0, "max_ms": 100.0},
            "requests_excl_health": {"count": 2, "over_budget": 0, "p50_ms": 5.0, "p95_ms": 100.0, "p99_ms": 100.0, "max_ms": 100.0},
            "interactions": {"count": 5, "over_budget": 3, "ack_over_budget": 1},
        },
    ]
    assert report["recent_24h"]["period"] == {"from": "2026-12-12T10:00:00.000Z", "to": "2026-12-12T10:02:20.000Z", "access_lines": 2, "interaction_lines": 5, "cutoff": "2026-12-11T10:02:20.000Z"}
    assert report["recent_24h"]["requests"] == {"count": 2, "over_budget": 0, "p50_ms": 5.0, "p95_ms": 100.0, "p99_ms": 100.0, "max_ms": 100.0}
    assert [(item["method"], item["route"]) for item in report["recent_24h"]["routes"]] == [("GET", "/api/v1/kbs/{kb}/graph"), ("GET", "(no route)")]
    assert report["recent_24h"]["interactions"]["count"] == 5 and report["recent_24h"]["interactions"]["over_budget"] == 3
    assert "since_restart" not in report

    # User prefix, knowledge base prefix, token route, path parameter, and unknown path; the order is over_budget, then p95.
    assert [(item["method"], item["route"], item["count"], item["over_budget"], item["p95_ms"]) for item in report["routes"]] == [
        ("GET", "/silvercord/{token}", 1, 1, 400.0),
        ("GET", "/kb/{number}/graph", 1, 1, 300.0),
        ("GET", "/api/v1/kbs/{kb}/graph", 1, 0, 100.0),
        ("GET", "/@{username}/", 1, 0, 50.0),
        ("GET", "/static/{path:path}", 3, 0, 30.0),
        ("GET", "(no route)", 1, 0, 5.0),
    ]
    assert report["routes"][4] == {"method": "GET", "route": "/static/{path:path}", "count": 3, "p50_ms": 20.0, "p95_ms": 30.0, "max_ms": 30.0, "over_budget": 0}
    assert report["routes_omitted"] == 0

    # The two single requests of the current file are 10 seconds apart: no burst. The page view is one burst from the first start to the last end.
    bursts = report["bursts"]
    assert bursts["count"] == 1 and bursts["wall_ms"] == {"p50_ms": 950.0, "p95_ms": 950.0, "max_ms": 950.0}
    burst = bursts["slowest"][0]
    assert (burst["start"], burst["wall_ms"], burst["requests"]) == ("2026-12-10T20:00:00.000Z", 950.0, 6)
    assert burst["slowest_requests"][:2] == [{"method": "GET", "route": "/silvercord/{token}", "duration_ms": 400.0}, {"method": "GET", "route": "/kb/{number}/graph", "duration_ms": 300.0}]
    assert len(burst["slowest_requests"]) == 5
    assert burst["repeated"] == [{"method": "GET", "route": "/static/{path:path}", "count": 3}]
    assert bursts["repeated_routes"] == [{"method": "GET", "route": "/static/{path:path}", "bursts": 1, "max_count": 3}]

    interactions = report["interactions"]
    assert (interactions["count"], interactions["over_budget"], interactions["ack_over_budget"], interactions["controls_omitted"]) == (5, 3, 1, 0)
    assert interactions["controls"] == [
        {"kind": "click", "page": "/@{username}/", "control": "button#doc-refresh", "count": 4, "p50_ms": 260.0, "p95_ms": 900.0, "max_ms": 900.0, "ack_p95_ms": 300.0, "over_budget": 3, "slowest_request": "GET:/@{username}/documents"},
        {"kind": "navigation", "page": "(no route)", "control": "a#home", "count": 1, "p50_ms": 20.0, "p95_ms": 20.0, "max_ms": 20.0, "ack_p95_ms": 5.0, "over_budget": 0, "slowest_request": None},
    ]


def test_collect_reports_the_two_absent_states(tmp_path: Path):
    assert request_latency.collect_request_latency(None, cutoff_timestamp=NOW, budget_ms=250.0) == {"state": "absent", "reason": "log_dir_not_set"}
    assert request_latency.collect_request_latency(tmp_path, cutoff_timestamp=NOW, budget_ms=250.0) == {"state": "absent", "reason": "no_api_log_file"}
    (tmp_path / "claire").mkdir()
    (tmp_path / "claire" / "telegram.log").write_text(_access(NOW, "GET", "/health", 1.0), encoding="utf-8")
    assert request_latency.collect_request_latency(tmp_path, cutoff_timestamp=NOW - 60, budget_ms=250.0) == {"state": "absent", "reason": "no_api_log_file"}
    # The collector makes no file and no directory.
    assert sorted(item.name for item in (tmp_path / "claire").iterdir()) == ["telegram.log"]


@pytest.mark.parametrize(
    ("method", "path", "label"),
    [
        ("GET", "/@alice/", "/@{username}/"),
        ("get", f"{KB_PATH}/api/v1/kbs/12/graph", "/kb/{number}/api/v1/kbs/{kb}/graph"),
        ("GET", "/@alice/themes/116412345678901234/graph", "/@{username}/themes/{number}/graph"),
        ("GET", "/silvercord/ny6fe2avcppkn5tg", "/silvercord/{token}"),
        ("GET", "/health", "/health"),
        ("POST", "/static/js/a.js", "(no route)"),
        ("GET", "/@alice/nope", "(no route)"),
        ("GET", "/@alice", "(no route)"),
        ("GET", "/@not a name/", "(no route)"),
        ("GET", "//double", "(no route)"),
        ("GET", "no-slash", "(no route)"),
        ("", "", "(no route)"),
    ],
)
def test_route_label_uses_the_prefix_parser_and_the_route_table(method: str, path: str, label: str):
    assert request_latency.route_label(method, path) == label


def test_lookup_route_key_selects_the_key_of_the_rule_of_lookup_route_rule():
    for method, path in (("GET", "/health"), ("GET", "/silvercord/ny6fe2avcppkn5tg"), ("HEAD", "/static/css/app.css"), ("get", "/api/v1/kbs/12/graph"), ("POST", "/static/app.js"), ("GET", "/nope")):
        key = security.lookup_route_key(method, path)
        rule = security.lookup_route_rule(method, path)
        assert (key is None) == (rule is None)
        if key is not None:
            assert security.ROUTE_POLICY[(method.upper(), key)] is rule
    assert security.lookup_route_key("GET", "/silvercord/ny6fe2avcppkn5tg") == "/silvercord/{token}"


def _noon_today() -> float:
    """12:00 UTC of the current day or of the day before, not later than now: ``_write_logs`` then puts each line in the file of its day."""
    now = time.time()
    noon = now - now % 86400.0 + 43200.0
    return noon if noon <= now else noon - 86400.0


# --- Support Bundle member ---------------------------------------------------------------------------------------------


@dataclass
class StubSettings:
    db_file: Path
    data_dir: Path
    environment: str = "development"
    public_url: str = "http://127.0.0.1:8765"
    telemetry_retention_days: int = 30
    inject_host: str = "127.0.0.1"
    inject_port: int = 8765
    provider: str = "mock"
    log_dir: Path | None = None

    @property
    def effective_provider(self) -> str:
        return "mock"

    @property
    def plugins_dir(self) -> Path:
        return self.data_dir / "var-plugins"

    def model_dump(self) -> dict[str, Any]:
        return {"environment": self.environment}


def _bundle_members(settings: Any, now: float) -> dict[str, bytes]:
    info = create_support_bundle(settings, days=2, now_epoch=now)
    out: dict[str, bytes] = {}
    with open(info.filepath, "rb") as handle, zstd.ZstdFile(handle, "rb") as reader, tarfile.open(fileobj=reader, mode="r|") as tar:
        for member in tar:
            data = tar.extractfile(member)
            if data is not None:
                out[member.name.split("/", 1)[1]] = data.read()
    return out


def test_support_bundle_has_the_request_latency_member(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()
    log_dir = tmp_path / "logs"
    now = _noon_today()
    _write_logs(log_dir, now)

    members = _bundle_members(StubSettings(db_file=db_file, data_dir=data_dir, log_dir=log_dir), now)
    report = json.loads(members["diagnostics/request_latency.json"])
    assert report["state"] == "present" and report["budget_ms"] == 250.0
    assert report["requests"]["count"] == 8 and report["requests"]["over_budget"] == 2
    assert report["bursts"]["repeated_routes"][0]["route"] == "/static/{path:path}"
    assert report["interactions"]["controls"][0]["slowest_request"] == "GET:/@{username}/documents"
    assert "REQUEST_LATENCY_COLLECTOR_FAILED" not in {item["code"] for item in json.loads(members["diagnostics/collector_warnings.json"])}

    # Without a log directory the member tells that state.
    members = _bundle_members(StubSettings(db_file=db_file, data_dir=data_dir), now)
    assert json.loads(members["diagnostics/request_latency.json"]) == {"state": "absent", "reason": "log_dir_not_set"}

    # A failure of the collector is the state "error" of the member and one warning; the bundle is made.
    def fail(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise OSError("log directory is not readable")

    monkeypatch.setattr(request_latency, "collect_request_latency", fail)
    members = _bundle_members(StubSettings(db_file=db_file, data_dir=data_dir, log_dir=log_dir), now)
    assert json.loads(members["diagnostics/request_latency.json"])["state"] == "error"
    assert "REQUEST_LATENCY_COLLECTOR_FAILED" in {item["code"] for item in json.loads(members["diagnostics/collector_warnings.json"])}


# --- Command ``claire request-latency`` -------------------------------------------------------------------------------------


def test_cli_request_latency_prints_the_table_and_the_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    log_dir = tmp_path / "logs"
    _write_logs(log_dir, _noon_today())
    monkeypatch.setenv("CLAIRE_LOG_DIR", str(log_dir))
    get_settings.cache_clear()

    # Four days cover each line that the page view and the current file have, for each time of day of the test run.
    assert cli.main(["request-latency", "--days", "4", "--budget-ms", "250"]) == 0
    out = capsys.readouterr().out
    assert "claire: [Request and interaction times]" in out
    assert "[Routes with requests over budget]" in out
    assert "/silvercord/{token}" in out and "/kb/{number}/graph" in out
    # The route table has only the routes with requests over budget; the repeated route of the page view is in the burst table.
    routes_part, bursts_part = out.split("[Routes with requests over budget]")[1].split("[Routes that occur more than one time in one burst]")
    assert "/static/{path:path}" not in routes_part and "/static/{path:path}" in bursts_part
    assert "[Controls with interactions over budget]" in out and "button#doc-refresh" in out and "GET:/@{username}/documents" in out

    # No request is over a budget of 20 seconds: the command prints the routes with the highest p95.
    assert cli.main(["request-latency", "--days", "4", "--budget-ms", "20000"]) == 0
    out = capsys.readouterr().out
    assert "[No request is over budget. The 15 routes with the highest p95]" in out and "(no route)" in out

    assert cli.main(["request-latency", "--days", "4", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "success" and result["exit_code"] == 0
    assert result["data"]["state"] == "present" and result["data"]["budget_ms"] == 250.0
    assert result["data"]["requests"]["over_budget"] >= 2 and result["data"]["interactions"]["count"] == 5

    assert cli.main(["request-latency", "--days", "0"]) == 2
    assert "days must be at least 1" in capsys.readouterr().err


def test_cli_request_latency_reports_a_log_directory_that_is_not_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    monkeypatch.delenv("CLAIRE_LOG_DIR", raising=False)
    get_settings.cache_clear()
    assert cli.main(["request-latency"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "CLAIRE_LOG_DIR is not set" in captured.err

    assert cli.main(["request-latency", "--json"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "error" and result["exit_code"] == 2 and "CLAIRE_LOG_DIR is not set" in result["error"]
    assert result["data"]["reason"] == "log_dir_not_set"

    # A log directory without an API log file is a different state.
    monkeypatch.setenv("CLAIRE_LOG_DIR", str(tmp_path))
    get_settings.cache_clear()
    assert cli.main(["request-latency"]) == 1
    assert "has no file claire/api.log" in capsys.readouterr().err


def test_summarize_excludes_health_and_metrics_and_tracks_recent_and_by_day():
    day1 = parse_instant("2026-12-10T10:00:00.000Z")
    day2 = parse_instant("2026-12-11T10:00:00.000Z")
    day3 = parse_instant("2026-12-12T10:00:00.000Z")
    records: list[request_latency.AccessRecord | request_latency.InteractionRecord] = [
        # Heavy /health and /metrics traffic on day1 should not lower requests_excl_health p50.
        *[request_latency.AccessRecord(day1 + i, "GET", "/health", 200, 1.0) for i in range(10)],
        request_latency.AccessRecord(day1 + 11, "HEAD", "/health", 200, 1.5),
        request_latency.AccessRecord(day1 + 12, "GET", "/metrics", 200, 2.0),
        request_latency.AccessRecord(day1 + 13, "GET", "/nope", 404, 150.0),
        request_latency.AccessRecord(day1 + 14, "GET", "/@alice/", 200, 300.0),
        # Day2 has only an interaction record (within 24h of day3 + 100s).
        request_latency.InteractionRecord(day2 + 3600, "click", "/@{username}/", "button#refresh", 300.0, 400.0, 1, "GET:/@{username}/", 350.0),
    ]
    # Day3 has 25 requests so recent_24h sees all 25; a separate check below covers the top-20 route cap.
    for idx in range(25):
        records.append(request_latency.AccessRecord(day3 + idx, "GET", f"/@user{idx}/" if idx == 0 else f"/unknown-{idx}", 200, 10.0 + idx * 15.0))

    summary = request_latency.summarize(records, budget_ms=250.0, now=day3 + 100.0, since_restart_at=day3 + 10.0)
    assert summary["requests"]["count"] == 39
    assert summary["requests"]["p50_ms"] == 115.0
    assert summary["requests_excl_health"]["count"] == 27
    assert summary["requests_excl_health"]["p50_ms"] == 190.0
    assert [item["date"] for item in summary["by_day"]] == ["2026-12-10", "2026-12-11", "2026-12-12"]
    assert summary["by_day"][0]["requests"]["count"] == 14
    assert summary["by_day"][0]["requests_excl_health"]["count"] == 2
    assert summary["by_day"][0]["requests_excl_health"]["p50_ms"] == 150.0
    assert summary["by_day"][1]["requests"]["count"] == 0
    assert summary["by_day"][1]["interactions"] == {"count": 1, "over_budget": 1, "ack_over_budget": 1}

    recent = summary["recent_24h"]
    assert recent["requests"]["count"] == 25
    assert recent["interactions"]["count"] == 1
    assert len(recent["routes"]) == 2
    assert recent["routes_omitted"] == 0

    # Verify top-20 route cap explicitly with 22 distinct route keys.
    distinct_paths = [
        "/@alice/", "/@alice/documents", "/@alice/stats", "/@alice/home-profile", "/@alice/home-timeline",
        "/api/v1/kbs/1/graph", "/api/me/ingest-queue", "/silvercord/abc123", "/static/js/a.js", "/login",
        "/setup", "/about", "/directory", "/syndication", "/settings", "/admin/server", "/support/bundles",
        "/support/pipeline", "/api/interaction-timing", "/api/contributions", "/health", "/nope",
    ]
    cap_records = [request_latency.AccessRecord(day3 + i, "GET", p, 200, 10.0 + i * 20.0) for i, p in enumerate(distinct_paths)]
    cap_summary = request_latency.summarize(cap_records, budget_ms=250.0)
    assert len(cap_summary["recent_24h"]["routes"]) == 20
    assert cap_summary["recent_24h"]["routes_omitted"] >= 1

    since_restart = summary["since_restart"]
    assert since_restart["started_at"] == "2026-12-12T10:00:10.000Z"
    assert since_restart["requests"]["count"] == 15


def test_latest_api_start_at_reads_host_api_logs_and_bundle_wires_since_restart(tmp_path: Path):
    assert request_latency.latest_api_start_at(None) is None
    assert request_latency.latest_api_start_at(tmp_path) is None

    claire_dir = tmp_path / "logs" / "claire"
    claire_dir.mkdir(parents=True)
    host_log = claire_dir / "host-api.log"
    host_log.write_text('{"event":"sample","service":"api","at":1000.0}\n{broken json\n', encoding="utf-8")
    assert request_latency.latest_api_start_at(tmp_path / "logs") is None

    # Falls back to newest dated non-.gz file when current file has no start event.
    (claire_dir / "host-api.log.2026-12-10.gz").write_text('{"event":"start","service":"api","at":9999.0}\n', encoding="utf-8")
    (claire_dir / "host-api.log.2026-12-11").write_text('{"event":"start","service":"api","at":800.0}\n', encoding="utf-8")
    assert request_latency.latest_api_start_at(tmp_path / "logs") == 800.0

    # Current file takes precedence and selects the latest start event.
    host_log.write_text(
        '{"event":"start","service":"api","at":1100.0}\n'
        '{"event":"sample","service":"api","at":1200.0}\n'
        '{"event":"start","service":"api","at":1500.0}\n',
        encoding="utf-8",
    )
    assert request_latency.latest_api_start_at(tmp_path / "logs") == 1500.0

    # End-to-end support bundle wiring with host-api.log start event.
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "claire.db"
    conn = dbm.connect(db_file)
    dbm.init_db(conn)
    conn.close()

    now = _noon_today()
    bundle_logs = tmp_path / "bundle_logs"
    _write_logs(bundle_logs, now)
    restart_at = now - 7195.0
    (bundle_logs / "claire" / "host-api.log").write_text(
        json.dumps({"event": "start", "service": "api", "at": restart_at}) + "\n",
        encoding="utf-8",
    )
    members = _bundle_members(StubSettings(db_file=db_file, data_dir=data_dir, log_dir=bundle_logs), now)
    report = json.loads(members["diagnostics/request_latency.json"])
    assert report["since_restart"]["requests"]["count"] == 1
    assert report["since_restart"]["interactions"]["count"] == 5
    assert report["since_restart"]["truncated_by_cutoff"] is False


def test_cli_request_latency_prints_daily_trend_excl_health_recent_and_since_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    log_dir = tmp_path / "logs"
    noon = _noon_today()
    _write_logs(log_dir, noon)
    (log_dir / "claire" / "host-api.log").write_text(
        json.dumps({"event": "start", "service": "api", "at": noon - 7195.0}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CLAIRE_LOG_DIR", str(log_dir))
    get_settings.cache_clear()

    assert cli.main(["request-latency", "--days", "4", "--budget-ms", "250"]) == 0
    out = capsys.readouterr().out
    assert "• Excl. health :" in out
    assert "• Last 24h     :" in out
    assert "• Since restart:" in out
    assert "[Daily trend]" in out
    day_earlier = time.strftime("%Y-%m-%d", time.gmtime(noon - 2 * 86400.0))
    day_latest = time.strftime("%Y-%m-%d", time.gmtime(noon))
    trend_section = out.split("[Daily trend]")[1].split("[Routes with requests over budget]")[0]
    assert day_earlier in trend_section and day_latest in trend_section
