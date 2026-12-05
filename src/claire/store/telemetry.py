"""격리된 관측성 데이터베이스 (data/telemetry.db) 및 프로바이더 텔레메트리 스토어.

정본 지식 DB(claire.db)의 쓰기 락 경합 및 용량 오염을 원천 차단하기 위해, 프로바이더 호출 계측, 종료 코드, stderr, Google 정책 차단 진단 데이터는 물리적으로 분리된 telemetry.db에만 기록된다. 텔레메트리 기록 실패는 메인 파이프라인의 성공 여부에 절대 영향을 미치지 않는다(Fire-and-Forget).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from ..core.timefmt import parse_instant

logger = logging.getLogger(__name__)

DEFAULT_TELEMETRY_RETENTION_DAYS = 30

TELEMETRY_SCHEMA = """
CREATE TABLE IF NOT EXISTS provider_telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    document_id TEXT,
    provider TEXT NOT NULL,
    model TEXT,
    call_type TEXT NOT NULL,
    input_chars INTEGER DEFAULT 0,
    input_bytes INTEGER DEFAULT 0,
    delivery_mode TEXT,
    exit_code INTEGER,
    duration_ms INTEGER,
    status TEXT NOT NULL,
    google_block_reason TEXT,
    error_message TEXT,
    output_snippet TEXT,
    summary_verdict TEXT
);
CREATE INDEX IF NOT EXISTS idx_telemetry_doc ON provider_telemetry(document_id);
CREATE INDEX IF NOT EXISTS idx_telemetry_status ON provider_telemetry(status);
CREATE INDEX IF NOT EXISTS idx_telemetry_reason ON provider_telemetry(google_block_reason);
CREATE INDEX IF NOT EXISTS idx_telemetry_time ON provider_telemetry(timestamp);

CREATE TABLE IF NOT EXISTS support_bundles (
    bundle_id TEXT PRIMARY KEY,
    token TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    filepath TEXT NOT NULL,
    days_covered INTEGER NOT NULL,
    target_doc_id TEXT,
    size_bytes INTEGER NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_support_bundles_token ON support_bundles(token);
CREATE INDEX IF NOT EXISTS idx_support_bundles_expires ON support_bundles(expires_at);

CREATE TABLE IF NOT EXISTS mcp_telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    client_id TEXT,
    call_type TEXT NOT NULL,
    tool_name TEXT,
    duration_ms INTEGER,
    status TEXT NOT NULL,
    error_code INTEGER,
    error_message TEXT,
    response_bytes INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_mcp_time ON mcp_telemetry(timestamp);
CREATE INDEX IF NOT EXISTS idx_mcp_client ON mcp_telemetry(client_id);
CREATE INDEX IF NOT EXISTS idx_mcp_tool ON mcp_telemetry(tool_name);
CREATE INDEX IF NOT EXISTS idx_mcp_status ON mcp_telemetry(status);

CREATE TABLE IF NOT EXISTS db_lock_telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    db_name TEXT NOT NULL,
    operation TEXT NOT NULL,
    outcome TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    wait_ms INTEGER NOT NULL DEFAULT 0,
    error_message TEXT
);
CREATE INDEX IF NOT EXISTS idx_db_lock_time ON db_lock_telemetry(timestamp);
CREATE INDEX IF NOT EXISTS idx_db_lock_outcome ON db_lock_telemetry(outcome);

CREATE TABLE IF NOT EXISTS document_merge_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    kb_id INTEGER,
    candidate_id INTEGER,
    provider TEXT NOT NULL,
    model TEXT,
    status TEXT NOT NULL,
    relation TEXT,
    confidence REAL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    failure_reason TEXT,
    diagnostics_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_doc_merge_calls_time ON document_merge_calls(timestamp);
CREATE INDEX IF NOT EXISTS idx_doc_merge_calls_status ON document_merge_calls(status);
CREATE INDEX IF NOT EXISTS idx_doc_merge_calls_candidate ON document_merge_calls(kb_id, candidate_id);
"""

DB_LOCK_THRESHOLDS: dict[str, int] = {
    "watch_failures_24h": 1,
    "watch_retries_24h": 5,
    "watch_slow_waits_24h": 5,
    "action_failures_24h": 3,
    "action_retries_24h": 20,
    "action_p95_wait_ms_24h": 2000,
}



def get_telemetry_db_path(data_dir: Path | str | None) -> Path:
    """데이터 루트 디렉터리 내의 telemetry.db 경로 반환."""
    if data_dir is None:
        return Path("data") / "telemetry.db"
    p = Path(data_dir)
    return p if p.name.endswith(".db") else p / "telemetry.db"


def connect_telemetry(db_path: Path | str) -> sqlite3.Connection:
    """격리된 telemetry.db 전용 연결 생성 및 스키마 초기화."""
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=1.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=1000;")
    conn.executescript(TELEMETRY_SCHEMA)
    _migrate_support_bundles_account_id(conn)
    _migrate_support_bundles_target_link(conn)
    _migrate_mcp_trail_columns(conn)
    _migrate_gate_call_type(conn)
    return conn


def _migrate_gate_call_type(conn: sqlite3.Connection) -> None:
    """The provider method ``judge_research`` has the name ``judge_gate`` (the expansion gate, GLOSSARY.md). Old rows get the new call type (idempotent)."""
    cur = conn.execute("UPDATE provider_telemetry SET call_type='judge_gate' WHERE call_type='judge_research'")
    if cur.rowcount:
        conn.commit()


def _migrate_support_bundles_account_id(conn: sqlite3.Connection) -> None:
    """``support_bundles``에 소유 계정 열을 더한다(멱등). NULL은 서버 전체 번들(관리자 전용)이다."""
    existing = {str(r[1]) for r in conn.execute("PRAGMA table_info(support_bundles)")}
    if "account_id" not in existing:
        conn.execute("ALTER TABLE support_bundles ADD COLUMN account_id INTEGER")
        conn.commit()


def _migrate_support_bundles_target_link(conn: sqlite3.Connection) -> None:
    """``support_bundles`` gets the column ``target_link`` (idempotent): the address of the tracked note or document that the person gave, for the bundle list."""
    existing = {str(r[1]) for r in conn.execute("PRAGMA table_info(support_bundles)")}
    if "target_link" not in existing:
        conn.execute("ALTER TABLE support_bundles ADD COLUMN target_link TEXT")
        conn.commit()


# The columns of the extraction trail of an MCP call (idempotent): the knowledge base and the document of the call, and a JSON object with the facts of the call (for example ``dry_run``, the submitted ``model``, and the codes of the warnings and errors of the answer). A Support Bundle with a tracked document reads them (``query_mcp_trail``).
_MCP_TRAIL_COLUMNS = (("kb_id", "INTEGER"), ("document_id", "TEXT"), ("detail", "TEXT"))


def _migrate_mcp_trail_columns(conn: sqlite3.Connection) -> None:
    existing = {str(r[1]) for r in conn.execute("PRAGMA table_info(mcp_telemetry)")}
    changed = False
    for name, sql_type in _MCP_TRAIL_COLUMNS:
        if name not in existing:
            conn.execute(f"ALTER TABLE mcp_telemetry ADD COLUMN {name} {sql_type}")
            changed = True
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mcp_document ON mcp_telemetry(kb_id, document_id)")
    if changed:
        conn.commit()


def diagnose_google_block(
    returncode: int | None,
    stderr: str | None,
    stdout: str | None,
    status: str | None = None,
) -> str:
    """stderr 및 응답 텍스트에서 Google API 및 CLI 가이드라인/정책 차단 코드를 정밀 분류."""
    combined = f"{stderr or ''}\n{stdout or ''}".lower()

    if "recitation" in combined:
        return "RECITATION"
    if any(k in combined for k in ("safety", "harmful content", "safety_violations", "prohibited_content")):
        return "SAFETY"
    if any(k in combined for k in ("429", "rate_limit", "too many requests", "resourceexhausted")):
        return "RATE_LIMIT_429"
    if any(k in combined for k in ("quota_exceeded", "daily quota", "quota exceeded")):
        return "QUOTA_EXCEEDED"
    if any(k in combined for k in ("max_tokens", "thinking tokens", "token limit", "finishreason_max_tokens")):
        return "MAX_TOKENS"
    if any(k in combined for k in ("invalid_argument", "schema is invalid", "invalid schema", "json_schema", "json schema")) or ("schema" in combined and "invalid" in combined):
        return "INVALID_SCHEMA"
    if any(k in combined for k in ("timeout", "timed out", "deadline_exceeded")):
        return "TIMEOUT"
    if any(k in combined for k in ("env_missing", "not found in path", "permission denied")):
        return "ENV_MISSING"

    if returncode == 0 and (not status or status == "SUCCESS"):
        return "NONE"
    if returncode is not None and returncode != 0:
        return "CLI_ERROR"
    return "NONE"


def evaluate_summary_verdict(
    summary: str | None,
    raw_text: str | None,
    provider_name: str | None = None,
) -> str:
    """추출된 요약문의 내용 실체성 및 결손(Fallback) 형태 판정."""
    from ..extract.prompts import is_corrupted_summary, is_preface_summary

    if not summary or not summary.strip():
        return "EMPTY"

    s = summary.strip()
    if s.startswith("[mock]") or provider_name == "mock":
        return "MOCK_PREFIX"

    if raw_text and len(raw_text) > 50:
        clean_s = s.rstrip("…").strip()
        clean_raw = raw_text.strip()
        if clean_raw.startswith(clean_s) and len(clean_s) <= 210:
            return "RAW_SLICE_200"

    if s.endswith("등에 관한 자료이다.") and len(s) < 100:
        return "TEMPLATE_FALLBACK"

    if is_corrupted_summary(s):
        return "CORRUPTED_ADOC"

    if is_preface_summary(s):
        return "PREFACE_META"

    return "REAL_LLM"


def record_telemetry(
    data_dir: Path | str | None,
    *,
    document_id: str | None = None,
    provider: str,
    model: str | None = None,
    call_type: str,
    input_chars: int = 0,
    input_bytes: int = 0,
    delivery_mode: str = "argv",
    exit_code: int | None = None,
    duration_ms: int = 0,
    status: str = "SUCCESS",
    google_block_reason: str = "NONE",
    error_message: str | None = None,
    output_snippet: str | None = None,
    summary_verdict: str = "N/A",
    timestamp: float | None = None,
) -> None:
    """격리된 telemetry.db에 텔레메트리 1건을 안전하게 기록 (Fire-and-Forget)."""
    ts = timestamp if timestamp is not None else time.time()
    db_path = get_telemetry_db_path(data_dir)
    try:
        conn = connect_telemetry(db_path)
        try:
            conn.execute(
                """INSERT INTO provider_telemetry (
                    timestamp, document_id, provider, model, call_type,
                    input_chars, input_bytes, delivery_mode, exit_code,
                    duration_ms, status, google_block_reason, error_message,
                    output_snippet, summary_verdict
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ts,
                    document_id,
                    provider,
                    model or "",
                    call_type,
                    input_chars,
                    input_bytes,
                    delivery_mode,
                    exit_code,
                    duration_ms,
                    status,
                    google_block_reason,
                    (error_message[:1000] if error_message else None),
                    (output_snippet[:500] if output_snippet else None),
                    summary_verdict,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to record provider telemetry in %s (non-fatal): %s", db_path, e)


def query_telemetry(
    data_dir: Path | str | None,
    *,
    limit: int = 50,
    failed_only: bool = False,
    document_id: str | None = None,
    provider: str | None = None,
    since: float | str | None = None,
) -> list[dict[str, Any]]:
    """격리된 telemetry.db에서 최근 텔레메트리 레코드 조회. ``since`` is Unix seconds or an RFC 3339 text; a text without an offset is UTC (TR7), and a text that is not a time raises ``ValueError``."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return []

    conditions = []
    params: list[Any] = []

    if failed_only:
        conditions.append(
            "(status != 'SUCCESS' OR google_block_reason != 'NONE' OR summary_verdict IN ('RAW_SLICE_200', 'MOCK_PREFIX', 'EMPTY', 'TEMPLATE_FALLBACK'))"
        )
    if document_id:
        conditions.append("document_id = ?")
        params.append(document_id)
    if provider:
        conditions.append("provider = ?")
        params.append(provider)
    if since is not None:
        conditions.append("timestamp >= ?")
        params.append(parse_instant(since))

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    query = f"SELECT * FROM provider_telemetry {where_clause} ORDER BY id DESC LIMIT ?"
    params.append(max(1, limit))

    try:
        conn = connect_telemetry(db_path)
        try:
            cur = conn.execute(query, params)
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to query telemetry from %s: %s", db_path, e)
        return []


def telemetry_summary_stats(
    data_dir: Path | str | None,
    *,
    since: float | str | None = None,
) -> dict[str, Any]:
    """텔레메트리 집계 통계 반환."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return {
            "total_calls": 0,
            "success_calls": 0,
            "failed_calls": 0,
            "success_rate": 0.0,
            "by_provider": {},
            "by_status": {},
            "by_block_reason": {},
            "by_verdict": {},
        }

    where = ""
    params: list[Any] = []
    if since is not None:
        where = "WHERE timestamp >= ?"
        params.append(parse_instant(since))

    try:
        conn = connect_telemetry(db_path)
        try:
            total = conn.execute(f"SELECT COUNT(*) as cnt FROM provider_telemetry {where}", params).fetchone()["cnt"]
            if total == 0:
                return {
                    "total_calls": 0,
                    "success_calls": 0,
                    "failed_calls": 0,
                    "success_rate": 0.0,
                    "by_provider": {},
                    "by_status": {},
                    "by_block_reason": {},
                    "by_verdict": {},
                }

            succ_where = f"{where} AND status='SUCCESS'" if where else "WHERE status='SUCCESS'"
            succ = conn.execute(f"SELECT COUNT(*) as cnt FROM provider_telemetry {succ_where}", params).fetchone()["cnt"]

            def _group_counts(col: str) -> dict[str, int]:
                q = f"SELECT {col}, COUNT(*) as cnt FROM provider_telemetry {where} GROUP BY {col}"
                rows = conn.execute(q, params).fetchall()
                return {str(r[col] or "unknown"): r["cnt"] for r in rows}

            return {
                "total_calls": total,
                "success_calls": succ,
                "failed_calls": total - succ,
                "success_rate": round(succ / total, 4) if total > 0 else 0.0,
                "by_provider": _group_counts("provider"),
                "by_status": _group_counts("status"),
                "by_block_reason": _group_counts("google_block_reason"),
                "by_verdict": _group_counts("summary_verdict"),
            }
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to get telemetry stats: %s", e)
        return {
            "total_calls": 0,
            "error": str(e),
        }


def record_mcp_telemetry(
    data_dir: Path | str | None,
    *,
    client_id: str | None = None,
    call_type: str = "tool_call",
    tool_name: str | None = None,
    duration_ms: int | None = None,
    status: str = "SUCCESS",
    error_code: int | None = None,
    error_message: str | None = None,
    response_bytes: int = 0,
    now_epoch: float | None = None,
    kb_id: int | None = None,
    document_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """MCP 호출 텔레메트리 안전 기록 (Fire-and-Forget). ``kb_id``, ``document_id``, and ``detail`` are the extraction trail of the call (empty for other tools)."""
    try:
        db_path = get_telemetry_db_path(data_dir)
        ts = now_epoch if now_epoch is not None else time.time()
        conn = connect_telemetry(db_path)
        try:
            conn.execute(
                """
                INSERT INTO mcp_telemetry (
                    timestamp, client_id, call_type, tool_name,
                    duration_ms, status, error_code, error_message, response_bytes,
                    kb_id, document_id, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    client_id,
                    call_type,
                    tool_name,
                    duration_ms,
                    status,
                    error_code,
                    error_message,
                    response_bytes,
                    kb_id,
                    document_id,
                    json.dumps(detail, ensure_ascii=False, sort_keys=True) if detail else None,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to record MCP telemetry: %s", e)


def query_mcp_telemetry(
    data_dir: Path | str | None,
    *,
    since: str | float | None = None,
    client_id: str | None = None,
    tool_name: str | None = None,
    status: str | None = None,
    limit: int = 1000,
) -> list[dict[str, Any]]:
    """지정된 조건의 MCP 텔레메트리 레코드 목록 조회."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return []

    conditions = []
    params: list[Any] = []

    if since is not None:
        conditions.append("timestamp >= ?")
        params.append(parse_instant(since))

    if client_id:
        conditions.append("client_id = ?")
        params.append(client_id)

    if tool_name:
        conditions.append("tool_name = ?")
        params.append(tool_name)

    if status:
        conditions.append("status = ?")
        params.append(status)

    where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    query = f"""
    SELECT id, timestamp, client_id, call_type, tool_name, duration_ms,
           status, error_code, error_message, response_bytes, kb_id, document_id, detail
    FROM mcp_telemetry
    {where_clause}
    ORDER BY timestamp DESC
    LIMIT ?
    """
    params.append(limit)

    try:
        conn = connect_telemetry(db_path)
        try:
            rows = conn.execute(query, params).fetchall()
            return [_mcp_row(r) for r in rows]
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to query MCP telemetry: %s", e)
        return []


def _mcp_row(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    raw = out.get("detail")
    if isinstance(raw, str) and raw:
        try:
            out["detail"] = json.loads(raw)
        except ValueError:
            out["detail"] = {"unreadable": True}
    return out


def query_mcp_trail(
    data_dir: Path | str | None,
    *,
    kb_id: int,
    document_id: str,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """The MCP calls of one document of one knowledge base, oldest first (the extraction trail of a Support Bundle). The file is opened read-only; an absent file or a read error gives an empty list."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return []
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        try:
            columns = {str(r[1]) for r in conn.execute("PRAGMA table_info(mcp_telemetry)")}
            if "document_id" not in columns:
                return []
            rows = conn.execute(
                "SELECT id, timestamp, client_id, tool_name, duration_ms, status, error_code, error_message, response_bytes, detail "
                "FROM mcp_telemetry WHERE kb_id = ? AND document_id = ? ORDER BY timestamp DESC, id DESC LIMIT ?",
                (int(kb_id), str(document_id), int(limit)),
            ).fetchall()
            return [_mcp_row(r) for r in reversed(rows)]
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning("Failed to read the MCP trail: %s", e)
        return []


def mcp_summary_stats(
    data_dir: Path | str | None,
    *,
    since: str | float | None = None,
) -> dict[str, Any]:
    """지정된 기간 동안의 MCP 텔레메트리 통계 요약 (성공률, p50/p95, 도구별 분포)."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return {
            "total_calls": 0,
            "success_calls": 0,
            "failed_calls": 0,
            "success_rate": 0.0,
            "latencies_ms": {"p50": 0.0, "p95": 0.0},
            "calls_by_tool": {},
            "calls_by_client": {},
            "errors_by_type": {},
        }

    conditions = []
    params: list[Any] = []
    if since is not None:
        conditions.append("timestamp >= ?")
        params.append(parse_instant(since))

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    try:
        conn = connect_telemetry(db_path)
        try:
            total = conn.execute(f"SELECT COUNT(*) as cnt FROM mcp_telemetry {where}", params).fetchone()["cnt"]
            if total == 0:
                return {
                    "total_calls": 0,
                    "success_calls": 0,
                    "failed_calls": 0,
                    "success_rate": 0.0,
                    "latencies_ms": {"p50": 0.0, "p95": 0.0},
                    "calls_by_tool": {},
                    "calls_by_client": {},
                    "errors_by_type": {},
                }

            succ_where = f"{where} AND status='SUCCESS'" if where else "WHERE status='SUCCESS'"
            succ = conn.execute(f"SELECT COUNT(*) as cnt FROM mcp_telemetry {succ_where}", params).fetchone()["cnt"]

            durations_rows = conn.execute(
                f"SELECT duration_ms FROM mcp_telemetry {where} AND duration_ms IS NOT NULL ORDER BY duration_ms ASC"
                if where else
                "SELECT duration_ms FROM mcp_telemetry WHERE duration_ms IS NOT NULL ORDER BY duration_ms ASC",
                params,
            ).fetchall()
            durations = [r["duration_ms"] for r in durations_rows if r["duration_ms"] is not None]
            p50 = 0.0
            p95 = 0.0
            if durations:
                n = len(durations)
                p50 = float(durations[int(n * 0.50)])
                p95 = float(durations[min(int(n * 0.95), n - 1)])

            def _group_counts(col: str) -> dict[str, int]:
                q = f"SELECT {col}, COUNT(*) as cnt FROM mcp_telemetry {where} GROUP BY {col}"
                rows = conn.execute(q, params).fetchall()
                return {str(r[col] or "unknown"): r["cnt"] for r in rows}

            err_where = f"{where} AND status != 'SUCCESS'" if where else "WHERE status != 'SUCCESS'"
            err_rows = conn.execute(
                f"SELECT status, COUNT(*) as cnt FROM mcp_telemetry {err_where} GROUP BY status",
                params,
            ).fetchall()
            errors_by_type = {str(r["status"]): r["cnt"] for r in err_rows}

            return {
                "total_calls": total,
                "success_calls": succ,
                "failed_calls": total - succ,
                "success_rate": round(succ / total, 4) if total > 0 else 0.0,
                "latencies_ms": {"p50": p50, "p95": p95},
                "calls_by_tool": _group_counts("tool_name"),
                "calls_by_client": _group_counts("client_id"),
                "errors_by_type": errors_by_type,
            }
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to get MCP telemetry stats: %s", e)
        return {
            "total_calls": 0,
            "error": str(e),
        }


def prune_old_telemetry(data_dir: Path | str | None, retention_days: int = 14) -> int:
    """보존 기한(기본 14일)이 지난 구 텔레메트리 레코드 자동 삭제."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return 0

    cutoff = time.time() - (retention_days * 86400.0)
    try:
        conn = connect_telemetry(db_path)
        try:
            cur1 = conn.execute("DELETE FROM provider_telemetry WHERE timestamp < ?", (cutoff,))
            cur2 = conn.execute("DELETE FROM mcp_telemetry WHERE timestamp < ?", (cutoff,))
            cur3 = conn.execute("DELETE FROM db_lock_telemetry WHERE timestamp < ?", (cutoff,))
            cur4 = conn.execute("DELETE FROM document_merge_calls WHERE timestamp < ?", (cutoff,))
            deleted = cur1.rowcount + cur2.rowcount + cur3.rowcount + cur4.rowcount
            conn.commit()
            return deleted
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("Failed to prune telemetry in %s: %s", db_path, e)
        return 0


def register_support_bundle(
    data_dir: Path | str | None,
    *,
    bundle_id: str,
    token: str,
    filename: str,
    filepath: str,
    days_covered: int,
    size_bytes: int,
    created_at: float,
    expires_at: float,
    target_doc_id: str | None = None,
    account_id: int | None = None,
    target_link: str | None = None,
) -> None:
    """생성된 Support Bundle 메타데이터를 telemetry.db에 등록. ``account_id``가 있으면 그 계정 범위 번들이다. ``target_link`` is the address of the tracked item."""
    db_path = get_telemetry_db_path(data_dir)
    conn = connect_telemetry(db_path)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO support_bundles (
                bundle_id, token, filename, filepath, days_covered,
                target_doc_id, size_bytes, created_at, expires_at, account_id, target_link
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bundle_id,
                token,
                filename,
                str(filepath),
                days_covered,
                target_doc_id,
                size_bytes,
                created_at,
                expires_at,
                account_id,
                target_link,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def lookup_support_bundle_by_token(
    data_dir: Path | str | None,
    token: str,
) -> dict[str, Any] | None:
    """다운로드 토큰으로 Support Bundle 레코드 조회."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return None
    conn = connect_telemetry(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM support_bundles WHERE token = ?",
            (token,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def delete_support_bundle(
    data_dir: Path | str | None,
    bundle_id: str,
) -> None:
    """Support Bundle 레코드 삭제."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return
    conn = connect_telemetry(db_path)
    try:
        conn.execute("DELETE FROM support_bundles WHERE bundle_id = ?", (bundle_id,))
        conn.commit()
    finally:
        conn.close()


def list_active_support_bundles(
    data_dir: Path | str | None,
    now_epoch: float | None = None,
    *,
    account_id: int | None = None,
    server_only: bool = False,
) -> list[dict[str, Any]]:
    """만료되지 않은 활성 Support Bundle 목록 조회. ``account_id``를 주면 그 계정 범위 번들만 돌려준다. ``server_only`` gives only the server-wide bundles (``account_id`` NULL)."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return []
    now = now_epoch if now_epoch is not None else time.time()
    conn = connect_telemetry(db_path)
    try:
        if server_only:
            rows = conn.execute(
                "SELECT * FROM support_bundles WHERE expires_at > ? AND account_id IS NULL ORDER BY created_at DESC",
                (now,),
            ).fetchall()
        elif account_id is None:
            rows = conn.execute(
                "SELECT * FROM support_bundles WHERE expires_at > ? ORDER BY created_at DESC",
                (now,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM support_bundles WHERE expires_at > ? AND account_id = ? ORDER BY created_at DESC",
                (now, int(account_id)),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def clean_expired_support_bundles(
    data_dir: Path | str | None,
    now_epoch: float | None = None,
) -> list[str]:
    """만료된(기본 6시간 초과) Support Bundle 레코드 정리 및 대상 파일 경로 목록 반환."""
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return []
    now = now_epoch if now_epoch is not None else time.time()
    conn = connect_telemetry(db_path)
    try:
        rows = conn.execute(
            "SELECT filepath FROM support_bundles WHERE expires_at <= ?",
            (now,),
        ).fetchall()
        expired_paths = [r["filepath"] for r in rows]
        conn.execute("DELETE FROM support_bundles WHERE expires_at <= ?", (now,))
        conn.commit()
        return expired_paths
    finally:
        conn.close()


def record_db_lock_event(
    data_dir: Path | str | None,
    *,
    db_name: str = "claire.db",
    operation: str = "db_write",
    outcome: str = "retried_ok",
    attempts: int = 1,
    wait_ms: int = 0,
    error_message: str | None = None,
    timestamp: float | None = None,
) -> None:
    """Record one SQLite write-lock contention event into ``telemetry.db`` (fire-and-forget)."""
    if data_dir is None:
        return
    from ..core.secret_scrub import scrub_text

    ts = time.time() if timestamp is None else float(timestamp)
    db_path = get_telemetry_db_path(data_dir)
    safe_err = scrub_text(error_message)[:500] if error_message else None
    try:
        conn = connect_telemetry(db_path)
        try:
            conn.execute(
                "INSERT INTO db_lock_telemetry (timestamp, db_name, operation, outcome, attempts, wait_ms, error_message) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ts, str(db_name or "claire.db")[:64], str(operation or "db_write")[:128], str(outcome or "retried_ok")[:32], max(1, int(attempts)), max(0, int(wait_ms)), safe_err),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to record db_lock_telemetry: %s", exc)


def summarize_db_lock_health(
    data_dir: Path | str | None,
    *,
    window_hours: int = 24,
    now: float | None = None,
    recent_limit: int = 10,
) -> dict[str, Any]:
    """Summarize SQLite lock contention metrics and return scaling verdict."""
    cur_now = time.time() if now is None else float(now)
    win_h = max(1, int(window_hours))
    cutoff_24h = cur_now - win_h * 3600.0
    cutoff_7d = cur_now - 7 * 86400.0
    metrics = {
        "retries_24h": 0,
        "failures_24h": 0,
        "slow_waits_24h": 0,
        "max_wait_ms_24h": 0,
        "p95_wait_ms_24h": 0,
        "retries_7d": 0,
        "failures_7d": 0,
    }
    recent_events: list[dict[str, Any]] = []
    db_path = get_telemetry_db_path(data_dir)
    if data_dir is not None and db_path.is_file():
        try:
            conn = connect_telemetry(db_path)
            try:
                rows_24h = conn.execute(
                    "SELECT outcome, wait_ms FROM db_lock_telemetry WHERE timestamp >= ?",
                    (cutoff_24h,),
                ).fetchall()
                waits: list[int] = []
                for row in rows_24h:
                    outcome = str(row["outcome"] or "")
                    wait_val = max(0, int(row["wait_ms"] or 0))
                    waits.append(wait_val)
                    if outcome == "retried_ok":
                        metrics["retries_24h"] += 1
                    elif outcome == "lock_failed":
                        metrics["failures_24h"] += 1
                    if outcome == "slow_wait" or wait_val >= 500:
                        metrics["slow_waits_24h"] += 1
                if waits:
                    waits.sort()
                    metrics["max_wait_ms_24h"] = waits[-1]
                    p95_idx = min(len(waits) - 1, int((len(waits) - 1) * 0.95))
                    metrics["p95_wait_ms_24h"] = waits[p95_idx]

                row_7d = conn.execute(
                    "SELECT "
                    "COALESCE(SUM(CASE WHEN outcome='retried_ok' THEN 1 ELSE 0 END), 0) AS retries_7d, "
                    "COALESCE(SUM(CASE WHEN outcome='lock_failed' THEN 1 ELSE 0 END), 0) AS failures_7d "
                    "FROM db_lock_telemetry WHERE timestamp >= ?",
                    (cutoff_7d,),
                ).fetchone()
                if row_7d is not None:
                    metrics["retries_7d"] = int(row_7d["retries_7d"] or 0)
                    metrics["failures_7d"] = int(row_7d["failures_7d"] or 0)

                recent_rows = conn.execute(
                    "SELECT timestamp, db_name, operation, outcome, attempts, wait_ms, error_message "
                    "FROM db_lock_telemetry ORDER BY timestamp DESC, id DESC LIMIT ?",
                    (max(1, int(recent_limit)),),
                ).fetchall()
                from ..core.secret_scrub import scrub_text

                for r in recent_rows:
                    recent_events.append(
                        {
                            "timestamp": float(r["timestamp"]),
                            "db_name": str(r["db_name"]),
                            "operation": str(r["operation"]),
                            "outcome": str(r["outcome"]),
                            "attempts": int(r["attempts"] or 1),
                            "wait_ms": int(r["wait_ms"] or 0),
                            "error_message": scrub_text(r["error_message"]) if r["error_message"] else None,
                        }
                    )
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to summarize db_lock_telemetry: %s", exc)

    status = "healthy"
    if (
        metrics["failures_24h"] >= DB_LOCK_THRESHOLDS["action_failures_24h"]
        or metrics["retries_24h"] >= DB_LOCK_THRESHOLDS["action_retries_24h"]
        or metrics["p95_wait_ms_24h"] >= DB_LOCK_THRESHOLDS["action_p95_wait_ms_24h"]
    ):
        status = "action_recommended"
    elif (
        metrics["failures_24h"] >= DB_LOCK_THRESHOLDS["watch_failures_24h"]
        or metrics["retries_24h"] >= DB_LOCK_THRESHOLDS["watch_retries_24h"]
        or metrics["slow_waits_24h"] >= DB_LOCK_THRESHOLDS["watch_slow_waits_24h"]
    ):
        status = "watch"

    return {
        "status": status,
        "window_hours": win_h,
        "metrics": metrics,
        "thresholds": dict(DB_LOCK_THRESHOLDS),
        "recent_events": recent_events,
    }


def record_document_merge_telemetry(
    data_dir: Path | str | None,
    *,
    kb_id: int | None = None,
    candidate_id: int | None = None,
    provider: str,
    model: str | None = None,
    status: str,
    relation: str | None = None,
    confidence: float | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    latency_ms: int = 0,
    failure_reason: str | None = None,
    diagnostics: dict[str, Any] | None = None,
    timestamp: float | None = None,
) -> None:
    """Record one document merge LLM judgement call or failure diagnostic into telemetry.db (fire-and-forget, PRINCIPLES A4)."""
    if data_dir is None:
        return
    from ..core.secret_scrub import scrub_text

    ts = time.time() if timestamp is None else float(timestamp)
    db_path = get_telemetry_db_path(data_dir)
    safe_reason = scrub_text(failure_reason)[:1000] if failure_reason else None
    diag_payload: str | None = None
    if diagnostics:
        raw_diag = json.dumps(diagnostics, ensure_ascii=False, sort_keys=True)
        diag_payload = scrub_text(raw_diag)[:4000]
    try:
        conn = connect_telemetry(db_path)
        try:
            conn.execute(
                "INSERT INTO document_merge_calls (timestamp, kb_id, candidate_id, provider, model, status, relation, confidence, input_tokens, output_tokens, latency_ms, failure_reason, diagnostics_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ts,
                    int(kb_id) if kb_id is not None else None,
                    int(candidate_id) if candidate_id is not None else None,
                    str(provider or "unknown")[:64],
                    str(model or "")[:128],
                    str(status or "error")[:64],
                    str(relation)[:32] if relation else None,
                    float(confidence) if confidence is not None else None,
                    max(0, int(input_tokens)),
                    max(0, int(output_tokens)),
                    max(0, int(latency_ms)),
                    safe_reason,
                    diag_payload,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to record document merge telemetry in %s (non-fatal): %s", db_path, exc)


def query_document_merge_telemetry(
    data_dir: Path | str | None,
    *,
    limit: int = 50,
    kb_id: int | None = None,
    candidate_id: int | None = None,
    status: str | None = None,
    failed_only: bool = False,
    since: float | str | None = None,
) -> list[dict[str, Any]]:
    """Return recent document merge judgement telemetry rows from telemetry.db."""
    if data_dir is None:
        return []
    db_path = get_telemetry_db_path(data_dir)
    if not db_path.is_file():
        return []

    conditions: list[str] = []
    params: list[Any] = []
    if kb_id is not None:
        conditions.append("kb_id = ?")
        params.append(int(kb_id))
    if candidate_id is not None:
        conditions.append("candidate_id = ?")
        params.append(int(candidate_id))
    if status:
        conditions.append("status = ?")
        params.append(status)
    if failed_only:
        conditions.append("status != 'valid'")
    if since is not None:
        conditions.append("timestamp >= ?")
        params.append(parse_instant(since))

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    query = f"SELECT * FROM document_merge_calls {where_clause} ORDER BY id DESC LIMIT ?"
    params.append(max(1, int(limit)))

    try:
        conn = connect_telemetry(db_path)
        try:
            rows = conn.execute(query, params).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                raw_diag = item.get("diagnostics_json")
                if isinstance(raw_diag, str) and raw_diag:
                    try:
                        item["diagnostics"] = json.loads(raw_diag)
                    except ValueError:
                        item["diagnostics"] = {"unreadable": True}
                else:
                    item["diagnostics"] = None
                out.append(item)
            return out
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to query document merge telemetry from %s: %s", db_path, exc)
        return []


