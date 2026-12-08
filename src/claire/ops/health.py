"""시스템 건강 상태와 경량 liveness를 구조화 dict로 산출한다.

`ok`  = 서비스가 DB 에 접근 가능한 살아있는 상태인가(헬스체크 liveness). `degraded` = 살아는 있으나 사람이 봐야 할 신호(error/failed inbox 누적)가 있는가. 조회만 하고 아무것도 변경하지 않는다.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ..core.config import Settings
from ..store import auth_db, client_db, db as dbm
from ..store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager

RECOVER_MAX_ATTEMPTS = 5  # recover-loop 기본값과 동일(due 계산용)


def _connect_readonly(db_path: str | Path) -> sqlite3.Connection:
    """헬스체크용 읽기 전용 연결.

    dbm.connect()는 부모 디렉터리/DB를 만들고 WAL pragma를 설정하므로 상태 조회에는 사용하지 않는다. DB가 없거나 열 수 없으면 그대로 실패해 liveness가 이를 보고한다.
    """
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    """DB에 기록된 스키마 버전을 읽고 형식을 검증한다."""
    row = conn.execute(
        "SELECT value FROM meta WHERE key='schema_version'"
    ).fetchone()
    if row is None:
        raise RuntimeError("schema_version metadata is missing")
    try:
        return int(row["value"])
    except (TypeError, ValueError) as e:
        raise RuntimeError(f"invalid schema_version: {row['value']!r}") from e


def require_current_schema(conn: sqlite3.Connection) -> int:
    """현재 공통 버전과 계보인지 읽기 전용으로 검증한다."""
    return dbm.require_current_schema(conn)


def _active_databases(s: Settings) -> list[tuple[KnowledgeBaseInfo, Settings]]:
    """읽기 전용 점검 대상 목록을 만든다(레지스트리 생성 금지)."""
    manager = KnowledgeBaseManager(s, writable=False)
    return manager.active_kb_settings(s)


def _check_database(theme: KnowledgeBaseInfo, theme_settings: Settings) -> dict:
    item: dict = {
        "kb_id": theme.id,
        "theme_label": theme.label,
        "db_path": str(theme_settings.db_file),
        "ok": True,
    }
    try:
        if not theme_settings.db_file.is_file():
            raise FileNotFoundError(f"database missing: {theme_settings.db_file}")
        conn = _connect_readonly(theme_settings.db_file)
        try:
            item["schema_version"] = require_current_schema(conn)
            item["schema_lineage"] = dbm.stored_schema_lineage(conn)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        item["ok"] = False
        item["db"] = f"error: {exc}"
        return item
    item["db"] = "ok"
    return item


def _group_targets_by_db_path(targets: list[tuple[KnowledgeBaseInfo, Settings]]) -> list[tuple[Path, Settings, list[KnowledgeBaseInfo]]]:
    """Group knowledge bases by unique database file path in first-seen order."""
    grouped: dict[Path, tuple[Settings, list[KnowledgeBaseInfo]]] = {}
    order: list[Path] = []
    for theme, theme_settings in targets:
        resolved = Path(theme_settings.db_file).resolve()
        if resolved not in grouped:
            grouped[resolved] = (theme_settings, [theme])
            order.append(resolved)
        else:
            grouped[resolved][1].append(theme)
    return [(path, grouped[path][0], grouped[path][1]) for path in order]


def _check_knowledge_database(db_file: Path, themes: list[KnowledgeBaseInfo]) -> dict:
    """Read-only schema check for one physical knowledge database file."""
    item: dict = {
        "db_path": str(db_file),
        "ok": True,
        "kb_count": len(themes),
        "kb_ids": [theme.id for theme in themes],
    }
    try:
        if not db_file.is_file():
            raise FileNotFoundError(f"database missing: {db_file}")
        conn = _connect_readonly(db_file)
        try:
            item["schema_version"] = require_current_schema(conn)
            item["schema_lineage"] = dbm.stored_schema_lineage(conn)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        item["ok"] = False
        item["db"] = f"error: {exc}"
        return item
    item["db"] = "ok"
    return item


def _check_auth_database(s: Settings) -> dict:
    """Read-only schema check for auth.db without file creation."""
    path = auth_db.auth_db_path(s.data_dir)
    item: dict = {
        "name": "auth.db",
        "db_path": str(path),
        "expected_schema_version": auth_db.AUTH_DB_SCHEMA_VERSION,
    }
    if not path.exists():
        item.update(present=False, ok=True, schema_version=None, db="not_initialized")
        return item
    item["present"] = True
    try:
        if not path.is_file():
            raise FileNotFoundError(f"auth.db is not a regular file: {path}")
        conn = _connect_readonly(path)
        try:
            version = auth_db._stored_schema_version(conn)
        finally:
            conn.close()
        if version is None:
            raise RuntimeError("auth.db schema_version metadata is missing")
        if version != auth_db.AUTH_DB_SCHEMA_VERSION:
            raise RuntimeError(f"auth.db schema_version mismatch: actual={version}, expected={auth_db.AUTH_DB_SCHEMA_VERSION}")
    except Exception as exc:  # noqa: BLE001
        item.update(ok=False, schema_version=None, db=f"error: {exc}")
        return item
    item.update(ok=True, schema_version=version, db="ok")
    return item


def _check_client_database(s: Settings) -> dict:
    """Read-only schema check for client.db without file creation."""
    path = client_db.client_db_path(s.db_file)
    item: dict = {
        "name": "client.db",
        "db_path": str(path),
        "expected_schema_version": client_db.CLIENT_SCHEMA_VERSION,
        "expected_schema_lineage": client_db.CLIENT_SCHEMA_LINEAGE,
    }
    if not path.exists():
        item.update(present=False, ok=True, schema_version=None, schema_lineage=None, db="not_initialized")
        return item
    item["present"] = True
    try:
        if not path.is_file():
            raise FileNotFoundError(f"client.db is not a regular file: {path}")
        conn = _connect_readonly(path)
        try:
            version = client_db.stored_client_version(conn)
            row = conn.execute("SELECT value FROM client_meta WHERE key='schema_lineage'").fetchone() if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='client_meta'").fetchone() is not None else None
            lineage = str(row["value"]) if row is not None else None
        finally:
            conn.close()
        if version is None:
            raise RuntimeError("client.db schema_version metadata is missing")
        if version != client_db.CLIENT_SCHEMA_VERSION:
            raise RuntimeError(f"client.db schema_version mismatch: actual={version}, expected={client_db.CLIENT_SCHEMA_VERSION}")
        if lineage != client_db.CLIENT_SCHEMA_LINEAGE:
            raise RuntimeError(f"client.db schema_lineage mismatch: actual={lineage!r}, expected={client_db.CLIENT_SCHEMA_LINEAGE!r}")
    except Exception as exc:  # noqa: BLE001
        item.update(ok=False, schema_version=None, schema_lineage=None, db=f"error: {exc}")
        return item
    item.update(ok=True, schema_version=version, schema_lineage=lineage, db="ok")
    return item


def _store_entry_from_knowledge_db(item: dict) -> dict:
    """Map one deduplicated knowledge database check to a store summary entry."""
    return {
        "name": Path(item["db_path"]).name,
        "db_path": item["db_path"],
        "present": Path(item["db_path"]).exists(),
        "ok": item["ok"],
        "schema_version": item.get("schema_version"),
        "expected_schema_version": dbm.SCHEMA_VERSION,
        "schema_lineage": item.get("schema_lineage"),
        "expected_schema_lineage": dbm.SCHEMA_LINEAGE,
        "kb_count": item["kb_count"],
        "db": item["db"],
    }


def _aggregate_db_status(knowledge_items: list[dict], extra_stores: list[dict]) -> tuple[bool, str]:
    """Compute overall database ok flag and summary message across all stores."""
    knowledge_ok = all(item["ok"] for item in knowledge_items)
    extra_ok = all(store["ok"] for store in extra_stores)
    overall_ok = knowledge_ok and extra_ok
    if overall_ok:
        return True, "ok"
    if not knowledge_ok:
        if len(knowledge_items) == 1:
            return False, knowledge_items[0]["db"]
        return False, "error: one or more theme databases failed"
    failed_store = next(store for store in extra_stores if not store["ok"])
    return False, f"error: {failed_store['name']}: {failed_store['db']}"


def liveness_report(s: Settings) -> dict:
    """모든 활성 DB의 접근성과 현재 schema version/lineage를 읽기 전용 점검."""

    out: dict = {
        "ok": True,
        "expected_schema_version": dbm.SCHEMA_VERSION,
        "expected_schema_lineage": dbm.SCHEMA_LINEAGE,
    }
    try:
        targets = _active_databases(s)
    except Exception as e:  # noqa: BLE001
        out["ok"] = False
        out["db"] = f"error: theme registry: {e}"
        out["databases"] = []
        out["kb_count"] = 0
        out["stores"] = []
        return out

    grouped = _group_targets_by_db_path(targets)
    databases = [_check_knowledge_database(theme_settings.db_file, themes) for _resolved, theme_settings, themes in grouped]
    extra_stores = [_check_auth_database(s), _check_client_database(s)]
    out["databases"] = databases
    out["kb_count"] = len(targets)
    out["stores"] = [_store_entry_from_knowledge_db(item) for item in databases] + extra_stores
    out["ok"], out["db"] = _aggregate_db_status(databases, extra_stores)
    if len(databases) == 1 and databases[0].get("schema_version") is not None:
        out["schema_version"] = databases[0]["schema_version"]
        out["schema_lineage"] = databases[0]["schema_lineage"]
    return out


def health_report(s: Settings, provider_name: str) -> dict:
    out: dict = {
        "ok": True,
        "provider": provider_name,
        "expected_schema_version": dbm.SCHEMA_VERSION,
        "expected_schema_lineage": dbm.SCHEMA_LINEAGE,
    }
    try:
        targets = _active_databases(s)
    except Exception as e:  # noqa: BLE001
        out["ok"] = False
        out["db"] = f"error: theme registry: {e}"
        out["databases"] = []
        out["stores"] = []
        return out

    databases: list[dict] = []
    inbox: dict[str, int] = {}
    refresh_pending = 0
    recover_due = 0
    expand_pending = 0
    graph = {"documents": 0, "entities": 0, "relations": 0}
    for theme, theme_settings in targets:
        item = _check_database(theme, theme_settings)
        if item["ok"]:
            try:
                conn = _connect_readonly(theme_settings.db_file)
                try:
                    item_inbox = dbm.inbox_status_counts(conn, kb_id=theme.id)
                    item_refresh = len(dbm.pending_refresh(conn, kb_id=theme.id))
                    item_recover = len(
                        dbm.due_for_recovery(
                            conn, max_attempts=RECOVER_MAX_ATTEMPTS, kb_id=theme.id
                        )
                    )
                    item_expand = len(dbm.pending_expand(conn, kb_id=theme.id))
                    counts = dbm.counts(conn, kb_id=theme.id)
                finally:
                    conn.close()
                item_graph = {
                    key: counts[key]
                    for key in ("documents", "entities", "relations")
                }
                item.update(
                    inbox=item_inbox,
                    refresh_pending=item_refresh,
                    recover_due=item_recover,
                    expand_pending=item_expand,
                    graph=item_graph,
                )
                for key, value in item_inbox.items():
                    inbox[key] = inbox.get(key, 0) + value
                refresh_pending += item_refresh
                recover_due += item_recover
                expand_pending += item_expand
                for key, value in item_graph.items():
                    graph[key] += value
            except Exception as exc:  # noqa: BLE001
                item["ok"] = False
                item["db"] = f"error: {exc}"
        databases.append(item)

    grouped = _group_targets_by_db_path(targets)
    knowledge_stores = [_store_entry_from_knowledge_db(_check_knowledge_database(theme_settings.db_file, themes)) for _resolved, theme_settings, themes in grouped]
    extra_stores = [_check_auth_database(s), _check_client_database(s)]
    out["databases"] = databases
    out["stores"] = knowledge_stores + extra_stores
    out["ok"], out["db"] = _aggregate_db_status(databases, extra_stores)
    if len(databases) == 1 and databases[0].get("schema_version") is not None:
        out["schema_version"] = databases[0]["schema_version"]
        out["schema_lineage"] = databases[0]["schema_lineage"]
    out["inbox"] = inbox
    out["refresh_pending"] = refresh_pending
    out["recover_due"] = recover_due
    out["expand_pending"] = expand_pending
    out["graph"] = graph

    errors = inbox.get("error", 0)
    failed = inbox.get("failed", 0)
    out["degraded"] = (errors + failed) > 0
    if out["degraded"]:
        out["attention"] = {"error": errors, "failed": failed}
    return out
