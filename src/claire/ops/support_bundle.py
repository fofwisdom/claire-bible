"""Support Bundle 생성 및 관리 모듈.

근본 원인 분석(RCA) 및 트러블슈팅을 위해 지정한 날짜(기본 1일)만큼의 텔레메트리, 프로바이더 로그, 인제스트 파이프라인 진단 및 공유 링크 추적 정보를 zstd로 압축한 번들을 생성하고, 6시간 후 자동 파기한다.
"""

from __future__ import annotations

import hashlib
import io
import importlib.metadata
import json
import logging
import os
import platform
import re
import secrets
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
from compression import zstd
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


from ..core.config import ROOT, Settings, get_settings
from ..core.log_paths import DATED_LOG_RE, LOG_SUBDIRS, dated_log_files
from ..core.timefmt import parse_instant, utc_text
from ..store import db as dbm
from ..store import permalinks
from ..store.telemetry import (
    DEFAULT_TELEMETRY_RETENTION_DAYS,
    clean_expired_support_bundles,
    connect_telemetry,
    delete_support_bundle,
    get_telemetry_db_path,
    list_active_support_bundles,
    lookup_support_bundle_by_token as _lookup_support_bundle_by_token,
    mcp_summary_stats,
    query_mcp_telemetry,
    query_telemetry,
    register_support_bundle,
    telemetry_summary_stats,
)
from .support_bundle_target import document_trail, note_trail, resolve_note_link

logger = logging.getLogger(__name__)

SUPPORT_BUNDLE_TTL_SECONDS = 6 * 3600  # 6시간
DEFAULT_SUPPORT_BUNDLE_DAYS = 1
SUPPORT_BUNDLE_PERIOD_PRESETS: tuple[int, ...] = (1, 3, 7, 14, 30)

_DOCUMENT_SAFE_KEYS = frozenset({
    "author",
    "authors",
    "authority",
    "key_claims",
    "claims",
    "tokens",
    "token_count",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "title",
    "raw_text",
    "summary",
    "detail",
    "text",
    "content",
    "abstract",
    "keywords",
    "key_points",
    "key_takeaways",
    "entities",
    "relations",
    "target_doc_id",
    "doc_id",
    "source_url",
    "url",
    "canonical_url",
    "name",
    "label",
    "description",
    "token_inventory",
    "token_sha256_prefix",
    "active_tokens",
    "active_tokens_count",
    "expired_tokens_count",
    "pending_auth_requests_count",
    "auth_requests",
    "nonce_sha256_prefix",
    "total_registered_clients",
    "tools_registered",
    "authorization_servers",
    "authorization_server_metadata",
})

_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:^|[_\-])(pass(?:word)?|secret|token|api_?key|cookie|bearer|credential|cert|private_?key|auth|authorization|key)(?:$|[_\-])"
)
_BEARER_TOKEN_RE = re.compile(r"Bearer\s+[A-Za-z0-9_\-\.]+", re.IGNORECASE)
# A Telegram bot token "<bot id>:<secret>", also with the colon in URL encoding (%3A) as in a file download URL of the Bot API.
_TELEGRAM_TOKEN_RE = re.compile(r"(?<!\d)\d{6,}(?::|%3[Aa])[A-Za-z0-9_-]{30,}")
_URL_SECRET_RE = re.compile(
    r"([?&](?:t|s|token|access_token|refresh_token|api_key|key|auth|code|state|"
    r"signature|sig|session|password|share)=)[^&#\s]+",
    re.IGNORECASE,
)
# A capability in a request path (security.SECRET_PATH_TEMPLATES): the token of a support bundle or a graph bundle, an invitation code, a Silvercord token, an entity address token. The access log writes the route template for these paths since the security review AUTH-3; a log line from before that change still has the value, so the log tail of a bundle hides it. tests/test_access_log_path_redaction.py checks that each such route of ROUTE_POLICY is hidden.
_PATH_TOKEN_RE = re.compile(r"(/(?:support/bundle|support/graph-bundle|invite|silvercord|entity)/)(?!\{)[^/?#\s\"'<>]+")
BUNDLE_FORMAT_VERSION = 3
_BUNDLE_REGISTRY_DIRNAME = ".registry"
_BUNDLE_REGISTRY_FORMAT_VERSION = 1
_BUNDLE_TOKEN_PREFIX = "sb3_"
_MAX_STORAGE_SCAN_ENTRIES = 2_000
_MAX_STORAGE_DATABASES = 100
_STORAGE_SCAN_SKIP_DIRS = frozenset(
    {"auth", "backups", "cache", "fedify", "logs", "offsite-backups", "raw", "run", "support_bundles"}
)


@dataclass(frozen=True)
class SupportBundleInfo:
    bundle_id: str
    token: str
    filename: str
    filepath: Path
    days_covered: int
    size_bytes: int
    created_at: float
    expires_at: float
    download_url: str
    target_doc_id: str | None = None
    target_matched_by: str | None = None
    target_kb_id: int | None = None
    target_resolution_status: str | None = None
    # ``document`` or ``note``: the kind of the tracked item. ``target_link`` is its address (the Silvercord link when it has one).
    target_kind: str | None = None
    target_link: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "bundle_id": self.bundle_id,
            "token": self.token,
            "filename": self.filename,
            "filepath": str(self.filepath),
            "days_covered": self.days_covered,
            "size_bytes": self.size_bytes,
            "created_at": utc_text(self.created_at),
            "expires_at": utc_text(self.expires_at),
            "download_url": self.download_url,
            "target_doc_id": self.target_doc_id,
            "target_matched_by": self.target_matched_by,
            "target_kb_id": self.target_kb_id,
            "target_resolution_status": self.target_resolution_status,
            "target_kind": self.target_kind,
            "target_link": self.target_link,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "SupportBundleInfo":
        """API 응답을 Telegram 전달용 정보 객체로 복원한다."""

        return cls(
            bundle_id=str(value["bundle_id"]),
            token=str(value["token"]),
            filename=str(value["filename"]),
            filepath=Path(str(value["filepath"])),
            days_covered=int(value["days_covered"]),
            size_bytes=int(value["size_bytes"]),
            created_at=parse_instant(value["created_at"]),
            expires_at=parse_instant(value["expires_at"]),
            download_url=str(value["download_url"]),
            target_doc_id=value.get("target_doc_id"),
            target_matched_by=value.get("target_matched_by"),
            target_kb_id=value.get("target_kb_id"),
            target_resolution_status=value.get("target_resolution_status"),
            target_kind=value.get("target_kind"),
            target_link=value.get("target_link"),
        )


def _support_bundles_path(data_dir: Path | str | None) -> Path:
    root = Path(data_dir) if data_dir else Path("data")
    return root / "support_bundles"


def get_support_bundles_dir(data_dir: Path | str | None) -> Path:
    """번들 저장소 디렉터리 경로 반환."""
    bundles_dir = _support_bundles_path(data_dir)
    bundles_dir.mkdir(parents=True, exist_ok=True)
    return bundles_dir


def _bundle_registry_path(data_dir: Path | str | None) -> Path:
    return _support_bundles_path(data_dir) / _BUNDLE_REGISTRY_DIRNAME


def _bundle_token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _bundle_sidecar_path(data_dir: Path | str | None, token: str) -> Path:
    return _bundle_registry_path(data_dir) / f"{_bundle_token_digest(token)}.json"


def _validated_archive_path(
    data_dir: Path | str | None,
    record: dict[str, Any],
) -> Path | None:
    """레지스트리의 파일 경로가 번들 디렉터리 바로 아래인지 검증한다."""
    filename = str(record.get("filename") or "")
    filepath = str(record.get("filepath") or "")
    if not filename or not filepath or Path(filename).name != filename:
        return None
    bundles_dir = _support_bundles_path(data_dir).resolve(strict=False)
    candidate = Path(filepath).resolve(strict=False)
    if candidate.parent != bundles_dir or candidate.name != filename:
        return None
    return candidate


def _write_bundle_sidecar(
    data_dir: Path | str | None,
    *,
    token: str,
    record: dict[str, Any],
) -> Path:
    """원문 토큰 없이 다운로드 매핑을 별도 원자 파일로 내구성 있게 기록한다."""
    registry_dir = _bundle_registry_path(data_dir)
    registry_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    registry_dir.chmod(0o700)
    sidecar_path = _bundle_sidecar_path(data_dir, token)
    payload = {
        "registry_format_version": _BUNDLE_REGISTRY_FORMAT_VERSION,
        "token_sha256": _bundle_token_digest(token),
        **{key: value for key, value in record.items() if key != "token"},
    }
    descriptor, tmp_name = tempfile.mkstemp(prefix=".bundle-", dir=registry_dir)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, sidecar_path)
        sidecar_path.chmod(0o600)
        directory_fd = os.open(registry_dir, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return sidecar_path


def _read_bundle_sidecar(
    data_dir: Path | str | None,
    token: str,
) -> dict[str, Any] | None:
    sidecar_path = _bundle_sidecar_path(data_dir, token)
    if not sidecar_path.is_file():
        return None
    try:
        raw = json.loads(sidecar_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        if raw.get("registry_format_version") != _BUNDLE_REGISTRY_FORMAT_VERSION:
            return None
        if not secrets.compare_digest(
            str(raw.get("token_sha256") or ""), _bundle_token_digest(token)
        ):
            return None
        record = {
            key: raw.get(key)
            for key in (
                "bundle_id",
                "filename",
                "filepath",
                "days_covered",
                "target_doc_id",
                "size_bytes",
                "created_at",
                "expires_at",
                "account_id",
            )
        }
        if (
            not isinstance(record["bundle_id"], str)
            or not isinstance(record["created_at"], (int, float))
            or not isinstance(record["expires_at"], (int, float))
            or _validated_archive_path(data_dir, record) is None
        ):
            return None
        return record
    except (OSError, ValueError, TypeError):
        return None


def lookup_support_bundle_by_token(
    data_dir: Path | str | None,
    token: str,
) -> dict[str, Any] | None:
    """텔레메트리 DB를 우선 조회하고 SHA-256 sidecar로 안전하게 폴백한다."""
    try:
        record = _lookup_support_bundle_by_token(data_dir, token)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Support Bundle DB registry lookup failed: %s", type(exc).__name__)
        record = None
    return record or _read_bundle_sidecar(data_dir, token)


def _delete_bundle_sidecar(data_dir: Path | str | None, token: str) -> None:
    try:
        _bundle_sidecar_path(data_dir, token).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Failed to delete Support Bundle sidecar: %s", type(exc).__name__)


def max_support_bundle_days(settings: Any | None = None) -> int:
    """Return the configured maximum collection period in whole days (minimum 1)."""
    raw = (
        getattr(settings, "telemetry_retention_days", DEFAULT_TELEMETRY_RETENTION_DAYS)
        if settings is not None
        else DEFAULT_TELEMETRY_RETENTION_DAYS
    )
    return max(1, int(raw))


def support_bundle_period_options(max_retention_days: int | None = None) -> tuple[int, ...]:
    """Return ascending preset period choices in days bounded by ``max_retention_days``."""
    limit = max(
        1,
        int(max_retention_days if max_retention_days is not None else DEFAULT_TELEMETRY_RETENTION_DAYS),
    )
    options = [days for days in SUPPORT_BUNDLE_PERIOD_PRESETS if days <= limit]
    if not options:
        options.append(1)
    if options[-1] != limit:
        options.append(limit)
    return tuple(options)


def validate_bundle_days(days: int, max_retention_days: int | None = None) -> int:
    """번들 기간 검증: 1일 이상이며 텔레메트리 보관 기한을 초과할 수 없음."""
    limit = (
        max_retention_days
        if max_retention_days is not None
        else DEFAULT_TELEMETRY_RETENTION_DAYS
    )
    if days < 1:
        raise ValueError(f"days must be at least 1 (got {days})")
    if days > limit:
        raise ValueError(
            f"days ({days}) cannot exceed telemetry retention limit of {limit} days"
        )
    return days


def sanitize_sensitive_data(obj: Any) -> Any:
    """비밀번호, 토큰, API 키 등 민감 정보를 ***REDACTED*** 처리. 공개 원문, 서지 정보, 분석 텍스트 필드(author, key_claims 등)는 보존한다.
    """
    if isinstance(obj, dict):
        sanitized = {}
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in _DOCUMENT_SAFE_KEYS:
                sanitized[k] = sanitize_sensitive_data(v)
            elif k == "row_counts" and isinstance(v, dict):
                # The keys are table names and the values are row counts. A table name such as server_key_pairs or provider_key_decryptions has a secret word, but its count is not a secret: a whole number stays. Each other value gets the normal rule.
                counts = {name: count for name, count in v.items() if isinstance(count, int) and not isinstance(count, bool)}
                sanitized[k] = {**sanitize_sensitive_data({name: value for name, value in v.items() if name not in counts}), **counts}
            elif isinstance(k, str) and _SENSITIVE_KEY_RE.search(k) and not isinstance(v, bool):
                sanitized[k] = "***REDACTED***"
            else:
                sanitized[k] = sanitize_sensitive_data(v)
        return sanitized
    if isinstance(obj, list):
        return [sanitize_sensitive_data(item) for item in obj]
    if isinstance(obj, tuple):
        return tuple(sanitize_sensitive_data(item) for item in obj)
    if isinstance(obj, str):
        text = _BEARER_TOKEN_RE.sub("Bearer ***REDACTED***", obj)
        text = _TELEGRAM_TOKEN_RE.sub("***REDACTED***", text)
        text = redact_path_tokens(text)
        return _URL_SECRET_RE.sub(r"\1***REDACTED***", text)
    return obj


def redact_path_tokens(text: str) -> str:
    """``text`` with ``***REDACTED***`` in place of each capability token in a request path (``_PATH_TOKEN_RE``)."""
    return _PATH_TOKEN_RE.sub(r"\1***REDACTED***", text)


def _iso_utc(timestamp: float | int | None) -> str | None:
    if timestamp is None:
        return None
    try:
        return utc_text(float(timestamp))
    except (OverflowError, OSError, TypeError, ValueError):
        return None



# --- Log files (docs/design/TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8) ---

LOG_TAIL_LINES = 5000
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# The fixed time of the nginx error log at the start of a line: "2026/11/30 13:42:03 [notice] ...". The edge runs in UTC.
_NGINX_TIME_RE = re.compile(r"^(\d{4})/(\d{2})/(\d{2}) (\d{2}):(\d{2}):(\d{2}) ")


def _nginx_line_to_utc(line: str) -> str:
    """Change the nginx time at the start of a line into the TR1 text. The edge clock is UTC, thus this changes the form only."""
    return _NGINX_TIME_RE.sub(r"\1-\2-\3T\4:\5:\6.000Z ", line, count=1)


def _read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def _tail_of_log(directory: Path, base_name: str, max_lines: int) -> list[str]:
    """The last ``max_lines`` lines of one log: the current file, and before it the newest dated files when the current file has fewer lines. A ``.gz`` file is not read."""
    current = directory / base_name
    lines = _read_lines(current) if current.is_file() else []
    for dated in dated_log_files(directory, base_name):
        if len(lines) >= max_lines:
            break
        if dated.name.endswith(".gz"):
            continue
        lines = _read_lines(dated) + lines
    return lines[-max_lines:]


def collect_log_files(log_dir: Path, *, max_lines: int = LOG_TAIL_LINES) -> list[tuple[str, str]]:
    """``(<subdirectory>/<file>, text)`` for each log of the subdirectories of ``log_dir`` (``claire``, ``fedify``, ``edge``).

    The text has the last ``max_lines`` lines without terminal color codes, without the capability tokens of request paths (``redact_path_tokens``), and with the masking of ``sanitize_sensitive_data``. The nginx time at the start of an ``edge`` line becomes the TR1 text.
    A log whose file cannot be read is left out with a log message.
    """
    out: list[tuple[str, str]] = []
    for subdir in LOG_SUBDIRS:
        directory = Path(log_dir) / subdir
        if not directory.is_dir():
            continue
        base_names: set[str] = set()
        for item in directory.iterdir():
            if not item.is_file() or item.name.startswith("."):
                continue
            match = DATED_LOG_RE.match(item.name)
            base_names.add(match.group("base") if match is not None else item.name)
        for base_name in sorted(base_names):
            try:
                lines = _tail_of_log(directory, base_name, max_lines)
            except OSError as exc:
                logger.warning("Failed to read log %s: %s", directory / base_name, exc)
                continue
            if not lines:
                continue
            lines = [_ANSI_ESCAPE_RE.sub("", line) for line in lines]
            if subdir == "edge":
                lines = [_nginx_line_to_utc(line) for line in lines]
            out.append((f"{subdir}/{base_name}", sanitize_sensitive_data(redact_path_tokens("\n".join(lines)))))
    return out


def _path_metadata(path: Path | str) -> dict[str, Any]:
    source = Path(path)
    resolved = source.resolve(strict=False)
    out: dict[str, Any] = {
        "configured_path": str(source),
        "resolved_path": str(resolved),
        "exists": source.exists(),
        "is_symlink": source.is_symlink(),
    }
    try:
        stat_result = source.stat()
    except OSError as exc:
        out["stat_error"] = f"{type(exc).__name__}: {exc}"
        return out
    out.update(
        {
            "is_file": source.is_file(),
            "is_dir": source.is_dir(),
            "size_bytes": stat_result.st_size,
            "mode": oct(stat_result.st_mode & 0o7777),
            "uid": stat_result.st_uid,
            "gid": stat_result.st_gid,
            "device": stat_result.st_dev,
            "inode": stat_result.st_ino,
            "modified_at": _iso_utc(stat_result.st_mtime),
            "metadata_changed_at": _iso_utc(stat_result.st_ctime),
        }
    )
    return out


def _unescape_mountinfo(value: str) -> str:
    return re.sub(
        r"\\([0-7]{3})",
        lambda match: chr(int(match.group(1), 8)),
        value,
    )


def _mount_option_names(value: str) -> list[str]:
    return [
        f"{item.partition('=')[0]}=<set>" if "=" in item else item
        for item in value.split(",")
        if item
    ]


def _read_mountinfo() -> list[dict[str, Any]]:
    path = Path("/proc/self/mountinfo")
    if not path.is_file():
        return []
    mounts: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        pre, separator, post = line.partition(" - ")
        if not separator:
            continue
        left = pre.split()
        right = post.split()
        if len(left) < 6 or len(right) < 3:
            continue
        mounts.append(
            {
                "mount_id": left[0],
                "parent_id": left[1],
                "major_minor": left[2],
                "mount_root": _unescape_mountinfo(left[3]),
                "mount_point": _unescape_mountinfo(left[4]),
                "mount_options": _mount_option_names(left[5]),
                "optional_fields": [item.partition(":")[0] for item in left[6:]],
                "filesystem_type": right[0],
                "source": _unescape_mountinfo(right[1]),
                "super_options": _mount_option_names(right[2]),
            }
        )
    return mounts


def _enclosing_mount(path: Path | str, mounts: list[dict[str, Any]]) -> dict[str, Any] | None:
    resolved = Path(path).resolve(strict=False)
    matches: list[tuple[int, dict[str, Any]]] = []
    for mount in mounts:
        mount_point = Path(str(mount["mount_point"]))
        try:
            resolved.relative_to(mount_point)
        except ValueError:
            continue
        matches.append((len(mount_point.parts), mount))
    if not matches:
        return None
    return max(matches, key=lambda item: item[0])[1]


def _scan_storage_candidates(data_dir: Path) -> tuple[list[Path], dict[str, Any]]:
    """내용을 읽지 않고 제한된 깊이에서 SQLite 및 themes.json 경로만 찾는다."""
    candidates: list[Path] = []
    scanned_entries = 0
    truncated = False
    errors: list[str] = []
    stack: list[tuple[Path, int]] = [(data_dir, 0)]
    while stack and not truncated:
        directory, depth = stack.pop()
        try:
            entries = os.scandir(directory)
        except OSError as exc:
            errors.append(f"{directory}: {type(exc).__name__}: {exc}")
            continue
        with entries:
            for entry in entries:
                scanned_entries += 1
                if scanned_entries > _MAX_STORAGE_SCAN_ENTRIES:
                    truncated = True
                    break
                entry_path = Path(entry.path)
                if entry.name == "master.key" or entry.name == "auth" or "auth" in entry_path.parts:
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_file = entry.is_file(follow_symlinks=False)
                except OSError as exc:
                    errors.append(f"{entry_path}: {type(exc).__name__}: {exc}")
                    continue
                if is_file and (
                    entry.name == "themes.json"
                    or entry_path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}
                ):
                    candidates.append(entry_path)
                    if len(candidates) >= _MAX_STORAGE_DATABASES:
                        truncated = True
                        break
                if (
                    is_dir
                    and depth < 4
                    and entry.name not in _STORAGE_SCAN_SKIP_DIRS
                    and not entry.is_symlink()
                ):
                    stack.append((entry_path, depth + 1))
    return sorted(candidates, key=lambda item: str(item)), {
        "scanned_entries": scanned_entries,
        "truncated": truncated,
        "errors": errors[:50],
    }


def _inspect_database_candidate(path: Path) -> dict[str, Any]:
    report = _path_metadata(path)
    if not report.get("is_file"):
        return report
    try:
        conn = dbm.connect_existing(path, readonly=True)
        try:
            report["sqlite"] = {
                "schema_version": dbm.stored_schema_version(conn),
                "schema_lineage": dbm.stored_schema_lineage(conn),
                "user_version": conn.execute("PRAGMA user_version").fetchone()[0],
                "application_id": conn.execute("PRAGMA application_id").fetchone()[0],
                "page_count": conn.execute("PRAGMA page_count").fetchone()[0],
                "page_size": conn.execute("PRAGMA page_size").fetchone()[0],
                "freelist_count": conn.execute("PRAGMA freelist_count").fetchone()[0],
                "counts": dbm.counts(conn, include_oauth=True),
            }
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        report["sqlite_error"] = f"{type(exc).__name__}: {exc}"
    return report


def _collect_storage_diagnostics(
    settings: Settings | Any,
    theme_manager: Any,
    themes: list[Any],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    data_dir = Path(settings.data_dir)
    configured_db = Path(settings.db_file)
    telemetry_path = get_telemetry_db_path(data_dir)
    mounts = _read_mountinfo()
    named_paths = {
        "app_root": Path(ROOT),
        "process_cwd": Path.cwd(),
        "data_dir": data_dir,
        "configured_db": configured_db,
        "telemetry_db": telemetry_path,
    }
    path_reports = {name: _path_metadata(path) for name, path in named_paths.items()}
    enclosing_mounts = {
        name: _enclosing_mount(path, mounts) for name, path in named_paths.items()
    }

    resolved_themes: list[dict[str, Any]] = []
    for theme in themes:
        theme_account_id = getattr(theme, "account_id", dbm.ADMIN_ACCOUNT_ID)
        is_admin_theme = (theme_account_id == dbm.ADMIN_ACCOUNT_ID)
        is_theme_public = getattr(theme, "is_public", True)
        safe_theme_label = getattr(theme, "label", None)
        if not is_admin_theme and not is_theme_public and safe_theme_label is not None:
            safe_theme_label = "[REDACTED_PRIVATE_THEME]"
        try:
            theme_settings = theme_manager.get_settings_for_kb(theme.id, settings)
            db_file = Path(theme_settings.db_file)
            resolved_themes.append(
                {
                    "id": theme.id,
                    "seq": theme.seq,
                    "label": safe_theme_label,
                    "is_personal": theme.is_personal,
                    "declared_db_path": theme.db_path,
                    "database": _inspect_database_candidate(db_file),
                    "database_mount": _enclosing_mount(db_file, mounts),
                }
            )
        except Exception as exc:  # noqa: BLE001
            resolved_themes.append(
                {
                    "id": getattr(theme, "id", None),
                    "label": safe_theme_label,
                    "resolution_error": f"{type(exc).__name__}: {exc}",
                }
            )

    candidate_paths, scan = _scan_storage_candidates(data_dir)
    candidates: list[dict[str, Any]] = []
    for path in candidate_paths:
        if path.name == "themes.json":
            candidates.append({"kind": "theme_registry", **_path_metadata(path)})
        else:
            candidates.append({"kind": "sqlite", **_inspect_database_candidate(path)})

    warnings: list[dict[str, str]] = []
    configured_report = _inspect_database_candidate(configured_db)
    if not configured_report.get("is_file"):
        warnings.append(
            {
                "code": "CONFIGURED_DATABASE_MISSING",
                "message": "The configured knowledge database file does not exist",
            }
        )
    configured_counts = configured_report.get("sqlite", {}).get("counts", {})
    if configured_counts and all(
        int(configured_counts.get(key, 0)) == 0
        for key in ("documents", "entities", "raw_inbox")
    ):
        warnings.append(
            {
                "code": "CONFIGURED_DATABASE_EMPTY",
                "message": (
                    "The configured knowledge database has no documents, "
                    "entities, or inbox rows"
                ),
            }
        )
    known_identities = {
        (configured_report.get("device"), configured_report.get("inode"))
    }
    for item in resolved_themes:
        db_info = item.get("database") or {}
        dev = db_info.get("device")
        ino = db_info.get("inode")
        if dev is not None and ino is not None:
            known_identities.add((dev, ino))
        dec_path = item.get("declared_db_path")
        if dec_path:
            p = Path(dec_path)
            if not p.is_absolute():
                p = data_dir / p
            if p.is_file():
                try:
                    st = p.stat()
                    known_identities.add((st.st_dev, st.st_ino))
                except OSError:
                    pass

    for candidate in candidates:
        counts = candidate.get("sqlite", {}).get("counts", {})
        identity = (candidate.get("device"), candidate.get("inode"))
        if (
            candidate.get("kind") == "sqlite"
            and identity not in known_identities
            and any(int(counts.get(key, 0)) > 0 for key in ("documents", "entities", "raw_inbox"))
        ):
            warnings.append(
                {
                    "code": "ALTERNATE_NONEMPTY_DATABASE_FOUND",
                    "message": (
                        "A non-empty SQLite database exists outside the configured DB path: "
                        f"{candidate.get('resolved_path')}"
                    ),
                }
            )

    return (
        {
            "process": {
                "pid": os.getpid(),
                "uid": os.getuid() if hasattr(os, "getuid") else None,
                "gid": os.getgid() if hasattr(os, "getgid") else None,
                "hostname": platform.node(),
            },
            "settings": {
                "environment": getattr(settings, "environment", None),
                "multi_theme": True,
                "db_path": str(getattr(settings, "db_path", configured_db)),
            },
            "paths": path_reports,
            "enclosing_mounts": enclosing_mounts,
            "kb_registry": {
                "next_seq": getattr(theme_manager, "_next_seq", None),
            },
            "resolved_themes": resolved_themes,
            "storage_candidates": candidates,
            "scan": scan,
        },
        warnings,
    )


def _collect_health_diagnostics(settings: Settings | Any) -> dict[str, Any]:
    from .health import health_report, liveness_report

    report: dict[str, Any] = {}
    try:
        report["liveness"] = liveness_report(settings)
    except Exception as exc:  # noqa: BLE001
        report["liveness_error"] = f"{type(exc).__name__}: {exc}"
    try:
        provider = str(
            getattr(settings, "effective_provider", None)
            or getattr(settings, "provider", "unknown")
        )
        report["health"] = health_report(settings, provider)
    except Exception as exc:  # noqa: BLE001
        report["health_error"] = f"{type(exc).__name__}: {exc}"
    return report


def _collect_mcp_diagnostics(settings: Settings | Any) -> dict[str, Any]:
    """MCP 서버 런타임 환경, 지원 프로토콜 규격 및 10종 등록 도구 메타데이터 진단."""
    sdk_version = "unknown"
    try:
        import mcp

        sdk_version = getattr(mcp, "__version__", None)
        if not sdk_version:
            sdk_version = importlib.metadata.version("mcp")
    except Exception:
        pass

    origin = getattr(settings, "public_url", "").rstrip("/")
    if not origin:
        host = getattr(settings, "inject_host", "localhost")
        port = getattr(settings, "inject_port", 8765)
        origin = f"http://{host}:{port}"
    if getattr(settings, "fqdn", ""):
        origin = f"https://{settings.fqdn}".rstrip("/")

    tools_meta = []
    try:
        from ..api.mcp_tools import get_mcp_tools_metadata

        tools_meta = get_mcp_tools_metadata()
    except Exception:
        pass

    return {
        "mcp_runtime": {
            "sdk_version": sdk_version,
            "protocol_version": "2024-11-05",
            "transport": "streamable_http",
            "endpoint_path": "/mcp",
            "public_endpoint_url": f"{origin}/mcp",
        },
        "oauth_config": {
            "resource": f"{origin}/mcp",
            "protected_resource_metadata": f"{origin}/.well-known/oauth-protected-resource",
            "authorization_server_metadata": f"{origin}/.well-known/oauth-authorization-server",
            "authorization_servers": [origin] if origin else [],
            "scopes_supported": ["readonly", "write"],
            "bearer_methods_supported": ["header"],
        },
        "tools_registered": tools_meta,
    }


def _oauth_sha_prefix(stored: str) -> str:
    if stored.startswith("sha256:") and len(stored) >= 15:
        return stored[7:15]
    return hashlib.sha256(stored.encode("utf-8")).hexdigest()[:8]


def _oauth_table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}


def _collect_oauth_summary(conn: sqlite3.Connection, now: float) -> dict[str, Any]:
    """Collect built-in OAuth 2.1 client and token inventory without raw tokens or secrets."""
    has_clients = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='oauth_clients'").fetchone()
    has_tokens = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='oauth_tokens'").fetchone()
    has_reqs = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='oauth_auth_requests'").fetchone()
    has_pending = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='oauth_pending_requests'").fetchone()
    has_codes = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='oauth_codes'").fetchone()
    has_device = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='oauth_device_codes'").fetchone()

    if not (has_clients or has_tokens or has_reqs or has_pending or has_codes or has_device):
        return {
            "summary": {
                "total_registered_clients": 0,
                "active_tokens_count": 0,
                "expired_tokens_count": 0,
                "revoked_tokens_count": 0,
                "pending_auth_requests_count": 0,
                "active_oauth_codes_count": 0,
                "active_device_codes_count": 0,
            },
            "clients": [],
            "token_inventory": [],
            "auth_requests": [],
        }

    token_cols = _oauth_table_columns(conn, "oauth_tokens") if has_tokens else set()
    active_token_pred = "expires_at >= ?"
    if "rotated_at" in token_cols:
        active_token_pred += " AND rotated_at IS NULL"
    if "revoked_at" in token_cols:
        active_token_pred += " AND revoked_at IS NULL"

    clients = []
    if has_clients:
        c_rows = conn.execute(
            "SELECT client_id, client_name, redirect_uris, created_at FROM oauth_clients ORDER BY created_at DESC"
        ).fetchall()
        for r in c_rows:
            cid = r["client_id"]
            active_cnt = 0
            if has_tokens:
                active_cnt = conn.execute(
                    f"SELECT COUNT(*) c FROM oauth_tokens WHERE client_id = ? AND {active_token_pred}",
                    (cid, now),
                ).fetchone()["c"]
            redirect_uris = []
            if r["redirect_uris"]:
                try:
                    redirect_uris = json.loads(r["redirect_uris"])
                except Exception:
                    redirect_uris = [r["redirect_uris"]]
            clients.append({
                "client_id": cid,
                "client_name": r["client_name"],
                "redirect_uris": redirect_uris,
                "created_at": r["created_at"],
                "active_tokens": active_cnt,
            })

    tokens = []
    active_tokens_count = 0
    expired_tokens_count = 0
    revoked_tokens_count = 0
    if has_tokens:
        select_cols = ["token", "client_id", "scope", "expires_at", "refresh_token"]
        for opt_col in ("granted_scope", "resource", "client_name", "rotated_at", "revoked_at"):
            if opt_col in token_cols:
                select_cols.append(opt_col)
        t_rows = conn.execute(
            f"SELECT {', '.join(select_cols)} FROM oauth_tokens ORDER BY expires_at DESC"
        ).fetchall()
        for r in t_rows:
            raw_token = r["token"] or ""
            sha_prefix = _oauth_sha_prefix(raw_token)
            exp = float(r["expires_at"] or 0)
            is_expired = exp < now
            is_rotated = bool("rotated_at" in token_cols and r["rotated_at"] is not None)
            is_revoked = bool("revoked_at" in token_cols and r["revoked_at"] is not None)
            if is_revoked or is_rotated:
                revoked_tokens_count += 1
            elif is_expired:
                expired_tokens_count += 1
            else:
                active_tokens_count += 1
            entry: dict[str, Any] = {
                "client_id": r["client_id"],
                "token_sha256_prefix": sha_prefix,
                "scope": (r["granted_scope"] if "granted_scope" in token_cols and r["granted_scope"] else r["scope"]) or "readonly",
                "expires_at": exp,
                "is_expired": is_expired,
                "is_revoked": is_revoked or is_rotated,
                "has_refresh_token": bool(r["refresh_token"]),
            }
            if "client_name" in token_cols and r["client_name"]:
                entry["client_name"] = r["client_name"]
            if "resource" in token_cols and r["resource"]:
                entry["resource"] = r["resource"]
            tokens.append(entry)

    pending_reqs = 0
    auth_requests = []
    if has_reqs:
        pending_reqs = conn.execute(
            "SELECT COUNT(*) c FROM oauth_auth_requests WHERE approved = 0 AND expires_at >= ?",
            (now,),
        ).fetchone()["c"]
        r_rows = conn.execute(
            "SELECT nonce, client_id, redirect_uri, scope, approved, code, created_at, expires_at "
            "FROM oauth_auth_requests ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
        for r in r_rows:
            raw_nonce = r["nonce"] or ""
            sha_prefix = _oauth_sha_prefix(raw_nonce)
            exp = float(r["expires_at"] or 0)
            auth_requests.append({
                "nonce_sha256_prefix": sha_prefix,
                "client_id": r["client_id"],
                "redirect_uri": r["redirect_uri"],
                "scope": r["scope"] or "readonly",
                "approved": bool(r["approved"]),
                "has_code": bool(r["code"]),
                "created_at": float(r["created_at"] or 0),
                "expires_at": exp,
                "is_expired": exp < now,
            })

    if has_pending:
        pending_cols = _oauth_table_columns(conn, "oauth_pending_requests")
        pending_pred = "expires_at >= ?"
        if "consumed_at" in pending_cols:
            pending_pred += " AND consumed_at IS NULL"
        pending_reqs += int(conn.execute(f"SELECT COUNT(*) FROM oauth_pending_requests WHERE {pending_pred}", (now,)).fetchone()[0])

    active_codes = 0
    if has_codes:
        active_codes = int(conn.execute("SELECT COUNT(*) FROM oauth_codes WHERE expires_at >= ?", (now,)).fetchone()[0])

    active_device_codes = 0
    if has_device:
        active_device_codes = int(conn.execute("SELECT COUNT(*) FROM oauth_device_codes WHERE expires_at >= ?", (now,)).fetchone()[0])

    return {
        "summary": {
            "total_registered_clients": len(clients),
            "active_tokens_count": active_tokens_count,
            "expired_tokens_count": expired_tokens_count,
            "revoked_tokens_count": revoked_tokens_count,
            "pending_auth_requests_count": pending_reqs,
            "active_oauth_codes_count": active_codes,
            "active_device_codes_count": active_device_codes,
        },
        "clients": clients,
        "token_inventory": tokens,
        "auth_requests": auth_requests,
    }


class _FallbackThemeManager:
    """손상·누락 레지스트리에서도 기본 DB 진단을 계속하기 위한 read-only 어댑터."""

    def __init__(self, settings: Settings | Any) -> None:
        self.settings = settings
        self._next_seq = None

    def get_settings_for_kb(
        self,
        _theme_ref: int | str | None = None,
        base_settings: Settings | Any | None = None,
    ) -> Settings | Any:
        return base_settings or self.settings


def _support_theme_inventory(
    settings: Settings | Any,
) -> tuple[Any, list[Any], list[dict[str, str]]]:
    from ..store.knowledge_base import KnowledgeBaseInfo, KnowledgeBaseManager

    try:
        manager = KnowledgeBaseManager(settings, writable=False)
        themes = manager.list_kbs(include_private=True)
        return manager, themes, []
    except Exception as exc:  # noqa: BLE001
        fallback = _FallbackThemeManager(settings)
        theme = KnowledgeBaseInfo(
            id=0,
            seq=0,
            label="기본 지식베이스 (registry fallback)",
            db_path=str(getattr(settings, "db_path", settings.db_file)),
            is_personal=True,
            is_public=False,
        )
        warning = {
            "code": "THEME_REGISTRY_UNAVAILABLE",
            "message": f"{type(exc).__name__}: {exc}",
        }
        return fallback, [theme], [warning]


def _sanitize_share_index(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """공유 토큰 원문을 노출하지 않으면서 동일 토큰 여부는 해시로 대조 가능하게 한다."""
    safe_rows: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        raw_token = str(item.get("token") or "")
        if raw_token:
            import hashlib

            item["token_sha256"] = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            item["token"] = "***REDACTED***"
        safe_rows.append(item)
    return safe_rows


def _get_git_commit_and_source() -> tuple[str | None, str]:
    """빌드 주입값을 우선하고 임베디드 파일 및 개발 checkout Git을 보조 수단으로 사용한다."""
    build_commit = os.environ.get("CLAIRE_BUILD_COMMIT", "").strip()
    if build_commit and build_commit.lower() not in {"unknown", "null", "none"}:
        return build_commit, "build_arg"

    candidate_files = (
        ROOT / ".git_commit",
        ROOT / "BUILD_COMMIT",
        ROOT / "src" / "claire" / "BUILD_COMMIT",
        Path(__file__).resolve().parents[1] / "BUILD_COMMIT",
    )
    for candidate in candidate_files:
        try:
            if candidate.is_file():
                val = candidate.read_text(encoding="utf-8").strip()
                if val and val.lower() not in {"unknown", "null", "none"}:
                    return val, "embedded"
        except Exception:  # noqa: BLE001
            pass

    try:
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if res.returncode == 0:
            commit = res.stdout.strip()
            if commit:
                return commit, "git"
    except Exception:  # noqa: BLE001
        pass
    return None, "unknown"


def _get_git_commit() -> str | None:
    commit, _ = _get_git_commit_and_source()
    return commit


def _get_build_identity() -> dict[str, Any]:
    commit, revision_source = _get_git_commit_and_source()
    try:
        package_version = importlib.metadata.version("claire-bible")
    except importlib.metadata.PackageNotFoundError:
        try:
            package_version = importlib.metadata.version("claire")
        except importlib.metadata.PackageNotFoundError:
            package_version = "unknown"
    return {
        "git_commit": commit,
        "revision_source": revision_source,
        "package_version": package_version,
        "schema_version": dbm.SCHEMA_VERSION,
        "schema_lineage": dbm.SCHEMA_LINEAGE,
        "image_tag": os.environ.get("CLAIRE_IMAGE_TAG", "").strip() or None,
    }


def _collect_active_ingest_snapshot(data_dir: Path | str | None) -> dict[str, Any]:
    """현재 활성 적재(Active Ingest) 작업 및 Heatmap Matrix의 스냅샷 수집."""
    base = Path(data_dir) if data_dir else Path("data")
    state_file = base / "active_ingest.json"
    if state_file.is_file():
        try:
            text = state_file.read_text(encoding="utf-8").strip()
            if text:
                raw_data = json.loads(text)
                if isinstance(raw_data, dict):
                    sanitized = sanitize_sensitive_data(raw_data)
                    sanitized["file_present"] = True
                    return sanitized
        except Exception as exc:  # noqa: BLE001
            return {
                "active": False,
                "file_present": True,
                "error": f"Failed to parse active_ingest.json: {type(exc).__name__}: {exc}",
            }
    return {
        "active": False,
        "stage": "idle",
        "msg": "No active ingestion in progress",
        "file_present": False,
        "heatmap_matrix": None,
    }


def _theme_databases(settings: Settings) -> list[tuple[int, str, Path]]:
    from ..store.knowledge_base import KnowledgeBaseManager

    tm = KnowledgeBaseManager(settings)
    themes = tm.list_kbs(include_private=True)
    return [
        (theme.id, theme.label, Path(tm.get_settings_for_kb(theme.id).db_file))
        for theme in themes
    ]


def _find_exact_inbox_matches(settings: Settings, target: str) -> list[dict[str, Any]]:
    """문서 생성 전 실패한 URL도 찾을 수 있도록 raw_inbox를 정확 일치로 역추적한다."""
    from ..ingest.normalize import canonicalize_url

    raw_target = target.strip()
    is_url = raw_target.startswith(("http://", "https://"))
    target_canonical = canonicalize_url(raw_target) if is_url else None
    matches: list[dict[str, Any]] = []
    for kb_id, theme_label, db_file in _theme_databases(settings):
        if not db_file.is_file():
            continue
        try:
            conn = dbm.connect_existing(db_file, readonly=True)
            try:
                rows = conn.execute(
                    "SELECT * FROM raw_inbox WHERE payload=? OR file_ref=? ORDER BY id",
                    (raw_target, raw_target),
                ).fetchall()
                if is_url:
                    candidates = conn.execute(
                        "SELECT * FROM raw_inbox WHERE kind='url' AND payload IS NOT NULL ORDER BY id"
                    ).fetchall()
                    seen = {int(row["id"]) for row in rows}
                    for row in candidates:
                        payload = str(row["payload"] or "").strip()
                        if (
                            int(row["id"]) not in seen
                            and payload.startswith(("http://", "https://"))
                            and canonicalize_url(payload) == target_canonical
                        ):
                            rows.append(row)
                for row in rows:
                    item = dict(row)
                    item["kb_id"] = kb_id
                    item["theme_label"] = theme_label
                    item["_db_file"] = str(db_file)
                    matches.append(item)
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to search target inbox in %s: %s", db_file, exc)
    return matches


def _resolve_support_target(
    settings: Settings, target: str
) -> tuple[dict[str, Any], dict[str, Any] | None, list[dict[str, Any]]]:
    """진단용 strict resolver: 모호하거나 미적재인 대상을 임의 문서로 치환하지 않는다."""
    from ..store.knowledge_base import KnowledgeBaseManager

    tm = KnowledgeBaseManager(settings)
    candidates = tm.resolve_document_targets(target=target)
    exact_candidates = [
        candidate
        for candidate in candidates
        if candidate.get("matched_by") != "pattern"
    ]
    inbox_matches = _find_exact_inbox_matches(settings, target)
    selected = exact_candidates[0] if len(exact_candidates) == 1 else None
    if selected is not None:
        status = "resolved_document"
    elif len(exact_candidates) > 1:
        status = "ambiguous"
    elif inbox_matches:
        status = (
            "failed_inbox"
            if any(item.get("status") in {"error", "failed", "stalled"} for item in inbox_matches)
            else "inbox_only"
        )
    elif candidates:
        status = "ambiguous_pattern"
    else:
        status = "not_observed"

    public_candidates = []
    for candidate in candidates:
        public_candidates.append(
            {key: value for key, value in candidate.items() if key != "db_file"}
        )
    resolution: dict[str, Any] = {
        "input_target": target,
        "requested_target": target,
        "resolution_status": status,
        "candidate_count": len(candidates),
        "candidate_documents": public_candidates,
        "matching_inbox_ids": [
            {"kb_id": item["kb_id"], "inbox_id": item["id"]}
            for item in inbox_matches
        ],
    }
    if selected is not None:
        resolution.update(
            {
                "matched_by": selected.get("matched_by", "unknown"),
                "kb_id": selected.get("kb_id", 0),
                "theme_label": selected.get("theme_label", "기본 지식베이스"),
                "document_id": selected["id"],
                "url": selected.get("url"),
                "canonical_url": selected.get("canonical_url"),
                "title": selected.get("title"),
                "content_hash": selected.get("content_hash"),
                "is_from_share_token": selected.get("is_from_share_token", False),
            }
        )
    return resolution, selected, inbox_matches


def format_download_url(settings: Settings, token: str) -> str:
    """Support Bundle 다운로드 링크 구성."""
    pub = str(getattr(settings, "public_url", "") or "").rstrip("/")
    if pub:
        return f"{pub}/support/bundle/{token}"
    host = getattr(settings, "inject_host", "127.0.0.1")
    port = getattr(settings, "inject_port", 8000)
    return f"http://{host}:{port}/support/bundle/{token}"


def purge_expired_bundles(
    data_dir: Path | str | None,
    now_epoch: float | None = None,
) -> int:
    """6시간이 지난 Support Bundle 파일 및 DB 레코드 자동 파기."""
    now = now_epoch if now_epoch is not None else time.time()
    purged_count = 0

    # 1. DB 레코드에서 만료된 항목 삭제 및 파일 언링크
    try:
        expired_paths = clean_expired_support_bundles(data_dir, now_epoch=now)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Support Bundle DB expiry cleanup failed: %s", type(exc).__name__)
        expired_paths = []
    for path_str in expired_paths:
        try:
            p = Path(path_str)
            if p.is_file():
                p.unlink(missing_ok=True)
                purged_count += 1
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to unlink expired bundle %s: %s", path_str, e)

    # 2. SHA-256 sidecar를 기준으로 만료 파일과 매핑을 함께 정리
    registry_dir = _bundle_registry_path(data_dir)
    cutoff = now - SUPPORT_BUNDLE_TTL_SECONDS
    if registry_dir.is_dir():
        for sidecar in registry_dir.glob("*.json"):
            archive_path: Path | None = None
            expired = False
            try:
                raw = json.loads(sidecar.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    archive_path = _validated_archive_path(data_dir, raw)
                    expires_at = raw.get("expires_at")
                    expired = isinstance(expires_at, (int, float)) and expires_at <= now
                if not expired:
                    expired = sidecar.stat().st_mtime <= cutoff
                if expired:
                    if archive_path is not None and archive_path.is_file():
                        archive_path.unlink(missing_ok=True)
                        purged_count += 1
                    sidecar.unlink(missing_ok=True)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to clean Support Bundle sidecar %s: %s",
                    sidecar,
                    type(exc).__name__,
                )

    # 3. 파일시스템 기준 6시간 초과 고아 파일 정리
    bundles_dir = get_support_bundles_dir(data_dir)
    if bundles_dir.is_dir():
        for item in bundles_dir.glob("support_bundle_*.tar.zst"):
            try:
                st = item.stat()
                if st.st_mtime <= cutoff:
                    item.unlink(missing_ok=True)
                    purged_count += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("Failed to clean bundle file %s: %s", item, e)

    return purged_count


def _add_tar_bytes(tar: tarfile.TarFile, arcname: str, data: bytes) -> None:
    """메모리 버퍼 데이터를 tar archive 항목으로 추가."""
    ti = tarfile.TarInfo(name=arcname)
    ti.size = len(data)
    ti.mtime = int(time.time())
    ti.mode = 0o644
    tar.addfile(ti, io.BytesIO(data))


def create_support_bundle(
    settings: Settings | None = None,
    *,
    days: int = DEFAULT_SUPPORT_BUNDLE_DAYS,
    target: str | None = None,
    request_context: dict[str, Any] | None = None,
    now_epoch: float | None = None,
) -> SupportBundleInfo:
    """지정된 기간(기본 1일) 및 특정 대상(공유 링크/문서 ID)에 대한 Support Bundle 생성.

    생성된 번들은 zstd로 압축되며, 6시간 후 자동 파기된다.
    """
    s = settings or get_settings()
    data_dir = s.data_dir
    max_retention = getattr(s, "telemetry_retention_days", DEFAULT_TELEMETRY_RETENTION_DAYS)
    validated_days = validate_bundle_days(days, max_retention)

    now = now_epoch if now_epoch is not None else time.time()
    cutoff_epoch = now - (validated_days * 86400.0)
    cutoff_iso = utc_text(cutoff_epoch)

    # 사전 정리: 만료된 번들 파기
    purge_expired_bundles(data_dir, now_epoch=now)

    bundle_id = f"sb_{datetime.fromtimestamp(now, timezone.utc).strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}"
    # The format prefix lets an operator identify which producer contract issued
    # a URL without disclosing any secret or weakening token entropy.
    token = _BUNDLE_TOKEN_PREFIX + secrets.token_urlsafe(32)
    filename = f"support_bundle_{datetime.fromtimestamp(now, timezone.utc).strftime('%Y%m%d_%H%M%S')}_{bundle_id[-8:]}.tar.zst"
    bundles_dir = get_support_bundles_dir(data_dir)
    archive_path = bundles_dir / filename

    expires_at = now + SUPPORT_BUNDLE_TTL_SECONDS
    root_arcname = f"support_bundle_{bundle_id[-8:]}"
    collector_warnings: list[dict[str, Any]] = []

    # 대상 특정 및 추적 (공유 링크 또는 doc_id)
    target_info: dict[str, Any] | None = None
    target_doc_id: str | None = None
    target_matched_by: str | None = None
    target_kb_id: int | None = None
    target_db_file: Path = Path(s.db_file)
    target_inbox_matches: list[dict[str, Any]] = []
    target_resolution_status: str | None = None
    tracked_note = None

    if target:
        try:
            tracked_note = _resolve_note_target(s, target)
        except Exception as exc:  # noqa: BLE001
            collector_warnings.append({"code": "NOTE_TARGET_RESOLUTION_FAILED", "message": f"{type(exc).__name__}: {exc}"})
    if tracked_note is not None:
        target_info = tracked_note.resolution(str(target))
        target_resolution_status = "resolved_note"
        target_info["resolution_status"] = target_resolution_status
        target_matched_by = tracked_note.matched_by
    elif target:
        try:
            target_info, primary, target_inbox_matches = _resolve_support_target(s, target)
            target_resolution_status = target_info["resolution_status"]
            if primary is not None:
                target_doc_id = primary["id"]
                target_matched_by = primary.get("matched_by", "unknown")
                target_kb_id = primary.get("kb_id", 0)
                target_db_file = Path(primary.get("db_file", s.db_file))
            elif target_inbox_matches:
                target_kb_id = target_inbox_matches[0].get("kb_id", 0)
                target_db_file = Path(
                    target_inbox_matches[0].get("_db_file", s.db_file)
                )
                target_matched_by = "raw_inbox"
        except Exception as exc:  # noqa: BLE001
            target_resolution_status = "collector_error"
            target_info = {
                "input_target": target,
                "requested_target": target,
                "resolution_status": target_resolution_status,
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
            collector_warnings.append(
                {
                    "code": "TARGET_RESOLUTION_FAILED",
                    "message": f"{type(exc).__name__}: {exc}",
                }
            )

    # Zstandard 압축 스트림으로 tarfile 생성
    with open(archive_path, "wb") as f_out:
        with zstd.ZstdFile(f_out, "wb", level=3) as zstd_writer:
            with tarfile.open(fileobj=zstd_writer, mode="w|") as tar:
                # 1. 시스템 진단 정보
                sys_diag = {
                    "platform": platform.platform(),
                    "python_version": platform.python_version(),
                    "system": platform.system(),
                    "machine": platform.machine(),
                    "cpu_count": os.cpu_count(),
                    "sqlite_version": sqlite3.sqlite_version,
                    "zstd_version": zstd.zstd_version_info,
                    "disk_usage": {},
                }
                try:
                    usage = shutil.disk_usage(data_dir)
                    sys_diag["disk_usage"] = {
                        "total_bytes": usage.total,
                        "used_bytes": usage.used,
                        "free_bytes": usage.free,
                    }
                except Exception:  # noqa: BLE001
                    pass
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/diagnostics/system.json",
                    json.dumps(sys_diag, ensure_ascii=False, indent=2).encode("utf-8"),
                )

                # 2. 마스킹된 애플리케이션 설정
                try:
                    config_dict = sanitize_sensitive_data(s.model_dump())
                except Exception:
                    config_dict = {"environment": getattr(s, "environment", "unknown")}
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/diagnostics/config_sanitized.json",
                    json.dumps(config_dict, ensure_ascii=False, indent=2).encode("utf-8"),
                )
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/diagnostics/mcp.json",
                    json.dumps(
                        sanitize_sensitive_data(_collect_mcp_diagnostics(s)),
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8"),
                )

                # 3. 텔레메트리 레코드 (기간 내)
                records = query_telemetry(data_dir, since=cutoff_iso, limit=5000)
                records_lines = [
                    json.dumps(sanitize_sensitive_data(r), ensure_ascii=False) for r in records
                ]
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/telemetry/telemetry_records.jsonl",
                    ("\n".join(records_lines) + ("\n" if records_lines else "")).encode("utf-8"),
                )

                # 4. 텔레메트리 통계 요약
                stats = telemetry_summary_stats(data_dir, since=cutoff_iso)
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/telemetry/telemetry_stats.json",
                    json.dumps(stats, ensure_ascii=False, indent=2).encode("utf-8"),
                )

                # 4-1. MCP 텔레메트리 레코드 및 통계 요약
                mcp_records = query_mcp_telemetry(data_dir, since=cutoff_iso, limit=5000)
                mcp_records_lines = [
                    json.dumps(sanitize_sensitive_data(r), ensure_ascii=False) for r in mcp_records
                ]
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/telemetry/mcp_records.jsonl",
                    ("\n".join(mcp_records_lines) + ("\n" if mcp_records_lines else "")).encode("utf-8"),
                )
                mcp_stats = mcp_summary_stats(data_dir, since=cutoff_iso)
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/telemetry/mcp_stats.json",
                    json.dumps(mcp_stats, ensure_ascii=False, indent=2).encode("utf-8"),
                )

                # 5. 파이프라인 인박스 요약 및 에러/모의 항목, 공유 링크 인덱스
                inbox_summary: dict[str, int] = {}
                failed_items: list[dict[str, Any]] = []
                shares_index: list[dict[str, Any]] = []
                db_integrity: dict[str, Any] = {}

                tm, themes_to_check, registry_warnings = _support_theme_inventory(s)
                collector_warnings.extend(registry_warnings)

                storage_diagnostics, storage_warnings = _collect_storage_diagnostics(
                    s, tm, themes_to_check
                )
                collector_warnings.extend(storage_warnings)
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/diagnostics/storage.json",
                    json.dumps(
                        sanitize_sensitive_data(storage_diagnostics),
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8"),
                )
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/pipeline/health.json",
                    json.dumps(
                        sanitize_sensitive_data(_collect_health_diagnostics(s)),
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8"),
                )

                for t in themes_to_check:
                    theme_account_id = getattr(t, "account_id", dbm.ADMIN_ACCOUNT_ID)
                    is_admin_theme = (theme_account_id == dbm.ADMIN_ACCOUNT_ID)
                    is_theme_public = getattr(t, "is_public", True)
                    safe_theme_label = t.label if (is_admin_theme or is_theme_public) else "[REDACTED_PRIVATE_THEME]"
                    theme_db = Path(tm.get_settings_for_kb(t.id).db_file)
                    theme_entry: dict[str, Any] = {
                        "label": safe_theme_label,
                        "path": str(theme_db),
                        "path_metadata": _path_metadata(theme_db),
                    }
                    db_integrity.setdefault("themes", {})[str(t.id)] = theme_entry
                    if not theme_db.is_file():
                        theme_entry["error"] = "database file is missing"
                        if t.id == 0:
                            db_integrity["claire_db_error"] = "database file is missing"
                        continue
                    try:
                        conn = dbm.connect_existing(theme_db, readonly=True)
                        try:
                            # 상태별 카운트 합산
                            rows = conn.execute(
                                "SELECT status, count(*) as cnt FROM raw_inbox WHERE kb_id = ? AND received_at >= ? GROUP BY status",
                                (t.id, cutoff_epoch),
                            ).fetchall()
                            for r in rows:
                                st = r["status"]
                                inbox_summary[st] = inbox_summary.get(st, 0) + r["cnt"]

                            # 실패/에러 항목 수집
                            err_rows = conn.execute(
                                """
                                SELECT id, document_id, payload, status, attempts, error, received_at, last_attempt
                                FROM raw_inbox
                                WHERE kb_id = ?
                                  AND status IN ('error', 'failed', 'stalled')
                                  AND (received_at >= ? OR last_attempt >= ?)
                                ORDER BY received_at DESC LIMIT 100
                                """,
                                (t.id, cutoff_epoch, cutoff_epoch),
                            ).fetchall()
                            for er in err_rows:
                                item = dict(er)
                                item["kb_id"] = t.id
                                item["theme_label"] = safe_theme_label
                                if not is_admin_theme:
                                    item["payload"] = "[REDACTED]"
                                failed_items.append(item)

                            # 공유 링크 인덱스 (기간 내 생성되었거나 유효한 공유 링크 전체)
                            share_rows = conn.execute(
                                """
                                SELECT token, target AS document_id, created_at, NULL AS expires_at
                                FROM permalinks
                                WHERE kind = 'document' AND link_access = 1 AND kb_id = ?
                                ORDER BY created_at DESC
                                """,
                                (t.id,),
                            ).fetchall()
                            for sr in share_rows:
                                s_dict = dict(sr)
                                s_dict["kb_id"] = t.id
                                s_dict["theme_label"] = safe_theme_label
                                if not is_admin_theme:
                                    s_dict["token"] = "***REDACTED***"
                                    s_dict["token_sha256"] = "***REDACTED***"
                                shares_index.append(s_dict)

                            # DB 정합성 빠른 검사
                            check_row = conn.execute("PRAGMA quick_check;").fetchone()
                            chk_res = check_row[0] if check_row else "unknown"
                            cnts = dbm.counts(
                                conn,
                                include_oauth=True,
                                kb_id=t.id,
                            )
                            schema_version = dbm.stored_schema_version(conn)
                            schema_lineage = dbm.stored_schema_lineage(conn)
                            if t.id == 0:
                                db_integrity["claire_db_quick_check"] = chk_res
                                db_integrity["counts"] = cnts
                                db_integrity["schema_version"] = schema_version
                                db_integrity["schema_lineage"] = schema_lineage
                            theme_entry.update(
                                {
                                    "quick_check": chk_res,
                                    "counts": cnts,
                                    "schema_version": schema_version,
                                    "schema_lineage": schema_lineage,
                                }
                            )
                        finally:
                            conn.close()
                    except Exception as e:  # noqa: BLE001
                        db_integrity[f"error_theme_{t.id}"] = str(e)
                        theme_entry["error"] = f"{type(e).__name__}: {e}"

                # telemetry.db 정합성 검사
                tel_path = get_telemetry_db_path(data_dir)
                if tel_path.is_file():
                    try:
                        tconn = connect_telemetry(tel_path)
                        try:
                            tcheck = tconn.execute("PRAGMA quick_check;").fetchone()
                            db_integrity["telemetry_db_quick_check"] = tcheck[0] if tcheck else "unknown"
                        finally:
                            tconn.close()
                    except Exception as e:  # noqa: BLE001
                        db_integrity["telemetry_db_check_error"] = str(e)

                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/pipeline/inbox_summary.json",
                    json.dumps(inbox_summary, ensure_ascii=False, indent=2).encode("utf-8"),
                )
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/pipeline/failed_items.json",
                    json.dumps(sanitize_sensitive_data(failed_items), ensure_ascii=False, indent=2).encode("utf-8"),
                )
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/pipeline/shares_index.json",
                    json.dumps(_sanitize_share_index(shares_index), ensure_ascii=False, indent=2).encode("utf-8"),
                )
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/pipeline/db_integrity.json",
                    json.dumps(db_integrity, ensure_ascii=False, indent=2).encode("utf-8"),
                )

                # 5-1. OAuth 2.1 등록 현황 및 세션 요약 (기본 지식베이스)
                oauth_summary: dict[str, Any] = {}
                try:
                    default_db = Path(s.db_file)
                    if default_db.is_file():
                        o_conn = dbm.connect_existing(default_db, readonly=True)
                        try:
                            oauth_summary = _collect_oauth_summary(o_conn, now)
                        finally:
                            o_conn.close()
                except Exception as exc:  # noqa: BLE001
                    oauth_summary = {"error": f"{type(exc).__name__}: {exc}"}
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/pipeline/oauth_summary.json",
                    json.dumps(sanitize_sensitive_data(oauth_summary), ensure_ascii=False, indent=2).encode("utf-8"),
                )

                # 5-2. 활성 적재 작업(Active Ingest) 및 Heatmap Matrix 스냅샷
                active_ingest_snapshot = _collect_active_ingest_snapshot(data_dir)
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/pipeline/active_ingest.json",
                    json.dumps(active_ingest_snapshot, ensure_ascii=False, indent=2).encode("utf-8"),
                )

                # 5-2b. SQLite write-lock health & rendition jobs summary
                from ..store import document_renditions as renditions_store
                from ..store import rendition_jobs as rj_store
                from ..store.telemetry import summarize_db_lock_health

                db_lock_health = summarize_db_lock_health(data_dir)
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/diagnostics/db_lock_health.json",
                    json.dumps(sanitize_sensitive_data(db_lock_health), ensure_ascii=False, indent=2, default=str).encode("utf-8"),
                )
                rendition_jobs_report: dict[str, Any] = {"by_kb": {}, "failed_recent": []}
                try:
                    rj_db = Path(s.db_file)
                    if rj_db.is_file():
                        rj_conn = dbm.connect_existing(rj_db, readonly=True)
                        try:
                            if rj_store._table_exists(rj_conn):
                                for r in rj_conn.execute(
                                    "SELECT kb_id, status, COUNT(*) FROM rendition_jobs GROUP BY kb_id, status"
                                ):
                                    rendition_jobs_report["by_kb"].setdefault(str(r[0]), {})[str(r[1])] = int(r[2])
                                for r in rj_conn.execute(
                                    "SELECT id, kb_id, document_id, parent_inbox_id, template, status, error, attempts, updated_at "
                                    "FROM rendition_jobs WHERE status = 'error' AND COALESCE(updated_at, created_at, 0) >= ? "
                                    "ORDER BY updated_at DESC LIMIT 100",
                                    (cutoff_epoch,),
                                ):
                                    rendition_jobs_report["failed_recent"].append(
                                        {
                                            "rendition_job_id": r[0],
                                            "kb_id": r[1],
                                            "document_id": r[2],
                                            "parent_inbox_id": r[3],
                                            "template": r[4],
                                            "status": r[5],
                                            "error": (r[6] or "")[:1000],
                                            "attempts": r[7],
                                            "updated_at": r[8],
                                        }
                                    )
                        finally:
                            rj_conn.close()
                except Exception as exc:  # noqa: BLE001
                    rendition_jobs_report["error"] = f"{type(exc).__name__}: {exc}"
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/pipeline/rendition_jobs_summary.json",
                    json.dumps(sanitize_sensitive_data(rendition_jobs_report), ensure_ascii=False, indent=2, default=str).encode("utf-8"),
                )

                # 5-3. Subsystems that came after format 3: services, runtime configuration, federation, client.db, auth.db, worker queues, shared knowledge bases (support_bundle_services.py).
                from . import support_bundle_notifications as notification_collectors
                from . import host_runtime
                from . import request_latency
                from . import support_bundle_services as services

                worker_databases: list[tuple[int, str, Path]] = []
                admin_kb_ids: set[int] = set()
                for t in themes_to_check:
                    worker_databases.append((t.id, t.label, Path(tm.get_settings_for_kb(t.id).db_file)))
                    if getattr(t, "account_id", dbm.ADMIN_ACCOUNT_ID) == dbm.ADMIN_ACCOUNT_ID:
                        admin_kb_ids.add(int(t.id))
                subsystem_members = (
                    ("diagnostics/services.json", "SERVICES", lambda: services.collect_services(s, now=now)),
                    ("diagnostics/auth_idp.json", "AUTH_IDP", lambda: services.collect_auth_idp(s, now=now)),
                    ("diagnostics/host.json", "HOST", lambda: host_runtime.collect_host(s, now=now, since=cutoff_epoch)),
                    # The response times of the period from the API access log (docs/implementation/TELEMETRY.md §3.9). The collector gives no warning list: without a log directory the member is {"state": "absent"}, and the warning LOG_DIR_NOT_SET below tells the cause.
                    ("diagnostics/request_latency.json", "REQUEST_LATENCY", lambda: (request_latency.collect_request_latency(s.log_dir, cutoff_timestamp=cutoff_epoch, budget_ms=request_latency.DEFAULT_BUDGET_MS, now=now, since_restart_at=request_latency.latest_api_start_at(s.log_dir)), [])),
                    ("diagnostics/runtime_config.json", "RUNTIME_CONFIG", lambda: services.collect_runtime_config(s)),
                    ("federation/server_queues.json", "SERVER_FEDERATION", lambda: services.collect_server_federation(s, now=now, since=cutoff_epoch)),
                    ("federation/client_db.json", "CLIENT_DB", lambda: services.collect_client_db(s, now=now, since=cutoff_epoch)),
                    ("accounts/auth_db.json", "AUTH_DB", lambda: services.collect_auth_db(s, now=now, since=cutoff_epoch)),
                    ("pipeline/worker_queues.json", "WORKER_QUEUES", lambda: services.collect_worker_queues(worker_databases, since=cutoff_epoch, admin_kb_ids=admin_kb_ids)),
                    ("pipeline/shared_kb.json", "SHARED_KB", lambda: services.collect_shared_kb(s, since=cutoff_epoch)),
                    ("pipeline/document_merge.json", "DOCUMENT_MERGE", lambda: services.collect_document_merge(s, since=cutoff_epoch)),
                    ("diagnostics/plugins.json", "PLUGINS", lambda: services.collect_plugins(s)),
                    ("notifications/summary.json", "NOTIFICATIONS", lambda: notification_collectors.collect_notifications(s, now=now, since=cutoff_epoch)),
                )
                notification_findings: list[str] = []
                auth_findings: list[str] = []
                host_findings: list[str] = []
                federation_findings: list[str] = []
                for member, warning_code, collect in subsystem_members:
                    try:
                        member_report, member_warnings = collect()
                        collector_warnings.extend(member_warnings)
                    except Exception as exc:  # noqa: BLE001
                        member_report = {"state": "error", "error": f"{type(exc).__name__}: {exc}"}
                        collector_warnings.append({"code": f"{warning_code}_COLLECTOR_FAILED", "message": member_report["error"]})
                    if member == "notifications/summary.json" and isinstance(member_report.get("findings"), list):
                        # The manifest names the findings, so that a reader sees a notification problem without the member.
                        notification_findings = [str(item.get("code")) for item in member_report["findings"] if isinstance(item, dict)]
                    elif member == "diagnostics/auth_idp.json" and isinstance(member_report.get("findings"), list):
                        auth_findings = [str(item.get("code")) for item in member_report["findings"] if isinstance(item, dict)]
                    elif member == "diagnostics/host.json" and isinstance(member_report.get("findings"), list):
                        host_findings = [str(item.get("code")) for item in member_report["findings"] if isinstance(item, dict)]
                    elif member == "federation/server_queues.json" and isinstance(member_report.get("heartbeat_findings"), list):
                        federation_findings = [str(item.get("code")) for item in member_report["heartbeat_findings"] if isinstance(item, dict)]
                    _add_tar_bytes(
                        tar,
                        f"{root_arcname}/{member}",
                        json.dumps(sanitize_sensitive_data(member_report), ensure_ascii=False, indent=2, default=str).encode("utf-8"),
                    )

                # 6. Log files: the last lines of each file of the subdirectories of the log directory (CLAIRE_LOG_DIR, docs/implementation/TELEMETRY.md §3.3).
                if s.log_dir is None:
                    collector_warnings.append({"code": "LOG_DIR_NOT_SET", "message": "CLAIRE_LOG_DIR is not set: the services write no log file, and the bundle has no logs/ member."})
                else:
                    for log_arcname, log_text in collect_log_files(s.log_dir):
                        _add_tar_bytes(tar, f"{root_arcname}/logs/{log_arcname}", log_text.encode("utf-8"))

                # 7. 특정 요청/문서 추적 패키징. 문서화 전 실패 URL도 raw_inbox 기준으로 포함한다. A note link has its own members (tracked_note/).
                if tracked_note is not None:
                    try:
                        note_data = note_trail(s, account_id=int(tracked_note.account_id or 0), public_id=int(tracked_note.note_public_id or 0), now=now)
                    except Exception as exc:  # noqa: BLE001
                        note_data = {"state": "error", "error_type": type(exc).__name__}
                        collector_warnings.append({"code": "NOTE_TRAIL_COLLECTOR_FAILED", "message": type(exc).__name__})
                    _add_tar_bytes(tar, f"{root_arcname}/tracked_note/target_resolution.json", json.dumps(sanitize_sensitive_data(target_info), ensure_ascii=False, indent=2).encode("utf-8"))
                    _add_tar_bytes(tar, f"{root_arcname}/tracked_note/note_trail.json", json.dumps(sanitize_sensitive_data(note_data), ensure_ascii=False, indent=2).encode("utf-8"))
                if target_info is not None and tracked_note is None:
                    doc_row = None
                    doc_shares: list[Any] = []
                    extractions: list[Any] = []
                    latest_summary = None
                    doc_entities: list[Any] = []
                    doc_relations: list[Any] = []
                    doc_proposals: list[dict[str, Any]] = []
                    doc_renditions: list[dict[str, Any]] = []
                    doc_rendition_jobs: list[dict[str, Any]] = []
                    inbox_map: dict[tuple[str, int], dict[str, Any]] = {}

                    for matched in target_inbox_matches:
                        db_file = str(matched["_db_file"])
                        public = {key: value for key, value in matched.items() if key != "_db_file"}
                        inbox_map[(db_file, int(public["id"]))] = public

                    if target_doc_id:
                        conn = dbm.connect_existing(target_db_file, readonly=True)
                        try:
                            doc_row = conn.execute(
                                "SELECT * FROM documents WHERE id = ?", (target_doc_id,)
                            ).fetchone()
                            document_inbox_rows = conn.execute(
                                "SELECT * FROM raw_inbox WHERE document_id = ? ORDER BY id",
                                (target_doc_id,),
                            ).fetchall()
                            for row in document_inbox_rows:
                                item = dict(row)
                                item["kb_id"] = target_kb_id or 0
                                item["theme_label"] = target_info.get("theme_label")
                                inbox_map[(str(target_db_file), int(item["id"]))] = item
                            doc_shares = conn.execute(
                                "SELECT token, kb_id, target AS document_id, link_access, alias_of, created_at FROM permalinks WHERE kind = 'document' AND target = ?", (target_doc_id,)
                            ).fetchall()
                            extractions = conn.execute(
                                "SELECT * FROM extractions WHERE document_id = ? ORDER BY id DESC",
                                (target_doc_id,),
                            ).fetchall()
                            latest_summary = dbm.latest_extraction_summary(conn, target_doc_id, kb_id=dbm.ANY_KB)
                            doc_entities = dbm.document_entities(conn, target_doc_id)
                            doc_relations = dbm.document_relations(conn, target_doc_id)
                            doc_proposals = dbm.document_proposals(conn, target_doc_id)
                            doc_renditions = [
                                {
                                    "template": r.template,
                                    "template_version": r.template_version,
                                    "is_primary": bool(r.primary),
                                    "updated_at": r.updated_at,
                                }
                                for r in renditions_store.list_renditions(conn, target_doc_id, int(target_kb_id or 0))
                            ]
                            doc_rendition_jobs = (
                                [
                                    {
                                        "id": int(r[0]),
                                        "parent_inbox_id": r[1],
                                        "template": r[2],
                                        "status": r[3],
                                        "error": (r[4] or "")[:1000],
                                        "attempts": int(r[5] or 0),
                                        "created_at": r[6],
                                        "updated_at": r[7],
                                    }
                                    for r in conn.execute(
                                        "SELECT id, parent_inbox_id, template, status, error, attempts, created_at, updated_at "
                                        "FROM rendition_jobs WHERE kb_id = ? AND document_id = ? ORDER BY updated_at DESC, id DESC LIMIT 20",
                                        (target_kb_id, target_doc_id),
                                    )
                                ]
                                if rj_store._table_exists(conn)
                                else []
                            )
                        finally:
                            conn.close()

                    inbox_records = list(inbox_map.values())
                    inbox_records.sort(key=lambda item: (float(item.get("received_at") or 0), int(item["id"])))

                    target_theme = None
                    try:
                        target_theme = tm.get_kb(target_kb_id)
                    except Exception:
                        pass
                    target_account_id = getattr(target_theme, "account_id", dbm.ADMIN_ACCOUNT_ID) if target_theme else dbm.ADMIN_ACCOUNT_ID
                    target_is_admin = (target_account_id == dbm.ADMIN_ACCOUNT_ID)
                    target_is_public = getattr(target_theme, "is_public", True) if target_theme else True
                    if not target_is_admin and not target_is_public:
                        target_info["theme_label"] = "[REDACTED_PRIVATE_THEME]"

                    doc_telemetry = (
                        query_telemetry(data_dir, document_id=target_doc_id, limit=200)
                        if target_doc_id
                        else []
                    )
                    target_info["latest_summary"] = latest_summary if target_is_admin else None
                    if target_info.get("resolution_status") not in {"resolved_document", "inbox_only"}:
                        collector_warnings.append(
                            {
                                "code": "TARGET_" + str(target_info["resolution_status"]).upper(),
                                "message": "The requested target was not uniquely resolved to a stored document",
                            }
                        )

                    extractions_data = [dict(e) for e in extractions]
                    if not target_is_admin:
                        latest_summary = None
                        for item in inbox_records:
                            item["payload"] = "[REDACTED]"
                            if not target_is_public:
                                item["theme_label"] = "[REDACTED_PRIVATE_THEME]"
                        for e in extractions_data:
                            e["summary"] = "[REDACTED]"
                            e["claims"] = None
                            e["props"] = {}

                    graph_fragment = {
                        "document_id": target_doc_id,
                        "entities_count": len(doc_entities),
                        "relations_count": len(doc_relations),
                        "proposals_count": len(doc_proposals),
                        "entities": [
                            {
                                "id": ent.id,
                                "type": ent.type,
                                "name": ent.name,
                                "aliases": ent.aliases or [],
                                "props": ent.props or {},
                                "observations": ent.observations or [],
                                "sources": ent.sources or [],
                                "provisional": ent.provisional,
                                "created_at": ent.created_at,
                                "updated_at": ent.updated_at,
                            }
                            for ent in doc_entities
                        ],
                        "relations": [
                            {
                                "id": rel.id,
                                "type": rel.type,
                                "source_id": rel.source_id,
                                "target_id": rel.target_id,
                                "confidence": rel.confidence,
                                "props": rel.props or {},
                                "sources": rel.sources or [],
                                "provisional": rel.provisional,
                                "created_at": rel.created_at,
                            }
                            for rel in doc_relations
                        ],
                        "proposals": doc_proposals,
                    }
                    doc_dict = dict(doc_row) if doc_row else None
                    if doc_dict and not target_is_admin:
                        doc_dict["raw_text"] = "[REDACTED]"
                        doc_dict["detail"] = "[REDACTED]"
                        doc_dict["detail_html"] = "[REDACTED]"
                        doc_dict["summary"] = "[REDACTED]"
                    shares_data = [dict(s) for s in doc_shares]
                    if not target_is_admin:
                        for s_item in shares_data:
                            s_item["token"] = "***REDACTED***"
                            s_item["token_sha256"] = "***REDACTED***"
                    tracked_doc_detail = {
                        "resolution": target_info,
                        "document": doc_dict,
                        "shares": shares_data,
                        "extractions": extractions_data,
                        "latest_summary": latest_summary,
                        "renditions": doc_renditions,
                        "rendition_jobs": doc_rendition_jobs,
                        "graph_stats": {
                            "entities_count": len(doc_entities),
                            "relations_count": len(doc_relations),
                            "proposals_count": len(doc_proposals),
                        },
                    }
                    _add_tar_bytes(
                        tar,
                        f"{root_arcname}/tracked_document/target_resolution.json",
                        json.dumps(sanitize_sensitive_data(target_info), ensure_ascii=False, indent=2).encode("utf-8"),
                    )
                    _add_tar_bytes(
                        tar,
                        f"{root_arcname}/tracked_document/document_detail.json",
                        json.dumps(sanitize_sensitive_data(tracked_doc_detail), ensure_ascii=False, indent=2).encode("utf-8"),
                    )
                    _add_tar_bytes(
                        tar,
                        f"{root_arcname}/tracked_document/extractions.json",
                        json.dumps(sanitize_sensitive_data(extractions_data), ensure_ascii=False, indent=2).encode("utf-8"),
                    )
                    _add_tar_bytes(
                        tar,
                        f"{root_arcname}/tracked_document/graph_fragment.json",
                        json.dumps(sanitize_sensitive_data(graph_fragment), ensure_ascii=False, indent=2).encode("utf-8"),
                    )
                    _add_tar_bytes(
                        tar,
                        f"{root_arcname}/tracked_document/inbox_record.json",
                        json.dumps(sanitize_sensitive_data(inbox_records[-1]) if inbox_records else {}, ensure_ascii=False, indent=2).encode("utf-8"),
                    )
                    _add_tar_bytes(
                        tar,
                        f"{root_arcname}/tracked_document/inbox_records.jsonl",
                        ("\n".join(json.dumps(sanitize_sensitive_data(row), ensure_ascii=False) for row in inbox_records)
                         + ("\n" if inbox_records else "")).encode("utf-8"),
                    )
                    doc_tel_lines = [
                        json.dumps(sanitize_sensitive_data(r), ensure_ascii=False) for r in doc_telemetry
                    ]
                    _add_tar_bytes(
                        tar,
                        f"{root_arcname}/tracked_document/telemetry_history.jsonl",
                        ("\n".join(doc_tel_lines) + ("\n" if doc_tel_lines else "")).encode("utf-8"),
                    )
                    if target_doc_id:
                        try:
                            trail_conn = dbm.connect_existing(target_db_file, readonly=True)
                            try:
                                trail_data = document_trail(s, trail_conn, kb_id=int(target_kb_id or 0), document_id=str(target_doc_id))
                            finally:
                                trail_conn.close()
                        except Exception as exc:  # noqa: BLE001
                            trail_data = {"state": "error", "error_type": type(exc).__name__}
                            collector_warnings.append({"code": "EXTRACTION_TRAIL_COLLECTOR_FAILED", "message": type(exc).__name__})
                        _add_tar_bytes(
                            tar,
                            f"{root_arcname}/tracked_document/extraction_trail.json",
                            json.dumps(sanitize_sensitive_data(trail_data), ensure_ascii=False, indent=2).encode("utf-8"),
                        )

                # 8. Manifest 파일
                build_identity = _get_build_identity()
                if build_identity["git_commit"] is None:
                    collector_warnings.append(
                        {
                            "code": "BUILD_REVISION_UNKNOWN",
                            "message": "CLAIRE_BUILD_COMMIT was not embedded and Git metadata was unavailable",
                        }
                    )
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/diagnostics/collector_warnings.json",
                    json.dumps(collector_warnings, ensure_ascii=False, indent=2).encode("utf-8"),
                )
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/diagnostics/build.json",
                    json.dumps(build_identity, ensure_ascii=False, indent=2).encode("utf-8"),
                )
                manifest = {
                    "bundle_format_version": BUNDLE_FORMAT_VERSION,
                    "bundle_id": bundle_id,
                    "filename": filename,
                    "created_at": utc_text(now),
                    "expires_at": utc_text(expires_at),
                    "ttl_hours": SUPPORT_BUNDLE_TTL_SECONDS / 3600.0,
                    "days_covered": validated_days,
                    "cutoff_timestamp": cutoff_iso,
                    "git_commit": build_identity["git_commit"],
                    "build": build_identity,
                    "active_ingest": {
                        "active": bool(active_ingest_snapshot.get("active", False)),
                        "stage": active_ingest_snapshot.get("stage"),
                        "msg": active_ingest_snapshot.get("msg"),
                        "file_present": bool(active_ingest_snapshot.get("file_present", False)),
                    },
                    "notification_findings": notification_findings,
                    "auth_findings": auth_findings,
                    "federation_findings": federation_findings,
                    "host_findings": host_findings,
                    "target": sanitize_sensitive_data(target_info) if target_info else None,
                    "request_context": sanitize_sensitive_data(request_context or {}),
                }
                _add_tar_bytes(
                    tar,
                    f"{root_arcname}/manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
                )

    size_bytes = archive_path.stat().st_size
    download_url = format_download_url(s, token)

    registry_record = {
        "bundle_id": bundle_id,
        "token": token,
        "filename": filename,
        "filepath": str(archive_path),
        "days_covered": validated_days,
        "target_doc_id": target_doc_id,
        "target_link": _target_link(s, target, tracked_note, target_doc_id, Path(target_db_file)),
        "size_bytes": size_bytes,
        "created_at": now,
        "expires_at": expires_at,
    }
    sidecar_registered = False
    database_registered = False
    try:
        _write_bundle_sidecar(data_dir, token=token, record=registry_record)
        sidecar_registered = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Support Bundle sidecar registration failed: %s", type(exc).__name__)
    try:
        register_support_bundle(data_dir, **registry_record)
        database_registered = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Support Bundle DB registration failed: %s", type(exc).__name__)
    if not sidecar_registered and not database_registered:
        archive_path.unlink(missing_ok=True)
        raise RuntimeError("Support Bundle could not create a durable download registration")

    # Do not announce a URL that the producer itself cannot resolve through the
    # exact lookup and archive validation path used by the download endpoint.
    if get_support_bundle(data_dir, token, now_epoch=now) is None:
        try:
            delete_support_bundle(data_dir, bundle_id)
        except Exception:  # noqa: BLE001
            pass
        _delete_bundle_sidecar(data_dir, token)
        archive_path.unlink(missing_ok=True)
        raise RuntimeError("Support Bundle download registration failed verification")

    return SupportBundleInfo(
        bundle_id=bundle_id,
        token=token,
        filename=filename,
        filepath=archive_path,
        days_covered=validated_days,
        size_bytes=size_bytes,
        created_at=now,
        expires_at=expires_at,
        download_url=download_url,
        target_doc_id=target_doc_id,
        target_matched_by=target_matched_by,
        target_kb_id=target_kb_id,
        target_resolution_status=target_resolution_status,
        target_kind="note" if tracked_note is not None else ("document" if target_doc_id else None),
        target_link=registry_record["target_link"],
    )


def _resolve_note_target(settings: Settings, target: str) -> Any:
    """The note of a Silvercord note link, or None (the link of a document, or other text, goes to the document resolver)."""
    conn = dbm.connect_existing(settings.db_file, readonly=True)
    try:
        return resolve_note_link(settings, conn, target)
    finally:
        conn.close()


def _target_link(settings: Settings, target: str | None, tracked_note: Any, target_doc_id: str | None, db_file: Path) -> str | None:
    """The address of the tracked item for the bundle list: the Silvercord link of the note or the document, else the text that the person gave."""
    if not target:
        return None
    if tracked_note is not None:
        return tracked_note.link or target
    if target_doc_id:
        try:
            conn = dbm.connect_existing(db_file, readonly=True)
            try:
                token = permalinks.token_of(conn, "document", target_doc_id)
            finally:
                conn.close()
        except sqlite3.Error:
            token = None
        if token:
            origin = str(getattr(settings, "public_url", "") or "").rstrip("/")
            return permalinks.permalink_url(origin, token) if origin else permalinks.permalink_path(token)
    return target


def get_support_bundle(
    data_dir: Path | str | None,
    token: str,
    now_epoch: float | None = None,
) -> dict[str, Any] | None:
    """토큰으로 활성 번들 조회. 6시간 만료 시 파일 파기 후 None 반환."""
    now = now_epoch if now_epoch is not None else time.time()
    record = lookup_support_bundle_by_token(data_dir, token)
    if not record:
        return None

    if record["expires_at"] <= now:
        # 이미 6시간 경과 만료됨 -> 파기
        filepath = _validated_archive_path(data_dir, record)
        try:
            if filepath is not None:
                filepath.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            delete_support_bundle(data_dir, record["bundle_id"])
        except Exception:  # noqa: BLE001
            pass
        _delete_bundle_sidecar(data_dir, token)
        return None

    filepath = _validated_archive_path(data_dir, record)
    if filepath is None or not filepath.is_file():
        try:
            delete_support_bundle(data_dir, record["bundle_id"])
        except Exception:  # noqa: BLE001
            pass
        _delete_bundle_sidecar(data_dir, token)
        return None

    record["filepath"] = str(filepath)
    return record
