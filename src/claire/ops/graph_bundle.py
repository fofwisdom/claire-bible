"""Graph bundle export and import module.

This module exports graph topology snapshots without vector embeddings or secret credentials.
Each bundle contains manifest.json and clean graph_export.db with entities, relations, and sanitized document metadata.
Format v2 adds review_* tables with the resolution pipeline's decision evidence (graph_bundle_review); importers skip them.
Format v4 adds the table ``contributions``. The bundle of a shared knowledge base has only its visible content (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 13.2): see ``_shared_kb_scope``.
Format v7 adds the worldview of each unit. The import applies the firewall of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9 to the units (``_import_worldview_plan``).
Active bundles expire after 24 hours (GRAPH_BUNDLE_TTL_SECONDS).
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import secrets
import shutil
import sqlite3
import tarfile
import tempfile
import time
import uuid
from compression import zstd
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


from ..collaboration import worldview
from ..core.timefmt import parse_instant, utc_text
from ..core.config import ROOT, Settings, get_settings
from .graph_bundle_review import count_review_tables, export_review_evidence
from ..core import ids
from ..ontology.base import normalize_name
from ..ontology.bridges import BRIDGE_ORIGINS, BRIDGE_STATUSES, SUBSCRIPTION_MODES, BridgeWorldviewError, check_bridge_worldview, parse_bridge_kind
from ..ontology.inference import summary_worldview
from ..store import accounts as accounts_store
from ..store import db as dbm
from ..store import inference as tbox_inference
from ..store import kb_collab
from ..store import layer_bridges
from ..store.temporal import try_normalize_utc_instant

logger = logging.getLogger(__name__)

GRAPH_BUNDLE_TTL_SECONDS = 24 * 3600  # 86400 seconds (24 hours)
_GRAPH_BUNDLE_TOKEN_PREFIX = "gb3_"
GRAPH_BUNDLE_FORMAT_VERSION = 7  # 7: the worldview of each unit (column ``worldview`` of ``entities``, ``relations``, ``propositions``, and ``proposition_evidence``); the knowledge type of a personal knowledge base is NULL (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md). 6: cross-layer subscriptions and bridges (``kb_layer_subscriptions``, ``cross_layer_bridges``). 5: worldview metadata (``kb_metadata`` and manifest ``knowledge_type``/``effective_knowledge_type``). 4: ``contributions``. 3: ``kb_id``. 1-2: ``theme_id``.
_BUNDLE_REGISTRY_DIRNAME = ".registry"
_BUNDLE_REGISTRY_FORMAT_VERSION = 2  # 2: the key ``kb_id``. Version 1 sidecars have ``theme_id`` and stay readable.

_EXCLUDED_TABLES = frozenset({
    "embeddings",
    "oauth_clients",
    "oauth_tokens",
    "oauth_codes",
    "oauth_auth_requests",
    "oauth_pending_requests",
    "oauth_device_codes",
    "auth_sessions",
    "raw_inbox",
    "vault.db",
    "telemetry.db",
    "proposals",
    "jobs",
    "extractions",
    "refresh_queue",
    "document_snapshots",
    "purged_tombstones",
    "document_presentations",
    "entities_fts",
    "entities_fts_data",
    "entities_fts_idx",
    "entities_fts_content",
    "entities_fts_docsize",
    "entities_fts_config",
})


@dataclass(frozen=True)
class GraphBundleInfo:
    """Graph bundle metadata structure."""

    bundle_id: str
    token: str
    filename: str
    filepath: Path
    kb_id: int
    entities_count: int
    relations_count: int
    documents_count: int
    size_bytes: int
    created_at: float
    expires_at: float
    download_url: str
    review: dict[str, Any] = field(default_factory=dict)
    shared: bool = False
    contributions_count: int = 0
    bundle_version: int = GRAPH_BUNDLE_FORMAT_VERSION
    knowledge_type: str | None = None
    effective_knowledge_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert bundle info to a dictionary."""
        return {
            "bundle_id": self.bundle_id,
            "download_url": self.download_url,
            "token": self.token,
            "filename": self.filename,
            "filepath": str(self.filepath),
            "kb_id": self.kb_id,
            "entities_count": self.entities_count,
            "relations_count": self.relations_count,
            "documents_count": self.documents_count,
            "size_bytes": self.size_bytes,
            "created_at": utc_text(self.created_at),
            "expires_at": utc_text(self.expires_at),
            "review": dict(self.review),
            "shared": self.shared,
            "contributions_count": self.contributions_count,
            "bundle_version": self.bundle_version,
            "knowledge_type": self.knowledge_type,
            "effective_knowledge_type": self.effective_knowledge_type,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "GraphBundleInfo":
        """Restore graph bundle info from dictionary."""

        return cls(
            bundle_id=str(value["bundle_id"]),
            token=str(value["token"]),
            filename=str(value["filename"]),
            filepath=Path(str(value.get("filepath") or "")),
            kb_id=int(value.get("kb_id", 0)),
            entities_count=int(value.get("entities_count", 0)),
            relations_count=int(value.get("relations_count", 0)),
            documents_count=int(value.get("documents_count", 0)),
            size_bytes=int(value["size_bytes"]),
            created_at=parse_instant(value["created_at"]),
            expires_at=parse_instant(value["expires_at"]),
            download_url=str(value["download_url"]),
            review=dict(value.get("review") or {}),
            shared=bool(value.get("shared", False)),
            contributions_count=int(value.get("contributions_count", 0)),
            bundle_version=int(value.get("bundle_version", GRAPH_BUNDLE_FORMAT_VERSION)),
            knowledge_type=value.get("knowledge_type"),
            effective_knowledge_type=value.get("effective_knowledge_type"),
        )


def get_graph_bundles_dir(data_dir: Path | str | None = None) -> Path:
    """Return the directory path for graph bundles."""
    if data_dir is None:
        data_dir = get_settings().data_dir
    p = Path(data_dir) / "graph_bundles"
    p.mkdir(parents=True, mode=0o700, exist_ok=True)
    return p


def _bundle_registry_path(data_dir: Path | str | None) -> Path:
    """Return the registry directory path."""
    return get_graph_bundles_dir(data_dir) / _BUNDLE_REGISTRY_DIRNAME


def _bundle_token_digest(token: str) -> str:
    """Compute SHA-256 digest of token string."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _bundle_sidecar_path(data_dir: Path | str | None, token: str) -> Path:
    """Return the sidecar json path for the token."""
    return _bundle_registry_path(data_dir) / f"{_bundle_token_digest(token)}.json"


def _validated_archive_path(data_dir: Path | str | None, record: dict[str, Any]) -> Path | None:
    """Verify that the archive file exists directly in graph_bundles directory."""
    filename = str(record.get("filename") or "")
    filepath = str(record.get("filepath") or "")
    if not filename or not filepath or Path(filename).name != filename:
        return None
    bundles_dir = get_graph_bundles_dir(data_dir).resolve(strict=False)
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
    """Write sidecar metadata atomically to registry."""
    registry_dir = _bundle_registry_path(data_dir)
    registry_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    registry_dir.chmod(0o700)
    sidecar_path = _bundle_sidecar_path(data_dir, token)
    payload = {
        "registry_format_version": _BUNDLE_REGISTRY_FORMAT_VERSION,
        "token_sha256": _bundle_token_digest(token),
        **record,
        # The owner copies the token address from the list at each time, thus the sidecar (mode 0600) keeps the token.
        "token": token,
    }
    descriptor, tmp_name = tempfile.mkstemp(prefix=".graph-bundle-", dir=registry_dir)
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
    """Read and validate bundle sidecar metadata."""
    sidecar_path = _bundle_sidecar_path(data_dir, token)
    if not sidecar_path.is_file():
        return None
    try:
        raw = json.loads(sidecar_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        registry_version = raw.get("registry_format_version")
        if registry_version not in (1, _BUNDLE_REGISTRY_FORMAT_VERSION):
            return None
        if registry_version == 1 and "theme_id" in raw:
            raw["kb_id"] = raw.pop("theme_id")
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
                "kb_id",
                "entities_count",
                "relations_count",
                "documents_count",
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


def _delete_bundle_sidecar(data_dir: Path | str | None, token: str) -> None:
    """Delete sidecar metadata file."""
    try:
        _bundle_sidecar_path(data_dir, token).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Failed to delete graph bundle sidecar: %s", type(exc).__name__)


def _add_tar_bytes(tar: tarfile.TarFile, arcname: str, data: bytes) -> None:
    """Add memory bytes to tar archive."""
    ti = tarfile.TarInfo(name=arcname)
    ti.size = len(data)
    ti.mtime = int(time.time())
    ti.mode = 0o644
    tar.addfile(ti, io.BytesIO(data))


def lookup_graph_bundle_by_token(
    data_dir: Path | str | None,
    token: str,
) -> dict[str, Any] | None:
    """Find graph bundle metadata by download token."""
    if not isinstance(token, str) or not token.startswith(_GRAPH_BUNDLE_TOKEN_PREFIX):
        return None
    return _read_bundle_sidecar(data_dir, token)


def get_graph_bundle(
    data_dir: Path | str | None,
    token: str,
    now_epoch: float | None = None,
) -> dict[str, Any] | None:
    """Get active graph bundle by token. Delete and return None if expired."""
    now = now_epoch if now_epoch is not None else time.time()
    record = lookup_graph_bundle_by_token(data_dir, token)
    if not record:
        return None

    if record["expires_at"] <= now:
        filepath = _validated_archive_path(data_dir, record)
        if filepath is not None:
            filepath.unlink(missing_ok=True)
        _delete_bundle_sidecar(data_dir, token)
        return None

    filepath = _validated_archive_path(data_dir, record)
    if filepath is None or not filepath.is_file():
        _delete_bundle_sidecar(data_dir, token)
        return None

    record["filepath"] = str(filepath)
    return record


def list_active_graph_bundles(
    data_dir: Path | str | None,
    now_epoch: float | None = None,
) -> list[dict[str, Any]]:
    """List all active graph bundles."""
    registry_dir = _bundle_registry_path(data_dir)
    if not registry_dir.is_dir():
        return []
    now = now_epoch if now_epoch is not None else time.time()
    active_bundles: list[dict[str, Any]] = []

    for sidecar in registry_dir.glob("*.json"):
        try:
            raw = json.loads(sidecar.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            expires_at = raw.get("expires_at")
            if not isinstance(expires_at, (int, float)) or expires_at <= now:
                continue
            archive_path = _validated_archive_path(data_dir, raw)
            if archive_path is None or not archive_path.is_file():
                continue
            active_bundles.append(raw)
        except Exception:
            continue

    active_bundles.sort(key=lambda item: float(item.get("created_at") or 0.0), reverse=True)
    return active_bundles


def _record_account_id(record: dict[str, Any]) -> int:
    """Return the owner account of a registry record. Records without owner come from the admin era."""
    raw = record.get("account_id")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return dbm.ADMIN_ACCOUNT_ID


def graph_bundle_download_url(public_url: str, token: str) -> str:
    """Token address of a graph bundle."""
    return f"{public_url.rstrip('/')}/support/graph-bundle/{token}"


def _public_bundle_record(record: dict[str, Any], public_url: str | None) -> dict[str, Any]:
    """Registry record without token digest or file path. With ``public_url`` (the list for the owner) it has the token address ``download_url``; a sidecar from before the token was kept has no address."""
    token = record.get("token")
    return {
        "download_url": graph_bundle_download_url(public_url, token) if public_url is not None and isinstance(token, str) and token else None,
        "bundle_id": record.get("bundle_id"),
        "filename": record.get("filename"),
        "kb_id": record.get("kb_id"),
        "entities_count": record.get("entities_count"),
        "relations_count": record.get("relations_count"),
        "documents_count": record.get("documents_count"),
        "size_bytes": record.get("size_bytes"),
        "created_at": utc_text(float(record.get("created_at") or 0.0)),
        "expires_at": utc_text(float(record.get("expires_at") or 0.0)),
    }


def list_account_graph_bundles(
    data_dir: Path | str | None,
    account_id: int,
    *,
    public_url: str,
    now_epoch: float | None = None,
) -> list[dict[str, Any]]:
    """List active graph bundles of one account, each with its token address for the owner. The result has no file path."""
    return [
        _public_bundle_record(r, public_url)
        for r in list_active_graph_bundles(data_dir, now_epoch=now_epoch)
        if _record_account_id(r) == int(account_id)
    ]


def list_all_graph_bundles(
    data_dir: Path | str | None,
    *,
    public_url: str,
    now_epoch: float | None = None,
) -> list[dict[str, Any]]:
    """List all active graph bundles across accounts, each with its token address for the administrator. The result has no file path."""
    return [
        _public_bundle_record(r, public_url)
        for r in list_active_graph_bundles(data_dir, now_epoch=now_epoch)
    ]


def _find_sidecar(
    data_dir: Path | str | None,
    bundle_id: str,
    *,
    account_id: int | None = None,
) -> tuple[Path, dict[str, Any]] | None:
    registry_dir = _bundle_registry_path(data_dir)
    if not registry_dir.is_dir():
        return None
    for sidecar in registry_dir.glob("*.json"):
        try:
            raw = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict) or raw.get("bundle_id") != bundle_id:
            continue
        if account_id is not None and _record_account_id(raw) != int(account_id):
            return None
        return sidecar, raw
    return None


def _remove_bundle_files(data_dir: Path | str | None, found: tuple[Path, dict[str, Any]] | None) -> bool:
    if found is None:
        return False
    sidecar, raw = found
    path = _validated_archive_path(data_dir, raw)
    if path is not None:
        path.unlink(missing_ok=True)
    sidecar.unlink(missing_ok=True)
    return True


def delete_account_graph_bundle(
    data_dir: Path | str | None,
    account_id: int,
    bundle_id: str,
) -> bool:
    """Delete one bundle of the account (archive and registry). Return False when the account has no such bundle."""
    return _remove_bundle_files(data_dir, _find_sidecar(data_dir, bundle_id, account_id=account_id))


def delete_graph_bundle(
    data_dir: Path | str | None,
    bundle_id: str,
) -> bool:
    """Delete any active graph bundle by ID (archive and registry), for the server administrator."""
    return _remove_bundle_files(data_dir, _find_sidecar(data_dir, bundle_id))


def purge_expired_graph_bundles(
    data_dir: Path | str | None,
    now_epoch: float | None = None,
) -> int:
    """Delete all expired graph bundles and orphan files."""
    now = now_epoch if now_epoch is not None else time.time()
    purged_count = 0
    registry_dir = _bundle_registry_path(data_dir)
    cutoff = now - GRAPH_BUNDLE_TTL_SECONDS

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
            except Exception as exc:
                logger.warning("Failed to clean graph bundle sidecar %s: %s", sidecar, exc)

    bundles_dir = get_graph_bundles_dir(data_dir)
    if bundles_dir.is_dir():
        for item in bundles_dir.glob("graph_bundle_*.tar.zst"):
            try:
                st = item.stat()
                if st.st_mtime <= cutoff:
                    item.unlink(missing_ok=True)
                    purged_count += 1
            except Exception as exc:
                logger.warning("Failed to clean graph bundle file %s: %s", item, exc)

    return purged_count


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    """Return column names for ``table_name`` in ``conn``."""
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _shared_kb_scope(source_conn: sqlite3.Connection, kb_id: int) -> tuple[set[str], list[dict[str, Any]]] | None:
    """The visible content of a shared knowledge base, or None when ``kb_id`` is not a shared knowledge base.

    The design gives the data bundle of a shared knowledge base to its moderators and the admin (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 13.2). The bundle has the content that each reader sees: a document is in the bundle when it is not hidden and its contribution is ``visible`` (the rule of a fork, Section 9.8). Thus pending, hidden, failed, and removed copies are not in the bundle. Return the IDs of these documents and their contributions.
    """
    tables = {r[0] for r in source_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "knowledge_bases" not in tables or "kb_contributions" not in tables:
        return None
    row = source_conn.execute("SELECT is_personal, account_id FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if row is None or int(row[0] or 0) or row[1] is not None:
        return None
    document_ids: set[str] = set()
    visible: list[dict[str, Any]] = []
    for contribution in kb_collab.list_contributions(source_conn, int(kb_id), state="visible"):
        document_id = contribution["document_id"]
        if not document_id or source_conn.execute("SELECT 1 FROM documents WHERE id=? AND kb_id=? AND hidden=0", (document_id, int(kb_id))).fetchone() is None:
            continue
        document_ids.add(str(document_id))
        visible.append(contribution)
    return document_ids, visible


def _parse_json_list(raw: Any) -> list[str]:
    """Parse a JSON list of non-empty strings with safe fallback."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    return [str(item) for item in parsed if isinstance(item, str) and item] if isinstance(parsed, list) else []


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    """Parse a JSON object with safe fallback."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def _visible_sources(raw: Any, document_ids: set[str]) -> list[str]:
    """The source documents of an entity or a relation that are in the bundle."""
    try:
        sources = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(d) for d in sources if str(d) in document_ids] if isinstance(sources, list) else []


def _contribution_rows(source_conn: sqlite3.Connection, contributions: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """The rows of the table ``contributions``: the public data of each contribution, as in the contribution list for each reader.

    The credit is the public number of the account; NULL for a deleted account and for a contributor of another server (its actor is in ``remote_credit``). The bundle has no internal account ID, no reason of a decision, no reviewer, and no source document of a personal knowledge base.
    """
    numbers: dict[int, str | None] = {}
    rows: list[tuple[Any, ...]] = []
    for c in contributions:
        account_id = c["contributor_account_id"]
        if account_id is not None and int(account_id) not in numbers:
            try:
                numbers[int(account_id)] = ids.format_public_id(accounts_store.AccountStore(source_conn).get(int(account_id)).public_id)
            except accounts_store.AccountNotFound:
                numbers[int(account_id)] = None
        rows.append((
            ids.format_public_id(int(c["public_id"])),
            str(c["document_id"]),
            c["origin"],
            None if account_id is None else numbers[int(account_id)],
            c["remote_credit_iri"],
            c["remote_source_iri"],
            c["remote_source_kb_iri"],
            c["approved_at"],
            c["contributed_at"],
            c["revised_at"],
        ))
    return rows


def _read_source_kb_metadata(source_conn: sqlite3.Connection, kb_id: int) -> tuple[int, worldview.Worldview | None]:
    """The metadata of the source knowledge base for ``kb_metadata`` and the manifest: ``(is_personal, knowledge_type)``. ``knowledge_type`` is None for a personal knowledge base: it has no knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U1). ``LookupError`` when the knowledge base is not in the source database."""
    row = source_conn.execute("SELECT is_personal FROM knowledge_bases WHERE id=?", (int(kb_id),)).fetchone()
    if row is None:
        raise LookupError(f"knowledge base {kb_id} not found in the source database")
    return int(row[0] or 0), worldview.kb_knowledge_type(source_conn, int(kb_id))


def create_graph_bundle(
    settings: Settings | Any | None = None,
    kb_id: int | str = 0,
    request_context: dict[str, Any] | None = None,
    output_path: str | Path | None = None,
    now_epoch: float | None = None,
    account_id: int | None = None,
) -> GraphBundleInfo:
    """Create a compressed graph data bundle with entities, relations, and documents.

    ``account_id`` records the owner account in the registry. When it is None, the owner of the theme is used.
    For a shared knowledge base the bundle has only its visible content and the table ``contributions`` (``_shared_kb_scope``).
    """
    s = settings or get_settings()
    data_dir = getattr(s, "data_dir", Path("data"))
    now = now_epoch if now_epoch is not None else time.time()
    expires_at = now + GRAPH_BUNDLE_TTL_SECONDS

    # Purge expired bundles first
    purge_expired_graph_bundles(data_dir, now_epoch=now)

    try:
        resolved_kb_id = int(kb_id)
    except (ValueError, TypeError):
        resolved_kb_id = 0

    # Resolve unified source database path; legacy knowledge_bases.db_path values can point to retired per-theme files.
    raw_db_file = getattr(s, "db_file", None)
    db_file: Path | None = Path(raw_db_file) if raw_db_file is not None else None
    try:
        from ..store.knowledge_base import KnowledgeBaseNotFound, get_kb_manager

        tm = get_kb_manager(s)
        kb_ref_str = str(kb_id).strip() if kb_id is not None else ""
        if kb_ref_str:
            try:
                theme_info = tm.get_kb_by_reference(kb_ref_str)
            except KnowledgeBaseNotFound:
                theme_info = tm.get_kb(resolved_kb_id if kb_ref_str.isdigit() else kb_id)
        else:
            theme_info = tm.get_kb(0)
        resolved_kb_id = int(theme_info.id)
        if db_file is None and getattr(theme_info, "db_path", ""):
            db_file = Path(theme_info.db_path)
        if account_id is None:
            account_id = getattr(theme_info, "account_id", None)
    except Exception as exc:
        logger.warning("Theme lookup failed for %s (%s). Fall back to settings.db_file.", kb_id, exc)

    if db_file is None:
        db_file = Path(getattr(s, "db_path", "data/claire.db"))

    if not db_file.is_absolute():
        db_file = ROOT / db_file

    if not db_file.is_file():
        raise FileNotFoundError(f"Source database file not found at {db_file}")

    # Open source database in read-only non-blocking mode
    source_uri = db_file.resolve().as_uri() + "?mode=ro"
    source_conn = sqlite3.connect(source_uri, uri=True, timeout=5.0)
    source_conn.row_factory = sqlite3.Row
    source_conn.execute("PRAGMA query_only=ON;")
    source_conn.execute("PRAGMA busy_timeout=5000;")

    # Generate bundle identifiers
    ts_str = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%d_%H%M%S")
    rand_hex = secrets.token_hex(4)
    bundle_id = f"gb_{ts_str}_{rand_hex}"
    filename = f"graph_bundle_{bundle_id}.tar.zst"
    bundles_dir = get_graph_bundles_dir(data_dir)
    archive_path = bundles_dir / filename

    entities_count = 0
    relations_count = 0
    documents_count = 0
    entity_ids: set[str] = set()
    document_ids: set[str] = set()
    shared_scope = _shared_kb_scope(source_conn, resolved_kb_id)
    visible_ids: set[str] = shared_scope[0] if shared_scope is not None else set()
    contribution_rows = _contribution_rows(source_conn, shared_scope[1]) if shared_scope is not None else []
    kb_is_personal, kb_knowledge_type = _read_source_kb_metadata(source_conn, resolved_kb_id)
    # Format 7: ``effective_knowledge_type`` is the knowledge type of a shared knowledge base, and NULL for a personal knowledge base, as ``knowledge_type``.
    kb_effective_wv = kb_knowledge_type

    with tempfile.TemporaryDirectory() as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        export_db_path = tmp_dir / "graph_export.db"

        # Create export SQLite database
        export_conn = sqlite3.connect(str(export_db_path))
        export_conn.row_factory = sqlite3.Row

        # Create export schema
        export_conn.execute(
            """
            CREATE TABLE entities (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                name TEXT NOT NULL,
                norm_name TEXT,
                aliases TEXT,
                props TEXT,
                observations TEXT,
                sources TEXT,
                provisional INTEGER DEFAULT 0,
                created_at REAL,
                updated_at REAL,
                worldview TEXT
            );
            """
        )
        export_conn.execute(
            """
            CREATE TABLE relations (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                source_id TEXT NOT NULL,
                target_id TEXT NOT NULL,
                confidence REAL DEFAULT 1.0,
                props TEXT,
                sources TEXT,
                provisional INTEGER DEFAULT 0,
                created_at REAL,
                origin TEXT NOT NULL DEFAULT 'asserted',
                rule_id TEXT,
                valid_from TEXT,
                valid_to TEXT,
                recorded_at REAL,
                worldview TEXT
            );
            """
        )
        export_conn.execute(
            """
            CREATE TABLE documents (
                id TEXT PRIMARY KEY,
                title TEXT,
                url TEXT,
                source_type TEXT,
                created_at REAL
            );
            """
        )

        # Create indices
        export_conn.execute("CREATE INDEX IF NOT EXISTS idx_entities_id_type_name ON entities(id, type, name);")
        export_conn.execute("CREATE INDEX IF NOT EXISTS idx_entities_type ON entities(type);")
        export_conn.execute("CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(name);")

        export_conn.execute("CREATE INDEX IF NOT EXISTS idx_relations_id_src_tgt_type ON relations(id, source_id, target_id, type);")
        export_conn.execute("CREATE INDEX IF NOT EXISTS idx_relations_src ON relations(source_id);")
        export_conn.execute("CREATE INDEX IF NOT EXISTS idx_relations_tgt ON relations(target_id);")
        export_conn.execute("CREATE INDEX IF NOT EXISTS idx_relations_type ON relations(type);")

        export_conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_id ON documents(id);")
        # Format 4: the public data of the contributions of a shared knowledge base. Empty for each other knowledge base.
        export_conn.execute(
            """
            CREATE TABLE contributions (
                number TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                origin TEXT NOT NULL,
                contributor_account TEXT,
                remote_credit TEXT,
                remote_source TEXT,
                remote_source_kb TEXT,
                approved_at REAL,
                contributed_at REAL,
                revised_at REAL
            );
            """
        )
        export_conn.execute(
            """
            CREATE TABLE kb_metadata (
                kb_id INTEGER PRIMARY KEY,
                is_personal INTEGER NOT NULL,
                knowledge_type TEXT,
                effective_knowledge_type TEXT
            );
            """
        )
        export_conn.execute(
            "INSERT INTO kb_metadata (kb_id, is_personal, knowledge_type, effective_knowledge_type) VALUES (?, ?, ?, ?)",
            (resolved_kb_id, kb_is_personal, kb_knowledge_type, kb_effective_wv),
        )

        # Discover tables in source database
        source_tables = {
            r[0] for r in source_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        exported_ent_obs: dict[str, set[str]] = {}
        exported_rel_triples: set[tuple[str, str, str]] = set()
        superseded_rel_triples: set[tuple[str, str, str]] = set()
        has_prop_table = "propositions" in source_tables
        has_ev_table = has_prop_table and ("proposition_evidence" in source_tables)
        ev_by_prop: dict[str, list[sqlite3.Row]] = {}
        if has_ev_table:
            ev_cols = _table_columns(source_conn, "proposition_evidence")
            ev_has_kb = "kb_id" in ev_cols
            ev_query = "SELECT proposition_id, document_id, extraction_id, quote, span_start, span_end, recorded_at, " + ("worldview" if "worldview" in ev_cols else "NULL AS worldview") + " FROM proposition_evidence" + (" WHERE kb_id = ?" if ev_has_kb else "") + " ORDER BY id ASC"
            ev_params = (resolved_kb_id,) if ev_has_kb else ()
            for er in source_conn.execute(ev_query, ev_params):
                ev_by_prop.setdefault(str(er["proposition_id"]), []).append(er)

        active_obs_vis: dict[tuple[str, str], tuple[bool, bool]] = {}
        all_obs_vis: dict[tuple[str, str], tuple[bool, bool]] = {}
        if shared_scope is not None and has_prop_table:
            obs_prop_cols = _table_columns(source_conn, "propositions")
            obs_has_kb = "kb_id" in obs_prop_cols
            obs_has_sup = "superseded_at" in obs_prop_cols
            obs_q = "SELECT id, subject_entity_id, literal_text" + (", superseded_at" if obs_has_sup else "") + " FROM propositions WHERE predicate = 'observation'" + (" AND kb_id = ?" if obs_has_kb else "")
            obs_p = (resolved_kb_id,) if obs_has_kb else ()
            for op in source_conn.execute(obs_q, obs_p):
                lit_norm = str(op["literal_text"] or "").strip()
                if not lit_norm:
                    continue
                okey = (str(op["subject_entity_id"]), lit_norm)
                op_ev = ev_by_prop.get(str(op["id"]), [])
                has_any_ev = len(op_ev) > 0
                has_vis_ev = any(e["document_id"] is not None and str(e["document_id"]) in visible_ids for e in op_ev)
                prev_all = all_obs_vis.get(okey, (False, False))
                all_obs_vis[okey] = (prev_all[0] or has_vis_ev, prev_all[1] or has_any_ev)
                if not obs_has_sup or op["superseded_at"] is None:
                    prev_act = active_obs_vis.get(okey, (False, False))
                    active_obs_vis[okey] = (prev_act[0] or has_vis_ev, prev_act[1] or has_any_ev)

        prov_cache: list[Any] = []

        def _is_hidden_only_by_provenance(eid: str, obs_norm: str, kept_docs: list[str], all_docs: list[str]) -> bool:
            if "extractions" not in source_tables:
                return False
            if not prov_cache:
                from ..extract.decision import Provenance

                prov_cache.append(Provenance(source_conn, resolved_kb_id))
            prov = prov_cache[0]
            for d in kept_docs:
                given = prov.given(d)
                if given is not None and eid in given and obs_norm in given[eid][0]:
                    return False
            for d in all_docs:
                if d in visible_ids:
                    continue
                given = prov.given(d)
                if given is not None and eid in given and obs_norm in given[eid][0]:
                    return True
            return False

        # Export entities
        if "entities" in source_tables:
            src_cols = _table_columns(source_conn, "entities")
            has_norm = "norm_name" in src_cols
            has_theme = "kb_id" in src_cols
            query = "SELECT * FROM entities WHERE kb_id = ?" if has_theme else "SELECT * FROM entities"
            params = (resolved_kb_id,) if has_theme else ()
            rows_ent = []
            for r in source_conn.execute(query, params):
                eid = str(r["id"])
                entity_sources = r["sources"] if "sources" in src_cols else None
                all_ent_sources = _parse_json_list(entity_sources)
                kept: list[str] = []
                if shared_scope is not None:
                    # An entity of a shared knowledge base is in the bundle when one of its source documents is in it. Its sources keep only those documents.
                    kept = _visible_sources(entity_sources, visible_ids)
                    if not kept:
                        continue
                    entity_sources = json.dumps(kept)
                raw_obs = r["observations"] if "observations" in src_cols else None
                obs_set: set[str] = set()
                if isinstance(raw_obs, str) and raw_obs.strip():
                    try:
                        parsed_obs = json.loads(raw_obs)
                        if isinstance(parsed_obs, list):
                            if shared_scope is not None:
                                kept_obs: list[str] = []
                                for item in parsed_obs:
                                    if not isinstance(item, str) or not item.strip():
                                        continue
                                    obs_norm = item.strip()
                                    vis_info = active_obs_vis.get((eid, obs_norm)) or all_obs_vis.get((eid, obs_norm))
                                    if vis_info is not None:
                                        has_vis_ev, has_any_ev = vis_info
                                        if has_any_ev and not has_vis_ev:
                                            continue
                                        if not has_any_ev and _is_hidden_only_by_provenance(eid, obs_norm, kept, all_ent_sources):
                                            continue
                                    elif _is_hidden_only_by_provenance(eid, obs_norm, kept, all_ent_sources):
                                        continue
                                    kept_obs.append(item)
                                raw_obs = json.dumps(kept_obs, ensure_ascii=False)
                                obs_set = {item.strip() for item in kept_obs if item.strip()}
                            else:
                                obs_set = {item.strip() for item in parsed_obs if isinstance(item, str) and item.strip()}
                    except (TypeError, ValueError):
                        obs_set = set()
                exported_ent_obs[eid] = obs_set
                rows_ent.append((
                    r["id"],
                    r["type"],
                    r["name"],
                    r["norm_name"] if has_norm else r["name"],
                    r["aliases"] if "aliases" in src_cols else None,
                    r["props"] if "props" in src_cols else None,
                    raw_obs,
                    entity_sources,
                    r["provisional"] if "provisional" in src_cols else 0,
                    r["created_at"] if "created_at" in src_cols else 0.0,
                    r["updated_at"] if "updated_at" in src_cols else 0.0,
                    r["worldview"] if "worldview" in src_cols else None,
                ))
            export_conn.executemany(
                """
                INSERT INTO entities (
                    id, type, name, norm_name, aliases, props, observations, sources, provisional, created_at, updated_at, worldview
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_ent,
            )
            entities_count = len(rows_ent)
            entity_ids = {row[0] for row in rows_ent}

        # Export relations (active only: never serialize superseded_at IS NOT NULL edges as active)
        if "relations" in source_tables:
            src_cols = _table_columns(source_conn, "relations")
            has_theme = "kb_id" in src_cols
            has_superseded = "superseded_at" in src_cols
            if has_superseded:
                sup_q = "SELECT source_id, type, target_id FROM relations WHERE " + ("kb_id = ? AND superseded_at IS NOT NULL" if has_theme else "superseded_at IS NOT NULL")
                sup_p = (resolved_kb_id,) if has_theme else ()
                superseded_rel_triples = {(str(sr["source_id"]), str(sr["type"]), str(sr["target_id"])) for sr in source_conn.execute(sup_q, sup_p)}
            rel_conds: list[str] = []
            rel_params: list[Any] = []
            if has_theme:
                rel_conds.append("kb_id = ?")
                rel_params.append(resolved_kb_id)
            if has_superseded:
                rel_conds.append("superseded_at IS NULL")
            query = "SELECT * FROM relations" + (" WHERE " + " AND ".join(rel_conds) if rel_conds else "")
            params = tuple(rel_params)
            rows_rel = []
            for r in source_conn.execute(query, params):
                relation_sources = r["sources"] if "sources" in src_cols else None
                if shared_scope is not None:
                    # A relation of a shared knowledge base is in the bundle when its two entities and one of its source documents are in it.
                    kept = _visible_sources(relation_sources, visible_ids)
                    if not kept or r["source_id"] not in entity_ids or r["target_id"] not in entity_ids:
                        continue
                    relation_sources = json.dumps(kept)
                rel_origin = str(r["origin"]) if ("origin" in src_cols and r["origin"] in dbm.PROPOSITION_ORIGINS) else "asserted"
                rel_rule_id = r["rule_id"] if ("rule_id" in src_cols and rel_origin == "rule_inferred") else None
                rel_vf = try_normalize_utc_instant(r["valid_from"]) if "valid_from" in src_cols else None
                rel_vt = try_normalize_utc_instant(r["valid_to"]) if "valid_to" in src_cols else None
                if rel_vf is not None and rel_vt is not None and rel_vf > rel_vt:
                    rel_vf, rel_vt = None, None
                created_val = r["created_at"] if "created_at" in src_cols else 0.0
                rel_rec_at = r["recorded_at"] if ("recorded_at" in src_cols and r["recorded_at"] is not None) else created_val
                rows_rel.append((
                    r["id"],
                    r["type"],
                    r["source_id"],
                    r["target_id"],
                    r["confidence"] if "confidence" in src_cols else 1.0,
                    r["props"] if "props" in src_cols else None,
                    relation_sources,
                    r["provisional"] if "provisional" in src_cols else 0,
                    created_val,
                    rel_origin,
                    rel_rule_id,
                    rel_vf,
                    rel_vt,
                    rel_rec_at,
                    r["worldview"] if "worldview" in src_cols else None,
                ))
            export_conn.executemany(
                """
                INSERT INTO relations (
                    id, type, source_id, target_id, confidence, props, sources, provisional, created_at, origin, rule_id, valid_from, valid_to, recorded_at, worldview
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows_rel,
            )
            relations_count = len(rows_rel)
            exported_rel_triples = {(str(row[2]), str(row[1]), str(row[3])) for row in rows_rel}
            superseded_rel_triples -= exported_rel_triples

        # Export sanitized documents metadata (no raw_text)
        if "documents" in source_tables:
            src_cols = _table_columns(source_conn, "documents")
            has_created = "created_at" in src_cols
            has_fetched = "fetched_at" in src_cols
            has_theme = "kb_id" in src_cols
            query = "SELECT * FROM documents WHERE kb_id = ?" if has_theme else "SELECT * FROM documents"
            params = (resolved_kb_id,) if has_theme else ()
            rows_doc = []
            for r in source_conn.execute(query, params):
                if shared_scope is not None and str(r["id"]) not in visible_ids:
                    continue
                created_val = 0.0
                if has_created and r["created_at"] is not None:
                    try:
                        created_val = float(r["created_at"])
                    except (ValueError, TypeError):
                        created_val = 0.0
                elif has_fetched and r["fetched_at"] is not None:
                    try:
                        created_val = float(r["fetched_at"])
                    except (ValueError, TypeError):
                        created_val = 0.0

                rows_doc.append((
                    r["id"],
                    r["title"] if "title" in src_cols else "",
                    r["url"] if "url" in src_cols else "",
                    r["source_type"] if "source_type" in src_cols else "",
                    created_val,
                ))
            export_conn.executemany(
                """
                INSERT INTO documents (
                    id, title, url, source_type, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                rows_doc,
            )
            documents_count = len(rows_doc)
            document_ids = {row[0] for row in rows_doc}

        export_conn.executemany("INSERT INTO contributions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", contribution_rows)

        # Export active KB-scoped v66 propositions and matching proposition_evidence when present in source DB
        if "propositions" in source_tables:
            export_conn.execute(
                """
                CREATE TABLE propositions (
                    id TEXT PRIMARY KEY,
                    subject_entity_id TEXT NOT NULL,
                    predicate TEXT NOT NULL,
                    object_entity_id TEXT,
                    literal_text TEXT,
                    origin TEXT NOT NULL,
                    rule_id TEXT,
                    provisional INTEGER NOT NULL DEFAULT 0,
                    confidence REAL NOT NULL DEFAULT 1.0,
                    valid_from TEXT,
                    valid_to TEXT,
                    recorded_at REAL NOT NULL,
                    contradiction_group_id TEXT,
                    worldview TEXT
                );
                """
            )
            export_conn.execute("CREATE INDEX IF NOT EXISTS idx_propositions_subj ON propositions(subject_entity_id);")
            export_conn.execute("CREATE INDEX IF NOT EXISTS idx_propositions_obj ON propositions(object_entity_id);")

            if has_ev_table:
                export_conn.execute(
                    """
                    CREATE TABLE proposition_evidence (
                        proposition_id TEXT NOT NULL,
                        document_id TEXT,
                        extraction_id INTEGER,
                        quote TEXT,
                        span_start INTEGER,
                        span_end INTEGER,
                        recorded_at REAL NOT NULL,
                        worldview TEXT
                    );
                    """
                )
                export_conn.execute("CREATE INDEX IF NOT EXISTS idx_proposition_evidence_prop ON proposition_evidence(proposition_id);")

            prop_cols = _table_columns(source_conn, "propositions")
            prop_has_kb = "kb_id" in prop_cols
            prop_has_sup = "superseded_at" in prop_cols
            prop_conds: list[str] = []
            prop_params: list[Any] = []
            if prop_has_kb:
                prop_conds.append("kb_id = ?")
                prop_params.append(resolved_kb_id)
            if prop_has_sup:
                prop_conds.append("superseded_at IS NULL")
            prop_query = "SELECT * FROM propositions" + (" WHERE " + " AND ".join(prop_conds) if prop_conds else "") + " ORDER BY recorded_at ASC, id ASC"

            rows_prop: list[tuple[Any, ...]] = []
            rows_ev: list[tuple[Any, ...]] = []
            exported_rel_props_by_triple: dict[tuple[str, str, str], list[tuple[str, str | None, str | None, str | None, str | None]]] = {}
            source_rel_triples_with_props: set[tuple[str, str, str]] = set()
            pending_prop_entries: list[dict[str, Any]] = []
            for p in source_conn.execute(prop_query, tuple(prop_params)):
                pid = str(p["id"])
                subj = str(p["subject_entity_id"])
                pred = str(p["predicate"])
                obj = str(p["object_entity_id"]) if p["object_entity_id"] is not None else None
                if pred != "observation" and obj is not None:
                    source_rel_triples_with_props.add((subj, pred, obj))
                if subj not in entity_ids or (obj is not None and obj not in entity_ids):
                    continue
                if pred != "observation" and obj is not None:
                    triple = (subj, pred, obj)
                    if triple in superseded_rel_triples:
                        continue
                    if shared_scope is not None and triple not in exported_rel_triples:
                        continue
                all_ev = ev_by_prop.get(pid, [])
                if shared_scope is not None:
                    kept_ev = [e for e in all_ev if e["document_id"] is not None and str(e["document_id"]) in document_ids]
                    if all_ev and not kept_ev:
                        continue
                    if pred == "observation" and not all_ev and str(p["literal_text"] or "").strip() not in exported_ent_obs.get(subj, set()):
                        continue
                else:
                    kept_ev = [e for e in all_ev if e["document_id"] is None or str(e["document_id"]) in document_ids]
                p_origin = str(p["origin"]) if ("origin" in prop_cols and p["origin"] in dbm.PROPOSITION_ORIGINS) else "asserted"
                p_rule_id = p["rule_id"] if ("rule_id" in prop_cols and p_origin == "rule_inferred") else None
                p_vf = try_normalize_utc_instant(p["valid_from"]) if "valid_from" in prop_cols else None
                p_vt = try_normalize_utc_instant(p["valid_to"]) if "valid_to" in prop_cols else None
                if p_vf is not None and p_vt is not None and p_vf > p_vt:
                    p_vf, p_vt = None, None
                # The worldview of a proposition with evidence rows is the summary of the rows in the bundle (U7, ``dbm.sync_proposition_worldview``); a ``rule_inferred`` proposition and a proposition without such rows keep their own value.
                p_wv = p["worldview"] if "worldview" in prop_cols else None
                if kept_ev and p_origin != "rule_inferred":
                    p_wv = summary_worldview(e["worldview"] for e in kept_ev)
                is_rel = pred != "observation" and obj is not None
                pending_prop_entries.append({
                    "id": pid,
                    "is_rel": is_rel,
                    "subj": subj,
                    "pred": pred,
                    "obj": obj,
                    "origin": p_origin,
                    "rule_id": str(p_rule_id) if p_rule_id is not None else None,
                    "vf": p_vf,
                    "vt": p_vt,
                    "wv": p_wv,
                    "prop_dict": {
                        "id": pid,
                        "kb_id": resolved_kb_id,
                        "subject_entity_id": subj,
                        "predicate": pred,
                        "object_entity_id": obj,
                        "origin": p_origin,
                        "rule_id": p_rule_id,
                        "valid_from": p_vf,
                        "valid_to": p_vt,
                    },
                    "row": (
                        pid,
                        subj,
                        pred,
                        obj,
                        p["literal_text"] if "literal_text" in prop_cols else None,
                        p_origin,
                        p_rule_id,
                        p["provisional"] if "provisional" in prop_cols else 0,
                        p["confidence"] if "confidence" in prop_cols else 1.0,
                        p_vf,
                        p_vt,
                        p["recorded_at"] if ("recorded_at" in prop_cols and p["recorded_at"] is not None) else 0.0,
                        p["contradiction_group_id"] if "contradiction_group_id" in prop_cols else None,
                        p_wv,
                    ),
                    "kept_ev": kept_ev,
                })

            invalid_trans_ids = tbox_inference.unwitnessed_transitive_proposition_ids([item["prop_dict"] for item in pending_prop_entries if item["is_rel"]]) if shared_scope is not None else set()

            for item in pending_prop_entries:
                if item["id"] in invalid_trans_ids:
                    continue
                if item["is_rel"]:
                    exported_rel_props_by_triple.setdefault((item["subj"], item["pred"], item["obj"]), []).append((item["origin"], item["rule_id"], item["vf"], item["vt"], item["wv"]))
                rows_prop.append(item["row"])
                for e in item["kept_ev"]:
                    rows_ev.append((
                        item["id"],
                        e["document_id"],
                        e["extraction_id"],
                        e["quote"],
                        e["span_start"],
                        e["span_end"],
                        e["recorded_at"] if e["recorded_at"] is not None else 0.0,
                        e["worldview"],
                    ))

            export_conn.executemany("INSERT INTO propositions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows_prop)
            if has_ev_table and rows_ev:
                export_conn.executemany("INSERT INTO proposition_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows_ev)
            if shared_scope is not None and exported_rel_triples:
                for subj, pred, obj in sorted(exported_rel_triples):
                    exp_props = exported_rel_props_by_triple.get((subj, pred, obj))
                    if not exp_props:
                        if (subj, pred, obj) in source_rel_triples_with_props:
                            export_conn.execute("DELETE FROM relations WHERE type = ? AND source_id = ? AND target_id = ?", (pred, subj, obj))
                            exported_rel_triples.discard((subj, pred, obj))
                        continue
                    has_asserted = any(item[0] == "asserted" for item in exp_props)
                    has_cross_linked = any(item[0] == "cross_linked" for item in exp_props)
                    first_rule = next((item[1] for item in exp_props if item[0] == "rule_inferred" and item[1] is not None), None)
                    synced_origin = "asserted" if has_asserted else ("cross_linked" if has_cross_linked else "rule_inferred")
                    synced_rule_id = None if synced_origin in ("asserted", "cross_linked") else first_rule
                    env_vf: str | None = None
                    env_vt: str | None = None
                    has_unbounded_vf = False
                    has_unbounded_vt = False
                    for _, _, item_vf, item_vt, _ in exp_props:
                        if item_vf is None:
                            has_unbounded_vf = True
                        elif not has_unbounded_vf:
                            env_vf = item_vf if env_vf is None else min(env_vf, item_vf)
                        if item_vt is None:
                            has_unbounded_vt = True
                        elif not has_unbounded_vt:
                            env_vt = item_vt if env_vt is None else max(env_vt, item_vt)
                    synced_vf = None if has_unbounded_vf else env_vf
                    synced_vt = None if has_unbounded_vt else env_vt
                    if synced_vf is not None and synced_vt is not None and synced_vf > synced_vt:
                        synced_vf, synced_vt = None, None
                    synced_wv = summary_worldview(item[4] for item in exp_props)
                    export_conn.execute("UPDATE relations SET origin = ?, rule_id = ?, valid_from = ?, valid_to = ?, worldview = ? WHERE type = ? AND source_id = ? AND target_id = ?", (synced_origin, synced_rule_id, synced_vf, synced_vt, synced_wv, pred, subj, obj))
                relations_count = int(export_conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0])

        # Export v6 cross-layer subscriptions and bridges without internal account IDs or tokens (B4)
        has_themes_table = "themes" in source_tables
        if "kb_layer_subscriptions" in source_tables:
            export_conn.execute(
                """
                CREATE TABLE kb_layer_subscriptions (
                    id INTEGER PRIMARY KEY,
                    kb_id INTEGER NOT NULL,
                    target_theme_id INTEGER NOT NULL,
                    target_theme_number INTEGER,
                    target_theme_label TEXT,
                    target_theme_knowledge_type TEXT,
                    preferred_kb_id INTEGER,
                    mode TEXT NOT NULL,
                    auto_ground_ingest INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            sub_cols = _table_columns(source_conn, "kb_layer_subscriptions")
            if has_themes_table:
                sub_sql = "SELECT s.*, t.number AS target_theme_number, t.label AS target_theme_label, t.knowledge_type AS target_theme_knowledge_type FROM kb_layer_subscriptions s LEFT JOIN themes t ON t.id = s.target_theme_id WHERE s.kb_id = ? ORDER BY s.id ASC"
            else:
                sub_sql = "SELECT s.*, NULL AS target_theme_number, NULL AS target_theme_label, NULL AS target_theme_knowledge_type FROM kb_layer_subscriptions s WHERE s.kb_id = ? ORDER BY s.id ASC"
            sub_rows: list[tuple[Any, ...]] = []
            for sr in source_conn.execute(sub_sql, (resolved_kb_id,)):
                sub_mode = str(sr["mode"]) if ("mode" in sub_cols and sr["mode"] in SUBSCRIPTION_MODES) else "active"
                sub_auto = 1 if ("auto_ground_ingest" in sub_cols and int(sr["auto_ground_ingest"] or 0)) else 0
                sub_rows.append((
                    int(sr["id"]),
                    resolved_kb_id,
                    int(sr["target_theme_id"]),
                    int(sr["target_theme_number"]) if sr["target_theme_number"] is not None else None,
                    str(sr["target_theme_label"]) if sr["target_theme_label"] is not None else None,
                    str(sr["target_theme_knowledge_type"]) if sr["target_theme_knowledge_type"] is not None else None,
                    int(sr["preferred_kb_id"]) if sr["preferred_kb_id"] is not None else None,
                    sub_mode,
                    sub_auto,
                    float(sr["created_at"]) if sr["created_at"] is not None else now,
                    float(sr["updated_at"]) if sr["updated_at"] is not None else now,
                ))
            if sub_rows:
                export_conn.executemany("INSERT INTO kb_layer_subscriptions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", sub_rows)

        if "cross_layer_bridges" in source_tables:
            export_conn.execute(
                """
                CREATE TABLE cross_layer_bridges (
                    id TEXT PRIMARY KEY,
                    source_kb_id INTEGER NOT NULL,
                    source_entity_id TEXT NOT NULL,
                    source_document_id TEXT,
                    target_theme_id INTEGER NOT NULL,
                    target_theme_number INTEGER,
                    target_theme_label TEXT,
                    target_theme_knowledge_type TEXT,
                    resolved_target_kb_id INTEGER,
                    resolved_target_entity_id TEXT,
                    target_norm_name TEXT NOT NULL,
                    target_entity_type TEXT NOT NULL,
                    bridge_kind TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    status TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    rationale TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                """
            )
            if has_themes_table:
                br_sql = "SELECT b.*, t.number AS target_theme_number, t.label AS target_theme_label, t.knowledge_type AS target_theme_knowledge_type FROM cross_layer_bridges b LEFT JOIN themes t ON t.id = b.target_theme_id WHERE b.source_kb_id = ? ORDER BY b.created_at ASC, b.id ASC"
            else:
                br_sql = "SELECT b.*, NULL AS target_theme_number, NULL AS target_theme_label, NULL AS target_theme_knowledge_type FROM cross_layer_bridges b WHERE b.source_kb_id = ? ORDER BY b.created_at ASC, b.id ASC"
            br_rows: list[tuple[Any, ...]] = []
            for br in source_conn.execute(br_sql, (resolved_kb_id,)):
                src_ent = str(br["source_entity_id"])
                if src_ent not in entity_ids:
                    continue
                src_doc = str(br["source_document_id"]) if br["source_document_id"] is not None else None
                if shared_scope is not None and src_doc is not None and src_doc not in document_ids:
                    continue
                if src_doc is not None and src_doc not in document_ids:
                    src_doc = None
                br_status = str(br["status"])
                if br_status == "rejected":
                    continue
                br_rows.append((
                    str(br["id"]),
                    resolved_kb_id,
                    src_ent,
                    src_doc,
                    int(br["target_theme_id"]),
                    int(br["target_theme_number"]) if br["target_theme_number"] is not None else None,
                    str(br["target_theme_label"]) if br["target_theme_label"] is not None else None,
                    str(br["target_theme_knowledge_type"]) if br["target_theme_knowledge_type"] is not None else None,
                    int(br["resolved_target_kb_id"]) if br["resolved_target_kb_id"] is not None else None,
                    str(br["resolved_target_entity_id"]) if br["resolved_target_entity_id"] is not None else None,
                    str(br["target_norm_name"]),
                    str(br["target_entity_type"]),
                    str(br["bridge_kind"]),
                    str(br["origin"]),
                    br_status,
                    float(br["confidence"]) if br["confidence"] is not None else 1.0,
                    str(br["rationale"] or ""),
                    float(br["created_at"]) if br["created_at"] is not None else now,
                    float(br["updated_at"]) if br["updated_at"] is not None else now,
                ))
            if br_rows:
                export_conn.executemany("INSERT INTO cross_layer_bridges VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", br_rows)

        # Review evidence for engine adoption reviews (TypeSafe AI Jev): baseline decisions, candidate pairs, judge telemetry
        review_summary = export_review_evidence(
            source_conn,
            export_conn,
            settings=s,
            data_dir=data_dir,
            entity_ids=entity_ids,
            document_ids=document_ids,
            now_epoch=now,
        )

        export_conn.commit()
        export_conn.close()
        source_conn.close()

        # Compute SHA-256 digest of export database
        hasher = hashlib.sha256()
        with open(export_db_path, "rb") as f_db:
            while chunk := f_db.read(65536):
                hasher.update(chunk)
        export_sha256 = hasher.hexdigest()

        # Build manifest
        manifest_data = {
            "bundle_version": GRAPH_BUNDLE_FORMAT_VERSION,
            "bundle_id": bundle_id,
            "kb_id": resolved_kb_id,
            "knowledge_type": kb_knowledge_type,
            "effective_knowledge_type": kb_effective_wv,
            "created_at": utc_text(now),
            "created_at_epoch": now,
            "expires_at": utc_text(expires_at),
            "expires_at_epoch": expires_at,
            "entities_count": entities_count,
            "relations_count": relations_count,
            "documents_count": documents_count,
            "shared": shared_scope is not None,
            "contributions_count": len(contribution_rows),
            "graph_export_sha256": export_sha256,
            "format": "sqlite",
            "review": review_summary,
        }
        manifest_bytes = json.dumps(manifest_data, indent=2, ensure_ascii=False).encode("utf-8")

        # Compress bundle archive with zstandard level 3
        root_arcname = f"graph_bundle_{bundle_id}"
        with open(archive_path, "wb") as f_out:
            with zstd.ZstdFile(f_out, "wb", level=3) as zstd_writer:
                with tarfile.open(fileobj=zstd_writer, mode="w|") as tar:
                    _add_tar_bytes(tar, f"{root_arcname}/manifest.json", manifest_bytes)
                    with open(export_db_path, "rb") as f_in_db:
                        db_bytes = f_in_db.read()
                    _add_tar_bytes(tar, f"{root_arcname}/graph_export.db", db_bytes)

    size_bytes = archive_path.stat().st_size

    # Copy to output path if specified
    if output_path is not None:
        target_out = Path(output_path).resolve()
        target_out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(archive_path, target_out)

    # Generate token and register sidecar
    token = f"{_GRAPH_BUNDLE_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    sidecar_record = {
        "bundle_id": bundle_id,
        "token": token,
        "filename": filename,
        "filepath": str(archive_path),
        "kb_id": resolved_kb_id,
        "size_bytes": size_bytes,
        "entities_count": entities_count,
        "relations_count": relations_count,
        "documents_count": documents_count,
        "created_at": now,
        "expires_at": expires_at,
        "account_id": int(account_id) if account_id is not None else dbm.ADMIN_ACCOUNT_ID,
    }
    _write_bundle_sidecar(data_dir, token=token, record=sidecar_record)

    public_url = getattr(s, "public_url", "http://127.0.0.1:8765").rstrip("/")
    download_url = graph_bundle_download_url(public_url, token)

    return GraphBundleInfo(
        bundle_id=bundle_id,
        token=token,
        filename=filename,
        filepath=archive_path,
        kb_id=resolved_kb_id,
        entities_count=entities_count,
        relations_count=relations_count,
        documents_count=documents_count,
        size_bytes=size_bytes,
        created_at=now,
        expires_at=expires_at,
        download_url=download_url,
        review=review_summary,
        shared=shared_scope is not None,
        contributions_count=len(contribution_rows),
        bundle_version=GRAPH_BUNDLE_FORMAT_VERSION,
        knowledge_type=kb_knowledge_type,
        effective_knowledge_type=kb_effective_wv,
    )


def _normalize_fictional_entity_props(raw_props: Any) -> Any:
    """Convert any ``same_as`` authority IDs to ``based_on`` for an entity whose effective worldview in the target is ``fictional`` (rule I2)."""
    if raw_props is None:
        return None
    try:
        parsed = json.loads(raw_props) if isinstance(raw_props, str) else raw_props
    except (TypeError, ValueError):
        return raw_props
    if not isinstance(parsed, dict) or ("same_as" not in parsed and "based_on" not in parsed):
        return raw_props
    props = dict(parsed)
    raw_based_on = props.get("based_on")
    raw_same_as = props.get("same_as")
    combined_inputs = [
        *(raw_based_on if isinstance(raw_based_on, list) else []),
        *(raw_same_as if isinstance(raw_same_as, list) else []),
    ]
    valid = [item for item in combined_inputs if isinstance(item, str) and worldview.authority_ids([item])]
    migrated = sorted(set(valid))[:worldview.AUTHORITY_IDS_MAX]
    props.pop("same_as", None)
    if migrated:
        props["based_on"] = migrated
    else:
        props.pop("based_on", None)
    return json.dumps(props, ensure_ascii=False)


@dataclass(frozen=True)
class _WorldviewPlan:
    """What the import of a bundle writes for the worldview of each unit (``_import_worldview_plan``). The keys are the IDs in the bundle; ``evidence`` uses the ``rowid`` of the table ``proposition_evidence`` of the bundle."""

    entities: dict[str, str | None]
    relations: dict[str, str | None]
    propositions: dict[str, str | None]
    evidence: dict[int, str | None]
    dropped_entities: frozenset[str]
    dropped_relations: frozenset[str]
    dropped_propositions: frozenset[str]
    dropped_evidence: frozenset[int]
    dropped_observations: dict[str, frozenset[str]]
    dropped_statements: int


def _bundle_worldview(value: Any, where: str) -> str | None:
    """The worldview of one unit of a bundle: ``real``, ``fictional``, or None (not judged). Another value is a corrupt bundle: ``ValueError``."""
    if value is None or value in worldview.WORLDVIEWS:
        return value
    raise ValueError(f"Invalid worldview in bundle ({where}): {value!r}")


def _import_worldview_plan(export_conn: sqlite3.Connection, export_tables: set[str], *, source_type: worldview.Worldview | None, target_type: worldview.Worldview | None) -> _WorldviewPlan:
    """Apply the firewall of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9 to the units of a bundle, without a write.

    ``source_type`` is the knowledge type that the bundle declares (the type of a shared source knowledge base; None for a personal source and for a bundle without ``kb_metadata``). ``target_type`` is the knowledge type of the target (None for a personal knowledge base). A bundle of format 6 or earlier has no worldview of a unit: each unit is not judged. The effective worldview of a unit of the bundle is its worldview, else ``source_type`` (rule U9).

    - Shared source and shared target: ``worldview.check_shared_transfer`` (``fictional -> real`` raises ``WorldviewFirewallError``, ``worldview_firewall_blocked``).
    - Target ``real``: an entity, a relation, or a proposition (not ``rule_inferred``) whose effective worldview is None refuses the bundle (``WorldviewFirewallError``, ``worldview_unjudged``). Each proposition and each relation whose effective worldview is ``fictional`` is dropped, and each evidence row whose effective worldview is ``fictional``. A ``fictional`` entity stays only when a kept proposition or a kept relation names it. The observation texts of a kept entity that only dropped propositions give are dropped, and for a ``fictional`` entity also each text that no proposition gives. When the bundle has statements and none stays: ``WorldviewFirewallError``, ``worldview_no_real_statement``.
    - Target ``fictional``: each unit passes with its own worldview.
    - Personal target: each unit that is not judged takes ``source_type`` when the bundle declares one (the declaration goes with the unit, design Section 9 row 5); else each unit passes with its own worldview.
    """
    if source_type is not None and target_type is not None:
        worldview.check_shared_transfer(source_type, target_type, operation="import_graph_bundle")
    ent_has_wv = "worldview" in _table_columns(export_conn, "entities")
    entities: dict[str, str | None] = {}
    observations: dict[str, list[str]] = {}
    for r in export_conn.execute("SELECT * FROM entities").fetchall():
        entities[str(r["id"])] = _bundle_worldview(r["worldview"] if ent_has_wv else None, "entities")
        observations[str(r["id"])] = [o.strip() for o in _parse_json_list(r["observations"]) if o.strip()]
    rel_has_wv = "worldview" in _table_columns(export_conn, "relations")
    relations: dict[str, str | None] = {}
    rel_ends: dict[str, tuple[str, str]] = {}
    for r in export_conn.execute("SELECT * FROM relations").fetchall():
        relations[str(r["id"])] = _bundle_worldview(r["worldview"] if rel_has_wv else None, "relations")
        rel_ends[str(r["id"])] = (str(r["source_id"]), str(r["target_id"]))
    propositions: dict[str, str | None] = {}
    prop_rows: dict[str, sqlite3.Row] = {}
    if "propositions" in export_tables:
        prop_has_wv = "worldview" in _table_columns(export_conn, "propositions")
        for p in export_conn.execute("SELECT * FROM propositions").fetchall():
            propositions[str(p["id"])] = _bundle_worldview(p["worldview"] if prop_has_wv else None, "propositions")
            prop_rows[str(p["id"])] = p
    evidence: dict[int, str | None] = {}
    if "proposition_evidence" in export_tables:
        ev_has_wv = "worldview" in _table_columns(export_conn, "proposition_evidence")
        for ev in export_conn.execute("SELECT rowid AS bundle_rowid, * FROM proposition_evidence").fetchall():
            evidence[int(ev["bundle_rowid"])] = _bundle_worldview(ev["worldview"] if ev_has_wv else None, "proposition_evidence")

    dropped_entities: set[str] = set()
    dropped_relations: set[str] = set()
    dropped_propositions: set[str] = set()
    dropped_evidence: set[int] = set()
    dropped_observations: dict[str, frozenset[str]] = {}
    dropped_statements = 0
    if target_type is None and source_type is not None:
        entities = {key: source_type if value is None else value for key, value in entities.items()}
        relations = {key: source_type if value is None else value for key, value in relations.items()}
        propositions = {key: source_type if value is None else value for key, value in propositions.items()}
        evidence = {key: source_type if value is None else value for key, value in evidence.items()}
    elif target_type == "real":

        def effective(value: str | None) -> str | None:
            return worldview.effective_unit_worldview(source_type, value)

        unjudged = any(effective(v) is None for v in entities.values()) or any(effective(v) is None for v in relations.values()) or any(effective(v) is None for pid, v in propositions.items() if str(prop_rows[pid]["origin"]) != "rule_inferred")
        if unjudged:
            raise worldview.WorldviewFirewallError(worldview.REFUSAL_UNJUDGED, target_worldview="real", operation="import_graph_bundle", message="the bundle has units that are not judged, and the target is a real knowledge base")
        dropped_propositions = {pid for pid, v in propositions.items() if effective(v) == "fictional"}
        dropped_relations = {rid for rid, v in relations.items() if effective(v) == "fictional"}
        dropped_evidence = {rowid for rowid, v in evidence.items() if effective(v) == "fictional"}
        needed: set[str] = set()
        for pid, p in prop_rows.items():
            if pid not in dropped_propositions:
                needed.add(str(p["subject_entity_id"]))
                if p["object_entity_id"] is not None:
                    needed.add(str(p["object_entity_id"]))
        for rid, ends in rel_ends.items():
            if rid not in dropped_relations:
                needed.update(ends)
        dropped_entities = {eid for eid, v in entities.items() if effective(v) == "fictional" and eid not in needed}
        kept_texts: dict[str, set[str]] = {}
        dropped_texts: dict[str, set[str]] = {}
        for pid, p in prop_rows.items():
            if str(p["predicate"]) != "observation":
                continue
            text = str(p["literal_text"] or "").strip()
            if text:
                (dropped_texts if pid in dropped_propositions else kept_texts).setdefault(str(p["subject_entity_id"]), set()).add(text)
        for eid, texts in observations.items():
            if eid in dropped_entities:
                continue
            gone = dropped_texts.get(eid, set()) - kept_texts.get(eid, set())
            if effective(entities[eid]) == "fictional":
                gone |= {t for t in texts if t not in kept_texts.get(eid, set())}
            if gone:
                dropped_observations[eid] = frozenset(gone)
        if propositions:
            total, dropped_statements = len(propositions), len(dropped_propositions)
        else:
            total, dropped_statements = len(relations), len(dropped_relations)
        if dropped_statements and total == dropped_statements:
            raise worldview.WorldviewFirewallError(worldview.REFUSAL_NO_REAL_STATEMENT, target_worldview="real", operation="import_graph_bundle", message="no real statement of the bundle stays for a real knowledge base")
    return _WorldviewPlan(
        entities=entities,
        relations=relations,
        propositions=propositions,
        evidence=evidence,
        dropped_entities=frozenset(dropped_entities),
        dropped_relations=frozenset(dropped_relations),
        dropped_propositions=frozenset(dropped_propositions),
        dropped_evidence=frozenset(dropped_evidence),
        dropped_observations=dropped_observations,
        dropped_statements=dropped_statements,
    )


def _merge_entity_props(cur_raw: Any, inc_raw: Any, *, entity_worldview: str | None) -> str:
    """Merge existing and incoming entity props dicts. ``entity_worldview`` is the effective worldview of the entity in the target: for ``fictional`` each ``same_as`` goes to ``based_on`` (rule I2)."""
    cur_dict = _parse_json_dict(cur_raw)
    inc_dict = _parse_json_dict(inc_raw)

    def _merge_dicts(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
        out = dict(base)
        for key, val in incoming.items():
            if key in out and isinstance(out[key], dict) and isinstance(val, dict):
                out[key] = _merge_dicts(out[key], val)
            elif key in out and isinstance(out[key], list) and isinstance(val, list):
                merged_list = list(out[key])
                for item in val:
                    if item not in merged_list:
                        merged_list.append(item)
                out[key] = merged_list
            else:
                out[key] = val
        return out

    merged = _merge_dicts(cur_dict, inc_dict)
    if entity_worldview == "fictional":
        normalized = _normalize_fictional_entity_props(merged)
        return normalized if isinstance(normalized, str) else json.dumps(merged, ensure_ascii=False)
    for auth_key in ("same_as", "based_on"):
        if isinstance(merged.get(auth_key), list):
            deduped = sorted({str(item) for item in merged[auth_key] if isinstance(item, str) and item})[:worldview.AUTHORITY_IDS_MAX]
            if deduped:
                merged[auth_key] = deduped
            else:
                merged.pop(auth_key, None)
    return json.dumps(merged, ensure_ascii=False)


def import_graph_bundle(
    target_db_path: Path | str,
    bundle_path: Path | str,
    target_kb_id: int | None = None,
) -> dict[str, Any]:
    """Import graph bundle archive into target database.

    The worldview of each unit goes through the firewall of KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9 (``_import_worldview_plan``): ``WorldviewFirewallError`` (``worldview_firewall_blocked``, ``worldview_unjudged``, or ``worldview_no_real_statement``) refuses the bundle, and the result has ``dropped_statements``. A bundle of format 6 or earlier has no worldview of a unit: each of its units is not judged.
    """
    bundle_file = Path(bundle_path).resolve()
    if not bundle_file.is_file():
        raise FileNotFoundError(f"Graph bundle archive not found at {bundle_path}")

    target_file = Path(target_db_path).resolve()
    target_existed = target_file.exists() and target_file.stat().st_size > 0
    target_file.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)

        # Decompress archive
        with open(bundle_file, "rb") as f_in:
            with zstd.ZstdFile(f_in, "rb") as zstd_reader:
                with tarfile.open(fileobj=zstd_reader, mode="r|") as tar:
                    tar.extractall(path=tmp_dir)

        # Locate manifest.json and graph_export.db
        manifest_candidates = list(tmp_dir.rglob("manifest.json"))
        db_candidates = list(tmp_dir.rglob("graph_export.db"))

        if not manifest_candidates or not db_candidates:
            raise ValueError("Corrupt graph bundle: missing manifest.json or graph_export.db")

        manifest_file = manifest_candidates[0]
        export_db_file = db_candidates[0]

        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        # Each format version has its own key: 1 and 2 have ``theme_id``, 3 has ``kb_id``.
        manifest_kb_key = "kb_id" if int(manifest.get("bundle_version", 1)) >= 3 else "theme_id"
        bundle_kb_id = int(manifest.get(manifest_kb_key, 0))
        dest_kb_id = int(target_kb_id) if target_kb_id is not None else bundle_kb_id

        # Verify checksum
        hasher = hashlib.sha256()
        with open(export_db_file, "rb") as f_chk:
            while chunk := f_chk.read(65536):
                hasher.update(chunk)
        computed_sha256 = hasher.hexdigest()
        expected_sha256 = manifest.get("graph_export_sha256")
        if expected_sha256 and not secrets.compare_digest(computed_sha256, expected_sha256):
            raise ValueError("Graph bundle database checksum verification failed")

        # Open export db read-only
        export_uri = export_db_file.resolve().as_uri() + "?mode=ro"
        export_conn = sqlite3.connect(export_uri, uri=True)
        export_conn.row_factory = sqlite3.Row
        export_conn.execute("PRAGMA query_only=ON;")

        # Open target db
        target_conn = sqlite3.connect(str(target_file))
        target_conn.row_factory = sqlite3.Row
        target_conn.execute("PRAGMA foreign_keys = ON;")

        try:
            export_tables = {r[0] for r in export_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            meta_row = export_conn.execute("SELECT kb_id, is_personal, knowledge_type, effective_knowledge_type FROM kb_metadata LIMIT 1").fetchone() if "kb_metadata" in export_tables else None
            manifest_ekt = manifest.get("effective_knowledge_type")
            meta_ekt = meta_row["effective_knowledge_type"] if meta_row is not None else None
            if manifest_ekt is not None and meta_ekt is not None and manifest_ekt != meta_ekt:
                raise ValueError(f"Conflicting effective_knowledge_type between manifest ({manifest_ekt!r}) and kb_metadata ({meta_ekt!r})")
            bundle_effective_wv = manifest_ekt if manifest_ekt is not None else meta_ekt
            if bundle_effective_wv is not None and bundle_effective_wv not in worldview.WORLDVIEWS:
                raise ValueError(f"Invalid effective_knowledge_type in bundle: {bundle_effective_wv!r}")
            manifest_kt = manifest.get("knowledge_type")
            bundle_kt = manifest_kt if manifest_kt is not None else (meta_row["knowledge_type"] if meta_row is not None else None)
            if bundle_kt is not None and bundle_kt not in worldview.WORLDVIEWS:
                raise ValueError(f"Invalid knowledge_type in bundle: {bundle_kt!r}")
            # The knowledge type that the bundle declares for its units: the type of a shared source knowledge base. A personal knowledge base has no knowledge type (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md U1): its bundle declares none, and the value of a bundle of format 5 or 6 for it is a derived value of the old model, not a declaration. A bundle without ``kb_metadata`` (format 4 or earlier) declares none.
            bundle_is_personal = int(meta_row["is_personal"] or 0) if meta_row is not None else None
            declared_type: worldview.Worldview | None = None
            if bundle_is_personal == 0:
                if bundle_effective_wv not in worldview.WORLDVIEWS:
                    raise ValueError("Cannot import bundle: kb_metadata of a shared knowledge base without a knowledge type")
                declared_type = "real" if bundle_effective_wv == "real" else "fictional"

            if meta_row is None and target_kb_id is None:
                raise ValueError("Cannot import bundle without kb_metadata: explicit target_kb_id is required")

            # Ensure target database has standard schema
            dbm.init_db(target_conn)

            target_kb_row = target_conn.execute("SELECT id FROM knowledge_bases WHERE id=?", (dest_kb_id,)).fetchone()
            if target_kb_row is None:
                if bundle_is_personal is None:
                    raise ValueError(f"Cannot import bundle without kb_metadata: target knowledge base {dest_kb_id} does not exist")
                # The bundle makes its knowledge base: personal without a knowledge type, or shared with the declared type.
                now_ts = time.time()
                target_conn.execute(
                    "INSERT INTO knowledge_bases (id, label, description, is_personal, is_public, knowledge_type, effective_knowledge_type, worldview_updated_at, created_at, updated_at) VALUES (?, ?, '', ?, 1, ?, ?, ?, ?, ?)",
                    (dest_kb_id, f"Imported KB {dest_kb_id}", bundle_is_personal, declared_type, declared_type, now_ts, now_ts, now_ts),
                )
            target_type = worldview.kb_knowledge_type(target_conn, dest_kb_id)
            wv_plan = _import_worldview_plan(export_conn, export_tables, source_type=declared_type, target_type=target_type)

            # Inspect target columns
            target_ent_cols = {r["name"] for r in target_conn.execute("PRAGMA table_info(entities)").fetchall()}
            target_has_norm = "norm_name" in target_ent_cols
            target_has_theme_ent = "kb_id" in target_ent_cols

            target_rel_cols = {r["name"] for r in target_conn.execute("PRAGMA table_info(relations)").fetchall()}
            target_has_theme_rel = "kb_id" in target_rel_cols

            target_doc_cols = {r["name"] for r in target_conn.execute("PRAGMA table_info(documents)").fetchall()}
            target_has_theme_doc = "kb_id" in target_doc_cols

            # 1. Import entities
            target_has_wv_ent = "worldview" in target_ent_cols
            ent_rows = [r for r in export_conn.execute("SELECT * FROM entities").fetchall() if str(r["id"]) not in wv_plan.dropped_entities]
            entities_imported = 0
            if ent_rows:
                target_has_fts = target_conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='entities_fts'").fetchone() is not None
                fts_targets: list[tuple[str, str, list[str], list[str]]] = []
                for r in ent_rows:
                    row_id = str(r["id"])
                    existing = target_conn.execute("SELECT * FROM entities WHERE id = ?", (row_id,)).fetchone()
                    if target_has_theme_ent and existing is not None and int(existing["kb_id"]) != dest_kb_id:
                        raise ValueError(f"Cannot import bundle: entity {row_id} already exists in another theme {existing['kb_id']}")
                    norm_val = r["norm_name"] if ("norm_name" in r.keys() and r["norm_name"]) else r["name"]
                    gone_obs = wv_plan.dropped_observations.get(row_id, frozenset())
                    inc_obs = [o for o in _parse_json_list(r["observations"]) if o.strip() not in gone_obs]
                    # An entity keeps its first worldview, and a ``real`` entity and a ``fictional`` entity are never the same entity (U8, I1: ``ValueError``).
                    ent_wv = worldview.merged_entity_worldview(existing["worldview"] if (existing is not None and target_has_wv_ent) else None, wv_plan.entities.get(row_id))
                    ent_effective = worldview.effective_unit_worldview(target_type, ent_wv)
                    if existing is not None:
                        cur_sources = _parse_json_list(existing["sources"])
                        inc_sources = _parse_json_list(r["sources"])
                        merged_sources = [*cur_sources, *[s for s in inc_sources if s not in cur_sources]]
                        cur_obs = _parse_json_list(existing["observations"])
                        merged_obs = [*cur_obs, *[o for o in inc_obs if o not in cur_obs]]
                        cur_aliases = _parse_json_list(existing["aliases"])
                        inc_aliases = _parse_json_list(r["aliases"])
                        merged_aliases = [*cur_aliases, *[a for a in inc_aliases if a not in cur_aliases]]
                        merged_props = _merge_entity_props(existing["props"], r["props"], entity_worldview=ent_effective)
                        ex_prov = 1 if existing["provisional"] else 0
                        inc_prov = 1 if r["provisional"] else 0
                        merged_prov = 0 if (not ex_prov or not inc_prov) else 1
                        merged_type = str(r["type"]) if (ex_prov and not inc_prov and r["type"]) else str(existing["type"] or r["type"])
                        merged_name = str(existing["name"] or r["name"])
                        merged_norm = str(existing["norm_name"] or norm_val) if (target_has_norm and "norm_name" in existing.keys()) else norm_val
                        merged_created = existing["created_at"] if existing["created_at"] is not None else r["created_at"]
                        ex_upd = float(existing["updated_at"]) if existing["updated_at"] is not None else 0.0
                        inc_upd = float(r["updated_at"]) if r["updated_at"] is not None else 0.0
                        merged_updated = max(ex_upd, inc_upd)
                        upd_cols = ["type = ?", "name = ?", "aliases = ?", "props = ?", "observations = ?", "sources = ?", "provisional = ?", "created_at = ?", "updated_at = ?"]
                        upd_vals: list[Any] = [merged_type, merged_name, json.dumps(merged_aliases, ensure_ascii=False), merged_props, json.dumps(merged_obs, ensure_ascii=False), json.dumps(merged_sources, ensure_ascii=False), merged_prov, merged_created, merged_updated]
                        if target_has_norm:
                            upd_cols.append("norm_name = ?")
                            upd_vals.append(merged_norm)
                        if target_has_wv_ent:
                            upd_cols.append("worldview = ?")
                            upd_vals.append(ent_wv)
                        where_sql = "id = ? AND kb_id = ?" if target_has_theme_ent else "id = ?"
                        upd_vals.append(row_id)
                        if target_has_theme_ent:
                            upd_vals.append(dest_kb_id)
                        target_conn.execute(f"UPDATE entities SET {', '.join(upd_cols)} WHERE {where_sql}", tuple(upd_vals))
                        fts_targets.append((row_id, merged_name, merged_aliases, merged_obs))
                    else:
                        props_val = _normalize_fictional_entity_props(r["props"]) if ent_effective == "fictional" else r["props"]
                        obs_val = r["observations"] if not gone_obs else json.dumps(inc_obs, ensure_ascii=False)
                        ins_cols = ["id", "type", "name", "aliases", "props", "observations", "sources", "provisional", "created_at", "updated_at"]
                        ins_vals: list[Any] = [row_id, r["type"], r["name"], r["aliases"], props_val, obs_val, r["sources"], r["provisional"], r["created_at"], r["updated_at"]]
                        if target_has_theme_ent:
                            ins_cols.append("kb_id")
                            ins_vals.append(dest_kb_id)
                        if target_has_norm:
                            ins_cols.append("norm_name")
                            ins_vals.append(norm_val)
                        if target_has_wv_ent:
                            ins_cols.append("worldview")
                            ins_vals.append(ent_wv)
                        target_conn.execute(f"INSERT INTO entities ({', '.join(ins_cols)}) VALUES ({', '.join('?' for _ in ins_cols)})", tuple(ins_vals))
                        fts_targets.append((row_id, str(r["name"]), _parse_json_list(r["aliases"]), inc_obs))
                if target_has_fts and fts_targets:
                    from ..retrieval.tokenizer import get_search_tokenizer

                    tokenizer = get_search_tokenizer()
                    all_user_words: list[str] = []
                    for _, ename, ealiases, _ in fts_targets:
                        all_user_words.append(ename)
                        all_user_words.extend(ealiases)
                    tokenizer.add_user_words(all_user_words)
                    for eid, ename, ealiases, eobs in fts_targets:
                        raw_body = " \n".join(eobs) + " " + " ".join(ealiases)
                        morph_tokens = tokenizer.extract_search_tokens(f"{ename} {raw_body}")
                        body = f"{raw_body}\n{' '.join(morph_tokens)}" if morph_tokens else raw_body
                        target_conn.execute("DELETE FROM entities_fts WHERE entity_id = ?", (eid,))
                        target_conn.execute("INSERT INTO entities_fts(entity_id, name, body) VALUES (?, ?, ?)", (eid, ename, body))
                entities_imported = len(ent_rows)

            # 2. Import relations
            rel_rows = export_conn.execute("SELECT * FROM relations").fetchall()
            export_rel_cols = _table_columns(export_conn, "relations")
            target_has_v66_rel = {"origin", "rule_id", "valid_from", "valid_to", "recorded_at"}.issubset(target_rel_cols)
            target_has_sup_rel = "superseded_at" in target_rel_cols
            target_has_wv_rel = "worldview" in target_rel_cols
            relations_imported = 0
            imported_rel_triples: list[tuple[str, str, str]] = []
            if rel_rows:
                for r in rel_rows:
                    row_id = str(r["id"])
                    r_type = str(r["type"])
                    src_id = str(r["source_id"])
                    tgt_id = str(r["target_id"])
                    if row_id in wv_plan.dropped_relations or src_id in wv_plan.dropped_entities or tgt_id in wv_plan.dropped_entities:
                        continue
                    rel_wv = wv_plan.relations.get(row_id)
                    existing_by_id = target_conn.execute("SELECT * FROM relations WHERE id = ?", (row_id,)).fetchone()
                    if target_has_theme_rel and existing_by_id is not None and int(existing_by_id["kb_id"]) != dest_kb_id:
                        raise ValueError(f"Cannot import bundle: relation {row_id} already exists in another theme {existing_by_id['kb_id']}")
                    if target_has_theme_rel:
                        existing_by_triple = target_conn.execute("SELECT * FROM relations WHERE kb_id = ? AND type = ? AND source_id = ? AND target_id = ?", (dest_kb_id, r_type, src_id, tgt_id)).fetchone()
                    else:
                        existing_by_triple = target_conn.execute("SELECT * FROM relations WHERE type = ? AND source_id = ? AND target_id = ?", (r_type, src_id, tgt_id)).fetchone()

                    rel_origin = str(r["origin"]) if ("origin" in export_rel_cols and r["origin"] in dbm.PROPOSITION_ORIGINS) else "asserted"
                    rel_rule_id = r["rule_id"] if ("rule_id" in export_rel_cols and rel_origin == "rule_inferred") else None
                    rel_vf = try_normalize_utc_instant(r["valid_from"]) if "valid_from" in export_rel_cols else None
                    rel_vt = try_normalize_utc_instant(r["valid_to"]) if "valid_to" in export_rel_cols else None
                    if rel_vf is not None and rel_vt is not None and rel_vf > rel_vt:
                        rel_vf, rel_vt = None, None
                    rel_conf = max(0.0, min(1.0, float(r["confidence"]))) if r["confidence"] is not None else 1.0
                    rel_prov = 1 if r["provisional"] else 0
                    rel_created_at = float(r["created_at"]) if r["created_at"] is not None else 0.0
                    rel_rec_at = float(r["recorded_at"]) if ("recorded_at" in export_rel_cols and r["recorded_at"] is not None) else rel_created_at

                    target_row = existing_by_triple if existing_by_triple is not None else existing_by_id
                    if target_row is not None:
                        cur_sources = _parse_json_list(target_row["sources"])
                        inc_sources = _parse_json_list(r["sources"])
                        merged_sources = json.dumps([*cur_sources, *[s for s in inc_sources if s not in cur_sources]], ensure_ascii=False)
                        merged_props = json.dumps({**_parse_json_dict(target_row["props"]), **_parse_json_dict(r["props"])}, ensure_ascii=False)
                        ex_conf = float(target_row["confidence"]) if target_row["confidence"] is not None else 0.0
                        merged_conf = max(ex_conf, rel_conf)
                        merged_prov = 0 if (not rel_prov or not int(target_row["provisional"] or 0)) else 1
                        ex_origin = str(target_row["origin"] or "asserted") if "origin" in target_rel_cols else "asserted"
                        if ex_origin not in dbm.PROPOSITION_ORIGINS:
                            ex_origin = "asserted"
                        merged_origin = "asserted" if (ex_origin == "asserted" or rel_origin == "asserted") else ("cross_linked" if (ex_origin == "cross_linked" or rel_origin == "cross_linked") else rel_origin)
                        merged_rule_id = None if merged_origin in ("asserted", "cross_linked") else (rel_rule_id or (target_row["rule_id"] if "rule_id" in target_rel_cols else None))
                        ex_vf = target_row["valid_from"] if "valid_from" in target_rel_cols else None
                        ex_vt = target_row["valid_to"] if "valid_to" in target_rel_cols else None
                        merged_vf, merged_vt, _, _ = dbm._merge_temporal_summary(ex_vf, ex_vt, rel_vf, rel_vt)
                        merged_rec_at = target_row["recorded_at"] if ("recorded_at" in target_rel_cols and target_row["recorded_at"] is not None) else rel_rec_at
                        update_cols = ["type = ?", "source_id = ?", "target_id = ?", "confidence = ?", "props = ?", "sources = ?", "provisional = ?"]
                        update_vals: list[Any] = [r_type, src_id, tgt_id, merged_conf, merged_props, merged_sources, merged_prov]
                        if target_has_v66_rel:
                            update_cols.extend(["origin = ?", "rule_id = ?", "valid_from = ?", "valid_to = ?", "recorded_at = ?"])
                            update_vals.extend([merged_origin, merged_rule_id, merged_vf, merged_vt, merged_rec_at])
                        if target_has_sup_rel:
                            update_cols.append("superseded_at = NULL")
                        if target_has_wv_rel:
                            # The summary of the two rows (U7); the import of the propositions below gives the summary of the active propositions of the triple.
                            update_cols.append("worldview = ?")
                            update_vals.append(summary_worldview([target_row["worldview"], rel_wv]))
                        where_sql = "id = ? AND kb_id = ?" if target_has_theme_rel else "id = ?"
                        update_vals.append(str(target_row["id"]))
                        if target_has_theme_rel:
                            update_vals.append(dest_kb_id)
                        target_conn.execute(f"UPDATE relations SET {', '.join(update_cols)} WHERE {where_sql}", tuple(update_vals))
                    else:
                        rel_cols = ["id", "type", "source_id", "target_id", "confidence", "props", "sources", "provisional", "created_at"]
                        rel_vals: list[Any] = [row_id, r_type, src_id, tgt_id, rel_conf, r["props"], r["sources"], rel_prov, rel_created_at]
                        if target_has_theme_rel:
                            rel_cols.append("kb_id")
                            rel_vals.append(dest_kb_id)
                            if target_has_v66_rel:
                                rel_cols.extend(["origin", "rule_id", "valid_from", "valid_to", "recorded_at"])
                                rel_vals.extend([rel_origin, rel_rule_id, rel_vf, rel_vt, rel_rec_at])
                        if target_has_wv_rel:
                            rel_cols.append("worldview")
                            rel_vals.append(rel_wv)
                        target_conn.execute(f"INSERT INTO relations ({', '.join(rel_cols)}) VALUES ({', '.join('?' for _ in rel_cols)})", tuple(rel_vals))
                    imported_rel_triples.append((src_id, r_type, tgt_id))
                    relations_imported += 1

            # 3. Import documents metadata
            doc_rows = export_conn.execute("SELECT * FROM documents").fetchall()
            documents_imported = 0
            if doc_rows:
                if target_has_theme_doc:
                    for r in doc_rows:
                        row_id = str(r["id"])
                        existing = target_conn.execute("SELECT kb_id FROM documents WHERE id = ?", (row_id,)).fetchone()
                        if existing is not None and int(existing[0]) != dest_kb_id:
                            raise ValueError(f"Cannot import bundle: document {row_id} already exists in another theme {existing[0]}")
                batch_doc = []
                for r in doc_rows:
                    created_val = r["created_at"] or 0.0
                    batch_doc.append((
                        r["id"],
                        dest_kb_id,
                        r["title"],
                        r["url"],
                        r["source_type"],
                        created_val,
                    ))
                if target_has_theme_doc:
                    if "fetched_at" in target_doc_cols:
                        target_conn.executemany(
                            """
                            INSERT INTO documents (
                                id, kb_id, title, url, source_type, fetched_at
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT(id) DO UPDATE SET
                                kb_id=excluded.kb_id, title=excluded.title, url=excluded.url,
                                source_type=excluded.source_type, fetched_at=excluded.fetched_at
                            """,
                            batch_doc,
                        )
                    else:
                        target_conn.executemany(
                            """
                            INSERT INTO documents (
                                id, kb_id, title, url, source_type, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            ON CONFLICT(id) DO UPDATE SET
                                kb_id=excluded.kb_id, title=excluded.title, url=excluded.url,
                                source_type=excluded.source_type, created_at=excluded.created_at
                            """,
                            batch_doc,
                        )
                else:
                    if "fetched_at" in target_doc_cols:
                        target_conn.executemany(
                            """
                            INSERT INTO documents (
                                id, title, url, source_type, fetched_at
                            ) VALUES (?, ?, ?, ?, ?)
                            ON CONFLICT(id) DO UPDATE SET
                                title=excluded.title, url=excluded.url,
                                source_type=excluded.source_type, fetched_at=excluded.fetched_at
                            """,
                            [(b[0], b[2], b[3], b[4], b[5]) for b in batch_doc],
                        )
                    else:
                        target_conn.executemany(
                            """
                            INSERT INTO documents (
                                id, title, url, source_type, created_at
                            ) VALUES (?, ?, ?, ?, ?)
                            ON CONFLICT(id) DO UPDATE SET
                                title=excluded.title, url=excluded.url,
                                source_type=excluded.source_type, created_at=excluded.created_at
                            """,
                            [(b[0], b[2], b[3], b[4], b[5]) for b in batch_doc],
                        )
                documents_imported = len(batch_doc)

            # 4. Restore exported v66 propositions and matching evidence when present, then run TBox reconciliation/contradictions.
            target_tables = {r[0] for r in target_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "propositions" in export_tables and "propositions" in target_tables:
                preexisting_prop_triples = {
                    (str(r[0]), str(r[1]), str(r[2]))
                    for r in target_conn.execute("SELECT DISTINCT subject_entity_id, predicate, object_entity_id FROM propositions WHERE kb_id = ? AND superseded_at IS NULL AND object_entity_id IS NOT NULL AND predicate != 'observation'", (dest_kb_id,)).fetchall()
                }
                export_prop_cols = _table_columns(export_conn, "propositions")
                existing_ent_ids = {str(r[0]) for r in target_conn.execute("SELECT id FROM entities WHERE kb_id = ?", (dest_kb_id,)).fetchall()}
                prop_id_map: dict[str, str] = {}
                for p in export_conn.execute("SELECT * FROM propositions").fetchall():
                    subj = str(p["subject_entity_id"])
                    obj = str(p["object_entity_id"]) if p["object_entity_id"] is not None else None
                    if subj not in existing_ent_ids or (obj is not None and obj not in existing_ent_ids):
                        continue
                    if str(p["id"]) in wv_plan.dropped_propositions or subj in wv_plan.dropped_entities or obj in wv_plan.dropped_entities:
                        continue
                    p_origin = str(p["origin"]) if ("origin" in export_prop_cols and p["origin"] in dbm.PROPOSITION_ORIGINS) else "asserted"
                    p_rule_id = str(p["rule_id"]) if ("rule_id" in export_prop_cols and p_origin == "rule_inferred" and p["rule_id"] is not None) else None
                    p_vf = try_normalize_utc_instant(p["valid_from"]) if "valid_from" in export_prop_cols else None
                    p_vt = try_normalize_utc_instant(p["valid_to"]) if "valid_to" in export_prop_cols else None
                    if p_vf is not None and p_vt is not None and p_vf > p_vt:
                        p_vf, p_vt = None, None
                    try:
                        p_conf = float(p["confidence"] if ("confidence" in export_prop_cols and p["confidence"] is not None) else 1.0)
                    except (TypeError, ValueError):
                        p_conf = 1.0
                    p_conf = max(0.0, min(1.0, p_conf))
                    p_prov = bool(p["provisional"]) if "provisional" in export_prop_cols else False
                    p_lit = p["literal_text"] if "literal_text" in export_prop_cols else None
                    p_rec = float(p["recorded_at"]) if ("recorded_at" in export_prop_cols and p["recorded_at"] is not None) else time.time()
                    restored = dbm.upsert_proposition(target_conn, kb_id=dest_kb_id, subject_entity_id=subj, predicate=str(p["predicate"]), object_entity_id=obj, literal_text=p_lit, origin=p_origin, rule_id=p_rule_id, provisional=p_prov, confidence=p_conf, valid_from=p_vf, valid_to=p_vt, recorded_at=p_rec, superseded_at=None, contradiction_group_id=None, worldview=wv_plan.propositions.get(str(p["id"])), commit=False)
                    prop_id_map[str(p["id"])] = str(restored["id"])

                if "proposition_evidence" in export_tables and "proposition_evidence" in target_tables and prop_id_map:
                    export_ev_cols = _table_columns(export_conn, "proposition_evidence")
                    existing_doc_ids = {str(r[0]) for r in target_conn.execute("SELECT id FROM documents WHERE kb_id = ?", (dest_kb_id,)).fetchall()}
                    for ev in export_conn.execute("SELECT rowid AS bundle_rowid, * FROM proposition_evidence").fetchall():
                        tgt_pid = prop_id_map.get(str(ev["proposition_id"]))
                        ev_rowid = int(ev["bundle_rowid"])
                        if tgt_pid is None or ev_rowid in wv_plan.dropped_evidence:
                            continue
                        doc_id = ev["document_id"] if "document_id" in export_ev_cols else None
                        ext_id = ev["extraction_id"] if "extraction_id" in export_ev_cols else None
                        quote = ev["quote"] if "quote" in export_ev_cols else None
                        span_start = ev["span_start"] if "span_start" in export_ev_cols else None
                        span_end = ev["span_end"] if "span_end" in export_ev_cols else None
                        ev_rec = float(ev["recorded_at"]) if ("recorded_at" in export_ev_cols and ev["recorded_at"] is not None) else time.time()
                        if doc_id is not None and str(doc_id) not in existing_doc_ids and quote is None and span_start is None and span_end is None:
                            continue
                        dbm.add_proposition_evidence(target_conn, proposition_id=tgt_pid, kb_id=dest_kb_id, document_id=doc_id, extraction_id=ext_id, quote=quote, span_start=span_start, span_end=span_end, recorded_at=ev_rec, worldview=wv_plan.evidence.get(ev_rowid), commit=False)

                if target_has_v66_rel and target_has_theme_rel and imported_rel_triples:
                    for src_id, r_type, tgt_id in dict.fromkeys(imported_rel_triples):
                        if target_existed and (src_id, r_type, tgt_id) not in preexisting_prop_triples:
                            continue
                        active_rows = target_conn.execute("SELECT valid_from, valid_to FROM propositions WHERE kb_id = ? AND subject_entity_id = ? AND predicate = ? AND object_entity_id = ? AND superseded_at IS NULL", (dest_kb_id, src_id, r_type, tgt_id)).fetchall()
                        if active_rows:
                            _, _, synced_vf, synced_vt = dbm._compute_proposition_envelope(active_rows)
                            target_conn.execute("UPDATE relations SET valid_from = ?, valid_to = ? WHERE kb_id = ? AND type = ? AND source_id = ? AND target_id = ?", (synced_vf, synced_vt, dest_kb_id, r_type, src_id, tgt_id))

            if "propositions" in target_tables:
                tbox_inference.reconcile_kb(target_conn, kb_id=dest_kb_id, dry_run=False)

            subscriptions_imported = 0
            bridges_imported = 0
            bridges_scrubbed = 0
            now_import = time.time()

            def _resolve_or_ensure_import_theme(
                *,
                exp_theme_id: int | None,
                exp_theme_number: int | None,
                exp_theme_label: str | None,
                exp_theme_kt: str | None,
            ) -> tuple[int, str] | None:
                if "themes" not in target_tables:
                    return None
                if exp_theme_number is not None:
                    row_num = target_conn.execute("SELECT id, knowledge_type FROM themes WHERE number = ?", (int(exp_theme_number),)).fetchone()
                    if row_num is not None:
                        return int(row_num["id"]), str(row_num["knowledge_type"])
                elif exp_theme_id is not None:
                    row_id = target_conn.execute("SELECT id, knowledge_type FROM themes WHERE id = ?", (int(exp_theme_id),)).fetchone()
                    if row_id is not None:
                        if exp_theme_kt is None or str(row_id["knowledge_type"]) == exp_theme_kt:
                            return int(row_id["id"]), str(row_id["knowledge_type"])
                if exp_theme_kt not in worldview.WORLDVIEWS:
                    return None
                theme_number = int(exp_theme_number) if exp_theme_number is not None else ids.timestamp_id("themes", salt=accounts_store.AccountStore(target_conn).id_salt(), unix_ms=time.time_ns() // 1_000_000)
                theme_label = (str(exp_theme_label).strip() if exp_theme_label else "") or f"Imported Theme {exp_theme_id or theme_number}"
                id_taken = exp_theme_id is not None and target_conn.execute("SELECT 1 FROM themes WHERE id = ?", (int(exp_theme_id),)).fetchone() is not None
                if exp_theme_id is not None and not id_taken:
                    target_conn.execute(
                        "INSERT INTO themes (id, number, label, description, knowledge_type, state, created_at, updated_at) VALUES (?, ?, ?, '', ?, 'active', ?, ?)",
                        (int(exp_theme_id), theme_number, theme_label, exp_theme_kt, now_import, now_import),
                    )
                    return int(exp_theme_id), str(exp_theme_kt)
                cur = target_conn.execute(
                    "INSERT INTO themes (number, label, description, knowledge_type, state, created_at, updated_at) VALUES (?, ?, '', ?, 'active', ?, ?)",
                    (theme_number, theme_label, exp_theme_kt, now_import, now_import),
                )
                assert cur.lastrowid is not None
                return int(cur.lastrowid), str(exp_theme_kt)

            if "kb_layer_subscriptions" in export_tables and "kb_layer_subscriptions" in target_tables:
                exp_sub_cols = _table_columns(export_conn, "kb_layer_subscriptions")
                for sr in export_conn.execute("SELECT * FROM kb_layer_subscriptions").fetchall():
                    resolved_theme = _resolve_or_ensure_import_theme(
                        exp_theme_id=int(sr["target_theme_id"]) if sr["target_theme_id"] is not None else None,
                        exp_theme_number=int(sr["target_theme_number"]) if ("target_theme_number" in exp_sub_cols and sr["target_theme_number"] is not None) else None,
                        exp_theme_label=str(sr["target_theme_label"]) if ("target_theme_label" in exp_sub_cols and sr["target_theme_label"] is not None) else None,
                        exp_theme_kt=str(sr["target_theme_knowledge_type"]) if ("target_theme_knowledge_type" in exp_sub_cols and sr["target_theme_knowledge_type"] is not None) else None,
                    )
                    if resolved_theme is None:
                        continue
                    tgt_theme_id, _ = resolved_theme
                    pref_kb_id = int(sr["preferred_kb_id"]) if ("preferred_kb_id" in exp_sub_cols and sr["preferred_kb_id"] is not None) else None
                    if pref_kb_id is not None and target_conn.execute("SELECT 1 FROM knowledge_bases WHERE id = ?", (pref_kb_id,)).fetchone() is None:
                        pref_kb_id = None
                    sub_mode = str(sr["mode"]) if ("mode" in exp_sub_cols and sr["mode"] in SUBSCRIPTION_MODES) else "active"
                    sub_auto = 1 if ("auto_ground_ingest" in exp_sub_cols and int(sr["auto_ground_ingest"] or 0)) else 0
                    sub_created = float(sr["created_at"]) if ("created_at" in exp_sub_cols and sr["created_at"] is not None) else now_import
                    sub_updated = float(sr["updated_at"]) if ("updated_at" in exp_sub_cols and sr["updated_at"] is not None) else now_import
                    # Internal account IDs are never exported or restored (B4).
                    target_conn.execute(
                        """
                        INSERT INTO kb_layer_subscriptions (kb_id, target_theme_id, preferred_kb_id, mode, auto_ground_ingest, created_by_account_id, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
                        ON CONFLICT(kb_id, target_theme_id) DO UPDATE SET
                            preferred_kb_id=excluded.preferred_kb_id,
                            mode=excluded.mode,
                            auto_ground_ingest=excluded.auto_ground_ingest,
                            updated_at=excluded.updated_at
                        """,
                        (dest_kb_id, tgt_theme_id, pref_kb_id, sub_mode, sub_auto, sub_created, sub_updated),
                    )
                    subscriptions_imported += 1

            if "cross_layer_bridges" in export_tables and "cross_layer_bridges" in target_tables:
                exp_br_cols = _table_columns(export_conn, "cross_layer_bridges")
                kb_ent_ids = {str(r[0]) for r in target_conn.execute("SELECT id FROM entities WHERE kb_id = ?", (dest_kb_id,)).fetchall()}
                kb_doc_ids = {str(r[0]) for r in target_conn.execute("SELECT id FROM documents WHERE kb_id = ?", (dest_kb_id,)).fetchall()}

                for br in export_conn.execute("SELECT * FROM cross_layer_bridges").fetchall():
                    src_ent_id = str(br["source_entity_id"])
                    if src_ent_id not in kb_ent_ids:
                        bridges_scrubbed += 1
                        continue
                    src_doc_id = str(br["source_document_id"]) if ("source_document_id" in exp_br_cols and br["source_document_id"] is not None) else None
                    if src_doc_id is not None and src_doc_id not in kb_doc_ids:
                        src_doc_id = None

                    br_origin = str(br["origin"]) if "origin" in exp_br_cols else "manual"
                    br_status = str(br["status"]) if "status" in exp_br_cols else "active"
                    if br_origin not in BRIDGE_ORIGINS or br_status not in BRIDGE_STATUSES or br_status == "rejected":
                        bridges_scrubbed += 1
                        continue

                    try:
                        kind = parse_bridge_kind(str(br["bridge_kind"]))
                    except BridgeWorldviewError:
                        bridges_scrubbed += 1
                        continue

                    resolved_theme = _resolve_or_ensure_import_theme(
                        exp_theme_id=int(br["target_theme_id"]) if br["target_theme_id"] is not None else None,
                        exp_theme_number=int(br["target_theme_number"]) if ("target_theme_number" in exp_br_cols and br["target_theme_number"] is not None) else None,
                        exp_theme_label=str(br["target_theme_label"]) if ("target_theme_label" in exp_br_cols and br["target_theme_label"] is not None) else None,
                        exp_theme_kt=str(br["target_theme_knowledge_type"]) if ("target_theme_knowledge_type" in exp_br_cols and br["target_theme_knowledge_type"] is not None) else None,
                    )
                    if resolved_theme is None:
                        bridges_scrubbed += 1
                        continue
                    tgt_theme_id, tgt_theme_kt = resolved_theme

                    # The source worldview of a bridge is the effective worldview of its source entity in the target (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 12). A bridge from an entity that is not judged does not stay.
                    source_wv = layer_bridges.entity_effective_worldview(target_conn, dest_kb_id, src_ent_id)
                    if source_wv is None:
                        bridges_scrubbed += 1
                        continue
                    try:
                        check_bridge_worldview(source_wv, tgt_theme_kt, kind)
                    except BridgeWorldviewError:
                        bridges_scrubbed += 1
                        continue

                    res_kb_id = int(br["resolved_target_kb_id"]) if ("resolved_target_kb_id" in exp_br_cols and br["resolved_target_kb_id"] is not None) else None
                    if res_kb_id is not None and target_conn.execute("SELECT 1 FROM knowledge_bases WHERE id = ?", (res_kb_id,)).fetchone() is None:
                        res_kb_id = None
                    res_ent_id = str(br["resolved_target_entity_id"]) if ("resolved_target_entity_id" in exp_br_cols and br["resolved_target_entity_id"] is not None) else None
                    tgt_norm = normalize_name(str(br["target_norm_name"])) or str(br["target_norm_name"]).strip().casefold()
                    tgt_etype = str(br["target_entity_type"])
                    try:
                        br_conf = max(0.0, min(1.0, float(br["confidence"]))) if ("confidence" in exp_br_cols and br["confidence"] is not None) else 1.0
                    except (TypeError, ValueError):
                        br_conf = 1.0
                    br_rationale = str(br["rationale"] or "") if "rationale" in exp_br_cols else ""
                    br_created = float(br["created_at"]) if ("created_at" in exp_br_cols and br["created_at"] is not None) else now_import
                    br_updated = float(br["updated_at"]) if ("updated_at" in exp_br_cols and br["updated_at"] is not None) else now_import

                    dedup_key = res_ent_id if res_ent_id is not None else tgt_norm
                    existing_br = target_conn.execute(
                        "SELECT id FROM cross_layer_bridges WHERE source_kb_id=? AND source_entity_id=? AND target_theme_id=? AND COALESCE(resolved_target_entity_id, target_norm_name)=? AND bridge_kind=?",
                        (dest_kb_id, src_ent_id, tgt_theme_id, dedup_key, kind.value),
                    ).fetchone()
                    if existing_br is not None:
                        target_conn.execute(
                            "UPDATE cross_layer_bridges SET source_document_id=COALESCE(?, source_document_id), resolved_target_kb_id=?, resolved_target_entity_id=?, target_norm_name=?, target_entity_type=?, origin=?, status=?, confidence=?, rationale=?, updated_at=? WHERE id=?",
                            (src_doc_id, res_kb_id, res_ent_id, tgt_norm, tgt_etype, br_origin, br_status, br_conf, br_rationale, br_updated, str(existing_br["id"])),
                        )
                    else:
                        br_id = str(br["id"])
                        collision = target_conn.execute("SELECT source_kb_id FROM cross_layer_bridges WHERE id=?", (br_id,)).fetchone()
                        if collision is not None:
                            if int(collision["source_kb_id"]) != dest_kb_id:
                                br_id = f"brg_{uuid.uuid4().hex[:12]}"
                            else:
                                target_conn.execute("DELETE FROM cross_layer_bridges WHERE id=?", (br_id,))
                        target_conn.execute(
                            """
                            INSERT INTO cross_layer_bridges (
                                id, source_kb_id, source_entity_id, source_document_id, target_theme_id,
                                resolved_target_kb_id, resolved_target_entity_id, target_norm_name, target_entity_type,
                                bridge_kind, origin, status, confidence, rationale, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (br_id, dest_kb_id, src_ent_id, src_doc_id, tgt_theme_id, res_kb_id, res_ent_id, tgt_norm, tgt_etype, kind.value, br_origin, br_status, br_conf, br_rationale, br_created, br_updated),
                        )
                    bridges_imported += 1

            # review_* tables are bundle-only evidence, never merged into the target graph
            review_tables = count_review_tables(export_conn)

            target_conn.commit()
        except Exception:
            target_conn.rollback()
            raise
        finally:
            target_conn.close()
            export_conn.close()

    return {
        "bundle_id": manifest.get("bundle_id"),
        "kb_id": dest_kb_id,
        "entities_count": entities_imported,
        "relations_count": relations_imported,
        "documents_count": documents_imported,
        "subscriptions_count": subscriptions_imported,
        "bridges_count": bridges_imported,
        "bridges_scrubbed": bridges_scrubbed,
        "target_db_path": str(target_file),
        "bundle_version": manifest.get("bundle_version", 1),
        "knowledge_type": bundle_kt,
        "effective_knowledge_type": bundle_effective_wv,
        "dropped_statements": wv_plan.dropped_statements,
        "review_tables": review_tables,
    }
