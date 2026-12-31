"""Submission lifecycle, dedicated SQLite store, review orchestration, and atomic activation for agent-submitted ingest adapter plugins.

Design: ``docs/design/AGENT_SUBMITTED_INGEST_ADAPTER_DESIGN.md``. Submission records live in ``<data_dir>/plugin_submissions/submissions.db`` (separate from ``claire.db`` per ``docs/PRINCIPLES.md`` ``A4``). Approved active plugins are unpacked into ``<data_dir>/submitted_plugins/ingest_adapter/<plugin_id>/``.
"""

from __future__ import annotations

import base64
import binascii
import inspect
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..core.config import ProviderUnavailableError
from ..ingest.hosts import url_host
from . import SUBMITTED_PUBLISHER, TYPE_INGEST_ADAPTER
from . import files as plugin_files
from . import runtime as rt
from .files import PluginFileError, folder_digest
from .manifest import Manifest, ManifestError
from .service import running_core_commit, start_store
from .submitted_guard import (
    ALLOWED_IMPORT_PREFIXES,
    ALLOWED_SUFFIXES,
    FORBIDDEN_BUILTINS,
    FORBIDDEN_DUNDERS,
    FORBIDDEN_FRAME_ATTRS,
    MAX_ARCHIVE_BYTES,
    MAX_ARCHIVE_FILES,
    MAX_DECOMPRESSED_BYTES,
    MAX_PY_BYTES,
    MAX_PY_LINES,
    SubmittedArchiveError,
    _write_verified_files,
    check_submitted_files,
    compute_archive_files_digest,
    parse_submitted_manifest_bytes,
    run_isolated_conformance_subprocess,
    unpack_and_validate_zip,
    validate_submitted_manifest,
)

log = logging.getLogger(__name__)

MAX_SUBMISSIONS_PER_HOUR = 10
MAX_AUTO_ACTIVATIONS_PER_HOUR = 5
_MAX_BASE64_INPUT_CHARS = 4 * 1024 * 1024
_MAX_SUMMARY_CHARS = 4000
_FALLBACK_COMMIT = "0" * 40

STATUS_REJECTED_STATIC = "rejected_static"
STATUS_PENDING_REVIEW = "pending_review"
STATUS_REVIEWING = "reviewing"
STATUS_REVIEW_ERROR = "review_error"
STATUS_REVIEWED_APPROVE = "reviewed_approve"
STATUS_REVIEWED_NEEDS_HUMAN = "reviewed_needs_human"
STATUS_REVIEWED_REJECT = "reviewed_reject"
STATUS_APPROVED_ACTIVE = "approved_active"
STATUS_REJECTED_ADMIN = "rejected_admin"
STATUS_REVOKED = "revoked"

SUBMISSION_STATUSES: tuple[str, ...] = (
    STATUS_REJECTED_STATIC,
    STATUS_PENDING_REVIEW,
    STATUS_REVIEWING,
    STATUS_REVIEW_ERROR,
    STATUS_REVIEWED_APPROVE,
    STATUS_REVIEWED_NEEDS_HUMAN,
    STATUS_REVIEWED_REJECT,
    STATUS_APPROVED_ACTIVE,
    STATUS_REJECTED_ADMIN,
    STATUS_REVOKED,
)

_MANUAL_APPROVABLE_STATUSES: frozenset[str] = frozenset(
    {
        STATUS_PENDING_REVIEW,
        STATUS_REVIEWED_APPROVE,
        STATUS_REVIEWED_NEEDS_HUMAN,
        STATUS_REVIEW_ERROR,
    }
)

_REVIEWABLE_STATUSES: frozenset[str] = frozenset(
    {
        STATUS_PENDING_REVIEW,
        STATUS_REVIEW_ERROR,
        STATUS_REVIEWED_APPROVE,
        STATUS_REVIEWED_NEEDS_HUMAN,
        STATUS_REVIEWED_REJECT,
    }
)

_HIGH_SEVERITIES: frozenset[str] = frozenset({"medium", "high", "critical"})

_SECRET_REDACT_RE = re.compile(r"(AIza[0-9A-Za-z_-]{16,}|sk-[0-9A-Za-z_-]{12,}|Bearer\s+\S+)", re.IGNORECASE)


class SubmissionError(Exception):
    """A refused adapter submission operation with HTTP status and machine-readable code."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        detail: dict[str, Any] | None = None,
        **extra: Any,
    ) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        merged = dict(detail or {})
        merged.update(extra)
        self.detail = merged


def _settings(settings: Any = None) -> Any:
    if settings is None:
        from ..core.config import get_settings

        return get_settings()
    return settings


def submissions_root(settings: Any = None) -> Path:
    return Path(_settings(settings).data_dir) / "plugin_submissions"


def submissions_db_path(settings: Any = None) -> Path:
    return submissions_root(settings) / "submissions.db"


def submissions_archives_dir(settings: Any = None) -> Path:
    return submissions_root(settings) / "archives"


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def connect_submissions_db(settings: Any = None) -> sqlite3.Connection:
    """Open ``<data_dir>/plugin_submissions/submissions.db`` with WAL and ensure schema exists."""
    root = submissions_root(settings)
    _ensure_private_dir(root)
    db_path = root / "submissions.db"
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS adapter_submissions (
            submission_id TEXT PRIMARY KEY,
            plugin_id TEXT NOT NULL,
            revision INTEGER,
            digest TEXT,
            failed_url TEXT NOT NULL,
            failed_host TEXT NOT NULL,
            submitter_account_id INTEGER NOT NULL,
            submitter_model TEXT,
            summary TEXT NOT NULL,
            status TEXT NOT NULL,
            archive_relpath TEXT,
            static_findings_json TEXT NOT NULL DEFAULT '[]',
            review_status TEXT NOT NULL DEFAULT 'not_started',
            review_model TEXT,
            review_verdict TEXT,
            review_risk_level TEXT,
            review_report_json TEXT,
            reviewed_at REAL,
            conformance_report_json TEXT,
            decided_by_account_id INTEGER,
            decision_via TEXT,
            decision_reason TEXT,
            decided_at REAL,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_adapter_submissions_submitter_created
            ON adapter_submissions(submitter_account_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_adapter_submissions_plugin_created
            ON adapter_submissions(plugin_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_adapter_submissions_status_created
            ON adapter_submissions(status, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_adapter_submissions_auto_decided
            ON adapter_submissions(decision_via, status, decided_at DESC);
        """
    )
    return conn


def _read_policy_state(settings: Any) -> tuple[str, bool, bool]:
    from ..store import plugins as store

    records = store.read_records_file(rt.server_db_file(settings))
    if records is None:
        return store.DEFAULT_SUBMISSION_POLICY, False, False
    return (
        records.agent_adapter_submission_policy,
        bool(records.auto_review_submitted_adapters),
        bool(records.auto_activate_reviewed_adapters),
    )


def _audit_submission(
    settings: Any,
    *,
    actor_account_id: int | None,
    action: str,
    detail: dict[str, Any],
) -> None:
    """Write ``plugin_submission.*`` audit entry into ``auth.db`` when the data directory is available."""
    try:
        from ..store import auth_db
        from ..store import db as dbm

        data_dir = Path(settings.data_dir)
        if not data_dir.is_dir():
            return
        conn = auth_db.connect_auth_db(auth_db.auth_db_path(data_dir))
        try:
            auth_db.record_admin_audit(
                conn,
                actor_account_id=actor_account_id if actor_account_id is not None else dbm.ADMIN_ACCOUNT_ID,
                action=action,
                detail=detail,
            )
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - auditing must not break submission state
        log.warning("plugin submission audit failed for %s: %s", action, exc)


def _safe_error_text(exc: BaseException) -> str:
    raw = f"{type(exc).__name__}: {exc}".strip()
    redacted = _SECRET_REDACT_RE.sub("[REDACTED]", raw)
    return redacted[:300]


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "submission_id": str(row["submission_id"]),
        "plugin_id": str(row["plugin_id"]),
        "revision": row["revision"],
        "digest": row["digest"],
        "failed_url": str(row["failed_url"]),
        "failed_host": str(row["failed_host"]),
        "submitter_account_id": int(row["submitter_account_id"]),
        "submitter_model": row["submitter_model"],
        "summary": str(row["summary"]),
        "status": str(row["status"]),
        "static_findings": json.loads(row["static_findings_json"] or "[]"),
        "review_status": str(row["review_status"]),
        "review_model": row["review_model"],
        "review_verdict": row["review_verdict"],
        "review_risk_level": row["review_risk_level"],
        "review_report": json.loads(row["review_report_json"]) if row["review_report_json"] else None,
        "reviewed_at": row["reviewed_at"],
        "conformance_report": json.loads(row["conformance_report_json"]) if row["conformance_report_json"] else None,
        "decided_by_account_id": row["decided_by_account_id"],
        "decision_via": row["decision_via"],
        "decision_reason": row["decision_reason"],
        "decided_at": row["decided_at"],
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
    }


def build_adapter_authoring_guide(settings: Any = None) -> dict[str, Any]:
    """Return the deterministic authoring guide, AST rules, archive limits, and a minimal working example for agent-submitted web adapters."""
    from .. import plugin_sdk

    s = _settings(settings)
    policy, auto_review, auto_activate = _read_policy_state(s)
    commit = running_core_commit()
    if not commit or len(commit) != 40:
        commit = _FALLBACK_COMMIT

    example_manifest = f"""manifest = 1
id = "submitted.example_docs"
type = "ingest_adapter"
revision = 1
core_commit = "{commit}"
api = 1
entry = "adapter:register"
license = "MIT"
maturity = "experimental"
maintainers = []

[text.en]
name = "Example Docs (docs.example.com)"
description = "Extracts article body HTML from docs.example.com pages without navigation chrome."

[[provides]]
kind = "web_adapter"
name = "example_docs"
priority = 40
hosts = ["docs.example.com"]
source_types = ["web"]

[permissions]
network = ["docs.example.com"]
private_network = false
network_modules = []
executables = []
providers = []

[requires]
distributions = []
executables = []
"""

    example_adapter = """from __future__ import annotations

from typing import Any

from lxml import html as lh
from lxml.html import builder as E

from claire.plugin_sdk import BaseWebAdapter, PluginContext, WebAdapterResult, extract_html

HOSTS = ("docs.example.com",)

_ctx: PluginContext | None = None


def register(ctx: PluginContext) -> None:
    global _ctx
    _ctx = ctx
    ctx.web_adapter(ExampleDocsAdapter, name="example_docs", priority=40, hosts=HOSTS)


class ExampleDocsAdapter(BaseWebAdapter):
    @classmethod
    def name(cls) -> str:
        return "example_docs"

    @classmethod
    def try_fetch(cls, url: str, **kwargs: Any) -> WebAdapterResult | None:
        assert _ctx is not None
        response = _ctx.safe_get(url)
        if response.status_code != 200 or not response.text:
            return None
        tree = lh.fromstring(response.text)
        nodes = tree.xpath("//article[@id='doc-content']")
        if not nodes:
            return None
        title_nodes = tree.xpath("//meta[@property='og:title']/@content")
        head = [E.META(property="og:title", content=str(title_nodes[0]).strip())] if title_nodes else []
        synthetic = lh.tostring(E.HTML(E.HEAD(*head), E.BODY(nodes[0])), encoding="unicode")
        title, text, links, anchors, _err, images = extract_html(synthetic, str(response.url))
        if not text:
            return None
        return WebAdapterResult(title=title, text=text, links=links, anchors=anchors, images=images)
"""

    example_readme = """# submitted.example_docs

Extracts the `#doc-content` article container from `docs.example.com` pages and converts it with `claire.plugin_sdk.extract_html`.
"""

    example_test = """from claire.plugin_sdk import Response
from claire.plugin_sdk.testing import load_plugin


def test_example_docs_extracts_article(monkeypatch, request):
    plugin = load_plugin(request.path.parent.parent)
    body = "<p>" + ("Deterministic article content line. " * 12) + "</p>"
    page = f"<html><head><meta property='og:title' content='Guide Title'/></head><body><nav>Menu</nav><article id='doc-content'>{body}</article></body></html>"
    plugin.mock_network(monkeypatch, lambda _req: Response(200, text=page, headers={"content-type": "text/html; charset=utf-8"}))
    result = plugin.entry("example_docs").cls.try_fetch("https://docs.example.com/guide/intro")
    assert result is not None
    assert result.title == "Guide Title"
    assert "Deterministic article content line." in (result.text or "")
"""

    return {
        "schema_version": 1,
        "publisher_prefix": SUBMITTED_PUBLISHER,
        "core_commit": commit,
        "submission_policy": policy,
        "auto_review_enabled": auto_review,
        "auto_activate_enabled": auto_activate,
        "manifest_rules": {
            "manifest": 1,
            "id_pattern": f"^{SUBMITTED_PUBLISHER}\\.[a-z][a-z0-9_]*$",
            "type": TYPE_INGEST_ADAPTER,
            "api": 1,
            "core_commit": commit,
            "allowed_provide_kinds": ["web_adapter"],
            "wildcard_hosts_allowed": False,
            "failed_url_must_match_provides_hosts": True,
            "private_network": False,
            "network_modules": [],
            "executables": [],
            "providers": [],
            "requires_distributions": [],
            "requires_executables": [],
            "no_overlap_with_enabled_plugins": True,
        },
        "sdk_allowed_exports": sorted(plugin_sdk.__all__),
        "ast_allowed_imports": list(ALLOWED_IMPORT_PREFIXES),
        "ast_forbidden_builtins": sorted([*FORBIDDEN_BUILTINS, "type(name, bases, dict)"]),
        "ast_forbidden_dunders": sorted([*FORBIDDEN_DUNDERS, *FORBIDDEN_FRAME_ATTRS]),
        "archive_limits": {
            "format": "zip",
            "root_folder": "<plugin_id>/",
            "required_files": ["plugin.toml", "__init__.py"],
            "max_archive_bytes": MAX_ARCHIVE_BYTES,
            "max_decompressed_bytes": MAX_DECOMPRESSED_BYTES,
            "max_archive_files": MAX_ARCHIVE_FILES,
            "allowed_suffixes": sorted(ALLOWED_SUFFIXES),
            "max_py_lines": MAX_PY_LINES,
            "max_py_bytes": MAX_PY_BYTES,
        },
        "workflow_steps": [
            "1. Inspect the prose-free adapter_recovery.sanitized_dom_outline from the failed extract_stage(url=...) response instead of opening untrusted external pages directly.",
            "2. Choose a plugin_id under the reserved publisher namespace 'submitted.<slug>' and declare exact host patterns matching failed_url without '*' wildcards or overlap with enabled plugins.",
            "3. Author plugin.toml, __init__.py, adapter.py, README.md, and offline tests/test_*.py using only claire.plugin_sdk and allowlisted modules (every .py file, including tests/, is checked by Gate C).",
            "4. Package all files in a ZIP archive under a single root folder '<plugin_id>/' and submit base64-encoded archive bytes with failed_url and a factual summary.",
            "5. Poll submission status until status becomes 'approved_active' (either via server administrator approval or fail-closed automatic review and activation), then retry extract_stage(url=...).",
        ],
        "example_files": {
            "plugin.toml": example_manifest,
            "__init__.py": "",
            "adapter.py": example_adapter,
            "README.md": example_readme,
            "tests/test_submitted_example.py": example_test,
        },
    }


def trigger_auto_review_async(
    submission_id: str,
    *,
    settings: Any = None,
    reviewer_fn: Callable[..., dict[str, Any]] | None = None,
) -> threading.Thread:
    """Run ``review_submission(..., via='auto_review')`` in a background daemon thread."""
    s = _settings(settings)

    def _worker() -> None:
        try:
            review_submission(
                submission_id,
                actor_account_id=None,
                via="auto_review",
                settings=s,
                reviewer_fn=reviewer_fn,
            )
        except Exception as exc:  # noqa: BLE001 - background worker must never crash
            log.warning("background auto-review for %s failed: %s", submission_id, exc)

    thread = threading.Thread(target=_worker, name=f"claire-plugin-review-{submission_id}", daemon=True)
    thread.start()
    return thread


def submit_adapter_archive(
    *,
    failed_url: str,
    plugin_id: str,
    archive_base64: str,
    summary: str,
    submitter_account_id: int,
    submitter_is_admin: bool = False,
    submitter_model: str | None = None,
    settings: Any = None,
    sync_auto_review: bool = False,
    reviewer_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate and record a submitted adapter ZIP archive (Gates A, B, and C; zero code execution)."""
    s = _settings(settings)
    if not isinstance(submitter_account_id, int) or submitter_account_id <= 0:
        raise SubmissionError(401, "authentication_required", "A valid authenticated account is required to submit an adapter.")

    policy, auto_review, _auto_activate = _read_policy_state(s)
    if policy == "off":
        raise SubmissionError(403, "submissions_disabled", "Agent adapter submissions are turned off on this server.")
    if policy == "admin_only" and not submitter_is_admin:
        raise SubmissionError(403, "admin_only_submissions", "Only server administrators can submit adapter plugins on this server.")

    cleaned_url = (failed_url or "").strip()
    scheme = urlsplit(cleaned_url).scheme.lower() if cleaned_url else ""
    failed_host = url_host(cleaned_url) if scheme in ("http", "https") else None
    if scheme not in ("http", "https") or not failed_host:
        raise SubmissionError(400, "invalid_failed_url", "failed_url must be an http or https URL with a valid host.")

    cleaned_plugin_id = (plugin_id or "").strip()
    if not cleaned_plugin_id:
        raise SubmissionError(400, "invalid_plugin_id", "plugin_id must not be empty.")

    cleaned_summary = (summary or "").strip()
    if not cleaned_summary or len(cleaned_summary) > _MAX_SUMMARY_CHARS:
        raise SubmissionError(400, "invalid_summary", f"summary must be a non-empty text of at most {_MAX_SUMMARY_CHARS} characters.")

    if not isinstance(archive_base64, str) or not archive_base64.strip():
        raise SubmissionError(400, "invalid_archive_base64", "archive_base64 must be a non-empty base64 string.")
    if len(archive_base64) > _MAX_BASE64_INPUT_CHARS:
        raise SubmissionError(413, "archive_too_large", f"archive_base64 exceeds maximum transport length ({_MAX_BASE64_INPUT_CHARS} characters).")
    try:
        archive_bytes = base64.b64decode(archive_base64.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SubmissionError(400, "invalid_archive_base64", f"archive_base64 is not valid base64: {exc}") from exc

    now = time.time()
    conn = connect_submissions_db(s)
    try:
        recent_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM adapter_submissions WHERE submitter_account_id = ? AND created_at >= ?",
                (submitter_account_id, now - 3600.0),
            ).fetchone()[0]
        )
        if recent_count >= MAX_SUBMISSIONS_PER_HOUR:
            raise SubmissionError(
                429,
                "rate_limited",
                f"Maximum of {MAX_SUBMISSIONS_PER_HOUR} adapter submissions per hour exceeded.",
                limit=MAX_SUBMISSIONS_PER_HOUR,
            )

        findings: list[str] = []
        files: dict[str, bytes] | None = None
        digest: str | None = None
        manifest: Manifest | None = None

        try:
            files = unpack_and_validate_zip(archive_bytes, cleaned_plugin_id)
            digest = compute_archive_files_digest(files)
        except SubmittedArchiveError as exc:
            findings.append(f"gate_a: {exc}")

        if files is not None:
            try:
                manifest = parse_submitted_manifest_bytes(files["plugin.toml"])
            except ManifestError as exc:
                findings.append(f"gate_b: {exc}")
            if manifest is not None:
                snap = rt.runtime().current(settings=s)
                for msg in validate_submitted_manifest(
                    manifest,
                    plugin_id=cleaned_plugin_id,
                    failed_url=cleaned_url,
                    existing_statuses=snap.statuses,
                ):
                    findings.append(f"gate_b: {msg}")
            for msg in check_submitted_files(files, manifest=manifest):
                findings.append(f"gate_c: {msg}")

        submission_id = f"asub_{secrets.token_hex(8)}"
        archive_relpath: str | None = None
        if files is not None and len(archive_bytes) <= MAX_ARCHIVE_BYTES:
            archives_dir = submissions_archives_dir(s)
            _ensure_private_dir(archives_dir)
            archive_file = archives_dir / f"{submission_id}.zip"
            archive_file.write_bytes(archive_bytes)
            try:
                os.chmod(archive_file, 0o600)
            except OSError:
                pass
            archive_relpath = f"archives/{submission_id}.zip"

        status = STATUS_PENDING_REVIEW if not findings else STATUS_REJECTED_STATIC
        review_status = "pending" if not findings else "skipped"
        cleaned_model = (submitter_model or "").strip() or None

        with conn:
            conn.execute(
                """
                INSERT INTO adapter_submissions (
                    submission_id, plugin_id, revision, digest, failed_url, failed_host,
                    submitter_account_id, submitter_model, summary, status, archive_relpath,
                    static_findings_json, review_status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    submission_id,
                    cleaned_plugin_id,
                    manifest.revision if manifest is not None else None,
                    digest,
                    cleaned_url,
                    failed_host,
                    submitter_account_id,
                    cleaned_model,
                    cleaned_summary,
                    status,
                    archive_relpath,
                    json.dumps(findings, ensure_ascii=False),
                    review_status,
                    now,
                    now,
                ),
            )
    finally:
        conn.close()

    _audit_submission(
        s,
        actor_account_id=submitter_account_id,
        action="plugin_submission.create",
        detail={
            "submission_id": submission_id,
            "plugin_id": cleaned_plugin_id,
            "revision": manifest.revision if manifest is not None else None,
            "digest": digest,
            "failed_host": failed_host,
            "status": status,
            "findings_count": len(findings),
        },
    )

    if status == STATUS_PENDING_REVIEW and auto_review:
        if sync_auto_review:
            return review_submission(
                submission_id,
                actor_account_id=None,
                via="auto_review",
                settings=s,
                reviewer_fn=reviewer_fn,
            )
        trigger_auto_review_async(submission_id, settings=s, reviewer_fn=reviewer_fn)

    return get_submission(submission_id, settings=s)


def list_submissions(
    *,
    status: str | None = None,
    submitter_account_id: int | None = None,
    plugin_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
    settings: Any = None,
) -> list[dict[str, Any]]:
    """List recorded adapter submissions ordered from newest to oldest."""
    s = _settings(settings)
    db_file = submissions_db_path(s)
    if not db_file.is_file():
        return []
    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))

    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    if submitter_account_id is not None:
        clauses.append("submitter_account_id = ?")
        params.append(int(submitter_account_id))
    if plugin_id is not None:
        clauses.append("plugin_id = ?")
        params.append(plugin_id)

    where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"SELECT * FROM adapter_submissions{where_sql} ORDER BY created_at DESC, submission_id DESC LIMIT ? OFFSET ?"
    params.extend([safe_limit, safe_offset])

    conn = connect_submissions_db(s)
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_dict(row) for row in rows]
    finally:
        conn.close()


def get_submission(
    submission_id: str,
    *,
    include_files: bool = False,
    viewer_account_id: int | None = None,
    viewer_is_admin: bool = True,
    settings: Any = None,
) -> dict[str, Any]:
    """Return one submission record, optionally extracting verified text files for administrator inspection."""
    s = _settings(settings)
    conn = connect_submissions_db(s)
    try:
        row = conn.execute(
            "SELECT * FROM adapter_submissions WHERE submission_id = ?",
            (submission_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise SubmissionError(404, "not_found", f"submission {submission_id!r} is not found")
    if not viewer_is_admin and viewer_account_id is not None and int(row["submitter_account_id"]) != int(viewer_account_id):
        raise SubmissionError(404, "not_found", f"submission {submission_id!r} is not found")

    result = _row_to_dict(row)
    if include_files:
        extracted_files: dict[str, str] = {}
        relpath = row["archive_relpath"]
        if relpath:
            archive_file = submissions_root(s) / str(relpath)
            if archive_file.is_file():
                try:
                    raw_files = unpack_and_validate_zip(archive_file.read_bytes(), str(row["plugin_id"]))
                    extracted_files = {k: v.decode("utf-8", errors="replace") for k, v in sorted(raw_files.items())}
                except (OSError, SubmittedArchiveError) as exc:
                    log.warning("cannot read files for submission %s: %s", submission_id, exc)
        result["files"] = extracted_files
    return result


def _call_reviewer(
    fn: Callable[..., Any],
    *,
    submission_id: str,
    plugin_id: str,
    failed_url: str,
    manifest_toml: str,
    summary: str,
    files: dict[str, str],
    manifest: Manifest,
    settings: Any,
) -> Any:
    available_kwargs: dict[str, Any] = {
        "submission_id": submission_id,
        "plugin_id": plugin_id,
        "failed_url": failed_url,
        "failed_host": url_host(failed_url),
        "manifest_toml": manifest_toml,
        "summary": summary,
        "files": files,
        "manifest": manifest.to_dict(),
        "settings": settings,
    }
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    pos_args: list[Any] = []
    used_names: set[str] = set()
    if params and params[0].kind == inspect.Parameter.POSITIONAL_ONLY and params[0].name in available_kwargs:
        pos_args.append(available_kwargs[params[0].name])
        used_names.add(params[0].name)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        kw = {
            k: v
            for k, v in (
                ("plugin_id", plugin_id),
                ("failed_url", failed_url),
                ("manifest_toml", manifest_toml),
                ("summary", summary),
                ("files", files),
                ("settings", settings),
            )
            if k not in used_names
        }
        return fn(*pos_args, **kw)
    accepted = {
        p.name: available_kwargs[p.name]
        for p in params
        if p.name not in used_names
        and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        and p.name in available_kwargs
    }
    return fn(*pos_args, **accepted)


def _normalize_review_report(raw: Any) -> dict[str, Any]:
    inferred_model: str | None = None
    if isinstance(raw, tuple) and len(raw) == 2:
        raw, model_part = raw
        if model_part is not None:
            inferred_model = str(model_part).strip() or None
    if hasattr(raw, "model_dump") and callable(raw.model_dump):
        raw = raw.model_dump()
    if not isinstance(raw, dict):
        raise ValueError("LLM review report must be a JSON object")
    verdict = raw.get("verdict")
    if verdict not in ("approve", "reject", "needs_human"):
        raise ValueError(f"invalid review verdict {verdict!r}")
    risk_level = raw.get("risk_level")
    if risk_level not in ("low", "medium", "high", "critical"):
        raise ValueError(f"invalid review risk_level {risk_level!r}")
    purpose_matches_hosts = raw.get("purpose_matches_hosts") is True
    prompt_injection_detected = raw.get("prompt_injection_detected") is not False
    raw_findings = raw.get("findings")
    if raw_findings is None:
        raw_findings = []
    if not isinstance(raw_findings, list):
        raise ValueError("review findings must be a list")
    findings: list[dict[str, Any]] = []
    for item in raw_findings:
        if hasattr(item, "model_dump") and callable(item.model_dump):
            item = item.model_dump()
        if isinstance(item, dict):
            raw_line = item.get("line")
            line_val = int(raw_line) if isinstance(raw_line, int) and not isinstance(raw_line, bool) else None
            explanation = str(
                item["explanation"]
                if item.get("explanation") is not None
                else (item.get("message") or "")
            )
            findings.append(
                {
                    "file": str(item.get("file") or ""),
                    "line": line_val,
                    "category": str(item.get("category") or "general"),
                    "severity": str(item.get("severity") or "medium").lower(),
                    "explanation": explanation,
                }
            )
        else:
            findings.append(
                {
                    "file": "",
                    "line": None,
                    "category": "general",
                    "severity": "medium",
                    "explanation": str(item),
                }
            )
    explicit_model = str(raw.get("model") or "").strip() or None
    return {
        "verdict": verdict,
        "risk_level": risk_level,
        "purpose_matches_hosts": purpose_matches_hosts,
        "prompt_injection_detected": prompt_injection_detected,
        "findings": findings,
        "summary": str(raw.get("summary") or ""),
        "model": explicit_model or inferred_model,
    }


def review_submission(
    submission_id: str,
    *,
    actor_account_id: int | None,
    via: str,
    settings: Any = None,
    reviewer_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run Gate D (administrator provider security review) and Gate E (isolated subprocess conformance check)."""
    s = _settings(settings)
    conn = connect_submissions_db(s)
    try:
        row = conn.execute(
            "SELECT * FROM adapter_submissions WHERE submission_id = ?",
            (submission_id,),
        ).fetchone()
        if row is None:
            raise SubmissionError(404, "not_found", f"submission {submission_id!r} is not found")
        if str(row["status"]) not in _REVIEWABLE_STATUSES:
            raise SubmissionError(409, "invalid_submission_state", f"submission in status {row['status']!r} cannot be reviewed")
        static_findings = json.loads(row["static_findings_json"] or "[]")
        if static_findings:
            raise SubmissionError(409, "invalid_submission_state", "submission with static findings cannot be reviewed")
        if not row["archive_relpath"]:
            raise SubmissionError(409, "archive_missing", "stored archive is missing for this submission")
        archive_path = submissions_root(s) / str(row["archive_relpath"])
        if not archive_path.is_file():
            raise SubmissionError(409, "archive_missing", "stored archive file is missing on disk")
        archive_bytes = archive_path.read_bytes()
        files_bytes = unpack_and_validate_zip(archive_bytes, str(row["plugin_id"]))
        if compute_archive_files_digest(files_bytes) != row["digest"]:
            raise SubmissionError(409, "digest_mismatch", "stored archive digest does not match recorded submission digest")
        manifest = parse_submitted_manifest_bytes(files_bytes["plugin.toml"])

        with conn:
            conn.execute(
                "UPDATE adapter_submissions SET status = ?, review_status = ?, updated_at = ? WHERE submission_id = ?",
                (STATUS_REVIEWING, "running", time.time(), submission_id),
            )
    finally:
        conn.close()

    text_files = {rel: raw.decode("utf-8", errors="replace") for rel, raw in sorted(files_bytes.items())}

    try:
        if reviewer_fn is None:
            from ..extract.provider import review_plugin_submission_with_admin_provider

            raw_report = review_plugin_submission_with_admin_provider(
                s,
                plugin_id=str(row["plugin_id"]),
                failed_url=str(row["failed_url"]),
                manifest_toml=text_files.get("plugin.toml", ""),
                files=text_files,
            )
        else:
            raw_report = _call_reviewer(
                reviewer_fn,
                submission_id=submission_id,
                plugin_id=str(row["plugin_id"]),
                failed_url=str(row["failed_url"]),
                manifest_toml=text_files.get("plugin.toml", ""),
                summary=str(row["summary"]),
                files=text_files,
                manifest=manifest,
                settings=s,
            )
        report = _normalize_review_report(raw_report)
    except (ProviderUnavailableError, Exception) as exc:  # noqa: BLE001 - fail-closed on any LLM error
        now = time.time()
        safe_msg = _safe_error_text(exc)
        err_payload = {"error": safe_msg, "error_type": type(exc).__name__}
        conn = connect_submissions_db(s)
        try:
            with conn:
                conn.execute(
                    """
                    UPDATE adapter_submissions
                    SET status = ?, review_status = ?, review_verdict = NULL, review_risk_level = NULL,
                        review_report_json = ?, reviewed_at = ?, updated_at = ?
                    WHERE submission_id = ?
                    """,
                    (STATUS_REVIEW_ERROR, "error", json.dumps(err_payload, ensure_ascii=False), now, now, submission_id),
                )
        finally:
            conn.close()
        _audit_submission(
            s,
            actor_account_id=actor_account_id,
            action="plugin_submission.review",
            detail={
                "submission_id": submission_id,
                "plugin_id": str(row["plugin_id"]),
                "review_status": "error",
                "error_type": type(exc).__name__,
                "via": via,
            },
        )
        return get_submission(submission_id, settings=s)

    conformance_report: dict[str, Any] | None = None
    if report["verdict"] == "approve" and report["prompt_injection_detected"] is False:
        conformance_report = run_isolated_conformance_subprocess(files_bytes, plugin_id=str(row["plugin_id"]))

    if report["verdict"] == "reject":
        new_status = STATUS_REVIEWED_REJECT
    elif report["verdict"] == "needs_human" or report["prompt_injection_detected"] is True:
        new_status = STATUS_REVIEWED_NEEDS_HUMAN
    elif conformance_report is None or not conformance_report.get("passed"):
        new_status = STATUS_REVIEWED_NEEDS_HUMAN
    else:
        new_status = STATUS_REVIEWED_APPROVE

    now = time.time()
    report_to_store = {k: v for k, v in report.items() if k != "model"}
    conn = connect_submissions_db(s)
    try:
        with conn:
            conn.execute(
                """
                UPDATE adapter_submissions
                SET status = ?, review_status = ?, review_model = ?, review_verdict = ?,
                    review_risk_level = ?, review_report_json = ?, reviewed_at = ?,
                    conformance_report_json = ?, updated_at = ?
                WHERE submission_id = ?
                """,
                (
                    new_status,
                    "completed",
                    report["model"],
                    report["verdict"],
                    report["risk_level"],
                    json.dumps(report_to_store, ensure_ascii=False),
                    now,
                    json.dumps(conformance_report, ensure_ascii=False) if conformance_report is not None else None,
                    now,
                    submission_id,
                ),
            )
    finally:
        conn.close()

    _audit_submission(
        s,
        actor_account_id=actor_account_id,
        action="plugin_submission.review",
        detail={
            "submission_id": submission_id,
            "plugin_id": str(row["plugin_id"]),
            "review_status": "completed",
            "verdict": report["verdict"],
            "risk_level": report["risk_level"],
            "conformance_passed": conformance_report.get("passed") if conformance_report is not None else None,
            "status": new_status,
            "via": via,
        },
    )

    _policy, _auto_review, auto_activate = _read_policy_state(s)
    if via == "auto_review" and auto_activate:
        if _qualifies_for_fail_closed_auto_activation(
            s,
            plugin_id=str(row["plugin_id"]),
            failed_url=str(row["failed_url"]),
            manifest=manifest,
            static_findings=static_findings,
            report=report,
            conformance_report=conformance_report,
            now=now,
        ):
            try:
                return approve_submission(
                    submission_id,
                    expected_digest=str(row["digest"]),
                    actor_account_id=actor_account_id,
                    via="auto_review",
                    settings=s,
                )
            except SubmissionError as exc:
                log.warning("fail-closed auto-activation skipped for %s: %s", submission_id, exc)

    return get_submission(submission_id, settings=s)


def _qualifies_for_fail_closed_auto_activation(
    settings: Any,
    *,
    plugin_id: str,
    failed_url: str,
    manifest: Manifest,
    static_findings: list[Any],
    report: dict[str, Any],
    conformance_report: dict[str, Any] | None,
    now: float,
) -> bool:
    if len(static_findings) != 0:
        return False
    if report.get("verdict") != "approve":
        return False
    if report.get("risk_level") != "low":
        return False
    if report.get("purpose_matches_hosts") is not True:
        return False
    if report.get("prompt_injection_detected") is not False:
        return False
    for finding in report.get("findings") or []:
        severity = str((finding or {}).get("severity") or "medium").lower()
        if severity in _HIGH_SEVERITIES:
            return False
    if conformance_report is None or conformance_report.get("passed") is not True:
        return False

    rt.runtime().invalidate()
    fresh_snap = rt.runtime().current(settings=settings)
    fresh_manifest_findings = validate_submitted_manifest(
        manifest,
        plugin_id=plugin_id,
        failed_url=failed_url,
        existing_statuses=fresh_snap.statuses,
    )
    if fresh_manifest_findings:
        return False

    conn = connect_submissions_db(settings)
    try:
        recent_auto_activations = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM adapter_submissions
                WHERE decision_via = 'auto_review' AND status = ? AND decided_at >= ?
                """,
                (STATUS_APPROVED_ACTIVE, now - 3600.0),
            ).fetchone()[0]
        )
    finally:
        conn.close()

    return recent_auto_activations < MAX_AUTO_ACTIVATIONS_PER_HOUR


def _ensure_plugin_store_ready(settings: Any) -> None:
    from ..store import db as dbm
    from ..store import plugins as store

    db_file = rt.server_db_file(settings)
    if store.read_records_file(db_file) is not None:
        return
    start_store(settings)
    if store.read_records_file(db_file) is not None:
        return
    conn = dbm.connect_existing(db_file)
    try:
        store.initialize(conn, [])
    finally:
        conn.close()


def approve_submission(
    submission_id: str,
    *,
    expected_digest: str,
    actor_account_id: int | None,
    via: str,
    settings: Any = None,
) -> dict[str, Any]:
    """Re-verify Gates A through C, atomically unpack the plugin into ``submitted_plugins``, and activate it in ``PluginRuntime``."""
    from ..store import db as dbm
    from ..store import plugins as store

    s = _settings(settings)
    conn = connect_submissions_db(s)
    try:
        row = conn.execute(
            "SELECT * FROM adapter_submissions WHERE submission_id = ?",
            (submission_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise SubmissionError(404, "not_found", f"submission {submission_id!r} is not found")

    stored_digest = row["digest"]
    if not expected_digest or not stored_digest or expected_digest != stored_digest:
        raise SubmissionError(
            409,
            "digest_mismatch",
            "expected_digest does not match the stored submission digest.",
            expected_digest=expected_digest,
            actual_digest=stored_digest,
        )

    current_status = str(row["status"])
    if via == "auto_review":
        if current_status != STATUS_REVIEWED_APPROVE:
            raise SubmissionError(409, "invalid_submission_state", f"auto_review cannot approve status {current_status!r}")
    elif current_status not in _MANUAL_APPROVABLE_STATUSES:
        raise SubmissionError(409, "invalid_submission_state", f"submission in status {current_status!r} cannot be approved")

    if not row["archive_relpath"]:
        raise SubmissionError(409, "archive_missing", "stored archive is missing for this submission")
    archive_path = submissions_root(s) / str(row["archive_relpath"])
    if not archive_path.is_file():
        raise SubmissionError(409, "archive_missing", "stored archive file is missing on disk")

    plugin_id = str(row["plugin_id"])
    try:
        files_bytes = unpack_and_validate_zip(archive_path.read_bytes(), plugin_id)
    except (OSError, SubmittedArchiveError) as exc:
        raise SubmissionError(409, "validation_failed", f"stored archive failed Gate A check: {exc}") from exc

    actual_digest = compute_archive_files_digest(files_bytes)
    if actual_digest != expected_digest:
        raise SubmissionError(
            409,
            "digest_mismatch",
            "stored archive digest does not match expected_digest.",
            expected_digest=expected_digest,
            actual_digest=actual_digest,
        )

    try:
        manifest = parse_submitted_manifest_bytes(files_bytes["plugin.toml"])
    except ManifestError as exc:
        raise SubmissionError(409, "validation_failed", f"stored archive failed manifest check: {exc}") from exc

    _ensure_plugin_store_ready(s)
    rt.runtime().invalidate()
    snap = rt.runtime().current(settings=s)
    recheck_findings = [
        *validate_submitted_manifest(manifest, plugin_id=plugin_id, failed_url=str(row["failed_url"]), existing_statuses=snap.statuses),
        *check_submitted_files(files_bytes, manifest=manifest),
    ]
    if recheck_findings:
        raise SubmissionError(
            409,
            "validation_failed",
            "submission failed pre-activation security or overlap checks: " + "; ".join(recheck_findings[:5]),
            findings=recheck_findings,
        )

    submitted_root = rt.submitted_plugin_folder(s)
    type_dir = submitted_root / TYPE_INGEST_ADAPTER
    submitted_root.mkdir(parents=True, exist_ok=True)
    os.chmod(submitted_root, 0o755)
    type_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(type_dir, 0o755)

    staging_dir = type_dir / f".staging_{plugin_id}_{secrets.token_hex(6)}"
    target_dir = type_dir / plugin_id
    backup_dir = type_dir / f".backup_{plugin_id}_{secrets.token_hex(6)}"

    try:
        _write_verified_files(staging_dir, files_bytes)
        try:
            staged_digest = folder_digest(staging_dir, check_owner=False)
        except PluginFileError as exc:
            raise SubmissionError(409, "validation_failed", f"staged files failed file safety check: {exc}") from exc
        if staged_digest != expected_digest:
            raise SubmissionError(
                409,
                "digest_mismatch",
                "unpacked folder digest does not match expected_digest.",
                expected_digest=expected_digest,
                actual_digest=staged_digest,
            )

        had_existing = target_dir.exists()
        if had_existing:
            os.replace(target_dir, backup_dir)
        try:
            os.replace(staging_dir, target_dir)
        except BaseException:
            if had_existing and backup_dir.exists() and not target_dir.exists():
                os.replace(backup_dir, target_dir)
            raise
        finally:
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    plugin_files._CACHE.pop(str(target_dir.resolve()), None)
    final_digest = folder_digest(target_dir, check_owner=False)
    if final_digest != expected_digest:
        raise SubmissionError(409, "digest_mismatch", "activated folder digest does not match expected_digest.")

    db_conn = dbm.connect_existing(rt.server_db_file(s))
    try:
        store.switch(
            db_conn,
            plugin_id,
            enabled=True,
            digest=expected_digest,
            revision=manifest.revision,
            replace=(),
            changed_by=actor_account_id,
        )
    finally:
        db_conn.close()

    now = time.time()
    conn = connect_submissions_db(s)
    try:
        with conn:
            conn.execute(
                """
                UPDATE adapter_submissions
                SET status = ?, updated_at = ?
                WHERE plugin_id = ? AND status = ? AND submission_id != ?
                """,
                (STATUS_REVOKED, now, plugin_id, STATUS_APPROVED_ACTIVE, submission_id),
            )
            conn.execute(
                """
                UPDATE adapter_submissions
                SET status = ?, decided_by_account_id = ?, decision_via = ?,
                    decision_reason = NULL, decided_at = ?, updated_at = ?
                WHERE submission_id = ?
                """,
                (STATUS_APPROVED_ACTIVE, actor_account_id, via, now, now, submission_id),
            )
    finally:
        conn.close()

    rt.runtime().invalidate()
    _audit_submission(
        s,
        actor_account_id=actor_account_id,
        action="plugin_submission.approve",
        detail={
            "submission_id": submission_id,
            "plugin_id": plugin_id,
            "revision": manifest.revision,
            "digest": expected_digest,
            "via": via,
        },
    )
    return get_submission(submission_id, settings=s)


def reject_submission(
    submission_id: str,
    *,
    reason: str,
    actor_account_id: int | None,
    via: str,
    settings: Any = None,
) -> dict[str, Any]:
    """Mark a submission as rejected by an administrator and record the decision reason."""
    s = _settings(settings)
    cleaned_reason = (reason or "").strip()
    now = time.time()

    conn = connect_submissions_db(s)
    try:
        row = conn.execute(
            "SELECT * FROM adapter_submissions WHERE submission_id = ?",
            (submission_id,),
        ).fetchone()
        if row is None:
            raise SubmissionError(404, "not_found", f"submission {submission_id!r} is not found")
        current_status = str(row["status"])
        if current_status in (STATUS_APPROVED_ACTIVE, STATUS_REVOKED):
            raise SubmissionError(409, "invalid_submission_state", f"submission in status {current_status!r} cannot be rejected")
        with conn:
            conn.execute(
                """
                UPDATE adapter_submissions
                SET status = ?, decided_by_account_id = ?, decision_via = ?,
                    decision_reason = ?, decided_at = ?, updated_at = ?
                WHERE submission_id = ?
                """,
                (STATUS_REJECTED_ADMIN, actor_account_id, via, cleaned_reason, now, now, submission_id),
            )
    finally:
        conn.close()

    _audit_submission(
        s,
        actor_account_id=actor_account_id,
        action="plugin_submission.reject",
        detail={
            "submission_id": submission_id,
            "plugin_id": str(row["plugin_id"]),
            "digest": row["digest"],
            "reason": cleaned_reason,
            "via": via,
        },
    )
    return get_submission(submission_id, settings=s)


__all__ = [
    "MAX_AUTO_ACTIVATIONS_PER_HOUR",
    "MAX_SUBMISSIONS_PER_HOUR",
    "STATUS_APPROVED_ACTIVE",
    "STATUS_PENDING_REVIEW",
    "STATUS_REJECTED_ADMIN",
    "STATUS_REJECTED_STATIC",
    "STATUS_REVIEWED_APPROVE",
    "STATUS_REVIEWED_NEEDS_HUMAN",
    "STATUS_REVIEWED_REJECT",
    "STATUS_REVIEWING",
    "STATUS_REVIEW_ERROR",
    "STATUS_REVOKED",
    "SUBMISSION_STATUSES",
    "SubmissionError",
    "approve_submission",
    "build_adapter_authoring_guide",
    "connect_submissions_db",
    "get_submission",
    "list_submissions",
    "reject_submission",
    "review_submission",
    "submissions_archives_dir",
    "submissions_db_path",
    "submissions_root",
    "submit_adapter_archive",
    "trigger_auto_review_async",
]
