"""Read-only security posture checks and ARTEX behavioral anomaly detection.

This module does not write to ``claire.db`` or ``auth.db`` and does not create telemetry tables in the canonical database (``docs/PRINCIPLES.md`` A4). It inspects local configuration, key file permissions, read-only OAuth/auth/plugin state, and dated ``claire/api.log`` files under ``CLAIRE_LOG_DIR``.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from pathlib import Path
import re
import sqlite3
import stat
import time
from typing import Any

from ..core.config import Settings
from ..core.log_paths import claire_log_dir, dated_log_files
from ..core.timefmt import parse_instant, utc_text
from ..store import auth_db

__all__ = [
    "AUTH_PROBE_THRESHOLD",
    "BURST_WINDOW_SECONDS",
    "DEFAULT_LOOKBACK_HOURS",
    "OAUTH_REFUSAL_THRESHOLD",
    "ROUTE_ENUM_404_THRESHOLD",
    "TOKEN_PROBE_THRESHOLD",
    "VELOCITY_BURST_THRESHOLD",
    "analyze_access_log_anomalies",
    "collect_security_posture",
    "run_security_audit",
]

DEFAULT_LOOKBACK_HOURS = 24
BURST_WINDOW_SECONDS = 60.0
ROUTE_ENUM_404_THRESHOLD = 30
AUTH_PROBE_THRESHOLD = 15
VELOCITY_BURST_THRESHOLD = 120
TOKEN_PROBE_THRESHOLD = 10
OAUTH_REFUSAL_THRESHOLD = 20
OAUTH_TRANSIENT_BACKLOG_THRESHOLD = 500
ACTIVE_LOGIN_THROTTLE_WARN_THRESHOLD = 10
_MAX_ANOMALIES = 50
_MAX_TOP_ERROR_CLIENTS = 20
_AUTH_KEY_FILES = ("master.key", "fedify_service.key", "media_service.key")
_TOKEN_ROUTE_MARKERS = ("/silvercord/{token}", "/support/bundle/{token}", "/support/graph-bundle/{token}", "/invite/{code}", "/entity/{token}")

_NUMBER = r"\d+(?:\.\d+)?"
_ACCESS_RE = re.compile(rf"^(?P<time>\S+) +\S+ +\[claire\.api\.access\] request id=\S+ method=(?P<method>\S+) path=(?P<path>.*) status=(?P<status>\d+) duration_ms=(?P<duration>{_NUMBER})(?P<rest>.*)$")
_CLIENT_GROUP_RE = re.compile(r"\bclient_group=(\S+)")
_SCOPE_RE = re.compile(r"\bscope=(\S+)")
_OAUTH_REFUSAL_RE = re.compile(r"^(?P<time>\S+) +\S+ +\[claire\.api\.oauth\] oauth refusal method=(?P<method>\S+) path=(?P<path>\S+) status=(?P<status>\d+) error=(?P<error>\S+)")


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table_name,)).fetchone()
    return row is not None


def _add_finding(findings: list[dict[str, Any]], *, finding_id: str, severity: str, message: str, detail: dict[str, Any] | None = None) -> None:
    entry: dict[str, Any] = {"id": finding_id, "severity": severity, "message": message}
    if detail:
        entry["detail"] = detail
    findings.append(entry)


def _check_auth_key_permissions(data_dir: Path, findings: list[dict[str, Any]]) -> dict[str, str]:
    auth_dir = data_dir / "auth"
    checked: dict[str, str] = {}
    if not auth_dir.is_dir():
        return checked
    for filename in _AUTH_KEY_FILES:
        key_path = auth_dir / filename
        if not key_path.is_file() or key_path.is_symlink():
            continue
        mode = stat.S_IMODE(key_path.stat().st_mode)
        checked[filename] = oct(mode)
        if mode & 0o077:
            _add_finding(
                findings,
                finding_id="auth_key_permissions",
                severity="high",
                message=f"Auth key file {filename} has broad permissions ({oct(mode)}); restrict to owner-only (0o600).",
                detail={"file": filename, "mode": oct(mode)},
            )
    return checked


def _check_claire_db_posture(db_file: Path, findings: list[dict[str, Any]], *, now: float) -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "present": db_file.is_file(),
        "plugin_auto_enable_new": None,
        "expired_oauth_pending_requests": 0,
        "expired_oauth_device_codes": 0,
        "active_oauth_write_grants": 0,
    }
    if not db_file.is_file():
        return metrics
    conn = _connect_readonly(db_file)
    try:
        if _table_exists(conn, "server_settings"):
            from ..store import plugins as plugins_store

            try:
                plugin_records = plugins_store.read_records(conn)
            except plugins_store.PluginRecordError:
                plugin_records = None
                _add_finding(
                    findings,
                    finding_id="plugin_records_invalid",
                    severity="warn",
                    message="Stored server_settings.plugins JSON could not be parsed.",
                )
            if plugin_records is not None:
                auto_enable = bool(plugin_records.auto_enable_new)
                metrics["plugin_auto_enable_new"] = auto_enable
                if auto_enable:
                    _add_finding(
                        findings,
                        finding_id="plugin_auto_enable_new",
                        severity="warn",
                        message="Plugin auto_enable_new is enabled; new non-overlapping plugins load without per-plugin digest confirmation.",
                    )
        if _table_exists(conn, "oauth_pending_requests"):
            metrics["expired_oauth_pending_requests"] = int(conn.execute("SELECT COUNT(*) FROM oauth_pending_requests WHERE expires_at<? OR consumed_at IS NOT NULL", (now,)).fetchone()[0])
        if _table_exists(conn, "oauth_device_codes"):
            metrics["expired_oauth_device_codes"] = int(conn.execute("SELECT COUNT(*) FROM oauth_device_codes WHERE expires_at<?", (now,)).fetchone()[0])
        if _table_exists(conn, "oauth_tokens"):
            metrics["active_oauth_write_grants"] = int(
                conn.execute(
                    "SELECT COUNT(*) FROM oauth_tokens WHERE revoked_at IS NULL AND rotated_at IS NULL AND expires_at>=? AND (' ' || COALESCE(NULLIF(granted_scope, ''), scope, '') || ' ') LIKE '% write %'",
                    (now,),
                ).fetchone()[0]
            )
    finally:
        conn.close()
    backlog = metrics["expired_oauth_pending_requests"] + metrics["expired_oauth_device_codes"]
    if backlog > OAUTH_TRANSIENT_BACKLOG_THRESHOLD:
        _add_finding(
            findings,
            finding_id="oauth_transient_backlog",
            severity="warn",
            message=f"Expired OAuth transient rows exceed threshold ({backlog} > {OAUTH_TRANSIENT_BACKLOG_THRESHOLD}).",
            detail={
                "expired_oauth_pending_requests": metrics["expired_oauth_pending_requests"],
                "expired_oauth_device_codes": metrics["expired_oauth_device_codes"],
            },
        )
    return metrics


def _check_auth_db_posture(data_dir: Path, findings: list[dict[str, Any]], *, now: float) -> dict[str, Any]:
    path = auth_db.auth_db_path(data_dir)
    metrics: dict[str, Any] = {
        "present": path.is_file(),
        "stale_oidc_states": 0,
        "active_login_throttles": 0,
    }
    if not path.is_file():
        return metrics
    conn = _connect_readonly(path)
    try:
        if _table_exists(conn, "oidc_states"):
            metrics["stale_oidc_states"] = int(conn.execute("SELECT COUNT(*) FROM oidc_states WHERE expires_at<=?", (now,)).fetchone()[0])
        if _table_exists(conn, "login_throttle"):
            metrics["active_login_throttles"] = int(conn.execute("SELECT COUNT(*) FROM login_throttle WHERE retry_after IS NOT NULL AND retry_after>?", (now,)).fetchone()[0])
    finally:
        conn.close()
    if metrics["active_login_throttles"] > ACTIVE_LOGIN_THROTTLE_WARN_THRESHOLD:
        _add_finding(
            findings,
            finding_id="active_login_throttles",
            severity="warn",
            message=f"Active login throttle entries exceed threshold ({metrics['active_login_throttles']} > {ACTIVE_LOGIN_THROTTLE_WARN_THRESHOLD}).",
            detail={"active_login_throttles": metrics["active_login_throttles"]},
        )
    return metrics


def collect_security_posture(settings: Settings, *, now: float | None = None) -> dict[str, Any]:
    """Inspect server configuration, key permissions, and read-only DB state for security risks."""
    when = time.time() if now is None else float(now)
    findings: list[dict[str, Any]] = []
    environment = str(getattr(settings, "environment", "") or "").strip().lower()
    trusted_proxies = str(getattr(settings, "trusted_proxies", "") or "").strip()
    cloudflare_ips_only = bool(getattr(settings, "cloudflare_ips_only", False))
    allow_private = bool(getattr(settings, "allow_private_networks", False))

    if environment == "production" and not trusted_proxies and not cloudflare_ips_only:
        _add_finding(
            findings,
            finding_id="trusted_proxies_empty",
            severity="warn",
            message="CLAIRE_TRUSTED_PROXIES is empty in production; all clients behind the reverse proxy share one rate-limit and log group.",
        )
    if environment == "production" and allow_private:
        _add_finding(
            findings,
            finding_id="allow_private_networks_enabled",
            severity="high",
            message="CLAIRE_ALLOW_PRIVATE_NETWORKS is enabled in production; SSRF private-network blocking is relaxed.",
        )

    data_dir = Path(getattr(settings, "data_dir", "."))
    db_file = Path(getattr(settings, "db_file", data_dir / "claire.db"))
    key_modes = _check_auth_key_permissions(data_dir, findings)
    claire_metrics = _check_claire_db_posture(db_file, findings, now=when)
    auth_metrics = _check_auth_db_posture(data_dir, findings, now=when)

    return {
        "environment": environment or "unknown",
        "key_permissions": key_modes,
        "claire_db": claire_metrics,
        "auth_db": auth_metrics,
        "findings": findings,
    }


def _update_peak_window(window: deque[float], at: float, *, window_seconds: float) -> int:
    cutoff = at - window_seconds
    while window and window[0] < cutoff:
        window.popleft()
    window.append(at)
    return len(window)


def _record_peak(peaks: dict[str, tuple[int, float]], key: str, count: int, at: float) -> None:
    prev = peaks.get(key)
    if prev is None or count > prev[0]:
        peaks[key] = (count, at)


def _is_token_route_path(path: str) -> bool:
    return any(marker in path for marker in _TOKEN_ROUTE_MARKERS)


def analyze_access_log_anomalies(
    log_dir: Path | None,
    *,
    cutoff_timestamp: float | None = None,
    hours: int = DEFAULT_LOOKBACK_HOURS,
    window_seconds: float = BURST_WINDOW_SECONDS,
) -> dict[str, Any]:
    """Scan dated ``claire/api.log`` files for ARTEX-style machine-speed probing and abuse bursts."""
    if log_dir is None:
        return {"state": "absent", "reason": "log_dir_not_set", "files_read": [], "totals": {}, "anomalies": [], "top_error_clients": []}

    c_dir = claire_log_dir(log_dir)
    if c_dir is None or not c_dir.is_dir():
        return {"state": "absent", "reason": "log_file_missing", "files_read": [], "totals": {}, "anomalies": [], "top_error_clients": []}

    files: list[Path] = []
    current_log = c_dir / "api.log"
    if current_log.is_file():
        files.append(current_log)
    files.extend(dated_log_files(c_dir, "api.log"))
    if not files:
        return {"state": "absent", "reason": "log_file_missing", "files_read": [], "totals": {}, "anomalies": [], "top_error_clients": []}

    cutoff = (time.time() - hours * 3600.0) if cutoff_timestamp is None else float(cutoff_timestamp)
    first_at: float | None = None
    last_at: float | None = None
    access_lines = 0
    oauth_refusal_lines = 0
    status_counts: Counter[str] = Counter()
    error_by_client: Counter[str] = Counter()

    all_windows: dict[str, deque[float]] = defaultdict(deque)
    err404_windows: dict[str, deque[float]] = defaultdict(deque)
    auth_windows: dict[str, deque[float]] = defaultdict(deque)
    token_windows: dict[str, deque[float]] = defaultdict(deque)
    oauth_refusal_window: deque[float] = deque()

    peak_velocity: dict[str, tuple[int, float]] = {}
    peak_404: dict[str, tuple[int, float]] = {}
    peak_auth: dict[str, tuple[int, float]] = {}
    peak_token: dict[str, tuple[int, float]] = {}
    peak_oauth_refusal: tuple[int, float] | None = None

    events: list[tuple[float, str, str, int, str]] = []
    oauth_refusal_times: list[tuple[float, str]] = []

    for path_item in files:
        if path_item.suffix in (".gz", ".zst"):
            continue
        try:
            with path_item.open("r", encoding="utf-8", errors="replace") as handle:
                for raw_line in handle:
                    line = raw_line.rstrip("\r\n")
                    if "[claire.api.access]" in line:
                        match = _ACCESS_RE.match(line)
                        if match is None:
                            continue
                        at = parse_instant(match.group("time"))
                        if at is None or at < cutoff:
                            continue
                        status = int(match.group("status"))
                        req_path = match.group("path")
                        rest = match.group("rest") or ""
                        cg_match = _CLIENT_GROUP_RE.search(rest)
                        client_group = cg_match.group(1) if cg_match is not None else "unknown"
                        events.append((at, client_group, req_path, status, match.group("method")))
                    elif "[claire.api.oauth] oauth refusal" in line:
                        match = _OAUTH_REFUSAL_RE.match(line)
                        if match is None:
                            continue
                        at = parse_instant(match.group("time"))
                        if at is None or at < cutoff:
                            continue
                        oauth_refusal_times.append((at, match.group("error")))
        except OSError:
            continue

    events.sort(key=lambda item: item[0])
    oauth_refusal_times.sort(key=lambda item: item[0])

    for at, client_group, req_path, status, _method in events:
        access_lines += 1
        first_at = at if first_at is None or at < first_at else first_at
        last_at = at if last_at is None or at > last_at else last_at
        status_counts[str(status)] += 1
        if status >= 400:
            error_by_client[client_group] += 1

        vel_count = _update_peak_window(all_windows[client_group], at, window_seconds=window_seconds)
        _record_peak(peak_velocity, client_group, vel_count, at)

        if status == 404:
            c404 = _update_peak_window(err404_windows[client_group], at, window_seconds=window_seconds)
            _record_peak(peak_404, client_group, c404, at)
        if status in (401, 403, 429):
            cauth = _update_peak_window(auth_windows[client_group], at, window_seconds=window_seconds)
            _record_peak(peak_auth, client_group, cauth, at)
        if status in (404, 410, 429) and _is_token_route_path(req_path):
            ctok = _update_peak_window(token_windows[client_group], at, window_seconds=window_seconds)
            _record_peak(peak_token, client_group, ctok, at)

    for at, _error in oauth_refusal_times:
        oauth_refusal_lines += 1
        first_at = at if first_at is None or at < first_at else first_at
        last_at = at if last_at is None or at > last_at else last_at
        ref_count = _update_peak_window(oauth_refusal_window, at, window_seconds=window_seconds)
        if peak_oauth_refusal is None or ref_count > peak_oauth_refusal[0]:
            peak_oauth_refusal = (ref_count, at)

    anomalies: list[dict[str, Any]] = []
    for client_group, (count, at) in peak_404.items():
        if count >= ROUTE_ENUM_404_THRESHOLD:
            anomalies.append(
                {
                    "kind": "route_enumeration_404_burst",
                    "severity": "alert",
                    "client_group": client_group,
                    "count": count,
                    "threshold": ROUTE_ENUM_404_THRESHOLD,
                    "window_seconds": int(window_seconds),
                    "peak_at": utc_text(at),
                }
            )
    for client_group, (count, at) in peak_auth.items():
        if count >= AUTH_PROBE_THRESHOLD:
            anomalies.append(
                {
                    "kind": "auth_failure_or_throttle_burst",
                    "severity": "alert",
                    "client_group": client_group,
                    "count": count,
                    "threshold": AUTH_PROBE_THRESHOLD,
                    "window_seconds": int(window_seconds),
                    "peak_at": utc_text(at),
                }
            )
    for client_group, (count, at) in peak_velocity.items():
        if count >= VELOCITY_BURST_THRESHOLD:
            anomalies.append(
                {
                    "kind": "high_velocity_client_burst",
                    "severity": "warn",
                    "client_group": client_group,
                    "count": count,
                    "threshold": VELOCITY_BURST_THRESHOLD,
                    "window_seconds": int(window_seconds),
                    "peak_at": utc_text(at),
                }
            )
    for client_group, (count, at) in peak_token.items():
        if count >= TOKEN_PROBE_THRESHOLD:
            anomalies.append(
                {
                    "kind": "token_route_probe_burst",
                    "severity": "alert",
                    "client_group": client_group,
                    "count": count,
                    "threshold": TOKEN_PROBE_THRESHOLD,
                    "window_seconds": int(window_seconds),
                    "peak_at": utc_text(at),
                }
            )
    if peak_oauth_refusal is not None and peak_oauth_refusal[0] >= OAUTH_REFUSAL_THRESHOLD:
        anomalies.append(
            {
                "kind": "oauth_refusal_burst",
                "severity": "alert",
                "client_group": "*",
                "count": peak_oauth_refusal[0],
                "threshold": OAUTH_REFUSAL_THRESHOLD,
                "window_seconds": int(window_seconds),
                "peak_at": utc_text(peak_oauth_refusal[1]),
            }
        )

    anomalies.sort(key=lambda item: (0 if item["severity"] == "alert" else 1, -int(item["count"]), item["kind"]))
    top_error_clients = [{"client_group": cg, "errors": cnt} for cg, cnt in error_by_client.most_common(_MAX_TOP_ERROR_CLIENTS)]

    return {
        "state": "ok",
        "period": {
            "hours": hours,
            "from": utc_text(first_at) if first_at is not None else None,
            "to": utc_text(last_at) if last_at is not None else None,
        },
        "files_read": [item.name for item in files if item.suffix not in (".gz", ".zst")],
        "totals": {
            "access_lines": access_lines,
            "oauth_refusal_lines": oauth_refusal_lines,
            "status_counts": dict(status_counts),
        },
        "anomalies": anomalies[:_MAX_ANOMALIES],
        "top_error_clients": top_error_clients,
    }


def _build_recommendations(posture_findings: list[dict[str, Any]], anomalies: list[dict[str, Any]]) -> list[str]:
    recs: list[str] = []
    finding_ids = {str(item["id"]) for item in posture_findings}
    anomaly_kinds = {str(item["kind"]) for item in anomalies}
    if "trusted_proxies_empty" in finding_ids:
        recs.append("Set CLAIRE_TRUSTED_PROXIES in .env and run `./cb-manuscript preflight` so rate limits and access logs track real client groups.")
    if "allow_private_networks_enabled" in finding_ids:
        recs.append("Disable CLAIRE_ALLOW_PRIVATE_NETWORKS in production unless required, or restrict targets with CLAIRE_PRIVATE_NETWORK_ALLOWLIST.")
    if "auth_key_permissions" in finding_ids:
        recs.append("Restrict key files under data/auth/ to mode 0600 and re-run `./cb-manuscript app security-audit`.")
    if "plugin_auto_enable_new" in finding_ids:
        recs.append("Review the plugin auto_enable_new setting in /admin/plugins so new plugins require explicit digest review.")
    if "oauth_transient_backlog" in finding_ids:
        recs.append("Inspect OAuth traffic and verify scheduled transient pruning is running via `./cb-manuscript logs api`.")
    if anomaly_kinds:
        recs.append("Block abusive client groups at the external reverse proxy/WAF and capture diagnostics with `./cb-manuscript app support-bundle`.")
    return recs


def run_security_audit(settings: Settings, *, hours: int = DEFAULT_LOOKBACK_HOURS, now: float | None = None) -> dict[str, Any]:
    """Run read-only security posture checks and access-log anomaly analysis."""
    when = time.time() if now is None else float(now)
    posture = collect_security_posture(settings, now=when)
    raw_log_dir = getattr(settings, "log_dir", None)
    log_dir = Path(raw_log_dir) if raw_log_dir else None
    log_anomalies = analyze_access_log_anomalies(log_dir, cutoff_timestamp=when - hours * 3600.0, hours=hours)

    posture_findings = posture["findings"]
    anomalies = log_anomalies["anomalies"]
    has_alert = any(item["severity"] == "high" for item in posture_findings) or any(item["severity"] == "alert" for item in anomalies)
    has_warn = any(item["severity"] == "warn" for item in posture_findings) or any(item["severity"] == "warn" for item in anomalies)
    status = "alert" if has_alert else ("warn" if has_warn else "ok")

    return {
        "status": status,
        "checked_at": utc_text(when),
        "summary": {
            "posture_findings": len(posture_findings),
            "log_anomalies": len(anomalies),
            "log_state": log_anomalies["state"],
        },
        "posture": posture,
        "log_anomalies": log_anomalies,
        "recommendations": _build_recommendations(posture_findings, anomalies),
    }
